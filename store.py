"""Content pipeline storage + rules. Shared by the agent tools and the REST API.

Invariants (enforced here, not in the UI):
  * Status flow: draft -> pending_approval -> approved -> published | failed.
  * ``approve`` is the ONLY way to reach ``approved`` and it is exposed only through the REST
    API (the desktop UI). The agent tools never call it.
  * Approval is bound to a SHA-256 of platform + caption + media + scheduled_at. ANY edit to
    those fields drops an approved/pending post back to ``draft`` and clears the approval, so
    nothing is ever published that differs from what a human looked at.
  * ``publish_due`` only publishes posts that are approved, due, and whose hash still matches.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

PLATFORMS = ("instagram", "linkedin")
STATUSES = ("draft", "pending_approval", "approved", "rejected", "published", "failed", "cancelled")
LIMITS = {"instagram": 2200, "linkedin": 3000}
CONTENT_FIELDS = ("platform", "caption", "media", "scheduled_at")

_lock = threading.RLock()


class PipelineError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db_path() -> Path:
    # One shared store for every profile (the default root), so the calendar looks the same
    # whichever profile is selected in the app.
    from hermes_constants import get_default_hermes_root

    d = Path(get_default_hermes_root()) / "content-pipeline"
    d.mkdir(parents=True, exist_ok=True)
    return d / "posts.db"


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_db_path(), timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS posts (
          id TEXT PRIMARY KEY, platform TEXT NOT NULL, status TEXT NOT NULL,
          caption TEXT NOT NULL DEFAULT '', media TEXT NOT NULL DEFAULT '[]',
          scheduled_at TEXT, notes TEXT NOT NULL DEFAULT '',
          approved_at TEXT, approved_hash TEXT, rejected_reason TEXT,
          published_at TEXT, external_url TEXT, error TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, post_id TEXT NOT NULL, ts TEXT NOT NULL,
          actor TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS ix_posts_sched ON posts(scheduled_at);
        CREATE INDEX IF NOT EXISTS ix_events_post ON events(post_id);
        """
    )
    return c


def content_hash(p: dict) -> str:
    blob = json.dumps([p["platform"], p["caption"], p["media"], p["scheduled_at"]], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["media"] = json.loads(d["media"] or "[]")
    d["approval_valid"] = bool(d["approved_hash"]) and d["approved_hash"] == content_hash(d)
    d["char_limit"] = LIMITS.get(d["platform"])
    return d


def _log(c, post_id, actor, kind, detail=""):
    c.execute("INSERT INTO events(post_id, ts, actor, kind, detail) VALUES (?,?,?,?,?)",
              (post_id, _now(), actor, kind, detail))


def _norm_when(v):
    if v in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError as e:
        raise PipelineError(f"scheduled_at must be ISO 8601, got {v!r}") from e
    if dt.tzinfo is None:
        raise PipelineError("scheduled_at needs a timezone offset (e.g. 2026-12-03T09:00:00-05:00)")
    return dt.astimezone(timezone.utc).isoformat()


def _validate(platform, caption, media):
    if platform not in PLATFORMS:
        raise PipelineError(f"platform must be one of {PLATFORMS}")
    if len(caption) > LIMITS[platform]:
        raise PipelineError(f"{platform} caption is {len(caption)} chars; limit is {LIMITS[platform]}")
    if platform == "instagram" and not media:
        raise PipelineError("instagram posts need at least one media item (image/video path or URL)")
    if not isinstance(media, list) or not all(isinstance(m, str) for m in media):
        raise PipelineError("media must be a list of path/URL strings")


def list_posts(start=None, end=None, platform=None, status=None) -> list[dict]:
    q, a = "SELECT * FROM posts WHERE 1=1", []
    if platform:
        q += " AND platform=?"; a.append(platform)
    if status:
        q += " AND status=?"; a.append(status)
    if start:
        q += " AND (scheduled_at IS NULL OR scheduled_at>=?)"; a.append(_norm_when(start))
    if end:
        q += " AND (scheduled_at IS NULL OR scheduled_at<?)"; a.append(_norm_when(end))
    q += " ORDER BY scheduled_at IS NULL, scheduled_at, created_at"
    with _lock, _conn() as c:
        return [_row(r) for r in c.execute(q, a)]


def get_post(post_id: str, with_events=True) -> dict:
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not r:
            raise PipelineError(f"no post {post_id}")
        d = _row(r)
        if with_events:
            d["events"] = [dict(e) for e in c.execute(
                "SELECT ts, actor, kind, detail FROM events WHERE post_id=? ORDER BY id DESC", (post_id,))]
        return d


def create_post(platform, caption="", media=None, scheduled_at=None, notes="", actor="agent") -> dict:
    media = media or []
    when = _norm_when(scheduled_at)
    # Drafts may be incomplete; full validation runs on submit. Only reject impossible input.
    if platform not in PLATFORMS:
        raise PipelineError(f"platform must be one of {PLATFORMS}")
    if len(caption) > LIMITS[platform]:
        raise PipelineError(f"{platform} caption is {len(caption)} chars; limit is {LIMITS[platform]}")
    pid, now = uuid.uuid4().hex[:10], _now()
    with _lock, _conn() as c:
        c.execute("INSERT INTO posts(id,platform,status,caption,media,scheduled_at,notes,created_at,updated_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?)",
                  (pid, platform, "draft", caption, json.dumps(media), when, notes, now, now))
        _log(c, pid, actor, "created")
    return get_post(pid)


def update_post(post_id, actor="agent", **fields) -> dict:
    allowed = set(CONTENT_FIELDS) | {"notes"}
    bad = set(fields) - allowed
    if bad:
        raise PipelineError(f"cannot edit {sorted(bad)}")
    with _lock, _conn() as c:
        cur = get_post(post_id, with_events=False)
        if cur["status"] in ("published", "cancelled"):
            raise PipelineError(f"post is {cur['status']} and can't be edited")
        new = dict(cur)
        for k, v in fields.items():
            if v is None and k != "scheduled_at":
                continue
            new[k] = _norm_when(v) if k == "scheduled_at" else v
        if len(new["caption"]) > LIMITS[new["platform"]]:
            raise PipelineError(f"{new['platform']} caption is {len(new['caption'])} chars; limit is {LIMITS[new['platform']]}")
        changed_content = any(new[k] != cur[k] for k in CONTENT_FIELDS)
        status = cur["status"]
        if changed_content and status in ("approved", "pending_approval", "rejected", "failed"):
            status = "draft"  # human must look at the new version
        c.execute("UPDATE posts SET platform=?, caption=?, media=?, scheduled_at=?, notes=?, status=?,"
                  " approved_at=?, approved_hash=?, rejected_reason=?, error=?, updated_at=? WHERE id=?",
                  (new["platform"], new["caption"], json.dumps(new["media"]), new["scheduled_at"], new["notes"], status,
                   None if changed_content else cur["approved_at"], None if changed_content else cur["approved_hash"],
                   None if changed_content else cur["rejected_reason"], None if changed_content else cur["error"],
                   _now(), post_id))
        what = ", ".join(k for k in fields if new[k] != cur[k]) or "no changes"
        _log(c, post_id, actor, "edited", what + ("; approval reset" if changed_content and cur["status"] != status else ""))
    return get_post(post_id)


def submit(post_id, actor="agent") -> dict:
    p = get_post(post_id, with_events=False)
    if p["status"] not in ("draft", "rejected", "failed"):
        raise PipelineError(f"only draft/rejected/failed posts can be submitted (this one is {p['status']})")
    _validate(p["platform"], p["caption"], p["media"])
    if not p["scheduled_at"]:
        raise PipelineError("set scheduled_at before submitting for approval")
    if not p["caption"].strip():
        raise PipelineError("caption is empty")
    with _lock, _conn() as c:
        c.execute("UPDATE posts SET status='pending_approval', rejected_reason=NULL, error=NULL, updated_at=? WHERE id=?", (_now(), post_id))
        _log(c, post_id, actor, "submitted", "awaiting approval")
    return get_post(post_id)


def approve(post_id, actor="user") -> dict:
    """Human approval. Called ONLY from the REST API."""
    p = get_post(post_id, with_events=False)
    if p["status"] != "pending_approval":
        raise PipelineError(f"only pending_approval posts can be approved (this one is {p['status']})")
    _validate(p["platform"], p["caption"], p["media"])
    with _lock, _conn() as c:
        c.execute("UPDATE posts SET status='approved', approved_at=?, approved_hash=?, updated_at=? WHERE id=?",
                  (_now(), content_hash(p), _now(), post_id))
        _log(c, post_id, actor, "approved")
    return get_post(post_id)


def reject(post_id, reason="", actor="user") -> dict:
    p = get_post(post_id, with_events=False)
    if p["status"] not in ("pending_approval", "approved"):
        raise PipelineError(f"can't reject a {p['status']} post")
    with _lock, _conn() as c:
        c.execute("UPDATE posts SET status='rejected', rejected_reason=?, approved_at=NULL, approved_hash=NULL, updated_at=? WHERE id=?",
                  (reason, _now(), post_id))
        _log(c, post_id, actor, "rejected", reason)
    return get_post(post_id)


def unapprove(post_id, actor="user") -> dict:
    p = get_post(post_id, with_events=False)
    if p["status"] != "approved":
        raise PipelineError("post is not approved")
    with _lock, _conn() as c:
        c.execute("UPDATE posts SET status='draft', approved_at=NULL, approved_hash=NULL, updated_at=? WHERE id=?", (_now(), post_id))
        _log(c, post_id, actor, "approval_revoked")
    return get_post(post_id)


def cancel(post_id, actor="agent") -> dict:
    p = get_post(post_id, with_events=False)
    if p["status"] == "published":
        raise PipelineError("already published")
    with _lock, _conn() as c:
        c.execute("UPDATE posts SET status='cancelled', approved_at=NULL, approved_hash=NULL, updated_at=? WHERE id=?", (_now(), post_id))
        _log(c, post_id, actor, "cancelled")
    return get_post(post_id)


def delete(post_id) -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM posts WHERE id=?", (post_id,))
        c.execute("DELETE FROM events WHERE post_id=?", (post_id,))


# ---- publishing -----------------------------------------------------------------------------
class NotConfigured(RuntimeError):
    pass


PUBLISHERS: dict = {}  # platform -> callable(post: dict) -> {"url": str}; none are wired up yet.


def publish_due(now=None, dry_run=False) -> list[dict]:
    """Publish approved posts whose time has come. Never touches anything unapproved or edited."""
    now = now or _now()
    out = []
    for p in list_posts(status="approved"):
        if not p["scheduled_at"] or p["scheduled_at"] > now:
            continue
        if not p["approval_valid"]:
            out.append({"id": p["id"], "result": "skipped", "reason": "approval no longer matches content"})
            continue
        fn = PUBLISHERS.get(p["platform"])
        if fn is None:
            out.append({"id": p["id"], "result": "blocked", "reason": f"no {p['platform']} publisher is configured"})
            continue
        if dry_run:
            out.append({"id": p["id"], "result": "would_publish"})
            continue
        try:
            res = fn(p) or {}
            with _lock, _conn() as c:
                c.execute("UPDATE posts SET status='published', published_at=?, external_url=?, updated_at=? WHERE id=?",
                          (_now(), res.get("url"), _now(), p["id"]))
                _log(c, p["id"], "system", "published", res.get("url", ""))
            out.append({"id": p["id"], "result": "published", "url": res.get("url")})
        except Exception as e:  # noqa: BLE001
            with _lock, _conn() as c:
                c.execute("UPDATE posts SET status='failed', error=?, updated_at=? WHERE id=?", (str(e), _now(), p["id"]))
                _log(c, p["id"], "system", "failed", str(e))
            out.append({"id": p["id"], "result": "failed", "error": str(e)})
    return out

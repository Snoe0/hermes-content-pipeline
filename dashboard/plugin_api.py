"""Content Pipeline REST API at /api/plugins/content-pipeline/. Used by the desktop UI.

Approval routes (approve / reject / unapprove) live ONLY here; the agent tools have no equivalent.
"""

import base64
import importlib.util
import mimetypes
import sys
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()
_NAME = "hermes_content_pipeline_store"


def _s():
    mod = sys.modules.get(_NAME)
    if mod is None:
        path = Path(__file__).resolve().parent.parent / "store.py"
        spec = importlib.util.spec_from_file_location(_NAME, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_NAME] = mod
        spec.loader.exec_module(mod)
    return mod


def _changed():
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event

        broadcast_plugin_event("content-pipeline", "changed", {})
    except Exception:
        pass


def _run(fn, *a, **kw):
    s = _s()
    try:
        out = fn(*a, **kw)
    except s.PipelineError as e:
        raise HTTPException(400, str(e))
    _changed()
    return out


class PostIn(BaseModel):
    platform: str
    caption: str = ""
    media: list[str] = []
    scheduled_at: Optional[str] = None
    notes: str = ""
    account: Optional[str] = None
    options: Optional[dict] = None
    trial: Optional[str] = None
    variant: Optional[str] = None
    reel_id: Optional[str] = None


class PostPatch(BaseModel):
    platform: Optional[str] = None
    caption: Optional[str] = None
    media: Optional[list[str]] = None
    scheduled_at: Optional[str] = None
    notes: Optional[str] = None
    account: Optional[str] = None
    options: Optional[dict] = None
    trial: Optional[str] = None
    variant: Optional[str] = None
    reel_id: Optional[str] = None


class Reason(BaseModel):
    reason: str = ""


@router.get("/posts")
def list_posts(start: Optional[str] = None, end: Optional[str] = None, platform: Optional[str] = None, status: Optional[str] = None):
    s = _s()
    try:
        return {"posts": s.list_posts(start, end, platform, status)}
    except s.PipelineError as e:
        raise HTTPException(400, str(e))


@router.get("/posts/{post_id}")
def get_post(post_id: str):
    s = _s()
    try:
        return {"post": s.get_post(post_id)}
    except s.PipelineError as e:
        raise HTTPException(404, str(e))


@router.post("/posts")
def create(body: PostIn):
    return {"post": _run(_s().create_post, body.platform, body.caption, body.media, body.scheduled_at, body.notes, actor="user",
                         account=body.account, options=body.options, trial=body.trial, variant=body.variant,
                         reel_id=body.reel_id)}


@router.patch("/posts/{post_id}")
def patch(post_id: str, body: PostPatch):
    fields = body.model_dump(exclude_unset=True)
    return {"post": _run(_s().update_post, post_id, actor="user", **fields)}


@router.post("/posts/{post_id}/submit")
def submit(post_id: str):
    return {"post": _run(_s().submit, post_id, actor="user")}


@router.post("/posts/{post_id}/approve")
def approve(post_id: str):
    return {"post": _run(_s().approve, post_id, actor="user")}


@router.post("/posts/{post_id}/reject")
def reject(post_id: str, body: Reason):
    return {"post": _run(_s().reject, post_id, body.reason, actor="user")}


@router.post("/posts/{post_id}/unapprove")
def unapprove(post_id: str):
    return {"post": _run(_s().unapprove, post_id, actor="user")}


@router.post("/posts/{post_id}/cancel")
def cancel(post_id: str):
    return {"post": _run(_s().cancel, post_id, actor="user")}


@router.delete("/posts/{post_id}")
def delete(post_id: str):
    _run(_s().delete, post_id)
    return {"ok": True}


@router.get("/reels")
def reels(reel_id: Optional[str] = None):
    """Hook-variant comparison per reel_id (latest insight snapshots, history, winner score)."""
    import os

    s = _s()
    sc_path = Path(__file__).resolve().parent.parent / "scoring.py"
    spec = importlib.util.spec_from_file_location("hermes_content_pipeline_scoring", sc_path)
    sc = sys.modules.get("hermes_content_pipeline_scoring")
    if sc is None:
        sc = importlib.util.module_from_spec(spec)
        sys.modules["hermes_content_pipeline_scoring"] = sc
        spec.loader.exec_module(sc)
    try:
        w = sc.parse_weights(os.environ.get("CONTENT_PIPELINE_SCORE_WEIGHTS"))
        lead = float(os.environ.get("CONTENT_PIPELINE_WINNER_LEAD") or sc.DEFAULT_LEAD)
    except ValueError as e:
        raise HTTPException(500, f"bad scoring settings: {e}")
    return {"reels": s.reel_report(reel_id, w, lead), "weights": w, "lead": lead}


@router.get("/posts/{post_id}/insights")
def post_insights(post_id: str):
    s = _s()
    return {"history": s.insight_history(post_id)}


IMG_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VID_EXT = {".mp4", ".mov", ".webm", ".m4v"}
MAX_BYTES = 8 * 1024 * 1024


@router.get("/media")
def media(path: str, w: int = 640):
    """Preview a local media file as a (downscaled) data URL; the app may run on another machine.

    Only image/video files under the user's home directory are served.
    """
    p = Path(_s().abs_local(path))
    try:
        p = p.resolve(strict=True)
    except OSError:
        raise HTTPException(404, f"file not found on the server: {path}")
    roots = {Path.home().resolve(), Path("/root")}
    try:
        from hermes_constants import get_default_hermes_root

        roots.add(Path(get_default_hermes_root()).resolve())
    except Exception:
        pass
    if not any(p.is_relative_to(r) for r in roots if r.exists()):
        raise HTTPException(403, "path is outside the allowed folders")
    ext = p.suffix.lower()
    if ext in VID_EXT:
        return {"kind": "video", "name": p.name}
    if ext not in IMG_EXT:
        raise HTTPException(415, "not an image or video")
    w = max(32, min(w, 1600))
    try:
        from PIL import Image
        import io

        with Image.open(p) as im:
            im.thumbnail((w, w))
            buf = io.BytesIO()
            if im.mode in ("RGBA", "LA", "P"):
                im.convert("RGBA").save(buf, "PNG", optimize=True)
                mime = "image/png"
            else:
                im.convert("RGB").save(buf, "JPEG", quality=82)
                mime = "image/jpeg"
        data = buf.getvalue()
    except ImportError:
        if p.stat().st_size > 3 * 1024 * 1024:
            return {"kind": "image", "name": p.name, "too_large": True}
        data = p.read_bytes()
        mime = mimetypes.guess_type(p.name)[0] or "image/png"
    except Exception as e:  # unreadable/corrupt image
        raise HTTPException(422, f"cannot read image: {e}")
    return {"kind": "image", "name": p.name, "data_url": f"data:{mime};base64," + base64.b64encode(data).decode()}

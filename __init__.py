"""Content Pipeline: agent tools for drafting/scheduling Instagram + LinkedIn posts.

The agent can create, edit, schedule and SUBMIT posts. It cannot approve them: approval exists
only as a REST route used by the desktop UI (see dashboard/plugin_api.py and store.py).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_NAME = "hermes_content_pipeline_store"
_PUB_NAME = "hermes_content_pipeline_publisher"
_CTX = None  # plugin context; its dispatch_tool reaches the Executor MCP


def _load(name, file):
    mod = sys.modules.get(name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod


def _store():
    mod = _load(_NAME, "store.py")
    if "instagram" not in mod.PUBLISHERS and _CTX is not None and hasattr(_CTX, "dispatch_tool"):
        mod.PUBLISHERS["instagram"] = _load(_PUB_NAME, "publisher.py").build(_CTX.dispatch_tool)
    return mod


def _notify():
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event

        broadcast_plugin_event("content-pipeline", "changed", {})
    except Exception:
        pass


def _wrap(fn, notify=True):
    def handler(params, **kwargs):
        del kwargs
        s = _store()
        try:
            res = fn(s, params or {})
            if notify:
                _notify()
            return json.dumps({"success": True, **({"post": res} if isinstance(res, dict) and "id" in res else {"result": res})}, default=str)
        except s.PipelineError as e:
            return json.dumps({"success": False, "error": str(e)})
    return handler


_POST_ID = {"type": "string", "description": "Post id from content_list/content_create"}
_WHEN = {"type": "string", "description": "ISO 8601 WITH timezone offset, e.g. 2026-12-03T09:00:00-05:00 (Yuri is in America/New_York)"}
_PLAT = {"type": "string", "enum": ["instagram", "linkedin"]}
_ACCOUNT = {"type": "string", "enum": ["personal", "business"],
            "description": "Instagram account: personal = yurikorolevonline, business = muntin.studio. Required before submitting an Instagram post; never guessed."}
_OPTIONS = {"type": "object", "description": "Instagram options: share_to_feed (bool, reels), trial_reel ('manual' | 'performance'; blocked until Executor support is confirmed)",
            "properties": {"share_to_feed": {"type": "boolean"}, "trial_reel": {"type": "string", "enum": ["manual", "performance"]}}}


def register(ctx) -> None:
    global _CTX
    _CTX = ctx
    sys.modules.pop(_NAME, None)  # reload store.py / publisher.py on plugin reload
    sys.modules.pop(_PUB_NAME, None)
    def reg(name, desc, props, required, fn, notify=True):
        ctx.register_tool(
            name=name, toolset="content_pipeline",
            schema={"name": name, "description": desc, "parameters": {"type": "object", "properties": props, "required": required}},
            handler=_wrap(fn, notify),
        )

    reg("content_list",
        "List posts in the content pipeline (Instagram/LinkedIn calendar). Optional filters by date range, platform, status "
        "(draft, pending_approval, approved, rejected, published, failed, cancelled).",
        {"start": _WHEN, "end": _WHEN, "platform": _PLAT, "status": {"type": "string"}}, [],
        lambda s, p: {"posts": s.list_posts(p.get("start"), p.get("end"), p.get("platform"), p.get("status"))}, notify=False)

    reg("content_get", "Get one post with its full history of events.", {"post_id": _POST_ID}, ["post_id"],
        lambda s, p: s.get_post(p["post_id"]), notify=False)

    reg("content_create",
        "Create a DRAFT post. Instagram needs media (paths/URLs) before it can be submitted. Nothing is published: a human must approve in the Content Pipeline page first.",
        {"platform": _PLAT, "caption": {"type": "string"}, "media": {"type": "array", "items": {"type": "string"}},
         "scheduled_at": _WHEN, "notes": {"type": "string", "description": "Internal notes, never posted"},
         "account": _ACCOUNT, "options": _OPTIONS},
        ["platform"],
        lambda s, p: s.create_post(p["platform"], p.get("caption", ""), p.get("media"), p.get("scheduled_at"), p.get("notes", ""),
                                   account=p.get("account"), options=p.get("options")))

    reg("content_update",
        "Edit a post's caption, media, platform, schedule, account, options or notes. Editing anything but notes on a post that was pending or approved resets it to draft; it must be re-submitted and re-approved.",
        {"post_id": _POST_ID, "caption": {"type": "string"}, "media": {"type": "array", "items": {"type": "string"}},
         "platform": _PLAT, "scheduled_at": _WHEN, "notes": {"type": "string"}, "account": _ACCOUNT, "options": _OPTIONS}, ["post_id"],
        lambda s, p: s.update_post(p["post_id"], **{k: v for k, v in p.items() if k != "post_id"}))

    reg("content_submit",
        "Submit a draft for human approval (moves it to pending_approval). You cannot approve posts; tell Yuri it is waiting in the Content Pipeline page.",
        {"post_id": _POST_ID}, ["post_id"], lambda s, p: s.submit(p["post_id"]))

    reg("content_cancel", "Cancel a post so it will never be published.", {"post_id": _POST_ID}, ["post_id"],
        lambda s, p: s.cancel(p["post_id"]))

    reg("content_publish_due",
        "Publish approved posts whose scheduled time has passed (for a cron job). Only approved, unedited posts are eligible. "
        "Instagram goes through the Executor MCP: explicit account required, quota and duplicate checks first, publish never retried. "
        "Results: published, already_live (found on Instagram; marked published), blocked (stays approved, e.g. no account, quota, "
        "no media host), failed (needs a human), skipped. dry_run runs only the read-only checks.",
        {"dry_run": {"type": "boolean"}}, [], lambda s, p: {"results": s.publish_due(dry_run=bool(p.get("dry_run")))})

    reg("content_mark_published",
        "Record that an approved post already went live some other way (e.g. a one-off manual publish), with its https permalink, "
        "so the pipeline never publishes it again. Does not post anything.",
        {"post_id": _POST_ID, "url": {"type": "string", "description": "https permalink of the live post"},
         "note": {"type": "string"}}, ["post_id"],
        lambda s, p: s.mark_published(p["post_id"], p.get("url"), note=p.get("note", "")))

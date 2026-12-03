"""Shared test helpers: load the plugin modules from files and fake the Executor. No network, no Instagram."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def fresh_store():
    """store.py on a throwaway SQLite file."""
    s = load("cp_test_store", "store.py")
    d = Path(tempfile.mkdtemp(prefix="cp-test-"))
    s._db_path = lambda: d / "posts.db"
    s.PUBLISHERS.clear()
    return s


def ok(value):
    """What mcp__executor__execute returns on success (as seen from somed's getLimit call)."""
    return json.dumps({"result": json.dumps({"status": "completed", "execution": {"ok": True, "value": value,
                                                                                    "toolCalls": []}, "unavailableApps": []})})


def fail(message):
    return json.dumps({"result": json.dumps({"status": "completed", "execution": {"ok": False, "error": {"message": message}}})})


class FakeExecutor:
    """Records every call; answers from scripted handlers. ``dispatch`` has the registry's signature."""

    def __init__(self, quota_used=0, recent=None, status_seq=None, publish=None, create_fail=None):
        self.calls = []
        self.quota_used = quota_used
        self.recent = list(recent or [])
        self.status_seq = list(status_seq or [])
        self.publish = publish  # None = succeed; "error" = fail without posting; "error_but_live" = fail after posting
        self.create_fail = create_fail
        self.n = 0
        self.live = []

    def dispatch(self, tool, args):
        assert tool == "mcp__executor__execute", tool
        code = args["code"]
        assert code.startswith("return await tools.") and code.endswith(");")
        path, rest = code[len("return await "):].split("(", 1)
        payload = json.loads(rest[:-2])
        self.calls.append((path, payload))
        inp, acc = payload["input"], payload["accountId"]
        short = path.removeprefix("tools.instagram.")
        if short == "publishing.getLimit":
            return ok({"data": [{"quota_usage": self.quota_used, "config": {"quota_total": 100, "quota_duration": 86400}}]})
        if short == "media.list":
            return ok({"data": [dict(r) for r in self.recent + self.live]})
        if short == "publishing.createContainer":
            if self.create_fail:
                return fail(self.create_fail)
            self.n += 1
            return ok({"id": f"c{self.n}"})
        if short == "publishing.getContainerStatus":
            st = self.status_seq.pop(0) if self.status_seq else "FINISHED"
            return ok({"status_code": st, "id": inp["containerId"]})
        if short == "publishing.publish":
            parent = inp["containerId"]
            caption = next((p["input"].get("caption") for pth, p in self.calls
                            if pth.endswith("createContainer") and p["input"].get("caption") is not None), "")
            if self.publish in ("error_but_live", None):
                self.live.append({"id": "m1", "caption": caption, "permalink": "https://www.instagram.com/p/LIVE1/"})
            if self.publish == "error":
                return fail("timeout")
            if self.publish == "error_but_live":
                return json.dumps({"error": "Tool execution failed: TimeoutError"})
            return ok({"id": "m1", "container": parent, "account": acc})
        if short == "media.get":
            return ok({"id": inp["mediaId"], "permalink": "https://www.instagram.com/p/LIVE1/"})
        raise AssertionError(f"unexpected executor path {path}")

    def paths(self):
        return [p.removeprefix("tools.instagram.") for p, _ in self.calls]

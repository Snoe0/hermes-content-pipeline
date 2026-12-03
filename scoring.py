"""Hook-variant winner scoring. Pure: no I/O, no DB, no clock.

Each variant's metrics are normalised against the best variant in the group (value / max, so the
best gets 1.0), then combined as a weighted average into a 0..1 score. The top variant wins only if
its score leads the runner-up by at least ``lead`` (default 30%); otherwise there is no clear winner.
"""
from __future__ import annotations

import math

DEFAULT_WEIGHTS = {"views": 1.0, "avg_watch": 1.0, "comments": 1.0}
DEFAULT_LEAD = 0.30
SCORED_VARIANTS = ("hookA", "hookB", "hookC")

# snapshot metric names (Meta) -> scoring inputs
METRIC_MAP = {"views": "views", "avg_watch": "ig_reels_avg_watch_time", "comments": "comments"}


def parse_weights(text: str | None) -> dict:
    """'views=1,avg_watch=2,comments=0.5' -> dict (missing keys keep their defaults)."""
    w = dict(DEFAULT_WEIGHTS)
    for part in (text or "").split(","):
        if not part.strip():
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        if k not in DEFAULT_WEIGHTS:
            raise ValueError(f"unknown weight {k!r}; use {sorted(DEFAULT_WEIGHTS)}")
        w[k] = float(v)
    return w


def score_variants(variants: dict, weights: dict | None = None, lead: float = DEFAULT_LEAD) -> dict:
    """variants: {label: {"views": n, "avg_watch": ms, "comments": n}} (missing/None counts as 0).

    Returns {"scores", "ranking", "winner", "runner_up", "lead", "verdict"}.
    """
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    if any(v < 0 or not math.isfinite(v) for v in weights.values()):
        raise ValueError("weights must be finite and >= 0")
    if sum(weights.values()) <= 0:
        raise ValueError("at least one weight must be > 0")
    if lead < 0:
        raise ValueError("lead must be >= 0")

    def val(m, k):
        x = (m or {}).get(k)
        return float(x) if isinstance(x, (int, float)) and math.isfinite(x) and x > 0 else 0.0

    maxes = {k: max((val(m, k) for m in variants.values()), default=0.0) for k in weights}
    total_w = sum(weights.values())
    scores = {}
    for label, m in variants.items():
        s = sum(w * (val(m, k) / maxes[k] if maxes[k] else 0.0) for k, w in weights.items())
        scores[label] = round(s / total_w, 4)
    ranking = sorted(scores, key=lambda k: (-scores[k], k))
    out = {"scores": scores, "ranking": ranking, "winner": None, "runner_up": None, "lead": None}
    if len(ranking) < 2:
        out["verdict"] = "not enough variants to compare"
        return out
    top, second = ranking[0], ranking[1]
    out["runner_up"] = second
    a, b = scores[top], scores[second]
    if a == 0:
        out["verdict"] = "no data yet"
        return out
    out["lead"] = None if b == 0 else round(a / b - 1, 4)
    if b == 0 or a >= b * (1 + lead):
        out["winner"] = top
        out["verdict"] = f"{top} wins" + ("" if b == 0 else f" (+{round((a / b - 1) * 100)}% over {second})")
    else:
        out["verdict"] = f"no clear winner ({top} leads {second} by {round((a / b - 1) * 100)}%, needs {round(lead * 100)}%)"
    return out


def inputs_from_snapshot(metrics: dict | None) -> dict:
    return {k: (metrics or {}).get(src) for k, src in METRIC_MAP.items()}

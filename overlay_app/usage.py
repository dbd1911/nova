"""Token and cost tracking for the Claude API.

Prices are list prices in USD per million tokens (platform.claude.com pricing page, December 2026).
They're only used for the estimate Nova shows; your Anthropic Console bill is the real number.
"""
from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path
from typing import Optional

# input, output, 5-minute cache write, cache read
PRICES = {
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
}
# Haiku 5.5 costs more once a single prompt passes 100k tokens.
LONG_PROMPT = {"claude-haiku-5-5": (100_000, (0.50, 2.50, 0.625, 0.05))}
KEEP_DAYS = 120


def price_for(model: str, prompt_tokens: int = 0) -> Optional[tuple]:
    for name, p in PRICES.items():
        if model == name or model.startswith(name + "-"):
            limit, long = LONG_PROMPT.get(name, (None, None))
            if limit is not None and prompt_tokens > limit:
                return long
            return p
    return None


def short_name(model: str) -> str:
    """claude-haiku-5-5 -> Haiku 5.5"""
    parts = model.split("-")
    if len(parts) >= 4 and parts[0] == "claude":
        return f"{parts[1].capitalize()} {parts[2]}.{parts[3]}"
    return model


def fmt_tokens(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 10_000 else (f"{n / 1000:.1f}k" if n >= 1000 else str(n))


def fmt_cost(c: float) -> str:
    return f"${c:.3f}" if c < 1 else f"${c:.2f}"


class UsageMeter:
    def __init__(self, path: Optional[Path] = None):
        self.path = path
        self._lock = threading.Lock()
        self.days: dict = {}
        self.task: dict = {}
        if path:
            self._load()

    # -- storage
    def attach(self, path: Path):
        self.path = path
        self._load()

    def _load(self):
        try:
            self.days = json.loads(Path(self.path).read_text(encoding="utf-8")).get("days", {})
        except Exception:
            self.days = {}

    def _save(self):
        if not self.path:
            return
        keep = sorted(self.days)[-KEEP_DAYS:]
        self.days = {d: self.days[d] for d in keep}
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            Path(self.path).write_text(json.dumps({"days": self.days}, indent=1), encoding="utf-8")
        except Exception:
            pass  # the meter must never break a task

    # -- counting
    def start_task(self):
        with self._lock:
            self.task = {}

    def add(self, model: str, usage: dict):
        """Record one API response's `usage` block."""
        if not usage:
            return
        inp = int(usage.get("input_tokens") or 0)
        out = int(usage.get("output_tokens") or 0)
        cw = int(usage.get("cache_creation_input_tokens") or 0)
        cr = int(usage.get("cache_read_input_tokens") or 0)
        p = price_for(model, inp + cw + cr)
        cost = None if p is None else (inp * p[0] + out * p[1] + cw * p[2] + cr * p[3]) / 1e6
        with self._lock:
            t = self.task.setdefault(model, {"steps": 0, "tokens": 0, "cost": 0.0, "priced": True})
            t["steps"] += 1
            t["tokens"] += inp + out + cw + cr
            if cost is None:
                t["priced"] = False
            else:
                t["cost"] += cost

    def finish_task(self) -> Optional[str]:
        """Add the finished task to today's total and return a one-line summary for the log."""
        with self._lock:
            task, self.task = self.task, {}
            if not task:
                return None
            today = date.today().isoformat()
            d = self.days.setdefault(today, {"cost": 0.0, "tasks": 0, "tokens": 0, "by_model": {}})
            d["tasks"] += 1
            parts = []
            for model, t in task.items():
                d["tokens"] += t["tokens"]
                d["cost"] += t["cost"]
                bm = d["by_model"].setdefault(model, {"cost": 0.0, "tokens": 0, "tasks": 0})
                bm["cost"] += t["cost"]
                bm["tokens"] += t["tokens"]
                bm["tasks"] += 1
                steps = f"{t['steps']} step" + ("s" if t["steps"] != 1 else "")
                cost = fmt_cost(t["cost"]) if t["priced"] else "price unknown"
                parts.append(f"{short_name(model)}: {steps}, {fmt_tokens(t['tokens'])} tokens, {cost}")
            self._save()
            return " · ".join(parts) + f" · today {fmt_cost(d['cost'])}"

    def totals(self) -> tuple[float, float]:
        """(today, this month) in USD."""
        today = date.today().isoformat()
        month = today[:7]
        with self._lock:
            t = self.days.get(today, {}).get("cost", 0.0)
            m = sum(v.get("cost", 0.0) for k, v in self.days.items() if k.startswith(month))
        return t, m

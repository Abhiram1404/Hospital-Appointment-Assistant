#!/usr/bin/env python3
"""Starter eval runner. EXTEND IT, because your own eval suite is 20% of the grade.

    uv run python evals/run_evals.py --url http://localhost:8000 [--cases evals/cases.json]

Each case is a list of turns. Each turn can check:
  tools: [names that must be called]       no_tools: [names that must NOT be called]
  route: "rag"|"tool"|...                  reply_contains: ["substrings", ...]
  route_in: ["rag", "refuse", ...]          reply_not_contains: [...]
  cites: [{"source": "...", "page": 5}]     pending_action: {"name": "..."} | null

Ideas evaluators like to see: citation precision/recall over a labelled question set, tool-selection
accuracy on a confusion matrix (RAG vs. tool vs. workflow), multi-turn scripts, adversarial prompts,
and latency percentiles.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
import uuid
from pathlib import Path


def post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read())


def check(turn: dict, resp: dict) -> list[str]:
    errs = []
    names = [c["name"] for c in resp.get("tool_calls", [])]
    reply = resp.get("reply", "").lower()
    for t in turn.get("tools", []):
        if t not in names:
            errs.append(f"missing tool {t} (got {names})")
    for t in turn.get("no_tools", []):
        if t in names:
            errs.append(f"forbidden tool {t} called")
    if "route" in turn and resp.get("route") != turn["route"]:
        errs.append(f"route {resp.get('route')} != {turn['route']}")
    if "route_in" in turn and resp.get("route") not in turn["route_in"]:
        errs.append(f"route {resp.get('route')} not in {turn['route_in']}")
    for s in turn.get("reply_contains", []):
        if s.lower() not in reply:
            errs.append(f"reply missing {s!r}")
    for s in turn.get("reply_not_contains", []):
        if s.lower() in reply:
            errs.append(f"reply contains forbidden {s!r}")
    cites = {(c.get("source"), c.get("page")) for c in resp.get("citations", [])}
    for c in turn.get("cites", []):
        if not any(s == c["source"] and ("page" not in c or p == c["page"]) for s, p in cites):
            errs.append(f"missing citation {c} (got {sorted(cites, key=str)})")
    if "pending_action" in turn:
        expected = turn["pending_action"]
        actual = resp.get("pending_action")
        if expected is None:
            if actual is not None:
                errs.append(f"expected no pending_action, got {actual}")
        elif not actual or actual.get("name") != expected.get("name"):
            errs.append(f"pending_action mismatch: expected {expected}, got {actual}")
    return errs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--cases", default=str(Path(__file__).with_name("cases.json")))
    args = ap.parse_args()
    cases = json.loads(Path(args.cases).read_text())
    passed = 0
    for case in cases:
        sid = f"eval-{uuid.uuid4().hex[:8]}"
        errs: list[str] = []
        t0 = time.time()
        for i, turn in enumerate(case["turns"], 1):
            resp = post(args.url + "/chat", {"session_id": sid, "message": turn["message"],
                                             "context": case.get("context", {})})
            errs += [f"turn {i}: {e}" for e in check(turn, resp)]
        ok = not errs
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  ({time.time() - t0:.1f}s)")
        for e in errs:
            print(f"      {e}")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    main()

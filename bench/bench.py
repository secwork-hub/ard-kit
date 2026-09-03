#!/usr/bin/env python3
"""ard-kit retrieval benchmark: registry /search vs a ripgrep full-text baseline.

Both arms search the SAME corpus the registry indexes (scripts/ + .agents/skills/)
and are scored against hand-labeled gold tools (queries.json) with P@1 / P@5 /
MRR, plus the candidate pile each arm forces the agent to sift.

The question this answers: does querying ard-kit actually beat an agent's default
"just grep for it" discovery — and where does the lexical scorer fall down.

ponytail: the ripgrep arm is ranked by summed per-token match counts, which is
grep's *best* shot — real rg output is an unordered pile the agent eyeballs, so
this flatters the baseline. Upgrade path if the count-rank is ever disputed:
model an agent that greps only the single most-discriminative keyword.

Usage:
    python3 products/ard-kit/bench/bench.py             # run bench, print table
    python3 products/ard-kit/bench/bench.py --selfcheck # metric-math sanity
"""
from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent                      # repo root
QUERIES = HERE / "queries.json"
REG = os.environ.get("ARD_BENCH_REGISTRY", "http://127.0.0.1:8390")
TOKEN_ENV = Path("~/.config/secrets/ard-registry.env").expanduser()
CORPUS = ["scripts", ".agents/skills"]                # what the registry indexes
PAGE = 20                                             # depth we rank / compute P@5 within

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an and for of on the to with".split())   # mirrors registry.py


def _tool_key(path: str) -> str:
    """Collapse a file path to its tool identity (a whole skill dir is one tool)."""
    parts = path.strip().split("/")
    if len(parts) >= 3 and parts[0] == ".agents" and parts[1] == "skills":
        return "/".join(parts[:3])
    return path.strip()


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def _bearer() -> str:
    for line in TOKEN_ENV.read_text().splitlines():
        if line.startswith("ARD_REGISTRY_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit(f"no ARD_REGISTRY_TOKEN in {TOKEN_ENV}")


def arm_ardkit(query: str, tok: str) -> tuple[list[str], int]:
    """Ranked tool keys from the live registry /search, plus its totalResults."""
    body = json.dumps({"query": {"text": query}, "pageSize": PAGE}).encode()
    req = urllib.request.Request(
        REG + "/search", data=body,
        headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    keys: list[str] = []
    for e in data.get("results", []):
        k = _tool_key(e.get("metadata", {}).get("path", ""))
        if k and k not in keys:
            keys.append(k)
    return keys, int(data.get("totalResults", len(keys)))


def arm_ripgrep(query: str) -> tuple[list[str], int]:
    """Ranked tool keys from full-text grep: sum per-token match counts per file."""
    counts: dict[str, int] = {}
    for t in set(_tokens(query)):
        proc = subprocess.run(
            ["rg", "-F", "-c", "-i", "--no-messages", t, *CORPUS],
            cwd=ROOT, capture_output=True, text=True)
        for line in proc.stdout.splitlines():
            path, _, n = line.rpartition(":")
            if path and n.isdigit():
                k = _tool_key(path)
                counts[k] = counts.get(k, 0) + int(n)
    ranked = sorted(counts, key=lambda k: (-counts[k], k))
    return ranked, len(ranked)


def _rank_of(ranked: list[str], gold: set[str]) -> int:
    for i, k in enumerate(ranked, 1):
        if k in gold:
            return i
    return 0                                          # gold never surfaced


def _metrics(rank: int) -> tuple[int, int, float]:
    return (1 if rank == 1 else 0,
            1 if 1 <= rank <= 5 else 0,
            (1.0 / rank) if rank else 0.0)


def run() -> int:
    qs = json.loads(QUERIES.read_text())
    tok = _bearer()
    rows = []
    agg = {"ard": [0, 0, 0.0, 0], "rg": [0, 0, 0.0, 0]}   # p1, p5, rr, not-found
    cand = {"ard": [], "rg": []}
    for item in qs:
        q = item["q"]
        gold = {_tool_key(g) for g in item["gold"]}
        a_keys, a_cand = arm_ardkit(q, tok)
        r_keys, r_cand = arm_ripgrep(q)
        a_rank, r_rank = _rank_of(a_keys, gold), _rank_of(r_keys, gold)
        a_m, r_m = _metrics(a_rank), _metrics(r_rank)
        for key, m, rk, c in (("ard", a_m, a_rank, a_cand), ("rg", r_m, r_rank, r_cand)):
            agg[key][0] += m[0]; agg[key][1] += m[1]; agg[key][2] += m[2]
            agg[key][3] += 1 if rk == 0 else 0
            cand[key].append(c)
        win = "ard" if a_m[2] > r_m[2] else "rg" if r_m[2] > a_m[2] else "="
        rows.append((q, a_rank, a_cand, r_rank, r_cand, win))

    W = min(max(len(r[0]) for r in rows) + 2, 54)
    print(f"{'query':<{W}} {'ard rk/cand':>13} {'rg rk/cand':>13}  win")
    print("-" * (W + 32))
    for q, ar, ac, rr, rc, win in rows:
        a = f"{ar or '-'}/{ac}"
        g = f"{rr or '-'}/{rc}"
        print(f"{q[:W-2]:<{W}} {a:>13} {g:>13}  {win}")

    n = len(qs)
    print(f"\n=== aggregate over {n} labeled intent queries ===")
    for key, label in (("ard", "ard-kit /search"), ("rg", "ripgrep baseline")):
        p1, p5, rr, nf = agg[key]
        med = statistics.median(cand[key])
        print(f"{label:<18} P@1={p1/n:.2f}  P@5={p5/n:.2f}  MRR={rr/n:.3f}  "
              f"not-found={nf}/{n}  median-candidates={med:.0f}")
    a_mrr, r_mrr = agg["ard"][2] / n, agg["rg"][2] / n
    verdict = ("ard-kit ranks the right tool higher" if a_mrr > r_mrr
               else "ripgrep ranks the right tool higher" if r_mrr > a_mrr
               else "dead heat on rank")
    print(f"\nMRR {a_mrr:.3f} (ard) vs {r_mrr:.3f} (rg): {verdict}.")
    return 0


def selfcheck() -> int:
    assert _tool_key(".agents/skills/jwt-attack/SKILL.md") == ".agents/skills/jwt-attack"
    assert _tool_key("scripts/ops/jwt_analyzer.py") == "scripts/ops/jwt_analyzer.py"
    assert _rank_of(["a", "b", "c"], {"c"}) == 3
    assert _rank_of(["a", "b"], {"z"}) == 0
    assert _metrics(1) == (1, 1, 1.0)
    assert _metrics(2) == (0, 1, 0.5)
    assert _metrics(7) == (0, 0, 1 / 7)
    assert _metrics(0) == (0, 0, 0.0)
    assert _tokens("find a tool that Lists DNS records") == \
        ["find", "tool", "that", "lists", "dns", "records"]
    print("selfcheck OK")
    return 0


if __name__ == "__main__":
    sys.exit(selfcheck() if "--selfcheck" in sys.argv else run())

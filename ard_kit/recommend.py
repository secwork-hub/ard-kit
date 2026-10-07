#!/usr/bin/env python3
"""Rank the catalog against the CURRENT prompt and print a short load-list.

Every harness that mounts ard-kit already shows the agent the whole index:
Qoder lists the skills in its system-reminder, Hermes builds a "## Skills"
block with a "you MUST load it with skill_view(name)" rule, and the MCP front
puts `ard_search` in the tool list. None of them ranks that index against the
prompt being answered right now, so on a station-sized catalog the agent picks
from thousands of rows by recall instead of by relevance. This is the missing
half: one ranked shortlist per turn, plus a session-scoped dedupe so the same
nudge is not repeated on every turn.

Ranking is not reimplemented. Tokens come from `registry._tokens` and the score
from `registry.score_entry`, so `/search`, `ard_search` and this command agree
on what "relevant" means and there is still one weight set to calibrate. The
only addition is a rarity filter on the query tokens: dropping the ones most of
the catalog carries is the same effect as weighting rare words up, without a
second scorer - "browser", "agent" and "security" match nearly every row and
therefore select nothing.

Three surfaces over one core:

  - CLI:    ard-recommend --prompt "solve the turnstile captcha"
  - Qoder:  hooks.UserPromptSubmit -> ard-recommend --hook qoder
            (stdin JSON with `prompt`, stdout `additionalContext`)
  - Hermes: hermes-plugin/ registers the same core on `pre_llm_call`

Mechanics adapted from aidvizhhub/opencode-skill-enforcer (MIT), which does the
same job for one harness by calling a model per turn.

ponytail: no LLM broker, no document/paragraph injection, no call counter.
Upstream's semantic top-up costs a model call on every prompt; the document half
is already covered (harness context files, the Skill tool reading SKILL.md,
`ard_inspect` for the invoke schema); a counter would need a second hook only to
suppress a nudge the dedupe already suppresses. Ceiling: the shortlist is
literal token overlap over the five fields a card is weighed on, so a prompt
sharing no token with a card never surfaces it, and a card whose catalogized
description is thin stays invisible no matter how good it is. The upgrade path
is registry's (inverted index, embeddings) and richer cards in catalogize, not
a second matcher here.

Usage:
    ard-recommend --prompt "solve the turnstile captcha"
    ard-recommend --catalog ai-catalog.json --type all --json --top 5
    echo '{"prompt":"..."}' | ard-recommend --hook qoder
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ard_kit.catalogize import ENTRY_TYPE as SCRIPT_TYPE
from ard_kit.catalogize import MCP_ENTRY_TYPE as MCP_TYPE
from ard_kit.catalogize import SKILL_ENTRY_TYPE as SKILL_TYPE
from ard_kit.catalogize import guard_posix_paths
from ard_kit.registry import (
    _dict_entries,
    _field_text,
    _tokens,
    load_catalog,
    score_entry,
)

# How the nudge tells the agent to load a resource. "cli" is the honest default:
# outside a known harness all we can say is "look at it before you run it".
HARNESS_VERBS = {"qoder": "the Skill tool", "hermes": "skill_view(name)"}

# --type accepts the short name; None means every row in the catalog.
TYPES = {"skill": SKILL_TYPE, "script": SCRIPT_TYPE, "mcp": MCP_TYPE, "all": None}

TOP_N = 3
MIN_PROMPT_CHARS = 12
MAX_DESC_CHARS = 200
SEEN_CAP = 40
HOOK_BUDGET_S = 2.0
# A query token carried by more than 1/RARITY_DIVISOR of the rows is noise.
RARITY_DIVISOR = 4
# A top score shared by this many rows is a coin flip, not a ranking: the
# alphabetical tie-break picks the winner. Measured over 136 station skill rows,
# "проверь SSL и заголовки домена" ties 9 and buries web-check-mcp on the 'w'.
TIE_SILENCE = TOP_N
# One shared token is evidence of intent only when the prompt said almost
# nothing else. On a multi-token prompt a single accidental word is noise:
# measured live, "тут стоит только чтение сообщений но не ответы" nudged
# zai-mcp-tools off the word "чтение" alone at score 0.048 / overlap 1. A
# single description-field (weight 2.0) hit scores 2/len(qtokens)/10.5, so
# 0.08 keeps single-token nudges for focused prompts (len(qtokens) <= 2)
# and silences them once the prompt carries >= 3 rare tokens.
SINGLE_HIT_FLOOR = 0.08
# The score floor alone leaks: one generic word repeated across two weighed
# fields (description + representativeQueries) stacks 2.0+1.5 and clears
# 0.08 even at len(qtokens) == 3 — measured live, "ARD-подбор пофикси"
# nudged mcp-pick off the word "подбор" alone at score 0.1111 / overlap 1.
# The intent of the floor is a length gate, so gate on the length directly:
# past two rare prompt tokens a lone shared token never nudges, whatever it
# scores. MAX_SINGLE_HIT_QLEN is the largest prompt size (in rare tokens) a
# one-token match may still speak for.
MAX_SINGLE_HIT_QLEN = 2
# Nothing else cleans the temp dir, and a cron harness starts a session per tick.
STATE_TTL_S = 7 * 86400


def _meta(entry: dict[str, Any]) -> dict[str, Any]:
    meta = entry.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _name(entry: dict[str, Any]) -> str:
    return _field_text(entry.get("displayName")) or _field_text(entry.get("identifier"))


def _path(entry: dict[str, Any]) -> str:
    """Where the resource lives, as the catalogizer recorded it."""
    path = _field_text(_meta(entry).get("path"))
    if path:
        return path
    url = _field_text(entry.get("url"))
    return url[len("file://"):] if url.startswith("file://") else url


def _match_text(entry: dict[str, Any]) -> str:
    """Concatenation of exactly the fields `score_entry` weighs.

    Keeping recall and scoring on one field list is what makes the evidence gate
    (`score > 0`) honest. The tempting extra sources - `metadata.docstring` holds
    the full blurb catalogize shortened, `metadata.keywords` the extracted terms -
    were wired in first and measured: a card whose blurb says "use when you need
    to decide X" matches every prompt containing "need"/"decide", outranks the
    card that actually names the technology, and scores 0.0 on the weighed fields
    while doing it. Widening the index widens the noise, not the recall; a thin
    card is fixed in catalogize, where the card is written.
    """
    return " ".join(
        _field_text(entry.get(field))
        for field in (
            "displayName",
            "description",
            "aliases",
            "tags",
            "representativeQueries",
        )
    )


def _rows(catalog: dict[str, Any], entry_type: str | None) -> list[dict[str, Any]]:
    rows = _dict_entries(catalog)
    if entry_type is None:
        return rows
    return [row for row in rows if row.get("type") == entry_type]


def _rare_tokens(qtokens: set[str], recall: list[set[str]]) -> set[str]:
    """Query tokens worth matching: drop the ones most of the catalog carries."""
    if not qtokens or not recall:
        return qtokens
    cap = max(1, len(recall) // RARITY_DIVISOR)
    keep = {t for t in qtokens if sum(1 for toks in recall if t in toks) <= cap}
    # A prompt made only of common words still deserves its best-ranked hit.
    return keep or qtokens


def rank_prompt(
    catalog: dict[str, Any], prompt: str, *, entry_type: str | None = SKILL_TYPE
) -> list[dict[str, Any]]:
    """Scored rows for one prompt, best first.

    Empty list when nothing clears the evidence gate, and when the top score is a
    TIE_SILENCE-way tie - silence is the useful answer, since a nudge naming
    resources the scorer cannot rank apart costs the agent more than no nudge.
    """
    rows = _rows(catalog, entry_type)
    recall = [_tokens(_match_text(row)) for row in rows]
    qtokens = _rare_tokens(_tokens(prompt), recall)
    if not rows or not qtokens:
        return []
    hits = []
    for row, toks in zip(rows, recall):
        if not (qtokens & toks):
            continue
        score = score_entry(row, qtokens)
        # Gate on the score, not on a token count or a fixed threshold: a score
        # of 0 means nothing the catalog card claims matched, and score_entry
        # divides by len(qtokens), so a hardcoded floor would go quiet exactly
        # when the operator wrote the most.
        if score <= 0:
            continue
        overlap_n = len(qtokens & toks)
        # Lone-token gate: see SINGLE_HIT_FLOOR and MAX_SINGLE_HIT_QLEN. Two
        # shared rare tokens are intent whatever the prompt length; one is
        # intent only on a focused prompt, and the length half of that gate
        # is checked directly because a repeated word stacks field weights
        # past the score floor.
        if overlap_n < 2 and (
            len(qtokens) > MAX_SINGLE_HIT_QLEN or score < SINGLE_HIT_FLOOR
        ):
            continue
        hits.append((score, overlap_n, row, _name(row)))
    hits.sort(key=lambda hit: (-hit[0], -hit[1], hit[3]))
    # Equal score AND overlap leaves only the alphabetical name to pick a winner.
    if hits:
        top = (hits[0][0], hits[0][1])
        if sum(1 for hit in hits if (hit[0], hit[1]) == top) >= TIE_SILENCE:
            return []
    return [
        {
            "name": name,
            "identifier": _field_text(row.get("identifier")),
            "type": _field_text(row.get("type")),
            "path": _path(row),
            "description": " ".join(_field_text(row.get("description")).split()),
            "invoke": _field_text(_meta(row).get("invoke")),
            "score": score,
            "overlap": overlap_n,
        }
        for score, overlap_n, row, name in hits
    ]


def render(matches: list[dict[str, Any]], harness: str = "cli") -> str:
    """The nudge text: short, best match first, and honest about how to load."""
    verb = HARNESS_VERBS.get(harness)
    head = "ARD RECOMMEND - catalog resources closest to THIS prompt, best match first."
    head += f" Load them with {verb} before answering:" if verb else " Read each one before you run it:"
    lines = [
        f"- {m['name']} ({m['path']}): {m['description'][:MAX_DESC_CHARS]}"
        for m in matches
    ]
    return (
        head
        + "\n"
        + "\n".join(lines)
        + "\nIf none of them actually fits, say so in one line and continue "
        "without loading any."
    )


def _state_dir(explicit: str | Path | None = None) -> Path:
    """Where per-session dedupe lives.

    `$ARD_RECOMMEND_STATE`, else the temp dir: a harness hook has no writable
    cwd it can count on, and losing the file costs one repeated nudge.
    """
    raw = explicit or os.environ.get("ARD_RECOMMEND_STATE")
    if raw:
        return Path(raw).expanduser()
    return Path(tempfile.gettempdir()) / "ard-kit-recommend"


def _state_path(state_dir: Path, harness: str, session: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:64] or "default"
    return state_dir / f"{harness}-{safe}.json"


def _load_seen(state_dir: Path, harness: str, session: str) -> list[str]:
    try:
        raw = _state_path(state_dir, harness, session).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return []
    seen = data.get("seen") if isinstance(data, dict) else None
    return [str(item) for item in seen] if isinstance(seen, list) else []


def _prune_state(state_dir: Path) -> None:
    """Age out session files: one per harness run, and nothing else sweeps them."""
    cutoff = time.time() - STATE_TTL_S
    for old in state_dir.iterdir():
        with contextlib.suppress(OSError):
            if old.stat().st_mtime < cutoff:
                old.unlink()


def _save_seen(state_dir: Path, harness: str, session: str, seen: list[str]) -> None:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        _prune_state(state_dir)
        _state_path(state_dir, harness, session).write_text(
            json.dumps({"seen": seen[-SEEN_CAP:], "ts": int(time.time())}),
            encoding="utf-8",
        )
    except OSError:
        pass  # a nudge is never worth failing a turn over


def recommend(
    prompt: str,
    catalog_path: str | Path | None = None,
    session: str = "default",
    harness: str = "cli",
    *,
    top_n: int = TOP_N,
    dedupe: bool = True,
    state_dir: str | Path | None = None,
    entry_type: str | None = SKILL_TYPE,
) -> str:
    """The nudge for one turn, or "" when there is nothing worth saying.

    Never raises: this sits on a harness's prompt path, where a missing catalog
    or one malformed row must cost the nudge and not the turn. The CLI reports
    those failures itself, before calling in.
    """
    prompt = (prompt or "").strip()
    if len(prompt) < MIN_PROMPT_CHARS:
        return ""
    try:
        path = Path(
            catalog_path or os.environ.get("ARD_CATALOG") or "ai-catalog.json"
        ).expanduser()
        matches = rank_prompt(load_catalog(path), prompt, entry_type=entry_type)
        if not matches:
            return ""
        if dedupe:
            directory = _state_dir(state_dir)
            seen = _load_seen(directory, harness, session)
            fresh = [m for m in matches if (m["identifier"] or m["name"]) not in seen]
            if not fresh:
                return ""
            _save_seen(
                directory,
                harness,
                session,
                seen + [(m["identifier"] or m["name"]) for m in fresh],
            )
            matches = fresh
        return render(matches[:top_n], harness)
    except Exception:  # noqa: BLE001 - the turn outranks the nudge
        return ""


def qoder_hook(
    catalog_path: str | Path | None = None,
    *,
    top_n: int = TOP_N,
    dedupe: bool = True,
) -> int:
    """UserPromptSubmit command hook: stdin JSON in, hookSpecificOutput out.

    Qoder validates a hook's stdout against a strict schema, so "nothing to say"
    is exactly `{}` - one extra key fails validation and costs the operator an
    error on every prompt.
    """
    raw = sys.stdin.read().replace("\ufeff", "")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    prompt = str(data.get("prompt") or "")
    session = str(
        data.get("session_id") or os.environ.get("QODER_SESSION_ID") or "default"
    )
    text = recommend(
        prompt, catalog_path, session, "qoder", top_n=top_n, dedupe=dedupe
    )
    out: dict[str, Any] = {}
    if text:
        out["hookSpecificOutput"] = {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": text,
        }
    sys.stdout.write(json.dumps(out))
    return 0


@contextlib.contextmanager
def hook_budget(budget: float = HOOK_BUDGET_S):
    """Hard ceiling on a hook run: die printing `{}` rather than hang the turn.

    ponytail: SIGALRM is POSIX-only. On Windows there is no in-process ceiling,
    so the harness's own hook timeout is the guard - it abandons a slow hook,
    which is the same outcome minus our clean `{}`.
    """
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def _bail(signum, frame):  # noqa: ANN001, ARG001
        sys.stdout.write("{}")
        sys.stdout.flush()
        os._exit(0)

    signal.signal(signal.SIGALRM, _bail)
    signal.setitimer(signal.ITIMER_REAL, budget)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def main(argv: list[str] | None = None) -> int:
    """CLI: 0 = answered (nudge printed or deliberately silent), 2 = bad input."""
    parser = argparse.ArgumentParser(
        prog="ard-recommend",
        description="Rank the catalog against one prompt and print a short "
        "load-list; --hook qoder speaks the UserPromptSubmit protocol instead.",
    )
    parser.add_argument(
        "--catalog",
        default=os.environ.get("ARD_CATALOG", "ai-catalog.json"),
        help="Каталог: $ARD_CATALOG или ai-catalog.json по умолчанию.",
    )
    parser.add_argument("--prompt", help="Текст запроса; без флага читается stdin.")
    parser.add_argument(
        "--type",
        choices=tuple(TYPES),
        default="skill",
        help="Какой тип записей ранжировать (default: skill).",
    )
    parser.add_argument(
        "--harness",
        choices=("cli", *sorted(HARNESS_VERBS)),
        default="cli",
        help="Чем грузить ресурс в тексте подсказки (default: cli).",
    )
    parser.add_argument(
        "--session", default="default", help="Ключ сессии для дедупа подсказок."
    )
    parser.add_argument("--top", type=int, default=TOP_N, help=f"Строк в подсказке (default {TOP_N}).")
    parser.add_argument(
        "--json", action="store_true", help="Ранжированные строки вместо текста подсказки."
    )
    parser.add_argument(
        "--no-dedupe", action="store_true", help="Повторять подсказку в той же сессии."
    )
    parser.add_argument(
        "--hook",
        choices=("qoder",),
        help="Режим хука: stdin JSON -> stdout hookSpecificOutput, молчание = {}.",
    )
    args = parser.parse_args(argv)

    if args.hook == "qoder":
        with hook_budget():
            return qoder_hook(args.catalog, top_n=args.top, dedupe=not args.no_dedupe)

    # Same door check as every other CLI here: a POSIX --catalog resolves under
    # the system drive on Windows instead of failing.
    path_error = guard_posix_paths({"catalog": args.catalog})
    if path_error:
        print(f"ERROR: {path_error}", file=sys.stderr)
        return 2
    catalog_path = Path(args.catalog).expanduser().resolve()
    if not catalog_path.is_file():
        print(f"ERROR: catalog not found: {catalog_path}", file=sys.stderr)
        return 2

    prompt = args.prompt if args.prompt is not None else sys.stdin.read()
    entry_type = TYPES[args.type]
    if args.json:
        try:
            rows = rank_prompt(load_catalog(catalog_path), prompt, entry_type=entry_type)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        sys.stdout.write(json.dumps(rows[: args.top], ensure_ascii=False, indent=2) + "\n")
        return 0

    text = recommend(
        prompt,
        catalog_path,
        args.session,
        args.harness,
        top_n=args.top,
        dedupe=not args.no_dedupe,
        entry_type=entry_type,
    )
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

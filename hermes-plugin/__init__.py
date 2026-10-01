"""Hermes directory-plugin adapter for the prompt-ranked catalog nudge.

Hermes loads a folder dropped at `.hermes/plugins/<name>`, reads `plugin.yaml`
and calls `register(ctx)`. Everything that ranks resources lives in
`ard_kit.recommend`; this file is the wiring, and it is deliberately thin.

The package is not installed into the agent's venv - the plugin folder is a
symlink into a checkout - so the product root goes on sys.path here instead of
adding a dependency to a runtime we do not own.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

_MARKER = Path("ard_kit") / "__init__.py"


def _product_root() -> Path | None:
    """Nearest ancestor of this file that holds the `ard_kit` package.

    `$ARD_KIT_ROOT` wins for hosts that put the plugin somewhere else. None
    means "no checkout in sight", and callers must stay silent on it:
    `hermes plugins doctor` copies this folder into a throwaway HERMES_HOME,
    where nothing above it is the product, and that gate only inspects wiring.

    ponytail: walked once at import, no cache beyond sys.path itself. A host
    that moved the checkout under a live process needs a reload anyway.
    """
    override = os.environ.get("ARD_KIT_ROOT")
    if override:
        root = Path(override).expanduser()
        return root if (root / _MARKER).is_file() else None
    for parent in Path(__file__).resolve().parents:
        if (parent / _MARKER).is_file():
            return parent
    return None


_ROOT = _product_root()
if _ROOT is not None and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def pre_llm_call(
    session_id: str = "", user_message: str = "", **_: Any
) -> dict[str, str] | None:
    """Rank the catalog against THIS turn and nudge once per resource.

    Returning None leaves the turn byte-identical. Hermes injects `context`
    into the user message, not the system prompt, so a nudge costs no prompt
    cache. `recommend()` never raises, dedupes per session, and reads the
    catalog from `$ARD_CATALOG`.

    ponytail: only the current message is ranked, not `conversation_history`.
    A hook that re-ranked the whole transcript every turn would pay for text
    it already nudged about; upgrading means threading the last ranked message
    through the session state in `ard_kit.recommend`.
    """
    try:  # lazy: registration must survive a host with no checkout above it
        from ard_kit.recommend import recommend
    except ImportError:
        return None
    text = recommend(
        str(user_message or ""),
        session=str(session_id or "") or "default",
        harness="hermes",
    )
    return {"context": text} if text else None


def register(ctx: Any) -> None:
    ctx.register_hook("pre_llm_call", pre_llm_call)

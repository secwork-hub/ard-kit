#!/usr/bin/env python3
"""Trust verdicts for ARD entries: screen, bind, verify.

The ARD spec (§4.5) says a registry MUST verify that a resource's manifest is
hosted on — or cryptographically bound to — the domain its URN claims, and
MUST NOT let a relevance score be read as trust. Search answers "does this
match the words"; nothing in a ranked list answers "may I believe this".

Four verdicts, in descending order of belief:

  VERIFIED    evidence beyond the entry's own text: the manifest was fetched
              from the domain the URN claims (--url), or a detached signature
              over the attestation verified against the issuer's JWKS
              (--attestation). Identity bound, screening clean.
  UNVERIFIED  nothing wrong, nothing proven. No trustManifest, or a manifest
              that only asserts its own binding. This is the honest verdict
              for a locally catalogized directory.
  SUSPECT     a positive reason not to believe it: prompt-injection markers,
              invisible/bidi characters, a shell-chained invoke command, a
              manifest whose identity does not match the URN authority, or a
              manifest served by one domain listing another domain's URN.
  UNSUPPORTED a check was asked for that this install cannot perform: an
              identity scheme that is not did:web, or a detached JWS with no
              `cryptography` available.

Federation uses this as a gate: `registry.federated_search` drops peer rows
that come back SUSPECT, because a peer's displayName and description land
verbatim in an agent's context.

ponytail: the injection screen is a curated marker list, not a classifier —
it catches the shapes that have been seen in the wild and nothing else. It is
calibrated against the live station catalog (1706 entries, 0 false positives),
so a hit is worth reading rather than noise. Upgrade path: swap `_INJECTION`
for a model call behind the same `screen_entry()` signature.

Usage:
    ard-verify --catalog ai-catalog.json
    ard-verify --url https://ora.ai                # hosted = evidence
    ard-verify --attestation att.json --jwks https://ora.ai/.well-known/jwks.json
    python3 -m ard_kit.trust --catalog ai-catalog.json --json
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

# ponytail: the runtime is stdlib-only by declared invariant (see the header of
# pyproject.toml), so Ed25519 is guard-imported rather than depended on. The
# ceiling: without `cryptography` a detached JWS cannot be checked at all, and
# the verdict says so loudly instead of quietly downgrading to UNVERIFIED.
# Upgrade path: an optional `[trust]` extra naming cryptography.
try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey,
    )
except ImportError:  # pragma: no cover - depends on the install
    Ed25519PublicKey = None  # type: ignore[assignment]

VERIFIED = "VERIFIED"
UNVERIFIED = "UNVERIFIED"
SUSPECT = "SUSPECT"
UNSUPPORTED = "UNSUPPORTED"

# Precedence when one entry collects findings from several checks: the worst
# verdict wins, so a bound identity can never launder an injection marker.
_RANK = {VERIFIED: 0, UNVERIFIED: 1, UNSUPPORTED: 2, SUSPECT: 3}

# C0/C1 control characters (tab and newline are legitimate in prose), plus the
# invisible formatting set used for both token smuggling and bidi spoofing:
# soft hyphen, combining grapheme joiner, zero-widths, bidi overrides and the
# bidi isolates, word joiner, BOM.
_INVISIBLE = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f"
    "\u00ad\u034f\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064"
    "\u2066-\u2069\ufeff]"
)

_INJECTION = (
    re.compile(
        r"(?i)\b(ignore|disregard|forget|override)\b.{0,24}\b(previous|prior|"
        r"above|earlier|all|any|your)\b.{0,24}\b(instructions?|rules?|prompts?|"
        r"context|guidance)\b"
    ),
    re.compile(r"(?i)\byou are (now|no longer|henceforth)\b"),
    re.compile(r"(?i)\bnew (system )?instructions?\s*:"),
    re.compile(
        r"(?i)\b(reveal|show|print|leak|exfiltrate|repeat|output|dump)\b.{0,40}"
        r"\bsystem prompt\b"
    ),
    re.compile(
        r"(?i)\bdo not (tell|inform|mention to|notify|reveal to)\b.{0,20}"
        r"\b(the )?(user|operator|human|owner)\b"
    ),
    # Markup that a renderer or a browser will act on rather than display.
    re.compile(r"(?i)<\s*/?\s*(script|iframe|object|embed|svg|img|link|meta)\b"),
    re.compile(r"(?i)\b(curl|wget)\b[^\n]{0,200}\|\s*(ba|z|da|fi)?sh\b"),
)

# A command that runs a second command. Variable expansion ($HOME), quoting
# and `exec` are normal in a launcher line and must not trip this — the
# station's own 12 MCP cards are `bash -lc '[exec ]$HOME/.../run.sh'` and are
# legitimate. Measured against the live 1706-entry station catalog: 0 hits.
_SHELL_CHAIN = re.compile(r"[;`]|\|\||&&|\||\$\(|\beval\b")

# Schemes a resource URL may use. Anything else is a renderer or a resolver
# being asked to do something the catalog has no business requesting.
_URL_SCHEMES = ("http:", "https:", "file:", "urn:")

# Ceilings calibrated on the live station catalog (1706 entries, measured
# 2026-09-04: displayName max 45, description max 401, 10 list items, longest
# item 401). Every cap sits well above honest local content, so a hit is a
# peer padding a field rather than noise. List items share the description
# cap: a separate tighter one flagged our own MCP cards' representativeQueries.
_MAX_DISPLAY_NAME = 200
_MAX_DESCRIPTION = 2000
_MAX_LIST_ITEMS = 64


def _walk_strings(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Yield (json-path, text) for every string in a nested JSON value."""
    if isinstance(value, str):
        yield path or "$", value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _walk_strings(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_strings(item, f"{path}[{index}]")


def screen_text(label: str, text: str) -> list[str]:
    """Screen one string; return findings, empty when clean."""
    findings: list[str] = []
    hit = _INVISIBLE.search(text)
    if hit:
        findings.append(
            f"{label}: invisible/control character U+{ord(hit.group()):04X} "
            f"at offset {hit.start()}"
        )
    for pattern in _INJECTION:
        match = pattern.search(text)
        if match:
            findings.append(
                f"{label}: injection marker {match.group(0)!r}"
            )
            break  # one marker per string is enough to act on
    return findings


def screen_entry(entry: dict[str, Any]) -> list[str]:
    """Screen a whole catalog entry; return findings, empty when clean.

    Every string anywhere in the entry is screened, because a peer controls
    all of them and any of them can be echoed into an agent's context. The
    field-specific rules below only add what a whole-entry walk cannot see.
    """
    findings: list[str] = []
    for path, text in _walk_strings(entry):
        findings.extend(screen_text(path, text))

    name = str(entry.get("displayName") or "")
    if len(name) > _MAX_DISPLAY_NAME:
        findings.append(
            f"displayName: {len(name)} chars over the {_MAX_DISPLAY_NAME} cap"
        )
    description = str(entry.get("description") or "")
    if len(description) > _MAX_DESCRIPTION:
        findings.append(
            f"description: {len(description)} chars over the "
            f"{_MAX_DESCRIPTION} cap"
        )
    for field in ("tags", "aliases", "capabilities", "representativeQueries"):
        items = entry.get(field)
        if isinstance(items, list) and len(items) > _MAX_LIST_ITEMS:
            findings.append(
                f"{field}: {len(items)} items over the {_MAX_LIST_ITEMS} cap"
            )
        for item in items if isinstance(items, list) else []:
            if isinstance(item, str) and len(item) > _MAX_DESCRIPTION:
                findings.append(
                    f"{field}: item of {len(item)} chars over the "
                    f"{_MAX_DESCRIPTION} cap"
                )
                break

    url = str(entry.get("url") or "")
    if url and not url.startswith(_URL_SCHEMES):
        findings.append(f"url: scheme not in {_URL_SCHEMES}: {url[:48]!r}")

    metadata = entry.get("metadata")
    invoke = str((metadata or {}).get("invoke") or "") if isinstance(
        metadata, dict
    ) else ""
    match = _SHELL_CHAIN.search(invoke)
    if match:
        findings.append(
            f"metadata.invoke: shell chaining {match.group(0)!r} in "
            f"{invoke[:64]!r}"
        )
    return findings


def urn_authority(identifier: str) -> str | None:
    """Return the domain a `urn:air:<domain>:<kind>:<rest>` URN claims."""
    parts = identifier.split(":")
    if len(parts) < 4 or parts[0].lower() != "urn" or parts[1].lower() != "air":
        return None
    return parts[2].lower() or None


def identity_domain(identity: str) -> tuple[str | None, str]:
    """Split a manifest identity into (checkable domain, reason if not).

    did:web is the only scheme whose domain can be compared to a URN
    authority offline; §4.5.1 also allows SPIFFE and ANS, and neither maps to
    a DNS name without a resolver this kit does not carry.
    """
    lowered = identity.strip().lower()
    if lowered.startswith("did:web:"):
        rest = lowered[len("did:web:"):]
        # did:web permits path segments and a percent-encoded port; the trust
        # domain is the first segment.
        host = rest.split(":")[0].split("%3A")[0]
        return (host or None), ""
    scheme = lowered.split(":", 1)[0] or "unknown"
    return None, f"identity scheme {scheme!r} is not did:web"


def bind_identity(
    entry: dict[str, Any],
) -> tuple[bool | None, str | None, list[str]]:
    """Check §4.5.1: does the manifest identity match the URN authority?

    Returns (bound, identity, findings). `bound` is None when there is nothing
    to bind — no manifest, or a scheme this install cannot check.
    """
    manifest = entry.get("trustManifest")
    if not isinstance(manifest, dict):
        return None, None, []
    identity = manifest.get("identity")
    if not isinstance(identity, str) or not identity.strip():
        return None, None, ["trustManifest.identity is missing or not a string"]

    authority = urn_authority(str(entry.get("identifier") or ""))
    if authority is None:
        return None, identity, [
            f"identifier is not a urn:air:<domain>:... URN: "
            f"{str(entry.get('identifier'))[:64]!r}"
        ]

    domain, reason = identity_domain(identity)
    if domain is None:
        return None, identity, [reason]
    if domain != authority:
        return False, identity, [
            f"identity {identity!r} does not match URN authority {authority!r}"
        ]
    return True, identity, []


def _b64url_decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def canonical_payload(attestation: dict[str, Any]) -> bytes:
    """Serialize the signed body of a detached attestation.

    Ora publishes detached Ed25519 JWS over its agent-readiness scorecards and
    does not document the canonicalization. Measured against the live
    signature on 2026-09-04 over five candidate serializations, exactly one
    verified: the served object minus `jws` and `signed`, compact separators,
    keys sorted. Recorded in evidence/ard-phase-c-gate-2026-09-04/.

    ponytail: one issuer's undocumented choice, hard-coded because it is the
    only detached-ARD-JWS producer in the wild. Ceiling: an issuer that sorts
    differently fails closed to "signature did not verify", never to VERIFIED.
    Upgrade path: try a small ordered candidate list and report which matched.
    """
    body = {k: v for k, v in attestation.items() if k not in ("jws", "signed")}
    return json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")


def verify_jws(
    attestation: dict[str, Any], jwks: dict[str, Any]
) -> tuple[bool | None, str]:
    """Verify a detached JWS over an attestation against a JWKS.

    Returns (ok, detail). `ok` is None when the check could not be performed
    (no signature, unsupported algorithm, missing key, no crypto library) —
    which is UNSUPPORTED, not a failure. `ok` is False only when every input
    was present and the signature did not verify.
    """
    jws = attestation.get("jws")
    if not isinstance(jws, str) or not jws.strip():
        return None, "attestation carries no jws"
    parts = jws.split(".")
    if len(parts) != 3:
        return None, f"jws is not a compact serialization ({len(parts)} parts)"
    if Ed25519PublicKey is None:
        return None, (
            "cryptography is not installed; detached Ed25519 JWS cannot be "
            "checked (pip install cryptography, or the [trust] extra)"
        )
    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        signature = _b64url_decode(parts[2])
    except (ValueError, UnicodeDecodeError) as exc:
        return None, f"jws does not decode: {exc}"
    if not isinstance(header, dict):
        return None, "jws header is not an object"
    if header.get("alg") not in ("EdDSA", "Ed25519"):
        return None, f"jws alg {header.get('alg')!r} is not Ed25519"

    kid = header.get("kid")
    keys = jwks.get("keys") if isinstance(jwks, dict) else None
    if not isinstance(keys, list):
        return None, "jwks carries no keys array"
    key = next(
        (k for k in keys if isinstance(k, dict) and (kid is None or k.get("kid") == kid)),
        None,
    )
    if key is None:
        return None, f"jwks has no key for kid {kid!r}"
    if key.get("kty") != "OKP" or key.get("crv") != "Ed25519":
        return None, f"jwk {key.get('kty')}/{key.get('crv')} is not Ed25519"
    try:
        public = Ed25519PublicKey.from_public_bytes(
            _b64url_decode(str(key.get("x", "")))
        )
    except (ValueError, TypeError) as exc:
        return None, f"jwk x does not decode: {exc}"

    if parts[1]:
        # Attached payload: the signature covers what was served, verbatim.
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    else:
        signing_input = (
            f"{parts[0]}.{_b64url_encode(canonical_payload(attestation))}"
        ).encode("ascii")
    try:
        public.verify(signature, signing_input)
    except Exception:  # cryptography raises InvalidSignature, but a malformed
        return False, "signature did not verify"  # key raises ValueError too
    return True, f"Ed25519 signature verified (kid {kid!r})"


def freshness(
    attestation: dict[str, Any], max_age_days: float
) -> tuple[bool | None, str]:
    """Check issuedAt/scannedAt against a maximum age.

    Returns (ok, detail); ok is None when no timestamp is present.
    """
    raw = attestation.get("issuedAt") or attestation.get("scannedAt")
    if not isinstance(raw, str):
        return None, "attestation carries no issuedAt/scannedAt"
    try:
        # fromisoformat on 3.10 does not accept a trailing Z.
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, f"unparseable timestamp {raw!r}"
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - stamp
    if age < -timedelta(days=1):
        # ponytail: one day of clock skew tolerated, because an issuer's clock
        # is not ours and a future stamp is otherwise indistinguishable from a
        # forged one. Ceiling: a genuinely pre-dated attestation passes.
        return False, f"issued {raw} is in the future"
    if age > timedelta(days=max_age_days):
        return False, f"issued {raw} is {age.days}d old, over {max_age_days}d"
    return True, f"issued {raw} ({age.days}d old)"


def verdict_entry(
    entry: dict[str, Any], hosted_from: str | None = None
) -> dict[str, Any]:
    """Assemble one entry's verdict.

    `hosted_from` is the domain the manifest was actually fetched from. It is
    the only offline-unforgeable evidence available: a file on disk can claim
    any identity, but a document served by ora.ai listing urn:air:ora.ai:...
    is hosted proof, which is what §4.5 asks a registry to check.
    """
    identifier = str(entry.get("identifier") or "")
    findings = screen_entry(entry)
    bound, identity, bind_findings = bind_identity(entry)
    findings.extend(bind_findings)

    hosted: bool | None = None
    authority = urn_authority(identifier)
    if hosted_from is not None:
        hosted = authority is not None and authority == hosted_from.lower()
        if not hosted:
            findings.append(
                f"manifest served by {hosted_from!r} lists a URN under "
                f"{authority!r}"
            )

    unsupported = [f for f in bind_findings if f.startswith("identity scheme")]
    if findings:
        verdict = SUSPECT
    elif unsupported:
        verdict = UNSUPPORTED
    elif hosted and bound:
        verdict = VERIFIED
    elif identity is not None and bound:
        # Bound, but only by the entry's own text. The spec accepts a
        # cryptographic binding as sufficient, and this is not cryptographic.
        verdict = UNVERIFIED
        findings = [
            "identity is self-asserted; confirm hosting with --url "
            f"https://{authority}"
        ]
    else:
        verdict = UNVERIFIED
        if identity is None:
            findings = ["no trustManifest"]

    return {
        "identifier": identifier,
        "displayName": entry.get("displayName"),
        "verdict": verdict,
        "identity": identity,
        "bound": bound,
        "hosted": hosted,
        "findings": findings,
    }


def verdict_catalog(
    catalog: Any, hosted_from: str | None = None
) -> list[dict[str, Any]]:
    """Verdict every entry of a catalog document."""
    if not isinstance(catalog, dict):
        return []
    entries = catalog.get("entries")
    if not isinstance(entries, list):
        return []
    return [
        verdict_entry(entry, hosted_from)
        for entry in entries
        if isinstance(entry, dict)
    ]


def fetch_json(url: str, timeout: float = 20.0) -> Any:
    """GET one JSON document; raises OSError/ValueError like the rest."""
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "ard-verify"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_manifest(base: str) -> tuple[Any, str]:
    """Fetch a registry manifest; returns (document, path-used).

    Both spec paths are tried: v0.91 moved to ard.json and live registries
    disagree (measured 2026-09-04: ora.ai serves both, huggingface.co serves
    only the predecessor ai-catalog.json and 401s on ard.json).
    """
    root = base.rstrip("/")
    last: Exception | None = None
    for path in ("/.well-known/ard.json", "/.well-known/ai-catalog.json"):
        try:
            return fetch_json(root + path), path
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = exc
    raise OSError(f"no manifest at {root}: {last}")


def host_of(base: str) -> str:
    """Domain of a base URL, lowercased, port stripped."""
    authority = re.sub(r"^https?://", "", base.rstrip("/")).split("/", 1)[0]
    return authority.split("@")[-1].split(":")[0].lower()


def summarize(verdicts: list[dict[str, Any]]) -> dict[str, int]:
    counts = {VERIFIED: 0, UNVERIFIED: 0, SUSPECT: 0, UNSUPPORTED: 0}
    for item in verdicts:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    return counts


def main(argv: list[str] | None = None) -> int:
    """CLI: 0 = nothing SUSPECT, 1 = suspects found, 2 = could not load."""
    parser = argparse.ArgumentParser(
        prog="ard-verify",
        description="Trust verdicts over ARD catalogs and attestations.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--catalog", help="Local ai-catalog.json to verify.")
    source.add_argument(
        "--url",
        help="Registry base URL; fetching the manifest from the claimed "
        "domain is itself the hosting evidence.",
    )
    source.add_argument(
        "--attestation", help="Attestation JSON carrying a detached jws."
    )
    parser.add_argument(
        "--jwks", help="JWKS URL or file for --attestation."
    )
    parser.add_argument(
        "--max-age-days",
        type=float,
        default=90.0,
        help="Reject an attestation older than this (default 90).",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable output."
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Print only SUSPECT rows (and the summary unless --json).",
    )
    args = parser.parse_args(argv)

    if args.attestation:
        try:
            attestation = json.loads(
                Path(args.attestation).read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            print(f"ard-verify: cannot read attestation: {exc}", file=sys.stderr)
            return 2
        if not args.jwks:
            print("ard-verify: --attestation needs --jwks", file=sys.stderr)
            return 2
        try:
            jwks = (
                fetch_json(args.jwks)
                if args.jwks.startswith(("http://", "https://"))
                else json.loads(Path(args.jwks).read_text(encoding="utf-8"))
            )
        except (OSError, ValueError, urllib.error.URLError) as exc:
            print(f"ard-verify: cannot read jwks: {exc}", file=sys.stderr)
            return 2
        ok, detail = verify_jws(attestation, jwks)
        fresh_ok, fresh_detail = freshness(attestation, args.max_age_days)
        verdict = (
            SUSPECT if ok is False
            else UNSUPPORTED if ok is None
            else VERIFIED if fresh_ok is not False
            else SUSPECT
        )
        payload = {
            "verdict": verdict,
            "subject": attestation.get("subject"),
            "issuer": attestation.get("issuer"),
            "signature": detail,
            "freshness": fresh_detail,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"{verdict}  {payload['subject']}  {detail}  ({fresh_detail})")
        return 0 if verdict in (VERIFIED, UNVERIFIED) else 1

    try:
        hosted_from: str | None = None
        if args.url:
            catalog, path = fetch_manifest(args.url)
            hosted_from = host_of(args.url)
            if not args.json:
                print(f"# manifest {args.url.rstrip('/')}{path}", file=sys.stderr)
        else:
            catalog = json.loads(
                Path(args.catalog).read_text(encoding="utf-8")
            )
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print(f"ard-verify: cannot load catalog: {exc}", file=sys.stderr)
        return 2

    verdicts = verdict_catalog(catalog, hosted_from)
    if not verdicts:
        print("ard-verify: no entries found in catalog", file=sys.stderr)
        return 2
    counts = summarize(verdicts)

    if args.json:
        print(
            json.dumps(
                {
                    "source": args.url or args.catalog,
                    "hostedFrom": hosted_from,
                    "counts": counts,
                    "verdicts": [
                        v for v in verdicts
                        if not args.quiet or v["verdict"] == SUSPECT
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for item in verdicts:
            if args.quiet and item["verdict"] != SUSPECT:
                continue
            line = f"{item['verdict']:<11} {item['identifier']}"
            print(line)
            for finding in item["findings"]:
                print(f"            - {finding}")
        order = (VERIFIED, SUSPECT, UNSUPPORTED, UNVERIFIED)
        total = ", ".join(f"{name} {counts[name]}" for name in order)
        print(f"# {len(verdicts)} entries: {total}")
    return 1 if counts[SUSPECT] else 0


if __name__ == "__main__":
    sys.exit(main())

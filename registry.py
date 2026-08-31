#!/usr/bin/env python3
"""Minimal self-hosted ARD (Agentic Resource Discovery) registry.

Serves an ai-catalog.json produced by catalogize.py over the two surfaces
the ARD spec defines:

  - static manifest:  GET  /.well-known/ai-catalog.json
  - dynamic search:   POST /search   {"query": {"text": ..., "filter": {...}}}
  - explore:          POST /explore  -> 501 (spec allows non-federating opt-out)

Search is a stdlib token-overlap scorer over displayName, description, tags,
aliases and representativeQueries. The catalog file is re-read on every
request, so re-running catalogize.py is picked up without a restart.

Federation (--upstreams): with `federation != "none"` in the request, the
query fans out to upstream ARD registries and merges their results
(fail-soft per upstream). The manifest also advertises this registry itself
as an application/ai-registry+json entry so peers can discover its search URL.

This is a faithful rebuild of the station's original legacy registry script
(which served the internal tools catalog on 127.0.0.1:8080 and was lost in
a workspace cleanup), aligned to the public spec instead of the private
/ard-search shape it predated.

ponytail: scorer is naive token overlap, O(n) per query — fine up to thousands
of entries; upgrade path is an inverted index or embeddings.

Usage:
    python registry.py --catalog ai-catalog.json --host 127.0.0.1 --port 8080 \
        --domain scripts.local --upstreams https://peer.example.com
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset("a an and for of on the to with".split())


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS}


def score_entry(entry: dict[str, Any], query_tokens: set[str]) -> float:
    """Score an entry against query tokens; higher = better match."""
    fields = [
        (entry.get("displayName", ""), 3.0),
        (entry.get("description", ""), 2.0),
        (" ".join(entry.get("aliases", [])), 2.0),
        (" ".join(entry.get("tags", [])), 2.0),
        (" ".join(entry.get("representativeQueries", [])), 1.5),
    ]
    score = 0.0
    for text, weight in fields:
        hit = query_tokens & _tokens(text)
        score += weight * len(hit) / max(len(query_tokens), 1)
    return round(score, 4)


def search_catalog(
    catalog: dict[str, Any],
    text: str,
    type_filter: list[str] | None,
    page_size: int,
) -> list[dict[str, Any]]:
    qtokens = _tokens(text)
    results = []
    for entry in catalog.get("entries", []):
        if type_filter and entry.get("type") not in type_filter:
            continue
        s = score_entry(entry, qtokens) if qtokens else 0.0
        if qtokens and s <= 0:
            continue
        results.append((s, entry))
    results.sort(key=lambda pair: pair[0], reverse=True)
    # ponytail: raw weight sum can exceed 1.0 when a query hits several
    # fields; the spec only fixes the 0-100 band, so we clamp instead of
    # calibrating. Add per-field normalization if scores feel saturated.
    return [
        {"score": min(100, round(100 * s)), **entry}
        for s, entry in results[: max(1, min(page_size, 100))]
    ]


def federated_search(
    upstreams: list[str],
    text: str,
    type_filter: list[str] | None,
    page_size: int,
) -> list[dict[str, Any]]:
    """Fan the query out to peer registries; fail-soft per upstream."""
    merged: list[dict[str, Any]] = []
    query = {"text": text}
    if type_filter:
        query["filter"] = {"type": type_filter}
    body = json.dumps({"query": query, "pageSize": page_size}).encode("utf-8")
    for base in upstreams:
        url = base.rstrip("/") + "/search"
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError):
            continue
        for result in payload.get("results", []):
            merged.append({**result, "source": base.rstrip("/")})
    return merged


def registry_entry(domain: str, public_url: str) -> dict[str, Any]:
    """Self-advert so peers can discover this registry's search base URL."""
    return {
        "@context": "https://agenticresourcediscovery.org/context/v1",
        "identifier": f"urn:air:{domain}:registry:ard-kit",
        "displayName": "ard-kit registry",
        "description": "Self-hosted ARD registry over locally catalogized scripts.",
        "type": "application/ai-registry+json",
        "url": public_url.rstrip("/") + "/search",
    }


def load_catalog(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def make_handler(
    catalog_path: Path,
    domain: str,
    public_url: str,
    upstreams: list[str],
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 — http.server API
            if self.path in ("/.well-known/ai-catalog.json", "/ai-catalog.json"):
                try:
                    catalog = load_catalog(catalog_path)
                except (OSError, json.JSONDecodeError) as exc:
                    self._send(500, {"error": f"catalog unreadable: {exc}"})
                    return
                catalog = {
                    **catalog,
                    "entries": [registry_entry(domain, public_url)]
                    + catalog.get("entries", []),
                    "totalEntries": catalog.get("totalEntries", 0) + 1,
                }
                self._send(200, catalog)
            elif self.path in ("/", "/health"):
                self._send(200, {"status": "ok", "catalog": str(catalog_path)})
            else:
                self._send(404, {"error": "not found"})

        def _read_request(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", 0))
                return json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                return None

        def do_POST(self) -> None:  # noqa: N802 — http.server API
            if self.path == "/explore":
                # Spec: registries MAY decline explore; 501 says so.
                self._send(501, {"error": "explore not implemented"})
                return
            if self.path != "/search":
                self._send(404, {"error": "not found"})
                return
            req = self._read_request()
            if req is None:
                self._send(400, {"error": "invalid JSON body"})
                return
            query = req.get("query") or {}
            text = str(query.get("text", "")).strip()
            if not text:
                self._send(400, {"error": "query.text is required"})
                return
            try:
                catalog = load_catalog(catalog_path)
            except (OSError, json.JSONDecodeError) as exc:
                self._send(500, {"error": f"catalog unreadable: {exc}"})
                return
            type_filter = (query.get("filter") or {}).get("type")
            page_size = int(req.get("pageSize", 10))
            results = search_catalog(catalog, text, type_filter, page_size)
            if upstreams and str(req.get("federation", "auto")) != "none":
                results.extend(
                    federated_search(upstreams, text, type_filter, page_size)
                )
            results.sort(key=lambda r: r.get("score", 0), reverse=True)
            self._send(
                200,
                {
                    "query": {"text": text},
                    "results": results[: max(1, min(page_size, 100))],
                    "totalResults": len(results),
                },
            )

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"{self.address_string()} {fmt % args}", file=sys.stderr)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Minimal self-hosted ARD registry over an ai-catalog.json.",
    )
    parser.add_argument(
        "--catalog",
        default="ai-catalog.json",
        help="Catalog file produced by catalogize.py (default: ./ai-catalog.json).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address.")
    parser.add_argument("--port", type=int, default=8080, help="Bind port.")
    parser.add_argument(
        "--domain",
        default="localhost",
        help="Publisher domain embedded in the self-advert identifier.",
    )
    parser.add_argument(
        "--public-url",
        default=None,
        help="Externally reachable base URL (default: http://<host>:<port>).",
    )
    parser.add_argument(
        "--upstreams",
        default="",
        help="Comma-separated peer ARD registry base URLs to federate with.",
    )
    args = parser.parse_args()

    public_url = args.public_url or f"http://{args.host}:{args.port}"
    upstreams = [u for u in (u.strip() for u in args.upstreams.split(",")) if u]

    catalog_path = Path(args.catalog)
    if not catalog_path.exists():
        print(
            f"WARNING: catalog not found: {catalog_path} "
            "(requests will 500 until catalogize.py runs)",
            file=sys.stderr,
        )

    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(catalog_path, args.domain, public_url, upstreams),
    )
    print(f"ARD registry on http://{args.host}:{args.port} (catalog: {catalog_path})")
    print(f"  manifest: GET  /.well-known/ai-catalog.json")
    print(f"  search:   POST /search   (upstreams: {upstreams or 'none'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

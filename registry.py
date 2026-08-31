#!/usr/bin/env python3
"""Minimal self-hosted ARD (Agentic Resource Discovery) registry.

Serves an ai-catalog.json produced by catalogize.py over the two surfaces
the ARD spec defines:

  - static manifest:  GET  /.well-known/ai-catalog.json
  - dynamic search:   POST /search   {"query": {"text": ..., "filter": {...}}}

Search is a stdlib token-overlap scorer over displayName, description, tags,
aliases and representativeQueries. The catalog file is re-read on every
request, so re-running catalogize.py is picked up without a restart.

This is a faithful rebuild of the station's original legacy registry script
(which served the internal tools catalog on 127.0.0.1:8080 and was lost in
a workspace cleanup), aligned to the public spec instead of the private
/ard-search shape it predated.

ponytail: scorer is naive token overlap, O(n) per query — fine up to thousands
of entries; upgrade path is an inverted index or embeddings.

Usage:
    python registry.py --catalog ai-catalog.json --host 127.0.0.1 --port 8080
"""

from __future__ import annotations

import argparse
import json
import re
import sys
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
    return [
        {"score": s, **entry}
        for s, entry in results[: max(1, min(page_size, 100))]
    ]


def load_catalog(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def make_handler(catalog_path: Path) -> type[BaseHTTPRequestHandler]:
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
                    self._send(200, load_catalog(catalog_path))
                except (OSError, json.JSONDecodeError) as exc:
                    self._send(500, {"error": f"catalog unreadable: {exc}"})
            elif self.path in ("/", "/health"):
                self._send(200, {"status": "ok", "catalog": str(catalog_path)})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 — http.server API
            if self.path != "/search":
                self._send(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, json.JSONDecodeError):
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
            results = search_catalog(
                catalog,
                text,
                (query.get("filter") or {}).get("type"),
                int(req.get("pageSize", 10)),
            )
            self._send(
                200,
                {
                    "query": {"text": text},
                    "results": results,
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
    args = parser.parse_args()

    catalog_path = Path(args.catalog)
    if not catalog_path.exists():
        print(
            f"WARNING: catalog not found: {catalog_path} "
            "(requests will 500 until catalogize.py runs)",
            file=sys.stderr,
        )

    server = ThreadingHTTPServer((args.host, args.port), make_handler(catalog_path))
    print(f"ARD registry on http://{args.host}:{args.port} (catalog: {catalog_path})")
    print(f"  manifest: GET  /.well-known/ai-catalog.json")
    print(f"  search:   POST /search")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

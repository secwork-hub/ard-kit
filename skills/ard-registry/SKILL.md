---
name: ard-registry
description: Find existing tools/scripts by intent via the local ARD registry (discover, inspect, run, discard) before writing new tooling. Use when the task likely has an existing script, when asked about ARD catalogs or agentic resource discovery, or when catalogizing a new directory into ai-catalog.json.
---

# ARD registry (discover → inspect → run → discard)

ard-kit ships a stdlib-only ARD v0.91 registry (`ard_kit/registry.py`) and a
catalogizer (`ard_kit/catalogize.py`, also on PATH as `ard-registry` /
`ard-catalogize` via the plugin `bin/`). Serve a catalog, then query it
before writing new tooling.

## Connection

- Base URL: `$ARD_REGISTRY_URL` (default `http://127.0.0.1:8390`).
- Token: only when the registry was started with one. Set
  `ARD_REGISTRY_TOKEN`; never print or inline the token.
- Health check needs no auth: `curl -s "$ARD_REGISTRY_URL/health"`.

## 1. Discover — ranked summaries only

```bash
curl -s "${ARD_REGISTRY_URL:-http://127.0.0.1:8390}/search" \
  ${ARD_REGISTRY_TOKEN:+-H "Authorization: Bearer $ARD_REGISTRY_TOKEN"} \
  -H 'Content-Type: application/json' \
  -d '{"query": {"text": "enumerate subdomains passively"}, "pageSize": 5}'
```

Returns entries with `identifier` (URN), `displayName`, `description`,
`score` 0–100. Summaries are ephemeral — do not carry them across tasks.

## 2. Inspect — one URN at a time, only what you will actually run

```bash
curl -s "${ARD_REGISTRY_URL:-http://127.0.0.1:8390}/inspect?identifier=<urn-from-search>" \
  ${ARD_REGISTRY_TOKEN:+-H "Authorization: Bearer $ARD_REGISTRY_TOKEN"}
```

Returns the invoke command and parsed argparse arguments. 404 = unknown
URN, 501 = no sidecar (fall back to reading the script).

## 3. Run, then 4. Discard

Invoke via the returned command. Nothing mounts into your session; keep the
URN if you may reuse the tool, drop the payload otherwise.

## Catalogizing a new directory

```bash
ard-catalogize --dir <dir> --host myhost.example.com --output ai-catalog.json
# then (re)start the registry against the regenerated catalog
ard-registry --catalog ai-catalog.json --port 8390
```

## Notes

- Search is lexical token overlap, not semantic — try keywords as well as
  phrases.
- Always verify returned URNs with a live search; catalogs regenerate and
  example URNs in docs can go stale.

# ard-kit

Self-hosted [Agentic Resource Discovery (ARD)](https://agenticresourcediscovery.org/)
for local and private resources: catalog your own scripts/tools into an
`ai-catalog.json`, then serve it through the two surfaces the spec defines —
a static manifest at `/.well-known/ai-catalog.json` and a dynamic
`POST /search` endpoint.

ARD is the discovery layer that sits in front of MCP (tools), Skills
(instructions), and A2A (agents). It answers one question: *"what capability
can help with this task?"* — invocation stays with the resource's own
mechanism.

## Why this exists

This kit predates the public spec: the pieces started life (June 2026) inside
a private environment as a private `/ard search` integration — a catalogizer
that indexed a large pile of local scripts and a registry that served the internal
tools catalog on `127.0.0.1:8080`. When the ARD specification was announced
(HF blog: [Agentic Resource Discovery: Let agents search](https://huggingface.co/blog/agentic-resource-discovery-launch)),
the salvageable pieces were pulled out, generalized, and aligned to the
spec. The original registry server code was lost in a workspace cleanup;
`registry.py` here is a faithful rebuild against the public shape.

## Pieces

| File | Role |
|------|------|
| `catalogize.py` | Scans directories for `.py` scripts, extracts docstrings/keywords via AST, emits ARD entries into `ai-catalog.json`. Stdlib only. |
| `registry.py` | Minimal HTTP registry: serves the manifest and `POST /search` (token-overlap ranking), `POST /explore` (501 opt-out), optional `--upstreams` federation fan-out. Stdlib only. |
| `selfcheck.py` | End-to-end pipeline check: catalogize a temp dir, run search, assert ranking. |
| `systemd/ard-registry.service` | Unit template for running the registry as a user service. |

No dependencies beyond Python 3.10+ stdlib.

## Quickstart

```bash
# 1. Catalog your scripts (default scan dir: ./scripts)
python3 catalogize.py --dir scripts --host myhost.example.com

# 2. Serve it
python3 registry.py --catalog ai-catalog.json --port 8080

# 3. Search (the ARD registry API shape)
curl -s http://127.0.0.1:8080/search \
  -H 'Content-Type: application/json' \
  -d '{"query": {"text": "scan subdomains"}, "pageSize": 5}'

# 4. Static manifest (for crawlers / federation)
curl -s http://127.0.0.1:8080/.well-known/ai-catalog.json
```

Federate with peer registries — with `"federation": "auto"` (default) queries
fan out to `--upstreams` and results merge (peer entries carry a `source`
field and a clamped score); `"federation": "referrals"` returns the peers in
a `referrals` array instead; `"federation": "none"` stays local:

```bash
python3 registry.py --catalog ai-catalog.json --port 8080 \
  --upstreams https://peer.example.com --public-url https://me.example.com
```

Self-check the whole pipeline:

```bash
python3 selfcheck.py
```

## Entry shape

Each catalog entry carries the fields ARD consumers key on:

```json
{
  "@context": "https://agenticresourcediscovery.org/context/v1",
  "identifier": "urn:air:myhost.example.com:script:scripts:scan_subdomains",
  "displayName": "scan_subdomains",
  "description": "Enumerate subdomains via passive sources",
  "type": "application/vnd.ard-kit.script+json",
  "url": "file:///path/to/scripts/scan_subdomains.py",
  "tags": ["scan", "subdomains", "recon"],
  "aliases": ["scan_subdomains"],
  "representativeQueries": ["scan", "subdomains"],
  "metadata": { "invoke": "python3 scripts/scan_subdomains.py", ... }
}
```

Entries keep exactly one of `url`/`data` (spec §3.4) and scalar-only
`metadata` values, and the manifest envelope carries only
`specVersion`/`host`/`entries` — the shape the official
`ai-catalog.schema.json` validates.

The `type` media type is free-form per the spec — registries route consumers
by it (cf. HF Discover's `application/ai-skill` vs `application/mcp-server+json`).
Identifiers follow the spec's Appendix C form
(`urn:air:<publisher>:<namespace>:<name>`), and the served manifest prepends
a self-advert entry of type `application/ai-registry+json` so peers can
discover this registry's search base URL. Search results carry a `score` in
the spec's 0–100 relevance band (relevance only — ARD decouples trust into
the trust manifest, §5).

## Prior art / positioning

- [HF Discover](https://github.com/huggingface/hf-discover) — reference
  implementation over the Hugging Face Hub; federated, semantic search.
- [ARD spec](https://github.com/ards-project/ard-spec) — the standard itself
  (Apache-2.0).
- [monid.ai](https://monid.ai/docs/guide/quickstart-skill) — commercial take
  on the same pattern: a CLI/Skill teaching an agent to `discover → inspect →
  run` endpoints by intent. The difference: monid is a paid marketplace of
  third-party data endpoints behind an API key; ard-kit is the self-hosted,
  no-network, no-account version for resources you already own.

Known limitation: search here is lexical token overlap, not semantic ranking.
That is deliberate — zero dependencies, and good enough for a few thousand
private entries. The upgrade path is embeddings behind the same endpoint.

## License

MIT.

# After Hours — ard-kit

The resource-discovery member of the AMEOBIUS repository identity. The shared
layout follows opendaw-mcp and anti-slop-kit; the pale panel and directional
arrow distinguish discovery from audio and text-quality tooling.

## Identity

- Canvas: `#101113`; panel: `#dce3f1`.
- Primary type: `#f2f3ed`; secondary type: `#c3c9d5`.
- Type accent: `#a3bfff`; arrow: `#2449df`; rule: `#626b7b`.
- Font: Arial / Helvetica / system sans.
- The arrow is an identity mark, not a trust verdict, approval or measured result.

## Sources

| Source | Native size | Purpose |
|---|---|---|
| `assets/brand/readme-cover.svg` | 1600 × 560 | README cover |
| `assets/brand/avatar.svg` | 512 × 512 | Project-avatar source |
| `assets/brand/social-preview.svg` | 1280 × 640 | Social-preview source |

Export at native dimensions with an opaque background. Check the avatar at
32 and 64 pixels and with a circular crop. Keep versions, scores and test
counts out of permanent artwork. The existing `assets/icon.png` is preserved;
this change does not modify plugin manifests or application resources.

## README and settings

Keep the installation commands, trust limitations, authentication guidance,
original discovery model and technical reference intact. Run
`python3 selfcheck.py`; do not weaken tests or CI to accommodate prose.

Suggested description:

> Discover local tools with ARD: catalogize scripts, package commands, Skills and MCP configs; search and inspect over HTTP or MCP. Python standard library.

Topics: `agentic-resource-discovery`, `ai-agent`, `mcp`, `python`,
`developer-tools`, `service-discovery`, `stdlib-only`.

Project settings are applied separately from repository commits. This identity
does not change visibility, project name, URLs, license, runtime behavior or CI.

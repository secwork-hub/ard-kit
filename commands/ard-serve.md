---
description: Serve an ARD catalog (registry on 127.0.0.1:8390 by default)
argument-hint: [catalog.json] [port]
---

Serve the ARD catalog given as `$ARGUMENTS` (first token = catalog file,
default `ai-catalog.json`; optional second token = port, default `8390`):

1. Run: `ard-registry --catalog <file> --port <port>` (from the plugin:
   `python3 -m ard_kit.registry` with the same arguments). If a token is required,
   pass it via `ARD_REGISTRY_TOKEN` in the environment — never on argv.
2. Wait for `/health` to answer, then confirm with one unauthenticated
   health check and report the bind address.

The systemd template in `systemd/ard-registry.service` is the reference for
a persistent deployment.

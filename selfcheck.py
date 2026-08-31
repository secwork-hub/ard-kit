#!/usr/bin/env python3
"""End-to-end self-check: catalogize a temp script set, then search it.

Run: python3 selfcheck.py  (exits non-zero on any failure)
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent

SAMPLES = {
    "scan_subdomains.py": (
        '"""Enumerate subdomains via passive certificate sources."""\n'
        "import argparse\n"
        "import sys\n\n\n"
        "def main() -> int:\n"
        "    parser = argparse.ArgumentParser()\n"
        "    parser.add_argument('domain', help='target domain to enumerate')\n"
        "    parser.add_argument('--limit', type=int, default=100,\n"
        "                        help='max results to return')\n"
        "    args = parser.parse_args()\n"
        '    print("scanning", args.domain)\n'
        "    return 0\n\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    ),
    "fetch_prices.py": (
        '"""Fetch product prices from the price API."""\n'
        "import sys\n\n\n"
        "def main() -> int:\n"
        '    print("fetching", sys.argv[1:])\n'
        "    return 0\n\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    ),
    # Directory literally named *.py: guards the slug collision that
    # str.replace(".py", "") used to cause (pkg.py/x.py == pkg/x.py).
    "pkg.py/helper_tool.py": (
        '"""Helper tool inside a dotted directory."""\n'
        "import sys\n\n\n"
        "def main() -> int:\n"
        '    print("helping", sys.argv[1:])\n'
        "    return 0\n\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    ),
    # Agent skill: frontmatter name/description, invoked by reading.
    # description uses a folded block (>-) — the shape real skills ship.
    "my-skill/SKILL.md": (
        "---\n"
        "name: deploy-hermes\n"
        "description: >-\n"
        "  Deploys the hermes gateway stack with rollback\n"
        "  and health checks.\n"
        "---\n"
        "# Deploy hermes\n"
        "Read the runbook, then restart the units.\n"
    ),
    # Shell script: header comment block after the shebang as docstring.
    "rotate_certs.sh": (
        "#!/usr/bin/env bash\n"
        "# Rotate station TLS certificates.\n"
        "# Usage: rotate_certs.sh --domain example.com\n"
        "set -euo pipefail\n"
        'echo "rotating"\n'
    ),
    # Same stem as a .py below: identifiers must not collide.
    "dupe_tool.py": (
        '"""Duplicate-stem python tool used to guard identifier collisions."""\n'
        "# Long enough to clear the 100-byte junk filter.\n"
        "import sys\n"
        'print("py", sys.argv[1:])\n'
    ),
    "dupe_tool.sh": (
        "#!/usr/bin/env bash\n"
        "# Duplicate-stem shell tool used to guard identifier collisions.\n"
        "# Long enough to clear the 100-byte junk filter.\n"
        'echo "sh"\n'
    ),
    # MCP client config: one entry per mcpServers key.
    ".mcp.json": (
        "{\n"
        '  "mcpServers": {\n'
        '    "weather": {"command": "python3", "args": ["-m", "weather_server"]},\n'
        '    "web-check": {"url": "http://127.0.0.1:9100/mcp"}\n'
        "  }\n"
        "}\n"
    ),
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scripts = root / "scripts"
        for name, body in SAMPLES.items():
            path = scripts / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")

        # 1. catalogize
        out = root / "ai-catalog.json"
        r = subprocess.run(
            [sys.executable, str(HERE / "catalogize.py"), "--dir", "scripts",
             "--output", str(out)],
            cwd=root, capture_output=True, text=True,
        )
        assert r.returncode == 0, f"catalogize failed: {r.stderr}"
        catalog = json.loads(out.read_text(encoding="utf-8"))

        # 2. schema conformance (official ai-catalog.schema.json rules)
        assert set(catalog) == {"specVersion", "host", "entries"}, set(catalog)
        assert len(catalog["entries"]) == 9, len(catalog["entries"])
        ids = []
        for entry in catalog["entries"]:
            assert entry["identifier"].startswith(
                ("urn:air:localhost:script:", "urn:air:localhost:skill:",
                 "urn:air:localhost:mcp:")
            ), entry
            assert entry["@context"] == "https://agenticresourcediscovery.org/context/v1"
            # spec 3.4: exactly one of url/data
            assert ("url" in entry) != ("data" in entry), entry["identifier"]
            # metadata values must be scalars
            for k, v in entry.get("metadata", {}).items():
                assert isinstance(v, (str, int, float, bool)) or v is None, (k, v)
            rq = entry.get("representativeQueries")
            if rq is not None:
                assert 2 <= len(rq) <= 5, rq
                # leading entry is the natural description phrase, not a keyword
                assert rq[0] == entry["description"], rq
            ids.append(entry["identifier"])
        assert len(ids) == len(set(ids)), f"identifier collision: {ids}"
        assert any("pkg.py:helper_tool" in i for i in ids), ids

        # 2a. skill + shell + mcp entries: types, invokes, folded description
        by_id = {e["identifier"]: e for e in catalog["entries"]}
        skill_id = "urn:air:localhost:skill:scripts:my-skill"
        skill = by_id[skill_id]
        assert skill["type"] == "application/ai-skill", skill
        assert skill["displayName"] == "deploy-hermes", skill
        assert skill["description"] == (
            "Deploys the hermes gateway stack with rollback and health checks."
        ), skill["description"]  # folded >- block joined into one line
        assert skill["metadata"]["invoke"] == "cat scripts/my-skill/SKILL.md", skill
        sh = by_id["urn:air:localhost:script:scripts:rotate_certs.sh"]
        assert sh["metadata"]["invoke"] == "bash scripts/rotate_certs.sh", sh
        assert sh["description"] == "Rotate station TLS certificates.", sh
        # .sh keeps its suffix so a same-stem .py does not collide
        assert "urn:air:localhost:script:scripts:dupe_tool" in by_id, ids
        assert by_id["urn:air:localhost:script:scripts:dupe_tool"][
            "metadata"]["invoke"
        ].startswith("python3 "), by_id.get("urn:air:localhost:script:scripts:dupe_tool")
        assert by_id["urn:air:localhost:script:scripts:dupe_tool.sh"][
            "metadata"]["invoke"
        ] == "bash scripts/dupe_tool.sh", by_id.get(
            "urn:air:localhost:script:scripts:dupe_tool.sh"
        )
        # mcp entries: one per mcpServers key, stdio invoke / http url
        wx = by_id["urn:air:localhost:mcp:scripts:weather"]
        assert wx["type"] == "application/mcp-server+json", wx
        assert wx["metadata"]["invoke"] == "python3 -m weather_server", wx
        wc = by_id["urn:air:localhost:mcp:scripts:web-check"]
        assert wc["url"] == "http://127.0.0.1:9100/mcp", wc
        assert wc["description"] == "MCP server web-check (http).", wc

        # 2b. inspect sidecar: invoke schema from argparse add_argument calls
        sidecar = json.loads(out.with_suffix(".inspect.json").read_text())
        scan_id = "urn:air:localhost:script:scripts:scan_subdomains"
        schema = sidecar[scan_id]
        assert schema["invoke"] == "python3 scripts/scan_subdomains.py", schema
        assert schema["arguments"][0] == {
            "name": "domain", "kind": "positional",
            "help": "target domain to enumerate",
        }, schema
        assert schema["arguments"][1]["name"] == "--limit", schema
        assert sidecar[skill_id] == {
            "invoke": "cat scripts/my-skill/SKILL.md",
            "description": skill["description"],
            "arguments": [],
        }, sidecar[skill_id]
        assert sidecar["urn:air:localhost:script:scripts:rotate_certs.sh"][
            "arguments"
        ] == [], sidecar

        # 3. search (library-level, no server needed for the check)
        sys.path.insert(0, str(HERE))
        from registry import make_handler, search_catalog

        total, hits = search_catalog(catalog, "enumerate subdomains", None, 5)
        assert hits and hits[0]["displayName"] == "scan_subdomains", hits
        assert total >= 1 and 0 <= hits[0]["score"] <= 100, hits[0]
        _, hits = search_catalog(
            catalog, "product prices",
            ["application/vnd.ard-kit.script+json"], 5,
        )
        assert hits and hits[0]["displayName"] == "fetch_prices", hits
        assert search_catalog(catalog, "zzz nomatch", None, 5) == (0, [])
        # type-filtered skill search + shell docstring search + mcp search
        _, hits = search_catalog(
            catalog, "deploy hermes gateway", ["application/ai-skill"], 5,
        )
        assert hits and hits[0]["displayName"] == "deploy-hermes", hits
        _, hits = search_catalog(catalog, "rotate TLS certificates", None, 5)
        assert hits and hits[0]["displayName"] == "rotate_certs", hits
        _, hits = search_catalog(
            catalog, "mcp weather",
            ["application/mcp-server+json"], 5,
        )
        assert hits and hits[0]["displayName"] == "weather", hits

        # 4. HTTP layer: manifest self-advert, explore 501, search end-to-end
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(out, "localhost", "http://127.0.0.1", [])
        )
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        manifest = json.loads(urllib.request.urlopen(base + "/ai-catalog.json").read())
        advert = manifest["entries"][0]
        assert advert["type"] == "application/ai-registry+json", advert
        assert advert["identifier"] == "urn:air:localhost:registry:ard-kit"

        req = urllib.request.Request(
            base + "/explore", data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(req)
            raise AssertionError("explore should return 501")
        except urllib.error.HTTPError as e:
            assert e.code == 501, e.code

        req = urllib.request.Request(
            base + "/search",
            data=json.dumps({"query": {"text": "subdomains"}}).encode(),
            headers={"Content-Type": "application/json"},
        )
        found = json.loads(urllib.request.urlopen(req).read())
        assert found["results"][0]["displayName"] == "scan_subdomains", found

        # 4b. /inspect endpoint: known identifier -> invoke schema, unknown -> 404
        insp = json.loads(
            urllib.request.urlopen(base + "/inspect?identifier=" + scan_id).read()
        )
        assert insp["arguments"][0]["name"] == "domain", insp
        # skill inspect: bare invoke schema, no arguments
        insp_skill = json.loads(
            urllib.request.urlopen(base + "/inspect?identifier=" + skill_id).read()
        )
        assert insp_skill == {
            "identifier": skill_id,
            "invoke": "cat scripts/my-skill/SKILL.md",
            "description": skill["description"],
            "arguments": [],
        }, insp_skill
        try:
            urllib.request.urlopen(base + "/inspect?identifier=urn:air:nope")
            raise AssertionError("inspect should 404 on unknown identifier")
        except urllib.error.HTTPError as e:
            assert e.code == 404, e.code
        try:
            urllib.request.urlopen(base + "/inspect")
            raise AssertionError("inspect should 400 without identifier")
        except urllib.error.HTTPError as e:
            assert e.code == 400, e.code

        # 4c. inspect without a sidecar -> 501 (extension absent, not broken)
        lonely = root / "lonely-catalog.json"
        lonely.write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
        server3 = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(lonely, "localhost", "http://127.0.0.1", [])
        )
        port3 = server3.server_address[1]
        threading.Thread(target=server3.serve_forever, daemon=True).start()
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port3}/inspect?identifier={scan_id}"
            )
            raise AssertionError("inspect should 501 without sidecar")
        except urllib.error.HTTPError as e:
            assert e.code == 501, e.code
        server3.shutdown()
        server.shutdown()

        # 5. bearer token: everything except /health locked behind it
        server2 = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(out, "localhost", "http://127.0.0.1", [], "sekrit"),
        )
        port2 = server2.server_address[1]
        threading.Thread(target=server2.serve_forever, daemon=True).start()
        base2 = f"http://127.0.0.1:{port2}"
        urllib.request.urlopen(base2 + "/health")  # open by design
        try:
            urllib.request.urlopen(base2 + "/ai-catalog.json")
            raise AssertionError("manifest should 401 without bearer token")
        except urllib.error.HTTPError as e:
            assert e.code == 401, e.code
        # auth applies to POST /search and GET /inspect as well
        for path, data in (
            ("/search", b'{"query": {"text": "subdomains"}}'),
            ("/inspect?identifier=" + scan_id, None),
        ):
            try:
                req = urllib.request.Request(
                    base2 + path, data=data,
                    headers={"Content-Type": "application/json"} if data else {},
                )
                urllib.request.urlopen(req)
                raise AssertionError(f"{path} should 401 without bearer token")
            except urllib.error.HTTPError as e:
                assert e.code == 401, (path, e.code)
        ok = urllib.request.Request(
            base2 + "/ai-catalog.json", headers={"Authorization": "Bearer sekrit"}
        )
        assert json.loads(urllib.request.urlopen(ok).read())["specVersion"] == "1.0"
        server2.shutdown()

    print(
        "selfcheck OK: catalogize -> urn:air entries (py/sh/skill/mcp) + inspect sidecar, "
        "ranking, manifest advert, explore 501, /inspect, bearer auth"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

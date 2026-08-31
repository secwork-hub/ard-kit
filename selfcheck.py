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
        "import sys\n\n\n"
        "def main() -> int:\n"
        '    print("scanning", sys.argv[1:])\n'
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
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scripts = root / "scripts"
        scripts.mkdir()
        for name, body in SAMPLES.items():
            (scripts / name).write_text(body, encoding="utf-8")

        # 1. catalogize
        out = root / "ai-catalog.json"
        r = subprocess.run(
            [sys.executable, str(HERE / "catalogize.py"), "--dir", "scripts",
             "--output", str(out)],
            cwd=root, capture_output=True, text=True,
        )
        assert r.returncode == 0, f"catalogize failed: {r.stderr}"
        catalog = json.loads(out.read_text(encoding="utf-8"))
        assert catalog["totalEntries"] == 2, catalog["totalEntries"]
        for entry in catalog["entries"]:
            assert entry["identifier"].startswith("urn:air:localhost:script:"), entry
            assert entry["@context"] == "https://agenticresourcediscovery.org/context/v1"

        # 2. search (library-level, no server needed for the check)
        sys.path.insert(0, str(HERE))
        from registry import make_handler, search_catalog

        hits = search_catalog(catalog, "enumerate subdomains", None, 5)
        assert hits and hits[0]["displayName"] == "scan_subdomains", hits
        assert 0 <= hits[0]["score"] <= 100 and isinstance(hits[0]["score"], int)
        hits = search_catalog(
            catalog, "product prices",
            ["application/vnd.ard-kit.script+json"], 5,
        )
        assert hits and hits[0]["displayName"] == "fetch_prices", hits
        assert search_catalog(catalog, "zzz nomatch", None, 5) == []

        # 3. HTTP layer: manifest self-advert, explore 501, search end-to-end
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
        server.shutdown()

    print("selfcheck OK: catalogize -> urn:air entries, ranking, manifest advert, explore 501")
    return 0


if __name__ == "__main__":
    sys.exit(main())

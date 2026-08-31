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

        # 2. search (library-level, no server needed for the check)
        sys.path.insert(0, str(HERE))
        from registry import search_catalog

        hits = search_catalog(catalog, "enumerate subdomains", None, 5)
        assert hits and hits[0]["displayName"] == "scan_subdomains", hits
        hits = search_catalog(
            catalog, "product prices",
            ["application/vnd.ard-kit.script+json"], 5,
        )
        assert hits and hits[0]["displayName"] == "fetch_prices", hits
        assert search_catalog(catalog, "zzz nomatch", None, 5) == []

    print("selfcheck OK: catalogize -> 2 entries, search ranking correct")
    return 0


if __name__ == "__main__":
    sys.exit(main())

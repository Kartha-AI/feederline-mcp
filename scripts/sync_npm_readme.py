# SPDX-License-Identifier: Apache-2.0
"""Write npm/README.md from README.md for the npm package page: relative links become absolute GitHub links pinned to
the release tag (images from raw.githubusercontent.com), LICENSE stays relative (it ships in the package), and the
line about the npm/ folder is dropped. `--check` fails when npm/README.md is out of date (CI and `make npm-build`).

    uv run --no-project python scripts/sync_npm_readme.py [--check]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "Kartha-AI/feederline-mcp"
LINK = re.compile(r"\]\(((?!https?://|#|mailto:)[^)\s]+)\)")


def render() -> str:
    tag = "v" + json.loads((ROOT / "npm" / "package.json").read_text())["version"]

    def absolute(m: re.Match[str]) -> str:
        target = m.group(1)
        if target == "LICENSE":
            return m.group(0)
        if target.startswith("images/"):
            return f"](https://raw.githubusercontent.com/{REPO}/{tag}/{target})"
        return f"](https://github.com/{REPO}/blob/{tag}/{target})"

    lines = [ln for ln in (ROOT / "README.md").read_text().splitlines() if "](npm/)" not in ln]
    return LINK.sub(absolute, "\n".join(lines) + "\n")


def main() -> int:
    out = ROOT / "npm" / "README.md"
    text = render()
    if "--check" in sys.argv:
        if out.read_text() != text:
            print("npm/README.md is out of date: run scripts/sync_npm_readme.py", file=sys.stderr)
            return 1
        return 0
    out.write_text(text)
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

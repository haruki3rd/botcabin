# -*- coding: utf-8 -*-
"""Generate the tiny Windows web installer from the public online package.

The installer itself is a small .cmd file; it downloads the online package
(already built in dist/public), verifies SHA256, extracts it and runs the
normal install.bat. The online package is copied into the Pages download
directory by make_staging_site.py / make_production_site.py at deploy time.
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ROOT / "dist" / "public"
TEMPLATE = ROOT / "tools" / "installer_setup.cmd.template"
OUT = ROOT / "site" / "downloads" / "BotCabin-Setup.cmd"


def main() -> int:
    packages = sorted(PUBLIC.glob("BotCabin-自动安装技能包-*.zip"))
    if not packages:
        raise SystemExit("missing public online package in dist/public")
    pkg = packages[-1]
    m = re.search(r"v([0-9][0-9A-Za-z.\-]*)\.zip$", pkg.name)
    if not m:
        raise SystemExit("cannot parse version from " + pkg.name)
    version = m.group(1)
    digest = hashlib.sha256(pkg.read_bytes()).hexdigest()
    online_name = "BotCabin-Online-v%s-%s.zip" % (version, digest[:8])
    text = TEMPLATE.read_text(encoding="ascii")
    text = (text.replace("__VERSION__", version)
                .replace("__SHA256__", digest)
                .replace("__ONLINE_NAME__", online_name))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    print("installer ->", OUT)
    print("version:", version)
    print("online package:", pkg.name)
    print("sha256:", digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""Build the public production copy of site/ for Cloudflare Pages.

Usage:
    python tools/make_production_site.py
Output:
    build/production-site/
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "site"
OUT = ROOT / "build" / "production-site"
PROD_URL = "https://botcabin.si"


def _copy_online_package(out: Path) -> None:
    public = ROOT / "dist" / "public"
    packages = sorted(public.glob("BotCabin-自动安装技能包-*.zip"))
    if not packages:
        print("warning: no public online package; installer download will be unavailable")
        return
    pkg = packages[-1]
    m = re.search(r"v([0-9][0-9A-Za-z.\-]*)\.zip$", pkg.name)
    if not m:
        print("warning: cannot parse package version:", pkg.name)
        return
    digest = hashlib.sha256(pkg.read_bytes()).hexdigest()
    dl = out / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    name = "BotCabin-Online-v%s-%s.zip" % (m.group(1), digest[:8])
    shutil.copy2(pkg, dl / name)


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(SRC, OUT)

    for p in OUT.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".html", ".xml", ".txt", ".js", ".json", ".webmanifest"):
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            text = text.replace("https://botcabin.pages.dev", PROD_URL)
            p.write_text(text, encoding="utf-8")

    _copy_online_package(OUT)
    canonical = re.search(
        r'<link rel="canonical" href="([^"]+)"',
        (OUT / "index.html").read_text(encoding="utf-8"))
    print("production ->", OUT)
    print("canonical:", canonical.group(1) if canonical else "?")
    print("robots: allow")
    return 0


if __name__ == "__main__":
    sys.exit(main())

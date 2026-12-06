# -*- coding: utf-8 -*-
"""Build a noindex staging copy of site/ for Cloudflare Pages preview.

Usage:
    python tools/make_staging_site.py
Output:
    build/staging-site/
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "site"
OUT = ROOT / "build" / "staging-site"
STAGING_URL = "https://staging.botcabin.si"


def _copy_online_package(out: Path) -> None:
    """Put the public online package next to the installer for Pages download."""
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

    # Canonical / OG / sitemap / llms point at the staging host, never production.
    for p in OUT.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".html", ".xml", ".txt", ".js", ".json", ".webmanifest"):
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            text = text.replace("https://botcabin.si", STAGING_URL)
            text = text.replace("https://botcabin.pages.dev", STAGING_URL)
            p.write_text(text, encoding="utf-8")

    # Keep test deployments out of search indexes even if a crawler ignores headers.
    _copy_online_package(OUT)

    (OUT / "robots.txt").write_text(
        "User-agent: *\nDisallow: /\n", encoding="utf-8")
    headers = (OUT / "_headers").read_text(encoding="utf-8")
    if "X-Robots-Tag: noindex, nofollow" not in headers:
        headers = headers.replace(
            "  X-Content-Type-Options: nosniff\n",
            "  X-Content-Type-Options: nosniff\n"
            "  X-Robots-Tag: noindex, nofollow\n", 1)
    (OUT / "_headers").write_text(headers, encoding="utf-8")

    # Tiny visible marker so nobody mistakes the preview for production.
    markers = {
        "index.html": "STAGING · 预览环境，不对外发布",
        "en/index.html": "STAGING · preview environment, not for public release",
    }
    for name, label in markers.items():
        p = OUT / name
        t = p.read_text(encoding="utf-8")
        t = t.replace("<body>", '<body>\n<div style="background:#fbbf24;color:#111;text-align:center;padding:6px 10px;font:12px/1.5 Segoe UI,Microsoft YaHei,sans-serif">' + label + '</div>', 1)
        p.write_text(t, encoding="utf-8")

    canonical = re.search(
        r'<link rel="canonical" href="([^"]+)"',
        (OUT / "index.html").read_text(encoding="utf-8"))
    print("staging ->", OUT)
    print("canonical:", canonical.group(1) if canonical else "?")
    print("robots:", (OUT / "robots.txt").read_text(encoding="utf-8").strip().replace("\n", " | "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

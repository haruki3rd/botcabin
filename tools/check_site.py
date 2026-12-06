# -*- coding: utf-8 -*-
"""Static-site contract check for the Cloudflare Pages landing page.

No third-party dependencies. Run: python tools/check_site.py
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"


class Refs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs: list[tuple[str, str]] = []
        self.jsonld: list[str] = []
        self.title = ""
        self.meta: dict[str, str] = {}
        self.links: list[dict[str, str]] = []
        self._in_title = False
        self._script_type = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        if tag == "script":
            self._script_type = (a.get("type") or "").lower()
        if tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key:
                self.meta[key] = a.get("content") or ""
        if tag == "link":
            self.links.append(a)
        for key in ("href", "src"):
            if a.get(key):
                self.refs.append((tag, a[key]))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "script":
            self._script_type = ""

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._script_type == "application/ld+json":
            self.jsonld.append(data)


def _page_path(url: str, page: Path) -> Path | None:
    if url.startswith(("http://", "https://", "//", "mailto:", "tel:", "#")):
        return None
    path = urlsplit(url).path
    if not path:
        return None
    if path.startswith("/"):
        target = SITE / path.lstrip("/")
    else:
        target = (page.parent / path).resolve()
    if target.is_dir() or str(path).endswith("/"):
        target = target / "index.html"
    return target


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    problems = []
    pages = [SITE / "index.html", SITE / "en" / "index.html"]
    for page in pages:
        if not page.is_file():
            problems.append("missing page: %s" % page)
            continue
        parser = Refs()
        parser.feed(page.read_text(encoding="utf-8"))
        if not parser.title.strip():
            problems.append("%s: empty title" % page.name)
        for key in ("description", "og:title", "og:description", "og:image",
                    "twitter:card"):
            if not parser.meta.get(key):
                problems.append("%s: missing meta %s" % (page, key))
        canonical = [l.get("href") for l in parser.links
                     if (l.get("rel") or "").lower() == "canonical"]
        if not canonical:
            problems.append("%s: missing canonical" % page)
        for tag, url in parser.refs:
            target = _page_path(url, page)
            if target and not target.is_file():
                problems.append("%s: broken %s %s" % (page, tag, url))
        for block in parser.jsonld:
            try:
                json.loads(block)
            except Exception as exc:
                problems.append("%s: invalid JSON-LD: %s" % (page, exc))
        if not parser.jsonld:
            problems.append("%s: no JSON-LD" % page)

    for name in ("manifest.webmanifest",):
        try:
            json.loads((SITE / name).read_text(encoding="utf-8"))
        except Exception as exc:
            problems.append("%s: %s" % (name, exc))
    try:
        ET.parse(SITE / "sitemap.xml")
    except Exception as exc:
        problems.append("sitemap.xml: %s" % exc)
    robots = (SITE / "robots.txt").read_text(encoding="utf-8")
    if "Sitemap:" not in robots:
        problems.append("robots.txt: missing Sitemap")
    if not (SITE / "llms.txt").is_file():
        problems.append("llms.txt missing")
    for name in ("_headers", "_redirects", "404.html", "styles.css", "app.js",
                 "config.js"):
        if not (SITE / name).is_file():
            problems.append("missing %s" % name)
    for name in ("mark.png", "favicon.ico", "icon-32.png",
                 "icon-180.png", "icon-192.png", "icon-512.png",
                 "og-zh.png", "og-en.png"):
        p = SITE / "assets" / name
        if not p.is_file() or p.stat().st_size < 100:
            problems.append("missing/empty asset %s" % name)
    for name in ("workbuddy.svg", "trae.svg", "codebuddy.svg", "qoder.svg",
                 "doubao.svg", "douyin.svg", "cli.svg", "api.svg", "plugin.svg"):
        p = SITE / "assets" / "agents" / name
        if not p.is_file() or p.stat().st_size < 100:
            problems.append("missing/empty agent logo %s" % name)
    version = re.search(r'version:\s*"([0-9A-Za-z.\-]+)"',
                        (SITE / "config.js").read_text(encoding="utf-8"))
    if not version:
        problems.append("config.js: missing version")

    if problems:
        print("SITE CHECK FAIL: %d" % len(problems))
        for p in problems[:50]:
            print(" -", p)
        return 1
    print("SITE CHECK PASS: %d pages, JSON-LD, sitemap, robots, llms.txt, assets" % len(pages))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

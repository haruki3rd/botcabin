# -*- coding: utf-8 -*-
"""Build the curated public snapshot (no private ops/strategy/server data).

Output: build/public-repo/
This directory is a standalone Git repo snapshot for the first public release.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "public-repo"
MANIFEST = ROOT / "scripts" / "product_manifest.json"

ROOT_FILES = [
    "README.md", "README.zh-CN.md", "LICENSE", "SECURITY.md", "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md", "GOVERNANCE.md", "CHANGELOG.md", "SKILL.md",
    "THIRD-PARTY-NOTICES.md", "install.bat", "uninstall.bat",
    "configure_token.bat", "requirements.txt", "config.template.json",
    "store.url.example", "使用说明.txt", ".gitignore", ".gitattributes",
    ".editorconfig",
]
PUBLIC_DOCS = [
    "PLUGBOARD.md", "DEPLOYMENT.md", "BUILD-RUNTIME.md", "DEVELOPMENT.md",
    "BRAND-GUIDE.md", "LANDING-PAGE.md", "ASYNC-AUTH.md",
    "BRAND-BOUNDARY.md", "PUBLIC-SCOPE.md",
    "RELEASE-NOTES-v1.0.0-beta.1.md",
]
PUBLIC_TOOLS = [
    "check_site.py", "make_brand_assets.py", "make_staging_site.py",
    "make_production_site.py", "make_installer.py",
    "installer_setup.cmd.template", "build_public_tree.py",
]
EXTRA_SCRIPTS = [
    "pack_release.py", "build_embedded.py", "verify_claims.py",
    "verify_brand.py", "verify_install.py", "product_manifest.json",
]


def copy_file(rel: str) -> bool:
    src = ROOT / rel
    if not src.is_file():
        print("missing:", rel)
        return False
    dst = OUT / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def copy_tree(rel: str) -> bool:
    src = ROOT / rel
    if not src.is_dir():
        print("missing dir:", rel)
        return False
    dst = OUT / rel
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".git"))
    return True


def _rmtree(path: Path) -> None:
    def onerror(func, p, exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerror)


def main() -> int:
    if OUT.exists():
        _rmtree(OUT)
    OUT.mkdir(parents=True)
    ok = True
    for rel in ROOT_FILES:
        ok &= copy_file(rel)
    for rel in ("assets", "site", "tests", ".github"):
        ok &= copy_tree(rel)
    for rel in ("console/src", "console/dist"):
        ok &= copy_tree(rel)
    for name in ("console/index.html", "console/package.json",
                 "console/package-lock.json", "console/vite.config.js"):
        ok &= copy_file(name)
    (OUT / "tools").mkdir(exist_ok=True)
    for name in PUBLIC_TOOLS:
        ok &= copy_file("tools/" + name)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    scripts = list(manifest.get("scripts", [])) + list(manifest.get("script_assets", []))
    scripts += EXTRA_SCRIPTS
    for name in sorted(set(scripts)):
        ok &= copy_file("scripts/" + name)
    for name in PUBLIC_DOCS:
        ok &= copy_file("docs/" + name)
    # Public site uses the console dist; no private docs/data/build.
    if not ok:
        print("PUBLIC TREE INCOMPLETE")
        return 1

    # Hard guard: never copy secrets or runtime data.
    bad = []
    for p in OUT.rglob("*"):
        rel = p.relative_to(OUT).as_posix()
        if rel in ("config.json", "store.url", "store.backup") or \
                rel.startswith(("data/", "dist/", "vendor/", "bench/")) or \
                "__pycache__" in rel or rel.endswith(".pyc"):
            bad.append(rel)
    # .gitignore would be copied intentionally; build/ is not copied.
    if bad:
        print("PUBLIC TREE LEAK:", bad[:20])
        return 1
    print("public tree ->", OUT)
    print("files:", sum(1 for p in OUT.rglob("*") if p.is_file()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

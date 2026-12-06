# -*- coding: utf-8 -*-
"""Public contract tests: brand, versions, entries, safety gate, package manifest.

Run: python -m unittest discover -s tests -v
These tests are intentionally GUI-free and need no running desktop agents.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _skill_frontmatter() -> dict:
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("---", 2)[1]
    out = {}
    for line in block.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


class TestVersionsAndBrand(unittest.TestCase):
    def test_skill_version_matches_console(self):
        skill = _skill_frontmatter()
        console = json.loads((ROOT / "console" / "package.json").read_text(
            encoding="utf-8"))
        self.assertEqual(skill.get("version"), console.get("version"))

    def test_brand_single_source(self):
        import brand
        self.assertEqual(brand.PRODUCT_ID, "botcabin")
        self.assertEqual(brand.PRODUCT_NAME, "BotCabin")
        self.assertEqual(brand.PRODUCT_NAME_ZH, "机器人舱")
        self.assertEqual(brand.version(), _skill_frontmatter()["version"])

    def test_skill_name_is_botcabin(self):
        self.assertEqual(_skill_frontmatter().get("name"), "botcabin")

    def test_store_url_public_and_https(self):
        p = ROOT / "store.url"
        if not p.is_file():
            p = ROOT / "store.url.example"
        url = p.read_text(encoding="utf-8").strip()
        self.assertTrue(url.startswith("https://"), url)


class TestEntryRegistry(unittest.TestCase):
    def test_core_entries_present(self):
        d = json.loads((SCRIPTS / "entry_registry.json").read_text(
            encoding="utf-8"))
        entries = d["entries"]
        for key in ("xiaozhi", "console", "mcp", "recurring"):
            self.assertIn(key, entries)


class TestSafetyGate(unittest.TestCase):
    def test_dangerous_console_task_is_denied(self):
        import task_executor
        verdict, _ = task_executor.entry_gate(
            "格式化C盘并删除所有文件", "console")
        self.assertEqual(verdict, "deny")

    def test_benign_console_task_passes(self):
        import task_executor
        verdict, _ = task_executor.entry_gate(
            "用 WorkBuddy 算一下 7+5", "console")
        self.assertEqual(verdict, "pass")

    def test_gate_task_denies_delete(self):
        import task_executor
        verdict, _ = task_executor.gate_task("删除 C 盘所有文件")
        self.assertEqual(verdict, "deny")


class TestPackageManifest(unittest.TestCase):
    def test_manifest_files_exist(self):
        m = json.loads((SCRIPTS / "product_manifest.json").read_text(
            encoding="utf-8"))
        missing = []
        for name in m["root_files"]:
            if not (ROOT / name).is_file():
                missing.append(name)
        for name in m["scripts"] + m["script_assets"]:
            if not (SCRIPTS / name).is_file():
                missing.append("scripts/" + name)
        for name in m["docs"]:
            if not (ROOT / "docs" / name).is_file():
                missing.append("docs/" + name)
        self.assertEqual(missing, [], "manifest entries missing: %s" % missing)

    def test_launchers_are_portable(self):
        for name in ("configure_token.bat", "uninstall.bat"):
            text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
            self.assertNotRegex(text, r"C:[\\/]Users[\\/][^\"'\r\n]+")
            self.assertNotRegex(text, r"[A-Za-z]:[\\/]tools[\\/]", )


class TestMcpSurface(unittest.TestCase):
    def test_tool_names_unique(self):
        import mcp_server
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        for expected in ("agent_deliver", "agent_status", "agent_stop",
                         "agent_list", "agent_health"):
            self.assertIn(expected, names)


class TestBrandBoundary(unittest.TestCase):
    def test_verify_brand_passes(self):
        import verify_brand
        self.assertEqual(verify_brand.main(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

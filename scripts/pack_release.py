# -*- coding: utf-8 -*-
"""pack_release.py —— 发布打包(白名单制, 2026-12-05 审计改造)。

此前是"排除黑名单": 191 个脚本里 119 个下划线/探针/校验/测试件随包发布。
现改为读 scripts/product_manifest.json 白名单: 只打运行时闭包 + 构建产物
+ 关键文档; 新增运行时模块必须先进清单(改清单=改发布内容)。

布局(zip 内 botcabin/ 根目录):
  README.md SKILL.md 使用说明.txt install.bat uninstall.bat requirements.txt
  config.template.json configure_token.bat
  assets/  scripts/(清单内 .py + agent_registry.json + plugins/*)
  console/dist/**  docs/(FEATURE-MATRIX + EXECUTION-PLAN + RELEASE-READINESS)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "product_manifest.json"


def _version_from_skill() -> str:
    """版本单一真源: SKILL.md 的 version 字段(brand/遥测同源)。"""
    import re
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r"(?m)^version:\s*([0-9][0-9A-Za-z.\-]*)\s*$", text)
    if not m:
        raise SystemExit("SKILL.md 缺少 version 字段")
    return m.group(1)


VERSION = "v" + _version_from_skill()


def output_dir(public: bool = False) -> Path:
    return ROOT / "dist" / ("public" if public else "")


def output_for(public: bool = False) -> Path:
    return output_dir(public) / f"BotCabin-自动安装技能包-{VERSION}.zip"


OUT = output_for(False)

# 开发件特征(自检用): 这些绝不该出现在用户包里
_DEV_RE = re.compile(
    r"^(_|probe|scan_|test_|m1b|sm_|fu_|audit|debug|pack_release|build_package"
    r"|run_cases|cleanup_stale|list_awaiting)")


def main(public: bool = False):
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    cv = str(json.loads((ROOT / "console" / "package.json").read_text(
        encoding="utf-8")).get("version") or "")
    if cv != VERSION.lstrip("v"):
        raise SystemExit("版本不一致: SKILL=%s console=%s" % (
            VERSION.lstrip("v"), cv or "?"))
    out = output_for(public)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    missing: list[str] = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in m["root_files"]:
            p = ROOT / name
            if p.exists():
                z.write(p, f"botcabin/{name}")
                n += 1
            else:
                missing.append(name)
        # 商店主地址是部署方私有配置：本机包可带真实 store.url；
        # 公开 Release 必须用 --public，只带 store.url.example。
        real_store = ROOT / "store.url"
        if real_store.is_file() and not public:
            z.write(real_store, "botcabin/store.url")
            n += 1
        if m.get("include_assets"):
            for p in (ROOT / "assets").glob("*"):
                if p.is_file():
                    z.write(p, f"botcabin/assets/{p.name}")
                    n += 1
        for name in m["scripts"]:
            p = ROOT / "scripts" / name
            if p.exists():
                z.write(p, f"botcabin/scripts/{name}")
                n += 1
            else:
                missing.append("scripts/" + name)
        for name in m["script_assets"]:
            p = ROOT / "scripts" / name
            if p.exists():
                z.write(p, f"botcabin/scripts/{name}")
                n += 1
            else:
                missing.append("scripts/" + name)
        if m.get("include_console_dist"):
            for p in sorted((ROOT / "console" / "dist").rglob("*")):
                if p.is_file():
                    rel = p.relative_to(ROOT / "console")
                    z.write(p, f"botcabin/console/{rel.as_posix()}")
                    n += 1
        for name in m["docs"]:
            p = ROOT / "docs" / name
            if p.exists():
                z.write(p, f"botcabin/docs/{name}")
                n += 1
            else:
                missing.append("docs/" + name)
    print(f"打包完成: {out.name}  条目 {n}  "
          f"大小 {out.stat().st_size // 1024} KB"
          + ("  [public: no store.url]" if public else ""))
    if missing:
        print("!! 清单内文件缺失:", missing)
        raise SystemExit(1)

    # 自检 1: 关键件必须在包内
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
    must = [
        "botcabin/scripts/configure_token.py",
        "botcabin/scripts/relay.py",
        "botcabin/scripts/agent_router.py",
        "botcabin/scripts/agent_registry.json",
        "botcabin/scripts/entry_registry.json",
        "botcabin/scripts/brand.py",
        "botcabin/scripts/trae_driver.py",
        "botcabin/scripts/quota_windows.py",
        "botcabin/scripts/agent_sessions.py",
        "botcabin/scripts/mcp_server.py",
        "botcabin/scripts/verify_install.py",
        "botcabin/scripts/verify_brand.py",
        "botcabin/docs/BRAND-BOUNDARY.md",
        "botcabin/docs/BUILD-RUNTIME.md",
        "botcabin/docs/PUBLIC-SCOPE.md",
        "botcabin/console/dist/index.html",
    ]
    lost = [x for x in must if x not in names]
    if "botcabin/store.url" not in names and \
            "botcabin/store.url.example" not in names:
        lost.append("botcabin/store.url 或 botcabin/store.url.example")
    if public:
        if "botcabin/store.url" in names:
            lost.append("public 包不得包含 botcabin/store.url")
        if "botcabin/store.url.example" not in names:
            lost.append("public 包缺少 botcabin/store.url.example")
    if lost:
        print("!! 缺失关键文件:", lost)
        raise SystemExit(1)
    # 自检 2: 开发件绝不入包(防黑名单回退/清单误加)
    leaked = [x for x in sorted(names)
              if x.startswith("botcabin/scripts/")
              and _DEV_RE.search(x.rsplit("/", 1)[-1])]
    if leaked:
        print("!! 开发件泄漏进发布包:", leaked[:20])
        raise SystemExit(1)
    print(f"自检通过: {len(must)} 个关键文件在包内, 共 {len(names)} 条目, "
          f"0 开发件泄漏")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Build the BotCabin release package.")
    ap.add_argument("--public", action="store_true",
                    help="omit deployer-private store.url; use store.url.example")
    main(public=ap.parse_args().public)

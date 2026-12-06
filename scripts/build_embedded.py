# -*- coding: utf-8 -*-
"""build_embedded.py —— 打「离线完整包」(自带 Python 运行时, 免装环境)。

前置: 先按 docs/BUILD-RUNTIME.md 生成 build/runtime/。
流程: 复用 pack_release 的白名单 zip → 解压到 staging → 放入 runtime/ → 重新压缩。
产物: dist/BotCabin-离线完整包-<版本>.zip
自检: runtime/python.exe、websockets、console/dist、scripts 核心件、0 开发件泄漏。
"""
from __future__ import annotations

import argparse
import shutil
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
RUNTIME = ROOT / "build" / "runtime"


def _inside(path: Path, base: Path) -> Path:
    """规范化并确保路径在 base 内(防误删/误拷)。"""
    p = path.resolve()
    b = base.resolve()
    if p != b and b not in p.parents:
        raise RuntimeError("路径越界: %s (base=%s)" % (p, b))
    return p


def main(public: bool = False) -> None:
    if hasattr(__import__("sys").stdout, "reconfigure"):
        __import__("sys").stdout.reconfigure(encoding="utf-8", errors="replace")
    import pack_release
    ver = pack_release.VERSION
    if not (RUNTIME / "python.exe").is_file():
        raise SystemExit("缺少 build/runtime: 先按 docs/BUILD-RUNTIME.md 生成")

    # 每次强制重打白名单包, 避免复用旧 zip 导致脚本不是最新。
    pack_release.main(public=public)
    out = pack_release.output_dir(public) / ("BotCabin-离线完整包-%s.zip" % ver)

    with tempfile.TemporaryDirectory(prefix="xzb-embed-") as td:
        stage = _inside(Path(td) / "stage", Path(td))
        pkg = stage / "botcabin"
        pkg.mkdir(parents=True)
        with zipfile.ZipFile(pack_release.output_for(public)) as z:
            for info in z.infolist():
                if not info.filename.startswith("botcabin/"):
                    continue
                rel = info.filename[len("botcabin/"):]
                if not rel:
                    continue
                dst = _inside(pkg / rel, pkg)
                if info.is_dir():
                    dst.mkdir(parents=True, exist_ok=True)
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(dst, "wb") as fh:
                    shutil.copyfileobj(src, fh)
        shutil.copytree(RUNTIME, pkg / "runtime")

        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(pkg.rglob("*")):
                if "__pycache__" in p.parts or p.suffix == ".pyc":
                    continue
                if p.is_file():
                    z.write(p, "botcabin/" + p.relative_to(pkg).as_posix())

    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
    must = [
        "botcabin/runtime/python.exe",
        "botcabin/runtime/Lib/site-packages/websockets/__init__.py",
        "botcabin/console/dist/index.html",
        "botcabin/scripts/relay.py",
        "botcabin/scripts/configure_token.py",
        "botcabin/scripts/brand.py",
        "botcabin/scripts/telemetry.py",
        "botcabin/scripts/recurring.py",
        "botcabin/scripts/ui_checkin.py",
    ]
    lost = [x for x in must if x not in names]
    if public:
        if "botcabin/store.url" in names:
            lost.append("public 包不得包含 botcabin/store.url")
        if "botcabin/store.url.example" not in names:
            lost.append("public 包缺少 botcabin/store.url.example")
    if lost:
        raise SystemExit("!! 离线包缺失: %s" % lost)
    print(f"打包完成: {out.name}  条目 {len(names)}  "
          f"大小 {out.stat().st_size // 1024} KB"
          + ("  [public: no store.url]" if public else ""))
    print("自检通过: 内置运行时 + websockets + 控制台 + 核心脚本")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Build the BotCabin offline package.")
    ap.add_argument("--public", action="store_true",
                    help="omit deployer-private store.url; use store.url.example")
    main(public=ap.parse_args().public)

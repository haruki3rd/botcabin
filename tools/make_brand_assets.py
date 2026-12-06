# -*- coding: utf-8 -*-
"""Generate BotCabin raster brand assets from the approved app icon.

Requires Pillow. Run from repo root:
    python tools/make_brand_assets.py

Source: assets/mark-source.png (gray rounded tile + ivory B + orange details,
derived from the approved Doubao Cabin B design, watermark removed).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "assets"
OUT.mkdir(parents=True, exist_ok=True)
MARK_SRC = ROOT / "assets" / "mark.png"

ORANGE = (233, 105, 44)
COPPER = (217, 160, 102)
WHITE = (253, 248, 237)
MUTED = (183, 170, 156)
BG = (12, 10, 9)

FONT_UI = "C:/Windows/Fonts/segoeui.ttf"
FONT_UI_B = "C:/Windows/Fonts/segoeuib.ttf"
FONT_ZH = "C:/Windows/Fonts/msyh.ttc"
FONT_ZH_B = "C:/Windows/Fonts/msyhbd.ttc"


def font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def rounded(draw, box, radius, fill=None, outline=None, width=1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def paste_mark(img: Image.Image, x: int, y: int, size: int) -> None:
    """Paste the approved icon, preserving its transparent rounded corners."""
    mark = Image.open(MARK_SRC).convert("RGBA")
    mark = mark.resize((size, size), Image.LANCZOS)
    img.paste(mark, (x, y), mark)


def make_icon(size: int) -> Image.Image:
    return Image.open(MARK_SRC).convert("RGBA").resize((size, size), Image.LANCZOS)


def make_og(lang: str) -> Image.Image:
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    for yy in range(H):
        t = yy / H
        d.line([(0, yy), (W, yy)], fill=(int(10 + 16 * t), int(8 + 12 * t), int(7 + 9 * t)))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-180, -220, 620, 580), fill=(233, 105, 44, 34))
    gd.ellipse((760, 260, 1380, 880), fill=(127, 168, 145, 24))
    glow = glow.filter(ImageFilter.GaussianBlur(90))
    img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")
    d = ImageDraw.Draw(img)
    for gx in range(0, W, 48):
        d.line([(gx, 0), (gx, H)], fill=(200, 170, 145, 12))
    for gy in range(0, H, 48):
        d.line([(0, gy), (W, gy)], fill=(200, 170, 145, 12))
    paste_mark(img, 88, 86, 168)
    d = ImageDraw.Draw(img)
    f_big = font(FONT_UI_B, 84)
    f_sub = font(FONT_ZH_B if lang == "zh" else FONT_UI_B, 30)
    f_small = font(FONT_UI, 20)
    x, y = 292, 100
    d.text((x, y), "Bot", font=f_big, fill=WHITE)
    w = d.textlength("Bot", font=f_big)
    d.text((x + w, y), "Cabin", font=f_big, fill=ORANGE)
    if lang == "zh":
        d.text((x + 4, y + 108), "你的 AI 机组，都在这一舱", font=f_sub, fill=WHITE)
        d.text((x + 4, y + 154),
               "把电脑上已有的 AI 应用，接成一个听你指挥的团队",
               font=font(FONT_ZH, 22), fill=(205, 190, 175))
        chips = ["Windows 版先行", "任务内容留本机", "MIT 开源"]
    else:
        d.text((x + 4, y + 108), "Your AI crew, one cabin.", font=f_sub, fill=WHITE)
        d.text((x + 4, y + 154),
               "Turn the AI apps on your computer into one team.",
               font=font(FONT_UI, 22), fill=(205, 190, 175))
        chips = ["Windows available", "Stays on your PC", "MIT"]
    cx = x + 4
    for label in chips:
        f = font(FONT_ZH_B if lang == "zh" else FONT_UI_B, 20)
        tw = d.textlength(label, font=f)
        wbox = int(tw + 36)
        rounded(d, (cx, 300, cx + wbox, 344), 12, fill=(34, 26, 21),
                outline=(150, 80, 50), width=1)
        d.text((cx + 18, 310), label, font=f, fill=ORANGE)
        cx += wbox + 12
    line_y = 500
    d.line([(88, line_y), (1112, line_y)], fill=(90, 68, 55), width=1)
    if lang == "zh":
        f_zh_small = font(FONT_ZH, 20)
        d.text((88, 524), "Windows 版先行 · macOS/Linux 开发中", font=f_zh_small, fill=MUTED)
        d.text((500, 524), "任务内容不上传", font=f_zh_small, fill=MUTED)
        d.text((760, 524), "botcabin.si", font=f_small, fill=MUTED)
    else:
        d.text((88, 524), "Windows now · macOS/Linux planned", font=f_small, fill=MUTED)
        d.text((500, 524), "Task content stays local", font=f_small, fill=MUTED)
        d.text((800, 524), "botcabin.si", font=f_small, fill=MUTED)
    footer = ("BotCabin · community project · third-party trademarks belong to their owners"
              if lang == "en"
              else "BotCabin · 非官方社区项目 · 第三方商标归其所有者")
    d.text((88, 566), footer, font=font(FONT_UI if lang == "en" else FONT_ZH, 16),
           fill=(150, 132, 118))
    return img


def make_github_social() -> Image.Image:
    W, H = 1280, 640
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    for yy in range(H):
        t = yy / H
        d.line([(0, yy), (W, yy)], fill=(int(10 + 16 * t), int(8 + 12 * t), int(7 + 9 * t)))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-240, -260, 720, 700), fill=(233, 105, 44, 34))
    gd.ellipse((820, 260, 1500, 940), fill=(127, 168, 145, 24))
    glow = glow.filter(ImageFilter.GaussianBlur(100))
    img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")
    d = ImageDraw.Draw(img)
    for gx in range(0, W, 64):
        d.line([(gx, 0), (gx, H)], fill=(200, 170, 145, 10))
    for gy in range(0, H, 64):
        d.line([(0, gy), (W, gy)], fill=(200, 170, 145, 10))
    paste_mark(img, 88, 96, 184)
    d = ImageDraw.Draw(img)
    f_big = font(FONT_UI_B, 88)
    f_sub = font(FONT_UI_B, 34)
    f_body = font(FONT_UI, 25)
    x, y = 316, 118
    d.text((x, y), "Bot", font=f_big, fill=WHITE)
    w = d.textlength("Bot", font=f_big)
    d.text((x + w, y), "Cabin", font=f_big, fill=ORANGE)
    d.text((x + 4, y + 118), "Your local AI plugboard.", font=f_sub, fill=WHITE)
    d.text((x + 4, y + 170),
           "Connect the desktop AI apps you already use into one team.",
           font=f_body, fill=(205, 190, 175))
    chips = ["Windows available", "Stays on your PC", "MIT"]
    cx = x + 4
    for label in chips:
        f = font(FONT_UI_B, 21)
        tw = d.textlength(label, font=f)
        wbox = int(tw + 38)
        rounded(d, (cx, 392, cx + wbox, 438), 12, fill=(34, 26, 21),
                outline=(150, 80, 50), width=1)
        d.text((cx + 19, 403), label, font=f, fill=ORANGE)
        cx += wbox + 12
    d.text((88, 536), "botcabin.si", font=font(FONT_UI_B, 26), fill=WHITE)
    d.text((88, 580), "github.com/haruki3rd/botcabin",
           font=font(FONT_UI, 20), fill=MUTED)
    return img


def main():
    for size in (512, 192, 180, 32):
        make_icon(size).save(OUT / ("icon-%d.png" % size))
    make_icon(64).save(OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    make_icon(512).save(OUT / "mark.png")
    make_og("zh").save(OUT / "og-zh.png", optimize=True)
    make_og("en").save(OUT / "og-en.png", optimize=True)
    gh = ROOT / ".github"
    gh.mkdir(parents=True, exist_ok=True)
    make_github_social().save(gh / "github-social-preview.png", optimize=True)
    print("brand assets ->", OUT)
    print("github social ->", gh / "github-social-preview.png")


if __name__ == "__main__":
    main()

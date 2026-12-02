"""Launcher icon: the same artwork the desktop pet uses.

`assets/app-icon.png` is the character art (1024x1024 RGBA). It is composited on
the app's own soft background so the launcher does not show a floating sprite
over the wallpaper, then exported for every density bucket.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent.parent
REPO = HERE.parent
PC_ICON = REPO / "assets" / "app-icon.png"
RES = HERE / "res"
SIZES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
MASTER = 768
BACKGROUND = (234, 246, 251, 255)      # the app's chip colour
RADIUS = MASTER * 0.22


def drawn_fallback() -> Image.Image:
    """The clock used before the artwork was wired in."""
    img = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, MASTER - 1, MASTER - 1), radius=RADIUS,
                           fill=(53, 201, 208, 255))
    draw.ellipse((MASTER * 0.2, MASTER * 0.2, MASTER * 0.8, MASTER * 0.8),
                 fill=(247, 251, 255, 255), outline=(19, 42, 86, 255), width=18)
    return img


def build_master() -> Image.Image:
    canvas = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).rounded_rectangle(
        (0, 0, MASTER - 1, MASTER - 1), radius=RADIUS, fill=BACKGROUND)
    if not PC_ICON.is_file():
        return drawn_fallback()
    art = Image.open(PC_ICON).convert("RGBA")
    art.thumbnail((int(MASTER * 0.84), int(MASTER * 0.84)), Image.LANCZOS)
    canvas.alpha_composite(art, ((MASTER - art.width) // 2, (MASTER - art.height) // 2))
    return canvas


def main() -> None:
    master = build_master()
    for bucket, size in SIZES.items():
        target = RES / f"mipmap-{bucket}"
        target.mkdir(parents=True, exist_ok=True)
        master.resize((size, size), Image.LANCZOS).save(target / "ic_launcher.png")
    source = "assets/app-icon.png" if PC_ICON.is_file() else "内置时钟"
    print(f"icons written from {source}: " + ", ".join(SIZES))


if __name__ == "__main__":
    main()

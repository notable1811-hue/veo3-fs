"""Sinh icon cho VEO3 FS: assets/veo3.ico (da kich thuoc) + assets/veo3.png.

Chay MOT LAN roi commit ket qua vao assets/ - de qua trinh build khong phu thuoc
vao font co san tren may build:

    .venv/Scripts/python.exe build/make_icon.py

Thiet ke: o bo goc nen #1F6F5C (dung primaryColor cua theme trong
.streamlit/config.toml), chu "V3" trang dam can giua. Chon chu thay vi hinh ve
vi o 16px tren taskbar chi con chu la con doc duoc.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BG = (0x1F, 0x6F, 0x5C, 255)   # xanh reu - primaryColor cua app
FG = (255, 255, 255, 255)
TEXT = "V3"

# Ve o kich thuoc lon roi thu nho: bo goc va vien chu muot hon nhieu so voi
# ve truc tiep o 16px.
MASTER = 1024
ICO_SIZES = [16, 32, 48, 64, 128, 256]

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "assets"


def _load_font(px: int) -> ImageFont.FreeTypeFont | None:
    """Font dam de chu V3 day dan o co nho. Tra None neu may khong co font nao."""
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in ("arialbd.ttf", "segoeuib.ttf", "calibrib.ttf", "verdanab.ttf"):
        path = fonts_dir / name
        if path.exists():
            try:
                return ImageFont.truetype(str(path), px)
            except OSError:
                continue
    return None


def _draw_text(draw: ImageDraw.ImageDraw, size: int) -> None:
    """Ve 'V3' can giua bang font that."""
    font = _load_font(int(size * 0.50))
    if font is None:
        _draw_text_fallback(draw, size)
        return

    # anchor="mm" can giua theo ca hai truc dua tren bbox that cua chu,
    # chinh xac hon la tu cong tru theo textsize.
    draw.text((size / 2, size / 2 - size * 0.02), TEXT, font=font, fill=FG, anchor="mm")


def _draw_text_fallback(draw: ImageDraw.ImageDraw, size: int) -> None:
    """Khong co font nao -> ve chu V va so 3 bang net thang.

    Chi la luoi an toan de script khong chet tren may build khac; hinh don gian
    hon ban dung font nhung van doc duoc.
    """
    w = size * 0.075                      # do day net
    cx, cy = size / 2, size / 2
    # chu V ben trai
    draw.line([(cx - size * 0.30, cy - size * 0.16), (cx - size * 0.17, cy + size * 0.17)],
              fill=FG, width=int(w))
    draw.line([(cx - size * 0.17, cy + size * 0.17), (cx - size * 0.04, cy - size * 0.16)],
              fill=FG, width=int(w))
    # so 3 ben phai: hai cung tron
    box_t = [cx + size * 0.04, cy - size * 0.17, cx + size * 0.28, cy + size * 0.01]
    box_b = [cx + size * 0.04, cy - size * 0.01, cx + size * 0.28, cy + size * 0.17]
    draw.arc(box_t, start=-160, end=90, fill=FG, width=int(w))
    draw.arc(box_b, start=-90, end=160, fill=FG, width=int(w))


def build_master() -> Image.Image:
    img = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Ban kinh bo goc ~22% - gan voi kieu icon cua Windows 11.
    draw.rounded_rectangle([0, 0, MASTER - 1, MASTER - 1], radius=int(MASTER * 0.22), fill=BG)
    _draw_text(draw, MASTER)
    return img


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    master = build_master()

    png_path = OUT_DIR / "veo3.png"
    master.resize((256, 256), Image.LANCZOS).save(png_path, format="PNG")

    ico_path = OUT_DIR / "veo3.ico"
    # Pillow tu resize cho tung size, nhung tu resize bang LANCZOS roi truyen
    # append_images cho net hon o 16/32px.
    frames = [master.resize((s, s), Image.LANCZOS) for s in ICO_SIZES]
    frames[-1].save(ico_path, format="ICO",
                    sizes=[(s, s) for s in ICO_SIZES],
                    append_images=frames[:-1])

    print(f"OK: {ico_path}  ({ico_path.stat().st_size} bytes, {len(ICO_SIZES)} kich thuoc)")
    print(f"OK: {png_path}  ({png_path.stat().st_size} bytes)")
    if _load_font(64) is None:
        print("CANH BAO: khong tim thay font dam nao - da dung ban ve du phong.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

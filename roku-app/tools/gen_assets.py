"""Gera ícones, splash e a seta da tela de pareamento do app TV'sWEB.

Uso (a partir de roku-app/):  python3 tools/gen_assets.py
Precisa de Pillow. Usa a Barlow Condensed de fonts/ (a mesma do painel DVRweb)
e a DejaVu Sans do sistema só para desenhar a seta, que a Barlow não tem.
Tamanhos exigidos pela Roku: ícone FHD 540x405, HD 290x218, SD 246x140;
splash FHD 1920x1080, HD 1280x720, SD 720x480.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / "images"
BOLD = str(ROOT / "fonts" / "BarlowCondensed-700.ttf")
ARROW_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

RACK = "#1b1d1f"      # fundo (rack)
PANEL = "#34383c"     # tela apagada do mosaico
CABO = "#E0701F"      # cabo laranja do TV'sWEB (no hub)
BRAND = "#1f64c8"
INK = "#eceef0"


def mosaic_mark(draw, x, y, size):
    """Marca 2x2: quatro telas, uma acesa em azul."""
    gap = max(2, size // 14)
    cell = (size - gap) // 2
    for i in range(4):
        cx = x + (i % 2) * (cell + gap)
        cy = y + (i // 2) * (cell + gap)
        draw.rectangle([cx, cy, cx + cell, cy + cell], fill=BRAND if i == 0 else PANEL)


def icon(w, h, name):
    img = Image.new("RGB", (w, h), RACK)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, max(3, h // 45)], fill=CABO)
    mark = int(h * 0.30)
    gap = int(h * 0.07)
    text = "TV'sWEB"
    size = int(h * 0.26)
    while True:  # a marca + o texto ocupam no máximo 84% da largura
        font = ImageFont.truetype(BOLD, size)
        tw = d.textlength(text, font=font)
        if mark + gap + tw <= w * 0.84:
            break
        size -= 1
    x = (w - (mark + gap + tw)) // 2
    mosaic_mark(d, x, (h - mark) // 2, mark)
    d.text((x + mark + gap, h // 2), text, font=font, fill=INK, anchor="lm")
    img.save(IMAGES / name)


def splash(w, h, name):
    img = Image.new("RGB", (w, h), RACK)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, max(4, h // 135)], fill=CABO)
    mark = int(h * 0.12)
    mosaic_mark(d, (w - mark) // 2, int(h * 0.30), mark)
    d.text((w // 2, int(h * 0.56)), "TV'sWEB", font=ImageFont.truetype(BOLD, int(h * 0.13)), fill=INK, anchor="mm")
    img.save(IMAGES / name)


def arrow(name):
    img = Image.new("RGBA", (72, 72), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((36, 38), "→", font=ImageFont.truetype(ARROW_FONT, 64), fill=CABO, anchor="mm")
    img.save(IMAGES / name)


if __name__ == "__main__":
    IMAGES.mkdir(exist_ok=True)
    icon(540, 405, "icon_focus_fhd.png")
    icon(290, 218, "icon_focus_hd.png")
    icon(246, 140, "icon_focus_sd.png")
    splash(1920, 1080, "splash_fhd.png")
    splash(1280, 720, "splash_hd.png")
    splash(720, 480, "splash_sd.png")
    arrow("arrow.png")
    print("imagens geradas em", IMAGES)

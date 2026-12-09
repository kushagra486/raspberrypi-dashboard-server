"""Draw the JARVIS OS boot splash: arc-reactor rings and the name, gold on navy.

    python3 make_splash.py OUT.png

Needs Pillow (python3-pil). Drawn on the Pi at install time, so no image is
kept in the repository.
"""
import math
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1920, 1080
BG = (3, 8, 16)
GOLD = (255, 190, 64)
DIM = (140, 100, 30)
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


def font(size):
    for path in FONTS:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def main(out):
    glow = Image.new("RGB", (W, H), BG)
    g = ImageDraw.Draw(glow)
    cx, cy = W // 2, H // 2 - 70
    for r, width, colour in ((230, 6, DIM), (190, 10, GOLD), (120, 4, GOLD), (60, 30, GOLD)):
        g.ellipse((cx - r, cy - r, cx + r, cy + r), outline=colour, width=width)
    # Segmented outer ring.
    for i in range(24):
        start = i * 15
        g.arc((cx - 270, cy - 270, cx + 270, cy + 270), start, start + 9, fill=GOLD, width=8)
    # Spokes between the inner rings.
    for i in range(10):
        a = math.radians(i * 36)
        g.line((cx + 70 * math.cos(a), cy + 70 * math.sin(a), cx + 115 * math.cos(a), cy + 115 * math.sin(a)),
               fill=DIM, width=6)
    img = Image.blend(glow.filter(ImageFilter.GaussianBlur(18)), glow, 0.65)
    d = ImageDraw.Draw(img)
    title, sub = "J.A.R.V.I.S", "OPERATING SYSTEM"
    tf, sf = font(96), font(34)
    tw = d.textlength(title, font=tf)
    d.text(((W - tw) / 2, cy + 300), title, font=tf, fill=GOLD)
    sw = d.textlength(sub, font=sf)
    d.text(((W - sw) / 2, cy + 420), sub, font=sf, fill=DIM)
    img.save(out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "splash.png")

"""Draws the Delegate icon and writes icon.png / icon.ico / icon.icns into packaging/build-assets/."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).parent / "build-assets"
S = 1024


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def draw():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # diagonal gradient square
    top, bottom = (124, 156, 255), (167, 139, 250)
    grad = Image.new("RGB", (S, S))
    px = grad.load()
    for y in range(S):
        for x in range(S):
            px[x, y] = lerp(top, bottom, (x + y) / (2 * S))
    mask = Image.new("L", (S, S), 0)
    m = 100  # macOS-style inset
    ImageDraw.Draw(mask).rounded_rectangle([m, m, S - m, S - m], radius=200, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    # three stacked "queue" bars on the left, an arrow sending them right
    bx, bw, bh = 250, 250, 70
    for i, y in enumerate((330, 477, 624)):
        d.rounded_rectangle([bx, y, bx + bw - i * 50, y + bh], radius=35,
                            fill=(255, 255, 255, 255 - i * 70))
    # arrow
    d.rounded_rectangle([540, 477, 700, 547], radius=35, fill=white)
    d.polygon([(660, 380), (790, 512), (660, 644)], fill=white)
    return img


def main():
    OUT.mkdir(exist_ok=True)
    img = draw()
    img.save(OUT / "icon.png")
    img.resize((512, 512), Image.LANCZOS).save(OUT / "icon-512.png")
    img.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    img.save(OUT / "icon.icns")
    print("icons written to", OUT)


if __name__ == "__main__":
    main()

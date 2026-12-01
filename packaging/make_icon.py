"""產生 App 圖示（packaging/ConcertCut.icns）：和網頁左上角一樣的漸層方塊加上 M 字。"""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZE = 1024
COLORS = [(255, 92, 147), (255, 181, 71), (57, 198, 211), (255, 92, 147)]


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def conic(size):
    img = Image.new("RGB", (size, size))
    px = img.load()
    c = size / 2
    for y in range(size):
        for x in range(size):
            ang = (math.degrees(math.atan2(y - c, x - c)) + 200) % 360 / 360
            seg = ang * (len(COLORS) - 1)
            i = min(int(seg), len(COLORS) - 2)
            px[x, y] = lerp(COLORS[i], COLORS[i + 1], seg - i)
    return img


def make_png(path: Path) -> None:
    canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    inset, radius = 100, 185  # macOS 圖示的圓角方塊比例
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle([inset, inset, SIZE - inset, SIZE - inset], radius, fill=255)
    shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([inset, inset + 14, SIZE - inset, SIZE - inset + 14], radius, fill=(0, 0, 0, 110))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    bg = Image.new("RGBA", (SIZE, SIZE), (20, 21, 25, 255))
    canvas.paste(bg, (0, 0), mask)
    # 中間的漸層小方塊
    tile = conic(420).convert("RGBA")
    tmask = Image.new("L", (420, 420), 0)
    ImageDraw.Draw(tmask).rounded_rectangle([0, 0, 419, 419], 110, fill=255)
    canvas.paste(tile, (302, 230), tmask)
    # 下方的 M 字線條（像網頁 favicon）
    d = ImageDraw.Draw(canvas)
    pts = [(330, 790), (330, 690), (512, 750), (694, 690), (694, 790)]
    d.line(pts, fill=(255, 92, 147, 255), width=46, joint="curve")
    canvas.save(path)


def main(out: str) -> None:
    out_path = Path(out)
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "icon.png"
        make_png(png)
        iconset = Path(tmp) / "ConcertCut.iconset"
        iconset.mkdir()
        base = Image.open(png)
        for s in (16, 32, 128, 256, 512):
            base.resize((s, s), Image.LANCZOS).save(iconset / f"icon_{s}x{s}.png")
            base.resize((s * 2, s * 2), Image.LANCZOS).save(iconset / f"icon_{s}x{s}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out_path)], check=True)
        base.resize((256, 256), Image.LANCZOS).save(out_path.with_suffix(".png"))
    print(f"圖示：{out_path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "packaging/ConcertCut.icns")

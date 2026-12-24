from __future__ import annotations

from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "skyisthelimit.png"

OUT_DOCS_LOGO = REPO_ROOT / "docs" / "assets" / "logo.png"
OUT_UI_LOGO = REPO_ROOT / "win-driver" / "UI" / "sky-ui" / "assets" / "logo.png"
OUT_ICO = REPO_ROOT / "win-driver" / "Assets" / "app.ico"


def main() -> int:
    if not SRC.exists():
        raise FileNotFoundError(f"Missing logo source: {SRC}")

    img = Image.open(SRC).convert("RGBA")
    w, h = img.size

    # Center-crop to exact square
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    img = img.crop((left, top, left + side, top + side))

    # Inset-crop ~2.0% to remove any dark outer edge halo
    inset = max(1, int(round(side * 0.02)))
    img = img.crop((inset, inset, side - inset, side - inset))
    side = img.size[0]

    # 4x supersampled anti-aliased rounded-square alpha mask (22.5% radius)
    scale = 4
    big = side * scale
    radius = int(round(big * 0.225))
    mask_big = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(mask_big)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=255)
    mask = mask_big.resize((side, side), Image.Resampling.LANCZOS)

    img.putalpha(mask)

    # Verify all 4 outer corners are strictly transparent
    arr = np.array(img)
    corners = [arr[0, 0, 3], arr[0, -1, 3], arr[-1, 0, 3], arr[-1, -1, 3]]
    assert all(int(a) == 0 for a in corners), f"Corners not transparent: {corners}"

    # Export production PNGs
    OUT_DOCS_LOGO.parent.mkdir(parents=True, exist_ok=True)
    OUT_UI_LOGO.parent.mkdir(parents=True, exist_ok=True)
    OUT_ICO.parent.mkdir(parents=True, exist_ok=True)

    img.resize((512, 512), Image.Resampling.LANCZOS).save(OUT_DOCS_LOGO, "PNG")
    img.resize((256, 256), Image.Resampling.LANCZOS).save(OUT_UI_LOGO, "PNG")

    # Export multi-resolution RGBA .ico
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    img_256.save(OUT_ICO, format="ICO", sizes=sizes)

    print(f"LOGO OK | docs={OUT_DOCS_LOGO} | ui={OUT_UI_LOGO} | ico={OUT_ICO} | corners={corners}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

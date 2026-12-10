"""由 build/icon_source.png 生成应用图标（多尺寸 .ico，圆角透明）。

- 输入：build/icon_source.png（用户提供）
- 输出：build/app.ico（exe 图标，PyInstaller 用）
        serial_tool/resources/app.ico（窗口标题栏图标，运行时加载）

直接运行：python build/make_icon.py
"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (256, 128, 64, 48, 32, 16)
ROUND_RATIO = 0.12  # 圆角半径 = 边长的 12%


def _rounded_square(img: Image.Image) -> Image.Image:
    """居中裁成正方形并加圆角 alpha（去掉贴纸四周的白底）。"""
    img = img.convert("RGBA")
    side = min(img.size)
    left = (img.width - side) // 2
    top = (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side))

    radius = max(1, int(side * ROUND_RATIO))
    mask = Image.new("L", (side, side), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, side - 1, side - 1), radius=radius, fill=255)
    img.putalpha(mask)
    return img


def build_ico(src: Path, ico_path: Path, res_copy: Path) -> None:
    base = _rounded_square(Image.open(src))
    icons = [base.resize((s, s), Image.Resampling.LANCZOS) for s in SIZES]
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    icons[0].save(ico_path, format="ICO", sizes=[(s, s) for s in SIZES])
    res_copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ico_path, res_copy)
    print(f"已生成 {ico_path}（{ico_path.stat().st_size} 字节）")
    print(f"已复制 {res_copy}")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    build_ico(
        root / "build" / "icon_source.png",
        root / "build" / "app.ico",
        root / "serial_tool" / "resources" / "app.ico",
    )

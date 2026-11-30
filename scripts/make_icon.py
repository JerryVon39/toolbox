"""生成打包用 Windows 图标（.ico）：仪器台风格橙底 + 白色推子。

用法：py scripts/make_icon.py [输出路径]（默认 dist/toolbox.ico）
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ORANGE = (232, 93, 38, 255)
WHITE = (255, 255, 255, 255)
DARK = (30, 32, 34, 255)


def _draw(size: int) -> Image.Image:
    scale = size / 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    radius = max(2, int(56 * scale))
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=ORANGE)

    # 三条竖轨 + 白色推子（仪器台滑块意象）
    track_x = [int(size * ratio) for ratio in (0.30, 0.50, 0.70)]
    knob_y = [int(size * ratio) for ratio in (0.38, 0.60, 0.46)]
    track_width = max(2, int(10 * scale))
    knob_radius = max(3, int(16 * scale))
    for x, y in zip(track_x, knob_y):
        draw.line(
            (x, int(size * 0.18), x, int(size * 0.82)),
            fill=WHITE,
            width=track_width,
        )
        draw.ellipse(
            (x - knob_radius, y - knob_radius, x + knob_radius, y + knob_radius),
            fill=WHITE,
            outline=ORANGE,
            width=max(1, int(3 * scale)),
        )

    # 底部信号灯
    dot_radius = max(2, int(9 * scale))
    dot_y = int(size * 0.90)
    for offset in (-1, 0, 1):
        x = int(size * 0.5) + offset * int(size * 0.10)
        fill = WHITE if offset == 0 else DARK
        draw.ellipse(
            (x - dot_radius, dot_y - dot_radius, x + dot_radius, dot_y + dot_radius),
            fill=fill,
        )
    return image


def main(argv: list[str]) -> int:
    target = Path(argv[0]) if argv else Path("dist/toolbox.ico")
    target.parent.mkdir(parents=True, exist_ok=True)
    largest = _draw(256)
    largest.save(
        target,
        format="ICO",
        sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)],
    )
    print(f"图标已生成：{target}（{target.stat().st_size} B）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

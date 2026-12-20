"""Qwen Proxy's menu and launcher artwork. image() needs Pillow, importing this module does not."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL.Image import Image

__all__ = ["image"]

_INK = "#041417"
_COLORS = {
    "running": "#4fcfe0",
    "external": "#91baff",
    "starting": "#ffce69",
    "stopping": "#ff995f",
    "stopped": "#a2afb7",
    "error": "#ff7478",
}


def image(state: str = "running", size: int = 64) -> Image:
    """Draw the dashboard Q without relying on an installed font."""
    from PIL import Image, ImageDraw

    color = _COLORS.get(state, _COLORS["running"])
    # Supersample the 32-unit mark, including when exporting a 1024px launcher.
    scale = max(8, (size * 2 + 31) // 32)
    side = 32 * scale
    icon = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((0, 0, side - 1, side - 1), 9 * scale, fill=color)
    draw.ellipse((7 * scale, 6 * scale, 25 * scale - 1, 25 * scale - 1), fill=_INK)
    draw.ellipse((12 * scale, 10 * scale, 20 * scale - 1, 21 * scale - 1), fill=color)
    draw.polygon([(x * scale, y * scale) for x, y in ((15, 18), (20, 18), (27, 27), (21, 27))], fill=_INK)
    if state in ("stopped", "error"):
        # A square and a warning dot also distinguish these without colour.
        badge = (22 * scale, scale, 31 * scale - 1, 10 * scale - 1)
        draw.rounded_rectangle(badge, (1 if state == "stopped" else 5) * scale, fill=_INK,
                               outline=color, width=scale)
    return icon.resize((size, size), Image.Resampling.LANCZOS)

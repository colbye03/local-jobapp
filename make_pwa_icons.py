#!/usr/bin/env python3
"""Regenerate Northstar's home-screen icons into pwa_assets/ (developer tool; needs Pillow).

The PNG files are committed, so the running application never needs Pillow. Run this only when the
mark changes, then bump nothing else: the service-worker version is derived from the file contents.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent / "pwa_assets"
SUPERSAMPLE = 4
BACKGROUND_TOP, BACKGROUND_BOTTOM = (20, 34, 49), (8, 12, 20)
ACCENT, ACCENT_DEEP = (112, 227, 196), (62, 196, 166)
# The same four-point star as the in-app brand mark (CSS clip-path in northstar_ui.py).
STAR = [(50, 0), (61, 39), (100, 50), (61, 61), (50, 100), (39, 61), (0, 50), (39, 39)]


def gradient(size):
    column = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / (size - 1)
        column.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(BACKGROUND_TOP, BACKGROUND_BOTTOM)))
    return column.resize((size, size))


def star_layer(size, extent):
    """The star, scaled so its tips span `extent` of the canvas, with a soft teal glow behind it."""
    half = size * extent / 2
    centre = size / 2
    points = [(centre + (x - 50) / 50 * half, centre + (y - 50) / 50 * half) for x, y in STAR]
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(glow).polygon(points, fill=ACCENT + (150,))
    glow = glow.filter(ImageFilter.GaussianBlur(size * 0.045))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    top = Image.new("RGB", (size, size), ACCENT)
    bottom = Image.new("RGB", (size, size), ACCENT_DEEP)
    ramp = Image.linear_gradient("L").resize((size, size))
    fill = Image.composite(bottom, top, ramp)
    ring = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    radius = size * extent * 0.62
    ImageDraw.Draw(ring).ellipse((centre - radius, centre - radius, centre + radius, centre + radius),
                                 outline=ACCENT + (70,), width=max(2, round(size * 0.008)))
    layer = Image.alpha_composite(glow, ring)
    layer.paste(fill, (0, 0), mask)
    return layer


def icon(size, rounded, extent):
    big = size * SUPERSAMPLE
    canvas = gradient(big).convert("RGBA")
    canvas = Image.alpha_composite(canvas, star_layer(big, extent))
    if rounded:
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=round(big * 0.22), fill=255)
        canvas.putalpha(mask)
    return canvas.resize((size, size), Image.LANCZOS)


def main():
    OUT.mkdir(exist_ok=True)
    # Transparent rounded icons for "any"; opaque full-bleed squares where the OS applies its own mask.
    icon(192, True, 0.56).save(OUT / "icon-192.png", optimize=True)
    icon(512, True, 0.56).save(OUT / "icon-512.png", optimize=True)
    icon(512, False, 0.42).convert("RGB").save(OUT / "icon-maskable-512.png", optimize=True)
    icon(180, False, 0.56).convert("RGB").save(OUT / "apple-touch-icon.png", optimize=True)
    icon(32, True, 0.64).save(OUT / "favicon-32.png", optimize=True)
    for path in sorted(OUT.glob("*.png")):
        print(path.name, path.stat().st_size, "bytes")


if __name__ == "__main__":
    main()

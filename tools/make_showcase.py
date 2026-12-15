#!/usr/bin/env python3
"""
Combine 4 dashboard screenshots into a single clean 2x2 showcase PNG for README documentation.
Usage:
    python3 tools/make_showcase.py dashboard.png topology.png persons.png clusters.png
"""

import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def make_grid(inputs, out_path: Path, labels=None, cell_w: int = 960, cell_h: int = 600) -> None:
    if labels is None:
        labels = ["Live Dashboard", "Edge Fleet & Topology", "Personnel & Watchlists", "Unknown Face Clusters"]

    pad = 24
    title_h = 44
    hdr_h = 72
    w = pad + 2 * cell_w + pad + pad
    h = hdr_h + 2 * (title_h + cell_h + pad) + pad

    canvas = Image.new("RGB", (w, h), (11, 17, 32))
    draw = ImageDraw.Draw(canvas)
    try:
        font_hdr = ImageFont.load_default(size=24)
        font_lbl = ImageFont.load_default(size=18)
    except TypeError:
        font_hdr = ImageFont.load_default()
        font_lbl = ImageFont.load_default()

    draw.text((pad, 22), "Jetson Face LCC Server - Command Dashboard Showcase", fill=(56, 189, 248), font=font_hdr)

    for idx, img_path in enumerate(inputs[:4]):
        r, c = divmod(idx, 2)
        x0 = pad + c * (cell_w + pad)
        y0 = hdr_h + r * (title_h + cell_h + pad)

        draw.rectangle([x0 - 2, y0 - 2, x0 + cell_w + 2, y0 + title_h + cell_h + 2], outline=(51, 65, 85), width=2)
        draw.rectangle([x0, y0, x0 + cell_w, y0 + title_h], fill=(30, 41, 59))
        lbl = labels[idx] if idx < len(labels) else f"View {idx + 1}"
        draw.text((x0 + 16, y0 + 11), lbl, fill=(226, 232, 240), font=font_lbl)

        im = Image.open(img_path).convert("RGB").resize((cell_w, cell_h), Image.Resampling.LANCZOS)
        canvas.paste(im, (x0, y0 + title_h))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG", optimize=True)
    print(f"Saved composite showcase -> {out_path} ({canvas.size[0]}x{canvas.size[1]})")


def main():
    parser = argparse.ArgumentParser(description="Stitch 4 dashboard screenshots into a 2x2 showcase image")
    parser.add_argument("images", nargs=4, help="Paths to 4 dashboard screenshots")
    parser.add_argument("--out", default="assets/dashboard_showcase.png", help="Output PNG path")
    parser.add_argument("--labels", nargs=4, default=None, help="Optional custom titles for the 4 panels")
    args = parser.parse_args()
    make_grid(args.images, Path(args.out), labels=args.labels)


if __name__ == "__main__":
    main()

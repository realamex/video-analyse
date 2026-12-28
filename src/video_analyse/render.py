import os
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont


PROFILES = {
    "gemini": (2048, (4, 4)), "deepseek": (2048, (4, 4)), "qwen": (2048, (4, 4)),
    "gpt": (2048, (4, 3)), "grok": (2048, (4, 3)), "claude": (1568, (3, 3)),
    "kimi": (1568, (3, 3)), "minimax": (1288, (3, 2)), "safe": (1280, (3, 2)),
}


def grid_size(value):
    match = re.fullmatch(r"([1-9]\d*)[x×]([1-9]\d*)", value)
    if not match:
        raise ValueError("grid must be CxR with positive dimensions")
    return tuple(map(int, match.groups()))


def profile_settings(profile=None, grid=None):
    name = profile or os.getenv("VTOOL_PROFILE", "safe")
    if name not in PROFILES:
        raise ValueError(f"unknown profile: {name}")
    edge, shape = PROFILES[name]
    if profile is None:
        edge = int(os.getenv("VTOOL_MAX_EDGE", edge))
        if grid is None and "VTOOL_GRID" in os.environ:
            shape = grid_size(os.environ["VTOOL_GRID"])
    if grid is not None:
        shape = grid_size(grid)
    if edge < max(2 * shape[0] - 1, 2 * shape[1] - 1):
        raise ValueError("max edge is too small for the selected grid")
    return name, edge, shape


def parse_roi(value):
    try:
        x1, y1, x2, y2 = map(float, value.split(","))
    except ValueError:
        raise ValueError("ROI must be x1,y1,x2,y2") from None
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        raise ValueError("ROI coordinates must be ordered inside [0, 1]")
    return x1, y1, x2, y2


def crop(image, roi):
    if roi is None:
        return image
    x1, y1, x2, y2 = roi
    left, top = int(x1 * image.width), int(y1 * image.height)
    right = max(left + 1, round(x2 * image.width))
    bottom = max(top + 1, round(y2 * image.height))
    return image.crop((left, top, right, bottom))


def baseline_anchor(image, index):
    rgb = np.asarray(image, dtype=np.float32)
    border = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]))
    background = np.median(border, axis=0)
    y, x = np.nonzero(np.sum((rgb - background) ** 2, axis=2) > 35 ** 2)
    if not 0.01 <= len(x) / (image.width * image.height) <= 0.85:
        return {"frame": index, "mode": "grid"}
    return {"frame": index, "mode": "foreground_anchor", "x": round(float(x.mean()), 2),
            "y": round(float(np.quantile(y, 0.98)), 2)}


def overlay(image, baseline, original_size):
    if baseline is None:
        return image
    image = image.copy()
    draw = ImageDraw.Draw(image, "RGBA")
    if baseline["mode"] == "grid":
        xs = [int(image.width * f) for f in (0.25, 0.5, 0.75)]
        ys = [int(image.height * f) for f in (0.25, 0.5, 0.75)]
        color = (235, 235, 235, 135)
    else:
        xs = [min(image.width - 1, round(baseline["x"] * image.width / original_size[0]))]
        ys = [min(image.height - 1, round(baseline["y"] * image.height / original_size[1]))]
        color = (255, 221, 109, 215)
    for x in xs:
        for y in range(0, image.height, 8):
            draw.line((x, y, x, min(y + 3, image.height - 1)), fill=color)
    for y in ys:
        for x in range(0, image.width, 8):
            draw.line((x, y, min(x + 3, image.width - 1), y), fill=color)
    return image


def write_images(directory, frames, raw, edge, grid, baseline):
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    if raw:
        for slot, (row, image) in enumerate(frames):
            path = directory / f"frame-{slot:04d}-f{row['frame']:06d}.png"
            overlay(image, baseline, image.size).save(path)
            paths.append(str(path))
        return paths

    columns, rows = grid
    capacity = columns * rows
    cell_width = (edge - columns + 1) // columns
    max_height = (edge - rows + 1) // rows
    bar = min(23, max_height // 3)
    font_size = max(1, min(14, bar - 3))
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", font_size)
        # Use the bundled Unicode font if Helvetica does not expose the delta glyph.
        if font.getmask("Δ").getbbox() is None:
            font = ImageFont.load_default(size=font_size)
    except OSError:
        font = ImageFont.load_default(size=font_size)
    page = []
    for row, image in frames:
        original_size = image.size
        image.thumbnail((cell_width, max_height - bar), Image.Resampling.LANCZOS)
        page.append((row, overlay(image, baseline, original_size)))
        if len(page) == capacity:
            paths.append(write_page(directory, len(paths), page, columns, cell_width, bar, font))
            page = []
    if page:
        paths.append(write_page(directory, len(paths), page, columns, cell_width, bar, font))
    return paths


def write_page(directory, index, page, columns, cell_width, bar, font):
    cell_height = max(image.height for _, image in page) + bar
    used_rows = (len(page) + columns - 1) // columns
    used_columns = min(len(page), columns)
    canvas = Image.new("RGB", (used_columns * (cell_width + 1) - 1,
                               used_rows * (cell_height + 1) - 1), "#c1c1c1")
    for slot, (row, image) in enumerate(page):
        line, column = divmod(slot, columns)
        cell = Image.new("RGB", (cell_width, cell_height), "#191c20")
        cell.paste(image, ((cell_width - image.width) // 2, bar))
        if bar:
            text = f"f={row['frame']:03d} {row['t']:.3f}s"
            if row.get("delta") is not None:
                text += f" Δ={row['delta']:.3f}"
            ImageDraw.Draw(cell).text((4, 2), text, font=font, fill="white")
        canvas.paste(cell, (column * (cell_width + 1), line * (cell_height + 1)))
    path = directory / f"sheet-{index + 1:03d}.png"
    canvas.save(path, compress_level=1)
    return str(path)

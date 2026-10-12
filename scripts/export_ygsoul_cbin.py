#!/usr/bin/env python3
"""Export the already-approved YGSoul LVGL pixel arrays as lossless CBin files."""

from __future__ import annotations

import argparse
import re
import struct
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOARD_DIR = ROOT / "main/boards/waveshare/esp32-s3-touch-amoled-1.75"
OUTPUT_DIR = BOARD_DIR / "assets/cbin"
SOURCE_DIR = BOARD_DIR / "assets/source_arrays"

ASSETS = {}

PNG_ASSETS = {
    "ygsoul_music_cover": ("ygsoul_music_cover.png", 190, 190),
    "ygsoul_boot_last": ("ygsoul_boot_last.png", 360, 360),
}


def extract_pixels(path: Path, symbol: str) -> bytes:
    source = path.read_text(encoding="utf-8")
    match = re.search(
        rf"\b{re.escape(symbol)}\s*\[\]\s*=\s*\{{(?P<body>.*?)\}};",
        source,
        re.DOTALL,
    )
    if match is None:
        raise ValueError(f"array not found: {symbol} in {path}")
    return bytes(int(value, 16) for value in re.findall(r"0x([0-9a-fA-F]{2})", match.group("body")))


def build_cbin(source_name: str, symbol: str, color_format: int, width: int, height: int, stride: int) -> bytes:
    pixels = extract_pixels(SOURCE_DIR / source_name, symbol)
    bytes_per_pixel = 3 if color_format == 0x14 else 2
    expected_size = width * height * bytes_per_pixel
    if len(pixels) != expected_size:
        raise ValueError(f"unexpected pixel size for {symbol}: {len(pixels)} != {expected_size}")
    # Portable, pointer-free YGSoul image container.  The runtime validates all
    # fields and copies only the pixel payload to PSRAM before LVGL sees it.
    header = struct.pack(
        "<4sBBHHHI", b"YGI1", color_format, 0, width, height, stride, len(pixels)
    )
    return header + pixels


def build_png_cbin(source_name: str, width: int, height: int) -> bytes:
    pixels = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(BOARD_DIR / "assets" / source_name),
        "-vf", f"scale={width}:{height}", "-pix_fmt", "rgb565le", "-f", "rawvideo", "-",
    ])
    if len(pixels) != width * height * 2:
        raise ValueError(f"unexpected pixel size for {source_name}: {len(pixels)}")
    return struct.pack("<4sBBHHHI", b"YGI1", 0x12, 0, width, height, width * 2, len(pixels)) + pixels


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="verify committed output without writing")
    args = parser.parse_args()

    if not args.check:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    for name, values in ASSETS.items():
        expected = build_cbin(*values)
        output = OUTPUT_DIR / f"{name}.cbin"
        if args.check:
            if not output.is_file() or output.read_bytes() != expected:
                raise SystemExit(f"CBin out of date: {output}")
        else:
            output.write_bytes(expected)
        print(f"{name}: {len(expected)} bytes, pixel payload identical")

    for name, values in PNG_ASSETS.items():
        expected = build_png_cbin(*values)
        output = OUTPUT_DIR / f"{name}.cbin"
        if args.check:
            if not output.is_file() or output.read_bytes() != expected:
                raise SystemExit(f"CBin out of date: {output}")
        else:
            output.write_bytes(expected)
        print(f"{name}: {len(expected)} bytes")


if __name__ == "__main__":
    main()

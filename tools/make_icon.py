"""Draws Reelgain's icon (waveform bars under a ceiling, like the window) and writes loud/ui/loud.ico.

    python tools/make_icon.py
Each size is a PNG inside the .ico, drawn at 4x and averaged down so the edges are smooth.
"""
import os
import struct
import zlib

import numpy as np

BG = (29, 31, 36)
BAR = (76, 194, 255)
HELD = (255, 179, 92)
SIZES = (16, 24, 32, 48, 64, 128, 256)
BARS = (0.38, 0.62, 0.86, 1.0, 0.74, 1.0, 0.52, 0.30)    # heights; 1.0 = touching the ceiling (held)


def draw(size):
    s = size * 4
    y, x = np.mgrid[0:s, 0:s] + 0.5
    img = np.zeros((s, s, 4), dtype=np.float64)
    r = s * 0.22                                          # rounded square
    cx = np.clip(x, r, s - r)
    cy = np.clip(y, r, s - r)
    inside = (x - cx) ** 2 + (y - cy) ** 2 <= r * r
    img[inside] = (*BG, 255)
    pad, n = s * 0.17, len(BARS)
    span = s - 2 * pad
    bw = span / n
    mid, amp = s / 2, s * 0.30
    for i, hgt in enumerate(BARS):
        x0, x1 = pad + i * bw + bw * 0.18, pad + (i + 1) * bw - bw * 0.18
        h = hgt * amp
        bar = (x >= x0) & (x < x1) & (y >= mid - h) & (y < mid + h)
        img[bar] = (*BAR, 255)
        if hgt >= 1.0:
            cap = (x >= x0) & (x < x1) & (((y >= mid - amp) & (y < mid - amp + s * 0.06)) |
                                          ((y < mid + amp) & (y >= mid + amp - s * 0.06)))
            img[cap] = (*HELD, 255)
    img = img.reshape(size, 4, size, 4, 4).mean(axis=(1, 3))
    alpha = img[..., 3:4] / 255.0
    rgb = np.where(alpha > 0, img[..., :3] / np.maximum(alpha, 1e-9), 0)
    return np.dstack([rgb, img[..., 3]]).round().clip(0, 255).astype(np.uint8)


def png(rgba):
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main():
    images = [png(draw(size)) for size in SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in zip(SIZES, images):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "loud", "ui", "loud.ico")
    with open(out, "wb") as f:
        f.write(header + entries + blobs)
    print("wrote", out)


if __name__ == "__main__":
    main()

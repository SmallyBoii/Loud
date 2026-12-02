"""Dev tool: save a PNG of one top-level window by title, using PrintWindow (no screen capture, no clicks).

    python tools/dev/capture_window.py Loud out.png
"""
import ctypes
import struct
import sys
import zlib
from ctypes import wintypes

import numpy as np

PW_RENDERFULLCONTENT = 2


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def write_png(path, rgb):
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def capture(title, path, skip_title_bar=False):
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        raise SystemExit(f"no window titled {title!r}")
    rect = wintypes.RECT()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    wr = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(wr))
    ox, oy = rect.left - wr.left, rect.top - wr.top           # skip the invisible resize border
    fw, fh = wr.right - wr.left, wr.bottom - wr.top
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, fw, fh)
    gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)
    info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), fw, -fh, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(fw * fh * 4)
    gdi32.GetDIBits(mem, bmp, 0, fh, buf, ctypes.byref(info), 0)
    img = np.frombuffer(buf, dtype=np.uint8).reshape(fh, fw, 4)[oy:oy + h, ox:ox + w, 2::-1]
    if skip_title_bar:
        client = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(client))
        img = img[client.y - rect.top:]
        h = len(img)
    write_png(path, np.ascontiguousarray(img))
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    print(f"saved {w}x{h} to {path}")


if __name__ == "__main__":
    capture(sys.argv[1], sys.argv[2])

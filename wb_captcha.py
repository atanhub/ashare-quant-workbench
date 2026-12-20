# -*- coding: utf-8 -*-
"""零依赖数字图形验证码：直接生成 PNG，不依赖 Pillow 或系统字体。"""
from __future__ import annotations

import base64
import binascii
import random
import struct
import zlib

_DIGITS = "0123456789"
_FONT = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
}


def _png_bytes(width: int, height: int, pixels: bytearray) -> bytes:
    raw = bytearray()
    stride = width * 3
    for y in range(height):
        raw.append(0)
        raw.extend(pixels[y * stride:(y + 1) * stride])

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = binascii.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def render_png(code: str, width: int = 132, height: int = 48, scale: int = 4) -> bytes:
    rnd = random.Random()
    pixels = bytearray(width * height * 3)

    # 深色底，和登录页风格一致。
    bg = (7, 16, 14)
    for i in range(0, len(pixels), 3):
        pixels[i:i + 3] = bytes(bg)

    def set_px(x: int, y: int, color: tuple[int, int, int]):
        if 0 <= x < width and 0 <= y < height:
            idx = (y * width + x) * 3
            pixels[idx:idx + 3] = bytes(color)

    # 噪点。
    for _ in range(width * height // 18):
        x = rnd.randrange(width)
        y = rnd.randrange(height)
        green = rnd.randint(55, 145)
        set_px(x, y, (rnd.randint(20, 70), green, rnd.randint(70, 130)))

    # 干扰线。
    for _ in range(4):
        x0, y0 = rnd.randrange(width), rnd.randrange(height)
        x1, y1 = rnd.randrange(width), rnd.randrange(height)
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        color = (rnd.randint(35, 90), rnd.randint(120, 210), rnd.randint(120, 190))
        for i in range(steps + 1):
            x = int(x0 + (x1 - x0) * i / steps)
            y = int(y0 + (y1 - y0) * i / steps)
            set_px(x, y, color)

    # 字符逐像素放大；不把答案作为 SVG/文本节点输出。
    char_w = 5 * scale
    gap = 7
    total_w = len(code) * char_w + (len(code) - 1) * gap
    x_start = max(8, (width - total_w) // 2)
    for ci, ch in enumerate(code[:6]):
        glyph = _FONT.get(ch) or _FONT["0"]
        base_x = x_start + ci * (char_w + gap)
        base_y = 8 + rnd.randint(-2, 4)
        color = (
            rnd.randint(120, 190),
            rnd.randint(220, 255),
            rnd.randint(190, 235),
        )
        for row, line in enumerate(glyph):
            for col, on in enumerate(line):
                if on != "1":
                    continue
                for dy in range(scale):
                    for dx in range(scale):
                        set_px(base_x + col * scale + dx, base_y + row * scale + dy, color)

    return _png_bytes(width, height, pixels)


def render_data_uri(code: str) -> str:
    return "data:image/png;base64," + base64.b64encode(render_png(code)).decode("ascii")

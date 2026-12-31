"""把官网 logo 的白底抠成透明，并生成深色主题专用版本。

- official-logo-light.png : 透明底 + 原色（黑色文字），用于浅色模式
- official-logo-dark.png  : 透明底 + 白色文字（保留彩色图标），用于深色模式

只用标准库，不依赖 Pillow。
"""
import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
IMG_DIR = os.path.join(ROOT, "frontend", "images")
SRC = os.path.join(IMG_DIR, "official-logo.png")
DST_LIGHT = os.path.join(IMG_DIR, "official-logo-light.png")
DST_DARK = os.path.join(IMG_DIR, "official-logo-dark.png")


def read_png(path):
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not png"
    pos, idat = 8, bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            assert depth == 8 and color == 6 and interlace == 0, "expect RGBA8 non-interlaced"
        elif ctype == b"IDAT":
            idat += chunk
        pos += 12 + length
    raw = zlib.decompress(bytes(idat))
    stride = width * 4
    rows, prev, p = [], bytearray(stride), 0
    for _ in range(height):
        filt = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if filt == 1:
            for i in range(4, stride):
                line[i] = (line[i] + line[i - 4]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                a = line[i - 4] if i >= 4 else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                a = line[i - 4] if i >= 4 else 0
                b = prev[i]
                c = prev[i - 4] if i >= 4 else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        rows.append(line)
        prev = line
    return width, height, rows


def chunk(ctype, payload):
    return (struct.pack(">I", len(payload)) + ctype + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF))


def write_png(path, width, height, rows):
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    out = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(out)


def convert(rows, dark=False):
    result = []
    for line in rows:
        out = bytearray(line)
        for i in range(0, len(line), 4):
            r, g, b, a = line[i], line[i + 1], line[i + 2], line[i + 3]
            mn, mx = min(r, g, b), max(r, g, b)
            sat = mx - mn
            if mn >= 250:
                out[i] = out[i + 1] = out[i + 2] = out[i + 3] = 0
                continue
            # 低饱和像素 = 文字/灰边/白底混合，按与白色的混合比例还原 alpha
            if sat <= 45:
                if mn >= 200:
                    alpha = max(0, min(255, round((255 - mn) * 255 / 55)))
                else:
                    alpha = 255
                if alpha == 0:
                    out[i] = out[i + 1] = out[i + 2] = out[i + 3] = 0
                    continue
                ar = alpha / 255.0
                fg = [max(0, min(255, round((v - 255 * (1 - ar)) / ar))) for v in (r, g, b)]
                if dark:
                    fg = [255 - v for v in fg]
                out[i], out[i + 1], out[i + 2] = fg
                out[i + 3] = min(a, alpha)
            # 彩色图标像素保持原样（包含透明通道）
        result.append(out)
    return result


def main():
    width, height, rows = read_png(SRC)
    write_png(DST_LIGHT, width, height, convert(rows, dark=False))
    write_png(DST_DARK, width, height, convert(rows, dark=True))
    print("OK", width, height, os.path.getsize(DST_LIGHT), os.path.getsize(DST_DARK))


if __name__ == "__main__":
    main()

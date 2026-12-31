# -*- coding: utf-8 -*-
"""生成浏览器标签页图标 favicon.ico。

取官网 logo 左侧的圆形图标部分，缩放到 32x32，输出多尺寸 ICO。
只用标准库，不依赖 Pillow。
"""
import os
import struct

from make_logo_transparent import read_png, write_png

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
IMG_DIR = os.path.join(ROOT, "frontend", "images")
SRC = os.path.join(IMG_DIR, "official-logo-light.png")
ICO = os.path.join(ROOT, "frontend", "favicon.ico")


def find_icon_box(rows, w, h):
    """自动定位 logo 左侧的彩色图形标志区域。

    官网 logo 的构成是「左侧彩色图形标志 + 右侧黑色文字」。
    判据：逐列取非透明像素的平均色，彩色（RGB 差异大）的列属于图形标志，
    黑色/灰色的列属于文字。取最靠左的连续彩色列段即为标志区域。
    """
    # 逐列判定：是否有彩色像素
    col_colored = []
    for x in range(w):
        colored = 0
        for y in range(h):
            i = 4 * x
            a = rows[y][i + 3]
            if a > 30:
                r, g, b = rows[y][i], rows[y][i + 1], rows[y][i + 2]
                if max(r, g, b) - min(r, g, b) > 40:  # 饱和度足够 = 彩色
                    colored += 1
        col_colored.append(colored)

    segments = []
    start = None
    for x in range(w):
        if col_colored[x] > 0:
            if start is None:
                start = x
        else:
            if start is not None:
                segments.append((start, x))
                start = None
    if start is not None:
        segments.append((start, w))

    # 取最长的彩色段作为图形标志
    if not segments:
        return (0, 0, min(w, h), min(w, h))
    x0, x1 = max(segments, key=lambda s: s[1] - s[0])

    # 在该横向范围内，精确求彩色像素的纵向范围
    ys = []
    for y in range(h):
        for x in range(x0, x1):
            i = 4 * x
            if rows[y][i + 3] > 60:
                r, g, b = rows[y][i], rows[y][i + 1], rows[y][i + 2]
                if max(r, g, b) - min(r, g, b) > 40:
                    ys.append(y)
                    break
    if ys:
        y0, y1 = min(ys), max(ys)
    else:
        y0, y1 = 0, h - 1

    # 图形本身可能是椭圆（原图球体 199x229，略扁）。
    # 用「覆盖整幅图形的外接圆」做正方形框，图形完整落在框内且不变形。
    gw = x1 - x0
    gh = y1 - y0
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    radius = max(gw, gh) / 2.0
    nx0 = int(round(cx - radius))
    ny0 = int(round(cy - radius))
    nx1 = int(round(cx + radius))
    ny1 = int(round(cy + radius))
    # 边界收敛到图片内
    nx0 = max(nx0, 0); ny0 = max(ny0, 0)
    nx1 = min(nx1, w); ny1 = min(ny1, h)
    return (nx0, ny0, nx1, ny1)


def crop_scale(rows, w, h, box, size):
    """从 (x0,y0,x1,y1) 区域裁剪，等比缩放并居中到 size x size 画布。

    等比而非拉伸——官网标志是略扁的球体，直接拉伸会变形。
    """
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    # 等比缩放到画布内
    scale = min(size / bw, size / bh)
    dw = max(int(round(bw * scale)), 1)
    dh = max(int(round(bh * scale)), 1)
    off_x = (size - dw) // 2
    off_y = (size - dh) // 2

    out = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            # 目标像素是否落在图形内
            gx = x - off_x
            gy = y - off_y
            if 0 <= gx < dw and 0 <= gy < dh:
                sx = x0 + gx * bw // dw
                sy = y0 + gy * bh // dh
                i = 4 * sx
                row.extend(rows[sy][i:i + 4])
            else:
                row.extend((0, 0, 0, 0))
        out.append(row)
    return out


def png_bytes(rows, w, h):
    """把 RGBA 行数据编码成 PNG 字节流。"""
    raw = bytearray()
    for r in rows:
        raw.append(0)
        raw.extend(r)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib_crc(tag + data))

    import zlib
    out = b"\x89PNG\r\n\x1a\n"
    out += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    out += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    out += chunk(b"IEND", b"")
    return out


def zlib_crc(data):
    import zlib
    return zlib.crc32(data) & 0xFFFFFFFF


def build_ico(pngs):
    """把若干 PNG 打包成 ICO（Vista+ 支持 PNG 压缩条目）。"""
    n = len(pngs)
    header = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    entries, blobs = b"", b""
    for size, data in pngs:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return header + entries + blobs


def simplify(rows, w, h, size):
    """小尺寸简化版：把点阵球体填成实心球，保留蓝青渐变。

    官网标志是由上百个圆点构成的球体，缩小到 16px 时点与点之间会糊成一片。
    这里按「是否落在球的轮廓内 + 到中心的距离」推算每点的颜色，
    得到一个同色系的实心球，保证小尺寸下依然清晰可辨。
    """
    # 先统计彩色点的包围盒与平均色
    pts = []
    for y in range(h):
        for x in range(w):
            i = 4 * x
            if rows[y][i + 3] > 60:
                r, g, b = rows[y][i], rows[y][i + 1], rows[y][i + 2]
                if max(r, g, b) - min(r, g, b) > 40:
                    pts.append((x, y, r, g, b))
    if not pts:
        return None
    x0 = min(p[0] for p in pts); x1 = max(p[0] for p in pts)
    y0 = min(p[1] for p in pts); y1 = max(p[1] for p in pts)
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    rx = (x1 - x0) / 2.0 or 1.0
    ry = (y1 - y0) / 2.0 or 1.0

    out = []
    for py in range(size):
        row = bytearray()
        for px in range(size):
            # 目标像素映射回源图坐标
            sx = x0 + (px + 0.5) * (x1 - x0 + 1) / size
            sy = y0 + (py + 0.5) * (y1 - y0 + 1) / size
            dx = (sx - cx) / rx
            dy = (sy - cy) / ry
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > 1.0:
                row.extend((0, 0, 0, 0))
                continue
            # 找最近的原始彩色点，取其颜色
            best = None
            best_d = 1e9
            for qx, qy, r, g, b in pts:
                d = (qx - sx) ** 2 + (qy - sy) ** 2
                if d < best_d:
                    best_d = d
                    best = (r, g, b)
            # 边缘做一点柔和过渡
            alpha = 255
            if dist > 0.86:
                alpha = int(255 * (1.0 - dist) / 0.14)
            row.extend((best[0], best[1], best[2], max(alpha, 0)))
        out.append(row)
    return out


def main():
    if not os.path.exists(SRC):
        print(f"[skip] 源图不存在：{SRC}")
        return
    w, h, rows = read_png(SRC)
    box = find_icon_box(rows, w, h)
    print(f"[info] 源图 {w}x{h}，裁剪区域 {box}")
    x0, y0, x1, y1 = box
    icon_rows = [row[4 * x0:4 * x1] for row in rows[y0:y1]]
    iw, ih = x1 - x0, y1 - y0

    pngs = []
    for size in (16, 32, 48):
        # 小尺寸用简化版（实心球），大尺寸用原图（保留点阵细节）
        if size <= 16:
            simple = simplify(icon_rows, iw, ih, size)
            scaled = simple if simple else crop_scale(rows, w, h, box, size)
        else:
            scaled = crop_scale(rows, w, h, box, size)
        pngs.append((size, png_bytes(scaled, size, size)))
    with open(ICO, "wb") as f:
        f.write(build_ico(pngs))
    print(f"[ok] 已生成 {ICO}（{len(pngs)} 个尺寸）")


if __name__ == "__main__":
    main()

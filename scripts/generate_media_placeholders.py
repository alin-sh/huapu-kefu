"""为没有真实封面的媒体条目生成品牌化占位图（SVG）。

设计要点：
- 依据华谱科仪品牌色（深空蓝 #0d1b2a / 金 #c9a86a / 青蓝 #2e7d9a），
  每张图根据标题派生的色相与图形各不相同，绝不重复。
- 图形为抽象的"色谱谱图"（多组峰曲线）+ 品类标签，符合企业文化的商务科技感。
- 输出到 frontend/images/media/ ，前端按 url 引用。

用法：python scripts/generate_media_placeholders.py
"""
import json
import os
import random
import re
import hashlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LIB_PATH = os.path.join(ROOT, "kb", "data", "media_library.json")
OUT_DIR = os.path.join(ROOT, "frontend", "images", "media")

W, H = 640, 360

# 品牌色系：深蓝底 + 金/青峰线
PALETTES = [
    ("#0e1c2b", "#c9a86a", "#2e7d9a"),
    ("#101d2a", "#b08d57", "#3f8fa8"),
    ("#132030", "#d4b478", "#357f9c"),
    ("#0d1a26", "#c09053", "#4a93ab"),
    ("#122231", "#cdb078", "#2f7691"),
    ("#0f1c28", "#bb9760", "#47879f"),
]


def slugify(title, index):
    h = hashlib.md5(f"{title}|{index}".encode("utf-8")).hexdigest()[:10]
    return f"ph-{h}"


def peaks(seed, count=14):
    """根据种子生成确定的谱峰高度序列。"""
    rnd = random.Random(seed)
    hs = []
    base = rnd.uniform(0.22, 0.34)
    for i in range(count):
        v = rnd.uniform(0.04, 0.30)
        if i % 4 == 0:
            v = rnd.uniform(0.45, 0.78)
        hs.append(min(0.82, base + v))
    return hs


def polyline(seed, width, height, count=14):
    hs = peaks(seed, count)
    step = width / (count - 1)
    pts = []
    for i, h in enumerate(hs):
        x = i * step
        y = height - h * height
        pts.append(f"{x:.1f},{y:.1f}")
    return " ".join(pts)


def build_svg(title, kind, index):
    seed = int(hashlib.md5(title.encode("utf-8")).hexdigest()[:8], 16)
    bg, gold, teal = PALETTES[seed % len(PALETTES)]
    label = "视频" if kind == "video" else "应用文献"
    safe_title = (title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    if len(safe_title) > 16:
        safe_title = safe_title[:16] + "…"
    line1 = polyline(seed, W, H, 14)
    line2 = polyline(seed + 7, W, H, 22)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="{bg}"/>
      <stop offset="100%" stop-color="#060d16"/>
    </linearGradient>
    <linearGradient id="gold" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="{teal}"/>
      <stop offset="100%" stop-color="{gold}"/>
    </linearGradient>
  </defs>
  <rect width="{W}" height="{H}" fill="url(#bg)"/>
  <g opacity="0.10" stroke="{gold}" stroke-width="1">
    {''.join(f'<line x1="0" y1="{y}" x2="{W}" y2="{y}"/>' for y in range(40, H, 44))}
  </g>
  <polyline points="{line2}" fill="none" stroke="{teal}" stroke-width="1.6" opacity="0.42"/>
  <polyline points="{line1}" fill="none" stroke="url(#gold)" stroke-width="2.4"
            stroke-linejoin="round" stroke-linecap="round"/>
  <g opacity="0.85">
    <rect x="0" y="0" width="{W}" height="3" fill="url(#gold)"/>
  </g>
  <g transform="translate(40,286)">
    <rect x="0" y="-16" width="46" height="20" rx="2" fill="{gold}" opacity="0.92"/>
    <text x="23" y="-1.5" font-family="Microsoft YaHei, PingFang SC, sans-serif"
          font-size="12" fill="#0e1c2b" text-anchor="middle">{label}</text>
    <text x="60" y="-1" font-family="Microsoft YaHei, PingFang SC, sans-serif"
          font-size="15" fill="#e8e4da">{safe_title}</text>
  </g>
  <text x="{W-40}" y="{H-30}" font-family="Microsoft YaHei, sans-serif" font-size="12"
        fill="{gold}" opacity="0.7" text-anchor="end">ACCHROM TECH</text>
</svg>"""


def main():
    with open(LIB_PATH, encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else data.get("items", [])

    os.makedirs(OUT_DIR, exist_ok=True)
    made = 0
    for i, item in enumerate(items):
        if item.get("cover"):
            continue
        name = f"{slugify(item['title'], i)}.svg"
        path = os.path.join(OUT_DIR, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(build_svg(item["title"], item.get("type", "video"), i))
        item["cover"] = f"images/media/{name}"
        item["cover_placeholder"] = True
        made += 1

    with open(LIB_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"生成占位图 {made} 张 -> {OUT_DIR}")


if __name__ == "__main__":
    main()

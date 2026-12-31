# -*- coding: utf-8 -*-
"""
安谱产品书抓取：抓取 ibook4338 华谱科仪产品书的产品列表与详情页，
提取品牌/型号/产地/简介/详细介绍/技术参数/参考价格，合并进官网知识库。

用法: uv run python scripts/scrape_antpedia.py
输出: 合并后写回 kb/data/knowledge_base.json（保留官网原有页面，按 URL 去重）
"""
import json
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

ROOT_URL = "https://www.antpedia.com/ibook4338/p"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
KB_FILE = PROJECT_ROOT / "kb" / "data" / "knowledge_base.json"

TIMEOUT = 20
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
SKIP_TAGS = {"script", "style", "noscript"}


class TextExtract(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        if tag in ("p", "div", "li", "br", "tr", "td", "th", "h1", "h2", "h3", "table"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def fetch(url: str, retries: int = 4) -> str | None:
    """抓取单页；遇到 429 限速时按指数退避重试。"""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < retries - 1:
                wait = 3 * (2 ** attempt)
                print(f"    [限速] {url.rsplit('/', 1)[-1]} 等待 {wait}s 后重试…")
                time.sleep(wait)
                continue
            print(f"  [跳过] {url} -> {exc}")
            return None
        except Exception as exc:  # noqa: BLE001
            print(f"  [跳过] {url} -> {exc}")
            return None
    return None


def clean_html(html: str) -> str:
    p = TextExtract()
    p.feed(html)
    text = "".join(p.parts)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def strip_tags(html: str) -> str:
    return clean_html(html)


def parse_listing(listing_html: str) -> dict[str, dict]:
    """从列表页解析每个产品的干净标题与参考价格区间。"""
    info: dict[str, dict] = {}
    # 产品名：所有 title="…" 的详情链接（去重，取最长描述）
    for m in re.finditer(r'href="[^"]*?/(\d+)-p\.html"[^>]*title="([^"]+)"', listing_html):
        pid, name = m.group(1), m.group(2).strip()
        if pid not in info or len(name) > len(info[pid]["name"]):
            info.setdefault(pid, {"name": name, "price": ""})

    # 价格：卡片里 <span>价格</span>，紧跟在同一个 in-list-thirteen 块的产品 id 之后
    for card in re.findall(r'<div class="in-list-thirteen">(.*?)(?=<div class="in-list-thirteen">|$)', listing_html, re.S):
        pid_m = re.search(r"/(\d+)-p\.html", card)
        price_m = re.search(r"<span>([^<]*(?:万|￥|¥|面议)[^<]*)</span>", card)
        if pid_m and price_m and pid_m.group(1) in info:
            info[pid_m.group(1)]["price"] = price_m.group(1).strip()
    return info


def parse_detail(html: str, url: str, listing_info: dict | None = None) -> dict | None:
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    title = re.sub(r"\s+", " ", strip_tags(title_m.group(1))).strip() if title_m else ""
    if not title or "华谱科仪" not in title:
        return None

    # 优先使用列表页的干净产品名（详情页 title 带 "-参数-公司名" 尾巴）
    pid = re.search(r"/(\d+)-p\.html", url)
    if pid and listing_info and pid.group(1) in listing_info:
        title = listing_info[pid.group(1)]["name"]

    # 产品简介：第一个 product_txt 块；详细介绍：后续所有 product_txt 块
    blocks = re.findall(r'class="productDeails_con product_txt"[^>]*>(.*?)</div>', html, re.S | re.I)
    intro_parts = [strip_tags(b) for b in blocks]
    intro_parts = [x for x in intro_parts if len(x) > 10]

    # 基本字段：品牌 / 型号 / 产地 / 货期
    fields: dict[str, str] = {}
    for label in ("品牌", "型号", "产地", "货期"):
        m = re.search(rf"{label}\s*[:：]\s*</span>\s*([^<\n]+)", html)
        if not m:
            m = re.search(rf"{label}\s*[:：]\s*([^<\n]+)", html)
        if m:
            fields[label] = m.group(1).strip()

    # 参考价格：列表页有区间优先用区间，否则用详情页的"面议"
    price = ""
    if pid and listing_info and pid.group(1) in listing_info:
        price = listing_info[pid.group(1)].get("price", "")
    if not price:
        m = re.search(r'<em class="price">([^<]+)</em>', html)
        if m:
            price = m.group(1).strip()

    # 技术参数表：<td><span>参数名：</span>值</td>
    params: list[str] = []
    for cell in re.findall(r"<td>(.*?)</td>", html, re.S | re.I):
        cell_text = strip_tags(cell).replace("\n", " ").strip()
        cell_text = re.sub(r"\s+", " ", cell_text)
        if "：" in cell_text and len(cell_text) < 160:
            params.append(cell_text)

    lines = [f"产品名称：{title}"]
    for label in ("品牌", "型号", "产地", "货期"):
        if fields.get(label):
            lines.append(f"{label}：{fields[label]}")
    if price:
        lines.append(f"参考价格：{price}")
    if intro_parts:
        intro = " ".join(intro_parts)
        # 去掉尾部"由…为您提供/欢迎来电或留言咨询/注：该产品未…"等营销与免责话术
        intro = re.split(r"(由华谱科仪\(北京\)科技有限公司\s*为您提供|注：该产品未在中华人民共和国)", intro)[0]
        intro = re.sub(r"\s+", " ", intro).strip()
        lines.append("产品简介：" + intro)
    if params:
        lines.append("技术参数：" + "；".join(params))
    lines.append(f"数据来源：安谱产品书 {url}")

    text = "\n".join(lines)
    if len(text) < 80:
        return None
    return {"url": url, "title": f"[安谱产品书] {title}", "text": text}


def main():
    listing = fetch(ROOT_URL)
    if not listing:
        raise SystemExit("列表页抓取失败")

    # 列表页上的产品详情链接：/ibook4338/p/<id>-p.html
    links = set(re.findall(r'href="(https?://www\.antpedia\.com/ibook4338/p/\d+-p\.html)"', listing))
    links |= {urljoin(ROOT_URL, m) for m in re.findall(r'href="(/ibook4338/p/\d+-p\.html)"', listing)}
    listing_info = parse_listing(listing)
    print(f"列表页发现 {len(links)} 个产品详情链接")

    pages: list[dict] = []
    for i, url in enumerate(sorted(links), 1):
        html = fetch(url)
        if not html:
            continue
        page = parse_detail(html, url, listing_info)
        if page:
            pages.append(page)
            print(f"  [{len(pages):>2}] {page['title'][:52]} ({len(page['text'])} 字)")
        time.sleep(0.6)  # 温和抓取，配合 429 退避

    # 合并进现有知识库（按 URL 去重）
    existing = json.loads(KB_FILE.read_text(encoding="utf-8")) if KB_FILE.exists() else []
    seen = {p["url"] for p in existing}
    before = len(existing)
    for page in pages:
        if page["url"] in seen:
            continue
        existing.append(page)
        seen.add(page["url"])

    KB_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n完成：新增 {len(existing) - before} 页，知识库共 {len(existing)} 页，已写入 {KB_FILE}")


if __name__ == "__main__":
    main()

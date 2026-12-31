# -*- coding: utf-8 -*-
"""
官网知识抓取脚本：爬取华谱科仪官网全站文字内容，生成知识库 JSON 数据文件。
用法: uv run python scripts/scrape_official_site.py
输出: kb/data/knowledge_base.json  [{url, title, text}]
"""
import json
import re
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

BASE_URL = "https://www.acchrom-tech.com/"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUT_FILE = PROJECT_ROOT / "kb" / "data" / "knowledge_base.json"

MAX_PAGES = 400          # 页面上限
TIMEOUT = 20             # 单页超时（秒）
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

HEAD_SKIP_TAGS = {"script", "style", "noscript"}


class TextExtract(HTMLParser):
    """提取页面可见文本（跳过 script/style）"""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0
        self.links = set()

    def handle_starttag(self, tag, attrs):
        if tag in HEAD_SKIP_TAGS:
            self.skip += 1
        if tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "td", "section"):
            self.parts.append("\n")
        if tag == "a":
            for name, value in attrs:
                if name == "href" and value:
                    self.links.add(value)

    def handle_endtag(self, tag):
        if tag in HEAD_SKIP_TAGS and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def fetch(url: str) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"  [跳过] {url} -> {e}")
        return None


def normalize_url(href: str, base: str) -> str | None:
    """归一化站内 HTML 链接，过滤资源文件"""
    if not href or href.startswith(("javascript:", "mailto:", "tel:", "#")):
        return None
    url = urljoin(base, href)
    parsed = urlparse(url)
    if parsed.netloc != urlparse(BASE_URL).netloc:
        return None
    path = parsed.path
    if not path.endswith((".html", "/")) or path == "/":
        return None
    if re.search(r"\.(css|js|png|jpe?g|gif|ico|pdf|zip|rar|mp4)(\?|$)", path):
        return None
    # 去掉锚点与查询参数，合并重复页
    return urljoin(BASE_URL, path)


def extract(html: str, url: str) -> tuple[str, str, set]:
    parser = TextExtract()
    parser.feed(html)
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    links = {normalize_url(h, url) for h in parser.links}
    return title, text, {l for l in links if l}


def main():
    (OUT_FILE.parent).mkdir(parents=True, exist_ok=True)
    queue = [BASE_URL]
    seen = set()
    pages = []

    while queue and len(pages) < MAX_PAGES:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        html = fetch(url)
        if html is None:
            continue
        title, text, links = extract(html, url)
        if text and len(text) > 80:  # 过滤空壳页
            pages.append({"url": url, "title": title, "text": text})
            print(f"  [{len(pages):>3}] {title or url}  ({len(text)} 字)")
        for link in links:
            if link not in seen:
                queue.append(link)
        time.sleep(0.2)  # 温和抓取

    OUT_FILE.write_text(json.dumps(pages, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(len(p["text"]) for p in pages)
    print(f"\n完成：共 {len(pages)} 个页面，{total} 字，已写入 {OUT_FILE}")


if __name__ == "__main__":
    main()

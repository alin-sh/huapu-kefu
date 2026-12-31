# -*- coding: utf-8 -*-
"""
安谱视频/应用文献抓取：抓取 ibook4338 的视频中心与应用文献列表，
生成结构化媒体清单（供前端入口展示）+ 并入知识库（供 RAG 问答）。

用法: uv run python scripts/scrape_antpedia_media.py
输出:
- kb/data/media_library.json  [{type,title,url,cover,summary}]
- 合并进 kb/data/knowledge_base.json
"""
import json
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

BASE = "https://www.antpedia.com"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
KB_FILE = PROJECT_ROOT / "kb" / "data" / "knowledge_base.json"
MEDIA_FILE = PROJECT_ROOT / "kb" / "data" / "media_library.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
SKIP = {"script", "style", "noscript"}


class TextExtract(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        if tag in ("p", "div", "li", "br", "tr", "td", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def clean(html: str) -> str:
    p = TextExtract()
    p.feed(html)
    t = "".join(p.parts)
    t = t.replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def fetch(url: str, retries: int = 4) -> str | None:
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < retries - 1:
                time.sleep(4 * (i + 1))
                continue
            print(f"  [跳过] {url} -> {e}")
            return None
        except Exception as e:
            print(f"  [跳过] {url} -> {e}")
            return None
    return None


def parse_videos(html: str) -> list[dict]:
    """视频列表：href=//www.antpedia.com/video/<id>.html title=标题，封面在 data-src"""
    items, seen = [], set()
    matches = list(re.finditer(r'href="(//www\.antpedia\.com/video/\d+\.html)"[^>]*title="([^"]+)"', html))
    for i, a in enumerate(matches):
        url = "https:" + a.group(1)
        title = a.group(2).strip()
        if url in seen:
            continue
        seen.add(url)
        # 取本条到下一个视频链接之间的 HTML，从中找封面与简介
        end = matches[i + 1].start() if i + 1 < len(matches) else len(html)
        block = html[a.end():end]
        img = re.search(r'data-src="([^"]+\.(?:jpg|png)[^"]*)"', block)
        cover = img.group(1) if img else ""
        desc = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        summary = clean(desc.group(1))[:200] if desc else ""
        items.append({"type": "video", "title": title, "url": url, "cover": cover, "summary": summary})
    return items


def parse_articles(html: str) -> list[dict]:
    """应用文献列表：href=/ibook4338/s/<id>-s.html title=标题"""
    items, seen = [], set()
    for a in re.finditer(
        r'href="(?:https?:)?//www\.antpedia\.com(/ibook4338/s/\d+-s\.html)"[^>]*title="([^"]{4,})"', html
    ):
        url = BASE + a.group(1)
        title = a.group(2).strip()
        if url in seen or title == "查看完整内容":
            continue
        seen.add(url)
        items.append({"type": "article", "title": title, "url": url, "cover": "", "summary": ""})
    return items


def main():
    media: list[dict] = []

    vh = fetch(BASE + "/ibook4338/v")
    if vh:
        videos = parse_videos(vh)
        media.extend(videos)
        print(f"视频 {len(videos)} 条")
        for v in videos[:5]:
            print("  ", v["title"][:44])

    time.sleep(1)
    sh = fetch(BASE + "/ibook4338/s")
    if sh:
        articles = parse_articles(sh)
        media.extend(articles)
        print(f"应用文献 {len(articles)} 条")
        for a in articles[:5]:
            print("  ", a["title"][:44])

    MEDIA_FILE.write_text(json.dumps(media, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n媒体清单已写入 {MEDIA_FILE}（共 {len(media)} 条）")

    # 并入知识库：每条作为一页，带类型标识与链接
    existing = json.loads(KB_FILE.read_text(encoding="utf-8")) if KB_FILE.exists() else []
    seen_urls = {p["url"] for p in existing}
    added = 0
    for item in media:
        if item["url"] in seen_urls:
            continue
        kind = "视频" if item["type"] == "video" else "应用文献"
        lines = [
            f"标题：{item['title']}",
            f"类型：安谱产品书{kind}",
            f"链接：{item['url']}",
        ]
        if item.get("summary"):
            lines.append("简介：" + item["summary"])
        lines.append(f"说明：这是华谱科仪在安谱平台发布的{kind}，可通过链接查看完整内容。")
        existing.append({
            "url": item["url"],
            "title": f"[安谱{kind}] {item['title']}",
            "text": "\n".join(lines),
        })
        seen_urls.add(item["url"])
        added += 1

    KB_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"知识库新增 {added} 页，共 {len(existing)} 页")


if __name__ == "__main__":
    main()

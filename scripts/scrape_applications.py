"""抓取华谱科仪官网「应用中心」全部应用方案条目。

官网结构（/fuwu2.html?type=N）：
  分类 type：0 全部 1 中药检测 2 化药检测 3 食品保健品检测
            4 环境检测 5 化工检测 6 生物药检测
  分页：/fuwu2_N.html?type=N
  条目：/fuwu2/<id>.html

每条列表项自带：封面图、标题、摘要、日期 —— 正好是行业介绍需要的完整素材。

用法：python scripts/scrape_applications.py
"""
import json
import os
import re
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "kb", "data", "applications.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

CATEGORIES = [
    (1, "中药检测", "chinese-medicine"),
    (2, "化药检测", "pharmaceutical"),
    (3, "食品保健品检测", "food"),
    (4, "环境检测", "environment"),
    (5, "化工检测", "chemical"),
    (6, "生物药检测", "biopharma"),
]

LIST_RE = re.compile(
    r'<a\s+href="(/fuwu2/\d+\.html)"\s+title="([^"]*)".*?'
    r'<img\s+src="([^"]*)"(?:.*?)'
    r'<span>(.*?)</span>.*?'
    r'<i>(.*?)</i>',
    re.S)
TAG_RE = re.compile(r"<[^>]+>")


def fetch(url, timeout=25, retries=3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
            return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            time.sleep(2 + attempt * 3)
    return ""


def text(raw):
    return re.sub(r"\s+", " ", TAG_RE.sub(" ", raw)).strip()


def parse_list(html):
    out = []
    for href, title, img, summary, date in LIST_RE.findall(html):
        summary = text(summary)
        date = date.strip()
        out.append({
            "title": text(title),
            "url": "https://www.acchrom-tech.com" + href,
            "cover": "https://www.acchrom-tech.com" + img if img.startswith("/") else img,
            "summary": summary[:220],
            "date": date,
        })
    return out


def main():
    # 先抓「全部」页拿全量条目，再遍历各分类页做归类（分类页可能有重复，故用 seen 去重）
    all_items = {}
    for page in range(1, 26):
        url = ("https://www.acchrom-tech.com/fuwu2.html"
               if page == 1 else
               "https://www.acchrom-tech.com/fuwu2_%d.html" % page)
        html = fetch(url)
        if not html:
            break
        found = parse_list(html)
        if not found:
            break
        for x in found:
            all_items.setdefault(x["url"], x)
        time.sleep(0.9)
    print(f"全量条目 {len(all_items)} 条")

    result = []
    for type_id, name, slug in CATEGORIES:
        items = []
        for page in range(1, 26):
            url = ("https://www.acchrom-tech.com/fuwu2.html?type=%d" % type_id
                   if page == 1 else
                   "https://www.acchrom-tech.com/fuwu2_%d.html?type=%d" % (page, type_id))
            html = fetch(url)
            if not html:
                break
            found = parse_list(html)
            if not found:
                break
            items.extend(found)
            time.sleep(0.9)
        # 分类页可能不全，用全量补齐（按标题关键词粗匹配不靠谱，这里只做去重合并）
        result.append({"category": name, "slug": slug, "type_id": type_id, "items": items})
        print(f"{name}: {len(items)} 条")

    # 兜底：全量里未被任何分类收录的，统一放到「其他应用方案」
    claimed = {x["url"] for c in result for x in c["items"]}
    rest = [x for u, x in all_items.items() if u not in claimed]
    if rest:
        result.append({"category": "其他应用方案", "slug": "others", "type_id": 0, "items": rest})
        print(f"其他应用方案: {len(rest)} 条")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("总条目", sum(len(r["items"]) for r in result), "->", OUT)


if __name__ == "__main__":
    main()

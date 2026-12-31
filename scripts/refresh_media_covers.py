"""为媒体库补齐封面图。

思路：
1. 视频：安谱视频详情页取视频封面（og:image / video poster）。
2. 文章：详情页正文区（main_title 之后）第一张配图，
   域名为 ibook.antpedia.com/attachments/att/image/。
3. 抓不到的留空，由前端用品牌化占位图兜底。

用法：python scripts/refresh_media_covers.py
"""
import json
import os
import re
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LIB_PATH = os.path.join(ROOT, "kb", "data", "media_library.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 正文配图域名特征：产品推荐图是 /instrument-library/attachments/product/，正文图是 /attachments/att/image/
CONTENT_IMG = re.compile(r"https?://[^\"'\s)]*?/attachments/att/image/[^\"'\s)]+")
# 部分文章的配图直接引用华谱官网 /Public/Uploads/keditor/image/...
OFFICIAL_IMG = re.compile(r"https?://www\.acchrom-tech\.com/Public/Uploads/keditor/image/[^\"'\s)]+")
SKIP_IMG = re.compile(r"/instrument-library/attachments/(product|logo)/")


def fetch(url, timeout=25, retries=3):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Referer": "https://www.antpedia.com/",
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 + attempt * 3)
    raise RuntimeError(f"fetch failed: {url} ({last})")


def clean(url):
    """去掉安谱的尺寸后缀，保留原图。"""
    return url.split("!w")[0].split("!")[0]


def pick_video_cover(html):
    m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html)
    if m and "instrument-library" in m.group(1):
        return clean(m.group(1))
    m = re.search(r'https?://img\.antpedia\.com/instrument-library/attachments/video/[^"\'\s)]+', html)
    if m:
        return clean(m.group(0))
    return None


def pick_article_cover(html):
    idx = html.find("main_title")
    seg = html[idx:idx + 20000] if idx > 0 else html
    for url in CONTENT_IMG.findall(seg):
        if SKIP_IMG.search(url):
            continue
        return clean(url)
    # 回退：正文引用华谱官网的配图，取第一张
    for url in OFFICIAL_IMG.findall(seg):
        if "logo" in url.lower():
            continue
        return clean(url)
    return None


def main():
    with open(LIB_PATH, encoding="utf-8") as f:
        data = json.load(f)
    items = data if isinstance(data, list) else data.get("items", [])

    got = 0
    for i, item in enumerate(items, 1):
        if item.get("cover"):
            continue
        try:
            html = fetch(item["url"])
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(items)}] FAIL {item['title'][:24]} {e}")
            time.sleep(2)
            continue
        cover = pick_article_cover(html) if item.get("type") == "article" else pick_video_cover(html)
        if cover:
            item["cover"] = cover
            got += 1
            print(f"[{i}/{len(items)}] OK   {item['type']:7s} {item['title'][:28]}")
        else:
            print(f"[{i}/{len(items)}] --   {item['type']:7s} {item['title'][:28]} 无图")
        time.sleep(1.2)

    with open(LIB_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    covered = sum(1 for x in items if x.get("cover"))
    print(f"\n新增封面 {got} 张，现有封面 {covered}/{len(items)}")


if __name__ == "__main__":
    main()

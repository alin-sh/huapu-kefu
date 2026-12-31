"""构建「八大应用领域」数据：把官网应用方案归类到行业，并生成行业介绍。

数据来源：
- kb/data/applications.json  官网应用中心抓取结果（标题 / 摘要 / 封面 / 日期）
- kb/data/media_library.json 应用文献（安谱）

产出：kb/data/industries.json
  [{key, label, subtitle, intro, highlights:[{title,summary,cover,url,source}], count}]

用法：python scripts/build_industries.py
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APP_PATH = os.path.join(ROOT, "kb", "data", "applications.json")
MEDIA_PATH = os.path.join(ROOT, "kb", "data", "media_library.json")
OUT = os.path.join(ROOT, "kb", "data", "industries.json")

# key -> (展示名, 英文名, 一句话定位, 关键词)
INDUSTRIES = [
    ("pharma", "制药", "Pharmaceutical",
     "覆盖中药、化药与生物药全流程质量分析，对应 2025 版《中国药典》新增检测要求。",
     ["药典", "中药", "化学药", "化药", "生物药", "制剂", "含量测定", "有关物质", "杂质",
      "指纹图谱", "特征图谱", "牛黄", "人参", "皂苷", "抗生素", "药片", "苷", "酚",
      "黄酮", "内酯", "生物碱", "质量标准", "适用性", "柱"]),
    ("food", "食品安全", "Food Safety",
     "面向食品、保健品领域的农残、兽残、添加剂与真菌毒素检测方案。",
     ["食品", "保健", "农残", "农药残留", "禁用农药", "兽残", "添加剂", "真菌毒素",
      "黄曲霉", "甲醛", "三聚氰胺", "色素", "饮料", "乳品", "保健食品", "标签",
      "多残留", "固相萃取", "辣酱", "白菜", "三氟"]),
    ("environment", "环境监测", "Environment",
     "面向饮用水、地表水、土壤与固废的污染物监测应用方案。",
     ["环境", "水样", "饮用水", "地表水", "土壤", "固废", "废水", "多氟", "全氟",
      "残留", "污染物", "监测", "挥发性", "有机"]),
    ("petrochemical", "石油化工", "Petrochemical",
     "面向石化、煤化工与新材料行业的成分分析与质量控制。",
     ["化工", "石化", "石油", "煤化工", "新材料", "聚合物", "助剂", "添加剂",
      "纯度", "组分", "含量"]),
    ("customs", "检验检疫", "Inspection",
     "面向进出口商品检验检疫与海关抽检的合规检测方案。",
     ["检验", "检疫", "海关", "进出口", "抽检", "标准", "国标", "合规", "判定",
      "限量", "超标", "认证"]),
    ("cdc", "疾控", "Public Health",
     "面向疾病预防控制中心的公共卫生检测与应急监测方案。",
     ["疾控", "公共卫生", "应急", "监测", "病原", "微生物", "疫情", "检测", "筛查"]),
    ("clinical", "临床检测", "Clinical",
     "面向临床与医学检验的代谢物与标志物分析应用。",
     ["临床", "医学", "代谢", "标志物", "氨基酸", "衍生化", "血液", "体液", "诊断"]),
    ("research", "科研", "Research",
     "面向高校与科研院所的方法开发与方法学验证工具包。",
     ["科研", "方法学", "验证", "开发", "教学", "实验室", "论文", "学术", "对比",
      "检测", "应用", "方案", "分析", "研究"]),
]


def load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def norm(text):
    return re.sub(r"\s+", "", text or "")


def build():
    apps_raw = load(APP_PATH, [])
    apps = []
    for cat in apps_raw:
        for item in cat.get("items", []):
            apps.append({**item, "category": cat.get("category", "")})

    media_raw = load(MEDIA_PATH, [])
    media = media_raw if isinstance(media_raw, list) else media_raw.get("items", [])
    articles = [m for m in media if m.get("type") == "article"]

    result = []
    for key, label, en, intro, keywords in INDUSTRIES:
        kws = [norm(k) for k in keywords]

        def hit(text):
            t = norm(text)
            return sum(1 for k in kws if k in t)

        scored = []
        for item in apps:
            score = hit(item.get("title", "")) * 3 + hit(item.get("summary", ""))
            if score > 0:
                scored.append((score, item))
        for item in articles:
            score = hit(item.get("title", "")) * 3
            if score > 0:
                scored.append((score, {**item, "summary": item.get("summary", ""),
                                       "date": "", "category": "应用文献"}))

        scored.sort(key=lambda x: -x[0])
        highlights = []
        seen = set()
        for score, item in scored:
            title = item.get("title", "").strip()
            if not title or title in seen:
                continue
            seen.add(title)
            highlights.append({
                "title": title,
                "summary": (item.get("summary") or "").strip()[:160],
                "cover": item.get("cover", ""),
                "url": item.get("url", ""),
                "date": item.get("date", ""),
                "source": item.get("category", ""),
            })
            if len(highlights) >= 12:
                break

        result.append({
            "key": key, "label": label, "en": en, "intro": intro,
            "count": len(highlights), "highlights": highlights,
        })
        print(f"{label}: {len(highlights)} 条相关方案")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("->", OUT)


if __name__ == "__main__":
    build()

# -*- coding: utf-8 -*-
"""官网全站知识检索入口。

优先走 RAG（分片 + 向量 + BM25 混合检索）；索引尚未构建或损坏时，
自动降级到原有的关键词片段匹配，保证服务始终可用。
"""
import json
import re
from pathlib import Path

from kb import rag

DATA_FILE = Path(__file__).resolve().parent / "data" / "knowledge_base.json"

_pages: list[dict] | None = None


def _load() -> list[dict]:
    global _pages
    if _pages is None:
        if DATA_FILE.exists():
            _pages = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        else:
            # 数据文件缺失时给出明确提示，不编造内容
            _pages = [{"url": "", "title": "知识库数据文件缺失",
                       "text": "知识库数据尚未生成，请先运行 scripts/scrape_official_site.py 抓取官网知识。"}]
    return _pages


def _find_paragraphs(text: str, kw: str, max_len: int = 420) -> list[str]:
    """降级方案：从页面文本中截取包含关键词的段落片段"""
    chunks = re.split(r"\n+", text)
    hits = []
    for c in chunks:
        if kw.lower() in c.lower() and len(c.strip()) > 20:
            hits.append(c.strip()[:max_len])
    return hits


def _legacy_search(keywords: list[str], limit: int = 4, max_chars: int = 1600) -> str:
    pages = _load()
    scored = []
    for p in pages:
        text = p["text"]
        title = p.get("title", "")
        score = 0
        for kw in keywords:
            k = kw.strip()
            if not k:
                continue
            score += text.lower().count(k.lower()) * 2 + title.lower().count(k.lower()) * 8
        if score > 0:
            scored.append((score, p))
    if not scored:
        return "知识库中未检索到相关内容。"
    scored.sort(key=lambda x: -x[0])

    parts = []
    used = 0
    for score, p in scored:
        if used >= limit:
            break
        best = ""
        best_hits = 0
        for kw in keywords:
            k = kw.strip()
            if not k:
                continue
            for frag in _find_paragraphs(p["text"], k):
                hits = sum(1 for w in keywords if w.strip().lower() in frag.lower())
                if hits > best_hits:
                    best_hits, best = hits, frag
        snippet = best or p["text"][:400]
        parts.append(f"【{p.get('title', '')}】{snippet}")
        used += 1
    result = "\n\n".join(parts)
    return result[:max_chars] if len(result) > max_chars else result


def search_with_sources(query: str | list[str], top_k: int = 5,
                        max_chars: int = 3000) -> tuple[str, list[dict], float | None]:
    """RAG 检索：返回（上下文, 来源列表, 置信度）。索引未就绪时自动降级。

    置信度为 None 表示索引不可用、走了降级路径，此时无法判定「官网有没有这个
    问题的答案」，上层不应据此拒答。
    """
    text = " ".join(query) if isinstance(query, list) else str(query)
    text = text.strip()
    if not text:
        return "未提供检索关键词。", [], None
    if rag.is_ready():
        try:
            return rag.search(text, top_k=top_k, max_chars=max_chars)
        except Exception as exc:  # noqa: BLE001 - 向量接口异常时降级
            print(f"[kb] RAG 检索失败，降级关键词检索：{exc}")
    keywords = text.split()
    return _legacy_search(keywords), [], None


def search(keywords: list[str], limit: int = 4, max_chars: int = 1600) -> str:
    """兼容旧调用：只返回上下文字符串。"""
    context, _, _ = search_with_sources(keywords, top_k=limit, max_chars=max_chars)
    return context

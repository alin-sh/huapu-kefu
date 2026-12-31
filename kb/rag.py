# -*- coding: utf-8 -*-
"""真正的 RAG 检索层：结构化分片 + 向量检索 + BM25 稀疏检索 + RRF 融合。

数据文件（由 scripts/build_rag_index.py 生成）：
  kb/data/rag_chunks.json   分片正文与来源元数据
  kb/data/rag_vectors.npy   归一化后的向量矩阵
  kb/data/rag_meta.json     索引元信息

设计要点：
- 分片保留 url/title 元数据，回答可溯源到官网页面；
- 中文分词不依赖额外模型，用字符二元组 + 英数词，离线可用；
- 向量与 BM25 双路召回后用 RRF 融合，兼顾语义与精确关键词；
- 索引文件缺失时 is_ready()=False，调用方自动降级到关键词检索。
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from langchain_text_splitters import RecursiveCharacterTextSplitter

DATA_DIR = Path(__file__).resolve().parent / "data"
CHUNKS_FILE = DATA_DIR / "rag_chunks.json"
VECTORS_FILE = DATA_DIR / "rag_vectors.npy"
META_FILE = DATA_DIR / "rag_meta.json"

EMBED_MODEL = "embedding-3"
EMBED_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

CHUNK_SIZE = 600
CHUNK_OVERLAP = 100
BATCH_SIZE = 32


@dataclass
class RagHit:
    text: str
    title: str
    url: str
    score: float

    def as_context(self) -> str:
        return f"【来源：{self.title}｜{self.url}】\n{self.text}"


# ------------------------------ 索引构建 ------------------------------

def make_splitter() -> RecursiveCharacterTextSplitter:
    """按中文标点优先切分，尽量不把一句话切断。"""
    return RecursiveCharacterTextSplitter(
        separators=["\n\n", "\n", "。", "！", "？", "；", "，", "、", " ", ""],
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        length_function=len,
        add_start_index=True,
    )


_NAV_LINES = {
    "导航", "中文", "En", "首页", "产品中心", "新闻资讯", "技术支持", "联系我们",
    "关于华谱", "版权信息", "备案信息", "加入我们", "留言表单", "证券", "搜索",
}


def _find_boilerplate(pages: list[dict]) -> set[str]:
    """跨页高频短行基本都是导航/页脚，剔除后上下文更干净。"""
    counter: Counter[str] = Counter()
    for page in pages:
        for line in set(x.strip() for x in (page.get("text") or "").splitlines()):
            if 0 < len(line) <= 30:
                counter[line] += 1
    threshold = max(5, int(len(pages) * 0.25))
    return {line for line, freq in counter.items() if freq >= threshold} | _NAV_LINES


def build_chunks(pages: list[dict]) -> list[dict]:
    """把官网页面切成带来源元数据的小块，并剔除导航噪声。"""
    splitter = make_splitter()
    boilerplate = _find_boilerplate(pages)
    chunks: list[dict] = []
    for page in pages:
        title = (page.get("title") or "").strip()
        url = (page.get("url") or "").strip()
        lines = [x.strip() for x in (page.get("text") or "").splitlines()]
        lines = [x for x in lines if x and x not in boilerplate and x != title]
        text = "\n".join(lines).strip()
        if len(text) < 30:
            continue
        for i, piece in enumerate(splitter.split_text(text)):
            piece = piece.strip()
            if len(piece) < 20:
                continue
            chunks.append({
                "id": f"{len(chunks):05d}",
                "url": url,
                "title": title,
                "chunk_index": i,
                "text": piece,
                # 标题参与向量化，显著提升短碎片的召回率
                "embed_text": f"{title}\n{piece}" if title else piece,
            })
    return chunks


def _get_embedder():
    from langchain_openai import OpenAIEmbeddings

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    api_key = os.getenv("ZHIPU_API_KEY")
    if not api_key:
        raise RuntimeError("缺少 ZHIPU_API_KEY，无法构建向量索引")
    return OpenAIEmbeddings(
        model=EMBED_MODEL,
        api_key=api_key,
        base_url=EMBED_BASE_URL,
        check_embedding_ctx_length=False,
    )


def embed_chunks(chunks: list[dict]) -> np.ndarray:
    """批量向量化，带重试，失败时明确报错而不是产出半成品索引。"""
    embedder = _get_embedder()
    vectors: list[list[float]] = []
    total = len(chunks)
    for start in range(0, total, BATCH_SIZE):
        batch = [c["embed_text"] for c in chunks[start:start + BATCH_SIZE]]
        for attempt in range(3):
            try:
                vectors.extend(embedder.embed_documents(batch))
                break
            except Exception as exc:  # noqa: BLE001 - 网络接口需要重试
                if attempt == 2:
                    raise RuntimeError(f"向量化第 {start // BATCH_SIZE + 1} 批失败：{exc}") from exc
                time.sleep(1.5 * (attempt + 1))
        print(f"  向量化进度 {min(start + BATCH_SIZE, total)}/{total}", flush=True)
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def save_index(chunks: list[dict], vectors: np.ndarray, source_file: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CHUNKS_FILE.write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    np.save(VECTORS_FILE, vectors)
    META_FILE.write_text(json.dumps({
        "model": EMBED_MODEL,
        "dim": int(vectors.shape[1]),
        "count": len(chunks),
        "chunk_size": CHUNK_SIZE,
        "chunk_overlap": CHUNK_OVERLAP,
        "source_file": source_file,
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


# ------------------------------ 检索 ------------------------------

_index: dict | None = None
_INDEX_SENTINEL = object()


def is_ready() -> bool:
    return load_index() is not None


def load_index() -> dict | None:
    """懒加载 + 进程内缓存；索引不存在返回 None，让上层降级。"""
    global _index
    if _index is _INDEX_SENTINEL:
        return None
    if _index is not None:
        return _index
    if not (CHUNKS_FILE.exists() and VECTORS_FILE.exists() and META_FILE.exists()):
        _index = _INDEX_SENTINEL
        return None
    try:
        chunks = json.loads(CHUNKS_FILE.read_text(encoding="utf-8"))
        vectors = np.load(VECTORS_FILE)
        meta = json.loads(META_FILE.read_text(encoding="utf-8"))
        if not chunks or vectors.shape[0] != len(chunks):
            raise ValueError("分片数量与向量数量不一致")
        _index = {
            "chunks": chunks,
            "vectors": vectors,
            "meta": meta,
            "bm25": _BM25(chunks),
        }
        return _index
    except Exception as exc:  # noqa: BLE001 - 索引损坏时降级，不让服务崩掉
        print(f"[RAG] 索引加载失败，降级为关键词检索：{exc}")
        _index = _INDEX_SENTINEL
        return None


def reload_index() -> None:
    """重建索引后手动刷新缓存。"""
    global _index
    _index = None


_WORD_RE = re.compile(r"[a-zA-Z0-9]+")


def tokenize(text: str) -> list[str]:
    """中文字符二元组 + 英数词，无需分词模型即可覆盖中文检索。"""
    text = (text or "").lower()
    tokens = _WORD_RE.findall(text)
    han = re.sub(r"[^一-鿿]", "", text)
    tokens.extend(han[i:i + 2] for i in range(len(han) - 1))
    if len(han) == 1:
        tokens.append(han)
    return tokens


class _BM25:
    """轻量 BM25：纯 Python 实现，避免额外依赖。"""

    def __init__(self, chunks: list[dict], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [tokenize(c["embed_text"]) for c in chunks]
        self.lengths = [len(d) for d in self.docs]
        self.avgdl = sum(self.lengths) / max(len(self.lengths), 1)
        self.df: dict[str, int] = {}
        self.tf: list[dict[str, int]] = []
        for doc in self.docs:
            counter: dict[str, int] = {}
            for term in doc:
                counter[term] = counter.get(term, 0) + 1
            self.tf.append(counter)
            for term in counter:
                self.df[term] = self.df.get(term, 0) + 1
        n = max(len(self.docs), 1)
        self.idf = {
            term: math.log(1 + (n - freq + 0.5) / (freq + 0.5))
            for term, freq in self.df.items()
        }

    def search(self, query: str, top_k: int) -> list[tuple[int, float]]:
        terms = tokenize(query)
        if not terms:
            return []
        scores: list[tuple[int, float]] = []
        for i, counter in enumerate(self.tf):
            score = 0.0
            dl = self.lengths[i]
            for term in set(terms):
                tf = counter.get(term)
                if not tf:
                    continue
                denom = tf + self.k1 * (1 - self.b + self.b * dl / self.avgdl)
                score += self.idf.get(term, 0.0) * tf * (self.k1 + 1) / denom
            if score > 0:
                scores.append((i, score))
        scores.sort(key=lambda x: -x[1])
        return scores[:top_k]


def _rrf(rankings: list[list[int]], weights: list[float], constant: int = 60) -> list[tuple[int, float]]:
    fused: dict[int, float] = {}
    for ranking, weight in zip(rankings, weights):
        for rank, idx in enumerate(ranking):
            fused[idx] = fused.get(idx, 0.0) + weight / (constant + rank + 1)
    return sorted(fused.items(), key=lambda x: -x[1])


def search(query: str, top_k: int = 5, max_chars: int = 3000) -> tuple[str, list[dict], float | None]:
    """混合检索，返回（可直接注入提示词的上下文, 来源列表, 置信度）。

    置信度是全库 top-1 的稠密余弦相似度（0~1），用于判断「官网资料里到底有没有
    这个问题的答案」。低于阈值时上层应当拒答并转人工，而不是让模型基于弱相关
    内容编造答案。

    阈值由 scripts/calibrate_confidence.py 用真实 embedding 分布标定：
    领域内问题 top-1 最低 0.4710，领域外问题 top-1 最高 0.4077，两者完全可分，
    安全区间 [0.42, 0.47]。

    索引不可用（降级到关键词检索）时置信度返回 None，表示「无法判定」，
    此时上层不做拒答拦截。
    """
    idx = load_index()
    if idx is None:
        raise RuntimeError("RAG 索引尚未构建")
    query = (query or "").strip()
    if not query:
        return "", [], None

    pool = max(top_k * 4, 20)
    # 稀疏召回
    bm25_hits = idx["bm25"].search(query, pool)
    # 稠密召回
    embedder = _get_embedder()
    qv = np.asarray([embedder.embed_query(query)], dtype=np.float32)
    qv /= max(float(np.linalg.norm(qv)), 1e-9)
    sims = idx["vectors"] @ qv[0]
    # 置信度取全库最大值（不只看过滤后的候选），否则低分查询会被过滤成空
    confidence = float(np.max(sims)) if sims.size else 0.0
    dense_hits = [(int(i), float(s)) for i, s in enumerate(sims)]
    dense_hits.sort(key=lambda x: -x[1])
    dense_hits = [h for h in dense_hits[:pool] if h[1] > 0.15]

    fused = _rrf(
        [[i for i, _ in bm25_hits], [i for i, _ in dense_hits]],
        [0.45, 0.55],
    )[:top_k]

    chunks = idx["chunks"]
    hits: list[RagHit] = []
    seen_urls: set[str] = set()
    for i, score in fused:
        chunk = chunks[i]
        # 同一页面最多取 2 块，避免单一页面占满上下文
        if sum(1 for h in hits if h.url == chunk["url"]) >= 2:
            continue
        hits.append(RagHit(
            text=chunk["text"],
            title=chunk["title"],
            url=chunk["url"],
            score=score,
        ))

    parts: list[str] = []
    used = 0
    for hit in hits:
        block = hit.as_context()
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block) + 2
    sources = [{"title": h.title, "url": h.url, "score": round(h.score, 4)} for h in hits]
    return "\n\n".join(parts), sources, confidence

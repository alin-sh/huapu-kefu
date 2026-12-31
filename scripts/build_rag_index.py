# -*- coding: utf-8 -*-
"""构建 RAG 索引：官网页面 -> 结构化分片 -> 向量 + BM25 元数据。

用法: uv run python scripts/build_rag_index.py
输入: kb/data/knowledge_base.json（由 scrape_official_site.py 生成）
输出: kb/data/rag_chunks.json / rag_vectors.npy / rag_meta.json

官网内容更新后，先重新抓取，再重跑本脚本；服务进程内需调用 rag.reload_index()
或重启服务才能加载新索引。
"""
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from kb import rag  # noqa: E402


def main() -> None:
    source = rag.DATA_DIR / "knowledge_base.json"
    if not source.exists():
        raise SystemExit(f"缺少 {source}，请先运行 scripts/scrape_official_site.py")

    pages = json.loads(source.read_text(encoding="utf-8"))
    print(f"读取到 {len(pages)} 个官网页面，开始结构化分片...")
    chunks = rag.build_chunks(pages)
    if not chunks:
        raise SystemExit("分片结果为空，请检查知识库数据")
    lengths = [len(c["text"]) for c in chunks]
    print(f"生成 {len(chunks)} 个分片：平均 {sum(lengths) // len(lengths)} 字，"
          f"最长 {max(lengths)} 字")

    print("开始向量化（调用智谱 embedding-3，按批请求）...")
    vectors = rag.embed_chunks(chunks)
    rag.save_index(chunks, vectors, str(source.relative_to(PROJECT_ROOT)))
    rag.reload_index()
    print(f"索引构建完成：{len(chunks)} 个分片，向量维度 {vectors.shape[1]}，"
          f"已写入 {rag.DATA_DIR}")


if __name__ == "__main__":
    main()

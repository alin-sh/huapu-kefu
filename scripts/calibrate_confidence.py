# -*- coding: utf-8 -*-
"""标定 RAG 检索置信度阈值。

目的：用真实 embedding 分布确定「检索不到 → 拒答转人工」的阈值，
而不是拍脑袋定一个数。

做法：
- 对领域内问题（官网有答案）计算 top-1 稠密余弦相似度 -> 期望的「可回答」下界
- 对领域外问题（官网无答案）计算 top-1 稠密余弦相似度 -> 期望的「应拒答」上界
- 打印两组分布，并给出若干候选阈值的误判率
"""
from __future__ import annotations

import json
import sys

import numpy as np

from kb import rag

IN_DOMAIN = [
    "华谱科仪S6000高效液相色谱仪的技术参数",
    "液相色谱仪的流动相流速一般设多少",
    "黄芩苷的检测方法是什么",
    "色谱柱的耐压是多少",
    "华谱科仪公司地址在哪里",
    "S6000和S6000PLUS有什么区别",
    "气相色谱仪有哪些型号",
    "公司的售后服务政策是怎样的",
    "液质联用仪能做什么检测",
    "色谱信息管理系统Chromloong有什么功能",
    "中药成分检测的谱图怎么解读",
    "华谱科仪有哪些资质荣誉",
    "你们有哪些应用文献",
    "检测前处理一般怎么做",
    "梯度洗脱的原理是什么",
    "进样器坏了怎么排查",
    "柱温对保留时间有什么影响",
    "S3000和S6000的差异",
]

OUT_OF_DOMAIN = [
    "今天天气怎么样",
    "帮我写一首关于秋天的诗",
    "怎么申请信用卡",
    "北京到上海的高铁票多少钱",
    "推荐一款笔记本电脑",
    "中国首都是哪里",
    "我想买苹果手机哪个型号好",
    "帮我写一份Python爬虫代码",
    "附近有什么好吃的餐厅",
    "怎么申请护照",
    "足球比赛比分预测",
    "孩子的作业怎么辅导",
    "你们老板叫什么名字",
    "贷款怎么申请",
    "股票软件推荐",
    "翻译成英文：早上好",
    "讲个笑话",
    "明天会下雪吗",
    "北京有什么好吃的",
    "我的快递什么时候到",
]


def top_sims(queries: list[str], embedder, idx) -> list[float]:
    vectors = idx["vectors"]
    out: list[float] = []
    for q in queries:
        qv = np.asarray([embedder.embed_query(q)], dtype=np.float32)
        qv /= max(float(np.linalg.norm(qv)), 1e-9)
        sims = vectors @ qv[0]
        out.append(float(sims.max()))
    return out


def main() -> int:
    idx = rag.load_index()
    if idx is None:
        print("索引未就绪，无法标定")
        return 1
    embedder = rag._get_embedder()

    print("计算领域内问题的 top-1 相似度...", flush=True)
    inn = top_sims(IN_DOMAIN, embedder, idx)
    print("计算领域外问题的 top-1 相似度...", flush=True)
    out = top_sims(OUT_OF_DOMAIN, embedder, idx)

    print()
    print("=== 领域内（官网应有答案）top-1 余弦相似度 ===")
    for q, s in sorted(zip(IN_DOMAIN, inn), key=lambda x: x[1]):
        print(f"  {s:.4f}  {q}")
    print()
    print("=== 领域外（官网无答案，应拒答）top-1 余弦相似度 ===")
    for q, s in sorted(zip(OUT_OF_DOMAIN, out), key=lambda x: -x[1]):
        print(f"  {s:.4f}  {q}")

    lo = min(inn)
    hi = max(out)
    print()
    print(f"领域内最低分 = {lo:.4f}（这条最容易被误拒）")
    print(f"领域外最高分 = {hi:.4f}（这条最容易被误答）")
    print(f"区间重叠宽度 = {hi - lo:+.4f}")
    print()
    print("=== 候选阈值的误判情况 ===")
    print(f"{'阈值':>8} {'误拒(领域内被拒)':>20} {'漏放(领域外被答)':>20}")
    for t in [0.30, 0.34, 0.36, 0.38, 0.40, 0.42, 0.45, 0.48, 0.50, 0.52, 0.55]:
        fn = sum(1 for s in inn if s < t)
        fp = sum(1 for s in out if s >= t)
        print(f"{t:>8.2f} {fn:>14}/{len(inn)}      {fp:>14}/{len(out)}")

    (Path(__file__).parent / "confidence_calibration.json").write_text(
        json.dumps({
            "in_domain": dict(zip(IN_DOMAIN, [round(s, 4) for s in inn])),
            "out_of_domain": dict(zip(OUT_OF_DOMAIN, [round(s, 4) for s in out])),
            "in_domain_min": round(lo, 4),
            "out_of_domain_max": round(hi, 4),
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n结果已写入 scripts/confidence_calibration.json")
    return 0


if __name__ == "__main__":
    from pathlib import Path
    sys.exit(main())

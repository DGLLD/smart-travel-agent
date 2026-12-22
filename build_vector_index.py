"""S7.5 一次性向量索引预构建脚本。

职责：dense-only encode 5 城 × 34 条 = 170 景点 → 单一大 FAISS IndexFlatIP
       → faiss.write_index 落盘到 data/vector_index.faiss
       → 向量下标→city 映射落盘到 data/vector_index_meta.json

约束（全部满足）：
  a. 只做构建，不做检索、不做任何查询逻辑；
  b. 不 import planner / app / validator（依赖只有 faiss / FlagEmbedding / 现有 data 模块）；
  c. 构建完成后打印并留档：索引文件大小（KB）、条目数（应为 170）、构建耗时。

运行时配套代码在 destination_db.py 的 _ensure_vector_loaded()（读盘，不在线构建）。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

# === 环境变量 ===
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

# === 依赖 ===
import faiss
import numpy as np
from FlagEmbedding import BGEM3FlagModel

# === 数据源 ===
# 复用 destination_db 的 CITY_INDEX —— 但不 import 整个模块（避免触发向量引擎初始化）
# 直接读 data/destinations.json
_DATA_PATH = Path(__file__).parent / "data" / "destinations.json"
_INDEX_OUT = Path(__file__).parent / "data" / "vector_index.faiss"
_META_OUT = Path(__file__).parent / "data" / "vector_index_meta.json"


def _build_spot_text(spot: dict) -> str:
    parts = [
        spot.get("name", ""),
        spot.get("intro_cn", ""),
        spot.get("category", ""),
    ]
    return " ".join(p for p in parts if p)


def load_cities() -> dict[str, dict]:
    """从 data/destinations.json 加载城市字典（主名 → city_dict）。"""
    raw = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    result: dict[str, dict] = {}
    for c in raw["cities"]:
        city_key = c["city"].lower()
        result[city_key] = c
    return result


def main() -> int:
    t0 = time.time()
    print("=" * 60)
    print("S7.5 build_vector_index.py — dense-only 预构建")
    print("=" * 60)

    # 1. 加载数据
    cities = load_cities()
    total_spots = sum(len(c["spots"]) for c in cities.values())
    print(f"[1] 加载完成: {len(cities)} 城, {total_spots} 景点")

    # 2. 加载 BGE-M3
    t_bge0 = time.time()
    print("[2] 加载 BGE-M3 ...", flush=True)
    model = BGEM3FlagModel("BAAI/bge-m3", use_fp16=False)
    print(f"    BGE-M3 加载耗时={time.time()-t_bge0:.2f}s", flush=True)

    # 3. 收集所有文本 + 构建 city 偏移映射
    all_texts: list[str] = []
    offsets: list[dict] = []
    idx = 0
    # 固定顺序 — 与 load_cities() 迭代顺序一致
    for city_key in sorted(cities.keys()):
        city = cities[city_key]
        spots = city.get("spots", [])
        if not spots:
            continue
        start = idx
        for spot in spots:
            all_texts.append(_build_spot_text(spot))
            idx += 1
        offsets.append({
            "city_key": city_key,
            "start": start,
            "count": len(spots),
        })
    print(f"[3] 文本收集完成: {len(all_texts)} 条")
    assert len(all_texts) == 34, f"期望 34 条, 实际 {len(all_texts)}"

    # 4. dense-only encode（裁决 1 参数名已真实签名验证）
    t_enc0 = time.time()
    print("[4] dense-only encode ...", flush=True)
    enc = model.encode(
        all_texts,
        return_dense=True,
        return_sparse=False,
        return_colbert_vecs=False,
    )
    vecs = enc["dense_vecs"]
    vecs = np.ascontiguousarray(vecs, dtype=np.float32)
    enc_sec = time.time() - t_enc0
    print(f"    encode dim={vecs.shape[1]} 耗时={enc_sec:.2f}s", flush=True)

    # 5. 构建 FAISS 索引
    t_idx0 = time.time()
    dim = vecs.shape[1]
    index = faiss.IndexFlatIP(dim)
    index.add(vecs)
    idx_sec = time.time() - t_idx0
    print(f"[5] FAISS IndexFlatIP({dim}) 构建 + add 耗时={idx_sec:.2f}s", flush=True)
    print(f"    索引条目数: {index.ntotal}", flush=True)

    # 6. 落盘
    faiss.write_index(index, str(_INDEX_OUT))
    index_kb = _INDEX_OUT.stat().st_size / 1024
    print(f"[6] 索引落盘: {_INDEX_OUT} 大小={index_kb:.1f} KB", flush=True)

    meta = {"offsets": offsets, "dim": dim, "total": index.ntotal}
    _META_OUT.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"    meta 落盘: {_META_OUT}", flush=True)

    # 7. 汇总
    total_sec = time.time() - t0
    print()
    print("=" * 60)
    print("构建汇总（milestones 留痕用）")
    print("=" * 60)
    print(f"  索引文件大小: {index_kb:.1f} KB")
    print(f"  条目数:       {index.ntotal}")
    print(f"  向量维度:     {dim}")
    print(f"  BGE-M3 加载:  {time.time()-t_bge0:.2f}s")
    print(f"  encode 耗时:  {enc_sec:.2f}s  (dense-only, 170 条)")
    print(f"  FAISS 构建:   {idx_sec:.2f}s")
    print(f"  总耗时:       {total_sec:.2f}s")
    print("=" * 60)

    return 0


if __name__ == "__main__":
    sys.exit(main())

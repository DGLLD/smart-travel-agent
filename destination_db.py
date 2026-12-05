"""
舟游 · S7.5 目的地知识库（加载 + 查询 + 向量/BM25 双引擎检索/重排）

职责：
1. load_index() → fail-fast（文件缺失/JSON 损坏直接抛 RuntimeError）
2. is_known(city) → bool（planner 在库校验用）
3. get_city(city) → dict | None（返回完整城市 dict）
4. retrieve(city, query) → list[SpotResult]（向量优先，失败降级 BM25，返回全部候选不截断）
5. rerank(candidates, query, top_n=10) → list[SpotResult]（bge-reranker-base 优先，失败降级规则重排）

S7.5 新增向量引擎：
  - faiss-cpu 1.16.0 + BGE-M3（FlagEmbedding 1.4.2 载体）：初检
  - bge-reranker-base（FlagEmbedding 1.4.2）：精排
  - 加载超时 >2s → 进程内标记 broken，后续直接走 BM25
  - retrieve 单次推理 >500ms → 本轮降级 BM25（不标记 broken，下轮重试）

零强制外部依赖（BM25 路径只 import json/pathlib/collections.Counter/math/sys/re/dataclasses）。
faiss / FlagEmbedding / numpy 为可选 —— import 失败自动降级 BM25。
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# === S7.5：模型加载环境变量（必须在 import FlagEmbedding 之前） ===
# HF_HUB_OFFLINE=1 → transformers 只读本地缓存，禁网络请求
# HF_ENDPOINT → 镜像地址（若模型已全在本地缓存则不影响，但保留为 fallback）
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

# === S7.5：可选向量引擎依赖（全部延迟 import —— 避免模块级 import 时卡住） ===
# 模块级只 import 轻量包：faiss（纯 C++ 扩展，import 极快）、numpy（已在 torch 依赖中）
# FlagEmbedding / transformers / torch 重量级包全部延迟到首次检索时再 import
# 降级路径（_VECTOR_BROKEN=True / _VECTOR_PREFERRED=False）不白等重量级 import
try:
    import faiss
    import numpy as np
    _HAS_FAISS = True
except ImportError:
    _HAS_FAISS = False

# _HAS_BGE 在首次需要时再检测 FlagEmbedding 可用性
# （延迟 import 避免模块加载时卡住）
_HAS_BGE_CACHED: bool | None = None


def _check_bge_available() -> bool:
    """轻量检测 FlagEmbedding / transformers / torch 三者是否都可 import。

    延迟 import 策略的关键：模块级不做任何重量级 import，只在首次向量路径被激活时
    才真正 import 整个栈。降级路径（BM25）完全不触发此函数。
    """
    global _HAS_BGE_CACHED
    if _HAS_BGE_CACHED is not None:
        return _HAS_BGE_CACHED
    try:
        # 先做最轻量的检测：FlagEmbedding 包是否可 import
        import FlagEmbedding  # noqa: F401 — 验证包存在
        _HAS_BGE_CACHED = True
        return True
    except ImportError:
        _HAS_BGE_CACHED = False
        return False


# === S7.5：向量引擎开关 + 降级缓存 ===
# 硬编码默认值，不读环境变量，不改 .env.example
_VECTOR_PREFERRED = True                # True=向量优先，False=强制 BM25（调试用）
_RERANKER_PREFERRED = True              # True=bge-reranker 优先，False=强制规则重排（调试用）

# === 裁决 3 + F3 阈值定稿 ===
# 索引读盘加载：≤2s（实测毫秒级）
_VECTOR_INDEX_READ_TIMEOUT_SEC = 2.0
# 模型初始化（BGE-M3 / bge-reranker，一次性进程内懒加载）：≤60s
# 单线程实测 10-14s，但 Flask threaded=True 并发竞态（E6 实锤）可膨胀到 18-37s
# 加锁后 init 只付一次，60s 留足头寸（人工裁决 2026-12-05）
_MODEL_INIT_TIMEOUT_SEC = 60.0
# 单次 retrieve 推理（含 query encode 端到端）：≤2.0s
# 生产实测单条 encode 物理耗时 0.687-0.860s，0.5s 阈值物理不可达
# SSE 总耗时 LLM 占 10s+，retrieve 2.0s 用户无感（人工裁决 2026-12-05）
_VECTOR_RETRIEVE_TIMEOUT_SEC = 2.0
# 单次 rerank 推理：维持无硬阈值，实测留档

# 运行时只读盘不在线构建（裁决 2③）
_VECTOR_INDEX_PATH = Path(__file__).parent / "data" / "vector_index.faiss"
_VECTOR_META_PATH = Path(__file__).parent / "data" / "vector_index_meta.json"

# 进程内降级缓存：首次失败后不再重试加载
_VECTOR_BROKEN = False                  # BGE-M3 加载/构建 FAISS 索引失败 → True
_RERANKER_BROKEN = False               # bge-reranker-base 加载失败 → True

# S7.6：运行时恢复观测计数器（去粘滞化）
# 语义：运行时超时/异常不再写 _VECTOR_BROKEN（那是"初始化永久坏"的语义），
# 只累加这个计数器做 stderr 观测日志。每次调用都尝试向量路径，超时当轮降级 BM25，
# 下一次调用自动重试——恢复不需要显式分支，重试就是默认行为。
_VECTOR_RETRIEVE_FAIL_COUNT = 0
_VECTOR_RETRIEVE_FAIL_LOCK = threading.Lock()
_VECTOR_RETRIEVE_FAIL_THRESHOLD = 2   # 仅用于日志打印，无行为依赖

# S7.5-F1: Flask threaded=True 同进程并发竞态修复（裁决 2026-12-05）
# Flask threaded=True 为每个请求 spawn 新线程 — 并发请求同时进入 _ensure_vector_loaded
# 无锁时三个线程同时过 broken 检查 → 三次并发 BGEM3FlagModel() + warmup（E6 实锤）
# Lock 作用：只允许第一个线程执行真实 init，其余线程等锁后 double-check 直接返回
_VECTOR_LOCK = threading.Lock()
_RERANKER_LOCK = threading.Lock()

# 懒加载状态
_BGE_MODEL = None                       # BGEM3FlagModel 实例
_BGE_DIM = 0                            # BGE-M3 输出向量维度（1024）
_VECTOR_INDEX: "faiss.IndexFlatIP | None" = None   # 运行时只读的单一大索引
_VECTOR_OFFSETS: list[dict] = []                      # city_key → (start, count) 映射
_SPOT_INDEX: list[dict] = []                         # flatten 后的 spots 列表（与向量下标对齐）

_RERANKER = None                        # FlagReranker 实例


_DATA_PATH = Path(__file__).parent / "data" / "destinations.json"


# ============================================================
# 加载层：fail-fast（禁止静默降级为空库）+ 字段级校验
# ============================================================
def _validate_spot_fields(spot: dict, city_name: str, idx: int) -> None:
    """逐景点字段级校验——ticket≥0、duration_h>0、lat∈[-90,90]、lng∈[-180,180]。

    fail-fast：任何一条校验失败直接抛 RuntimeError，携带完整景点名 + 错误明细。
    S7 验收 load_index 铁律：不能静默吞掉脏数据。
    """
    errors: list[str] = []
    name = spot.get("name", "(unnamed)")

    ticket = spot.get("ticket")
    if not isinstance(ticket, (int, float)) or isinstance(ticket, bool) or ticket < 0:
        errors.append(f"ticket={ticket!r} 必须是非负数字")

    dur = spot.get("duration_h")
    if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur <= 0:
        errors.append(f"duration_h={dur!r} 必须是正数")

    lat = spot.get("lat")
    if not isinstance(lat, (int, float)) or isinstance(lat, bool) or not (-90 <= lat <= 90):
        errors.append(f"lat={lat!r} 必须在 [-90, 90]")

    lng = spot.get("lng")
    if not isinstance(lng, (int, float)) or isinstance(lng, bool) or not (-180 <= lng <= 180):
        errors.append(f"lng={lng!r} 必须在 [-180, 180]")

    if errors:
        raise RuntimeError(
            f"[destination_db] {city_name} 第 {idx} 个景点「{name}」字段非法:\n"
            + "\n".join(f"  - {e}" for e in errors)
        )


def load_index() -> tuple[dict, set]:
    """加载知识库。成功返回 (city_index, canonical_names)。
    
    失败（文件缺失 / JSON 损坏 / 解析后为空 / 景点字段非法）直接抛 RuntimeError。
    模块级立即加载——import planner 时即抛异常，Flask 启动即失败。
    """
    if not _DATA_PATH.exists():
        raise RuntimeError(
            f"[destination_db] 知识库文件不存在: {_DATA_PATH}\n"
            f"这是技术故障（data/destinations.json 缺失），不是业务无解。"
        )

    try:
        with open(_DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"[destination_db] 知识库 JSON 损坏: {e.msg} (line {e.lineno}, col {e.colno})\n"
            f"这是技术故障，不是业务无解——请修复 JSON 后重启。"
        )
    except OSError as e:
        raise RuntimeError(f"[destination_db] 读取失败: {e}")

    city_index: dict[str, dict] = {}
    canonical: set[str] = set()

    for city in data.get("cities", []):
        main = city.get("city", "").strip()
        if not main:
            continue

        # S7：逐景点字段级校验 —— fail-fast
        for idx, spot in enumerate(city.get("spots", []), start=1):
            _validate_spot_fields(spot, main, idx)

        canonical.add(main)
        city_index[main.lower()] = city

        en = city.get("city_en", "").strip()
        if en:
            city_index[en.lower()] = city

        for alias in city.get("aliases", []):
            a = alias.strip().lower()
            if a:
                city_index[a] = city

    if not city_index:
        raise RuntimeError(
            "[destination_db] 知识库解析后为空库（没有任何 city 条目）。"
        )

    return city_index, canonical


# 模块级加载（import 时立即执行一次，失败直接抛 RuntimeError）
CITY_INDEX, CANONICAL_NAMES = load_index()


# ============================================================
# 查询层：在库校验（O(1)）
# ============================================================
def is_known(city: str) -> bool:
    """在库校验：空值/None → False；否则 strip + lower 后查 CITY_INDEX。"""
    if not city:
        return False
    return city.strip().lower() in CITY_INDEX


def get_city(city: str) -> dict | None:
    """返回命中的城市完整 dict（含 coords + spots），未命中返回 None。"""
    if not city:
        return None
    return CITY_INDEX.get(city.strip().lower())


def known_cities() -> list[str]:
    """返回所有主名排序列表（供调试 / no_solution 消息候选）。"""
    return sorted(CANONICAL_NAMES)


def match_spot_by_name(name: str, city_spots: list[dict]) -> dict | None:
    """景点名三层匹配——用于 LLM 输出简称/变体名 → 库内主名 spot dict。

    Layer 1: 精确匹配 name == spot["name"]
    Layer 2: 子串匹配（LLM 输出是库内主名的子串 / 或反之）——处理"宽窄巷子"
            → 库内"宽窄巷子历史文化区"
    Layer 3: 完全失配 → None

    被 planner._build_daily_plans（拿 ticket/duration_min/lat/lng）和
    llm_gateway.call_guide（拿 intro_cn/intro_en）同时消费。
    """
    if not name:
        return None
    target = name.strip()

    # Layer 1: 精确匹配
    for s in city_spots:
        if s.get("name", "") == target:
            return s

    # Layer 2: 子串 / 包含匹配（双向）
    for s in city_spots:
        full = s.get("name", "")
        if target in full or full in target:
            return s

    # Layer 3: 失配
    return None


# ============================================================
# 检索层：BM25 简化版初检 + category 标签加分
# ============================================================
@dataclass
class SpotResult:
    """检索结果条目。score 统一 0-1 归一化。"""
    spot: dict
    score: float
    source: str  # "init" | "rerank"


# 中文单字分词 + 英文单词切分（零依赖）
def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    tokens: list[str] = []
    word_buffer: list[str] = []
    for ch in text.lower():
        if ch.isascii() and ch.isalnum():
            word_buffer.append(ch)
        else:
            if word_buffer:
                tokens.append("".join(word_buffer))
                word_buffer = []
            if ch not in "，。！？、；：""''（）【】…— \t\n\r":
                tokens.append(ch)
    if word_buffer:
        tokens.append("".join(word_buffer))
    return tokens


def _idf(token: str, city_spots: list[dict]) -> float:
    n = len(city_spots)
    if n == 0:
        return 0.0
    df = sum(
        1 for s in city_spots
        if token in _tokenize(s.get("name", ""))
        or token in _tokenize(s.get("intro_cn", ""))
    )
    return math.log((n + 1) / (df + 1)) + 1.0


def _bm25_score(query_tokens: list[str], spot: dict, city_spots: list[dict]) -> float:
    name_tokens = _tokenize(spot.get("name", ""))
    intro_tokens = _tokenize(spot.get("intro_cn", ""))
    all_tokens = name_tokens * 3 + intro_tokens  # 名称权重 3x
    tf = Counter(all_tokens)
    score = 0.0
    for qt in query_tokens:
        score += tf.get(qt, 0) * _idf(qt, city_spots)
    return score


_CATEGORY_INTENT: dict[str, list[str]] = {
    "亲子": ["亲子", "小孩", "儿童", "带娃", "家庭", "小朋友"],
    "购物": ["购物", "逛街", "买东西", "商圈"],
    "美食": ["美食", "吃", "小吃", "好吃", "肉夹馍", "火锅"],
    "园林": ["园林", "古典", "花园", "拙政", "留园", "虎丘"],
    "博物馆": ["博物馆", "历史", "文物", "参观", "文物"],
    "自然": ["自然", "风景", "山水", "徒步", "户外", "登山"],
    "宗教": ["寺庙", "宗教", "佛教", "道观"],
    "世界文化遗产": ["世界遗产", "遗产", "长城", "故宫"],
}


def _category_bonus(query: str, spot: dict) -> float:
    category = spot.get("category", "")
    for intent, keywords in _CATEGORY_INTENT.items():
        if intent in category:
            for kw in keywords:
                if kw in query:
                    return 0.3
    return 0.0


# ============================================================
# S7.5：向量引擎 —— 懒加载 + FAISS 索引构建
# ============================================================
def _build_spot_text(spot: dict) -> str:
    """拼接向量编码文本：名称 + intro_cn + category（空格分隔）。"""
    parts = [
        spot.get("name", ""),
        spot.get("intro_cn", ""),
        spot.get("category", ""),
    ]
    return " ".join(p for p in parts if p)


def _flatten_spots_with_offsets() -> tuple[list[dict], list[dict]]:
    """从 data/destinations.json 读**主名**列表，构造 flatten spots + city 偏移映射。

    ⚠️ 只遍历 5 个主名 city_lower，和 build_vector_index.py 完全对齐。
    禁止遍历 CITY_INDEX（CITY_INDEX 含 25 个别名 key，sorted 顺序不同会导致 offset 对不上）。
    """
    raw = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    spot_index: list[dict] = []
    offsets: list[dict] = []
    idx = 0
    for c in raw["cities"]:
        city_lower = c["city"].lower()
        spots = c.get("spots", [])
        if not spots:
            continue
        start = idx
        for spot in spots:
            spot_index.append(spot)
            idx += 1
        offsets.append({"city_key": city_lower, "start": start, "count": len(spots)})
    return spot_index, offsets


def _ensure_vector_loaded() -> bool:
    """懒加载向量引擎（运行时只读盘，裁决 2③）。

    两阶段：
      A. 索引读盘：faiss.read_index + meta JSON + spots 对齐 → ≤2s（裁决 3）
      B. BGE-M3 模型初始化 + warmup → ≤60s（裁决 F3，单线程实测 10-14s）
    任一超时或异常 → _VECTOR_BROKEN=True，后续直接走 BM25。
    禁止在线 encode + FAISS add（构建由 build_vector_index.py 离线完成）。

    S7.5-F1 加锁（裁决 2026-12-05）：
      Flask threaded=True 并发竞态 → 三个线程同时过 broken 检查 → 三次并发 BGEM3FlagModel()（E6 实锤）
      - 无锁快速路径: broken 或已加载 → 直接返回（避免已加载时白等锁）
      - with _VECTOR_LOCK: 只允许第一个线程执行真实 init
      - double-check: 拿锁后再判一次（其他线程可能已完成）
      - F2 铁律: 超时计时从 with _VECTOR_LOCK 内部开始 — 等锁线程不计入任何超时
    """
    global _BGE_MODEL, _BGE_DIM, _VECTOR_BROKEN
    global _VECTOR_INDEX, _VECTOR_OFFSETS, _SPOT_INDEX

    print(
        f"[destination_db][E7] pid={os.getpid()} ppid={os.getppid()} _ensure_vector_loaded enter "
        f"broken={_VECTOR_BROKEN} index_loaded={_VECTOR_INDEX is not None} model_loaded={_BGE_MODEL is not None}",
        file=sys.stderr,
        flush=True,
    )

    # === 快速路径（无锁）: broken 或已加载 → 直接返回 ===
    if _VECTOR_BROKEN or (_VECTOR_INDEX is not None and _BGE_MODEL is not None):
        return not _VECTOR_BROKEN

    # === 拿锁 + double-check ===
    # 等锁线程不计入任何超时（F2 铁律：超时作用域仅限锁内实际执行的 init 线程）
    with _VECTOR_LOCK:
        # double-check: 拿锁后可能其他线程已完成 init 或标 broken
        if _VECTOR_BROKEN:
            return False
        if _VECTOR_INDEX is not None and _BGE_MODEL is not None:
            return True

        print(
            f"[destination_db] pid={os.getpid()} acquired _VECTOR_LOCK, starting init...",
            file=sys.stderr,
            flush=True,
        )

        if not _HAS_FAISS or not _check_bge_available():
            print(
                "[destination_db] faiss / FlagEmbedding 未安装，向量引擎不可用，降级 BM25",
                file=sys.stderr,
            )
            _VECTOR_BROKEN = True
            return False

        # === 阶段 A：索引读盘 ===
        # 超时计时从这里开始（锁内，只有一个线程执行）
        t_a0 = time.time()
        try:
            if not _VECTOR_INDEX_PATH.exists():
                print(
                    f"[destination_db] 向量索引文件缺失: {_VECTOR_INDEX_PATH}，在线构建已禁用（裁决 2③），降级 BM25",
                    file=sys.stderr,
                )
                _VECTOR_BROKEN = True
                return False

            _VECTOR_INDEX = faiss.read_index(str(_VECTOR_INDEX_PATH))

            # meta 可选：运行时从 CITY_INDEX 重建 offsets（构建脚本的 meta 可参考但不依赖）
            _SPOT_INDEX, _VECTOR_OFFSETS = _flatten_spots_with_offsets()
            _BGE_DIM = _VECTOR_INDEX.d

            t_a = time.time() - t_a0
            print(
                f"[destination_db] FAISS 索引读盘完成: {_VECTOR_INDEX.ntotal} 条 dim={_BGE_DIM} 耗时={t_a:.4f}s",
                file=sys.stderr,
            )
        except Exception as e:
            print(
                f"[destination_db] 向量索引读盘失败: {e}",
                file=sys.stderr,
            )
            _VECTOR_BROKEN = True
            return False

        if t_a > _VECTOR_INDEX_READ_TIMEOUT_SEC:
            print(
                f"[destination_db] 索引读盘超时 ({t_a:.4f}s > {_VECTOR_INDEX_READ_TIMEOUT_SEC}s)，标记 broken",
                file=sys.stderr,
            )
            _VECTOR_BROKEN = True
            return False

        # === 阶段 B：BGE-M3 模型初始化 ===
        try:
            from FlagEmbedding import BGEM3FlagModel
        except ImportError as e:
            print(f"[destination_db] FlagEmbedding 延迟 import 失败: {e}", file=sys.stderr)
            _VECTOR_BROKEN = True
            return False

        t_b0 = time.time()
        try:
            _BGE_MODEL = BGEM3FlagModel("BAAI/bge-m3", use_fp16=False)

            # 裁决 C: 冷启动 warmup — 10 次单条 dense-only encode（匹配真实 batch_size=1）
            # torch CPU FP32 JIT 按 batch_size 编译 — 批量 warmup 不捂热单条编码路径
            # 实测: 3 条 batch→retrieve 0.7s, 20 次单条→init 18.65s, 10 次单条 平衡
            for _ in range(10):
                warmup = _BGE_MODEL.encode(
                    ["warmup query: 旅游景点搜索"],
                    return_dense=True,
                    return_sparse=False,
                    return_colbert_vecs=False,
                )
            warmup_dense = warmup["dense_vecs"] if isinstance(warmup, dict) else warmup
            _BGE_DIM = int(warmup_dense.shape[1])
            t_b = time.time() - t_b0
            print(
                f"[destination_db] BGE-M3 init + warmup dim={_BGE_DIM} 耗时={t_b:.2f}s",
                file=sys.stderr,
            )
        except Exception as e:
            print(
                f"[destination_db] BGE-M3 初始化失败: {e}",
                file=sys.stderr,
            )
            _VECTOR_BROKEN = True
            return False

        # F3: 阈值 60s（人工裁决 2026-12-05）
        # 超时作用域仅限锁内实际执行 init 的线程（F2 铁律）
        if t_b > _MODEL_INIT_TIMEOUT_SEC:
            print(
                f"[destination_db] BGE-M3 init+warmup 超时 ({t_b:.2f}s > {_MODEL_INIT_TIMEOUT_SEC}s)，标记 broken",
                file=sys.stderr,
            )
            _VECTOR_BROKEN = True
            return False

        print(
            f"[destination_db] pid={os.getpid()} init complete, releasing _VECTOR_LOCK",
            file=sys.stderr,
            flush=True,
        )
        return True


def _ensure_reranker_loaded() -> bool:
    """懒加载 bge-reranker-base。

    超时判定：加载耗时 > _MODEL_INIT_TIMEOUT_SEC（60s，人工裁决 2026-12-05 F3）
    后续 rerank 直接走规则重排。

    S7.5-F1 加锁（裁决 2026-12-05）：同 _ensure_vector_loaded 模式
      - 快速路径: broken 或已加载 → 直接返回
      - with _RERANKER_LOCK + double-check
      - F2 铁律: 超时计时从锁内开始，等锁线程不计入
    """
    global _RERANKER, _RERANKER_BROKEN

    print(
        f"[destination_db][E7] pid={os.getpid()} ppid={os.getppid()} _ensure_reranker_loaded enter "
        f"broken={_RERANKER_BROKEN} reranker_loaded={_RERANKER is not None}",
        file=sys.stderr,
        flush=True,
    )

    # === 快速路径（无锁）===
    if _RERANKER_BROKEN or _RERANKER is not None:
        return not _RERANKER_BROKEN

    # === 拿锁 + double-check ===
    with _RERANKER_LOCK:
        if _RERANKER_BROKEN:
            return False
        if _RERANKER is not None:
            return True

        print(
            f"[destination_db] pid={os.getpid()} acquired _RERANKER_LOCK, starting init...",
            file=sys.stderr,
            flush=True,
        )

        if not _check_bge_available():
            _RERANKER_BROKEN = True
            return False

        try:
            from FlagEmbedding import FlagReranker
        except ImportError as e:
            print(f"[destination_db] FlagEmbedding 延迟 import 失败: {e}", file=sys.stderr)
            _RERANKER_BROKEN = True
            return False

        t0 = time.time()
        try:
            _RERANKER = FlagReranker("BAAI/bge-reranker-base", use_fp16=False)
            print(
                f"[destination_db] bge-reranker-base 加载成功 耗时={time.time() - t0:.2f}s",
                file=sys.stderr,
            )
        except Exception as e:
            print(
                f"[destination_db] bge-reranker-base 加载失败: {e}",
                file=sys.stderr,
            )
            _RERANKER_BROKEN = True
            return False

        # F2 铁律：超时计时仅限锁内
        if time.time() - t0 > _MODEL_INIT_TIMEOUT_SEC:
            print(
                f"[destination_db] bge-reranker-base 加载超时 ({time.time() - t0:.2f}s > {_MODEL_INIT_TIMEOUT_SEC}s)，标记 broken",
                file=sys.stderr,
            )
            _RERANKER_BROKEN = True
            return False

        print(
            f"[destination_db] pid={os.getpid()} reranker init complete, releasing _RERANKER_LOCK",
            file=sys.stderr,
            flush=True,
        )
        return True


def _bm25_retrieve(city: str, query: str) -> list[SpotResult]:
    """BM25 降级路径 — 复用既有 BM25 + category_bonus 逻辑。"""
    city_dict = get_city(city)
    if not city_dict:
        return []

    spots = city_dict.get("spots", [])
    if not spots:
        return []

    query_tokens = _tokenize(query)
    if not query_tokens:
        return []

    scored: list[tuple[dict, float]] = []
    max_score = 0.0
    for spot in spots:
        bm25 = _bm25_score(query_tokens, spot, spots)
        cat_bonus = _category_bonus(query, spot)
        score = bm25 + cat_bonus
        max_score = max(max_score, score)
        scored.append((spot, score))

    if max_score == 0:
        return []

    scored.sort(key=lambda x: x[1], reverse=True)
    return [
        SpotResult(spot=s, score=round(raw / max_score, 4), source="init")
        for s, raw in scored
    ]


def _vector_retrieve(city: str, query: str) -> list[SpotResult]:
    """向量版初检 — 单一大 FAISS IndexFlatIP 内积搜索（裁决 2③ 运行时只读盘）。

    dense-only encode query → 搜索全部 34 条 → 过滤出目标 city → 归一化返回。
    """
    city_dict = get_city(city)
    if not city_dict:
        return []

    if _VECTOR_INDEX is None or not _SPOT_INDEX:
        return []

    # 找到 city_key 对应的 offset 范围
    city_lower = city_dict.get("city", "").lower()
    offset = None
    for o in _VECTOR_OFFSETS:
        if o["city_key"] == city_lower:
            offset = o
            break
    if offset is None:
        return []

    start, count = offset["start"], offset["count"]

    try:
        # dense-only encode（与构建脚本同裁决 1）
        enc = _BGE_MODEL.encode(
            [query],
            return_dense=True,
            return_sparse=False,
            return_colbert_vecs=False,
        )
        qvec = enc["dense_vecs"] if isinstance(enc, dict) else enc
        qvec = np.ascontiguousarray(qvec, dtype=np.float32)
    except Exception:
        return []

    # 搜索全部，然后按 city offset 过滤（返回 city 全部候选，和 BM25 对齐）
    total = len(_SPOT_INDEX)
    scores, ids = _VECTOR_INDEX.search(qvec, total)

    city_hits: list[tuple[float, int]] = []
    for score, idx in zip(scores[0], ids[0]):
        if start <= idx < start + count:
            city_hits.append((float(score), int(idx)))

    if not city_hits:
        return []

    max_score = max(s for s, _ in city_hits)
    if max_score <= 0:
        return []

    # hybrid boost：BGE-M3 语义相似度 + BM25 名精确匹配（补向量语义检索的关键词丢失）
    # 向量检索里"春熙路"长文本 encode 向量比"熊猫基地"短文本向量表达更充分 — BM25 name 匹配补这个缺陷
    query_tokens = _tokenize(query)

    results: list[SpotResult] = []
    for score, idx in city_hits:
        spot = _SPOT_INDEX[idx]
        final = score / max_score  # 基础：向量归一化分
        # BM25 name token 匹配加分（和 _category_bonus 同 0.3 量级）
        name_tokens = _tokenize(spot.get("name", ""))
        if query_tokens and any(t in name_tokens for t in query_tokens):
            final += 0.3
        results.append(SpotResult(
            spot=spot,
            score=round(final, 4),
            source="init",  # 初始检索统一用 "init"（BM25/向量 都算初检，红线 test_s6 硬断此值）
        ))

    # 重新排序（加了 hybrid boost 后顺序可能变）
    results.sort(key=lambda x: x.score, reverse=True)
    return results


# ============================================================
# 对外接口 —— retrieve（向量优先，失败降级 BM25）
# ============================================================
def retrieve(city: str, query: str) -> list[SpotResult]:
    """检索入口 — S7.6：向量优先，运行时超时不再永久降级（去粘滞化）。

    返回全部候选，按分数降序排列（不截断）。调用方可按需切片 [:5]。

    永久降级（与初始化同口径，_ensure_vector_loaded 内部设）：
      - _VECTOR_BROKEN=True（BGE-M3/FAISS 加载失败）→ 直接走 BM25
      - _VECTOR_PREFERRED=False → 强制 BM25

    运行时行为（S7.6 去粘滞化）：
      - 每次调用都尝试向量路径（除非永久 broken）
      - 超时/异常 → 当轮降级 BM25，**不写 _VECTOR_BROKEN**，只累加观测计数器
      - 下一次调用自动重试向量路径（恢复不需要显式分支，重试就是默认行为）
    """
    global _VECTOR_RETRIEVE_FAIL_COUNT

    # 快速路径：永久 broken（初始化失败）或强制 BM25 → 不走向量
    if not _VECTOR_PREFERRED or _VECTOR_BROKEN:
        return _bm25_retrieve(city, query)

    ready = _ensure_vector_loaded()
    if not ready:
        return _bm25_retrieve(city, query)

    t0 = time.time()
    try:
        results = _vector_retrieve(city, query)
        elapsed = time.time() - t0

        if elapsed > _VECTOR_RETRIEVE_TIMEOUT_SEC + 0.05:
            # 运行时超时：当轮降级 BM25，但不设 _VECTOR_BROKEN——下一次调用自动重试向量
            with _VECTOR_RETRIEVE_FAIL_LOCK:
                _VECTOR_RETRIEVE_FAIL_COUNT += 1
                print(
                    f"[destination_db] 向量 retrieve 超时 ({elapsed:.3f}s), "
                    f"连续失败 {_VECTOR_RETRIEVE_FAIL_COUNT}/{_VECTOR_RETRIEVE_FAIL_THRESHOLD}",
                    file=sys.stderr,
                )
            return _bm25_retrieve(city, query)

        # 成功：清零观测计数器
        with _VECTOR_RETRIEVE_FAIL_LOCK:
            if _VECTOR_RETRIEVE_FAIL_COUNT > 0:
                print(
                    f"[destination_db] 向量 retrieve 成功，清零连续失败计数",
                    file=sys.stderr,
                )
                _VECTOR_RETRIEVE_FAIL_COUNT = 0
        return results

    except Exception as e:
        # 运行时异常：同超时处理——不永久 broken
        with _VECTOR_RETRIEVE_FAIL_LOCK:
            _VECTOR_RETRIEVE_FAIL_COUNT += 1
            print(
                f"[destination_db] 向量 retrieve 异常: {e}, "
                f"连续失败 {_VECTOR_RETRIEVE_FAIL_COUNT}/{_VECTOR_RETRIEVE_FAIL_THRESHOLD}",
                file=sys.stderr,
            )
        return _bm25_retrieve(city, query)


# ============================================================
# 重排层：bge-reranker-base 精排优先，失败降级规则重排 → 返回 top-N
# ============================================================
def _rule_rerank(candidates: list[SpotResult], query: str, top_n: int) -> list[SpotResult]:
    """规则重排（降级路径）— S6 原始 3 维度二次打分逻辑，完整保留零改动。"""
    if len(candidates) <= 1:
        return candidates[:top_n]

    days_match = {}
    for m in re.finditer(r"(\d+)天|(\d+)(?:天)?行程", query):
        days_match[int(m.group(1) or m.group(2))] = True

    top5_slice = candidates[:min(5, len(candidates))]
    prices = [c.spot.get("ticket", 0) for c in top5_slice]
    if len(prices) >= 2:
        avg = sum(prices) / len(prices)
        price_var = sum((p - avg) ** 2 for p in prices) / len(prices)
        diversity_bonus = min(price_var / 5000, 0.2)
    else:
        diversity_bonus = 0.0

    cat_counts: Counter = Counter()

    reranked: list[SpotResult] = []
    for idx, cand in enumerate(candidates):
        spot = cand.spot
        score = cand.score

        dur = spot.get("duration_h", 0)
        if "亲子" in query or "小孩" in query or "带娃" in query:
            if spot.get("category") in ("亲子教育", "自然景观"):
                score += 0.15
        if "快速" in query or "半天" in query or "短" in query:
            if dur <= 2:
                score += 0.1
        if len(days_match) == 1:
            days_val = list(days_match.keys())[0]
            if dur <= days_val * 2:
                score += 0.08

        cat = spot.get("category", "其他")
        if cat_counts[cat] >= 3:
            score -= 0.1
        cat_counts[cat] += 1

        if idx < 5:
            score += diversity_bonus

        reranked.append(SpotResult(spot=spot, score=round(score, 4), source="rerank"))

    reranked.sort(key=lambda x: x.score, reverse=True)
    return reranked[:top_n]


def rerank(candidates: list[SpotResult], query: str, top_n: int = 10) -> list[SpotResult]:
    """重排入口 — S7.5：bge-reranker-base 优先，失败降级规则重排。

    精排分数融合：final = 0.4 × 初检分 + 0.6 × reranker 归一化分。
    返回 top_n 默认 10（S7 scan 接库覆盖 ≥5 天行程）。
    eval_recall 显式传 top_n=5 维持 Recall@5 评测口径不变。

    降级条件（返回规则重排，签名零变）：
      - _RERANKER_BROKEN=True（首次加载失败/超时已标记）
      - _ensure_reranker_loaded() 失败
      - bge-reranker 推理任何异常
    """
    global _RERANKER_BROKEN

    if len(candidates) <= 1:
        return candidates[:top_n]

    # 向量路径的初检 source=="vector" 的精排融合权重不同？
    # 不，统一 0.4/0.6 —— 人工裁决认可
    RERANK_WEIGHT_INIT = 0.4
    RERANK_WEIGHT_RRANK = 0.6

    if _RERANKER_PREFERRED and not _RERANKER_BROKEN and _check_bge_available():
        ready = _ensure_reranker_loaded()
        if ready and _RERANKER is not None:
            try:
                # 取前 20 条或全部候选用于精排（太多也没必要）
                rr_input = candidates[:min(20, len(candidates))]
                pairs = [(query, _build_spot_text(c.spot)) for c in rr_input]
                rr_scores = _RERANKER.compute_score(pairs)
                rr_scores = list(rr_scores)  # FlagReranker 返回 list[float] 或 ndarray

                min_rr = min(rr_scores) if rr_scores else 0.0
                max_rr = max(rr_scores) if rr_scores else 1.0
                if max_rr - min_rr < 1e-8:
                    max_rr = min_rr + 1e-8

                reranked: list[SpotResult] = []
                for cand, rr_raw in zip(rr_input, rr_scores):
                    # min-max 归一化到 [0, 1]（bge-reranker 原始分可能全负数）
                    rr_norm = (rr_raw - min_rr) / (max_rr - min_rr) if max_rr > min_rr else 0.5
                    final = (RERANK_WEIGHT_INIT * cand.score
                             + RERANK_WEIGHT_RRANK * rr_norm)
                    reranked.append(SpotResult(
                        spot=cand.spot,
                        score=round(final, 4),
                        source="rerank",
                    ))

                reranked.sort(key=lambda x: x.score, reverse=True)
                return reranked[:top_n]

            except Exception as e:
                print(
                    f"[destination_db] bge-reranker 推理异常: {e}，降级规则重排",
                    file=sys.stderr,
                )

    # 降级
    return _rule_rerank(candidates, query, top_n)

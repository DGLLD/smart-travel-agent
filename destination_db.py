"""
舟游 · S6 目的地知识库（加载 + 查询 + 轻量检索/重排）

职责：
1. load_index() → fail-fast（文件缺失/JSON 损坏直接抛 RuntimeError）
2. is_known(city) → bool（planner 在库校验用）
3. get_city(city) → dict | None（返回完整城市 dict）
4. retrieve(city, query) → list[SpotResult]（BM25 初检，返回全部候选不截断）
5. rerank(candidates, query) → list[SpotResult]（从全部候选重选 top-5）

零外部依赖（只 import json / pathlib / collections.Counter / math / sys / re / dataclasses）。
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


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


def retrieve(city: str, query: str) -> list[SpotResult]:
    """轻量检索：BM25 初检 + category 标签加分。
    
    返回全部候选，按分数降序排列（不截断）。调用方可按需切片 [:5]。
    """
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


# ============================================================
# 重排层：对初检全部候选按 3 维度二次打分 → 返回 top-N（默认 10）
# ============================================================
def rerank(candidates: list[SpotResult], query: str, top_n: int = 10) -> list[SpotResult]:
    """对候选列表按 duration 匹配 + 门票多样性 + category 平衡 二次重排。

    top_n 默认 10（S7 scan 接库需要足够景点覆盖 ≥5 天行程）。
    eval_recall 显式传 top_n=5 以保证 Recall@5 评测口径不变。
    """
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
        score = cand.score  # 基底：初检分

        # 维度 1：duration 意图匹配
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

        # 维度 2：category 平衡惩罚（同类连续出现扣）
        cat = spot.get("category", "其他")
        if cat_counts[cat] >= 3:
            score -= 0.1
        cat_counts[cat] += 1

        # 维度 3：门票多样性 bonus（加到 top-5 区间内所有条目）
        if idx < 5:
            score += diversity_bonus

        reranked.append(SpotResult(spot=spot, score=round(score, 4), source="rerank"))

    reranked.sort(key=lambda x: x.score, reverse=True)
    return reranked[:top_n]

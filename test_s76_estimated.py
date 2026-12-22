"""
舟游 · S7.6 estimated 唯一来源同步单测

测试结构（2 条）：
  E-1  Mock 链路：done 帧 estimated == validator.check_budget 累加值 4990
                  && estimated != MockClient 硬编码值 7800（反恒真）
  E-2  回退场景：规则 A 回退后最终 estimated = 最后一次校验引擎值

前提：
  1. 强制 MockClient（monkeypatch llm_gateway.LLM_PROVIDER='mock'）——不触达真实付费 API。
  2. 粗暴 monkeypatch destination_db.retrieve / rerank 两个 public API 返回极简假数据，
     彻底不走向量引擎/BGE-M3/reranker 加载路径（测试秒级完成）。
  3. planner 管线无景点去重逻辑（Grep 全仓去重/unique 零命中），
     MockClient._build_itinerary 5×2 排列 10 景点位原封不动传入 check_budget。

保护：test_validator.py 64 + test_s6.py 14 + test_s7_load_index.py 18 + test_s75_vector.py 14 = 110 基线不动。
"""
from __future__ import annotations

import json

import pytest

import destination_db
import llm_gateway
from destination_db import SpotResult


# ============================================================
# SSE 帧解析辅助（复用 test_s6 的做法）
# ============================================================
def _parse_sse_frames(raw_frames: list[str]) -> list[dict]:
    parsed: list[dict] = []
    for line in raw_frames:
        stripped = line.strip()
        if stripped.startswith("data: "):
            json_part = stripped[len("data: "):].strip()
            if json_part:
                try:
                    parsed.append(json.loads(json_part))
                except json.JSONDecodeError:
                    pass
    return parsed


# ============================================================
# 共享 fixture：粗暴 mock destination_db.retrieve / rerank
# 彻底不走 BGE-M3 / reranker 加载（E-1/E-2 不测检索引擎，秒级完成）
# ============================================================
@pytest.fixture
def _mock_db(monkeypatch):
    # retrieve：返回该城市前 5 个真实景点（scan 节点用 top-5）
    def _fake_retrieve(city, query):
        city_dict = destination_db.get_city(city)
        if not city_dict:
            return []
        return [
            SpotResult(spot=s, score=1.0 - i * 0.1, source="init")
            for i, s in enumerate(city_dict["spots"][:5])
        ]

    # rerank：直接返回前 top_n 个候选（跳过 bge-reranker-base 加载）
    def _fake_rerank(candidates, query, top_n=10):
        return candidates[:top_n]

    monkeypatch.setattr(destination_db, "retrieve", _fake_retrieve)
    monkeypatch.setattr(destination_db, "rerank", _fake_rerank)


# ============================================================
# E-1：Mock 链路 estimated == 引擎累加值（含完整算式）
# ============================================================
def test_mock_estimated_equals_engine_grand_total(_mock_db, monkeypatch):
    """MockClient 硬编码 estimated = total_budget - 200 = 7800。
    planner node_guide 注入后应被覆盖为 validator.check_budget 精确值 4940。

    关键前置：_itinerary_to_daily_plans (planner.py L93-106) 用
    destination_db.match_spot_by_name 把 MockClient 硬编码 ticket 覆盖成
    destinations.json 库内真实门票价。算式基于库内真实数据：

    具体算式（people=2, days=5, _MOCK_HOTEL_PRICE=400, _MOCK_INTERCITY=600）：
      Mock 5 天 × 2 景点排列 + 库内真实 ticket（Mock 值→库内值）：
        Day1 宽窄巷子(0→0) + 锦里(0→0)
        Day2 武侯祠(55→**50**) + 杜甫草堂(50→50)       ← 库覆盖 -5
        Day3 锦里(0→0) + 都江堰(80→80)
        Day4 杜甫草堂(50→50) + 青城山(100→**80**)      ← 库覆盖 -20
        Day5 都江堰(80→80) + 熊猫基地(55→55)
      门票单票和 = 0+0+50+50+0+80+50+80+80+55 = 445
      门票总额   = 445 × 2 = 890
      城际总额   = 600 × 2 = 1200（只计一次往返，Day1 intercity_pp=600，其他天=0）
      住宿总额   = ceil(2/2) × 400 × (5-1) = 1 × 400 × 4 = 1600
      市内交通   = 50 × 5 = 250
      餐饮总额   = 100 × 2 × 5 = 1000
      grand_total = 890 + 1200 + 1600 + 250 + 1000 = **4940**
    """
    # 强制 MockClient，不触达真实付费 API
    monkeypatch.setattr(llm_gateway, "LLM_PROVIDER", "mock")

    from planner import run
    frames = list(run({
        "origin": "杭州", "destination": "成都",
        "days": 5, "people": 2, "total_budget": 8000,
    }))
    parsed = _parse_sse_frames(frames)
    done = [f for f in parsed if f["key"] == "done"][0]
    estimated = done["msg"]["budget_summary"]["estimated"]

    # 断言 1：等于引擎累加值（具体字面量，反恒真）
    assert estimated == 4940, \
        f"estimated 应为引擎累加值 4940，实际 {estimated}"

    # 断言 2：反恒真 —— 不等于 MockClient 硬编码值
    # MockClient._build_itinerary 写死 estimated = total_budget - 200 = 7800
    assert estimated != 7800, \
        f"estimated 被 MockClient 硬编码值污染（7800），校验引擎覆盖失效"


# ============================================================
# E-2：规则 A 回退后最终 estimated = 最后一次引擎值
# ============================================================
def test_estimated_after_retry_uses_final_engine_value(_mock_db, monkeypatch):
    """规则 A 回退后，最终 done 帧 estimated = 最后一次校验引擎 grand_total。

    模拟：第一次 itinerary 故意超预算（ticket=99999 让 rule_a.grand_total 巨大），
    触发 retry → scan 重调 → 第二次 itinerary 正常。
    强制 MockClient，不触达真实付费 API。
    """
    monkeypatch.setattr(llm_gateway, "LLM_PROVIDER", "mock")

    import copy
    call_seq = [0]
    orig_call = llm_gateway.call

    def fake_call(tier, origin, destination, days, people, total_budget, extra_context=""):
        call_seq[0] += 1
        result = orig_call(tier, origin, destination, days, people, total_budget, extra_context)
        if call_seq[0] == 1:
            # deepcopy 避免污染 LangGraph 内部引用
            result = copy.deepcopy(result)
            for dp in result.get("days", []):
                for spot in dp.get("spots", []):
                    spot["ticket"] = 99999
        # 第二次及以后：保持 Mock 原始排列（ticket 是正常值）
        return result

    monkeypatch.setattr(llm_gateway, "call", fake_call)

    from planner import run
    frames = list(run({
        "origin": "杭州", "destination": "成都",
        "days": 5, "people": 2, "total_budget": 8000,
    }))
    parsed = _parse_sse_frames(frames)

    # 断言：应触发了回退（pick_day 事件 ≥ 1 条）
    pick_days = [f for f in parsed if f["key"] == "pick_day"]
    assert len(pick_days) >= 1, \
        f"预期至少触发 1 次回退，实际 pick_day 数={len(pick_days)}"

    done_list = [f for f in parsed if f["key"] == "done"]
    assert len(done_list) == 1, f"预期 1 条 done，实际 {len(done_list)}"

    estimated = done_list[0]["msg"]["budget_summary"]["estimated"]

    # 第二次（最后一次）grand_total 应该是正常 Mock 排列的值 4940
    # （库内门票价覆盖 MockClient 硬编码，同 E-1）
    assert estimated == 4940, \
        f"estimated 应为最后一次引擎累加值 4940，实际 {estimated}"

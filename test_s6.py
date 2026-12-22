"""
舟游 · S6 目的地知识库 + 在库校验接线 + 检索/重排单测（独立文件）

测试结构（14 条，2+4+4+4）：
  TestDbLoadFailFast       (2) — 知识库加载层 fail-fast
  TestDbQuery              (4) — is_known / get_city 查询层
  TestRetrieveRerank       (4) — BM25 初检 + rerank 重排
  TestWiring               (4) — planner.run() 在库校验接线

基线保护：64 条 validator 测试不动（在 test_validator.py 独立文件）。
"""
from __future__ import annotations
import json

import pytest

import destination_db
from planner import run


# ============================================================
# 1. destination_db 加载层（fail-fast）
# ============================================================
class TestDbLoadFailFast:

    def test_load_success(self):
        """模块 import 时成功加载，CITY_INDEX 与 CANONICAL_NAMES 已就绪。"""
        assert hasattr(destination_db, "CITY_INDEX")
        assert hasattr(destination_db, "CANONICAL_NAMES")
        assert len(destination_db.CITY_INDEX) >= 5, "至少应加载 5 个主名城市"

    def test_each_city_has_at_least_6_spots(self):
        """每城至少 6 个景点（Recall@5 有意义；<6 会导致 Recall 恒为 1.0）。"""
        for city_name, city_dict in destination_db.CITY_INDEX.items():
            # 别名 key 跳过，只查主名（主名等于 city_dict["city"].lower()）
            if city_name != city_dict.get("city", "").lower():
                continue
            spots = city_dict.get("spots", [])
            assert len(spots) >= 6, f"{city_dict['city']} 只有 {len(spots)} 景点（<6 会退化 Recall@5）"


# ============================================================
# 2. 查询层：在库校验 + get_city
# ============================================================
class TestDbQuery:

    def test_major_cities_in_db(self):
        """Mock Client 核心城市 + 常用出发地必须在库。"""
        for city in ["成都", "北京", "西安", "杭州", "苏州"]:
            assert destination_db.is_known(city) is True, f"{city} 必须在库"

    def test_unknown_empty_none_not_in_db(self):
        """完全陌生的城市 + 空值 + None 一律返回 False。"""
        assert destination_db.is_known("外星") is False
        assert destination_db.is_known("") is False
        assert destination_db.is_known(None) is False

    def test_alias_case_insensitive_strip(self):
        """别名 + 大小写 + 前后空格自动归一化。"""
        assert destination_db.is_known("chengdu") is True
        assert destination_db.is_known("CHENGDU") is True
        assert destination_db.is_known("  成都  ") is True
        assert destination_db.is_known("cdu") is True
        assert destination_db.is_known("hz") is True

    def test_get_city_returns_complete_dict(self):
        """get_city 返回 dict 含所有必需字段；景点含 S6 关键字段。"""
        c = destination_db.get_city("成都")
        assert c is not None
        assert c["city"] == "成都"
        assert c["city_en"] == "Chengdu"
        assert "coords" in c and "lat" in c["coords"] and "lng" in c["coords"]
        assert len(c["spots"]) >= 6
        for spot in c["spots"]:
            for f in ["name", "name_en", "ticket", "duration_h", "lat", "lng", "intro_cn", "intro_en", "data_source"]:
                assert f in spot, f"成都景点缺字段 {f}: {spot.get('name', 'unknown')}"
            assert isinstance(spot["lat"], float)
            assert isinstance(spot["lng"], float)


# ============================================================
# 3. 检索 + 重排（BM25 初检 + rerank 二次打分）
# ============================================================
class TestRetrieveRerank:

    def test_retrieve_returns_list_of_spot_results(self):
        """retrieve 返回 SpotResult 列表；每条含 spot/score/source；source='init'。"""
        results = destination_db.retrieve("成都", "大熊猫基地")
        assert len(results) > 0
        for r in results:
            assert hasattr(r, "spot")
            assert hasattr(r, "score")
            assert hasattr(r, "source")
            assert r.source == "init"

    def test_panda_base_ranks_top_for_panda_query(self):
        """query='大熊猫基地' → 熊猫基地应该在初检 top-2。"""
        results = destination_db.retrieve("成都", "大熊猫基地")
        names = [r.spot["name"] for r in results]
        assert "成都大熊猫繁育研究基地" in names[:2], \
            f"期望熊猫基地在 top-2，实际初检顺序: {names[:5]}"

    def test_rerank_takes_top5_from_all_candidates(self):
        """rerank 从全部候选重选 top-5；每条 source='rerank'；分数 ≥ 0。"""
        init = destination_db.retrieve("北京", "博物馆历史文化")
        reranked = destination_db.rerank(init, "博物馆历史文化", top_n=5)
        assert len(reranked) == 5
        for r in reranked:
            assert r.source == "rerank"
            assert isinstance(r.score, float)
            assert r.score >= 0

    def test_retrieve_unknown_city_returns_empty(self):
        """不在库的城市 → 空 list（不是异常，也不是 None）。"""
        assert destination_db.retrieve("外星", "景点") == []


# ============================================================
# 4. planner.run() 在库校验接线（SSE 帧解析）
# ============================================================
def _parse_sse_frames(raw_frames: list[str]) -> list[dict]:
    """planner.run() 产出 SSE 帧字符串列表 → 解析为 dict 列表。"""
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


class TestWiring:

    def test_known_destination_runs_full_pipeline_to_done(self):
        """在库 destination → 正常主管线 → ≥5 帧 + 有 done + 无 no_solution。"""
        frames = list(run({
            "origin": "杭州", "destination": "成都",
            "days": 5, "people": 2, "total_budget": 8000,
        }))
        parsed = _parse_sse_frames(frames)
        assert len(parsed) >= 5, \
            f"在库应走完主管线（≥5帧），实际只有 {len(parsed)}: {[f.get('key') for f in parsed]}"
        assert any(f.get("key") == "done" for f in parsed), \
            f"在库应走到 done 帧: {[f.get('key') for f in parsed]}"
        assert not any(f.get("key") == "no_solution" for f in parsed), \
            f"在库不应触发 no_solution: {[f.get('key') for f in parsed]}"

    def test_unknown_destination_single_no_solution_not_error(self):
        """不在库 → 单帧 result/no_solution（业务无解，不是 error）。"""
        frames = list(run({
            "origin": "杭州", "destination": "外星",
            "days": 5, "people": 2, "total_budget": 8000,
        }))
        parsed = _parse_sse_frames(frames)
        assert len(parsed) == 1, \
            f"不在库应只发 1 帧，实际 {len(parsed)}: {parsed}"
        f = parsed[0]
        assert f["status"] == "result", \
            f"不在库必须是 result 通道（业务无解），实际 status={f['status']}"
        assert f["key"] == "no_solution", \
            f"不在库必须 key=no_solution，实际 key={f['key']}"
        # 禁止事项：不能走 error 通道、不能伪装成 technical_failure
        assert f["status"] != "error", "禁止走 error 通道（业务无解 ≠ 技术故障）"
        assert f["key"] != "technical_failure"

    def test_trigger_order_no_solution_before_days_ask(self):
        """触发顺序验证：destination 不在库 + days=9 → 只出 no_solution，days ask 被覆盖。"""
        frames = list(run({
            "origin": "杭州", "destination": "外星",
            "days": 9, "people": 2, "total_budget": 8000,
        }))
        parsed = _parse_sse_frames(frames)
        assert len(parsed) == 1, \
            f"不在库+days9 应只触发 no_solution，实际 {len(parsed)}: {parsed}"
        assert parsed[0]["key"] == "no_solution", \
            f"触发顺序失败：应优先在库校验，实际 key={parsed[0].get('key')}"
        assert parsed[0]["key"] != "clarify", \
            "days ask 应被前置的 no_solution 覆盖"

    def test_days_9_still_asks_when_destination_in_db(self):
        """在库 + days=9 → ask 追问仍正常（在库校验不影响既有 days 越界逻辑）。"""
        frames = list(run({
            "origin": "杭州", "destination": "成都",
            "days": 9, "people": 2, "total_budget": 8000,
        }))
        parsed = _parse_sse_frames(frames)
        assert len(parsed) == 1, \
            f"在库+days9 应只发 1 帧 ask，实际 {len(parsed)}: {parsed}"
        f = parsed[0]
        assert f["status"] == "ask", f"应该走 ask 通道，实际 status={f['status']}"
        assert f["key"] == "clarify", f"应该 key=clarify，实际 key={f['key']}"

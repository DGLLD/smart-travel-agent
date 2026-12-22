"""
舟游 · S7 load_index 字段级校验 + rerank top_n + match_spot_by_name 单测

测试结构（11 条，3+8）：
  TestSpotValidationPass  (3) — 合法数据通过（含边界 ticket=0 / duration_h=2.5）
  TestSpotValidationFail  (8) — 非法数据触发 RuntimeError + 错误明细
  TestRerankTopN          (2) — rerank 默认 top_n=10 与显式 top_n=5
  TestMatchSpotByName     (3) — 三层匹配（精确 / 子串 / 失配）

保护：test_validator.py 64 基线 + test_s6.py 14 基线 = 78 不动。
"""
from __future__ import annotations

import pytest

import destination_db
from destination_db import _validate_spot_fields, rerank, retrieve, match_spot_by_name


# ============================================================
# 1. 合法数据通过（正例）
# ============================================================
class TestSpotValidationPass:

    def test_real_data_all_spots_pass(self):
        """真实 destinations.json 34 个景点全部通过字段校验。"""
        for city_name, city_dict in destination_db.CITY_INDEX.items():
            # 只查主名
            if city_name != city_dict.get("city", "").lower():
                continue
            for idx, spot in enumerate(city_dict.get("spots", []), start=1):
                _validate_spot_fields(spot, city_name, idx)

    def test_ticket_zero_ok(self):
        """ticket=0（免费景点）是合法边界值。"""
        spot = {"name": "X", "ticket": 0, "duration_h": 2, "lat": 30.0, "lng": 120.0}
        _validate_spot_fields(spot, "TestCity", 1)   # 无异常 = 通过

    def test_float_fields_ok(self):
        """duration_h / lat / lng 为 float 时合法。"""
        spot = {"name": "Y", "ticket": 55, "duration_h": 3.5, "lat": 30.7308, "lng": 104.1446}
        _validate_spot_fields(spot, "TestCity", 1)


# ============================================================
# 2. 非法数据触发 RuntimeError（负例）
# ============================================================
class TestSpotValidationFail:

    def test_ticket_negative_fails(self):
        spot = {"name": "A", "ticket": -10, "duration_h": 2, "lat": 30.0, "lng": 120.0}
        with pytest.raises(RuntimeError, match="ticket"):
            _validate_spot_fields(spot, "X", 1)

    def test_ticket_string_fails(self):
        spot = {"name": "B", "ticket": "fifty", "duration_h": 2, "lat": 30.0, "lng": 120.0}
        with pytest.raises(RuntimeError, match="ticket"):
            _validate_spot_fields(spot, "X", 1)

    def test_ticket_bool_fails(self):
        """bool 是 int 子类，isinstance(True, int)==True，必须显式排除。"""
        spot = {"name": "C", "ticket": True, "duration_h": 2, "lat": 30.0, "lng": 120.0}
        with pytest.raises(RuntimeError, match="ticket"):
            _validate_spot_fields(spot, "X", 1)

    def test_duration_h_zero_fails(self):
        spot = {"name": "D", "ticket": 50, "duration_h": 0, "lat": 30.0, "lng": 120.0}
        with pytest.raises(RuntimeError, match="duration_h"):
            _validate_spot_fields(spot, "X", 1)

    def test_duration_h_negative_fails(self):
        spot = {"name": "E", "ticket": 50, "duration_h": -1.5, "lat": 30.0, "lng": 120.0}
        with pytest.raises(RuntimeError, match="duration_h"):
            _validate_spot_fields(spot, "X", 1)

    def test_lat_out_of_range_fails(self):
        spot = {"name": "F", "ticket": 50, "duration_h": 2, "lat": 100.5, "lng": 120.0}
        with pytest.raises(RuntimeError, match="lat"):
            _validate_spot_fields(spot, "X", 1)

    def test_lng_out_of_range_fails(self):
        spot = {"name": "G", "ticket": 50, "duration_h": 2, "lat": 30.0, "lng": -190}
        with pytest.raises(RuntimeError, match="lng"):
            _validate_spot_fields(spot, "X", 1)

    def test_multiple_fields_same_error_bundle(self):
        """同时有多条非法字段——错误信息必须一并列出，不吞。"""
        spot = {"name": "H", "ticket": -1, "duration_h": 0, "lat": 30.0, "lng": 120.0}
        with pytest.raises(RuntimeError) as excinfo:
            _validate_spot_fields(spot, "X", 1)
        msg = str(excinfo.value)
        assert "ticket" in msg and "duration_h" in msg, f"应列出多条错误, 实际: {msg}"


# ============================================================
# 3. rerank top_n 默认 + 显式
# ============================================================
class TestRerankTopN:

    def test_default_top_n_is_10(self):
        """成都 8 景点全部候选 + 默认 top_n=10 → 返回全部 8 条。"""
        init = retrieve("成都", "美食 宽窄巷子 锦里 春熙路")
        reranked = rerank(init, "美食 宽窄巷子 锦里 春熙路")
        assert len(reranked) <= 10, "默认 top_n=10"
        assert len(reranked) == min(10, len(init))   # 候选不足 10 时全返

    def test_explicit_top_n_5(self):
        """显式 top_n=5 → 恰好返回 5 条。"""
        init = retrieve("成都", "美食 宽窄巷子 锦里 春熙路")
        reranked = rerank(init, "美食 宽窄巷子 锦里 春熙路", top_n=5)
        assert len(reranked) == 5


# ============================================================
# 4. 三层匹配（精确 / 子串 / 失配）
# ============================================================
class TestMatchSpotByName:

    def test_exact_match(self):
        city = destination_db.get_city("成都")
        m = match_spot_by_name("成都大熊猫繁育研究基地", city["spots"])
        assert m is not None and m["name"] == "成都大熊猫繁育研究基地"

    def test_substring_match_abbrev(self):
        """LLM 输出简称 → 库内完整名。"""
        city = destination_db.get_city("成都")
        m = match_spot_by_name("宽窄巷子", city["spots"])
        assert m is not None and m["name"] == "宽窄巷子历史文化区"

    def test_full_not_in_query_also_matches(self):
        """库内完整名是 LLM 输出的子串——例如 LLM 输出宽窄巷子+历史文化。"""
        city = destination_db.get_city("成都")
        m = match_spot_by_name("宽窄巷子历史文化区 半日游", city["spots"])
        assert m is not None and m["name"] == "宽窄巷子历史文化区"

    def test_no_match_returns_none(self):
        city = destination_db.get_city("成都")
        assert match_spot_by_name("外星景点XYZ", city["spots"]) is None

    def test_empty_name_returns_none(self):
        city = destination_db.get_city("成都")
        assert match_spot_by_name("", city["spots"]) is None
        assert match_spot_by_name(None, city["spots"]) is None   # type: ignore[arg-type]

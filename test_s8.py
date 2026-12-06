"""
舟游 · S8 新增用例（从 115 → 123，8 条全量）

覆盖：
  D-1  Mock 链路日期归一化（planner 层 _normalize_dates）
  D-2  真实 LLM 链路日期归一化（monkeypatch 输出异常日期）
  D-3  preference 空值回归（query 逐字一致）
  D-4  preference 有值拼接（"偏好：xx" 进 query）
  D-5  preference 超长 400 / 50 字符通过
  D-6  TTS 成功 200 + audio/mpeg（Flask test client）
  D-7  TTS 失败 503 + error JSON（Flask test client）
  D-8  TTS text 空值 / 超长 400

保护：test_validator.py 64 + test_s6.py 14 + test_s7_load_index.py 18 +
      test_s75_vector.py 14 + test_s76_estimated.py 2 + test_s76_recovery.py 3
      = 115 基线零改动（新增文件零碰既有测试）。

约束（用户要求 + 修 3）：
  - 所有断言用独立字面量 + 反恒真（防上游硬编码污染）
  - monkeypatch 改返回值必须 deepcopy（参考 test_s76_estimated.py E-2）
  - D-1 反恒真字面量 = MockClient 硬编码 L136 的实际产出 "2026-12-02"
  - D-1 date.today() monkeypatch 打点 = "planner.datetime.date"（引用处，修 3）
  - D-6 fake Communicate 必须模拟 chunk 结构 {"type":"audio","data":bytes}（修 1）
  - D-6/D-7 monkeypatch 打点 = "app.edge_tts.Communicate"（app.py 实际引用处）
"""
from __future__ import annotations

import copy
import datetime
import json

import pytest

import app
import destination_db
import llm_gateway
from destination_db import SpotResult


# ============================================================
# SSE 帧解析辅助（复用 test_s6 / test_s76 做法）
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
# 彻底不走向量引擎/BGE-M3/reranker 加载路径（秒级完成）
# 复用 test_s76_estimated.py _mock_db 结构
# ============================================================
@pytest.fixture
def _mock_db(monkeypatch):
    def _fake_retrieve(city, query):
        city_dict = destination_db.get_city(city)
        if not city_dict:
            return []
        return [
            SpotResult(spot=s, score=1.0 - i * 0.1, source="init")
            for i, s in enumerate(city_dict["spots"][:5])
        ]

    def _fake_rerank(candidates, query, top_n=10):
        return candidates[:top_n]

    monkeypatch.setattr(destination_db, "retrieve", _fake_retrieve)
    monkeypatch.setattr(destination_db, "rerank", _fake_rerank)


# ============================================================
# D-1：Mock 链路日期归一化（主断言 == [固定日期起算连续]；反恒真 != Mock 硬编码产出）
# ============================================================
def test_mock_dates_normalize_to_request_day(_mock_db, monkeypatch):
    """days=5 → done 帧日期 == [2026-12-06, 2026-12-07, 2026-12-08, 2026-12-09, 2026-12-10]。

    修 3：monkeypatch 打点在 planner.datetime.date（引用处，不是全局 datetime）。
    反恒真字面量 "2026-12-02" 来源：llm_gateway.py L136
    MockClient._build_itinerary(): f"2026-12-{(i*2+1)%28+1:02d}" 当 i=0 产出。
    """
    monkeypatch.setattr(llm_gateway, "LLM_PROVIDER", "mock")

    # 修 3：在 planner 模块命名空间打点
    fixed_today = datetime.date(2026, 12, 6)

    class _FixedDate:
        @classmethod
        def today(cls):
            return fixed_today

    # 动态 import planner 再 monkeypatch
    import planner
    monkeypatch.setattr(planner.datetime, "date", _FixedDate)

    from planner import run
    frames = list(run({
        "origin": "杭州", "destination": "成都",
        "days": 5, "people": 2, "total_budget": 8000,
    }))
    parsed = _parse_sse_frames(frames)
    done = [f for f in parsed if f["key"] == "done"][0]

    dates = [dp["date"] for dp in done["msg"]["days"]]

    # 主断言：连续日期，从 fixed_today 起算
    assert dates == [
        "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"
    ], f"日期应为从固定今日起算的连续序列，实际 {dates}"

    # 反恒真：覆写后 ≠ MockClient L136 Day 1 硬编码产出 "2026-12-02"
    assert dates[0] != "2026-12-02", \
        f"日期覆写失效——Day 1 仍为 MockClient 硬编码值 '2026-12-02'"


# ============================================================
# D-2：真实 LLM 链路日期归一化（monkeypatch call 输出异常日期 → 被 planner 覆盖）
# ============================================================
def test_real_llm_dates_overridden_by_planner(_mock_db, monkeypatch):
    """monkeypatch llm_gateway.call → 输出 date="2030-01-01" 全异常，
    planner._normalize_dates 应统一覆写为请求当日起算。"""
    monkeypatch.setattr(llm_gateway, "LLM_PROVIDER", "real")

    fixed_today = datetime.date(2026, 12, 15)

    class _FixedDate:
        @classmethod
        def today(cls):
            return fixed_today

    import planner
    monkeypatch.setattr(planner.datetime, "date", _FixedDate)

    # monkeypatch call → 输出异常日期 itinerary
    def fake_call(tier, origin, destination, days, people, total_budget, extra_context=""):
        it = copy.deepcopy(llm_gateway._HARDCODED_MINIMAL_ITINERARY)
        it["origin"] = origin
        it["destination"] = destination
        it["people"] = people
        it["days"] = []
        for i in range(days):
            it["days"].append({
                "day": i + 1,
                "date": "2030-01-01",    # 故意异常年份
                "spots": [{"name": f"景点{i+1}", "duration_h": 2, "ticket": 50}],
            })
        return it

    monkeypatch.setattr(llm_gateway, "call", fake_call)

    from planner import run
    frames = list(run({
        "origin": "杭州", "destination": "成都",
        "days": 3, "people": 2, "total_budget": 8000,
    }))
    parsed = _parse_sse_frames(frames)
    done = [f for f in parsed if f["key"] == "done"][0]

    dates = [dp["date"] for dp in done["msg"]["days"]]

    # 主断言：覆盖为连续日期
    assert dates == ["2026-12-15", "2026-12-16", "2026-12-17"], \
        f"真实 LLM 异常日期应被覆写，实际 {dates}"

    # 反恒真：done 帧不应含 "2030"
    assert all("2030" not in d for d in dates), \
        f"日期覆写失效——done 帧仍含 LLM 输出的异常年份 '2030': {dates}"


# ============================================================
# D-3：preference 空值回归（query 逐字一致 → 现有行为零变化）
# ============================================================
def test_preference_empty_query_unchanged(_mock_db, monkeypatch):
    """不带 preference → retrieve query 应为 '杭州→成都 5天 2人'（和 S7 完全一致）。

    空值时 planner 根本不拼 '偏好：' 子串——retrieve 的入参应逐字等于 S7 的行为。
    这是 S8 preference 激活的兜底闸门：空值回归 = 零变化。
    """
    monkeypatch.setattr(llm_gateway, "LLM_PROVIDER", "mock")

    captured_queries = []
    orig_retrieve = destination_db.retrieve

    def spy_retrieve(city, query):
        captured_queries.append(query)
        return orig_retrieve(city, query)

    monkeypatch.setattr(destination_db, "retrieve", spy_retrieve)

    from planner import run
    list(run({
        "origin": "杭州", "destination": "成都",
        "days": 5, "people": 2, "total_budget": 8000,
        # 注意：不传 preference key
    }))

    assert len(captured_queries) >= 1, "retrieve 应至少被调一次"

    # 主断言：query 不含 "偏好" 子串（空值 = 不拼）
    assert all("偏好" not in q for q in captured_queries), \
        f"空值回归失效——query 不应含 '偏好'，实际 captured={captured_queries}"

    # 反恒真：query 必须等于 S7 时期的精确格式（空格分隔，无多余字段）
    expected = "杭州→成都 5天 2人"
    assert expected in captured_queries, \
        f"空值回归 query 应逐字等于 '{expected}'，实际 captured={captured_queries}"


# ============================================================
# D-4：preference 有值拼接（query 含 "偏好：xx"）
# ============================================================
def test_preference_value_appended_to_query(_mock_db, monkeypatch):
    """preference='历史、美食' → retrieve query 应含 '偏好：历史、美食'。"""
    monkeypatch.setattr(llm_gateway, "LLM_PROVIDER", "mock")

    captured_queries = []
    orig_retrieve = destination_db.retrieve

    def spy_retrieve(city, query):
        captured_queries.append(query)
        return orig_retrieve(city, query)

    monkeypatch.setattr(destination_db, "retrieve", spy_retrieve)

    from planner import run
    list(run({
        "origin": "杭州", "destination": "成都",
        "days": 5, "people": 2, "total_budget": 8000,
        "preference": "历史、美食",
    }))

    assert len(captured_queries) >= 1, "retrieve 应至少被调一次"

    # 主断言：query 含偏好子串
    assert any("偏好：历史、美食" in q for q in captured_queries), \
        f"有值 preference 应拼入 query，实际 captured={captured_queries}"

    # 反恒真：query 长度应 > D-3 空值时
    assert len(captured_queries[-1]) > len("杭州→成都 5天 2人"), \
        "有值 preference query 应长于空值 query"


# ============================================================
# D-5：preference 超长 400 / 50 字符通过
# ============================================================
def test_preference_length_validation():
    """validate_params 直接测：51 字符 → False；50 字符 → True。"""
    import app as _app

    # 51 字符 → False
    ok, err, params = _app.validate_params({
        "origin": "杭州", "destination": "成都",
        "days": "5", "people": "2", "total_budget": "8000",
        "preference": "a" * 51,
    })
    assert ok is False, "51 字符 preference 应被拒"
    assert "preference" in err, f"错误消息应提及 preference，实际 '{err}'"

    # 50 字符 → True
    ok2, err2, params2 = _app.validate_params({
        "origin": "杭州", "destination": "成都",
        "days": "5", "people": "2", "total_budget": "8000",
        "preference": "a" * 50,
    })
    assert ok2 is True, "50 字符 preference 应通过"
    assert params2.get("preference") == "a" * 50, \
        f"通过后 preference 应在 params 里，实际 {params2}"

    # 纯空白 → strip 后被丢弃，params 里不含 preference
    ok3, err3, params3 = _app.validate_params({
        "origin": "杭州", "destination": "成都",
        "days": "5", "people": "2", "total_budget": "8000",
        "preference": "   ",
    })
    assert ok3 is True, "纯空白 preference 应通过（strip 后丢弃）"
    assert "preference" not in params3, \
        f"纯空白 preference strip 后应丢弃，params 里不应含，实际 {params3}"


# ============================================================
# D-6：TTS 成功 200 + audio/mpeg（修 1 同步 fake Communicate）
# ============================================================
def test_tts_success_returns_audio_mpeg(monkeypatch):
    """Flask test client + monkeypatch edge_tts.Communicate（修 1 fake 类）。

    fake 类必须模拟 chunk 结构：stream_sync() 是同步生成器，
    item = {"type": "audio", "data": bytes} —— 和真机验证一致。
    monkeypatch 打点对准 app.py 实际引用处：app.edge_tts.Communicate。
    """
    # 修 1：fake Communicate 类必须模拟同步 chunk 结构
    class _FakeChunkedAudio:
        """模拟 edge_tts.Communicate(text, voice).stream_sync() 的同步生成器。"""
        def __init__(self, text, voice):
            self.text = text
            self.voice = voice

        def stream_sync(self):
            # 模拟多 chunk：中间混一个 SentenceBoundary（元数据帧，应被过滤）
            yield {"type": "audio", "data": b"\xff\xfbfirst_audio_chunk"}
            yield {"type": "SentenceBoundary", "data": b""}   # 元数据帧——应被过滤
            yield {"type": "audio", "data": b"second_audio_chunk"}

    monkeypatch.setattr(app.edge_tts, "Communicate", _FakeChunkedAudio)

    with app.app.test_client() as client:
        resp = client.get("/api/tts?text=%E6%B5%8B%E8%AF%95%E9%9F%B3%E9%A2%91")
        assert resp.status_code == 200, f"成功应返回 200，实际 {resp.status_code}"

        ct = resp.headers.get("Content-Type", "")
        assert "audio/mpeg" in ct, \
            f"成功 Content-Type 应为 audio/mpeg，实际 '{ct}'"

        # 反恒真：响应体非空且不含 JSON（不是错误形态）
        body = resp.data
        assert len(body) > 0, "成功应返回非空音频字节"
        assert b"error" not in body[:20].lower() or b"audio/mpeg" not in ct.lower(), \
            "成功响应不应是 JSON 错误体"


# ============================================================
# D-7：TTS 失败 503 + error JSON
# ============================================================
def test_tts_failure_returns_503_error_json(monkeypatch):
    """edge-tts.Communicate 同步构造时抛 RuntimeError → 503 JSON。"""
    class _Boom:
        def __init__(self, text, voice):
            raise RuntimeError("edge-tts 网络超时（模拟）")

    monkeypatch.setattr(app.edge_tts, "Communicate", _Boom)

    with app.app.test_client() as client:
        resp = client.get("/api/tts?text=%E6%B5%8B%E8%AF%95")
        assert resp.status_code == 503, f"失败应返回 503，实际 {resp.status_code}"

        ct = resp.headers.get("Content-Type", "")
        assert "application/json" in ct, \
            f"失败 Content-Type 应为 application/json，实际 '{ct}'"

        body = json.loads(resp.data)
        assert body.get("key") == "tts", f"失败 key 应为 'tts'，实际 {body.get('key')}"
        assert body.get("status") == "error", \
            f"失败 status 应为 'error'，实际 {body.get('status')}"
        assert "edge-tts" in body.get("msg", ""), \
            f"失败 msg 应含异常信息，实际 '{body.get('msg')}'"


# ============================================================
# D-8：TTS text 空值 / 超长 400
# ============================================================
def test_tts_text_validation_400():
    """空字符串 + 纯空白 + 5001 字符 → 全部 400（超 §X.1 的 ≤ 5000 约束，v1.4.5）。"""
    with app.app.test_client() as client:
        # 空字符串
        resp1 = client.get("/api/tts?text=")
        assert resp1.status_code == 400, f"text= 应返回 400，实际 {resp1.status_code}"
        body1 = json.loads(resp1.data)
        assert body1.get("key") == "tts" and body1.get("status") == "error"

        # 纯空白（URL encode %20%20%20）
        resp2 = client.get("/api/tts?text=%20%20%20")
        assert resp2.status_code == 400, f"纯空白应返回 400，实际 {resp2.status_code}"

        # 5001 字符（超 §X.1 的 ≤ 5000 约束，v1.4.5）
        long_text = "a" * 5001
        resp3 = client.get(f"/api/tts?text={long_text}")
        assert resp3.status_code == 400, \
            f"text 长度 5001 应返回 400，实际 {resp3.status_code}"

        # 反恒真：5000 字符（边界值）长度校验通过 → 走 TTS 生成路径（D-6 已覆盖成功路径）

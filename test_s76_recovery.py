"""
舟游 · S7.6 retrieve broken 去粘滞化单测

测试结构（3 条）：
  R-1  连续 2 次超时后第 3 次自动恢复向量检索（spy 断言调用次数）
  R-2  连续 3 次超时后第 4 次成功 → 计数器清零
  R-3  _VECTOR_BROKEN=True（初始化永久坏）时 100 次调用永不尝试向量路径

前提：全部用例 monkeypatch _ensure_vector_loaded → True（跳过模型 init），
      用受控 fake_vector_retrieve 模拟超时/成功时序，
      不依赖真实 BGE-M3 模型（检索引擎正确性已由 test_s75_vector 覆盖）。
      全局变量改动全部用 monkeypatch.setattr（不用直接赋值），避免状态泄漏。

保护：test_validator.py 64 + test_s6.py 14 + test_s7_load_index.py 18 + test_s75_vector.py 14 = 110 基线不动。
"""
from __future__ import annotations

import time
from unittest import mock

import pytest

import destination_db
from destination_db import SpotResult


# ============================================================
# 共享 fixture：reset 全局状态 + spy bm25/vector 调用次数
# ============================================================
@pytest.fixture
def _reset_vec_state(monkeypatch):
    """每次用例重置向量引擎全局状态。
    
    注意：_VECTOR_RETRIEVE_FAIL_LOCK 是 threading.Lock 实例，
    不能通过 type(lock)() 创建新实例。Lock 是进程级常量，
    不需要每个用例重置——只需把计数器清零即可。
    """
    monkeypatch.setattr(destination_db, "_VECTOR_BROKEN", False)
    monkeypatch.setattr(destination_db, "_VECTOR_PREFERRED", True)
    monkeypatch.setattr(destination_db, "_VECTOR_RETRIEVE_FAIL_COUNT", 0)
    # 跳过真实模型 init（S7.6 不测加载逻辑）
    monkeypatch.setattr(destination_db, "_ensure_vector_loaded", lambda: True)


@pytest.fixture
def _spy_bm25_vec(monkeypatch):
    """spy：记录 _bm25_retrieve / _vector_retrieve 调用次数。"""
    bm25_calls = []
    vec_calls = []
    orig_bm25 = destination_db._bm25_retrieve

    def counted_bm25(city, query):
        bm25_calls.append(1)
        return orig_bm25(city, query)

    monkeypatch.setattr(destination_db, "_bm25_retrieve", counted_bm25)
    return bm25_calls, vec_calls


# ============================================================
# R-1：连续 2 次超时后第 3 次自动恢复向量检索
# ============================================================
def test_2_timeouts_then_3rd_recovers_vector(_reset_vec_state, _spy_bm25_vec, monkeypatch):
    """S7.6 验收：连续两次超时后第三次自动恢复向量检索路径。

    受控 fake：前 2 次 sleep 2.1s（> _VECTOR_RETRIEVE_TIMEOUT_SEC=2.0s），
    第 3 次立即返回（sleep 0.01s）。
    spy 断言：_vector_retrieve 被调 3 次（每次 retrieve 都尝试向量），
             _bm25_retrieve 被调 2 次（前 2 次超时降级），
             fail_count 最终清零（第 3 次成功）。
    """
    bm25_calls, vec_calls = _spy_bm25_vec

    call_seq = [0]
    from destination_db import get_city as _gc

    def fake_vector_retrieve(city, query):
        call_seq[0] += 1
        vec_calls.append(call_seq[0])  # 记录是第几次
        if call_seq[0] <= 2:
            time.sleep(2.1)  # 超时：> _VECTOR_RETRIEVE_TIMEOUT_SEC=2.0s
        else:
            time.sleep(0.01)  # 成功
        city_dict = _gc(city)
        if city_dict:
            first = city_dict["spots"][0]
            return [SpotResult(spot=first, score=0.9, source="init")]
        return []

    monkeypatch.setattr(destination_db, "_vector_retrieve", fake_vector_retrieve)

    for _ in range(3):
        destination_db.retrieve("成都", "熊猫基地")

    # === spy 断言 ===
    assert call_seq[0] == 3, \
        f"_vector_retrieve 应被调 3 次，实际 {call_seq[0]}"
    assert len(bm25_calls) == 2, \
        f"_bm25_retrieve 应被调 2 次（前 2 次超时降级），实际 {len(bm25_calls)}"
    assert destination_db._VECTOR_RETRIEVE_FAIL_COUNT == 0, \
        f"成功后 fail_count 应清零，实际 {destination_db._VECTOR_RETRIEVE_FAIL_COUNT}"


# ============================================================
# R-2：连续 3 次超时后第 4 次成功 → 计数器清零
# ============================================================
def test_3_timeouts_then_4th_success_resets_counter(_reset_vec_state, _spy_bm25_vec, monkeypatch):
    """连续 3 次超时 → fail_count 累到 3；第 4 次成功 → fail_count 清零。"""
    bm25_calls, vec_calls = _spy_bm25_vec

    call_seq = [0]
    from destination_db import get_city as _gc

    def fake_vector_retrieve(city, query):
        call_seq[0] += 1
        vec_calls.append(call_seq[0])
        if call_seq[0] <= 3:
            time.sleep(2.1)  # 前 3 次超时
        else:
            time.sleep(0.01)  # 第 4 次成功
        city_dict = _gc(city)
        if city_dict:
            first = city_dict["spots"][0]
            return [SpotResult(spot=first, score=0.9, source="init")]
        return []

    monkeypatch.setattr(destination_db, "_vector_retrieve", fake_vector_retrieve)

    # 前 3 次超时
    for _ in range(3):
        destination_db.retrieve("成都", "熊猫基地")

    # 中间断言：fail_count 已累到 3
    assert destination_db._VECTOR_RETRIEVE_FAIL_COUNT == 3, \
        f"3 次超时后 fail_count 应为 3，实际 {destination_db._VECTOR_RETRIEVE_FAIL_COUNT}"

    # 第 4 次成功
    destination_db.retrieve("成都", "熊猫基地")

    assert call_seq[0] == 4, f"_vector_retrieve 应被调 4 次，实际 {call_seq[0]}"
    assert len(bm25_calls) == 3, f"_bm25_retrieve 应被调 3 次，实际 {len(bm25_calls)}"
    assert destination_db._VECTOR_RETRIEVE_FAIL_COUNT == 0, \
        f"成功后 fail_count 应清零，实际 {destination_db._VECTOR_RETRIEVE_FAIL_COUNT}"


# ============================================================
# R-3：_VECTOR_BROKEN=True（初始化永久坏）时永不尝试向量路径
# ============================================================
def test_permanent_broken_skips_vector_never_retries(_spy_bm25_vec, monkeypatch):
    """永久 broken 语义不被运行时计数器覆盖。

    _VECTOR_BROKEN=True 时连续 100 次 retrieve：
      - _vector_retrieve 被调 0 次
      - _bm25_retrieve 被调 100 次
      - 运行时计数器不累加（BM25 路径不触发计数逻辑）
    """
    bm25_calls, vec_calls = _spy_bm25_vec

    monkeypatch.setattr(destination_db, "_VECTOR_BROKEN", True)
    monkeypatch.setattr(destination_db, "_VECTOR_PREFERRED", True)
    monkeypatch.setattr(destination_db, "_VECTOR_RETRIEVE_FAIL_COUNT", 0)

    # fake_vector_retrieve 不应被调；如果被调会断言失败
    def _assert_never_called(city, query):
        vec_calls.append("SHOULD_NOT_HAPPEN")
        raise AssertionError("_vector_retrieve 不应被调（永久 broken 快速路径应在 retrieve 入口就 return）")

    monkeypatch.setattr(destination_db, "_vector_retrieve", _assert_never_called)

    for _ in range(100):
        destination_db.retrieve("成都", "熊猫基地")

    assert len(vec_calls) == 0, \
        f"永久 broken 时不应尝试向量路径，_vector_retrieve 被调 {len(vec_calls)} 次"
    assert len(bm25_calls) == 100, \
        f"永久 broken 时 100 次调用应全部走 BM25，实际 {len(bm25_calls)}"
    assert destination_db._VECTOR_RETRIEVE_FAIL_COUNT == 0, \
        f"BM25 路径不应累加运行时计数器，实际 {destination_db._VECTOR_RETRIEVE_FAIL_COUNT}"

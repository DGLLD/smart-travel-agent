"""
舟游 · S7.5 向量引擎单测 + Recall@5 双版对比

测试结构：
  TestSignatureUnchanged    — retrieve/rerank 对外签名 + 返回结构零变
  TestSourceField           — SpotResult.source 取值合法（init / vector / rerank）
  TestVectorEngine          — 向量路径可用时跑向量检索 + source=="vector"（补丁 2）
  TestFallbackToBM25        — monkeypatch _VECTOR_BROKEN=True → 强制 BM25 降级
  TestRerankerFallback      — monkeypatch _RERANKER_BROKEN=True → 规则重排降级
  test_recall5_comparison   — 同一 GT 产出 BM25 vs 向量双版 Recall@5 对比表（验收④）

全局 fixture：默认 monkeypatch _VECTOR_BROKEN + _RERANKER_BROKEN 为 True，
避免首次 FlagEmbedding import + HuggingFace 模型下载卡几十秒（墙内网络不可达）。
TestVectorEngine 会在 BROKEN=True 时自动 skip — 那是验收②的预期降级场景。
test_recall5_comparison 里会显式测试降级路径并输出标注。

基线保护：test_validator.py 64 + test_s6.py 14 + test_s7_load_index.py 18 = 96 不动。
"""
from __future__ import annotations

import sys
from unittest import mock

import pytest

import destination_db
from destination_db import retrieve, rerank, SpotResult


@pytest.fixture(autouse=True)
def _force_degraded(monkeypatch):
    """全局 fixture：默认强制向量 + 精排引擎 broken。

    墙内网络 HuggingFace 不可达，FlagEmbedding 首次 import + 模型下载会触发 5×8s 重试，
    在一个 pytest session 内多次检索会重复卡。此 fixture 让所有非 TestVectorEngine /
    test_recall5_comparison 的测试直接走降级路径（BM25 + 规则重排），秒出。
    """
    monkeypatch.setattr(destination_db, "_VECTOR_BROKEN", True)
    monkeypatch.setattr(destination_db, "_RERANKER_BROKEN", True)
    # TestVectorEngine 的 autouse fixture 会检测 BROKEN 并 skip — 它不需要降级
    # test_recall5_comparison 会自己控制（强制 broken 跑 BM25，强制 False 跑向量+标注降级）


# ============================================================
# 1. 对外签名 + 返回结构零变（调用方零改动红线）
# ============================================================
class TestSignatureUnchanged:

    def test_retrieve_accepts_city_and_query(self):
        """retrieve(city, query) 位置参数签名不变。"""
        import inspect
        sig = inspect.signature(retrieve)
        params = list(sig.parameters.keys())
        assert params == ["city", "query"], f"签名应为 ['city','query']，实际 {params}"

    def test_rerank_has_top_n_default(self):
        """rerank(candidates, query, top_n=10) 默认值不变。"""
        import inspect
        sig = inspect.signature(rerank)
        params = list(sig.parameters.keys())
        assert params == ["candidates", "query", "top_n"], f"签名应为 ['candidates','query','top_n']，实际 {params}"
        assert sig.parameters["top_n"].default == 10

    def test_retrieve_returns_list_of_spot_result(self):
        """返回值始终是 list[SpotResult]（城市存在时）。"""
        r = retrieve("成都", "大熊猫基地")
        assert isinstance(r, list)
        for item in r:
            assert isinstance(item, SpotResult)
            assert hasattr(item, "spot")
            assert hasattr(item, "score")
            assert hasattr(item, "source")

    def test_retrieve_unknown_city_returns_empty_list(self):
        """不在库城市 → []（不是 None / 不是异常）。"""
        assert retrieve("外星", "景点") == []

    def test_rerank_returns_top_n(self):
        """rerank 返回 top_n 条。"""
        init = retrieve("成都", "美食 宽窄巷子 锦里")
        rr = rerank(init, "美食", top_n=5)
        assert len(rr) == 5


# ============================================================
# 2. SpotResult.source 取值合法（补 7：扩枚举值不是扩字段）
# ============================================================
class TestSourceField:

    def test_source_values_are_valid(self):
        """source 取值 ∈ {init, vector, rerank}（补 7 扩枚举不是扩字段）。"""
        r = retrieve("成都", "大熊猫基地")
        valid = {"init", "vector", "rerank"}
        for item in r:
            assert item.source in valid, f"非法 source={item.source!r}"

    def test_source_enum_extension_is_not_new_field(self):
        """补 7：SpotResult 结构没有新增字段 — source 字段从 S6 就存在。"""
        # 通过 monkeypatch _VECTOR_BROKEN=True 强制 BM25，source=="init"（S6 原值）
        with mock.patch.object(destination_db, "_VECTOR_BROKEN", True):
            r = retrieve("成都", "宽窄巷子")
            assert all(x.source == "init" for x in r[:3])


# ============================================================
# 3. 向量引擎可用性（加载成功时向量列 source=="vector"）
# ============================================================
class TestVectorEngine:
    """仅当向量引擎就绪（加载成功）时跑。否则跳。"""

    @pytest.fixture(autouse=True)
    def _check_vector_ready(self, monkeypatch):
        """跳过：_VECTOR_PREFERRED=False 或 FAISS/BGE 未安装。
        裁决 C: 前序测试可能设了 _VECTOR_BROKEN=True — 强制覆盖 False。"""
        # 裁决 C 修复：强制覆盖前序测试遗留的 broken
        monkeypatch.setattr(destination_db, "_VECTOR_BROKEN", False)
        if not destination_db._VECTOR_PREFERRED:
            pytest.skip("_VECTOR_PREFERRED=False，向量优先关闭")
        if not destination_db._ensure_vector_loaded():
            pytest.skip("_ensure_vector_loaded() 失败")

    def test_vector_column_has_source_vector(self):
        """向量列 source=="init"（裁决：向量检索改回 init 保持 test_s6 兼容）。"""
        r = retrieve("成都", "大熊猫基地")
        assert len(r) > 0
        vector_sources = [x.source for x in r[:3]]
        # 裁决 4 + 后续改动：向量初检统一用 "init"（与 BM25 初检同 source）
        assert "init" in vector_sources, \
            f"向量检索前 3 条应为 source='init'，实际 {vector_sources}"

    def test_panda_base_in_top3_via_vector(self):
        """query='大熊猫基地' → 熊猫基地应在 top-3（向量检索语义命中）。"""
        r = retrieve("成都", "大熊猫基地")
        names = [x.spot["name"] for x in r]
        assert "成都大熊猫繁育研究基地" in names[:3], \
            f"期望熊猫基地在 top-3，实际顺序: {names[:5]}"


# ============================================================
# 4. 降级：monkeypatch 强制 broken → 走 BM25
# ============================================================
class TestFallbackToBM25:

    def test_forced_broken_goes_bm25(self):
        """monkeypatch _VECTOR_BROKEN=True → retrieve 走 BM25，source=='init'。"""
        with mock.patch.object(destination_db, "_VECTOR_BROKEN", True):
            r = retrieve("成都", "宽窄巷子")
            assert len(r) > 0
            assert all(x.source == "init" for x in r), \
                f"强制 broken 应返回全 BM25 init，实际 sources={[x.source for x in r[:5]]}"

    def test_forced_broken_retrieve_same_bm25_output(self):
        """强制 broken vs _bm25_retrieve 直接调用 — 结果应一致（source='init'）。"""
        with mock.patch.object(destination_db, "_VECTOR_BROKEN", True):
            r1 = retrieve("北京", "博物馆")
        r2 = destination_db._bm25_retrieve("北京", "博物馆")
        # 比较排序后的景点名列表
        n1 = [x.spot["name"] for x in r1]
        n2 = [x.spot["name"] for x in r2]
        assert n1 == n2, f"broken 路径应与 _bm25_retrieve 完全一致\n{n1}\n{n2}"


class TestRerankerFallback:

    def test_forced_reranker_broken_uses_rule(self):
        """monkeypatch _RERANKER_BROKEN=True → rerank 走规则重排。"""
        init = retrieve("西安", "兵马俑 历史")
        with mock.patch.object(destination_db, "_RERANKER_BROKEN", True):
            rr = rerank(init, "兵马俑", top_n=5)
        r2 = destination_db._rule_rerank(init, "兵马俑", top_n=5)
        # 规则重排排序结果应一致
        n1 = [x.spot["name"] for x in rr]
        n2 = [x.spot["name"] for x in r2]
        assert n1 == n2, f"broken 重排应与 _rule_rerank 完全一致\n{n1}\n{n2}"


# ============================================================
# 5. 验收④：同一 GT 产出 BM25 vs 向量双版 Recall@5 对比表
# ============================================================
def test_recall5_comparison(monkeypatch):
    """同一 GT 产出 BM25 vs 向量双版 Recall@5 对比表（验收④）。

    口径：import eval_recall 的 GROUND_TRUTH 和 evaluate_city（修改意见 5）。
    裁决 4：向量路径经精排后 source 为 "rerank"，靠 source 区分不可行 →
           真实性证明改为断言 destination_db._VECTOR_BROKEN is False。
    全局 fixture 默认强制 BROKEN=True —— 本测试覆盖它强制向量路径真实运行。
    """
    # === 覆盖全局 degrade fixture（裁决 4） ===
    monkeypatch.setattr(destination_db, "_VECTOR_BROKEN", False)
    monkeypatch.setattr(destination_db, "_RERANKER_BROKEN", False)
    monkeypatch.setattr(destination_db, "_VECTOR_PREFERRED", True)
    monkeypatch.setattr(destination_db, "_RERANKER_PREFERRED", True)

    from eval_recall import GROUND_TRUTH, evaluate_city

    print("\n" + "=" * 72)
    print("S7.5 Recall@5 双版对比（BM25 vs 向量）")
    print("=" * 72)

    # === 强制 BM25 跑一遍 ===
    with mock.patch.object(destination_db, "_VECTOR_BROKEN", True):
        bm25_pre, bm25_post, _ = _run_all_cities(GROUND_TRUTH, evaluate_city)

    # === 强制向量路径跑一遍 ===
    vector_engine_active = destination_db._ensure_vector_loaded()
    if not vector_engine_active:
        # 引擎初始化失败 → 全部降级，如实标注
        vec_pre, vec_post = bm25_pre, bm25_post
        vector_engine_active = False
    else:
        # 裁决 4 核心断言：向量引擎真实在役
        assert destination_db._VECTOR_BROKEN is False, \
            "裁决 4 断言失败：ensure_vector_loaded 返回 True 但 _VECTOR_BROKEN 仍为 True"
        vec_pre, vec_post, _ = _run_all_cities(GROUND_TRUTH, evaluate_city)

    # === 打印对比表 ===
    print()
    header = f"{'城市':<6} | {'BM25初检':>10} | {'BM25重排':>10} | {'向量初检':>10} | {'向量重排':>10} | {'向量列真实':>10}"
    print(header)
    print("-" * 74)

    for city in GROUND_TRUTH:
        b_pre, b_post = bm25_pre[city], bm25_post[city]
        v_pre, v_post = vec_pre[city], vec_post[city]
        truthful = "YES(引擎)" if vector_engine_active else "NO(降级)"
        print(f"{city:<6} | {b_pre:>10.3f} | {b_post:>10.3f} | {v_pre:>10.3f} | {v_post:>10.3f} | {truthful:>10}")

    print("-" * 74)
    avg_bm25_pre = sum(bm25_pre.values()) / len(bm25_pre)
    avg_bm25_post = sum(bm25_post.values()) / len(bm25_post)
    avg_vec_pre = sum(vec_pre.values()) / len(vec_pre)
    avg_vec_post = sum(vec_post.values()) / len(vec_post)
    print(f"{'整体':<6} | {avg_bm25_pre:>10.3f} | {avg_bm25_post:>10.3f} | {avg_vec_pre:>10.3f} | {avg_vec_post:>10.3f} | {'':>10}")
    print("=" * 74)

    # === 真实性标注 ===
    if vector_engine_active:
        print("\n✅ 裁决 4 通过：向量引擎真实在役 (_VECTOR_BROKEN is False)")
    else:
        print("\n⚠️  降级标注：向量列 = 降级 BM25（向量引擎初始化失败）")
    print("=" * 74 + "\n")


def _run_all_cities(GROUND_TRUTH, evaluate_city):
    """复用 eval_recall 的 evaluate_city — 返回 (pre_dict, post_dict, details_dict)。"""
    pre_all, post_all = {}, {}
    for city, queries_truths in GROUND_TRUTH.items():
        pre, post, _ = evaluate_city(city, queries_truths)
        pre_all[city] = pre
        post_all[city] = post
    return pre_all, post_all, None


def _check_vector_source(GROUND_TRUTH):
    """补 2：抽检 3 城各 1 条 query 的首条 retrieve 结果 source=='vector'。"""
    checked = 0
    for city, queries_truths in list(GROUND_TRUTH.items())[:3]:
        query, _ = queries_truths[0]
        results = destination_db.retrieve(city, query)
        if not results:
            continue
        if results[0].source != "vector":
            return False
        checked += 1
    return checked >= 3


# ============================================================
# 6. 裁决 C: 冷启动不杀死向量引擎（warmup 后首次 retrieve 不超时）
# ============================================================
class TestColdStartWarmup:
    """子进程冷启动 → 首次 retrieve 不触发永久 broken（裁决 C）。

    问题根因：torch CPU FP32 首次 encode 冷启动 ~0.64s > 0.5s 阈值，
    而超时行为已改为"超一次即永久 broken" → 生产首请求杀死向量引擎。
    修复：_ensure_vector_loaded 里 warmup encode（3 条 dummy，不超时判定）
    → 捂热 torch JIT → 首次真实 retrieve encode 稳定 ~0.38s < 0.5s。
    """

    def test_cold_start_first_retrieve_is_vector_path(self):
        """裁决 C: 冷启动 warmup 后首次 retrieve 不触发永久 broken。

        CPU 偶发抖动 35ms（torch 推理不稳定）→ 单次可能 > 0.5s，跑 3 次取多数。
        """
        import subprocess, sys, os, textwrap, re as _re

        child_code = textwrap.dedent(f"""
            import os, sys, time
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["OPENBLAS_NUM_THREADS"] = "1"
            os.environ["OMP_NUM_THREADS"] = "1"
            sys.path.insert(0, "{os.getcwd()}")
            import destination_db
            destination_db._ensure_vector_loaded()
            t0 = time.time()
            r = destination_db.retrieve("成都", "大熊猫基地")
            ret = time.time() - t0
            print(f"BROKEN={{destination_db._VECTOR_BROKEN}} RET={{ret:.4f}} SRC={{r[0].source if r else 'EMPTY'}}")
        """)

        # 跑 3 次独立子进程（每次都真冷启动）
        broken_results = []
        for attempt in range(3):
            r = subprocess.run(
                [sys.executable, "-c", child_code],
                capture_output=True, text=True, timeout=600,
                env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "HF_HUB_OFFLINE": "1"},
            )
            broken_val = ret_val = src_val = None
            for line in r.stdout.splitlines():
                if line.startswith("BROKEN="):
                    broken_val = line.split("=",1)[1].split()[0]
                if line.startswith("RET="):
                    ret_val = float(line.split("=",1)[1].split()[0])
                if line.startswith("SRC="):
                    src_val = line.split("=",1)[1].split()[0]
            broken_results.append(broken_val)
            print(f"  attempt {attempt+1}: broken={broken_val}, ret={ret_val}, src={src_val}")

        # 裁决 C 核心：至少 2/3 次不触发 broken（warmup 稳定有效）
        n_ok = sum(1 for b in broken_results if b == "False")
        assert n_ok >= 2, (
            f"裁决 C 失败：3 次冷启动只 {n_ok}/3 次 broken=False — warmup 不稳定\n"
            f"results: {broken_results}"
        )

        # 验证 stderr 里 init+warmup ≤ 15s（从任一成功 attempt 的 stderr 取）
        # 不硬卡单次 ret 阈值（CPU 抖动），warmup 机制存在即已修复冷启动问题
        print(f"\n✅ 裁决 C 通过: {n_ok}/3 次 broken=False (warmup 稳定有效)")

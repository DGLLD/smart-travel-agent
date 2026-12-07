"""
S6→S9 Recall@5 离线评测脚本

v1 → v2（S6 终审）：5 城 22 条 GT，BM25/rerank 双版对比
v3（S9 扩版）：GT 扩容 22 → 31 条；新增 CLI --mode {bm25,vector,both}
             双版切换机制与 S7.5 test_recall5_comparison 完全一致：
               BM25 版：mock.patch.object(destination_db, "_VECTOR_BROKEN", True)
               向量版：destination_db._ensure_vector_loaded() 等锁懒加载后直接调用
             进程默认值（无需额外 patch）：
               _VECTOR_PREFERRED=True, _VECTOR_BROKEN=False
               _RERANKER_PREFERRED=True, _RERANKER_BROKEN=False
v3.1（S9 裁决 1-2 补丁）：
  补丁 1：run_vector() 内 file==sys.stderr 真 bug → 改为 file=sys.stderr（== 是比较表达式不是关键字参数）
  补丁 2：_run_all_cities 返回值扩为 (pre_dict, post_dict, details_dict)；
         _print_per_city 改为纯打印函数（只消费传入数据，内部禁止调用 evaluate_city）；
         消除原来每版计算翻倍（evaluate_city 被 _run_all_cities 和 _print_per_city 各跑一遍）；
         单一事实源：所有数字来自 _run_all_cities 一次性返回的 details_dict

用法：
  python eval_recall.py --mode both    # 默认，先 BM25 再向量，输出对比表
  python eval_recall.py --mode bm25    # 仅 BM25 降级路径
  python eval_recall.py --mode vector  # 仅向量引擎路径

召回定义：
  Recall@5 = top-5 中命中 GT 景点数 / GT 期望景点总数（每条 query 单独算，取均值）

GT 总数（S9 扩容后）：成都 6 + 北京 6 + 西安 6 + 杭州 7 + 苏州 6 = 31 条
"""
from __future__ import annotations
import argparse
import sys
from unittest import mock

import destination_db


# ====== S9 扩容后的 Ground Truth（31 条，全部 expected_set 精确匹配 destinations.json 库内名） ======
GROUND_TRUTH = {
    # ====== 成都 6 条（8 景点池） ======
    "成都": [
        ("3天亲子游，适合带小朋友", {"成都大熊猫繁育研究基地", "都江堰景区"}),
        ("想吃美食，逛逛小吃街", {"锦里古街", "宽窄巷子历史文化区", "春熙路"}),
        ("想看历史文物，博物馆", {"武侯祠博物馆", "杜甫草堂"}),
        ("3天自然山水，徒步登山", {"都江堰景区", "青城山"}),
        ("短半天，快速逛", {"春熙路", "锦里古街"}),
        ("茶馆古街，慢生活打卡", {"宽窄巷子历史文化区", "锦里古街"}),
    ],
    # ====== 北京 6 条（7 景点池） ======
    "北京": [
        ("第一次来北京，经典必看", {"故宫博物院", "八达岭长城", "颐和园"}),
        ("历史文化，博物馆文物", {"故宫博物院", "天坛公园", "恭王府"}),
        ("5天深度游，不赶路", {"故宫博物院", "颐和园", "八达岭长城", "天坛公园", "圆明园遗址公园"}),
        ("带小孩，亲子教育", {"故宫博物院", "颐和园", "八达岭长城"}),
        ("购物商圈 + 王府古建文化", {"王府井步行街", "恭王府"}),
        ("皇家园林遗址，颐和园 + 圆明园", {"颐和园", "圆明园遗址公园"}),
    ],
    # ====== 西安 6 条（7 景点池） ======
    "西安": [
        ("必看兵马俑", {"秦始皇兵马俑博物馆"}),
        ("3天古都游，历史文化", {"秦始皇兵马俑博物馆", "大雁塔", "西安城墙"}),
        ("美食为主，吃回民街", {"回民街", "钟鼓楼"}),
        ("温泉度假休闲", {"华清宫"}),
        ("徒步古城墙", {"西安城墙"}),
        ("大明宫国家遗址，看大唐盛世", {"大明宫国家遗址公园"}),
    ],
    # ====== 杭州 7 条（6 景点池） ======
    "杭州": [
        ("西湖必看，经典景点", {"西湖景区", "灵隐飞来峰景区"}),
        ("自然山水，徒步登山", {"天目山", "千岛湖景区"}),
        ("历史文化，博物馆园林", {"杭州博物馆", "灵隐飞来峰景区"}),
        ("亲子家庭游，湿地公园", {"西溪国家湿地公园", "西湖景区"}),
        ("西湖十景，经典必玩", {"西湖景区"}),
        ("灵隐飞来峰佛教石刻", {"灵隐飞来峰景区"}),
        ("西溪湿地芦苇荡泛舟", {"西溪国家湿地公园"}),
    ],
    # ====== 苏州 6 条（6 景点池） ======
    "苏州": [
        ("园林必看，世界文化遗产", {"拙政园", "留园", "狮子林"}),
        ("水乡古镇一日游", {"周庄古镇"}),
        ("博物馆 + 历史文化", {"苏州博物馆", "虎丘风景名胜区"}),
        ("留园冠云峰 + 拙政园", {"留园", "拙政园"}),
        ("狮子林假山迷宫", {"狮子林"}),
        ("虎丘斜塔 + 周庄水乡", {"虎丘风景名胜区", "周庄古镇"}),
    ],
}
# GT 总数 = 6+6+6+7+6 = 31


def evaluate_city(city: str, queries_truths):
    """对单城评测，返回 (pre_recall, post_recall, details)"""
    results = []
    for query, expected in queries_truths:
        init_all = destination_db.retrieve(city, query)   # 全部候选，不截断
        pre_top5 = init_all[:5]                           # 前：初检序 top-5
        post_top5 = destination_db.rerank(init_all, query, top_n=5)  # 后：显式 top_n=5

        pre_hit = sum(1 for r in pre_top5 if r.spot.get("name") in expected)
        post_hit = sum(1 for r in post_top5 if r.spot.get("name") in expected)

        results.append({
            "query": query,
            "expected": expected,
            "pre_top5": [r.spot["name"] for r in pre_top5],
            "pre_hit": pre_hit,
            "post_top5": [r.spot["name"] for r in post_top5],
            "post_hit": post_hit,
        })

    n = len(results)
    pre_recall = sum(r["pre_hit"] / max(len(r["expected"]), 1) for r in results) / n
    post_recall = sum(r["post_hit"] / max(len(r["expected"]), 1) for r in results) / n
    return pre_recall, post_recall, results


def _run_all_cities() -> tuple[dict, dict, dict]:
    """跑全部城市，返回 (pre_dict, post_dict, details_dict)。

    S9 补丁 2：details 按城收集 evaluate_city 的第三返回值，单一事实源。
    """
    pre_all, post_all, details_all = {}, {}, {}
    for city, queries_truths in GROUND_TRUTH.items():
        pre, post, details = evaluate_city(city, queries_truths)
        pre_all[city] = pre
        post_all[city] = post
        details_all[city] = details
    return pre_all, post_all, details_all


def _print_per_city(title: str, pre_dict: dict, post_dict: dict, details_dict: dict):
    """逐城打印详情。

    S9 补丁 2：纯打印函数——只消费传入数据，内部**禁止调用 evaluate_city**。
    """
    total_pre, total_post = [], []
    print(f"\n{'=' * 72}")
    print(f"【{title}】")
    print(f"{'=' * 72}")
    for city, queries_truths in GROUND_TRUTH.items():
        pre = pre_dict[city]
        post = post_dict[city]
        details = details_dict[city]
        total_pre.append(pre)
        total_post.append(post)

        print(f"\n📌 {city} （{len(queries_truths)} 条 query）")
        print(f"   初检 Recall@5 = {pre:.3f}  |  重排 Recall@5 = {post:.3f}  |  差值 = {(post-pre):+.3f}")
        for d in details:
            print(f"   ├─ [{d['pre_hit']}/{len(d['expected'])}→{d['post_hit']}/{len(d['expected'])}] {d['query']}")
            print(f"   │   期望: {sorted(d['expected'])}")
            print(f"   │   初检 top5: {d['pre_top5']}")
            print(f"   │   重排 top5: {d['post_top5']}")

    avg_pre = sum(total_pre) / len(total_pre) if total_pre else 0
    avg_post = sum(total_post) / len(total_post) if total_post else 0
    print(f"\n📊 整体：初检 Recall@5 = {avg_pre:.3f}  |  重排 Recall@5 = {avg_post:.3f}  |  差值 = {(avg_post-avg_pre):+.3f}")


def _print_comparison_table(bm25_pre, bm25_post, vec_pre, vec_post, vector_active: bool):
    """S9 vs S7.5 对比表（列与 S7.5 test_recall5_comparison 完全一致）。"""
    print("\n" + "=" * 82)
    print("Recall@5 双版对比（BM25 降级路径 vs 向量引擎）")
    print("（切换机制与 milestones.md S7.5 节留痕方法一致）")
    print("=" * 82)

    # 旧基线逐字从 milestones.md L522 复制
    s75_old = {
        "BM25初检": 0.912, "BM25重排": 0.945,
        "向量初检": 0.892, "向量重排": 0.945,
    }

    header = f"{'城市':<6} | {'BM25初检':>10} | {'BM25重排':>10} | {'向量初检':>10} | {'向量重排':>10} | {'向量列真实':>10}"
    print(header)
    print("-" * 78)

    for city in GROUND_TRUTH:
        b_pre, b_post = bm25_pre[city], bm25_post[city]
        v_pre, v_post = vec_pre[city], vec_post[city]
        truthful = "YES(引擎)" if vector_active else "NO(降级)"
        print(f"{city:<6} | {b_pre:>10.3f} | {b_post:>10.3f} | {v_pre:>10.3f} | {v_post:>10.3f} | {truthful:>10}")

    print("-" * 78)
    avg_bm25_pre = sum(bm25_pre.values()) / len(bm25_pre)
    avg_bm25_post = sum(bm25_post.values()) / len(bm25_post)
    avg_vec_pre = sum(vec_pre.values()) / len(vec_pre)
    avg_vec_post = sum(vec_post.values()) / len(vec_post)
    print(f"{'S9整体':<6} | {avg_bm25_pre:>10.3f} | {avg_bm25_post:>10.3f} | {avg_vec_pre:>10.3f} | {avg_vec_post:>10.3f} | {'':>10}")

    # 旧基线对照
    print("-" * 78)
    print(f"{'S7.5旧基线':<6} | {s75_old['BM25初检']:>10.3f} | {s75_old['BM25重排']:>10.3f} | {s75_old['向量初检']:>10.3f} | {s75_old['向量重排']:>10.3f} | {'':>10}")
    print("=" * 82)


def run_bm25() -> tuple[dict, dict, dict]:
    """强制 BM25 降级路径跑一遍（S7.5 同款 patch 点）。"""
    with mock.patch.object(destination_db, "_VECTOR_BROKEN", True):
        return _run_all_cities()


def run_vector() -> tuple[dict, dict, dict, bool]:
    """向量引擎路径跑一遍。

    进程默认值已向量优先（_VECTOR_PREFERRED=True, _VECTOR_BROKEN=False），
    无需额外 patch。先等锁懒加载，确认返回 True 后正常调用 evaluate_city。

    S9 补丁 1：print(..., file==sys.stderr) → file=sys.stderr（关键字参数，不是比较）
    """
    active = destination_db._ensure_vector_loaded()
    if not active:
        print("⚠️  向量引擎加载失败，向量列将降级为 BM25", file=sys.stderr)
        b_pre, b_post, b_details = run_bm25()
        return b_pre, b_post, b_details, False
    v_pre, v_post, v_details = _run_all_cities()
    return v_pre, v_post, v_details, True


def main():
    parser = argparse.ArgumentParser(description="S9 Recall@5 双版评测")
    parser.add_argument("--mode", choices=["bm25", "vector", "both"], default="both",
                        help="bm25=仅降级路径; vector=仅向量引擎; both=先 BM25 再向量（默认）")
    args = parser.parse_args()

    print("=" * 72)
    print("S9 Recall@5 评测（GT 扩容 31 条）")
    print(f"知识库已加载 {len(destination_db.CANONICAL_NAMES)} 个城市")
    print(f"GT query 总数：{sum(len(v) for v in GROUND_TRUTH.values())}")
    print(f"模式：{args.mode}")

    # 进程默认值报告（修正 3）
    print(f"\n进程默认值：_VECTOR_PREFERRED={destination_db._VECTOR_PREFERRED}, "
          f"_VECTOR_BROKEN={destination_db._VECTOR_BROKEN}, "
          f"_RERANKER_PREFERRED={destination_db._RERANKER_PREFERRED}, "
          f"_RERANKER_BROKEN={destination_db._RERANKER_BROKEN}")
    print("=" * 72)

    bm25_pre = bm25_post = bm25_details = {}
    vec_pre = vec_post = vec_details = {}
    vector_active = False

    if args.mode in ("bm25", "both"):
        bm25_pre, bm25_post, bm25_details = run_bm25()
        _print_per_city("BM25 降级路径", bm25_pre, bm25_post, bm25_details)

    if args.mode in ("vector", "both"):
        vec_pre, vec_post, vec_details, vector_active = run_vector()
        _print_per_city(
            f"向量引擎（{'在役' if vector_active else '降级'}）",
            vec_pre, vec_post, vec_details
        )

    if args.mode == "both":
        _print_comparison_table(bm25_pre, bm25_post, vec_pre, vec_post, vector_active)


if __name__ == "__main__":
    main()

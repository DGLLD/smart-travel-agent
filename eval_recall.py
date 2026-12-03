"""
S6 Recall@5 离线评测脚本（v2 终审版）

用法：python eval_recall.py

评测范围：成都/北京/西安/杭州/苏州 共 5 城（每城 6-8 景点，共 34 景点，>5 满足 Recall@5 有意义）
理由：5 城 × 6-8 景点 = 34 总景点；每城 ≥6 保证 Recall@5 不会恒为 1.0；工期可控。

召回定义：
  Recall@5 = top-5 中命中 GT 景点数 / GT 期望景点总数（每条 query 单独算，取均值）

Rerank 前后对比：
  前 = BM25 初检直接取 top-5（retrieve 返回后立即 [:5]）
  后 = BM25 初检全部候选 → rerank 从全部候选重选 top-5

GT 总数：成都 5 + 北京 5 + 西安 5 + 杭州 4 + 苏州 3 = 22 条
"""
from __future__ import annotations
import destination_db


GROUND_TRUTH = {
    # ====== 成都 5 条（8 景点池） ======
    "成都": [
        ("3天亲子游，适合带小朋友", {"成都大熊猫繁育研究基地", "都江堰景区"}),
        ("想吃美食，逛逛小吃街", {"锦里古街", "宽窄巷子历史文化区", "春熙路"}),
        ("想看历史文物，博物馆", {"武侯祠博物馆", "杜甫草堂"}),
        ("3天自然山水，徒步登山", {"都江堰景区", "青城山"}),
        ("短半天，快速逛", {"春熙路", "锦里古街"}),
    ],
    # ====== 北京 5 条（7 景点池） ======
    "北京": [
        ("第一次来北京，经典必看", {"故宫博物院", "八达岭长城", "颐和园"}),
        ("历史文化，博物馆文物", {"故宫博物院", "天坛公园", "恭王府"}),
        ("5天深度游，不赶路", {"故宫博物院", "颐和园", "八达岭长城", "天坛公园", "圆明园遗址公园"}),
        ("带小孩，亲子教育", {"故宫博物院", "颐和园", "八达岭长城"}),
        ("购物商圈 + 胡同文化", {"王府井步行街", "恭王府"}),
    ],
    # ====== 西安 5 条（7 景点池） ======
    "西安": [
        ("必看兵马俑", {"秦始皇兵马俑博物馆"}),
        ("3天古都游，历史文化", {"秦始皇兵马俑博物馆", "大雁塔", "西安城墙"}),
        ("美食为主，吃回民街", {"回民街", "钟鼓楼"}),
        ("温泉度假休闲", {"华清宫"}),   # 终审微调：去掉钟鼓楼（与温泉意图不符）
        ("徒步古城墙", {"西安城墙"}),
    ],
    # ====== 杭州 4 条（6 景点池） ======
    "杭州": [
        ("西湖必看，经典景点", {"西湖景区", "灵隐飞来峰景区"}),
        ("自然山水，徒步登山", {"天目山", "千岛湖景区"}),
        ("历史文化，博物馆园林", {"杭州博物馆", "灵隐飞来峰景区"}),
        ("亲子家庭游，湿地公园", {"西溪国家湿地公园", "西湖景区"}),
    ],
    # ====== 苏州 3 条（6 景点池） ======
    "苏州": [
        ("园林必看，世界文化遗产", {"拙政园", "留园", "狮子林"}),
        ("水乡古镇一日游", {"周庄古镇"}),
        ("博物馆 + 历史文化", {"苏州博物馆", "虎丘风景名胜区"}),
    ],
}
# GT 总数 = 5+5+5+4+3 = 22


def evaluate_city(city: str, queries_truths):
    """对单城评测，返回 (pre_recall, post_recall, details)"""
    results = []
    for query, expected in queries_truths:
        init_all = destination_db.retrieve(city, query)   # 全部候选，不截断
        pre_top5 = init_all[:5]                           # 前：BM25 初检序 top-5
        post_top5 = destination_db.rerank(init_all, query, top_n=5)  # 后：显式 top_n=5，维持 Recall@5 评测口径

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


def main():
    print("=" * 72)
    print("S6 Recall@5 离线评测（终审版 v2）")
    print(f"知识库已加载 {len(destination_db.CANONICAL_NAMES)} 个城市")
    print(f"GT query 总数：{sum(len(v) for v in GROUND_TRUTH.values())}")
    print("=" * 72)

    total_pre, total_post = [], []
    for city, queries_truths in GROUND_TRUTH.items():
        pre, post, details = evaluate_city(city, queries_truths)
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
    print("\n" + "=" * 72)
    print(f"📊 整体：初检 Recall@5 = {avg_pre:.3f}  |  重排 Recall@5 = {avg_post:.3f}  |  差值 = {(avg_post-avg_pre):+.3f}")
    print("=" * 72)


if __name__ == "__main__":
    main()

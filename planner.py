"""
舟游 · S4 状态机编排 —— LangGraph StateGraph 实现

五节点：init / scan / rank / pick_day / compose
两条条件边：
  route_after_init     → ask/clarify（days 越界）或 scan
  route_after_pick_day → compose / retry（回退 scan）/ no_solution / error

修正落实（按人工 6 点修正要求）：
  修正 1：ask 在 init 之后立即路由，days=9 不走 scan/rank/pick_day
  修正 2：sse_events 用 Annotated[list, operator.add] reducer 累积
  修正 3：no_solution 由 pick_day retry_count>=3 分支 append
  修正 4：scan 节点 try/except 全链失败 → error/technical_failure
  修正 5：HTTP 400 在 app.py 层，不进 SSE 事件表
  修正 6：前端 ask 后 es.close()，用户改参数重提（见 index.html）

⚠️ 禁止改动 validator.py / test_validator.py / llm_gateway.py（§2 铁律）
"""
from __future__ import annotations

import datetime
import json
import operator
from typing import Any, Annotated, Optional, TypedDict

from langgraph.graph import StateGraph, START, END

import destination_db  # S6：在库校验 + RAG 知识库加载层
import llm_gateway
from validator import (
    SpotVisit,
    DailyPlan,
    check_budget,
    validate_itinerary,
)


# ============================================================
# State 定义 —— TypedDict + Annotated reducer
# ============================================================
class State(TypedDict, total=False):
    """LangGraph 全局状态。
    
    sse_events 用 Annotated[list, operator.add] reducer —— 节点返回
    sse_events: [new_events] → LangGraph 自动做 list 追加（覆盖默认
    的整列表覆盖行为）。这是 LangGraph 标准多步累积模式。
    """
    params: dict                          # 5 个请求参数 dict
    itinerary: Optional[dict]             # llm_gateway.call() 返回
    daily_plans: Optional[list]           # dict→DailyPlan 转换结果
    validation_result: Optional[Any]      # validator.ValidationResult 对象
    retry_count: int                      # 已回退次数
    errors: list                          # 最近一次校验失败原因累积
    sse_events: Annotated[list, operator.add]  # reducer：list 追加而非覆盖
    ask: Optional[str]                    # ask/clarify 消息（None 表示不追问）
    error_msg: Optional[str]              # error 消息（技术故障）
    path: Optional[str]                   # 中间路由标记
    # S7 新增：导览词（供 node_guide 输出 + 调试）
    guide_cn: Optional[str]
    guide_en: Optional[str]


# ============================================================
# dict → DailyPlan 转换层（S7：用库内真实数据替换 Mock 硬编码）
# ============================================================
# llm_gateway.call() 返回的 itinerary dict 不含 start_min —— 固定窗口排布不变。
# S7 改动：ticket/duration_h/lat/lng 通过 match_spot_by_name 三层匹配拿库内真实值。
_MOCK_HOTEL_PRICE = 400       # 单晚房价（元）—— 无库覆盖，保留 Mock
_MOCK_INTERCITY = 600         # 单人往返城际票（元）—— 无库覆盖，保留 Mock


def _itinerary_to_daily_plans(itinerary: dict) -> list[DailyPlan]:
    """把 llm_gateway 返回的 dict 转成 validator 需要的 DailyPlan 列表。

    S7：优先用库内真实数据（ticket / duration_h / lat / lng），失配时
    退用 LLM 输出字段。坐标不再硬编码——规则 C 能用真实几何距离判定。
    """
    destination_name = itinerary.get("destination", "")
    city_dict = destination_db.get_city(destination_name)
    city_spots = city_dict["spots"] if city_dict else []

    daily_plans = []
    for i, day_data in enumerate(itinerary.get("days", [])):
        day_num = day_data.get("day", i + 1)
        spots = []
        cur_min = 540  # 09:00 起排

        for spot_data in day_data.get("spots", []):
            llm_name = spot_data.get("name", "未知景点")
            llm_ticket = spot_data.get("ticket", 0)
            llm_duration_h = spot_data.get("duration_h", 2)

            # S7：优先用库内真实数据
            matched = destination_db.match_spot_by_name(llm_name, city_spots)
            if matched:
                name = matched["name"]
                ticket = matched.get("ticket", llm_ticket)
                duration_h = matched.get("duration_h", llm_duration_h)
                lat = matched.get("lat", None)
                lng = matched.get("lng", None)
            else:
                # 失配 → 退用 LLM 输出字段
                name = llm_name
                ticket = llm_ticket
                duration_h = llm_duration_h
                lat = None
                lng = None

            duration_min = duration_h * 60
            spots.append(SpotVisit(
                name=name,
                ticket=ticket,
                duration_min=duration_min,
                start_min=cur_min,
                lat=lat,
                lng=lng,
            ))
            cur_min += duration_min + 30  # 游览时长 + 30min buffer

        daily_plans.append(DailyPlan(
            day=day_num,
            spots=spots,
            hotel_price_per_night=_MOCK_HOTEL_PRICE,
            intercity_ticket_per_person=_MOCK_INTERCITY if i == 0 else 0,
            is_travel_day=(i == 0 or i == len(itinerary["days"]) - 1),
        ))

    return daily_plans


# ============================================================
# S8：行程日期归一化（方案①，planner 层单点收敛）
# ============================================================
def _normalize_dates(itinerary: dict, start_date: datetime.date) -> dict:
    """覆写 itinerary.days[*].date 为以 start_date 起算的连续日期。

    S8 v1.4.4 铁律（§6 S8 验收④ / §X 语义约束 1）：行程日期以请求当日为起点排
    days 天——Mock 链路 MockClient._build_itinerary 硬编码日期（L136 跳天偶数序列
    2026-12-02/04/06/08/10）和真实 LLM 链路自由生成日期（S5 2025-04-10、S7.6 2025-06-01）
    都在 planner 层这里统一收敛成 [start_date, start_date+1, ..., start_date+days-1]。

    为什么在 planner 层而非 LLM prompt / MockClient：
      1. 单一可信归一化层——双链路同一个地方收敛，避免双路改漏
      2. node_guide 是所有链路（成功链 + 回退链 + 降级链）的必经终态入口
      3. 不碰 prompt / 不碰 Mock 客户端，S2/S5/S7 降级链零侵入

    修 3：monkeypatch 打点必须在 planner 模块命名空间（引用处打点），
          不是全局改 datetime。测试里 monkeypatch.setattr("planner.datetime.date", ...)。
    """
    days_list = itinerary.get("days", [])
    for i, dp in enumerate(days_list):
        new_date = (start_date + datetime.timedelta(days=i)).isoformat()
        dp["date"] = new_date
    return itinerary


# ============================================================
# 节点（纯函数：输入 State → 返回 update dict）
# ============================================================
def node_init(state: State) -> dict:
    """N1 init：三层层级校验 —— S6 在库校验 → S4 days 越界 → 正常 init。

    S6 新增：destination 不在库 → 直接发 no_solution + path=no_solution 终止。
    触发顺序（§0 v2 方案决策 2）：
      参数格式 400 → 在库校验 no_solution → days 越界 ask → 正常主管线
    在库校验优先于 days 越界 —— 业务无解优先级 > 参数可修正。
    """
    params = state.get("params", {})
    days = params.get("days", 0)
    destination = params.get("destination", "")

    events = []
    ask = None
    path: Optional[str] = None

    # ====== S6 新增：在库校验（插在 days 越界之前） ======
    if not destination_db.is_known(destination):
        canonical = destination_db.known_cities()
        suggestions = "、".join(canonical) if canonical else "暂无可用城市"
        events.append({
            "status": "result",
            "key": "no_solution",
            "msg": (
                f"暂无法为「{destination}」生成行程——当前知识库仅支持：{suggestions}。"
                f"请在上述城市中选择，或后续等待城市扩展。"
            ),
        })
        return {
            "retry_count": 0,
            "errors": [],
            "ask": None,
            "error_msg": None,
            "path": "no_solution",
            "sse_events": events,
        }

    # ====== 原有 days 越界逻辑（零改动，仅位置后移） ======
    if not (1 <= days <= 7):
        ask = f"天数 {days} 超出有效范围 1-7，请重新指定"
        events.append({
            "status": "ask",
            "key": "clarify",
            "msg": ask,
        })
    else:
        events.append({
            "status": "processing",
            "key": "init",
            "msg": "正在初始化规划环境...",
        })

    return {
        "retry_count": 0,
        "errors": [],
        "ask": ask,
        "error_msg": None,
        "path": path,
        "sse_events": events,
    }


def _build_spot_pool_text(destination: str, query: str) -> str:
    """S7 scan 接库：retrieve + rerank(top_n=12) → LLM prompt 可读文本。

    政策：rerank 返回全部候选（每城 6-8 景点），取 top_n=12 覆盖 5 天行程
    所需 10-15 景点。禁止先截断再重排（S6 坑 1 规律）。
    """
    try:
        candidates = destination_db.retrieve(destination, query)
        if not candidates:
            return ""   # 检索空 → 让 LLM 自由发挥（会被 rank 验证兜住）
        reranked = destination_db.rerank(candidates, query, top_n=12)
        lines = []
        for r in reranked:
            s = r.spot
            intro = (s.get("intro_cn") or "")[:60]
            lines.append(
                f"[{s.get('category','')}] {s.get('name','')} | "
                f"门票¥{s.get('ticket',0)} | {s.get('duration_h',2)}h | {intro}"
            )
        return "\n".join(lines)
    except Exception:
        return ""   # 接库失败 → 不让 scan 崩，让 LLM 自由发挥


def node_scan(state: State) -> dict:
    """N2 scan：调 llm_gateway.call(tier=strong, extra_context=spot_pool_text)。

    S7 改动：
      - tier="fast" → "strong"（行程生成 JSON 强约束，STRONG 档能力更稳）
      - scan 接库：retrieve + rerank(top_n=12) 拼真实景点池进 prompt
      - prompt 硬约束"只允许从池内选点，禁止池外补充"

    修正 4：try/except 包全链失败 → error/technical_failure 通道。
    """
    params = state.get("params", {})
    try:
        # ====== S7 scan 接库：真实景点池 + S8 preference 拼 query ======
        query_parts = [
            f"{params['origin']}→{params['destination']}",
            f"{params['days']}天",
            f"{params['people']}人",
        ]
        pref = params.get("preference", "").strip()
        if pref:
            query_parts.append(f"偏好：{pref}")
        query = " ".join(query_parts)
        spot_pool_text = _build_spot_pool_text(params["destination"], query)

        itinerary = llm_gateway.call(
            "strong",                          # S7：fast → strong（修订 1 发现的遗留 bug）
            params["origin"],
            params["destination"],
            params["days"],
            params["people"],
            params["total_budget"],
            extra_context=spot_pool_text,      # S7：真实景点池透传到 prompt
        )
        events = [{
            "status": "processing",
            "key": "scan",
            "msg": "扫描目的地信息中...",
        }]
        return {"itinerary": itinerary, "error_msg": None, "sse_events": events}
    except Exception as e:
        # 全链真失败（正常不应触发 —— llm_gateway 有硬编码兜底）
        return {
            "itinerary": None,
            "error_msg": f"技术故障：LLM 调用链路失败 —— {e}",
            "path": "error",
            "sse_events": [{
                "status": "error",
                "key": "technical_failure",
                "msg": f"LLM 调用链路全部失败，无法生成行程（{e}）",
            }],
        }


def node_rank(state: State) -> dict:
    """N3 rank：dict→DailyPlan 转换 + validate_itinerary 校验"""
    itinerary = state.get("itinerary")
    if itinerary is None:
        return {
            "daily_plans": [],
            "validation_result": None,
            "path": "error",
            "sse_events": [{
                "status": "error",
                "key": "technical_failure",
                "msg": "行程数据缺失，校验无法执行",
            }],
        }
    
    params = state.get("params", {})
    daily_plans = _itinerary_to_daily_plans(itinerary)
    validation_result = validate_itinerary(
        params["people"], params["days"], params["total_budget"], daily_plans
    )
    
    events = [{
        "status": "processing",
        "key": "rank",
        "msg": "评估路线可行性...",
    }]
    return {
        "daily_plans": daily_plans,
        "validation_result": validation_result,
        "path": None,
        "sse_events": events,
    }


def node_pick_day(state: State) -> dict:
    """N4 pick_day：校验分支处理。
    
    修正 3：retry_count>=3 分支由本节点 append result/no_solution 事件。
    """
    vr = state.get("validation_result")
    params = state.get("params", {})
    retry_count = state.get("retry_count", 0)
    prev_errors = state.get("errors", [])
    
    # error 保护
    if state.get("error_msg"):
        return {"path": "error", "sse_events": []}
    
    # 校验通过 → 直接去 compose
    if vr is None or vr.passed:
        return {"path": "compose", "sse_events": []}
    
    # === 校验失败 ===
    new_retry = retry_count + 1
    error_detail = "; ".join(vr.errors) if vr.errors else "校验未通过"
    all_errors = prev_errors + [error_detail]
    
    events = [{
        "status": "processing",
        "key": "pick_day",
        "msg": f"第 {new_retry} 次回退：{error_detail[:80]}",
    }]
    
    if new_retry >= 3:
        # 修正 3：3 次回退后 → 本节点 append no_solution
        events.append({
            "status": "result",
            "key": "no_solution",
            "msg": f"已尝试 3 次仍无法满足约束（最近失败：{error_detail[:60]}）。"
                   f"请调整预算（当前 ¥{params['total_budget']}）或天数/人数后重试。",
        })
        return {
            "retry_count": new_retry,
            "errors": all_errors,
            "path": "no_solution",
            "sse_events": events,
        }
    
    # 继续回退
    return {
        "retry_count": new_retry,
        "errors": all_errors,
        "path": "retry",
        "sse_events": events,
    }


def node_compose(state: State) -> dict:
    """N5 compose（S7 拆分）：只发 processing/compose。

    S7：done 帧职责移到 node_guide —— compose 只发整合中提示，
    让 guide 节点统一承担"导览 → done"的终态收口职责，确保帧序铁律
    compose processing → guide_cn → guide_en → done result 严格遵守。
    """
    return {
        "path": "guide",  # S7：后续条件边从 guide 进入
        "sse_events": [
            {"status": "processing", "key": "compose", "msg": "整合最终行程中..."},
        ],
    }


def node_guide(state: State) -> dict:
    """N6 guide（S7 新增）：导览撰稿 + 终态收口（修订 1 终态锁）。

    修订 1：终态锁保证 done 帧无条件发出。结构：
      try → call_guide 成功 → cn/guide_en 正常文本
      except → 降级样例文本（不阻塞 done）
      两条分支最后统一 emit guide_cn → guide_en → done

    SSE 帧序：compose processing（上节点发）→ guide_cn → guide_en → done result
    """
    params = state.get("params", {})
    itinerary = state.get("itinerary")
    validation_result = state.get("validation_result")
    daily_plans = state.get("daily_plans", [])

    # 修订 1 可选加固：对 itinerary=None 加防御（正常链路不会发生）
    if itinerary is None:
        itinerary = {"destination": params.get("destination", ""), "days": []}

    # === S8 任务 ②：行程日期归一化（方案①，planner 层单点收敛）===
    # 在 estimated 注入之前统一覆写——让 done 帧日期天然是请求当日起算
    _normalize_dates(itinerary, datetime.date.today())

    # === S7.6 任务 ①：estimated 唯一来源（validator.check_budget §3.3 口径累加值）===
    # spec §3.3 末行：done 帧 estimated 必须等于校验引擎累加值，LLM 自算值不作为依据
    # 优先从 validation_result.rule_a（rank 节点写的 dict）取 grand_total；
    # 若 rule_a 缺失（理论不该：成功链一定经过 rank → pick_day → compose → guide），
    # 从 daily_plans 用 check_budget 重算一次兜底。
    engine_grand_total = None
    if validation_result and validation_result.rule_a:
        engine_grand_total = validation_result.rule_a.get("grand_total")
    if engine_grand_total is None and daily_plans:
        engine_grand_total = check_budget(
            params["people"], params["days"], params["total_budget"], daily_plans
        )["grand_total"]

    if engine_grand_total is not None:
        bs = itinerary.setdefault("budget_summary", {})
        bs["estimated"] = engine_grand_total
    # ============================================================================

    # 成功链 / 降级链 二选一（但都走到同一个终态 append）
    try:
        result = llm_gateway.call_guide(
            "fast", itinerary, params.get("destination", "")
        )
        cn_text = result.get("guide_cn", "")
        en_text = result.get("guide_en", "")
    except Exception:
        # 降级样例文本——不阻塞 done（符合修订 1 的终态锁）
        dest = params.get("destination", "目的地")
        cn_text = f"导览词生成暂不可用，请稍后刷新重试。（{dest}行程已就绪）"
        en_text = f"Guide text generation unavailable. ({dest} itinerary ready.)"

    # 修订 1 核心：done 帧无条件发出，位置固定在 guide_cn/guide_en 之后
    events = [
        {"status": "streaming", "key": "guide_cn", "msg": cn_text},
        {"status": "streaming", "key": "guide_en", "msg": en_text},
        {"status": "result", "key": "done", "msg": itinerary},
    ]
    return {
        "guide_cn": cn_text,
        "guide_en": en_text,
        "path": "end",
        "sse_events": events,
    }


# ============================================================
# 条件边 router（纯函数：输入 State → 节点名 或 END）
# ============================================================
def route_after_init(state: State) -> str:
    """init 之后四选一路由。
    
    触发顺序（S6 决策 2）：no_solution → ask → error → scan。
    no_solution 优先：destination 不在库（业务无解）> days 越界（参数可修正）。
    """
    if state.get("path") == "no_solution":    # S6 新增：在库校验失败 → END
        return "no_solution"
    if state.get("ask"):
        return "ask"   # LangGraph 会映射到 END（事件已由 init 节点写入 sse_events）
    if state.get("error_msg"):
        return "error"
    return "scan"


def route_after_scan(state: State) -> str:
    """scan 之后：error → END；否则 → rank"""
    if state.get("error_msg"):
        return "error"
    return "rank"


def route_after_pick_day(state: State) -> str:
    """pick_day 之后：四选一"""
    if state.get("error_msg"):
        return "error"
    path = state.get("path")
    if path == "compose":
        return "compose"
    if path == "retry":
        return "retry"
    if path == "no_solution":
        return "no_solution"
    return "compose"  # 默认 fallback


# ============================================================
# 图构建 + run() 对外入口
# ============================================================
def _build_graph():
    """构建 LangGraph StateGraph。

    设计图（S7 六节点，新增 guide）：
        START ──► init ──┬─ [ask] ──► END
                         ├─ [error] ─► END
                         └─ [scan] ─► scan ──┬─ [error] ─► END
                                            └─ [rank] ──► rank ──► pick_day
                                                                   │
                                      ┌─────────────────────────────┼───────────────────┐
                                      ▼ [compose]       ▼ [retry]        ▼ [no_solution/error]
                                   compose             scan（回退）           END
                                      │
                                      ▼
                                    guide ──► END
                                      ↑
                           guide 发 guide_cn → guide_en → done
    """
    sg = StateGraph(State)

    # 六个节点（S7 新增 guide）
    sg.add_node("init", node_init)
    sg.add_node("scan", node_scan)
    sg.add_node("rank", node_rank)
    sg.add_node("pick_day", node_pick_day)
    sg.add_node("compose", node_compose)
    sg.add_node("guide", node_guide)    # S7 新增

    # 起点
    sg.add_edge(START, "init")

    # init 后条件边（S6 新增 no_solution 分支 → END；原 ask/error/scan 不变）
    sg.add_conditional_edges("init", route_after_init, {
        "no_solution": END,   # S6：在库校验失败（业务无解）
        "ask": END,
        "error": END,
        "scan": "scan",
    })

    # scan 后条件边（修正 4：全链 error → END）
    sg.add_conditional_edges("scan", route_after_scan, {
        "error": END,
        "rank": "rank",
    })

    # rank → pick_day（无条件直连）
    sg.add_edge("rank", "pick_day")

    # pick_day 后条件边（修正 3：no_solution 分支 → END）
    sg.add_conditional_edges("pick_day", route_after_pick_day, {
        "compose": "compose",
        "retry": "scan",            # 回退到 scan：重调 llm_gateway.call()
        "no_solution": END,
        "error": END,
    })

    # S7：compose → guide（不再到 END），guide → END
    sg.add_edge("compose", "guide")
    sg.add_edge("guide", END)

    return sg.compile()


def _format_sse(evt: dict) -> str:
    """把 SSE 事件 dict 转成 'data: <json>\\n\\n' 帧"""
    frame = json.dumps(evt, ensure_ascii=False)
    return f"data: {frame}\n\n"


def run(params: dict):
    """
    对外入口：迭代器，yield SSE 帧字符串。
    
    用法（app.py）：
        for frame in planner.run(params):
            yield frame
    
    采用 graph.stream()（而非 invoke）—— 每步 yield state snapshot，
    编排层逐层取 sse_events 逐条 emit，前端进度递增可见。
    """
    graph = _build_graph()
    
    initial_state: State = {
        "params": params,
        "retry_count": 0,
        "sse_events": [],
    }
    
    # stream 模式：每步 yield {node_name: updated_state}
    for step in graph.stream(initial_state):
        for node_name, state_update in step.items():
            events = state_update.get("sse_events", [])
            for evt in events:
                yield _format_sse(evt)

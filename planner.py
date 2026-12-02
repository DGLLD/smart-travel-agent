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

import json
import operator
from typing import Any, Annotated, Optional, TypedDict

from langgraph.graph import StateGraph, START, END

import destination_db  # S6：在库校验 + RAG 知识库加载层
import llm_gateway
from validator import (
    SpotVisit,
    DailyPlan,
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


# ============================================================
# dict → DailyPlan 转换层（S4 Mock 级填充）
# ============================================================
# llm_gateway.call() 返回的 itinerary dict 不含 start_min / 坐标 /
# 住宿价格 / 城际票价 —— S4 用固定 Mock 默认值让 validator 三规则能跑
_MOCK_HOTEL_PRICE = 400       # 单晚房价（元）
_MOCK_INTERCITY = 600         # 单人往返城际票（元）
_MOCK_SPOT_LAT = 30.6586      # 宽窄巷子（默认填充，规则 C 能通过）
_MOCK_SPOT_LNG = 104.0648


def _itinerary_to_daily_plans(itinerary: dict) -> list[DailyPlan]:
    """把 llm_gateway 返回的 dict 转成 validator 需要的 DailyPlan 列表。
    
    固定窗口排布：每个景点 start_min = 上一个结束 + 30min buffer，
    从 09:00 (540) 起排。所有景点填充固定坐标 → 规则 C 通过，
    预算由规则 A 真实判定（§3.4 预算是 S4 验收核心）。
    """
    daily_plans = []
    for i, day_data in enumerate(itinerary.get("days", [])):
        day_num = day_data.get("day", i + 1)
        spots = []
        cur_min = 540  # 09:00 起排
        
        for spot_data in day_data.get("spots", []):
            duration_h = spot_data.get("duration_h", 2)
            duration_min = duration_h * 60
            spots.append(SpotVisit(
                name=spot_data.get("name", "未知景点"),
                ticket=spot_data.get("ticket", 0),
                duration_min=duration_min,
                start_min=cur_min,
                lat=_MOCK_SPOT_LAT,
                lng=_MOCK_SPOT_LNG,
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


def node_scan(state: State) -> dict:
    """N2 scan：调 llm_gateway.call()。
    
    修正 4：try/except 包全链失败 → error/technical_failure 通道。
    llm_gateway.call() 按 §4 契约应永不抛异常；但全链（含硬编码兜底）
    真失败时 → 发 error 事件，与业务无解（no_solution）严格分叉。
    """
    params = state.get("params", {})
    try:
        itinerary = llm_gateway.call(
            "fast",
            params["origin"],
            params["destination"],
            params["days"],
            params["people"],
            params["total_budget"],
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
    """N5 compose：发 processing/compose + result/done"""
    itinerary = state.get("itinerary")
    events = [
        {"status": "processing", "key": "compose", "msg": "整合最终行程中..."},
        {"status": "result", "key": "done", "msg": itinerary},
    ]
    return {"path": "end", "sse_events": events}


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
    
    设计图：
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
                                     END
    """
    sg = StateGraph(State)
    
    # 五个节点
    sg.add_node("init", node_init)
    sg.add_node("scan", node_scan)
    sg.add_node("rank", node_rank)
    sg.add_node("pick_day", node_pick_day)
    sg.add_node("compose", node_compose)
    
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
    
    # compose → END
    sg.add_edge("compose", END)
    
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

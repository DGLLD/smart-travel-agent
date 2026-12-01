"""
舟游 · 校验引擎（S3 产出）

职责：
1. 纯 Python，零 LLM 依赖 —— 不 import llm_gateway，不调用任何模型
2. 三规则校验：A 预算 / B 时间碰撞 / C 路线可行性
3. 输出结构化结果（dict），可机读、可断言

⚠️ §3.3 末注：
"此口径为 v1.0，修改必须更新本节并同步单测用例，禁止代码与本节不一致。"
下方 §3.3 口径常量必须与 spec 数字逐一对应，改动同步改 spec。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ============================================================
# §3.3 口径常量 —— 与 spec 原文逐字对齐
# ============================================================
DAILY_LOCAL_TRANSPORT = 50       # §3.3 市内交通：50 元/天/团
DAILY_FOOD_PER_PERSON = 100      # §3.3 餐饮：100 元/人/天
COMMUTE_BUFFER_MIN = 30          # §3.4 景点间通行估算 30min
WINDOW_START_MIN = 540           # §3.4 每日窗口 09:00 = 9*60
WINDOW_END_MIN = 1260            # §3.4 每日窗口 21:00 = 21*60
WINDOW_DURATION_MIN = WINDOW_END_MIN - WINDOW_START_MIN  # 720 min
# 规则 C 换算系数（人工拍板采纳）：1 km = 3 min 通行时间
RULE_C_DISTANCE_FACTOR = 3.0     # 理由见 S3 方案 §四
RULE_C_THRESHOLD_MIN = WINDOW_DURATION_MIN / 3  # 240 min


# ============================================================
# 数据结构
# ============================================================
@dataclass
class SpotVisit:
    """单景点访问计划"""
    name: str
    ticket: int                              # 门票单价（元/人）
    duration_min: int                        # 游览时长（分钟）
    start_min: Optional[int] = None          # 开始时间（分钟偏移，09:00=540）
    lat: Optional[float] = None               # 纬度（规则 C）
    lng: Optional[float] = None               # 经度（规则 C）


@dataclass
class DailyPlan:
    """单日行程"""
    day: int
    spots: List[SpotVisit]
    hotel_price_per_night: int = 0            # 单晚房价（元）
    intercity_ticket_per_person: int = 0      # 单人往返城际票价（元），只计一次往返
    is_travel_day: bool = False


@dataclass
class ValidationResult:
    """三规则串联的结构化结果"""
    passed: bool                                      # 整体是否通过
    rule_a: Optional[Dict[str, Any]] = None           # 规则 A 明细
    rule_b: Optional[Dict[str, Any]] = None           # 规则 B 明细
    rule_c: Optional[Dict[str, Any]] = None           # 规则 C 明细
    failed_rules: List[str] = field(default_factory=list)  # 失败规则列表
    errors: List[str] = field(default_factory=list)        # 人类可读错误


# ============================================================
# 规则 A · 预算校验（§3.3 + §3.4）
# ============================================================
def check_budget(
    people: int,
    days: int,
    total_budget: int,
    daily_plans: List[DailyPlan],
) -> Dict[str, Any]:
    """
    按 §3.3 口径累加，输出各项明细。
    返回 dict 含 passed / 各分项金额 / total / budget。
    """
    # 门票：所有景点 ticket × people
    total_ticket_per_person = sum(
        spot.ticket for dp in daily_plans for spot in dp.spots
    )
    ticket_total = total_ticket_per_person * people

    # 城际交通：只计一次往返 —— 取各日 intercity 的最大值（多日填值都只算一次）
    intercity_unit = max(
        (dp.intercity_ticket_per_person for dp in daily_plans), default=0
    )
    intercity_total = intercity_unit * people

    # 住宿：ceil(people/2) 间 × 单晚房价 × (days - 1) 晚（末日晚不宿）
    if days > 1:
        # 取各日 hotel_price 的最大值（通常是同一酒店；若不同日不同价，取最贵的覆盖）
        hotel_price = max(
            (dp.hotel_price_per_night for dp in daily_plans if dp.hotel_price_per_night > 0),
            default=0,
        )
        rooms = math.ceil(people / 2)
        nights = days - 1
        hotel_total = rooms * hotel_price * nights
    else:
        hotel_total = 0

    # 市内交通：DAILY_LOCAL_TRANSPORT × days（不按人头）
    local_transport_total = DAILY_LOCAL_TRANSPORT * days

    # 餐饮：DAILY_FOOD_PER_PERSON × people × days
    food_total = DAILY_FOOD_PER_PERSON * people * days

    grand_total = ticket_total + intercity_total + hotel_total + local_transport_total + food_total

    passed = grand_total <= total_budget

    detail = {
        "passed": passed,
        "ticket": ticket_total,
        "ticket_per_person": total_ticket_per_person,
        "intercity": intercity_total,
        "intercity_per_person": intercity_unit,
        "hotel": hotel_total,
        "local_transport": local_transport_total,
        "food": food_total,
        "grand_total": grand_total,
        "budget": total_budget,
        "people": people,
        "days": days,
    }
    return detail


# ============================================================
# 规则 B · 时间碰撞（§3.4 —— 修正后判定）
# ============================================================
def check_time_conflict(
    daily_plans: List[DailyPlan],
) -> Dict[str, Any]:
    """
    同一时段（含景点推荐游览时长 + 景点间通行估算 30min）不得重叠；
    每日窗口 09:00–21:00。

    修正后碰撞判定（去除 AND start_j > start_i 条款）：
      对每日景点按 start_min 升序排序后，所有两两组合 (i, j) 且 start_i ≤ start_j：
        碰撞 = (start_j − COMMUTE_BUFFER_MIN) < (start_i + duration_i)
    """
    conflicts: List[Dict[str, Any]] = []
    window_violations: List[Dict[str, Any]] = []

    for dp in daily_plans:
        # 按 start_min 升序排列（None 放末尾）
        def _sort_key(s):
            return s.start_min if s.start_min is not None else WINDOW_END_MIN + 1000

        sorted_spots = sorted(dp.spots, key=_sort_key)

        # 边界检查：所有景点必须在 [WINDOW_START_MIN, WINDOW_END_MIN] 内
        for spot in sorted_spots:
            if spot.start_min is None:
                continue
            end_min = spot.start_min + spot.duration_min
            if spot.start_min < WINDOW_START_MIN:
                window_violations.append({
                    "day": dp.day,
                    "spot": spot.name,
                    "reason": f"start_min={spot.start_min} < window_start={WINDOW_START_MIN}",
                })
            if end_min > WINDOW_END_MIN:
                window_violations.append({
                    "day": dp.day,
                    "spot": spot.name,
                    "reason": f"end_min={end_min} > window_end={WINDOW_END_MIN}",
                })

        # 两两碰撞检测（按 start_min 排序后，i 早于等于 j）
        n = len(sorted_spots)
        for i in range(n):
            si = sorted_spots[i]
            if si.start_min is None:
                continue
            end_i = si.start_min + si.duration_min
            for j in range(i + 1, n):
                sj = sorted_spots[j]
                if sj.start_min is None:
                    continue
                # 修正后判定（只看 start_j - 30 < end_i，去除 AND start_j > start_i）
                effective_start_j = sj.start_min - COMMUTE_BUFFER_MIN
                if effective_start_j < end_i:
                    overlap_min = min(end_i, sj.start_min + sj.duration_min) - max(
                        si.start_min, effective_start_j
                    )
                    conflicts.append({
                        "day": dp.day,
                        "spot_a": si.name,
                        "spot_b": sj.name,
                        "overlap_min": overlap_min,
                        "reason": f"{sj.name} 有效开始={effective_start_j} < {si.name} 结束={end_i}",
                    })

    passed = len(conflicts) == 0 and len(window_violations) == 0
    return {
        "passed": passed,
        "conflicts": conflicts,
        "window_violations": window_violations,
    }


# ============================================================
# 规则 C · 路线可行性（§3.4）
# ============================================================
def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Haversine 公式计算两点间直线距离（km）"""
    R = 6371.0  # 地球半径 km
    rlat1, rlat2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(rlat1) * math.cos(rlat2) * math.sin(dlng / 2) ** 2
    )
    c = 2 * math.asin(math.sqrt(a))
    return R * c


def check_route_feasibility(
    daily_plans: List[DailyPlan],
) -> Dict[str, Any]:
    """
    单日内景点间直线距离换算通行时间 > 游览窗口的 1/3 判不可行。
    换算系数：1 km = 3 min（RULE_C_DISTANCE_FACTOR）。
    阈值：WINDOW_DURATION_MIN / 3 = 240 min。
    """
    infeasible_days: List[Dict[str, Any]] = []

    for dp in daily_plans:
        coords = [(s.name, s.lat, s.lng) for s in dp.spots if s.lat is not None and s.lng is not None]
        if len(coords) < 2:
            continue  # 单景点或缺失坐标 —— 不算不可行

        max_dist_km = 0.0
        max_pair = ("", "")
        n = len(coords)
        for i in range(n):
            for j in range(i + 1, n):
                dist = _haversine_km(coords[i][1], coords[i][2], coords[j][1], coords[j][2])
                if dist > max_dist_km:
                    max_dist_km = dist
                    max_pair = (coords[i][0], coords[j][0])

        max_commute_min = max_dist_km * RULE_C_DISTANCE_FACTOR

        if max_commute_min > RULE_C_THRESHOLD_MIN:
            infeasible_days.append({
                "day": dp.day,
                "max_distance_km": round(max_dist_km, 2),
                "max_commute_min": round(max_commute_min, 1),
                "threshold_min": RULE_C_THRESHOLD_MIN,
                "trigger_pair": max_pair,
            })

    passed = len(infeasible_days) == 0
    return {
        "passed": passed,
        "threshold_min": RULE_C_THRESHOLD_MIN,
        "distance_factor": RULE_C_DISTANCE_FACTOR,
        "infeasible_days": infeasible_days,
    }


# ============================================================
# 总入口
# ============================================================
def validate_itinerary(
    people: int,
    days: int,
    total_budget: int,
    daily_plans: List[DailyPlan],
) -> ValidationResult:
    """三规则串联执行，返回结构化结果"""
    result = ValidationResult(passed=True)

    # 规则 A
    result.rule_a = check_budget(people, days, total_budget, daily_plans)
    if not result.rule_a["passed"]:
        result.failed_rules.append("A")
        result.errors.append(
            f"预算超支: 总计 {result.rule_a['grand_total']} > 预算 {result.rule_a['budget']}"
        )

    # 规则 B
    result.rule_b = check_time_conflict(daily_plans)
    if not result.rule_b["passed"]:
        result.failed_rules.append("B")
        for c in result.rule_b["conflicts"]:
            result.errors.append(
                f"[Day {c['day']}] 时间碰撞: {c['spot_a']} ↔ {c['spot_b']} 重叠 {c['overlap_min']}min"
            )
        for v in result.rule_b["window_violations"]:
            result.errors.append(
                f"[Day {v['day']}] 窗口越界: {v['spot']} — {v['reason']}"
            )

    # 规则 C
    result.rule_c = check_route_feasibility(daily_plans)
    if not result.rule_c["passed"]:
        result.failed_rules.append("C")
        for d in result.rule_c["infeasible_days"]:
            result.errors.append(
                f"[Day {d['day']}] 路线不可行: {d['trigger_pair'][0]}↔{d['trigger_pair'][1]} "
                f"距离 {d['max_distance_km']}km → 换算 {d['max_commute_min']}min > 阈值 {d['threshold_min']}min"
            )

    result.passed = len(result.failed_rules) == 0
    return result

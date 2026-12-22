"""
舟游 · 校验引擎 pytest 单测（S3 产出）

60 条用例：40 错例（应失败） + 20 正例（应通过）
基线公共参数：people=2, days=3, total_budget=5000
"""
from validator import (
    SpotVisit,
    DailyPlan,
    check_budget,
    check_time_conflict,
    check_route_feasibility,
    validate_itinerary,
    RULE_C_THRESHOLD_MIN,
    RULE_C_DISTANCE_FACTOR,
)


# ============================================================
# 基线构造器
# ============================================================
def _base_spots(ticket=100, duration_min=120,
                start_a=540, start_b=690,
                lat_a=30.6586, lng_a=104.0648,    # 宽窄巷子
                lat_b=30.6610, lng_b=104.0410):    # 武侯祠（≈5 km）
    """每日 2 景点，恰好衔接（A 09:00-11:00，B 11:30-13:30）"""
    return [
        SpotVisit(name="A", ticket=ticket, duration_min=duration_min,
                  start_min=start_a, lat=lat_a, lng=lng_a),
        SpotVisit(name="B", ticket=ticket, duration_min=duration_min,
                  start_min=start_b, lat=lat_b, lng=lng_b),
    ]


def _base_daily_plans(days=3, ticket=100, hotel=400, intercity=600,
                      lat_a=30.6586, lng_a=104.0648,
                      lat_b=30.6610, lng_b=104.0410):
    """days 天，Day 1 填 intercity，每天同两景点"""
    plans = []
    for d in range(1, days + 1):
        plans.append(DailyPlan(
            day=d,
            spots=_base_spots(ticket=ticket, lat_a=lat_a, lng_a=lng_a,
                              lat_b=lat_b, lng_b=lng_b),
            hotel_price_per_night=hotel,
            intercity_ticket_per_person=intercity if d == 1 else 0,
            is_travel_day=(d == 1 or d == days),
        ))
    return plans


# ============================================================
# 规则 A · 预算错例（16 条）
# ============================================================
class TestRuleABudgetFail:
    """错例：应判预算失败"""

    def test_A_F01(self):
        """ticket=250：门票 250×6×2=3000 + 1200+800+150+600 = 5750 > 5000"""
        dp = _base_daily_plans(ticket=250)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 5750

    def test_A_F02(self):
        """intercity=1500：1500×2=3000 + 1200+800+150+600 = 5750 > 5000"""
        dp = _base_daily_plans(intercity=1500)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is False
        assert r["intercity"] == 3000

    def test_A_F03(self):
        """hotel=1200：住宿 1×1200×2=2400 + 1200+1200+150+600 = 5550 > 5000"""
        dp = _base_daily_plans(hotel=1200)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is False
        assert r["hotel"] == 2400

    def test_A_F04(self):
        """days=7：门票 100×14×2=2800 + 1200 + 1×400×6=2400 + 50×7=350 + 100×2×7=1400 = 8150 > 5000"""
        dp = _base_daily_plans(days=7)
        r = check_budget(2, 7, 5000, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 8150

    def test_A_F05(self):
        """total_budget=3949（基线总计 3950 - 1，≤ 边界破坏）"""
        dp = _base_daily_plans()
        r = check_budget(2, 3, 3949, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 3950

    def test_A_F06(self):
        """people=5：门票 100×6×5=3000 + 600×5=3000 + ceil(5/2)=3×400×2=2400 + 150 + 100×5×3=1500 = 10050 > 5000"""
        dp = _base_daily_plans()
        r = check_budget(5, 3, 5000, dp)
        assert r["passed"] is False
        assert r["hotel"] == 2400

    def test_A_F07(self):
        """people=17，门票/城际/住宿全 0：餐饮 100×17×3=5100 + 市内 150 = 5250 > 5000"""
        dp = _base_daily_plans(ticket=0, intercity=0, hotel=0)
        r = check_budget(17, 3, 5000, dp)
        assert r["passed"] is False
        assert r["food"] == 5100
        assert r["grand_total"] == 5250

    def test_A_F08(self):
        """people=3, hotel=1200：100×6×3=1800 + 600×3=1800 + ceil(3/2)=2×1200×2=4800 + 150 + 100×3×3=900 = 9450 > 5000"""
        dp = _base_daily_plans(hotel=1200)
        r = check_budget(3, 3, 5000, dp)
        assert r["passed"] is False
        assert r["hotel"] == 4800

    def test_A_F09(self):
        """total_budget=1000（基线 3950 > 1000）"""
        dp = _base_daily_plans()
        r = check_budget(2, 3, 1000, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 3950

    def test_A_F10(self):
        """days=5, people=4, total_budget=3000：100×10×4=4000 + 600×4=2400 + ceil(4/2)=2×400×4=3200 + 50×5=250 + 100×4×5=2000 = 11850 > 3000"""
        dp = _base_daily_plans(days=5)
        r = check_budget(4, 5, 3000, dp)
        assert r["passed"] is False

    def test_A_F11(self):
        """ticket=200：门票 200×6×2=2400 + 1200+800+150+600 = 5150 > 5000"""
        dp = _base_daily_plans(ticket=200)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 5150

    def test_A_F12(self):
        """days=4, intercity=700：100×4×2×2=1600 + 700×2=1400 + 1×400×3=1200 + 50×4=200 + 100×2×4=800 = 5200 > 5000"""
        dp = _base_daily_plans(days=4, intercity=700)
        r = check_budget(2, 4, 5000, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 5200

    def test_A_F13(self):
        """hotel=4500：1200 + 1200 + 1×4500×2=9000 + 150 + 600 = 12150 > 5000"""
        dp = _base_daily_plans(hotel=4500)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is False

    def test_A_F14(self):
        """days=1, people=100, budget=5000：100×1×2×100=20000 + 600×100=60000 + 50 + 100×100×1=10000 = 90050 > 5000"""
        dp = _base_daily_plans(days=1)
        r = check_budget(100, 1, 5000, dp)
        assert r["passed"] is False

    def test_A_F15(self):
        """people=3, hotel=1000：100×6×3=1800 + 600×3=1800 + ceil(3/2)=2×1000×2=4000 + 150 + 100×3×3=900 = 8650 > 5000"""
        dp = _base_daily_plans(hotel=1000)
        r = check_budget(3, 3, 5000, dp)
        assert r["passed"] is False
        assert r["hotel"] == 4000

    def test_A_F16(self):
        """total_budget=0（零预算极端）"""
        dp = _base_daily_plans()
        r = check_budget(2, 3, 0, dp)
        assert r["passed"] is False
        assert r["grand_total"] == 3950


# ============================================================
# 规则 A · 预算正例（10 条）
# ============================================================
class TestRuleABudgetPass:
    """正例：应判预算通过"""

    def test_A_P01(self):
        """hotel=925：1200+1200+1×925×2=1850+150+600 = 5000 ≤ 5000（费用侧边界）"""
        dp = _base_daily_plans(hotel=925)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is True
        assert r["grand_total"] == 5000

    def test_A_P02(self):
        """hotel=924：4998 ≤ 5000"""
        dp = _base_daily_plans(hotel=924)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is True
        assert r["grand_total"] == 4998

    def test_A_P03(self):
        """ticket=0, intercity=0（本地游）：0+0+800+150+600=1550 ≤ 5000"""
        dp = _base_daily_plans(ticket=0, intercity=0)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is True
        assert r["grand_total"] == 1550

    def test_A_P04(self):
        """people=1：100×6×1=600 + 600×1=600 + ceil(1/2)=1×400×2=800 + 150 + 100×1×3=300 = 2450 ≤ 5000"""
        dp = _base_daily_plans()
        r = check_budget(1, 3, 5000, dp)
        assert r["passed"] is True
        assert r["hotel"] == 800
        assert r["grand_total"] == 2450

    def test_A_P05(self):
        """days=1：住宿 1×400×(1-1)=0 → 100×2×2=400+1200+0+50+200=1850 ≤ 5000"""
        dp = _base_daily_plans(days=1)
        r = check_budget(2, 1, 5000, dp)
        assert r["passed"] is True
        assert r["hotel"] == 0
        assert r["grand_total"] == 1850

    def test_A_P06(self):
        """total_budget=50000（极宽松）"""
        dp = _base_daily_plans()
        r = check_budget(2, 3, 50000, dp)
        assert r["passed"] is True

    def test_A_P07(self):
        """基线参数：1200+1200+800+150+600=3950 ≤ 5000"""
        dp = _base_daily_plans()
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is True
        assert r["grand_total"] == 3950

    def test_A_P08(self):
        """people=3, ticket=80, intercity=300, hotel=200：80×6×3=1440 + 300×3=900 + ceil(3/2)=2×200×2=800 + 150 + 100×3×3=900 = 4190 ≤ 5000"""
        dp = _base_daily_plans(ticket=80, intercity=300, hotel=200)
        r = check_budget(3, 3, 5000, dp)
        assert r["passed"] is True
        assert r["hotel"] == 800

    def test_A_P09(self):
        """total_budget=3950（基线总计恰等于预算侧 ≤ 边界）"""
        dp = _base_daily_plans()
        r = check_budget(2, 3, 3950, dp)
        assert r["passed"] is True
        assert r["grand_total"] == 3950

    def test_A_P10(self):
        """intercity=0, ticket=250：250×6×2=3000 + 0 + 800 + 150 + 600 = 4550 ≤ 5000（城际为 0 口径）"""
        dp = _base_daily_plans(ticket=250, intercity=0)
        r = check_budget(2, 3, 5000, dp)
        assert r["passed"] is True
        assert r["intercity"] == 0
        assert r["grand_total"] == 4550


# ============================================================
# 规则 B · 时间碰撞错例（14 条）
# ============================================================
class TestRuleBTimeFail:
    """错例：应判时间碰撞或窗口越界"""

    def test_B_F01(self):
        """A [09:00-11:00]，B [10:30-12:30] 直接重叠"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=630),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert len(r["conflicts"]) >= 1

    def test_B_F02(self):
        """A [09:00-11:00]，B [11:10-13:10] — (670-30)=640 < 660 → 撞"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=670),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False

    def test_B_F03(self):
        """A [14:00-17:00]，B [16:40-18:40] — (1000-30)=970 < 1020"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 180, start_min=840),
            SpotVisit("B", 100, 120, start_min=1000),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False

    def test_B_F04(self):
        """某景点 start_min=0 — 远早于 09:00"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=0),
            SpotVisit("B", 100, 120, start_min=540),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert any("start_min=0" in v["reason"] for v in r["window_violations"])

    def test_B_F05(self):
        """start=1020(17:00), duration=241 → end=1261 > 1260"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 241, start_min=1020),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert any("end_min=1261" in v["reason"] for v in r["window_violations"])

    def test_B_F06(self):
        """三景点连环撞：A→B 撞，B→C 撞"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),   # 09:00-11:00
            SpotVisit("B", 100, 120, start_min=670),   # 11:10-13:10 → 与 A 撞
            SpotVisit("C", 100, 120, start_min=800),   # 13:20-15:20 → 与 B 撞 (800-30=770 < 790)
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert len(r["conflicts"]) >= 2

    def test_B_F07(self):
        """Day1 正常，Day2 有碰撞"""
        dp1 = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=690),  # 恰好衔接
        ])
        dp2 = DailyPlan(day=2, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=630),  # 重叠
        ])
        r = check_time_conflict([dp1, dp2])
        assert r["passed"] is False

    def test_B_F08(self):
        """A [09:00-10:00]，B [10:29-11:29] — (629-30)=599 < 600 → off-by-one 撞"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 60, start_min=540),
            SpotVisit("B", 100, 60, start_min=629),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False

    def test_B_F09(self):
        """A→B 正常，B→C 撞；两两不限于相邻"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 60, start_min=540),   # 09:00-10:00
            SpotVisit("B", 100, 90, start_min=660),   # 11:00-12:30
            SpotVisit("C", 100, 90, start_min=700),   # 11:40-13:10 → B-C 撞 (700-30=670 < 750)
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert len(r["conflicts"]) >= 1

    def test_B_F10(self):
        """start_min=300（05:00，远早）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=300),
            SpotVisit("B", 100, 120, start_min=540),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert any("start_min=300" in v["reason"] for v in r["window_violations"])

    def test_B_F11(self):
        """start_min=539（08:59，下界 off-by-one）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=539),
            SpotVisit("B", 100, 120, start_min=690),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False
        assert any("start_min=539" in v["reason"] for v in r["window_violations"])

    def test_B_F12(self):
        """单景点也必须 end ≤ 1260"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 720, start_min=541),  # 541+720=1261 > 1260
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False

    def test_B_F13(self):
        """[20:30-22:00] start=1230, duration=90 → end=1320 > 1260"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 90, start_min=1230),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is False

    def test_B_F14(self):
        """Day1 和 Day2 各有碰撞"""
        dp1 = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=630),  # 撞
        ])
        dp2 = DailyPlan(day=2, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=630),  # 撞
        ])
        r = check_time_conflict([dp1, dp2])
        assert r["passed"] is False


# ============================================================
# 规则 B · 时间碰撞正例（6 条）
# ============================================================
class TestRuleBTimePass:
    """正例：应判时间通过"""

    def test_B_P01(self):
        """恰好衔接：A [09:00-11:00], B [11:30-13:30] — (690-30)=660 < 660 不成立"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=690),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is True

    def test_B_P02(self):
        """窗口内正常三景点排"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 180, start_min=540),   # 09:00-12:00
            SpotVisit("B", 100, 180, start_min=750),   # 12:30-15:30
            SpotVisit("C", 100, 180, start_min=960),   # 16:00-19:00
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is True

    def test_B_P03(self):
        """09:00 开场边界 — start_min=540 == WINDOW_START_MIN"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 120, start_min=690),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is True

    def test_B_P04(self):
        """21:00 收尾边界 — start=1230, duration=30 → end=1260 == WINDOW_END_MIN"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
            SpotVisit("B", 100, 30, start_min=1230),  # end=1260
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is True

    def test_B_P05(self):
        """单日只有 1 景点"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, start_min=540),
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is True

    def test_B_P06(self):
        """排满窗口临界：A→B→C→D，D 恰好 21:00 结束"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 180, start_min=540),    # 09:00-12:00
            SpotVisit("B", 100, 180, start_min=750),    # 12:30-15:30
            SpotVisit("C", 100, 180, start_min=960),    # 16:00-19:00
            SpotVisit("D", 100, 90,  start_min=1170),   # 19:30-21:00
        ])
        r = check_time_conflict([dp])
        assert r["passed"] is True


# ============================================================
# 规则 C · 路线可行错例（10 条）
# ============================================================
class TestRuleCRouteFail:
    """错例：单日最大两两距离 × 3 > 240 min 阈值"""

    def test_C_F01(self):
        """100 km → 300 > 240"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=101.08),  # ≈100 km
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F02(self):
        """三景点最远两点 ≈96 km → 288 > 240"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.5),   # ≈48 km (lat30 因子 96.41)
            SpotVisit("C", 100, 120, 840, lat=30.0, lng=101.0),   # ≈96 km from A
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F03(self):
        """81 km → 243 > 240（纬度 30° 处 lng 差 0.839 ≈ 81 km）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.839),  # ≈81 km
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F04(self):
        """上海↔杭州 Haversine ≈ 180 km → 540 min"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=31.2304, lng=121.4737),  # 上海
            SpotVisit("B", 100, 120, 690, lat=30.2741, lng=120.1551),  # 杭州
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F05(self):
        """Day1 正常，Day2 两景点 90 km（纬度 30° 处 lng 差 0.933 ≈ 90 km）"""
        dp1 = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.6586, lng=104.0648),
            SpotVisit("B", 100, 120, 690, lat=30.6610, lng=104.0410),  # ≈5 km
        ])
        dp2 = DailyPlan(day=2, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.933),  # ≈90 km
        ])
        r = check_route_feasibility([dp1, dp2])
        assert r["passed"] is False

    def test_C_F06(self):
        """80.3 km → 240.9 > 240（纬度 30° lng 差 0.834 ≈ 80.3 km）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.834),  # ≈80.3 km
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F07(self):
        """5 个景点散布，最大间距 ≈82 km → 247 > 240"""
        base_lng = 100.0
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 60, 540, lat=30.0, lng=base_lng),
            SpotVisit("B", 100, 60, 610, lat=30.0, lng=base_lng + 0.2),
            SpotVisit("C", 100, 60, 680, lat=30.0, lng=base_lng + 0.4),
            SpotVisit("D", 100, 60, 750, lat=30.0, lng=base_lng + 0.6),
            SpotVisit("E", 100, 60, 820, lat=30.0, lng=base_lng + 0.855),  # ≈82 km from A (0.855×96.41)
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F08(self):
        """坐标 (0,0) 和 (1,100) — Haversine ≈ 111 km"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=0.0, lng=0.0),
            SpotVisit("B", 100, 120, 690, lat=1.0, lng=100.0),
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F09(self):
        """景点在城内但一个漂到城郊 ≈126 km 外（跨纬度+跨经度）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.6586, lng=104.0648),
            SpotVisit("B", 100, 120, 690, lat=30.6610, lng=104.0410),
            SpotVisit("C", 100, 120, 840, lat=30.0, lng=103.0),  # ≈126 km (Haversine 跨纬度+跨经度)
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is False

    def test_C_F10(self):
        """Day1 和 Day2 各超限（lat=30 lng 差 0.834 ≈ 80.3 km，lat=31 lng 差 0.843 ≈ 80.3 km）"""
        dp1 = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.834),
        ])
        dp2 = DailyPlan(day=2, spots=[
            SpotVisit("A", 100, 120, 540, lat=31.0, lng=101.0),
            SpotVisit("B", 100, 120, 690, lat=31.0, lng=101.843),
        ])
        r = check_route_feasibility([dp1, dp2])
        assert r["passed"] is False


# ============================================================
# 规则 C · 路线可行正例（4 条）
# ============================================================
class TestRuleCRoutePass:
    """正例：单日最大两两距离 × 3 ≤ 240 min"""

    def test_C_P01(self):
        """≈79.8 km → 239.5 min，边界内侧（lat30 lng 差 0.828×96.41≈79.8 km）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.828),  # ≈79.8 km（边界内侧）
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is True

    def test_C_P02(self):
        """基线：宽窄巷子↔武侯祠 ≈ 5 km → 15 min"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.6586, lng=104.0648),
            SpotVisit("B", 100, 120, 690, lat=30.6610, lng=104.0410),
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is True

    def test_C_P03(self):
        """所有坐标相同（距离 0）"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.0, lng=100.0),
            SpotVisit("B", 100, 120, 690, lat=30.0, lng=100.0),
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is True

    def test_C_P04(self):
        """典型市区景点：5 km ≪ 80 km 阈值"""
        dp = DailyPlan(day=1, spots=[
            SpotVisit("A", 100, 120, 540, lat=30.6708, lng=104.0191),   # 文殊院
            SpotVisit("B", 100, 120, 690, lat=30.6589, lng=104.0646),   # 春熙路
        ])
        r = check_route_feasibility([dp])
        assert r["passed"] is True


# ============================================================
# 独立结构断言：城际只计一次往返（不计入 40/20 计数）
# ============================================================
def test_intercity_counted_once():
    """出发日 + 返程日都填 intercity=600，断言只计一次往返"""
    dp1 = DailyPlan(day=1, spots=_base_spots(), intercity_ticket_per_person=600, is_travel_day=True)
    dp2 = DailyPlan(day=2, spots=_base_spots())
    dp3 = DailyPlan(day=3, spots=_base_spots(), intercity_ticket_per_person=600, is_travel_day=True)
    r = check_budget(2, 3, 5000, [dp1, dp2, dp3])
    # 两个 DailyPlan 都填了 600，断言 intercity_per_person 只取 max（600），× people = 1200
    assert r["intercity_per_person"] == 600, f"期望 intercity_per_person=600 只计一次，实际={r['intercity_per_person']}"
    assert r["intercity"] == 1200, f"期望城际金额=600×2=1200，实际={r['intercity']}"


# ============================================================
# 独立结构断言：规则 C 边界精确值（monkeypatch 锁 Haversine，不计入 40/20 计数）
# ============================================================
def test_rule_c_boundary_equal(monkeypatch):
    """monkeypatch Haversine 返回 80.0 km → 240.0 min → 恰等阈值，判定条件是 > 240 才不可行 → 通过"""
    import validator as _v
    def _fake_hav(lat1, lng1, lat2, lng2):
        return 80.0
    monkeypatch.setattr(_v, "_haversine_km", _fake_hav)

    dp = DailyPlan(day=1, spots=[
        SpotVisit("A", 100, 120, 540, lat=0.0, lng=0.0),
        SpotVisit("B", 100, 120, 690, lat=1.0, lng=1.0),
    ])
    r = check_route_feasibility([dp])
    assert r["passed"] is True, f"恰等 240 min 应通过，实际 passed={r['passed']}"


def test_rule_c_boundary_just_over(monkeypatch):
    """monkeypatch Haversine 返回 80.0001 km → 240.0003 min > 240 → 不可行"""
    import validator as _v
    def _fake_hav(lat1, lng1, lat2, lng2):
        return 80.0001
    monkeypatch.setattr(_v, "_haversine_km", _fake_hav)

    dp = DailyPlan(day=1, spots=[
        SpotVisit("A", 100, 120, 540, lat=0.0, lng=0.0),
        SpotVisit("B", 100, 120, 690, lat=1.0, lng=1.0),
    ])
    r = check_route_feasibility([dp])
    assert r["passed"] is False, f"略超 240 min 应失败，实际 passed={r['passed']}"


# ============================================================
# 最终统计测试（可看检出率/误报率）
# ============================================================
def test_final_stats():
    """自检：引擎常量与 spec §3.3 口径数字一致"""
    from validator import (
        DAILY_LOCAL_TRANSPORT, DAILY_FOOD_PER_PERSON,
        WINDOW_START_MIN, WINDOW_END_MIN, WINDOW_DURATION_MIN,
    )
    assert DAILY_LOCAL_TRANSPORT == 50
    assert DAILY_FOOD_PER_PERSON == 100
    assert WINDOW_START_MIN == 540
    assert WINDOW_END_MIN == 1260
    assert WINDOW_DURATION_MIN == 720
    assert RULE_C_DISTANCE_FACTOR == 3.0
    assert RULE_C_THRESHOLD_MIN == 240.0

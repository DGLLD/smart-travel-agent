"""
舟游 · 智慧旅行规划系统 —— S1 SSE 骨架（假数据）
验收：Flask threaded=True，text/event-stream，4 条事件逐条到达
"""
import json
import time
from flask import Flask, Response, request, render_template

app = Flask(__name__)

# ---------- 参数校验 ----------
REQUIRED_PARAMS = ("origin", "destination", "days", "people", "total_budget")


def _err(msg: str):
    return json.dumps({"key": "plan", "status": "error", "msg": msg}, ensure_ascii=False)


def validate_params(args):
    """返回 (ok, error_message) 或 (True, None)"""
    # 1) 必填检查
    for p in REQUIRED_PARAMS:
        if args.get(p) in (None, ""):
            return False, f"缺少必填参数: {p}"

    # 2) origin / destination 长度 ≤ 20
    if len(args["origin"]) > 20:
        return False, "origin 长度不能超过 20"
    if len(args["destination"]) > 20:
        return False, "destination 长度不能超过 20"

    # 3) 整数解析：days / people / total_budget
    def _int(name, v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    days = _int("days", args["days"])
    if days is None:
        return False, "days 必须是整数"

    people = _int("people", args["people"])
    if people is None:
        return False, "people 必须是整数"

    budget = _int("total_budget", args["total_budget"])
    if budget is None:
        return False, "total_budget 必须是整数"

    # 4) 边界约束
    if not (1 <= days <= 7):
        return False, "days 必须在 1-7 之间"
    if people < 1:
        return False, "people 必须 >= 1"

    return True, None


# ---------- 假数据行程 ----------
def _fake_itinerary(origin, destination, days, people, total_budget):
    """返回 §3.1 done 事件 msg 携带的完整行程 JSON"""
    spot_pool = [
        {"name": "宽窄巷子", "duration_h": 3, "ticket": 0},
        {"name": "武侯祠",   "duration_h": 2, "ticket": 55},
        {"name": "锦里",     "duration_h": 2, "ticket": 0},
        {"name": "杜甫草堂", "duration_h": 2, "ticket": 50},
        {"name": "都江堰",   "duration_h": 4, "ticket": 80},
        {"name": "青城山",   "duration_h": 5, "ticket": 100},
        {"name": "熊猫基地", "duration_h": 4, "ticket": 55},
        {"name": "春熙路",   "duration_h": 3, "ticket": 0},
    ]
    days_plan = []
    for i in range(days):
        a = spot_pool[i % len(spot_pool)]
        b = spot_pool[(i + 2) % len(spot_pool)]
        days_plan.append({
            "day": i + 1,
            "date": f"2026-12-{(i * 2 + 1) % 28 + 1:02d}",
            "spots": [a, b],
        })
    return {
        "origin": origin,
        "destination": destination,
        "days": days_plan,
        "budget_summary": {
            "total": total_budget,
            "estimated": total_budget - 200,
            "currency": "CNY",
        },
        "people": people,
    }


# ---------- SSE 生成器 ----------
def generate_stream(origin, destination, days, people, total_budget):
    def emit(status, key, msg):
        frame = json.dumps({"key": key, "status": status, "msg": msg}, ensure_ascii=False)
        return f"data: {frame}\n\n"

    # 3 条 processing 事件
    yield emit("processing", "init",     "正在初始化规划环境...")
    time.sleep(0.6)
    yield emit("processing", "compose",  "生成行程草案中...")
    time.sleep(0.6)
    yield emit("processing", "budget",   "估算预算明细...")
    time.sleep(0.6)

    # 1 条 done 事件
    itinerary = _fake_itinerary(origin, destination, days, people, total_budget)
    yield emit("result", "done", itinerary)


# ---------- 路由 ----------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/stream")
def api_stream():
    ok, err = validate_params(request.args)
    if not ok:
        return Response(
            _err(err),
            status=400,
            mimetype="application/json; charset=utf-8",
        )

    resp = Response(
        generate_stream(
            request.args["origin"],
            request.args["destination"],
            int(request.args["days"]),
            int(request.args["people"]),
            int(request.args["total_budget"]),
        ),
        mimetype="text/event-stream; charset=utf-8",
    )
    # §3.1 铁律头
    resp.headers["X-Accel-Buffering"] = "no"
    resp.headers["Cache-Control"] = "no-cache, no-transform"
    resp.headers["Connection"] = "keep-alive"
    return resp


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True, debug=True)

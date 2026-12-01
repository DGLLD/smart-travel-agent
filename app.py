"""
舟游 · 智慧旅行规划系统 —— S4 状态机编排入口

S4 改动：
1. validate_params：days 越界不再 400（S4 起走 §3.1 ask）
2. api_stream：接入 planner.run()（LangGraph 五节点状态机）
3. 参数 400 规则保持不变：people 缺失/非整数/<1、origin/destination 长度超限、
   total_budget 非整数 → 仍 HTTP 400，不进入 SSE 流

保持不动：validator.py / test_validator.py / llm_gateway.py（§2 铁律）
"""
import json
from flask import Flask, Response, request, render_template

import planner   # S4 新增：LangGraph 状态机编排层

app = Flask(__name__)


# ---------- 参数校验 ----------
REQUIRED_PARAMS = ("origin", "destination", "days", "people", "total_budget")


def _err(msg: str):
    return json.dumps({"key": "plan", "status": "error", "msg": msg}, ensure_ascii=False)


def validate_params(args):
    """返回 (ok: bool, error_message_or_None, params_dict_or_None)
    
    S4 改动：days 越界不再返回 False（改走 SSE ask 通道）；
    其余非法参数（缺失/非整数/people<1/origin 长度超限等）仍 HTTP 400。
    """
    # 1) 必填检查
    for p in REQUIRED_PARAMS:
        if args.get(p) in (None, ""):
            return False, f"缺少必填参数: {p}", None

    # 2) origin / destination 长度 ≤ 20
    if len(args["origin"]) > 20:
        return False, "origin 长度不能超过 20", None
    if len(args["destination"]) > 20:
        return False, "destination 长度不能超过 20", None

    # 3) 整数解析
    def _int(name, v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    days = _int("days", args["days"])
    if days is None:
        return False, "days 必须是整数", None

    people = _int("people", args["people"])
    if people is None:
        return False, "people 必须是整数", None

    budget = _int("total_budget", args["total_budget"])
    if budget is None:
        return False, "total_budget 必须是整数", None

    # 4) 边界约束
    #    days 越界 → 由 planner 走 ask（S4 起），这里仅记录
    #    people < 1 → 仍 HTTP 400（§3.2 people 是必填 ≥ 1）
    if people < 1:
        return False, "people 必须 >= 1", None

    params = {
        "origin": args["origin"].strip(),
        "destination": args["destination"].strip(),
        "days": days,
        "people": people,
        "total_budget": budget,
    }
    return True, None, params


# ---------- 路由 ----------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/stream")
def api_stream():
    ok, err_msg, params = validate_params(request.args)
    if not ok:
        return Response(
            _err(err_msg),
            status=400,
            mimetype="application/json; charset=utf-8",
        )

    resp = Response(
        planner.run(params),
        mimetype="text/event-stream; charset=utf-8",
    )
    resp.headers["X-Accel-Buffering"] = "no"
    resp.headers["Cache-Control"] = "no-cache, no-transform"
    resp.headers["Connection"] = "keep-alive"
    return resp


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True, debug=True)

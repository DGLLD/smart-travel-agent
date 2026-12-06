"""
舟游 · 智慧旅行规划系统 —— S8 前端升级入口

S8 改动：
1. validate_params：新增 preference 可选参数校验（非必填；有值时长度 ≤ 50，
   超长 → HTTP 400；空值/缺省 = 现有行为完全不变，向后兼容；§3.2 / §X v1.4.4）
   修 5：pref 先 .strip() 再判定——纯空白串视为空值，超长判定用 strip 后长度
2. 新增 /api/tts：GET text → 200 + audio/mpeg（成功）/ 503 + error JSON（失败）
   edge-tts 同步封装 stream_sync() + bytearray 缓冲完整音频后一次性返回，
   只取 chunk["type"] == "audio"（过滤 SentenceBoundary 元数据帧）；§X.1 v1.4.4
3. SSE 路由零改动：帧格式三字段不变、不进新事件、不改 key 集合；§X 铁律

S4/S7/S7.5/S7.6 既有改动全部保留。
保持不动：validator.py / test_validator.py / llm_gateway.py / destination_db.py（§2 铁律）
"""
import json

from flask import Flask, Response, request, render_template

import edge_tts   # S8：免费 TTS 实现，单实现无降级链（§4 / §X.1）
import planner   # S4：LangGraph 状态机编排层

app = Flask(__name__)


# ============================================================
# S8 TTS 同步封装（修 1：edge-tts.Communicate.stream_sync()）
# ============================================================
_TTS_VOICES = {
    "zh": "zh-CN-XiaoxiaoNeural",   # 中文导览音色
    "en": "en-US-AriaNeural",       # 英文导览音色
}
_TTS_TEXT_MAX = 5000                 # 修正 1：上限 5000（原 1000 会拒掉 2511 英文字）


def _tts_bytes(text: str, voice: str) -> bytes:
    """edge-tts 同步生成完整音频字节。

    edge-tts.Communicate.stream_sync() 是同步生成器，Flask WSGI 可直接消费。
    chunk 结构：{"type": "audio"|"SentenceBoundary", "data": bytes}
    只取 type=="audio"（SentenceBoundary 是元数据帧，不含音频），过滤后
    bytearray 累计完整音频 → 一次性返回 bytes。
    """
    communicate = edge_tts.Communicate(text, voice)
    buf = bytearray()
    for chunk in communicate.stream_sync():
        if chunk.get("type") == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


def _tts_err(msg: str):
    return json.dumps({"key": "tts", "status": "error", "msg": msg}, ensure_ascii=False)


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

    # ====== S8 preference 可选参数（§3.2 / §X v1.4.4 + 修 5 strip 优先）======
    raw_pref = args.get("preference")
    if raw_pref is not None:
        pref = raw_pref.strip()
        if pref:
            if len(pref) > 50:
                return False, "preference 长度不能超过 50", None
            params["preference"] = pref
        # 空字符串 / 纯空白 → 不加到 params（planner 侧 get("preference", "") == "" 走空值分支）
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


# ---------- S8：TTS 音频接口（§X.1 v1.4.4 + S8 双语增补）----------
@app.route("/api/tts")
def api_tts():
    """GET /api/tts?text=...&lang=zh|en
    约束：text 非空 + ≤ 5000；空/超长 → HTTP 400（响应体同失败格式）。
    lang 非必填，缺省 zh；取 zh 用 zh-CN-XiaoxiaoNeural，取 en 用 en-US-AriaNeural；
    取其他值 → 400 + {"key":"tts","status":"error","msg":"不支持的语音语言"}。
    成功：200 + Content-Type audio/mpeg，响应体为 mp3 二进制。
    失败（edge-tts 网络/服务异常）：503 + {"key":"tts","status":"error","msg":"<原因>"}。
    """
    text = request.args.get("text", "")
    lang = request.args.get("lang", "zh").strip()

    # 0) lang 校验
    if lang not in _TTS_VOICES:
        return Response(
            _tts_err("不支持的语音语言"),
            status=400,
            mimetype="application/json; charset=utf-8",
        )
    voice = _TTS_VOICES[lang]

    # 1) 空值 / 超长 → 400（同失败格式）
    if not text or text.strip() == "":
        return Response(
            _tts_err("text 不能为空"),
            status=400,
            mimetype="application/json; charset=utf-8",
        )
    if len(text) > _TTS_TEXT_MAX:
        return Response(
            _tts_err(f"text 长度不能超过 {_TTS_TEXT_MAX}"),
            status=400,
            mimetype="application/json; charset=utf-8",
        )

    # 2) 正常生成 → 200 + audio/mpeg；异常 → 503 JSON
    try:
        audio_bytes = _tts_bytes(text.strip(), voice)
        return Response(
            audio_bytes,
            status=200,
            mimetype="audio/mpeg",
        )
    except Exception as e:
        return Response(
            _tts_err(str(e)),
            status=503,
            mimetype="application/json; charset=utf-8",
        )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True, debug=True)

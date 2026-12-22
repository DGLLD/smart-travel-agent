"""
舟游 · LLM 封装层（S2 产出 + S5 真实 LLM 接入）

职责：
1. 统一入口 call(tier, ...) —— 上层只调用这一个函数
2. FAST / STRONG 双档路由（tier 参数透传到客户端）
3. 任何失败（真实客户端抛错、Mock 自身异常、返回结构非法）
   都自动降级 Mock，上层节点不感知用的是哪档/是否已降级
4. 永不抛异常到上层——极端情况返回硬编码最小合法行程 dict

⚠️ S5 硬性约束（§2 铁律）：
- 上层（planner.py / validator.py / app.py / templates/index.html）零改动
- 降级链三层结构不变：RealClient → MockClient → _HARDCODED_MINIMAL_ITINERARY
- JSON 容错解析位于 RealClient 内部（§4 v1.3.3），降级链零改动
- 零新增依赖（HTTP 用 urllib.request 标准库，.env 手动解析）
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
import urllib.error


# ============================================================
# S5：.env 加载 + 配置读取（模块级 import 时执行一次）
# ============================================================
def _load_dotenv():
    """手动解析 .env（6 行正则代码，零依赖）。"""
    try:
        with open(".env", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                m = re.match(r'^(\w+)=(.*)$', s)
                if m and m.group(1) not in os.environ:
                    val = m.group(2).strip('"').strip("'")
                    os.environ[m.group(1)] = val
    except FileNotFoundError:
        pass  # 无 .env → 全部走默认行为（Mock）


_load_dotenv()

# ---------- 配置（从 os.environ 读取，默认 Mock） ----------
# 切换 Mock/真实客户端：改 .env 的 LLM_PROVIDER 行 → 重启 Flask
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "mock")

# FAST/STRONG 双档模型名（从 .env 读取，默认占位）
LLM_MODEL_FAST = os.environ.get("LLM_MODEL_FAST", "mock-fast")
LLM_MODEL_STRONG = os.environ.get("LLM_MODEL_STRONG", "mock-strong")

# API 端点 + Key（RealClient 专用，Mock 模式下不使用）
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")

# S8.5：FAST 档独立 DashScope 端点 + Key
# 优先级：FAST 专用键存在则用；否则回退到全局 LLM_BASE_URL / LLM_API_KEY
# STRONG 档维持全局 LLM_BASE_URL / LLM_API_KEY（逐字不动 deepseek-reasoner 端点）
LLM_BASE_URL_FAST = os.environ.get("LLM_BASE_URL_FAST", "")
LLM_API_KEY_FAST = os.environ.get("LLM_API_KEY_FAST", "")

# HTTP 超时（秒）
_HTTP_TIMEOUT = 30


# ---------- 最小合法行程 dict（纯字面量） ----------
# 当 MockClient 自身也挂掉时，这是最终兜底；确保上层永不拿到非法结构
_HARDCODED_MINIMAL_ITINERARY = {
    "origin": "(unknown)",
    "destination": "(unknown)",
    "days": [
        {
            "day": 1,
            "date": "",
            "spots": [
                {"name": "行程生成中，请稍后刷新", "duration_h": 1, "ticket": 0}
            ],
        }
    ],
    "budget_summary": {
        "total": 0,
        "estimated": 0,
        "currency": "CNY",
    },
    "people": 1,
}


# ============================================================
# 客户端接口
# ============================================================
class _BaseClient:
    """真实/模拟客户端的共同抽象——上层只依赖此接口"""

    def call(self, tier: str, origin: str, destination: str,
             days: int, people: int, total_budget: int,
             extra_context: str = "") -> dict:
        raise NotImplementedError


class MockClient(_BaseClient):
    """
    S2 产出，原样保留。
    tier 参数保留占位（S5 RealClient 区分模型质量，Mock 中等价）。
    """

    # S1 spot_pool 原样拷贝（不改）
    _SPOT_POOL = [
        {"name": "宽窄巷子", "duration_h": 3, "ticket": 0},
        {"name": "武侯祠",   "duration_h": 2, "ticket": 55},
        {"name": "锦里",     "duration_h": 2, "ticket": 0},
        {"name": "杜甫草堂", "duration_h": 2, "ticket": 50},
        {"name": "都江堰",   "duration_h": 4, "ticket": 80},
        {"name": "青城山",   "duration_h": 5, "ticket": 100},
        {"name": "熊猫基地", "duration_h": 4, "ticket": 55},
        {"name": "春熙路",   "duration_h": 3, "ticket": 0},
    ]

    def call(self, tier, origin, destination, days, people, total_budget, extra_context=""):
        try:
            return self._build_itinerary(
                tier, origin, destination, days, people, total_budget
            )
        except Exception:
            return self._emergency_fallback(
                origin, destination, days, people, total_budget
            )

    def _build_itinerary(self, tier, origin, destination,
                         days, people, total_budget) -> dict:
        spot_pool = self._SPOT_POOL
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

    def _emergency_fallback(self, origin, destination, days, people, total_budget):
        """Mock 自身挂了时的次兜底：保留业务字段，但每日只有一条占位景点"""
        days_plan = []
        for i in range(max(1, days)):
            days_plan.append({
                "day": i + 1,
                "date": "",
                "spots": [
                    {"name": "行程生成中，请稍后刷新", "duration_h": 1, "ticket": 0}
                ],
            })
        return {
            "origin": origin if origin else "(unknown)",
            "destination": destination if destination else "(unknown)",
            "days": days_plan,
            "budget_summary": {
                "total": total_budget if total_budget else 0,
                "estimated": 0,
                "currency": "CNY",
            },
            "people": people if people else 1,
        }


# ============================================================
# 真实客户端公共基类：持有 _http_post + _parse_json_text
# RealClient（行程生成） 和 _RealGuideClient（导览撰稿） 各自继承并实现 call 逻辑
# ============================================================

# 不可重试的代码错误：直接 raise，不走"重试 2 次"循环
# 这些是本模块自身 bug，重试不会变好（经验 2343764 类型）
_NON_RETRYABLE_ERRORS = (AttributeError, TypeError, NameError, ValueError)


class _BaseRealClient(_BaseClient):
    """RealClient / _RealGuideClient 的共享基类。

    持有 HTTP 请求 + JSON 容错解析两步——两个子类各有自己的 system prompt、
    重试循环和结构校验逻辑。
    """

    def _http_post(self, model, messages, *, include_response_format=True,
                   tier: str = "fast") -> str:
        """标准库 urllib POST 到 LLM 端点，返回原始文本。

        include_response_format=False 时不发送 response_format 字段（导览撰稿等
        自然语言场景：不强约束 JSON，LLM 按 prompt 里的 JSON 指令输出即可）。

        tier 参数（S8.5 新增）：按档选 base_url + api_key。
          - FAST：优先读 LLM_BASE_URL_FAST / LLM_API_KEY_FAST，缺失时回退全局键
          - STRONG：读全局 LLM_BASE_URL / LLM_API_KEY（逐字不动）
        """
        # S8.5：按 tier 选 base_url + api_key（FAST 档可独立 DashScope 端点）
        if tier == "fast":
            base_url = LLM_BASE_URL_FAST or LLM_BASE_URL
            api_key = LLM_API_KEY_FAST or LLM_API_KEY
        else:
            base_url = LLM_BASE_URL
            api_key = LLM_API_KEY

        if not api_key or not base_url:
            raise RuntimeError(
                f"[{tier}] LLM API Key 或 Base URL 未配置 "
                f"(API_KEY={'已配' if api_key else '未配'}, "
                f"BASE_URL={base_url or '未配'})"
            )

        # S8.5：路径拼接智能兼容（用户增强 2：后缀匹配 /v1）
        # 兼容三类 base_url：
        #   - DeepSeek 旧配置（无 /v1）→ 自动追加 /v1
        #   - DeepSeek 新配（带 /v1）  → 只追加 /chat/completions
        #   - DashScope 兼容端点（自带 /compatible-mode/v1）→ 只追加 /chat/completions
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            url = base + "/chat/completions"
        else:
            url = base + "/v1/chat/completions"

        payload_dict = {
            "model": model,
            "messages": messages,
            "temperature": 0.7,
        }
        if include_response_format:
            payload_dict["response_format"] = {"type": "json_object"}

        payload = json.dumps(payload_dict).encode("utf-8")

        req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {e.code}: {err_body[:200]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"网络错误: {e.reason}")
        except TimeoutError:
            raise RuntimeError(f"请求超时（>{_HTTP_TIMEOUT}s）")

        try:
            data = json.loads(body)
            return data["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f"LLM 响应结构非法: {e}; 响应片段: {body[:200]}")

    def _parse_json_text(self, text: str):
        """容错解析：剥离 markdown 围栏 → json.loads。
        返回 dict 或 None（解析失败）。
        """
        # ① 直接尝试原始文本
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # ② 剥离 ```json ... ``` 围栏
        fence_match = re.search(
            r'```(?:json)?\s*([\s\S]*?)\s*```', text, re.IGNORECASE
        )
        if fence_match:
            cleaned = fence_match.group(1).strip()
            try:
                return json.loads(cleaned)
            except json.JSONDecodeError:
                pass

        # ③ 提取第一个 { 到最后一个 } 之间的子串（覆盖 LLM 输出前后有多余文字）
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            sub = text[start:end + 1]
            try:
                return json.loads(sub)
            except json.JSONDecodeError:
                pass

        return None


# ============================================================
# RealClient —— S5 真实 LLM 接入（§4 v1.3.3 JSON 容错解析）
# ============================================================
class RealClient(_BaseRealClient):
    """
    真实 HTTP 调用 + JSON 容错解析三步（§4 v1.3.3）：
      ① 首次 HTTP POST → 剥离 markdown 围栏 → json.loads → 结构校验 → return dict
      ② ① 解析失败 → 重新调用一次 LLM（新 HTTP 请求、新输出）→ 剥离 → json.loads
      ③ 第二次也失败 → raise RuntimeError → 外层降级 Mock

    重试 1 次语义：重新调用 LLM（新 token），不是同一文本重复 parse。
    不可重试的代码错误（AttributeError 等）直接 raise，不走重试循环。
    """

    # LLM system prompt：严格要求输出 JSON，字段结构与 Mock itinerary 一致
    # S7.6：预算估算规则 spec §3.3 逐字对齐 — 让 LLM 提议景点组合时感知预算约束
    _SYSTEM_PROMPT = """你是一位资深旅行规划师。请为用户生成一份天衣无缝的旅行方案。

严格输出 JSON，字段结构如下（不要输出任何 JSON 之外的文字，不要 markdown 围栏）：
{
  "origin": "出发城市",
  "destination": "目的地城市",
  "people": 人数,
  "days": [
    {
      "day": 1,
      "date": "YYYY-MM-DD",
      "spots": [
        {"name": "景点名", "duration_h": 数字小时, "ticket": 数字元}
      ]
    }
  ],
  "budget_summary": {
    "total": 用户给的预算数字,
    "estimated": 可填任意合理数字（最终预算由舟游校验引擎按精确口径计算）,
    "currency": "CNY"
  }
}

预算估算规则（与舟游校验引擎 §3.3 完全同口径，用于你感知预算约束）：
- 门票：按人头 = Σ(每个景点 ticket 单价) × people
- 城际交通：按人头，只计一次往返 = 600 × people
  （⚠️ 此数字与 planner._MOCK_INTERCITY 同源，若后续接入库数据需同步更新）
- 住宿：按房间，末日晚不宿 = ceil(people/2) 间 × 400 × (days-1) 晚
  （⚠️ 此数字与 planner._MOCK_HOTEL_PRICE 同源，若后续接入库数据需同步更新）
- 市内交通：按天定额 = 50 × days（不按人头）
- 餐饮：按人头按天 = 100 × people × days
- estimated = 门票 + 城际 + 住宿 + 市内 + 餐饮
- ⚠️ estimated 字段仅作参考，最终 done 帧预算总额由校验引擎 §3.3 口径累加决定"""

    def call(self, tier, origin, destination, days, people, total_budget, extra_context=""):
        model = LLM_MODEL_STRONG if tier == "strong" else LLM_MODEL_FAST
        user_prompt_parts = [
            f"请为 {people} 人规划从 {origin} 到 {destination} 的 {days} 天行程，"
            f"总预算 ¥{total_budget}。每天安排 2-4 个景点，分布合理不赶路。"
        ]

        # S7 scan 接库：真实景点池拼进 prompt
        if extra_context:
            user_prompt_parts.append(
                f"\n\n【真实景点池（从下方池中选择，禁止池外补充）】\n"
                f"{extra_context}\n\n"
                f"数据约束：你必须且只能从上方「真实景点池」中选择景点。"
                f"不得编造池外不存在的景点或门票/时长等任何字段。"
                f"预算 = Σ(景点 ticket × 人数) + 城际交通 + 市内交通 + 住宿 + 餐饮。"
            )

        user_prompt = "".join(user_prompt_parts)

        messages = [
            {"role": "system", "content": self._SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        # 容错解析三步：最多重试 2 次（首次 + 重试 1 次 = 2 次 HTTP 请求）
        last_error = None
        for attempt in range(2):
            try:
                raw_text = self._http_post(model, messages, tier=tier)
            except _NON_RETRYABLE_ERRORS as e:
                # 不可重试的代码错误：直接 raise，不继续循环（经验 2343764 类型）
                raise RuntimeError(
                    f"RealClient 内部代码错误（不可重试）: "
                    f"{type(e).__name__}: {e}"
                ) from e
            except Exception as e:
                # 可重试的网络/解析错误：标记后 continue 到下一次 attempt
                last_error = f"HTTP/解析错误: {type(e).__name__}: {e}"
                continue

            parsed = self._parse_json_text(raw_text)
            if parsed is not None:
                # 结构校验：必须是 dict 且含 days 数组
                if (isinstance(parsed, dict)
                        and "days" in parsed
                        and isinstance(parsed["days"], list)
                        and len(parsed["days"]) > 0):
                    # 补全缺失的 origin/destination/people（LLM 可能漏填）
                    parsed.setdefault("origin", origin)
                    parsed.setdefault("destination", destination)
                    parsed.setdefault("people", people)
                    # 补全 budget_summary（LLM 可能漏填或 estimated 为 null）
                    bs = parsed.setdefault("budget_summary", {})
                    bs.setdefault("total", total_budget)
                    bs.setdefault("currency", "CNY")
                    if bs.get("estimated") is None:
                        bs["estimated"] = total_budget - 200
                    print(
                        f"[llm_gateway] RealClient attempt={attempt+1} "
                        f"model={model} 成功解析 JSON 并通过结构校验 "
                        f"(days={len(parsed['days'])})",
                        file=sys.stderr,
                    )
                    return parsed
                else:
                    last_error = (
                        f"JSON 解析成功但结构非法: "
                        f"days={'有' if 'days' in parsed else '缺失'}/"
                        f"days类型={type(parsed.get('days')).__name__}"
                    )
            else:
                last_error = "JSON 容错解析失败（剥离 + json.loads 均失败）"

        # 两次都失败 → raise → 外层降级 Mock
        raise RuntimeError(
            f"RealClient JSON 容错解析 2 次均失败 (model={model}): {last_error}"
        )


# ============================================================
# 网关（唯一对外入口）—— S2 原样保留，降级链零改动
# ============================================================
def _get_client() -> _BaseClient:
    if LLM_PROVIDER == "real":
        return RealClient()
    return MockClient()


def call(tier: str, origin: str, destination: str,
         days: int, people: int, total_budget: int,
         extra_context: str = "") -> dict:
    """
    统一入口——上层只调用此函数。

    extra_context（S7 新增）：scan 接库的真实景点池文本。非空时拼进 prompt。
    上层不传时（默认 ""），保持原有行为不变。

    降级链（S2 原样，零改动）：
      外层 try → client.call()
          ├─ RealClient：真实 HTTP + JSON 容错解析
          │   ├─ 成功 → return dict（结构校验通过）
          │   └─ 2 次解析均失败 → raise RuntimeError
          └─ MockClient.call()
              ├─ 成功 → return dict
              └─ 失败 → _emergency_fallback()
      中间层 try → MockClient 降级
          └─ _HARDCODED_MINIMAL_ITINERARY（硬编码字面量兜底）
    """
    client = _get_client()
    try:
        result = client.call(tier, origin, destination, days, people, total_budget, extra_context)
        # 结构校验：必须是 dict 且含 days 数组
        if not isinstance(result, dict) or "days" not in result or not isinstance(result["days"], list):
            raise RuntimeError(f"client 返回结构非法: type={type(result).__name__}")
        return result
    except Exception as e:
        # 外层失败 → 降级 MockClient
        print(
            f"[llm_gateway] tier={tier} provider={LLM_PROVIDER} "
            f"client={type(client).__name__} 失败，降级 Mock: {e}",
            file=sys.stderr,
        )
        try:
            fallback = MockClient().call(
                tier, origin, destination, days, people, total_budget
            )
            if isinstance(fallback, dict) and "days" in fallback:
                return fallback
            raise RuntimeError("MockClient 返回结构非法（降级也挂）")
        except Exception as e2:
            # 极端兜底：硬编码字面量
            print(
                f"[llm_gateway] Mock 降级链路也失败: {e2} → 返回硬编码最小行程",
                file=sys.stderr,
            )
            return dict(_HARDCODED_MINIMAL_ITINERARY)


# ============================================================
# S7：call_guide 独立入口 —— 导览撰稿（中英双语）
# ============================================================
# 三层降级链（与 call() 对称结构）：
#   call_guide()
#     ├─ RealGuideClient（HTTP POST，不发 response_format）
#     │   ├─ 成功 → {"guide_cn":..., "guide_en":...}
#     │   └─ 2 次解析均失败 → raise
#     └─ MockGuideClient（固定样例模板，从 itinerary 抽景点名填）
#         ├─ 成功 → {"guide_cn":..., "guide_en":...}
#         └─ 失败 → _HARDCODED_GUIDE 字面量兜底

_HARDCODED_GUIDE = {
    "guide_cn": "导览词生成暂不可用，请稍后刷新重试。",
    "guide_en": "Guide text generation unavailable, please refresh later.",
}


def _extract_itinerary_text(itinerary: dict) -> str:
    """把 itinerary dict 转成 prompt 可读的精简文本（景点名 + 天数）。"""
    if not isinstance(itinerary, dict):
        return ""
    days = itinerary.get("days", [])
    lines = [f"行程概要：{itinerary.get('destination', '?')}，共 {len(days)} 天"]
    for dp in days:
        day = dp.get("day", "?")
        spots = dp.get("spots", [])
        names = [s.get("name", "?") for s in spots]
        lines.append(f"Day {day}: {' → '.join(names)}")
    return "\n".join(lines)


class _RealGuideClient(_BaseRealClient):
    """导览真实客户端——继承 _BaseRealClient 拿到共享的 _http_post / _parse_json_text。

    不发 response_format（导览是非强约束 JSON 场景，prompt 里的 JSON 指令主导）。
    """

    _GUIDE_SYSTEM_PROMPT = """你是一位资深的中文旅行导览作者，精通双语（中/英）写作。

请为给定行程撰写双语导览词，要求：
1. 按天分段组织内容
2. 逐景点讲述核心亮点、历史背景、参观建议顺序
3. 中文 400-600 字，英文同量，结构与中文版对应
4. 只基于行程列出的景点撰写，禁止编造行程中没有的景点

输出 JSON（不要 markdown 围栏，不要 JSON 之外的文字）：
{
  "guide_cn": "中文导览词...",
  "guide_en": "English guide text..."
}"""

    def call(self, tier, itinerary, destination, **_ignored):
        """导览调用签名：(tier, itinerary, destination)。
        **_ignored 兼容 _BaseClient.call 的 extra_context 参数（基类接口约束）。
        """
        model = LLM_MODEL_STRONG if tier == "strong" else LLM_MODEL_FAST
        itinerary_text = _extract_itinerary_text(itinerary)
        user_prompt = f"请为以下 {destination} 行程撰写双语导览词：\n{itinerary_text}"

        messages = [
            {"role": "system", "content": self._GUIDE_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        # 容错解析：最多 2 次 HTTP 请求
        last_error = None
        for attempt in range(2):
            try:
                raw_text = self._http_post(model, messages, include_response_format=False, tier=tier)
            except _NON_RETRYABLE_ERRORS as e:
                # 不可重试的代码错误：直接 raise，不继续循环
                raise RuntimeError(
                    f"RealGuideClient 内部代码错误（不可重试）: "
                    f"{type(e).__name__}: {e}"
                ) from e
            except Exception as e:
                last_error = f"HTTP/解析错误: {type(e).__name__}: {e}"
                continue

            parsed = self._parse_json_text(raw_text)
            if parsed is not None and isinstance(parsed, dict):
                guide_cn = parsed.get("guide_cn", "")
                guide_en = parsed.get("guide_en", "")
                if guide_cn and guide_en:
                    print(
                        f"[llm_gateway] RealGuideClient attempt={attempt+1} "
                        f"model={model} 导览解析成功 (cn={len(guide_cn)}字, "
                        f"en={len(guide_en)}字)",
                        file=sys.stderr,
                    )
                    return {"guide_cn": guide_cn, "guide_en": guide_en}
                last_error = "JSON 结构合法但缺 guide_cn/guide_en 字段"
            else:
                last_error = f"JSON 容错解析失败"

        raise RuntimeError(
            f"RealGuideClient JSON 容错解析 2 次均失败 (model={model}): {last_error}"
        )


class _MockGuideClient(_BaseClient):
    """导览 Mock 客户端——从 itinerary 抽景点名填固定模板。"""

    def call(self, tier, itinerary, destination):
        try:
            itinerary_text = _extract_itinerary_text(itinerary)
            cn = self._build_cn_guide(destination, itinerary)
            en = self._build_en_guide(destination, itinerary)
            return {"guide_cn": cn, "guide_en": en}
        except Exception:
            return dict(_HARDCODED_GUIDE)

    def _build_cn_guide(self, destination, itinerary):
        days = itinerary.get("days", []) if isinstance(itinerary, dict) else []
        lines = [f"【{destination}导览词】"]
        for dp in days[:5]:   # 最多 5 天
            day = dp.get("day", "?")
            spots = dp.get("spots", [])
            names = [s.get("name", "景点") for s in spots]
            lines.append(f"\nDay {day}：{'、'.join(names)}。建议上午游览前几个经典景点，"
                        f"下午安排购物或休闲，注意预留交通时间。")
        if len(days) > 5:
            lines.append(f"\n（还有 {len(days) - 5} 天行程未列出）")
        return "\n".join(lines)

    def _build_en_guide(self, destination, itinerary):
        days = itinerary.get("days", []) if isinstance(itinerary, dict) else []
        lines = [f"[{destination} English Guide]"]
        for dp in days[:5]:
            day = dp.get("day", "?")
            spots = dp.get("spots", [])
            names = [s.get("name", "Spot") for s in spots]
            lines.append(f"\nDay {day}: {' → '.join(names)}. Recommended to start with "
                        f"classical spots in the morning and leave shopping for the afternoon.")
        if len(days) > 5:
            lines.append(f"\n({len(days) - 5} more days not listed)")
        return "\n".join(lines)


def call_guide(tier: str, itinerary: dict, destination: str) -> dict:
    """导览撰稿统一入口——上层只调用此函数。

    降级链（三层，S2 结构对称）：
      外层 try → RealGuideClient（走 call(tier=fast)，不发 response_format）
          ├─ 成功 → {"guide_cn":..., "guide_en":...}
          └─ 失败 → 降级 MockGuideClient
      中间层 try → MockGuideClient（固定样例，从 itinerary 抽景点名填模板）
          ├─ 成功 → {"guide_cn":..., "guide_en":...}
          └─ 失败 → _HARDCODED_GUIDE 字面量兜底
      极端兜底 → _HARDCODED_GUIDE
    """
    # 导览一律走 FAST 档（deepseek-chat）——自然语言散文足够用
    # 用户传入的 tier 参数保留（兼容未来扩展），但默认走 fast
    effective_tier = "fast" if tier != "strong" else "fast"

    # 决定用真实还是 Mock GuideClient（走 _get_client 同 LLM_PROVIDER 判断）
    real_guide = _RealGuideClient()
    mock_guide = _MockGuideClient()

    if LLM_PROVIDER == "real":
        primary = real_guide
        fallback = mock_guide
    else:
        primary = mock_guide
        fallback = mock_guide   # Mock 模式下直接走 MockGuideClient

    try:
        result = primary.call(effective_tier, itinerary, destination)
        if (isinstance(result, dict)
                and result.get("guide_cn")
                and result.get("guide_en")):
            return result
        raise RuntimeError("GuideClient 返回结构非法")
    except Exception as e:
        print(
            f"[llm_gateway] call_guide tier={tier} provider={LLM_PROVIDER} "
            f"primary={type(primary).__name__} 失败，降级 Mock: {e}",
            file=sys.stderr,
        )
        try:
            result = fallback.call(effective_tier, itinerary, destination)
            if (isinstance(result, dict)
                    and result.get("guide_cn")
                    and result.get("guide_en")):
                return result
            raise RuntimeError("MockGuideClient 也返回结构非法")
        except Exception as e2:
            print(
                f"[llm_gateway] call_guide Mock 降级也失败: {e2} → 返回字面量兜底",
                file=sys.stderr,
            )
            return dict(_HARDCODED_GUIDE)

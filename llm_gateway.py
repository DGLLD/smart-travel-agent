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
             days: int, people: int, total_budget: int) -> dict:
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

    def call(self, tier, origin, destination, days, people, total_budget):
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
# RealClient —— S5 真实 LLM 接入（§4 v1.3.3 JSON 容错解析）
# ============================================================
class RealClient(_BaseClient):
    """
    真实 HTTP 调用 + JSON 容错解析三步（§4 v1.3.3）：
      ① 首次 HTTP POST → 剥离 markdown 围栏 → json.loads → 结构校验 → return dict
      ② ① 解析失败 → 重新调用一次 LLM（新 HTTP 请求、新输出）→ 剥离 → json.loads
      ③ 第二次也失败 → raise RuntimeError → 外层降级 Mock

    重试 1 次语义：重新调用 LLM（新 token），不是同一文本重复 parse。
    """

    # LLM system prompt：严格要求输出 JSON，字段结构与 Mock itinerary 一致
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
    "estimated": 估算总花费（数字，含所有景点门票 + 餐饮 + 住宿 + 城际交通 + 市内交通）,
    "currency": "CNY"
  }
}

估算规则（estimated 必须尽量真实）：
- 市内交通 50 元/天/团，餐饮 100 元/人/天
- 酒店按 400 元/晚估算（行程中途住宿 1-6 晚）
- 城际往返票按出发日景点前先加进去（600 元/人，只计一次）
- 景点 ticket 字段直接填实际门票单价（元/人）
- 所有合计：estimated = 城际 + Σ景点门票×人数 + 餐饮 + 市内交通 + 住宿"""

    def call(self, tier, origin, destination, days, people, total_budget):
        model = LLM_MODEL_STRONG if tier == "strong" else LLM_MODEL_FAST
        user_prompt = (
            f"请为 {people} 人规划从 {origin} 到 {destination} 的 {days} 天行程，"
            f"总预算 ¥{total_budget}。每天安排 2-4 个景点，分布合理不赶路。"
        )

        messages = [
            {"role": "system", "content": self._SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        # 容错解析三步：最多重试 2 次（首次 + 重试 1 次 = 2 次 HTTP 请求）
        last_error = None
        for attempt in range(2):
            try:
                raw_text = self._http_post(model, messages)
            except Exception as e:
                last_error = f"HTTP 请求失败: {e}"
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

    # ---------- 内部方法 ----------

    def _http_post(self, model, messages) -> str:
        """标准库 urllib POST 到 LLM 端点，返回原始文本。"""
        if not LLM_API_KEY or not LLM_BASE_URL:
            raise RuntimeError(
                "LLM_API_KEY 或 LLM_BASE_URL 未配置 "
                f"(API_KEY={'已配' if LLM_API_KEY else '未配'}, "
                f"BASE_URL={LLM_BASE_URL or '未配'})"
            )

        url = LLM_BASE_URL.rstrip("/") + "/v1/chat/completions"
        payload = json.dumps({
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},  # DeepSeek 兼容项（§4 注）
            "temperature": 0.7,
        }).encode("utf-8")

        req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={
                "Authorization": f"Bearer {LLM_API_KEY}",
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
# 网关（唯一对外入口）—— S2 原样保留，降级链零改动
# ============================================================
def _get_client() -> _BaseClient:
    if LLM_PROVIDER == "real":
        return RealClient()
    return MockClient()


def call(tier: str, origin: str, destination: str,
         days: int, people: int, total_budget: int) -> dict:
    """
    统一入口——上层只调用此函数。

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
        result = client.call(tier, origin, destination, days, people, total_budget)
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

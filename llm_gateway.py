"""
舟游 · LLM 封装层（S2 产出）

职责：
1. 统一入口 call(tier, ...) —— 上层只调用这一个函数
2. FAST / STRONG 双档路由（tier 参数透传到客户端）
3. 任何失败（真实客户端抛错、Mock 自身异常、返回结构非法）
   都自动降级 Mock，上层节点不感知用的是哪档/是否已降级
4. 永不抛异常到上层——极端情况返回硬编码最小合法行程 dict

⚠️ S2 硬性约束：
- 一律 Mock；RealClient 是占位，故意 raise NotImplementedError 以触发降级路径
- 不 import 任何付费 LLM SDK（openai / httpx / litellm ...）
- 不读 .env（S5 真实接入时再加）
"""
from __future__ import annotations

import sys

# ---------- 配置 ----------
# 切换 Mock/真实客户端：仅改这里，上层代码零改动
LLM_PROVIDER = "mock"   # "mock" | "real"

# FAST/STRONG 双档预留（S5 注入真实 API 时在此处填模型名）
LLM_TIER_FAST = "mock-fast"
LLM_TIER_STRONG = "mock-strong"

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


# ---------- 客户端接口 ----------
class _BaseClient:
    """真实/模拟客户端的共同抽象——上层只依赖此接口"""

    def call(self, tier: str, origin: str, destination: str,
             days: int, people: int, total_budget: int) -> dict:
        raise NotImplementedError


class MockClient(_BaseClient):
    """
    S2 唯一启用的客户端。
    行程生成逻辑直接搬 S1 _fake_itinerary，避免引入新假数据。
    tier 参数保留占位（S5 真实接入时区分模型质量）。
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
        # tier 在 Mock 中等价；此处保留以备 S5 扩展
        try:
            return self._build_itinerary(
                tier, origin, destination, days, people, total_budget
            )
        except Exception:
            # Mock 自身挂了 → 返回极简占位行程（不是硬编码字面量，
            # 因为仍保留 origin/destination/days 等语义字段）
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


class RealClient(_BaseClient):
    """
    真实客户端占位：S2 调用即 raise，强制触发自动降级路径。
    S5 领取里程碑后，由人工注入 .env 中的 API_KEY 再落地真实 HTTP 调用。
    """

    def call(self, tier, origin, destination, days, people, total_budget):
        raise NotImplementedError(
            "RealClient: 真实 LLM 未启用 —— 请在 .env 注入 LLM_API_KEY + LLM_BASE_URL "
            "并切换 LLM_PROVIDER='real'（当前为 S2 阶段，一律走 Mock）"
        )


# ---------- 网关（唯一对外入口） ----------
def _get_client() -> _BaseClient:
    if LLM_PROVIDER == "real":
        return RealClient()
    return MockClient()


def call(tier: str, origin: str, destination: str,
         days: int, people: int, total_budget: int) -> dict:
    """
    统一入口——上层只调用此函数。

    - tier: "fast" | "strong"（FAST/STRONG 双档路由）
    - 任何失败（真实客户端抛错、Mock 自身异常、返回结构非法）
      都自动降级 Mock，上层节点不感知
    - 永不抛异常到上层：外层先 try，except 再 try 降级 MockClient；
      降级也挂了则返回硬编码最小合法行程字面量
    """
    client = _get_client()
    try:
        result = client.call(tier, origin, destination, days, people, total_budget)
        # 结构校验：必须是 dict 且含 days 数组（与 SSE done 事件的 msg 契约一致）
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
            # 修正①：降级调用再包一层 try/except
            fallback = MockClient().call(
                tier, origin, destination, days, people, total_budget
            )
            if isinstance(fallback, dict) and "days" in fallback:
                return fallback
            raise RuntimeError("MockClient 返回结构非法（降级也挂）")
        except Exception as e2:
            # 极端兜底：硬编码字面量，任何 Python 运行时错误也不会破
            print(
                f"[llm_gateway] Mock 降级链路也失败: {e2} → 返回硬编码最小行程",
                file=sys.stderr,
            )
            return dict(_HARDCODED_MINIMAL_ITINERARY)  # dict() 浅拷贝避免外部污染

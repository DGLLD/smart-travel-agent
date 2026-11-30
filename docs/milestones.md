# 舟游 · 施工日志（milestones）

> 使用规则：
> 1. 每完成一个 S 编号，由 AI 按下方模板追加一节
> 2. 四要素为 AI 强制输出（见 spec §0 第 3 条），人工验收后方可入库
> 3. "踩坑 → 学到"是本文件的核心价值，面试叙事素材的产地
> 4. 只记录真实完成并验证通过的内容，禁止预填、禁止打钩未验证的里程碑

---

## 记录模板（AI 每次照此结构追加，不得增删字段）

## S<x>（D<x>）：<一句话标题>

**四要素设计说明**

- **解决了什么问题**：
- **怎么实现的**：（关键机制，禁止复述代码）
- **代价是什么**：（性能/复杂度/取舍了什么）
- **怎么验证**：（人工可执行的验证步骤）

**踩坑 → 学到**

- （踩了什么坑 → 得出什么规律，没有则写"无"）

---

<!-- 真实记录从这条分隔线以下开始追加 -->

---

## S1（D1）：SSE 骨架（假数据）

**四要素设计说明**

- **解决了什么问题**：给舟游 AI 旅行规划系统打通了 SSE 流式骨架 + 参数校验两条硬规则——让前后端按 §3.1 SSE 契约通信、非法参数直接返回 HTTP 400 不进入 SSE 流
- **怎么实现的**：Flask Response Generator + `time.sleep(0.6)` 模拟慢流；前端 EventSource + `es.close()`/`onerror` 双防御；`validate_params` 在进入流式前先做 5 项必填 + 3 项整数解析 + 3 项边界校验，校验失败直接返回 400 JSON 不走 SSE
- **代价是什么**：4 条事件 key 名（init/compose/budget/done）固定写死，S2~S4 换真数据时后端可能调整；Flask debug=True 有 reloader 子进程残留风险（开发阶段注意）；无 streaming token 事件（S1 假数据阶段不需要打字机 token 流）
- **怎么验证**：(1) curl `/api/stream?...` 看响应头 text/event-stream + X-Accel-Buffering: no + Cache-Control: no-cache，正好 4 条 data: 帧且 key 顺序 init→compose→budget→done；(2) 浏览器提交表单看进度条 0→30→60→90→100 + 打字机逐字渲染 + 结果卡 Day 1~5 中文正常；(3) days=9 / 缺 people / days=abc 三种场景都返回 HTTP 400 + `{"key":"plan","status":"error","msg":"具体原因"}` + 红色错误提示框

**踩坑 → 学到**

- **坑 1**：前端 `URLSearchParams.append(key, encodeURIComponent(v))` 导致双重编码——URLSearchParams 本身会对值做 encodeURIComponent，再手动编码一次中文就变成 `%E6%9D%AD...`（百分号被再次编码），服务端收到的 origin 是乱码字符串，结果卡直接显示乱码。→ **规律：URLSearchParams 内置编码已满足中文安全进入 query string 的需求，禁止对 append 的值再次手动 encodeURIComponent**。
- **坑 2**：Flask debug=True 的 reloader 会 fork 一个子进程（实际监听端口的是子进程），StopCommand 只杀主进程，子进程残留并加载旧版 app.py 继续监听 5000 端口——导致 curl 收到的事件序列完全不是最新代码产出的（甚至有 hello 事件、status 字段是数字不是字符串）。→ **规律：Windows 开发 Flask 时，切换代码版本后必须 `netstat -ano | findstr ":port"` 找到 LISTENING PID 然后 taskkill，不能只 stop 主 shell**。
- **坑 3**：EventSource 收到 HTTP 400 时只触发 onerror 回调，收不到响应体内容；如果 onerror 里不先 `es.close()`，EventSource 默认会每 3 秒自动重连一次，形成"400→重连→400"风暴。→ **规律：EventSource.onerror 必须先 close()，再 fetch(url) 补取错误消息并展示**。

---

## S2（D2）：LLM 封装层（Mock 客户端 + FAST/STRONG 路由接口）

**四要素设计说明**

- **解决了什么问题**：把 S1 硬编码在 `_fake_itinerary()` 里的行程生成逻辑抽出来装进独立的 LLM 封装层 `llm_gateway.py`——让上层（generate_stream、S3/S4 状态机节点等）从此以后只依赖 `llm_gateway.call(tier, ...)` 这一个统一入口，完全不知道底下是 Mock 还是真实 LLM、FAST 档还是 STRONG 档、是否已经悄悄降级
- **怎么实现的**：三层壳套一条路径——`call(tier, ...)` 是唯一对外函数，外层 try 任何异常（客户端抛错/返回结构非法/JSON 缺失 days）都降级为 MockClient().call(...)；降级调用再包一个 try/except，Mock 自身也炸就返回硬编码字面量 `_HARDCODED_MINIMAL_ITINERARY`；MockClient 内部 _build_itinerary 抛 → _emergency_fallback 次兜底（保留业务字段的极简行程）。Mock 直接搬 S1 的 spot_pool（零新假数据）；RealClient 故意 raise NotImplementedError 作为"真实 API 调用"的接口占位——S5 注入 API_KEY 时只动这一个类 + 读 .env 的逻辑，其他任何文件一行不改。配置开关 LLM_PROVIDER = "mock" | "real"，**切换仅改这 1 行**（验收标准 1）
- **代价是什么**：多 1 个文件（llm_gateway.py ~220 行），app.py 只多一行 import + 一处调用替换；双 try/except + 硬编码字面量这层兜底平时不会触发，但必须存在才能保证"永不抛异常到上层"的极端安全；RealClient 目前是空壳占位，S5 才能落地真实 HTTP 调用；MockClient 内部 FAST/STRONG 两档目前等价（同一套 spot_pool），S5 真实接入时才会分模型质量；零额外依赖（零 pip install，无 .env，无额外配置文件）
- **怎么验证**：(1) 浏览器表单提交（默认 Mock）→ Network 面板 stream 请求 200 / Type=eventsource / ~1.8s，EventStream 面板核对 4 条 SSE 帧逐条到达：init→compose→budget→done 顺序一致、每条均为 {"key","status","msg"} 三字段，done 的 status=result 且 msg 为 5 天合法行程 JSON（V1，人工验证）；(2) 改 LLM_PROVIDER="real" 重启 → 浏览器再提交：页面效果与 Mock 完全一致（上层无感知），终端 stderr 打出 `[llm_gateway] tier=fast provider=real client=RealClient 失败，降级 Mock`（V2，同时覆盖"切换仅改配置 + 失败自动降级"两条验收标准）；还原 "mock" 重启复测通过，降级日志正确缺席（证明降级仅在失败时触发）；(3) python 直接 monkey-patch MockClient._build_itinerary 和 _emergency_fallback 都抛 RuntimeError 触发双 try/except → 走到硬编码字面量 `_HARDCODED_MINIMAL_ITINERARY` 兜底返回合法 dict（V4，stderr 两级降级日志全打）；(4) 非法参数 days=9 / 缺 people → HTTP 400 + §X 规范 JSON + 前端红色错误提示框（V5，确认 S2 未破 S1 的 400 规则）；(5) 浏览器访问 http://127.0.0.1:5000/ 提交表单 → 进度条 0→100、打字机逐字渲染、结果卡正常出杭州→成都 5 天行程（V6，确认 S2 对前端零回归，人工验证）

**踩坑 → 学到**

- **坑 1**（S1 遗留）：Flask debug=True 的 stat reloader 在 Windows 上可能产生残留子进程。这次 V2 切 LLM_PROVIDER 时 stat reloader **确实正确检测到文件变更并重启**——但 StopCommand 只杀主进程，reloader 子进程可能残留旧代码监听端口。→ **规律：Windows 开发 Flask 时，切换版本/改配置后，必须显式 `Get-Process python | Stop-Process -Force` 然后 `netstat -ano | findstr ":port"` 确认端口干净，才能起新进程**（S1 坑 2 规律的强化：stat reloader 的检测能力 ≠ 进程清理能力）
- **坑 2**：PowerShell 5 的 `curl` 是 `Invoke-WebRequest` 别名，`-H` 参数格式（`"Key: Value"` 字符串）跟 curl.exe 完全不同，直接 `curl -sN -H "Accept: text/event-stream"` 报 `CannotConvertArgumentNoMessage`。→ **规律：在 Windows PowerShell 5 里测 HTTP 必须显式写 `curl.exe` 全名，别依赖 `curl` 别名**（否则踩坑还以为是 Flask 路由问题，其实是 PowerShell 别名问题）
- **坑 3**（设计侧）："客户端内部异常"这种不可能从外部触发的路径，靠改源码 + Flask stat reloader 自动重启来触发，恢复时又得重启——比 monkey-patch 方法抛 RuntimeError 麻烦得多且容易漏恢复。→ **规律：测"Mock 自身异常""真实 LLM 超时"这类降级路径，用 `unittest.mock.patch` 或 Python 直接 monkey-patch 临时替换目标方法抛异常，测试完在 finally 里恢复——比改源码 + 重启 Flask 干净、可重复**

---

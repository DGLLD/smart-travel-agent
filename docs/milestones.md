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

## S3（D3）：校验引擎 + pytest 单测

**四要素设计说明**

- **解决了什么问题**：把 LLM 行程输出装进确定性的代码校验里 —— 用纯 Python 三规则（预算/时间碰撞/路线可行）判定 LLM propose 的行程是否可执行，为 S4 状态机编排提供机读的 pass/fail 信号与失败明细（§1 核心目标"模型 propose，代码 dispose"的第一块实装）
- **怎么实现的**：validator.py 是零 LLM 依赖的纯 Python 模块 —— 三个独立规则函数（check_budget / check_time_conflict / check_route_feasibility）各返回结构化 dict，总入口 validate_itinerary 串联后返回 ValidationResult dataclass。§3.3 口径数字全部固化为命名常量（DAILY_LOCAL_TRANSPORT=50, DAILY_FOOD_PER_PERSON=100），代码与 spec 数字逐字对齐（§3.3 末注铁律）。规则 B 碰撞判定采用修正后公式 `(start_j - 30) < end_i`（去除 `AND start_j > start_i`），同时开演必撞。规则 C 用 Haversine 公式算单日景点两两最大直线距离 × 3 min/km（人工拍板的换算系数），阈值 240 min。test_validator.py 60 条计数用例（40 错 + 20 正）按 A/B/C 三规则分组 + 基线公共参数构造，每条推导基于完整算式；另附 4 条独立结构断言（城际只计一次 × 1、常量与 spec 一致 × 1、规则 C 边界精确值 monkeypatch × 2）
- **代价是什么**：2 个新文件（~290 行引擎 + ~490 行测试），app.py/llm_gateway.py 零侵入；§3.3 口径与规则 C 换算系数均固化为代码常量，后续 spec 更新需同步改代码（这是 §3.3 末注要求的正约束，不是额外代价）；规则 C 换算系数未补入 spec 正文（按人工决定）
- **怎么验证**：(1) 仓库根目录 `python -m pytest -v` 连续运行两次 —— 均 64 passed、0 failed、数字一致（满足"一行命令可重复运行"验收）；(2) 人工抽查 40 错例全部检出 → 检出率 100%，20 正例零误报 → 误报率 0%（§6 S3 行产出数字）；(3) 确认 validator.py 无任何 import llm_gateway / flask / requests → 零 LLM 依赖（§2 铁律）；(4) git status 确认 app.py / llm_gateway.py / templates/index.html 无任何改动（§4 裁决）；(5) pytest 版本 9.2.0 记录；(6) V1–V10 自测点全部通过（含 C-P01 边界内侧坐标 + 新增 2 条 monkeypatch 边界断言精确锁死 `>` 语义）

**实测数字**：pytest 9.2.0，40/40 检出（100%），0/20 误报（0%），独立断言 4 条（monkeypatch 边界 × 2 + 城际只计一次 × 1 + 常量一致性 × 1），总计 64 passed / 0 failed

**踩坑 → 学到**

- **坑 1**：规则 C 测试用例的经纬度坐标用简单 lng 差近似（以为 1°=111 km），但纬度 30° 处 cos(30°)≈0.866 折减，实际 1°≈96.41 km —— 导致 4 条"应超 240 min"的错例全部通过。→ **规律：测 Haversine / 球面距离时，必须用目标纬度处的实际换算系数，别用赤道 111 km/° 简化；写测试前先用验证函数算一遍精确距离，再填坐标**。可用 `python -c "from validator import _haversine_km; ..."` 快速得到精确坐标。
- **坑 2**：人工首次提交的规则 B 伪代码有漏判（start_j == start_i 时 AND start_j > start_i 恒假），必须由第二人复核规则才能发现。→ **规律：判定逻辑的"同时发生""恰好相等"这类边界，写伪代码时极易漏掉，写完后必须做"反向思维"——如果两个对象完全相同（时间/坐标/数值），判定还能触发吗？能的话就对**。
- **坑 3**：测试代码中把引擎常量（DAILY_FOOD=1000, DAILY_LOCAL_TRANSPORT=500）作为测试输入来"构造失败用例"，违反了 §3.3 末注"禁止代码与口径不一致" —— 常量应该是引擎的固有属性，不是用例的可变输入。→ **规律：测试用例应通过业务输入（ticket/days/people/total_budget）构造边界，通过改常量构造失败是"污染被测对象的内部状态"，不是真测试；一旦引擎常量被改了，所有用例的推导基线全崩**。
- **坑 4**：C-P01 边界正例意图测"恰等 240 min 应通过（> 语义）"，但坐标 lng=100.72 按赤道因子算的 80 km 实际在 lat30 只有 ≈69.4 km → 208 min，边界语义完全没被测试保护。→ **规律：浮点坐标凑不出精确边界值，边界语义（> vs ≥）必须用 monkeypatch 锁死被测函数（这里是 `validator._haversine_km`），让它返回精确值，才能精确覆盖 > / ≥ 的分支差异；不要指望坐标手工凑对，用 monkeypatch**。

---

## S4（D4）：状态机编排（5 节点 + 条件回退 ≤3 次）

**四要素设计说明**

- **解决了什么问题**：把"校验引擎是纯函数"这个孤立组件装进 LangGraph StateGraph 五节点状态机里——init 后先路由判定（days 越界走 ask/clarify 追问卡，不浪费后续节点算力），合法参数才走 init→scan→rank→pick_day→compose→done 主管线；error 通道在 S3 埋好的钩子上**实际接线完成**（技术故障 → `key=technical_failure, status=error`，前端红色错误箱），与业务无解（`key=no_solution, status=result`，前端"无法规划"卡）严格分流，两者均 `es.close()` 但语义完全不同。回退计数锁死 3 次——校验失败 3 轮后强制吐出 `no_solution`，不允许无限重试
- **怎么实现的**：三层协作——(1) `planner.py` 是核心：LangGraph 1.2.24 StateGraph + TypedDict State + `Annotated[list, operator.add]` reducer（LangGraph 多节点 list 字段累积的标准写法，否则前序 processing 事件会被覆盖），5 节点均为纯函数（输入 State dict → 返回增量 update dict），SSE 发帧逻辑集中在 `run()` 里逐 step 取 `sse_events` 发出，节点内部零 SSE 代码；三个条件边 router（`route_after_init` / `route_after_scan` / `route_after_pick_day`）负责 ask/error/compose/retry/no_solution 五分叉，回退是 `path="retry"` → 路由回 scan 重调 `llm_gateway.call()`；(2) `app.py` `validate_params` days 越界放行（不再 400），其余 400 规则保持不变（people 缺失/非整数/<1、origin/destination 长度超限、total_budget 非整数仍 HTTP 400 不进 SSE）；(3) `templates/index.html` 三处微调——days 删 `min/max`（浏览器原生校验会拦截 days=9，导致后端 ask 流程永远触达）、people 删 `required` + JS submit 层空值补 `"1"`（§3.2 "缺省按 1"表单端落地）、SSE onmessage 新增 ask/no_solution/error 三个分支各触发 `es.close()`
- **代价是什么**：新增 planner.py ~260 行（含 dict→DailyPlan 转换层、LangGraph 图构建、run() 入口）；LangGraph 引入约 32 个新依赖（`pip show langgraph` 显示 requires: langchain-core, langgraph-checkpoint, langgraph-prebuilt, langgraph-sdk, pydantic, xxhash —— 间接依赖约 26 个，总体积 ~50 MB），**§5 合规**（非 ORM/前端框架/向量库三类禁止项）；前端遗留小瑕疵（见下）；scan 节点的 processing 事件在 LLM 调用**完成后**才发出（节点式 emit 的固有取舍，事件顺序正确即可）
- **怎么验证**：(1) `python -m pytest -v` → **64 passed / 0 failed**（校验引擎零改动，基线不破）；(2) curl `origin=hz&destination=cd&days=5&people=2&total_budget=1` → 实测 11 帧（人工逐帧核对，原文见下方"实测证据"）：init→scan→rank→pick_day(第 1 次回退：预算超支 总计 4990 > 预算 1)→scan→rank→pick_day(第 2 次回退)→scan→rank→pick_day(第 3 次回退)→result/no_solution（"已尝试 3 次仍无法满足约束…请调整预算（当前 ¥1）…"）——回退恰好 3 次后强制终止，走 result 通道而非 error，验收标准核心达成；(3) curl days=9 → 仅 1 帧 ask/clarify 立即终止（route_after_init 第一帧拦截，不白跑 scan/rank）；(4) curl people=abc → HTTP 400 + `{"key":"plan","status":"error","msg":"people 必须是整数"}`（400 规则未破）；(5) 浏览器 days=9 提交 → 第一帧 ask/clarify + 追问卡弹出 + 提交按钮解锁 + 修改 days=5 重提走通 done；(6) 浏览器 people 留空 + budget=8000 → 正常渲染结果卡（JS 补默认 1 生效，杭州→成都 5 天行程）；(7) 技术故障注入：`llm_gateway.call` 故意抛 RuntimeError → curl 收到 error/technical_failure，页面红色错误箱（与 no_solution 的"无法规划"卡严格区分）；还原后正常预算用例仍走通 done

**实测证据（人工 2026-12-02 00:15，curl.exe 逐帧原文）**

命令：`curl.exe -sN "http://127.0.0.1:5000/api/stream?origin=hz&destination=cd&days=5&people=2&total_budget=1"`

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "pick_day", "msg": "第 1 次回退 ：预算超支: 总计 4990 > 预算 1"}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "pick_day", "msg": "第 2 次回退 ：预算超支: 总计 4990 > 预算 1"}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "pick_day", "msg": "第 3 次回退 ：预算超支: 总计 4990 > 预算 1"}

data: {"status": "result", "key": "no_solution", "msg": "已尝试 3 次仍无法满足约束（最近失败：预算超支: 总计 4990 > 预算 1）。请调整预算（当前 ¥1）或天数/人数后重试。"}
```

核对结论：11 帧序列与验证(2)声称一致；回退恰好 3 次（≤3 上限）；no_solution 走 result 通道（status=result），与 error 通道严格分流；无 done 帧。

**踩坑 → 学到**

- **坑 1**（前端拦截）：HTML `<input type="number" min="1" max="7">` 的浏览器原生校验会在表单提交前直接拦截 days=9，`required` 会拦截 people 空值——后端 `route_after_init` 和 JS `people || "1"` 的逻辑全部躺在代码里永远触达不了。→ **规律：后端负责业务语义校验（days 1-7 是业务规则），前端 input 的 min/max/required 只能做纯格式约束（类型/长度），不能锁死业务取值范围——否则后端 ask 追问卡、前端空值补默认这类"后端可控"的优雅降级路径会被浏览器硬拦截，只能改成硬弹原生校验提示。表单端 min/max/required 应只设不影响 SSE 事件语义的范围，业务合法性交给后端 + SSE ask 通道处理**
- **坑 2**（LangGraph reducer）：LangGraph State 里 list 字段的默认 update 行为是**整列表覆盖**（`state["sse_events"]` 变成节点 return 的新 list），不是追加。如果 5 个节点都 `return {"sse_events": [新事件]}`，最后只有最后一个节点的事件能留存。→ **规律：LangGraph 多节点累积字段（事件流、日志、并行分支合并）必须用 `Annotated[list, operator.add]` 声明 reducer——这是 LangGraph 文档里"Standard State Updates"章节的核心写法，别凭直觉写 list 默认值**
- **坑 3**（注入测试请求的双重合法性）：要测 error 通道 `technical_failure`，得先让请求**合法进入管线**（否则 validate_params 在 Flask 层就返回 400，根本走不到 scan 节点的 try/except）。`people=abc`、`days=9` 这种"故意非法"的请求只能测 400 和 ask 通道，测不到 error。→ **规律：测 error 通道这种"管线内部故障"，必须用合法参数绕过 Flask 层的 400 拦截，然后在模块级网关入口 `call()` 内临时插入 raise 并保存，由 Flask debug reloader 自动重载使注入生效；测毕 `git checkout -- llm_gateway.py` 还原复测**（monkey-patch 是 S2 降级路径测试用过的方法，可保留为补充说明，但不得写成本次 S4 验证(7) 的实际手段——本次实际手段为文件注入 + reloader 热重载）

**遗留小项（留 S8）**

1. 进度状态行多条 msg 字符叠加显示成乱码（打字机实现问题）
2. Mock 日期跳天（Day1=12-02 / Day2=12-04，S1 遗留）
3. milestones S3 节"实测数字"行与模板轻微出入（S3 遗留）
4. 规则 C 系数 3.0 是否入 spec 待人工定（S3 遗留）

---

## S5：真实 LLM 接入 + 模块一贯通

**四要素设计说明**

- **解决了什么问题**：把 S2 产出的 `llm_gateway.py` 从"Mock only 占位"落地为真实可调用——RealClient 通过 urllib.request 调 DeepSeek chat/completions 端点，配合 §4 v1.3.3 要求的三层 JSON 容错解析（直接 parse → 剥离 markdown 围栏 → 提取首尾大括号子串，外加 HTTP 失败重试 1 次），让 planner 的 scan 节点从"Mock 行程"拿到"真实 LLM 生成的行程"，校验引擎据此判定预算可行性——模块一端到端（真实输入 → SSE 流式 → 校验 → done/no_solution）贯通。同时补全 .env / .gitignore / .env.example 的 Key 注入链，LLM_PROVIDER 切换从硬编码改为环境变量读取（默认 mock），.env 变更必须重启 Flask 生效（Werkzeug reloader 不监控 .env）。整个过程验证了 S2 设计的降级链三层结构（RealClient → MockClient → 硬编码字面量）在 401 鉴权失败、Key 无效两种故障场景下均能自动兜回 Mock 行程，用户无感知。
- **怎么实现的**：`llm_gateway.py` 新增约 180 行，保留 S2 原有外层 `call()` / `_get_client()` / `MockClient` / 三层降级结构**零改动**，只扩展两个点：(1) 模块级新增 `_load_dotenv()`（6 行正则手动解析，零依赖），LLM_PROVIDER 从 `os.environ.get("LLM_PROVIDER", "mock")` 读取，Fast/Strong 双档模型名、API Key、Base URL 全部从 .env 读取；(2) 新增 `RealClient` 类，`call()` 方法走 `urllib.request.Request` + `urlopen` POST 到 `{LLM_BASE_URL}/v1/chat/completions`，body 带 `response_format: {"type": "json_object"}`（DeepSeek 兼容），系统 prompt 严格要求输出与 Mock 行程相同的字段结构（保证 planner 的 dict→DailyPlan 转换层零改动），HTTP 超时 30s，成功后返回前做结构校验（days 必须是非空 list，缺字段自动用入参补全）。JSON 容错解析三步封装在 `_parse_json_text()` 内；HTTP 或解析失败共用"最多 2 次 HTTP 请求"上限，单次 HTTP 响应经三步容错解析（直接 parse / 剥围栏 / 首尾大括号提取）均失败记为该次失败，两次均失败才 raise RuntimeError 走降级链。HTTP 层（401、超时、网络错误、响应结构非法）直接抛 RuntimeError，不触发"解析失败重试 1 次"语义——401 这种认证失败重试无意义。
- **代价是什么**：新增 .env.example 6 行模板（含 DeepSeek 注释示例，占位符不预填真实值）；零新增 pip 依赖（HTTP 用 urllib.request，.env 手动正则解析）；RealClient 约 180 行（含 JSON 容错解析、HTTP 层、Prompt 系统提示）；**两次 API Key 随截图明文暴露已作废轮换**（安全代价，见踩坑）；进度行多条 msg 叠加乱码（S4 遗留项，本次未触达）；Mock 日期跳天（Day1=12-02 / Day2=12-04，S1 遗留）。
- **怎么验证**：(1) `python -m pytest -q` → **64 passed in 0.40s**（校验引擎零改动，基线不破）；(2) **真实 LLM 贯通**：provider=real + budget=8000 → 终端 `[llm_gateway] RealClient attempt=1 model=deepseek-chat 成功解析 JSON 并通过结构校验 (days=3)`；EventStream 5 帧 init→scan→rank→compose→done，页面渲染真实行程（人民公园/天府广场/2025-06-10）；(3) **无解回退 11 帧 no_solution**：budget=1 → 终端 3 条 `attempt=1 成功` 日志（每轮回退各调一次真实 LLM，无降级字样）→ 终帧 `{"status":"result","key":"no_solution"}`（"已尝试 3 次仍无法满足约束（最近失败：预算超支: 总计 3060 > 预算 1）"），走 result 通道而非 error；(4) **401 自动降级**：注入假 Key sk-invalid-fake-key + 重启 Flask → 终端 `[llm_gateway] client=RealClient 失败，降级 Mock: ... HTTP 401 ...`，EventStream 仍走 5 帧到 done，页面渲染 Mock 行程（宽窄巷子+锦里），用户无感知；(5) **还原与切换**：还原真 Key → RealClient attempt=1 成功 (days=5)，真 LLM 独有内容恢复；切 LLM_PROVIDER=mock → 终端无 RealClient 日志，1 秒内出 Mock 行程；(6) **days=9 ask 追问闭环**：单帧 `{"status":"ask","key":"clarify","msg":"天数 9 超出有效范围 1-7，请重新指定"}` → 追问卡弹出 → 改 3 后 5 帧 done（越界在进 LLM 前被 route_after_init 拦截，S4 逻辑零改动回归通过）；(7) **people=abc 400 契约**：F12 Status 400 + Content-Type application/json；响应 `{"key": "plan", "status": "error", "msg": "people 必须是整数"}`（§X 契约，服务端第二道防线）。

**真实链路 SSE 帧序原文（18:51，curl.exe -N，新 Key 首次实测调通，如实留痕 LLM 原始输出）**

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}
data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}
data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}
data: {"status": "processing", "key": "compose", "msg": "整合最终行程中..."}
data: {"status": "result", "key": "done", "msg": {"origin": "杭州", "destination": "成都", "people": 2, "days": [{"day": 1, "date": "2025-04-10", "spots": [{"name": "宽窄巷子", "duration_h": 2, "ticket": 0}, {"name": "人民公园", "duration_h": 1.5, "ticket": 0}, {"name": "锦里", "duration_h": 2, "ticket": 0}]}, {"day": 2, "date": "2025-04-11", "spots": [{"name": "成都大熊猫繁育研究基地", "duration_h": 3, "ticket": 55}, {"name": "武侯祠", "duration_h": 1.5, "ticket": 50}, {"name": "春熙 路", "duration_h": 2, "ticket": 0}]}, {"day": 3, "date": "2025-04-12", "spots": [{"name": "都江堰 景区", "duration_h": 4, "ticket": 80}, {"name": "青城山", "duration_h": 3, "ticket": 80}]}], "budget_summary": {"total": 8000, "estimated": 3910, "currency": "CNY"}}}
```

核对结论：5 帧序列完整，done 事件 msg 携带真实 LLM 生成的完整行程 JSON（含人民公园/成都大熊猫繁育研究基地 等 Mock 景点池不包含的独有名，日期 2025-04-10/11/12 为 LLM 自由生成），无 Mock 降级日志。帧内 "春熙 路"、"都江堰 景区" 中间空格系 LLM 原始输出如实留痕，非人工录入错误。

**踩坑 → 学到**

- **坑 1**（API Key 截图明文暴露）：调试过程中两次把含真实 API Key 的终端窗口截图发到了对话里，每次暴露后立即轮换，但说明"调试时随手截图"这个动作本身就是风险敞口。→ **规律：含 .env / 含终端启动日志 / 含 API 响应头的截图，必须用色块先遮盖 Key 行（整行涂黑或用 emoji 覆盖），再发。对话历史是持久化的，截图也会被归档——轮换是事后补救，遮盖是事前防线。另：Key 轮换后必须立即用新 Key 实测一次（本次 18:46 RealClient 成功 + 18:51 curl 全帧原文），确认轮换生效后再继续调试**
- **坑 2**（EventSource Response 标签不缓存原始报文）：Chrome DevTools Network → text/event-stream → Response 标签默认只显示"连接已关闭"或截断后的内容，想看完整 SSE 原文得用 curl.exe -N 拉。→ **规律：SSE 流式接口的原文抓包用 curl.exe -N（Windows 上用 curl.exe 避免 PowerShell 的 curl alias 干扰），不要依赖浏览器 DevTools 的 EventSource Response 标签——它不缓存完整帧。如果要存证据，curl 输出重定向到文件再贴**

---

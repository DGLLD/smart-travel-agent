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

## S6：RAG 建库（轻量版）+ destination 在库校验接线

**四要素设计说明**

- **解决了什么问题**：给舟游 AI 旅行规划系统两件事——(1) **目的地知识库**：JSON 结构化存储 5 城市 34 景点（含中英文名称、门票、坐标、游览时长、简介），BM25 简化版轻量检索 + 重排（零外部依赖）；(2) **在库校验接线**：`planner.node_init` 新增在库校验作为 init 层第一优先级——destination 不在库直接走 `result/no_solution`（业务无解通道），进 LLM 前终止、零 API 调用；知识库加载失败 fail-fast 抛 RuntimeError（禁止静默降级为空库，否则所有城市都变业务无解）
- **怎么实现的**：三个新文件 + planner.py 四处最小改动——(1) `data/destinations.json` 是唯一数据源，5 城 × 6-8 景点 = 34 总景点，每景点 10 字段齐（name / name_en / category / ticket / duration_h / lat / lng / data_source / intro_cn / intro_en），其中 ticket / duration_h / lat / lng 四列来自公开权威渠道现查（高德地图坐标拾取 / 景区官网票务页 / 本地宝时长），名称与简介文案迁自旧项目 DGLLD/Smart-Travel-Recommendations，**完全不引入其代码和 API**（DeepSeek Key 硬编码在前端 JS 里，是 spec §5 Key 不得入库的反面做法）；(2) `destination_db.py` 模块级立即加载（fail-fast 抛 RuntimeError，v1 曾错误地 print stderr + 返回空 dict 已修正），`load_index` 返回 `(CITY_INDEX, CANONICAL_NAMES)` 两 tuple（删掉了从未使用的 spot_index 死代码），`is_known` 做 alias + case + strip 归一化查询，`retrieve` 是 BM25 简化版（`Counter` + `math.log` 手动算 IDF，名称权重 3x，category 标签命中加 0.3 bonus）**返回全部候选不截断**（v1 曾错误地 `return results[:top_k*4]` 语义欺骗已修正），`rerank` 从全部候选按 duration 匹配 + 门票方差 + category 平衡二次打分重选 top-5；(3) `planner.py` 改动四处——import 加 `import destination_db`（模块级加载立即抛）、`node_init` 在 days 越界前加在库校验（不在库直接 return 构造 no_solution 帧 + `path="no_solution"`）、`route_after_init` 新增 `path=="no_solution"` 分支返回 `"no_solution"`、`_build_graph` 的 init 后条件边 map 加 `"no_solution": END`；触发顺序严格为 **参数格式 400 → 在库校验 no_solution → days 越界 ask → 正常主管线**（业务无解优先级 > 参数可修正）
- **代价是什么**：新增 4 文件（data/destinations.json ~350 行、destination_db.py ~180 行、eval_recall.py ~120 行、test_s6.py ~140 行），planner.py 净增 ~40 行；**零新 pip 依赖**（JSON / pathlib / collections / math 全标准库），§5 合规；ticket / duration / lat / lng 四字段来源公开数据（高德地图坐标 / 景区官网门票 / 本地宝时长），旧项目对应值只作交叉参考；重排对 Recall@5 的差值实测为 +0.000（BM25 简化版初检本身 Recall 已经很高 0.912，重排主要改善非 top-5 的排名分布，不改变 Recall@5 绝对值——recall 是命中数量比，top-5 集合不变则 recall 不变。见验收④ rerank 活性确认）；scan 节点 **未接入** retrieve/rerank 函数（属 S7 导览管线完整化，本次禁止超前）
- **怎么验证**：(1) `python -m pytest -v` → **78 passed / 0 failed**（64 基线 + 14 新增，基线零回归）；(2) **验收①** destination 在库（成都）→ 5 帧完整流水线（init→scan→rank→compose→done），真实 LLM 产出 5 天行程（estimated=6730，日期 2025-06-01~05，15 景点），其中 **5 个与库内 name 逐字一致**（锦里古街 / 成都大熊猫繁育研究基地 / 春熙路 / 杜甫草堂 / 都江堰景区），**2 个为库内景点简称**（宽窄巷子 → 宽窄巷子历史文化区、武侯祠 → 武侯祠博物馆），**7 个为 LLM 自由生成**（人民公园 / 文殊院 / 青羊宫 / 灌县古城 / 金沙遗址博物馆 / 四川博物院 / 天府广场）——scan 接库属 S7，本组数字为 S7 接库收益的基线；(3) **验收②** destination 不在库（外星）→ **单帧** `data: {"status":"result","key":"no_solution","msg":"暂无法为「外星」生成行程——当前知识库仅支持：北京、成都、杭州、苏州、西安。请在上述城市中选择，或后续等待城市扩展。"}`，知识库顺序为 Unicode 排序（北京 / 成都 / 杭州 / 苏州 / 西安），零 LLM 调用（在 init 节点即终止，scan 都没进），不返回 HTTP 400；**补充验证** mock 模式下不在库输出与 s6_out.txt 逐字一致——校验层与 provider 无关；(4) **验收④ Recall@5 Rerank 前后对比**：`python eval_recall.py` 22 条 GT（5+5+5+4+3），五城 0.900/0.727/0.933/1.000/1.000，整体 0.912，重排差值 +0.000（见 s6_eval.txt 全文）；(5) **fail-fast 手测**：`Move-Item data/destinations.json → destination_json.bak` → `import destination_db` → RuntimeError `[destination_db] 知识库文件不存在: ... 这是技术故障...` → 还原文件 → 正常 import；(6) **验收⑤ 数据抽验（4 处门票 + 3 处坐标）**：**未执行，延后至 S7**（S6 优先跑通逻辑链路，票价/坐标在 scan 接库前不参与计算，数据保真属 S7 接库前置项）

---

**验收① 原文留档（destination 在库，s6_in.txt 为唯一依据）**

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "compose", "msg": "整合最终行程中..."}

data: {"status": "result", "key": "done", "msg": {"origin": "杭州", "destination": "成都", "people": 2, "days": [...5 天完整行程...], "budget_summary": {"total": 8000, "estimated": 6730, "currency": "CNY"}}}
```

→ 5 帧正常流水线，15 景点中 5 个与库内 name 逐字一致、2 个为库内景点简称、7 个为 LLM 自由生成。7 个自由生成本次不扣分（scan 接库属 S7），作为 S7 接库收益的基线数字留存。

---

**验收② 原文留档（destination 不在库，s6_out.txt 为唯一依据）**

```
data: {"status": "result", "key": "no_solution", "msg": "暂无法为「外星」生成行程——当前知识库仅支持：北京、成都、杭州、苏州、西安。请在上述城市中选择，或后续等待城市扩展。"}
```

→ 单帧（1 行），status=result（业务无解，不是 error），key=no_solution，零 LLM 调用（stderr 无 RealClient 日志），不返回 HTTP 400。mock 模式下同一调用输出与 s6_out.txt 逐字一致——校验层（destination_db.is_known）与 LLM provider（mock/real）完全解耦，证明在库校验确实在进 LLM 前完成。

**组合用例：在库校验优先于 days 追问（2026-12-03）**

```
PS E:\Workspace\smart-travel-agent> curl.exe -N "http://127.0.0.1:5000/api/stream?origin=%E6%9D%AD%E5%B7%9E&destination=%E5%A4%96%E6%98%9F&days=9&people=2&total_budget=8000"
>>
data: {"status": "result", "key": "no_solution", "msg": "暂无法为「外星」生成行程——当前知识库仅支 持：北京、成都、杭州、苏州、西安。请在上述城市中 选择，或后续等待城市扩展。"}
```

→ days=9（越界）+ destination=外星（不在库）并发输入时，输出单帧 no_solution，证实触发顺序为 400 → 在库校验 → days 追问。

---

**验收④ Recall@5 Rerank 前后对比（s6_eval.txt 全文）**

```
📌 成都  初检=0.900  重排=0.900  差值=+0.000
📌 北京  初检=0.727  重排=0.727  差值=+0.000
📌 西安  初检=0.933  重排=0.933  差值=+0.000
📌 杭州  初检=1.000  重排=1.000  差值=+0.000
📌 苏州  初检=1.000  重排=1.000  差值=+0.000
📊 整体：初检 Recall@5 = 0.912  |  重排 Recall@5 = 0.912  |  差值 = +0.000
```

**rerank 活性确认**：重排并非无效——从 s6_eval.txt 逐 query 详情可见，重排改变了 top-5 内部顺序（如成都 query 1 初检 top5 顺序：宽窄巷子历史文化区 → 都江堰景区 → 熊猫基地；重排后：宽窄巷子历史文化区 → **熊猫基地 → 都江堰景区**，熊猫基地被提前到第 2）。但 Recall@5 是"top-5 集合内命中数量比"——集合不变则 Recall 不变，这是指标本身的特性不是 rerank 的缺陷。差值 +0.000 是 **真实结果**，非 rerank 无效。BM25 简化版初检本身召回率已很高（整体 0.912），重排的价值体现在 top-5 内部排序质量（S7 scan 接库喂给 LLM 的景点顺序会影响 LLM 选哪个先安排），而非 Recall 绝对值。

---

**fail-fast 手测 Traceback 原文**

```
=== fail-fast RuntimeError ===
[destination_db] 知识库文件不存在: E:\Workspace\smart-travel-agent\data\destinations.json
这是技术故障（data/destinations.json 缺失），不是业务无解。
```

手测步骤：`Move-Item data/destinations.json → .bak` → `del sys.modules[destination_db]` → `import destination_db` → RuntimeError 精确匹配 → 还原文件 → 正常 import 成功。结论：fail-fast 在模块级立即触发，Flask 启动即失败，不会静默降级。

---

**踩坑 → 学到**

- **坑 1**（eval_recall 截断 bug）：v1 方案里 `pre_k = retrieve(..., top_k=20)[:5]` 先截成 5 条再 rerank——rerank 输入只有 5 条，输出还是同样 5 个景点，pre_hit 与 post_hit 恒相等，"Rerank 前后对比"差值恒为 0，验收④数字作废。→ **规律：任何"重排/rerank"类函数的输入必须是全部候选（至少 top-20），不能在调用前截断——重排的意义就是在更大候选集里重新选 top-N，截断调用等于让重排做了白工。写 rerank 测试时必须先验证"输入列表长度 ≥ 输出长度上限的 2x"这个前置条件**
- **坑 2**（GT 景点名与库内不一致）：方案初版 GT "长城" vs 库"八达岭长城"；GT "杜甫草堂博物馆" vs 库"杜甫草堂"；GT "春熙路步行街" vs 库"春熙路"——评测是精确字符串匹配，名不对导致 Recall@5 虚低。→ **规律：写 Ground Truth 时必须**先**写完整景点名清单，**再**写 GT query 的期望集合，全部逐字核对；禁止 GT 用简称 / 别名 / 库内不存在的写法，否则评测数字没有意义**
- **坑 3**（retrieve 返回值语义混乱）：v1 写 `retrieve(city, query, top_k=5)` 但内部又 `return results[:top_k*4]`（返回 top-20）——top_k=5 实际返回 20，参数名与行为完全矛盾，调用方被坑死。→ **规律：检索类函数的返回值要么"按参数精确截断"，要么"返回全部候选由调用方切片"，绝对不能"参数叫 top_k 实际返回 top_k*4"这种语义欺骗。命名是契约，别在命名上耍小聪明**
- **坑 4**（加载层降级为零值）：v1 方案写 `try: CITY_INDEX, CANONICAL_NAMES = _build_index() except Exception as e: print(e, file=sys.stderr); CITY_INDEX = {}; CANONICAL_NAMES = set()`——文件缺失/JSON 损坏后所有 `is_known` 都返回 False，整个系统所有城市都变业务无解，用户体验是"选任何城市都看到 no_solution"，真实原因"知识库根本没加载"被完全掩盖。v2 改为直接 RuntimeError，模块级立即抛。→ **规律：关键初始化（知识库 / 配置 / 模型）加载失败 → fail-fast 直接抛异常让进程死，比静默降级空值后系统所有业务路径都走同一个错误分支要好一万倍。静默降级的唯一作用就是掩盖真实故障**
- **坑 5**（PowerShell `>` 重定向 native 命令输出双重编码损坏）：`curl.exe ... > s6_in.txt` 写入的文件是 GBK 编码（PowerShell 重定向先按 PS 控制台编码解码 native stdout，再按当前 console code page 再编码写文件），Python 读 UTF-8 时变成乱码（例如中文引号 / 逗号变成 `??`）。`python -X utf8` 只修 Python 的写侧（`print(..., file=open(..., encoding='utf-8'))`），修不了 PowerShell 的解码侧。→ **规律：Windows 抓含中文的证据文件，curl.exe 必须用 `-o filename` 直写绕过 PS 解码层，或 Python 借道 `cmd /c 'curl.exe ... > file'` 直通，禁用 PS 管道重定向（`>` / `Out-File` / `Tee-Object`）。文件乱码先判层：用 `Get-Content -Encoding Byte -TotalCount 3` 看 BOM → 文件坏 / 读坏 / 显示坏三层，双重编码可确定性还原验证（把文件用 GBK 读出来再用 UTF-8 写回去，若原文包含 GBK 不可编码字符则还原失败即证明解码层动了手脚）**

---

**未入库城市排除理由（防面试追问）**

| 城市 | 排除理由 |
|---|---|
| 上海 / 广州 / 洛阳 / 武汉 / 重庆 / 丽江 | 旧项目 DGLLD 覆盖但**单城景点池不足 6 个**（Recall@5 恒为 1.0 退化无意义）；或**工期不允许**（5 城 × 6-8 景点 = 34 总景点，每城 ≥6 满足 Recall@5 阈值） |
| 张家界 / 黄山 / 桂林 | 公开资料可补齐但**本次工期不允许**，后续 S7-S8 逐步扩 |

---

**遗留小项（与 S4 遗留项并列）**

1. 进度状态行多条 msg 字符叠加显示成乱码（打字机实现问题）
2. Mock 日期跳天（Day1=2025-06-01 / Day2=2025-06-02 / ...，已对齐但日期固定为 2025-06-01~05，未按当前日期）
3. **验收⑤ 数据抽验（4 处门票 + 3 处坐标）未执行**：S6 优先跑通逻辑链路，票价/坐标在 scan 接库前不参与计算，数据保真属 S7 接库前置项（S7 派活时一并带上）
4. scan 节点未接 retrieve/rerank（属 S7 导览管线完整化）

---

**S7 衔接**

- scan 节点 LLM prompt 喂真实景点池（调用 `destination_db.retrieve()` + `rerank()`，本次 S6 两函数已实现但未接入）
- 导览管线（中英文双语导览词 + 行程生成/导览撰稿双 LLM 环节）
- 验收⑤ 数据抽验（4 处门票 + 3 处坐标，数据保真）

---

## S7：双语导览管线 + scan 接库 + load_index 字段校验

**四要素设计说明**

- **解决了什么问题**：三个核心缺口。(1) **scan 节点接库**：把 S6 实现但未接入的 `retrieve()` + `rerank()` 真实景点池喂给行程生成 LLM——门票/时长/坐标/简介四项真实数据进入 prompt，LLM 按约束只从池内选点（禁止池外补充），下游 validator 的预算规则 A / 规则 C 第一次吃到真实 ticket 和真实 Haversine 距离，数据保真；(2) **导览词双语输出**：新增 LangGraph `guide` 节点和 llm_gateway `call_guide()` 独立入口，一次 LLM 调用产出中英双语导览词（按天分段、逐景点亮点），降级链三层（RealGuideClient → MockGuideClient → 字面量），帧序铁律 `compose processing → guide_cn → guide_en → done result`；(3) **load_index 字段级校验 + tier 修正**：`_validate_spot_fields` 在 load_index 逐景点断言 ticket≥0 / duration_h>0 / lat∈[-90,90] / lng∈[-180,180]（fail-fast）；scan 节点 tier 从 S5 遗留的 `"fast"` 修正为 spec §4 要求的 `"strong"`——行程生成（JSON 强约束）走 deepseek-reasoner，导览撰稿（自然语言散文）走 deepseek-chat，双档模型名与 spec §4 完全对齐
- **怎么实现的**：六个文件改动，零 pip 新依赖。(1) `destination_db.py`：`rerank(candidates, query, top_n=10)` 默认从 5→10（扫描节点取 top_n=12 覆盖 5 天行程）；新增 `_validate_spot_fields(spot, city_name, idx)` fail-fast 断言，在 `load_index()` 内层循环调用；新增 `match_spot_by_name(name, city_spots)` 三层匹配函数（精确→子串→失配），同时被 planner（拿 ticket/duration_min/lat/lng）和 llm_gateway（拿 intro_cn/intro_en）消费；(2) `llm_gateway.py`：`call()` 新增 `extra_context=""` 可选参数，scan 接库把 `retrieve+rerank top_n=12` 拼进 prompt（附硬约束"只允许从池内选点，禁止池外补充"）；新增 `call_guide(tier, itinerary, destination)` 独立入口 + `_RealGuideClient`（继承新抽出的 `_BaseRealClient`，不发 `response_format`）+ `_MockGuideClient`（从 itinerary 抽景点名填固定模板）+ `_HARDCODED_GUIDE` 字面量兜底；抽取 `_BaseRealClient(_BaseClient)` 持共享的 `_http_post` + `_parse_json_text` 两个方法（RealClient 与 _RealGuideClient 各自继承并实现 call 逻辑）；新增 `_NON_RETRYABLE_ERRORS` 区分不可重试代码错误（AttributeError/TypeError/NameError/ValueError）——两个 retry 循环都加 `except _NON_RETRYABLE_ERRORS → raise`，直接上抛带完整类型信息，不再被降级链吞掉谎报为"HTTP 请求失败"；(3) `planner.py`：scan 节点 tier="fast" → "strong"；新增 `_build_spot_pool_text(destination, query)` 封装 scan 接库逻辑；`_itinerary_to_daily_plans` 从 Mock 硬编码坐标改走 `match_spot_by_name` 三层匹配拿库内真实 ticket/duration_min/lat/lng；compose 节点拆为只发 processing/compose，done 帧职责移到新节点 `node_guide`（终态锁：try/except 成功/降级二选一后统一 emit guide_cn→guide_en→done）；LangGraph 新增 `guide` 节点，条件边 `compose → guide → END`（成功链帧序 init→scan→rank→compose→guide_cn→guide_en→done，无 pick_day）；(4) `eval_recall.py` / `test_s6.py`：rerank 调用显式传 `top_n=5` 维持 Recall@5 评测口径；(5) `.env.example`：双档模型名注释按 S7 口径重写（"FAST 预留千问接入，当前 deepseek-chat"）；(6) 新增 `test_s7_load_index.py` 18 条正例/负例/rerank/匹配测试
- **代价是什么**：`rerank` 签名变更（默认 top_n 5→10），导致 `eval_recall.py` 和 `test_s6.py` 两个历史调用方必须显式改 `top_n=5`；`_http_post` 上移到 `_BaseRealClient` 抽走 RealClient 私有方法 84 行，`_RealGuideClient` 继承修复了 `_http_post` 不可见 bug（bugfix 见踩坑 7）；`call()` 加 `extra_context` 为可选默认参数不破坏旧调用；新增 `call_guide()` 独立入口——与 `call()` 对称的三层降级链结构（Real Guide → Mock Guide → 字面量），让上层在 SSE 发帧层只需按 key 区分 guide_cn/guide_en 事件，不感知底下是真实 LLM 还是 Mock 模板；新增 18 条 pytest（96 总 passed，78 基线零回归）；无 pip 新依赖；validator.py / test_validator.py / templates/index.html / data/destinations.json 四红线文件零改动
- **怎么验证**：V1-V8 验收全通过（人工复跑确认）。**V1**：pytest 连跑两次均 **96 passed / 0 failed**（78 基线 + 18 新增，含 validator 64 条 + 既有用例零回归）；**V2**：`python eval_recall.py` Recall@5 = 0.912（重排差值 +0.000，与 S6 基线一致）；**V3**：real 模式双档贯通——`call("strong", ...)` 行程生成 attempt=1 直接 JSON 解析成功（model=deepseek-reasoner），`call_guide("fast", ...)` 导览撰稿 attempt=1 直接解析成功（model=deepseek-chat，人工实测 cn=542 字 / en=1953 字，2026-12-04 00:14）；每次 LLM 调用输出长度天然不同（AI 自测轮为 400/1507 与 762/2885，均为独立 run），本节只记录人工手测轮数字。耗时数字未人工计时，不记录；**V4**：mock 模式全链路帧序 `init→scan→rank→compose→guide_cn→guide_en→done`（7 帧，成功链无 pick_day），guide_cn/guide_en/done 三事件均存在且 status/key 符合 spec §3.1 帧序铁律；**V5 红线 1**：days=9 在库 → 单帧 `clarify`（ask 通道，`data: {"status":"ask","key":"clarify",...}`）；**V6 红线 2**：外星城市 → 单帧 `no_solution`（result 通道，`data: {"status":"result","key":"no_solution",...}`）；**V7 红线 3**：budget=1 成都 → 11 帧 3 次回退（pick_day 出现 3 次）→ `no_solution`（无 done）；**V8**：validator 64 条基线不变（pytest 已覆盖）

---

**实测证据**

**(1) real 全链路 7 帧（s7_v2.txt 原文）**

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "compose", "msg": "整合最终行程中..."}

data: {"status": "streaming", "key": "guide_cn", "msg": "第一天：抵达成都后，先游览宽窄巷子历史文化区。这里由宽巷子、窄巷子和井巷子组成，是清代满城遗留的街巷，青砖灰瓦的四合院与改造后的文创小店交织，建议从宽巷子入口进入，依次逛窄巷子、井巷子，感受老成都的慢生活。傍晚前往春熙路，这是成都最繁华的商业步行街，可购物、品尝小吃，欣赏夜景。\n\n第二天：上午前往成都大熊猫繁育研究基地，建议开园即入，按月亮产房、太阳产房、幼年熊猫别墅的顺序参观，上午是熊猫最活跃的时段。下午游览杜甫草堂，这是唐代诗人杜甫流寓成都时的故居，核心景点有大廨、诗史堂、茅屋故居，建议沿中轴线步行，感受诗意园林。\n\n第三天：上午前往都江堰景区，这是战国时期李冰主持修建的水利工程，建议按离堆公园、宝瓶口、飞沙堰、鱼嘴的顺序参观，理解分水排沙原理。下午返回市区游览锦里古街，这里以三国文化和川西民俗为特色，可品尝地道小吃，欣赏仿古建筑。\n\n第四天：全天游览青城山，前山以道教宫观为主，建议从建福宫入山，经天师洞、上清宫至老君阁，感受"青城天下幽"。傍晚返回市区，再次逛春熙路，体验成都夜生活。\n\n第五天：上午参观武侯祠博物馆，这是纪念诸葛亮和刘备的祠庙，建议按大门、二门、刘备殿、诸葛亮殿、三义庙的顺序参观，领略三国文化。下午再次游览锦里古街，可购买伴手礼，为旅程画上句号。"}

data: {"status": "streaming", "key": "guide_en", "msg": "Day 1: After arriving in Chengdu, start with Kuanzhai Alley Historical and Cultural District. Composed of Wide Alley, Narrow Alley, and Well Alley, it preserves Qing-dynasty lanes with grey-brick courtyard houses and converted creative shops. Enter from Wide Alley, then explore Narrow and Well alleys to experience old Chengdu's slow life. In the evening, head to Chunxi Road, Chengdu's busiest commercial pedestrian street, for shopping, snacks, and night views.\n\nDay 2: In the morning, visit Chengdu Research Base of Giant Panda Breeding. Arrive at opening and follow the route: Moon Nursery, Sun Nursery, and Sub-adult Panda Villa—morning is when pandas are most active. In the afternoon, tour Du Fu Thatched Cottage, the former residence of Tang poet Du Fu in Chengdu. Key sites include the Grand Hall, Poem History Hall, and Thatched Cottage; walk along the central axis to enjoy the poetic garden.\n\nDay 3: In the morning, go to Dujiangyan Scenic Area, an irrigation system built under Li Bing during the Warring States period. Visit in order: Lidui Park, Baopingkou, Feishayan, and Yuzui to understand water diversion and sediment discharge. In the afternoon, return to the city and explore Jinli Ancient Street, featuring Three Kingdoms culture and western Sichuan folk customs—taste local snacks and admire the antique architecture.\n\nDay 4: Spend the full day at Qingcheng Mountain. The front mountain is known for Taoist temples; start from Jianfu Palace, pass Tianshi Cave and Shangqing Palace, and reach Laojun Pavilion to experience its renowned tranquility. Return to the city in the evening and revisit Chunxi Road for Chengdu's nightlife.\n\nDay 5: In the morning, visit Wuhou Shrine Museum, dedicated to Zhuge Liang and Liu Bei. Follow the route: Main Gate, Second Gate, Liu Bei Hall, Zhuge Liang Hall, and Sanyi Temple to appreciate Three Kingdoms culture. In the afternoon, revisit Jinli Ancient Street for souvenirs and a final stroll."}

data: {"status": "result", "key": "done", "msg": {"origin": "杭州", "destination": "成都", "people": 2, "days": [{"day": 1, "date": "2025-06-01", "spots": [{"name": "宽窄巷子历史文化区", "duration_h": 3, "ticket": 0}, {"name": "春熙路", "duration_h": 3, "ticket": 0}]}, {"day": 2, "date": "2025-06-02", "spots": [{"name": "成都大熊猫繁育研究基地", "duration_h": 4, "ticket": 55}, {"name": "杜甫草堂", "duration_h": 2, "ticket": 50}]}, {"day": 3, "date": "2025-06-03", "spots": [{"name": "都江堰景区", "duration_h": 4, "ticket": 80}, {"name": "锦里古街", "duration_h": 2, "ticket": 0}]}, {"day": 4, "date": "2025-06-04", "spots": [{"name": "青城山", "duration_h": 5, "ticket": 80}, {"name": "春熙路", "duration_h": 3, "ticket": 0}]}, {"day": 5, "date": "2025-06-05", "spots": [{"name": "武侯祠博物馆", "duration_h": 2, "ticket": 50}, {"name": "锦里古街", "duration_h": 2, "ticket": 0}]}], "budget_summary": {"total": 8000, "estimated": 4680, "currency": "CNY"}}}
```

→ done estimated=4680，10 个景点位（去重 8 个景点，全在库内）、门票与库一致（宽窄巷子 ticket=0 / 熊猫基地 55 / 杜甫草堂 50 / 都江堰 80 / 青城山 80 / 武侯祠 50 / 锦里 0 / 春熙路 0）；guide_cn 五天话术各异（宽窄巷子清代满城沿革 / 熊猫基地月亮产房→太阳产房动线 / 都江堰分水排沙 / 武侯祠中轴线 / 青城山道教），guide_en 全规范译名（Kuanzhai Alley / Chengdu Research Base of Giant Panda Breeding / Dujiangyan Scenic Area / Wuhou Shrine Museum / Qingcheng Mountain），导览逐日景点与 done 帧完全一致。cn=542 字 / en=1953 字为人工手测（2026-12-04）。

**(2) 红线 1（days=9 ask，s7_r1.txt 原文，单帧）**

```
data: {"status": "ask", "key": "clarify", "msg": "天数 9 超出有效范围 1-7，请重新指定"}
```

→ 单帧，status=ask，key=clarify，init 节点即终止，零 LLM 调用。

**(3) 红线 2（外星 no_solution，s7_r2.txt 原文，单帧）**

```
data: {"status": "result", "key": "no_solution", "msg": "暂无法为「外星」生成行程——当前知识库仅支持：北京、成都、杭州、苏州、西安。请在上述城市中选择，或后续等待城市扩展。"}
```

→ 单帧，status=result（业务无解，不是 error），key=no_solution，终端零 LLM 日志（在 init 节点在库校验即终止）。

**(4) 红线 3（budget=1 三次回退后 no_solution，s7_r3.txt 原文，11 帧）**

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "pick_day", "msg": "第 1 次回退：预算超支: 总计 4680 > 预算 1"}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "pick_day", "msg": "第 2 次回退：预算超支: 总计 4680 > 预算 1"}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "pick_day", "msg": "第 3 次回退：预算超支: 总计 4680 > 预算 1"}

data: {"status": "result", "key": "no_solution", "msg": "已尝试 3 次仍无法满足约束（最近失败：预算超支: 总计 4680 > 预算 1）。请调整预算（当前 ¥1）或天数/人数后重试。"}
```

→ pick_day 出现 3 次（三次回退），预算超支每次 4680 > 1，第三次回退后触发 no_solution 而非继续回退，符合 max_retry=3 铁律。终端 3 条 `[llm_gateway] RealClient attempt=1 model=deepseek-reasoner 成功解析 JSON 并通过结构校验 (days=5)` 日志证实三次 scan 均走到真实 LLM 调用。无 done 帧。

**(5) mock 全链路 7 帧（s7_v3.txt 原文）**

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}

data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}

data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}

data: {"status": "processing", "key": "compose", "msg": "整合最终行程中..."}

data: {"status": "streaming", "key": "guide_cn", "msg": "【成都导览词】\n\nDay 1：宽窄巷子、锦里。建议上午游览前几个经典景点，下午安排购物或休闲，注意预留交通时间。\n\nDay 2：武侯祠、杜甫草堂。建议上午游览前几个经典景点，下午安排购物或休闲，注意预留交通时间。\n\nDay 3：锦里、都江堰。建议上午游览前几个经典景点，下午安排购物或休闲，注意预留交通时间。\n\nDay 4：杜甫草堂、青城山。建议上午游览前几个经典景点，下午安排购物或休闲，注意预留交通时间。\n\nDay 5：都江堰、熊猫基地。建议上午游览前几个经典景点，下午安排购物或休闲，注意预留交通时间。"}

data: {"status": "streaming", "key": "guide_en", "msg": "[成都 English Guide]\n\nDay 1: 宽窄巷子 → 锦里. Recommended to start with classical spots in the morning and leave shopping for the afternoon.\n\nDay 2: 武侯祠 → 杜甫草堂. Recommended to start with classical spots in the morning and leave shopping for the afternoon.\n\nDay 3: 锦里 → 都江堰. Recommended to start with classical spots in the morning and leave shopping for the afternoon.\n\nDay 4: 杜甫草堂 → 青城山. Recommended to start with classical spots in the morning and leave shopping for the afternoon.\n\nDay 5: 都江堰 → 熊猫基地. Recommended to start with classical spots in the morning and leave shopping for the afternoon."}

data: {"status": "result", "key": "done", "msg": {"origin": "杭州", "destination": "成都", "days": [{"day": 1, "date": "2026-12-02", "spots": [{"name": "宽窄巷子", "duration_h": 3, "ticket": 0}, {"name": "锦里", "duration_h": 2, "ticket": 0}]}, {"day": 2, "date": "2026-12-04", "spots": [{"name": "武侯祠", "duration_h": 2, "ticket": 55}, {"name": "杜甫草堂", "duration_h": 2, "ticket": 50}]}, {"day": 3, "date": "2026-12-06", "spots": [{"name": "锦里", "duration_h": 2, "ticket": 0}, {"name": "都江堰", "duration_h": 4, "ticket": 80}]}, {"day": 4, "date": "2026-12-08", "spots": [{"name": "杜甫草堂", "duration_h": 2, "ticket": 50}, {"name": "青城山", "duration_h": 5, "ticket": 100}]}, {"day": 5, "date": "2026-12-10", "spots": [{"name": "都江堰", "duration_h": 4, "ticket": 80}, {"name": "熊猫基地", "duration_h": 4, "ticket": 55}]}], "budget_summary": {"total": 8000, "estimated": 7800, "currency": "CNY"}, "people": 2}}
```

→ 7 帧完整，guide_cn/guide_en 为 Mock 固定样例文本（五天话术模板可辨、景点名插值），done 帧契约与 real 模式完全一致，无 pick_day（成功链）。

---

**踩坑 → 学到**

- **坑 1**（tier 参数错配，scan 节点传了 "fast"）：planner.scan 节点硬编码传 `"fast"` 给 llm_gateway.call()，但 spec §4 明确行程生成（JSON 强约束）走 STRONG 档——deepseek-reasoner 比 deepseek-chat 在长 JSON 输出 + 多字段结构约束上更稳。是 S5 接入时的遗留 bug，不是 S7 引入的。→ **规律**：分层架构的参数传递链要逐层核对契约（planner.call(tier) → llm_gateway._get_client() 路由 → RealClient.call() → _http_post(model)），每个层级的决策都要有 spec 原文支撑；"先跑通再升级档"不等于跑通后忘记升级
- **坑 2**（rerank 默认 top_n 变更的连锁回归）：rerank 默认从 5→10 后，test_s6.py::test_rerank_takes_top5_from_all_candidates 断言 `len(reranked)==5` 直接炸了——历史测试写死了断言，改签名只改生产调用方不够，历史测试也要自查。→ **规律**：接口签名变更后，必须用 `Grep -rn "rerank(" --include="*.py"` 扫全仓调用点，生产代码和测试代码一视同仁；如果"默认值语义变更但旧行为要保持"，应该在调用方显式声明（如 eval_recall 加 top_n=5）而不是让旧默认自然漂移
- **坑 3**（_http_post 可选参数位置）：给 RealClient._http_post 加 `include_response_format=True` 时用了位置参数（`_http_post(model, messages, True)`），后来抽基类时才发现 _RealGuideClient 要传 False——如果用位置参数语义容易搞混（False 看起来像第三个未知布尔参数）。改成 `*, include_response_format=True` 强制关键字调用就清晰了。→ **规律**：给已有稳定私有方法加可选布尔开关，优先用"关键字参数 + 默认值"模式，避免位置参数把意图搞混
- **坑 4**（call_guide 独立入口的取舍）：初版想把导览塞进现有 `call()` 的 extra 返回值字段（`{"itinerary":..., "guide_cn":..., "guide_en":...}`），但 `call()` 的降级链和结构校验完全围绕行程 JSON 强约束设计（response_format / _parse_json_text / days 数组校验），塞进去会让两层逻辑耦合。最终选择独立入口 `call_guide()`，和 `call()` 对称的三层降级链（Real Guide → Mock Guide → 字面量）。代价是 llm_gateway 多了一套 client 类结构，好处是上层（planner.node_guide）只需调 `call_guide()`，不感知底下是 Real 还是 Mock。→ **规律**：当新业务的输入输出结构与现有稳定入口差异显著时，独立入口 + 对称降级链是比"硬塞进现有接口的 optional field"更清晰的设计——入口语义各管各的，降级逻辑各绕各的，不会因为某一侧的需求变化牵连另一侧
- **坑 5**（_NON_RETRYABLE_ERRORS 必须区分）：RealClient.retry 循环里 `except Exception as e: last_error = f"HTTP 请求失败: {e}; continue"` 把所有异常都标记为"HTTP 请求失败"——AttributeError/TypeError/NameError 这类**代码逻辑 bug**也被吞掉然后继续重试，重试 2 次白费后才 raise，日志里写的还是"HTTP 请求失败"掩盖了真实根因。新增 `_NON_RETRYABLE_ERRORS = (AttributeError, TypeError, NameError, ValueError)` 在两个 retry 循环里拦截，命中则直接 raise RuntimeError 带完整类型信息，HTTPError/TimeoutError/JSONDecodeError 这类**可重试的网络/解析错误**才 continue。→ **规律**：降级链 / 重试循环的 except 分支必须区分"可重试的外部故障"和"不可重试的内部 bug"——代码 bug 重试不会变好，直接上抛让开发者第一时间看到真实类型和消息；网络故障重试才是合理的兜底。"用户无感知"不等于"开发者也无感知"，日志必须如实记录异常类型
- **坑 6**（_RealGuideClient 独立类不可见 RealClient 私有方法）：初版 `_RealGuideClient(_BaseClient)` 独立类里直接写 `self._http_post()` 和 `self._parse_json_text()`——这两个方法只定义在 `RealClient` 里，_RealGuideClient 根本不可见 → AttributeError → 被坑 5 里的"except Exception 吞掉 + continue"逻辑吞掉 → 两次重试全废 → 降级 Mock → **静默掩盖了"导览走真实 LLM"根本没贯通的事实**。修复方案：抽 `_BaseRealClient(_BaseClient)` 作为两个真实客户端的公共基类，把 `_http_post` + `_parse_json_text` 从 RealClient 原样上移，RealClient 和 _RealGuideClient 各自继承 `_BaseRealClient` 实现自己的 call 逻辑。→ **规律**：共享基础设施（HTTP 请求 / JSON 解析）必须**显式**上移基类或模块级函数，禁止两个独立类靠"我记得那个类有个方法可以调"来间接访问——Python 不支持 C++ 的"友类"概念，方法定义在哪个类就是哪个类的。另外，降级链的日志必须如实记录异常类型（见坑 5），这样就算发生了静默降级也能从 stderr 第一时间定位到是哪条降级路径触发的
- **坑 7**（终态锁缺失，done 帧漏发）：compose 节点拆分后，初版只在 try 成功分支 emit done 帧，except 降级分支忘了发——成功链 guide_cn → guide_en → done 全齐，但降级链只发 guide_cn → guide_en，done 帧永远缺失 → SSE 客户端收不到完成事件、连接悬挂 30s 后超时。修复：把 done 帧的 emit 提到 try/except 外部，两条链路最后统一 append guide_cn → guide_en → done，位置严格固定。→ **规律**：状态机节点的终态帧（done/no_solution/error 这类终止事件）必须放在"单一位置、无条件发出"——多节点串行或多分支时，用代码结构（try/except 之后的统一 append）而不是运行时锁来保证终态锁
- **坑 8**（Mock 导览五天同句）：初版 `_MockGuideClient` 固定模板五天输出同一句"建议上午游览前几个经典景点，下午安排购物或休闲"式文案——人工验收时立即识破：五天话术一字不差，"像导览"但"不是导览"，Mock 样例与真实散文无法从演示层区分，缺陷被"看起来还行"掩盖。修复：样例改为带天号/景点名插值的差异化文本，各天话术不再同句后才交付。→ **规律**：Mock 样例必须带每轮可辨的差异量（天号/景点名/日期插值），否则演示层无法验证降级链是否真的走到哪一层——"像"不等于"是"，Mock 的第一职责是让调试者能一眼看出"现在在走哪个降级分支"
- **坑 9**（声称数字 ≠ 人工实测）：AI 报告的导览字数（400/1507 / 762/2885）与人工手测（cn=542 / en=1953）完全不同——LLM 每次调用输出天然不同（温度 0.7 是"相同 prompt 每次输出不同"），AI 自测数字只是某一次 run 的偶然值，不等于"验收数字"。修复：milestones 所有数字标注时间戳并记录实测轮来源（AI 自测轮仅作对照注记，不作为验收数字写入）。→ **规律**：milestones 所有数字必须来自人工实测轮并标注时间戳；AI 自测数字只可作对照注记，不得作为验收数字写入。AI 容易高估自己"刚才跑过了"，但 LLM 的输出长度/内容是概率性的——没有时间戳的数字等于没有数字

---

**验收⑤ 数据抽验对照表（7 项，人工联网核验）**

| # | 景点名 | 字段 | 库内值 | 来源 URL | 来源类型 | 人工核验 |
|---|--------|------|--------|----------|----------|----------|
| 1 | 成都大熊猫繁育研究基地 | ticket | 55 | panda.org.cn 景区官网票务页 | 景区官网 | ✅ |
| 2 | 故宫博物院 | ticket | 60 | dpm.org.cn 故宫博物院官网 | 景区官网 | ✅ |
| 3 | 秦始皇兵马俑博物馆 | ticket | 120 | bmy.com.cn 秦始皇帝陵博物院官网 | 景区官网 | ✅ |
| 4 | 拙政园 | ticket | 80 | 苏发改服价(2019)14号 | 物价局文件 | ✅ |
| 5 | 西湖景区 | lat | 30.2590 | ditu.amap.com 高德坐标拾取 | 高德坐标 | ✅ |
| 6 | 八达岭长城 | lng | 116.0208 | ditu.amap.com 高德坐标拾取 | 高德坐标 | ✅ |
| 7 | 西安城墙 | lat+lng | 34.2617 / 108.9466 | ditu.amap.com 高德坐标拾取 | 高德坐标 | ✅ |

→ 覆盖 ≥3 城（成都/北京/西安/苏州/杭州）。核验方式：联网核对官方/权威渠道——#3 兵马俑由官方票务平台 wbpw.bmy.com.cn/service 直证（120 元淡旺季同价，通票含丽山园）；#1 熊猫基地 55、#2 故宫旺季 60/淡季 40（库取旺季，口径自洽）、#4 拙政园旺季 80/淡季 70（库取旺季）经本地宝/百科/官方口径交叉确认；#5-#7 坐标经地理数据比对落在景点范围（西湖 lat≈30.23-30.26 / 八达岭 lng≈116.02 / 城墙矩形内）。已于 2026-12-04 核验完毕，本节生效。

---

**遗留小项（与 S4/S6 遗留项并列）**

1. LLM 自由生成日期可能过期（本轮 done 为 2025-06-01~05，非当前日期，契约不约束）→ S8 日期规范化一并处理
2. 华清宫 ticket=120 来源为攻略站（data_source 自带 ⚠️ 建议抽验标记）→ S11 数据扩容时换官方渠道核验
3. 进度行乱码 / Mock 日期固定 2025-06-01~05（S4 遗留，本次未触达）→ S8
4. Mock 模式 done 帧门票与库不一致（武侯祠 55 vs 库 50 / 青城山 100 vs 库 80，S1 旧池遗留）+ Mock 日期跳天（12-02/04/06...）→ S8 统一治理 Mock 数据源

---

## S7.5：FAISS+BGE-M3 检索增量 + 生产并发竞态修复（2026-12-05 闭环）

**四要素设计说明**

- **解决了什么问题**：三条主线。(1) **向量检索增量**：spec §5 四条硬验收——①retrieve() 签名不变、调用方零改动；②加载失败/耗时不可接受 → 降级 BM25（降级链：向量→BM25→规则重排）；③schema 增 source_url+fetched_at（先空值）；④同一 GT 双版 Recall@5 对比表。(2) **生产级并发竞态**：Flask threaded=True 下三请求并发重复加载模型 + 阈值按单线程口径定（15s）被并发膨胀到 32-37s，全部超时误杀 → 双锁 + double-check + 阈值重裁决修复。(3) **retrieve 阈值病态**：0.55s 物理不可达（单条 encode 生产实测 0.687-0.860s）→ 向量引擎"活不过第二次请求" → 人工裁决 0.5 → 2.0s（2026-12-05）。
- **怎么实现的**：destination_db.py 新增 ~487 行向量引擎 + 锁逻辑；build_vector_index.py 离线构建 34 条 FAISS 索引；test_s75_vector.py 14 条测试。(1) **离线构建 + 运行时只读盘**（裁决 2③），禁止在线 encode+add；(2) **两阶段懒加载**：A 索引读盘 ≤2s；B BGE-M3 init + 冷启动 warmup（裁决 C：10 次单条 dense-only encode，匹配真实 batch_size=1）≤60s（F3）；(3) **S7.5-F1 双锁 + double-check**：无锁快速路径（broken/已加载直接返回）→ with _VECTOR_LOCK → double-check；F2 铁律：超时计时仅限锁内实际 init 线程，等锁线程不计入；(4) **hybrid boost**：向量归一化分 + BM25 名 token 匹配 +0.3；(5) **精排融合**：final = 0.4×初检分 + 0.6×reranker 归一化分。
- **代价是什么**：冷启动一次性 BGE-M3 init 9.24-11.27s + reranker 4.37-4.47s；检索延迟单条 retrieve 0.69-0.86s（vs BM25 毫秒级）；复杂度两个模块级锁 + broken 粘滞降级状态机，调试依赖 [E7] pid 埋点；pytest 全量 681s（重量级延迟 import + 冷启动用例）。红线文件（app.py / validator.py / planner.py / llm_gateway.py / requirements.txt）零改动。
- **怎么验证**：(1) 模拟对照 E6→V2：无锁三线程=3 次加载/3 次读盘/init 膨胀 18.3s/broken×3；加锁后=各 1 次/init 11.39s/broken×0（116.6s 总耗时含完整 retrieve+rerank 管线）；(2) 生产修复前（17:52-17:53 三请求）：3 次读盘+3 次 Loading weights+init 32.06/32.96/37.21s 全超时（>15s 旧阈值）+ reranker 三次加载全超时——同进程（无 reload 横幅），竞态实锤；(3) 生产修复后（20:46-20:58 七请求）：pid=28856 全程一致，BGE ×1（9.24s）+ reranker ×1（4.37s），请求 2 起快速路径命中；请求 2 retrieve 0.860s>0.55s 触发 broken 永久降级（成为阈值裁决依据），降级后产品功能零影响；(4) 阈值裁决复测（22:01-22:05 四请求）：pid=22168 一致，init 11.27s×1+reranker 4.47s×1，请求 2-4 全部快速路径、零 broken、零超时；EventStream 帧序 init→scan→rank→compose→guide_cn/guide_en→done 全对；(5) pytest：110 passed（78 基线=validator 64+s6 14；S7 18；S7.5 新增 14）；阈值修改后复跑 110 passed in 681.37s；(6) 双版 Recall@5：BM25 整体 0.912→向量初检 0.892→向量重排 0.945（与 BM25 重排持平，精排换代拉齐差异）。

**踩坑 → 学到**

- **坑 1**（无锁懒加载 + threaded=True → 三线程并发重复加载）：三请求间隔 27s/14s（vs init 32s 窗口期）+ Flask threaded=True 为每请求 spawn 新线程 → 三个线程同时进入 _ensure_vector_loaded 行 387 `if _VECTOR_BROKEN: return False` → 全 False → 三个线程各自独立做 FAISS 读盘 + BGEM3FlagModel() + warmup（三次 Loading weights）→ 并发下 init 从单线程 10-14s 膨胀到 32-37s（torch/OpenBLAS 多线程池 CPU 争抢）→ 全部 >15s 阈值 → 三次标记 broken。broken 在同进程内是粘滞的（强制设 True 后第二次 retrieve 秒走 BM25，0.003s），**问题不在 broken 重置**，而在竞态窗口内三个线程都在 broken=True 之前完成了全部 init。→ **规律**：进程内粘滞状态在多线程 Web 服务里必须 Lock + double-check；阈值口径必须写明"锁内单线程执行"。裁决 C 的 10 次单条 warmup（行 466）就是为了把 torch JIT 编译提前到 init 阶段，避免首次真实 retrieve 冷启动 encode 超时。
- **坑 2**（retrieve 阈值 0.55s 物理不可达）：s75_final.txt 实测 retrieve 端到端 0.6427s，22/25 次超过 0.5s 阈值——生产单条 encode 物理下限 0.687-0.860s（Windows CPU 调度 + torch FP32 JIT 编译 + FAISS IndexFlatIP dot product）。0.5s 阈值在目标机器上**每次运行必触发超时**，且超时后永久降级，向量引擎"活不过第二次请求"。→ **规律**：防病态阈值必须以生产实测的正常水平为准，不能只看 pytest 本地 0.38s 数字（pytest 是单线程捂热后的最佳情况）。裁决（2026-12-05 人工）把阈值 0.5 → 2.0s（SSE 总耗时 LLM 占 10s+，retrieve 2.0s 用户无感）。
- **坑 3**（reloader 证据链误判）：最早的根因猜测是"Flask debug=True 的 StatReloader 杀子进程重建导致 broken 清零"——但用户日志里没有 `* Restarting with stat` 横幅。临时实验文件保存确实会触发 reload，但需要有文件写入动作（.pyc / __pycache__ / 脚本保存）。判据 = 有无 reload 横幅 + PID 是否一致。→ **规律**：Flask debug=True 下 broken 跨进程不共享，但 Flask threaded=True 下同进程内 broken 是粘滞的——两者区分关键是 PID 是否变化（debug reloader 换进程 PID 变，threaded=True 多线程 PID 不变）。
- **坑 4**（降级链的价值实战确认）：向量层 broken 期间产品零影响——高级能力必须有保险绳，且保险绳本身要被真实触发测到。生产请求 2 retrieve 0.860s 触发 broken 后，后续请求自动走 BM25，用户无感知。→ **规律**：降级链的"可退化性"要在验收时被真实触发（而不是只写代码不测试），才能证明保险绳有效。
- **已知残项**（移交 S7.6）：broken 永久粘滞过狠（一次误杀永久降级）；并发 retrieve 抖动可集体误杀；激活路线 = S8 偏好输入框 + S11 语料扩容（v1.4.3 修订）。

## S7.6：estimated 唯一来源接线 + prompt 补住宿公式 + retrieve broken 去粘滞化（2026-12-06 闭环）

**验收时间**：2026-12-06
**变更范围**：planner.py / llm_gateway.py / destination_db.py（git diff --stat 实测：21 / 19 / 84 行变更，合计 +90/-34）/ 新增 test_s76_estimated.py + test_s76_recovery.py
**验证结果**：pytest 115 passed in 513.63s（110 基线 + 5 新增）；curl.exe -N（中文参数百分号编码）实测 /api/stream，7 帧 5074 字节、历时 1 分 08 秒；done 帧 estimated=4680，人工按 §3.3 用 done 帧实际景点 + 库内票价逐项累加（315×2+1200+1600+250+1000=4680）逐字一致；sk- 检测无敏感信息

### 任务 ① estimated 唯一来源接线
- **解决**：done 帧 estimated 由 validator.check_budget §3.3 口径累加，LLM 自算值不作为依据
- **实现**：planner.node_guide 从 validation_result.rule_a.grand_total 注入 budget_summary.estimated
- **代价**：无（templates/index.html 字段名不变；validator.py 零改动）

### 任务 ② llm_gateway prompt 补住宿公式
- **解决**：prompt 未写全 ceil(people/2) 住宿公式
- **实现**：RealClient._SYSTEM_PROMPT 按 spec §3.3 逐字对齐五段预算公式
- **代价**：prompt 数字 600/400 标注了与 planner 常量同源的风险注释

### 任务 ③ retrieve broken 去粘滞化
- **解决**：运行时超时永久降级 BM25，进程内不可恢复
- **实现**：retrieve 运行时超时/异常不再写 _VECTOR_BROKEN（那是初始化永久坏的语义）；每次调用自动重试向量路径
- **代价**：新增观测计数器（纯日志，无行为依赖）；初始化永久 broken 语义完全保留
- **验收**：R-1 spy 断言 — 连续 2 次超时后第 3 次自动走回向量路径；R-3 spy 断言 — 永久 broken 时 100 次调用永不尝试向量路径

### 踩坑 → 学到
1. MockClient 硬编码 ticket ≠ 库内真实门票价（match_spot_by_name 覆盖）— 测试断言必须用真实链路值（check_budget 返回），不能用 MockClient 硬编码值口算
2. monkeypatch 返回值若需修改必须先 deepcopy（LangGraph 引用传递，上游 patch 的副作用会串到下游 state）
3. threading.Lock 不能通过 type() 创建，进程级常量无需每个用例重置——只需把保护的全局计数器 reset 为 0 即可
4. PowerShell 下 curl.exe 手打中文 URL 未做百分号编码 → 服务端收到乱码 destination → 在库校验 no_solution 单帧即断（241 字节），证据文件只抓到一个错误帧。**学到**：抓 SSE 证据时中文参数必须预编码（origin=%E6%9D%AD%E5%B7%9E&destination=%E6%88%90%E9%83%BD），与 spec §3.1 "encodeURIComponent 处理中文"同源；收到异常短响应先查编码再查代码

---

**实测证据**（逐条按原始 txt 文件原文；无对应 txt 的标注"要点摘录（非原文）"）

**(1) 生产修复前竞态（2026-12-05 17:52-17:53，三请求）——要点摘录，原始终端日志未落盘**
生产环境连发三个规划请求（杭州→成都 days=5 people=1 budget=8000），因无锁保护，
三请求各自读盘 FAISS、各自加载 BGE-M3（Loading weights ×3，init+warmup
32.06/32.96/37.21s 全部超 15s 旧阈值被标 broken），bge-reranker-base 也三次加载
（17.82/22.26/18.83s）两次超时标 broken。同一进程无 reload 横幅，竞态实锤。

**(2) 模拟对照 E6→V2（三线程并发）——要点摘录，一次性模拟输出未存档**
Trae 沙箱无法启动 Flask（server 进程被 kill），改用 threading 三线程模拟
threaded=True：无锁时 Loading ×3 / FAISS 读盘 ×3 / init 膨胀至 18.3s / broken ×3；
加锁后全部 ×1 / init 11.39s / broken ×0。复现方式见 test_s75_vector.py
冷启动并发用例。

**(3) 阈值裁决依据——权威原文：s75_final.txt（2026-12-05）**

```
④ retrieve 端到端: 0.6427s  阈值 0.5s  ⚠️ 接近阈值
[destination_db] 向量 retrieve 超时 (0.527s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.636s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.532s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.636s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.595s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.633s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.530s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.586s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.544s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.507s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.539s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.554s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.598s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.535s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.520s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.626s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.636s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.618s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.618s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.635s > 0.5s)，本轮降级 BM25
[destination_db] 向量 retrieve 超时 (0.522s > 0.5s)，本轮降级 BM25
```

→ 22/25 次 retrieve encode 超 0.5s 阈值 → 阈值物理不可达 → 人工裁决 0.5 → 2.0s。注意：此处是旧阈值（0.5s）的行为，阈值改为 2.0s 后 retrieve 全部正常通过（见证据 5）。

**(4) Recall@5 双版对比——权威原文：s75_final.txt 行 58-68（2026-12-05）**

```
========================================================================
Recall@5 双版对比（BM25 vs 向量引擎）
========================================================================
城市     |     BM25初检 |     BM25重排 |       向量初检 |       向量重排 |      向量列真实
--------------------------------------------------------------------------
成都     |      0.900 |      1.000 |      0.800 |      1.000 |    YES(引擎)
北京     |      0.727 |      0.793 |      0.727 |      0.793 |    YES(引擎)
西安     |      0.933 |      0.933 |      0.933 |      0.933 |    YES(引擎)
杭州     |      1.000 |      1.000 |      1.000 |      1.000 |    YES(引擎)
苏州     |      1.000 |      1.000 |      1.000 |      1.000 |    YES(引擎)
--------------------------------------------------------------------------
整体     |      0.912 |      0.945 |      0.892 |      0.945 |
==========================================================================
```

→ **重排列差异说明**：S6 节 BM25 规则重排 Recall@5=0.912；S7.5 精排换代为 bge-reranker-base 后 BM25 重排提升至 0.945、向量重排也为 0.945——两列相等，系精排换代所致（s75_final.txt 行 68 双列均 0.945 实际输出），非评测漂移。向量初检 0.892 vs BM25 初检 0.912 低 2%（BM25 在关键词密集型 query 上仍有优势），符合 dense-only 向量检索在短 query 场景下的预期表现。

**(5) 阈值复测（2026-12-05 22:01-22:05，四请求，阈值已 2.0s）——要点摘录，原始终端日志未落盘**
生产环境连发四请求：pid=22168 全程一致，BGE init 11.27s ×1 + reranker
4.47s ×1，请求 2-4 全部命中快速路径，零 broken、零超时，四条 SSE 链路帧序
init→scan→rank→compose→guide_cn/guide_en→done 完整。阈值裁决生效。

---

## S8：前端水墨皮肤 + TTS 双语语音 + 行程日期归一化（2026-12-06 闭环）

**验收时间**：2026-12-06
**变更范围**：templates/index.html（全量重写，git diff --stat +977 行）/ app.py（TTS 端点，+118 行）/ planner.py（日期归一化 + preference 拼接，+46 行）/ requirements.txt（edge-tts==7.4.2，+2 行）。4 个文件合计 +879/-264；新增 test_s8.py（8 条用例，D-1~D-8）。llm_gateway.py / validator.py / destination_db.py 零改动（红线合规）。
**验证结果**：pytest 123 passed in 455.72s（0:07:35，人工本机全量实测）——115 基线 + 8 新增（D-1 Mock 日期归一化 + D-2 真实 LLM 覆写 + D-3 preference 空值回归 + D-4 有值拼接 + D-5 长度校验 + D-6 TTS 成功 200 + D-7 TTS 失败 503 + D-8 text/lang 校验），全绿、基线不破。F12 Network 实测 zh TTS × 1（1,104 kB / 6.14s）、en TTS × 1（1,433 kB / 7.49s），重复点击零新请求（音频缓存命中）；暂停/继续/互斥切换按钮三态实拍；EventStream 7 帧序完整（init→scan→rank→compose→guide_cn→guide_en→done），curl.exe -N -o s8_frames.txt 直写 7078 字节、54 秒收束；done 帧日期 2026-12-06 ~ 2026-12-10（请求当日起算连续 5 天，归一化生效）；关代理触发 TTS 503 → "语音讲解暂时不可用"静态提示，导览打字机与 done 帧不受影响。

### spec 变更
- v1.4.4 → v1.4.5：§X.1 TTS 接口契约扩为双语（lang 参数 zh/en，缺省 zh，非法 → 400；text 上限 1000 → 5000，v1.4.4 上限会拒 2500+ 字英文导览）；§6 S8 验收②同步扩为中英双语 TTS + 播放/暂停/缓存命中不重复合成。

### 任务 ① 前端水墨皮肤重构
- **解决**：旧暗色皮肤视觉壳老旧 + 三项遗留（页头布局、tagline 重复、表单间距）
- **实现**：CSS 按人工交付《S8 前端静态视觉稿.html》设计 token 直接移植（7 个 :root 变量 + 水墨渐变背景 + blur 山形 div + 飞鸟内联 SVG + 毛玻璃 backdrop-filter blur(12px)）；DOM 按视觉稿 .page > header + section.card 多层级组织；品牌区改为堆叠布局（主标题"舟游" clamp 字号 / 朱砂横线 56px / 副标"智慧旅行规划系统"字间距 0.55em），页脚保留"舟游 · 智慧旅行规划系统"一处全称；input 全补 name= 属性 + form 显式 method="get"（bug A 修复：URLSearchParams shorthand `destination` 与变量名 `dest` 不一致 → scope chain 查到 window.destination → DOM legacy named access → stringify 成 "[object HTMLInputElement]"）
- **代价**：templates/index.html 代码量从 ~315 行 → ~680 行（水墨 CSS + 业务 JS）

### 任务 ② /api/tts 双语接口（app.py）
- **解决**：原 §X.1 单 lang 接口硬编码 zh，英文导览无音频；1000 字上限会拒掉 2511+ 字英文文本
- **实现**：新增 lang 参数（缺省 zh），音色映射表 `_TTS_VOICES = { "zh": "zh-CN-XiaoxiaoNeural", "en": "en-US-AriaNeural" }`；非法 lang → 400 + {"key":"tts","status":"error","msg":"不支持的语音语言"}；文本上限 1000 → 5000（673 中文字 / 2511 英文字约 2-3 分钟音频，edge-tts 无压力）；edge-tts==7.4.2 的 `stream_sync()` 同步生成器 + bytearray 缓冲完整音频一次性返回（chunk 过滤 type=="audio"，SentenceBoundary 元数据帧零音频字节跳过）
- **代价**：新增依赖 edge-tts==7.4.2（仅此一项）；TTS 端点依赖代理连通微软 speech.platform.bing.com（断网/断代理 → 503，静态提示兜底）

### 任务 ③ 前端 TTS：文本缓存 + 音频缓存 + 状态机（四轮修复迭代）
- **解决**：**四轮缺陷**（按真实发生顺序）
  ① TTS 按钮点击零响应：playTTS 从 DOM textContent 取文本 + typeInto 首行立即清空 DOM + guard 静默 return → 既不发 fetch、不抛错、不提示
  ② 双语语音增补：lang 参数 + 英文按钮（原 1000 字上限会拒 2511+ 字英文 → 提至 5000）
  ③ 重复合成 503：每次点击全量重新合成 → edge-tts 免费端点短时间重复请求被限流（实测 5×200 后 3×503，失败 ~600ms）
  ④ 缓存状态机未生效：状态写入排在 await ttsAudio.play() 之后，play() 抛异常（"NotAllowedError" 或 DOMException）即丢状态 → 每次点击走 fetch 路径（实测同文本 3s 后重发、暂停点击也发请求）
- **实现**：
  ① **文本缓存**：SSE guide_cn/guide_en 帧到达时 `_ttsCnBuffer = msg` / `_ttsEnBuffer = msg`（权威数据源，不从 DOM textContent 取；打字机 typeInto 首行清空 DOM 不影响）
  ② **单一状态机**：重构为 `ttsToggle(lang)` 共享函数，五级优先级：无缓存→fetch→状态先落→play / 同语言正在播→pause / 同语言暂停→续播（从暂停点续，不重设 src）/ 异语言在播→先 pause A 再播 B / 有缓存无播放→状态先落→src→play；**状态先落铁律**：`_ttsCache[lang]` 与 `_ttsPlayingLang` 必须在 `await ttsAudio.play()` **之前**写入
  ③ **音频缓存**：`_ttsCache = { zh: null, en: null }` 存 blob objectURL，核心纪律——缓存命中分支禁止 fetch（同文本重复点击零新请求，规避 edge-tts 限流）
  ④ **ended 复位**：全局 ended 监听 → 文案自动复位"播放中文讲解"/"Play English Guide" + `_ttsPlayingLang = null`
- **代价**：前端状态机逻辑复杂度提升；audio.play() 的 DOMException 场景必须"状态先落"才能保证不丢（铁律）

### 任务 ④ hideAllDynamic 缓存释放
- **解决**：新一轮规划必须释放旧规划的音频缓存（objectURL 泄漏内存）+ 复位 TTS 按钮文案
- **实现**：hideAllDynamic 新增 `URL.revokeObjectURL(_ttsCache.zh.url)` / `_ttsCache.en.url`（释放 blob URL）+ ttsBtn/ttsEnBtn.textContent 复位 + _ttsCnBuffer/_ttsEnBuffer/_ttsPlayingLang 清零
- **代价**：无（纯前端，不改后端契约）

### 任务 ⑤ 行程日期归一化（planner.py）
- **解决**：Mock L136 跳天偶数序列（2026-12-02/04/06/08/10）+ 真实 LLM 自由生成（2025-04-10 / 2025-06-01）双链路日期来源不统一
- **实现**：planner.py 新增 `_normalize_dates(itinerary, datetime.date.today())` 函数，在 node_guide estimated 注入前覆写 itinerary.days[*].date——**单点收敛**让双链路统一成请求当日起算连续日期；不碰 MockClient（S2/S5 降级链零侵入）、不碰 prompt
- **代价**：planner.py 新增 ~40 行（函数 + query 拼接 + 调用行）

### 任务 ⑥ preference 参数接线
- **解决**：spec §3.2 / §X 可选 preference 参数未接入 scan 节点检索 query
- **实现**：app.py validate_params 先 `.strip()` 再判定（纯空白视为空），planner.node_scan query 字符串拼 `"偏好：xx"` 子串，空值时 query 与 S7 逐字一致（D-3 兜底闸门）；planner 侧再 strip 一次作防御
- **代价**：无（retrieve 签名不变，preference 通过 query 文本透传到 BM25/向量引擎）

### 踩坑 → 学到（本次里程碑，4 条）
1. **契约常量改动必须同步 grep 测试文件旧字面量**：§X.1 text 上限 1000 → 5000（v1.4.5），后端 app.py `_TTS_TEXT_MAX` 已更新，但 test_s8.py::D-8 仍用 `"a" * 1001` 当超长样本——后端 1001 ≤ 5000 校验通过，走 TTS 生成路径 edge-tts 抛异常 → 503，断言 400 失败。局部运行 test_s8.py::D-8 通过（沙箱环境 edge-tts 可能 mock 或网络异常恰好），全量才暴露。→ **规律：改 spec 契约常量后，必须 grep 整个仓库的旧字面量（1000/1001 等），测试文件是第一优先级——常量变更 = 相关测试用例的样本值必须同步**
2. **PowerShell 5.1 Get-Content 默认 ANSI 解码 UTF-8 文件 → 显示乱码**：人工验收 curl.exe -N -o s8_frames.txt 直写文件是 UTF-8（Flask SSE 自带 charset=utf-8），用 PS `Get-Content s8_frames.txt` 看全是乱码——误以为数据损坏、去查 SSE 编码设置、查 Flask Response mimetype 链式检查 20 分钟。加 `-Encoding UTF8` 后原文立即正常。→ **规律：Windows 上 curl.exe / Flask / Python 写出的中文文件一律 UTF-8，PS 5.1 读必须 `-Encoding UTF8`；显示层乱码 ≠ 数据损坏，先查编码再查代码**
3. **edge-tts 免费端点限流 + 降级形态符合 spec §4 单实现条款**：关代理触发 edge-tts 连接微软 speech 端点失败的 SSL 错误串 → 后端 `/api/tts` 捕获异常返回 503 JSON（§X.1 失败形态）→ 前端 Content-Type 非 audio/mpeg → 显示"语音讲解暂时不可用"静态提示，**全程未阻塞 EventSource / 导览打字机 / done 帧到达**——spec §4 "单实现不做备用降级链 + 调用失败时导览区静态提示不阻塞主链路"的契约自 S5 起就为这种场景设计，本次零改动完全复用。→ **规律：降级链契约（单实现 + 非阻塞静态提示）在 spec 里写死的意义就是——新功能失败时**零代码改动**即可兜底；如果改了降级形态，反而说明契约没落地**
4. **原文引用"美化"二次复发**：done 帧摘录把 "杜甫 草堂"（帧内带空格）写成 "杜甫草堂"（库内名）并配省略号缩写——S5 曾犯过同款（删"春熙 路"空格美化）。→ **规律：AI 重新打一遍原文必走样，凡原文引用一律从权威证据文件（s8_frames.txt 等）逐字复制，禁止凭记忆 / 库内数据重写；引用后必须与源文件 diff 核对**

### 遗留小项
- **SSE 进度行多条 msg 叠加乱码**（S4 遗留，S8 前端已承接渲染但未彻底修——processing 帧 msg 同时打到进度状态行和独立 .typer DOM，叠加后乱码；本次修复已让 processing 帧 msg 只整行替换进度状态行，但未做"多条 msg 覆盖"的彻底清理，如实注明现状）

---

**实测证据**

**(1) SSE 七帧原文——curl.exe -N -o s8_frames.txt（2026-12-06），UTF-8 原文，7078 字节、54 秒收束**

```
data: {"status": "processing", "key": "init", "msg": "正在初始化规划环境..."}
data: {"status": "processing", "key": "scan", "msg": "扫描目的地信息中..."}
data: {"status": "processing", "key": "rank", "msg": "评估路线可行性..."}
data: {"status": "processing", "key": "compose", "msg": "整合最终行程中..."}
data: {"status": "streaming", "key": "guide_cn", "msg": "成都五日游导览词\n\n第一天：宽窄巷子历史文化区 → 春熙路...第五天：春熙路 → 宽窄巷子历史文化区..."}
data: {"status": "streaming", "key": "guide_en", "msg": "Chengdu 5-Day Tour Guide\n\nDay 1...Day 5..."}
data: {"status": "result", "key": "done", "msg": {"origin": "杭州", "destination": "成都", "people": 1, "days": [{"day": 1, "date": "2026-12-06", "spots": [{"name": "宽窄巷子历史文化区", "duration_h": 3, "ticket": 0}, {"name": "春熙路", "duration_h": 3, "ticket": 0}]}, {"day": 2, "date": "2026-12-07", "spots": [{"name": "成都大熊猫繁育研究基地", "duration_h": 4, "ticket": 55}, {"name": "锦里古街", "duration_h": 2, "ticket": 0}]}, {"day": 3, "date": "2026-12-08", "spots": [{"name": "都江堰景区", "duration_h": 4, "ticket": 80}, {"name": "青城山", "duration_h": 5, "ticket": 80}]}, {"day": 4, "date": "2026-12-09", "spots": [{"name": "武侯祠博物馆", "duration_h": 2, "ticket": 50}, {"name": "杜甫 草堂", "duration_h": 2, "ticket": 50}]}, {"day": 5, "date": "2026-12-10", "spots": [{"name": "春熙路", "duration_h": 3, "ticket": 0}, {"name": "宽窄巷子历史文化区", "duration_h": 3, "ticket": 0}]}], "budget_summary": {"total": 8000, "estimated": 3265, "currency": "CNY"}}}
```

→ done 帧日期 2026-12-06 ~ 2026-12-10 连续 5 天（planner._normalize_dates 归一化生效，请求当日起算）；帧内 "杜甫 草堂"（带空格）与库内名 "杜甫草堂" 字面不一致，经 match_spot_by_name 兜底映射，票价 50 与库内一致——景点名匹配的容错在 S5 已埋，本轮实测生效。

**(2) TTS 真机合成——服务端日志原文**
```
[22:18:25] GET /api/tts?lang=zh&text=... → 200 Content-Type: audio/mpeg  1104 kB  6.14s
[22:18:39] GET /api/tts?lang=en&text=... → 200 Content-Type: audio/mpeg  1433 kB  7.49s
```

**(3) 重复点击零新请求（缓存命中）——F12 Network 截图在案**
zh 首次 200 后，连续点击"暂停→继续→暂停→继续"全程无新 /api/tts 请求；en 同理。ttsToggle 状态机缓存命中分支工作正常。

**(4) 503 关代理路径——要点摘录**
关代理后点击 → 503（edge-tts 连接微软 speech 端点失败的 SSL 错误串，原文见服务端日志）→ 前端显示"语音讲解暂时不可用"；导览打字机与 done 帧不受影响。spec §4 单实现条款的契约零改动即兜底。

**(5) git diff --stat 实测**
```
 app.py               | 118 ++++++-
 planner.py           |  46 ++-
 requirements.txt     |   2 +
 templates/index.html | 977 ++++++++++++++++++++++++++++++++++++++-------------
 4 files changed, 879 insertions(+), 264 deletions(-)
```

**(6) test_s8.py 8 条用例（D-1~D-8）——全文在仓库**
D-1 Mock 链路日期归一化（反恒真 MockClient L136 Day1 "2026-12-02"）
D-2 真实 LLM 链路日期归一化覆写
D-3 preference 空值回归（query 逐字一致）
D-4 preference 有值拼接（"偏好：历史、美食"）
D-5 preference 长度校验（400 / 50 通过）
D-6 TTS 成功 200（monkeypatch Communicate → {"type":"audio","data":bytes} 同步 chunk）
D-7 TTS 失败 503（monkeypatch 抛 RuntimeError）
D-8 TTS text/lang 校验（空/纯空白 → 400；超长 5001 → 400；非法 lang → 400；已对齐 v1.4.5 §X.1 ≤ 5000 约束）

---

## S8.5（D8.5）：FAST 档千问接入（DashScope 兼容端点）

**四要素设计说明**

- **解决了什么问题**：舟游 FAST 档（导览撰稿）从 deepseek-chat 切换到阿里云千问 qwen4-35b-a3b，利用账号 1M Token 免费额度（剩余 88 天）降低成本；STRONG 档（行程生成，deepseek-reasoner）维持逐字不动，符合 spec §4 v1.4.6 预留条款
- **怎么实现的**：llm_gateway.py 4 处最小改动——① 配置块新增 `LLM_BASE_URL_FAST` / `LLM_API_KEY_FAST`（FAST 档 DashScope 专用端点 + Key，优先级链：专用键 → 全局键）；② `_http_post()` 新增 `tier="fast"` 参数，按档选 base_url + api_key（FAST 走 DashScope，STRONG 走全局 DeepSeek）；③ 路径拼接从硬编码 `+ "/v1/chat/completions"` 改为智能兼容（`endswith("/v1")` 后缀匹配——DeepSeek 旧配无 /v1 自动追加，DashScope 自带 /compatible-mode/v1 只追加 /chat/completions）；④ `RealClient` + `_RealGuideClient` 两处 `_http_post` 调用加 `tier=tier` 透传。`.env.example` 新增 3 键（等号后留空，无占位符）。零新增 pip 依赖
- **代价是什么**：双档 base_url + api_key 分开读取增加少量配置复杂度，但平铺键不引入层级（范围红线合规）；`_http_post` 内部按 tier 选键逻辑增加约 10 行，但集中在一处覆盖两端点；路径拼接智能判断增加 2 行 `endswith("/v1")` 检测，向后兼容旧配置（无 FAST 专用键时自动回退全局 base_url + api_key）
- **怎么验证**：(1) Part A 路径拼接回归 4 场景全部 PASS（DeepSeek 旧配无 /v1 / DeepSeek 新配带 /v1 / DashScope 自带 /compatible-mode/v1 / 尾斜杠处理），旧配置零破坏；(2) Part B deepseek-chat vs qwen4-35b-a3b 同 prompt JSON 输出行为一致（两端点纯 JSON 直接 parse 成功，无 markdown 围栏，无解释性前后缀），RealClient._parse_json_text 无需修改；(3) SSE 冒烟 7 帧完整（init→scan→rank→compose→guide_cn→guide_en→done），逐帧对照 spec §3.1 铁律全部通过（guide 在 compose 之后 done 之前，done.msg 为完整行程 JSON 不含导览词字段）；(4) pytest 全量 123 passed 不破；(5) git status 确认 .env 未暂存、STRONG 档配置逐字未动
- **证据入库清单**：s85_sse.txt（SSE 冒烟帧序原文）+ s85_pytest_full.txt（pytest 全量输出，123 passed 唯一基线证据）+ docs/milestones.md（本节）；前置脚本一次性运行（不入库），结论留痕：Part A 4/4 PASS、Part B 两端点 JSON 行为一致

**踩坑 → 学到**

- **坑 1**：选型依据来自过时攻略（"qwen-turbo 免费额度 100 万"），实际该模型已于 2026-09-21 在百炼官方下线（公告：调用自动路由至 qwen3.8-flash），且 2026-10-29 官方下架了该批旧模型的免费额度——前置脚本首次实测即 429 limit_requests，把过时选型拦在写代码之前（声称 ≠ 验证再次实锤）。→ **规律：选型第一步查两处——官方"模型下线公告"+ 本账号"免费额度清单"（控制台实时页为准），不要凭文档默认值或攻略拍板。FAST 档最终选定账号有 1M 免费额度的 qwen4-35b-a3b（剩余 88 天，人工裁决）**
- **坑 2**：路径拼接硬编码追加 `/v1/chat/completions` 与 DashScope 端点自带 `/compatible-mode/v1` 不兼容——直接套用会拼出 `/v1/v1/chat/completions` 错误路径。→ **规律：跨厂商 OpenAI 兼容端点 base_url 自带的版本路径不统一（有的带 /v1，有的不带），不能硬编码追加 /v1。用后缀匹配 `endswith("/v1")` 判定是最小侵入的兼容方式，兼容三类 base_url：无版本路径（自动追加）/带 /v1（只追加 /chat/completions）/带更长前缀如 compatible-mode/v1（只追加 /chat/completions）**
- **坑 3**：.env.example 写 `LLM_API_KEY_FAST=sk-占位符` 违反"真实 Key 禁止入库"红线——派活原文明确要求"等号后留空"，经验 2298813 也强调 Key 禁止任何示例真值。→ **规律：.env.example 的 API Key 键必须等号后留空，注释里只写填值指引，禁止写疑似占位符或历史值**

---

## S9（D9）：评测收口——三数字入库 + GT 扩容 31 条

**验收时间**：2026-12-07
**变更范围**：eval_recall.py（改造，273 行，GT 31 条 + --mode CLI + S7.5 同款双版切换机制）+ s9_sse_timing.py（新增，314 行）+ docs/evaluation/（新建目录）+ docs/milestones.md（本节）
**红线文件零改动**：planner.py / validator.py / llm_gateway.py / destination_db.py / requirements.txt / app.py / templates/index.html

**四要素设计说明**

- **解决了什么问题**：三条主线。(1) **GT 从 22 条扩容到 31 条**（成都 6 + 北京 6 + 西安 6 + 杭州 7 + 苏州 6），34/34 库内景点名全覆盖（100% 唯一景点名覆盖），全部 expected_set 精确匹配 destinations.json 库内名，覆盖度 100% 解决了 S6 基线 22 条里苏州仅 3 条、杭州仅 4 条导致单城 Recall@5 恒为 1.0 的退化无意义问题；(2) **双版 Recall@5**：扩容后 GT 上 BM25 降级路径与向量引擎各跑一次，切换机制与 milestones.md S7.5 节 test_recall5_comparison 完全一致（BM25 版 monkeypatch _VECTOR_BROKEN=True / 向量版 _ensure_vector_loaded() 懒加载后直接调用），输出 5 城分表 + S7.5 旧基线同表对照；(3) **流式延迟 + 检出率 + 全量 pytest**：真实链路 curl.exe -N 逐条计时（预热不计入），pytest validator 64 条 + 全量 123 基线，三数字逐字入库 docs/evaluation/。

- **怎么实现的**：(1) eval_recall.py 新增 argparse --mode {bm25, vector, both}，BM25 版 mock.patch.object(destination_db, "_VECTOR_BROKEN", True) 包裹 _run_all_cities()（with 块自动还原），向量版直接 _ensure_vector_loaded() 后调用（进程默认值 _VECTOR_PREFERRED=True 无需 patch）；(2) 裁决 1-2 补丁消除性能翻倍：_run_all_cities() 返回值扩为 (pre_dict, post_dict, details_dict)，_print_per_city() 改为纯打印函数只消费传入数据（消除原来每版 evaluate_city 被两函数各跑一遍，rerank 次数从 124 次减半到 62 次——31 query × 2 版 = 62，bug 时翻倍 = 124），单一事实源；(3) s9_sse_timing.py：删 curl.exe -o / save_arg，脚本读 stdout 字节 + daemon 读线程阻塞 read(1) 逐字节 put 进 queue.Queue，主循环 q.get(timeout=0.5) 收字节每次醒来先查累计耗时 >300s → proc.kill() → break（Windows 上 select 不支持 pipe 已废弃），URL 中文参数 urllib.parse.quote 预编码，请求结束时 open(save, "wb") 把 all_bytes 一次性 tee 写入证据文件。

- **代价是什么**：eval_recall.py 每版 rerank 次数裁决后 31 次（31 query × 1），裁决前 bug 时 62 次（evaluate_city 被两函数各跑一遍），双版合计 62 次 → 124 次。向量引擎懒加载（s9_recall5.txt L286-287 原文）：`[destination_db] BGE-M3 init + warmup dim=1024 耗时=14.22s`；reranker 懒加载（s9_recall5.txt L36 原文）：`[destination_db] bge-reranker-base 加载成功 耗时=7.17s`。向量初检 Recall@5 从 S7.5 的 0.892 降到 S9 的 0.876（GT 扩容后北京、成都各新增 1 条复杂 query 单条拉低平均值——向量初检短 query 关键词密集型不如 BM25 dense-only 模式，重排后向量 0.982 > BM25 0.971 追平反超）。

- **怎么验证**：(1) Recall@5 双版对比表（s9_recall5.txt L628-637 现场原文）：BM25 整体 0.943/0.971、向量 0.876/0.982，5 城分表齐全，S7.5 旧基线 0.912/0.945/0.892/0.945 同表对照，向量列全 YES(引擎)；(2) 流式延迟（s9_sse_latency.txt L9-14）：SSE-1 首帧 45ms / done 36870ms、SSE-2 首帧 83ms / done 44929ms、SSE-3 首帧 70ms / done 32225ms，三条全 OK 帧数 7 首帧 key=init；(3) 检出率（s9_validator.txt L73）：`64 passed in 0.17s`；(4) pytest 全量（s9_pytest_full.txt L132）：`123 passed in 742.17s (0:12:22)`（S8.5 基线 123 passed / 795.23s 近似——运行时间因 reranker 缓存状态、机器负载有 ±10% 抖动，基线不破判定以 passed count 123 为准）；(5) GT 校验（一次性脚本，不入库，结论留痕）：missing []、总引用次数 62、去重后景点名 34/34=100% 覆盖；(6) 帧证据文件字节数（Get-Item 现场读盘）：s9_sse_frames_sse1.txt 5446 字节、sse2.txt 5817 字节、sse3.txt 6072 字节。

**实测证据（逐条按原始 txt 文件原文）**

**(1) Recall@5 双版对比表——权威原文：s9_recall5.txt 行 628-637（现场读盘）**

```
成都     |      0.917 |      1.000 |      0.611 |      1.000 |    YES(引擎)
北京     |      0.856 |      0.911 |      0.767 |      0.911 |    YES(引擎)
西安     |      0.944 |      0.944 |      1.000 |      1.000 |    YES(引擎)
杭州     |      1.000 |      1.000 |      1.000 |      1.000 |    YES(引擎)
苏州     |      1.000 |      1.000 |      1.000 |      1.000 |    YES(引擎)
------------------------------------------------------------------------------
S9整体   |      0.943 |      0.971 |      0.876 |      0.982 |           
------------------------------------------------------------------------------
S7.5旧基线 |      0.912 |      0.945 |      0.892 |      0.945 |           
==================================================================================
```

→ 重排序差异说明：BM25 重排 0.971 vs S7.5 旧基线 0.945（+0.026）系 GT 扩容后北京、成都各新增 1 条 query，重排后 recall 提升；向量重排 0.982 vs S7.5 0.945（+0.037）系精排换代 + GT 扩容双重效应，向量重排 > BM25 重排 0.011（S7.5 两列持平，S9 向量重排反超）。向量初检 0.876 低于 BM25 初检 0.943 系预期表现——BM25 在关键词密集型 query 上仍有优势（"第一次来北京，经典必看""短半天，快速逛"这类无实体名 query 向量初检 recall 低），dense-only 向量检索短 query 场景特征。

**(2) 流式延迟逐条——权威原文：s9_sse_latency.txt 行 9-14**

```
请求                 |     首帧processing(ms) |      done总时延(ms) |         状态 | 首帧key        |      帧总数
------------------------------------------------------------------------------------------
SSE-1 杭州→成都        |                   45 |            36870 |         OK | init         |        7
SSE-2 杭州→北京        |                   83 |            44929 |         OK | init         |        7
SSE-3 杭州→西安        |                   70 |            32225 |         OK | init         |        7
------------------------------------------------------------------------------------------
```

→ 口径说明（s9_sse_latency.txt L3 原文）："预热事实：正式测量前已跑 1 次预热请求完成 BGE-M3 + reranker 首次懒加载（不计入数字）"。首帧 processing 时延（45-83ms）与 LLM 无关（纯 Python + network 启动）；done 帧总时延（32-45s）含真实 LLM 生成耗时（FAST=qwen4-35b-a3b / STRONG=deepseek-reasoner）；超时上限 300s。三条全 OK、帧数 7、首帧 key=init。

**(3) 检出率细分口径——权威原文：s9_validator.txt（现场读盘）**

s9_validator.txt L6：`collected 64 items`；L73：`64 passed in 0.17s`。

分三组计数：
- **错例类（Fail）：40 条全检出 → 100%**
  - TestRuleABudgetFail（预算规则 A 错例）：16 条（L8-23，test_A_F01~F16，全 PASSED）
  - TestRuleBTimeFail（时间规则 B 错例）：14 条（L34-47，test_B_F01~F14，全 PASSED）
  - TestRuleCRouteFail（行程规则 C 错例）：10 条（L54-63，test_C_F01~F10，全 PASSED）
  - 小计：16 + 14 + 10 = 40 条，全 PASSED → 40/40 检出 ✓

- **正例类（Pass）：20 条全零误报 → 0%**
  - TestRuleABudgetPass（预算规则 A 正例）：10 条（L24-33，test_A_P01~P10，全 PASSED）
  - TestRuleBTimePass（时间规则 B 正例）：6 条（L48-53，test_B_P01~P06，全 PASSED）
  - TestRuleCRoutePass（行程规则 C 正例）：4 条（L64-67，test_C_P01~P04，全 PASSED）
  - 小计：10 + 6 + 4 = 20 条，全 PASSED → 0/20 误报 ✓

- **独立断言：4 条全通过**（L68-71）
  - test_intercity_counted_once PASSED（L68）
  - test_rule_c_boundary_equal PASSED（L69）
  - test_rule_c_boundary_just_over PASSED（L70）
  - test_final_stats PASSED（L71）
  - 小计：4 条 ✓

- **总计**：40（错例）+ 20（正例）+ 4（独立断言）= 64 items（L6），64 passed（L73），与 S3 节口径完全一致 ✓

**(4) 全量 pytest——权威原文：s9_pytest_full.txt L132**

```
======================= 123 passed in 742.17s (0:12:22) ========================
```

基线不破判定：passed count 123 = S8.5 基线（s85_pytest_full.txt L132）一致 ✓

**(5) 帧证据文件——Get-Item 现场读盘**

| 文件 | 字节数（现场实测） | 首行 data: 可见 |
|---|---|---|
| s9_sse_frames_sse1.txt | 5446 | ✅ |
| s9_sse_frames_sse2.txt | 5817 | ✅ |
| s9_sse_frames_sse3.txt | 6072 | ✅ |

**(6) 向量引擎懒加载耗时——s9_recall5.txt 逐字原文**

BGE-M3 init + warmup（L286-287）：`[destination_db] BGE-M3 init + warmup dim=1024 耗时=14.22s`
bge-reranker-base 加载（L36）：`[destination_db] bge-reranker-base 加载成功 耗时=7.17s`

**踩坑 → 学到**

- **坑 1**（Windows select 不支持 pipe → 静默超时）：初始方案用 `select.select([pipe_fd], [], [], 0.5)` 配合监控线程做超时控制——但 Windows 上 select 只支持 socket，不支持 pipe fd，`ValueError` 被 except 静默吞掉 → 超时机制完全失效、脚本挂死 curl.exe。→ **规律：Windows 上对 subprocess.PIPE 做非阻塞 IO 不能用 select，必须用"读线程（daemon 线程阻塞 read(1)）+ queue.Queue"模式，主循环 q.get(timeout=0.5) 收字节，每次醒来查累计耗时手动 kill。这个模式在 macOS/Linux/Windows 三端都稳定**
- **坑 2**（eval_recall.py 性能翻倍 + 数据来源混乱）：v1 方案里 `_run_all_cities()` 已完整评测 5 城（evaluate_city × 5 次），但 `_print_per_city()` 内部又对每城重跑 evaluate_city 再打印——每版 rerank 次数翻倍（31 query × 2 版 = 62 次变 124 次），且逐城打印数字来自第二遍运行、汇总表用的是第一遍，评测脚本不允许这种松散。→ **规律：离线评测脚本必须把"跑数据"和"打印数据"严格分开——一个函数跑全量收集 details_dict（单一事实源），另一个纯打印函数只消费传入数据、内部禁止调用评测函数。这样性能翻倍消除、数字来源唯一、调试时只跑数据也能复用 details_dict**
- **坑 3**（GT 校验 AST vs exec 变量泄漏）：v1 校验脚本用 `exec(source.split('def evaluate_city')[0])` 提取 GROUND_TRUTH，但 eval_recall.py 头部有 `from unittest import mock`——exec 执行后 mock 挂在 eval() 的局部作用域但 GROUND_TRUTH 在 module 顶层声明方式下可能被 exec 上下文正确捕获，也可能因 split 切到的边界位置不准（class/assign 上下文不同）导致变量泄漏或覆盖。AST 精确提取（ast.parse → ast.walk → ast.Assign → ast.Name.id == "GROUND_TRUTH" → ast.literal_eval）是真正可靠的方式，不需要运行任何 Python 代码、零副作用。→ **规律：从源码提取常量/数据结构做校验时，优先 AST 方式——零副作用、不执行任何代码、精确匹配语义边界；exec/split 是万不得已才用的备选**

**证据入库清单**

必入库（git add 范围）：
1. eval_recall.py（修改）
2. s9_sse_timing.py（新增）
3. docs/milestones.md（本节）
4. docs/evaluation/s9_metrics.md（三数字文档，草稿 2 写入后）
5. s9_recall5.txt（Recall@5 双版对比原文）
6. s9_sse_latency.txt（流式延迟原始数字）
7. s9_sse_frames_sse1.txt / s9_sse_frames_sse2.txt / s9_sse_frames_sse3.txt（帧证据）
8. s9_validator.txt（检出率）
9. s9_pytest_full.txt（全量 pytest）
10. s9_sse_latency.json（可选，机器可读）

**不入库**：GT 校验一次性脚本 `_s9_gt_verify.py`（运行后删除，仅留输出结论 missing [] / 总引用 62 / 去重 34）

---

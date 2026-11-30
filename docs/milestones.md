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

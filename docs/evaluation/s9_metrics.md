# S9 评测收口——三数字文档

> 口径：所有数字从 s9_*.txt 证据文件逐字复制，禁止"美化"式措辞改写。

---

## 数字一：Recall@5 双版对比

**GT 口径**：31 条（成都 6 + 北京 6 + 西安 6 + 杭州 7 + 苏州 6），全部 expected_set 精确匹配 destinations.json 库内名，34/34 唯一景点名覆盖 100%。
**切换机制**：BM25 版 monkeypatch _VECTOR_BROKEN=True（S7.5 同款）；向量版 _ensure_vector_loaded() 懒加载后直接调用（进程默认值 _VECTOR_PREFERRED=True 无需 patch）。向量列全 YES(引擎)。
**证据来源**：s9_recall5.txt 行 628-637（现场读盘原文）。

### 5 城分表

| 城市 | BM25 初检 | BM25 重排 | 向量初检 | 向量重排 | 向量列真实 |
|---|---|---|---|---|---|
| 成都 | 0.917 | 1.000 | 0.611 | 1.000 | YES(引擎) |
| 北京 | 0.856 | 0.911 | 0.767 | 0.911 | YES(引擎) |
| 西安 | 0.944 | 0.944 | 1.000 | 1.000 | YES(引擎) |
| 杭州 | 1.000 | 1.000 | 1.000 | 1.000 | YES(引擎) |
| 苏州 | 1.000 | 1.000 | 1.000 | 1.000 | YES(引擎) |

### 整体对比（vs S7.5 旧基线）

| 版本 | 初检 | 重排 |
|---|---|---|
| **BM25（S9）** | **0.943** | **0.971** |
| **向量（S9）** | **0.876** | **0.982** |
| BM25（S7.5 旧基线） | 0.912 | 0.945 |
| 向量（S7.5 旧基线） | 0.892 | 0.945 |

**注记**：BM25 版数字经 monkeypatch _VECTOR_BROKEN=True 降级路径测得（切换机制与 milestones.md S7.5 节留痕方法一致）。向量重排 0.982 > BM25 重排 0.971 系精排换代 + GT 扩容双重效应（S7.5 两列均 0.945 持平）。向量初检 0.876 < BM25 初检 0.943 系预期表现——BM25 在关键词密集型 query 上仍有优势。

---

## 数字二：流式延迟（逐条原始数字，禁止均值/中位数）

**链路配置**：真实链路 python app.py；FAST=qwen4-35b-a3b@DashScope / STRONG=deepseek-reasoner。
**预热事实**（s9_sse_latency.txt L3 原文）：正式测量前已跑 1 次预热请求完成 BGE-M3 + reranker 首次懒加载（不计入数字）。
**口径说明**：首帧 processing 时延（ms）与 LLM 无关（纯 Python + network 启动）；done 帧总时延（ms）含真实 LLM 生成耗时；超时上限 300s；帧证据由 s9_sse_timing.py tee 写入 s9_sse_frames_*.txt。
**证据来源**：s9_sse_latency.txt 行 9-14。

| 请求 | 首帧 processing(ms) | done 总时延(ms) | 状态 | 首帧 key | 帧总数 |
|---|---|---|---|---|---|
| SSE-1 杭州→成都 d=5 p=2 b=8000 | **45** | **36870** | OK | init | 7 |
| SSE-2 杭州→北京 d=3 p=1 b=5000 | **83** | **44929** | OK | init | 7 |
| SSE-3 杭州→西安 d=4 p=2 b=10000 | **70** | **32225** | OK | init | 7 |

---

## 数字三：检出率 + 全量 pytest

**检出率口径**（s9_validator.txt 原文，现场读盘）：

- **总 items**：s9_validator.txt L6：`collected 64 items`，L73：`64 passed in 0.17s`
- **40 错例全检出（100%）**
  - TestRuleABudgetFail：16 条（L8-23 test_A_F01~F16，全 PASSED）
  - TestRuleBTimeFail：14 条（L34-47 test_B_F01~F14，全 PASSED）
  - TestRuleCRouteFail：10 条（L54-63 test_C_F01~F10，全 PASSED）
  - 小计 16+14+10=40，全 PASSED
- **20 正例零误报（0%）**
  - TestRuleABudgetPass：10 条（L24-33 test_A_P01~P10，全 PASSED）
  - TestRuleBTimePass：6 条（L48-53 test_B_P01~P06，全 PASSED）
  - TestRuleCRoutePass：4 条（L64-67 test_C_P01~P04，全 PASSED）
  - 小计 10+6+4=20，全 PASSED
- **独立断言 4 条（L68-71，全 PASSED）**
  - test_intercity_counted_once / test_rule_c_boundary_equal / test_rule_c_boundary_just_over / test_final_stats

**全量 pytest 口径**（s9_pytest_full.txt L132）：
- 基线 N=123 不破（S8.5 收尾 795.23s 近似）
- `123 passed / 0 failed in 742.17s (0:12:22)`

---

## 证据文件索引（Get-Item 现场读盘）

| 文件 | 内容 | 字节数/行数 |
|---|---|---|
| eval_recall.py | GT 31 条 + --mode CLI + S7.5 同款双版切换 | 改造 |
| s9_sse_timing.py | 读线程+队列计时脚本（Windows 兼容） | 新增 |
| docs/milestones.md | S9 四要素 + 实测证据 + 踩坑→学到 | 追加 |
| s9_recall5.txt | Recall@5 双版对比原文（L628-637 为权威对比表） | 证据 |
| s9_sse_latency.txt | 流式延迟逐条原始数字（UTF-8 权威落盘） | 证据 |
| s9_sse_frames_sse1.txt | 杭州→成都 SSE 帧证据 | **5446 字节** |
| s9_sse_frames_sse2.txt | 杭州→北京 SSE 帧证据 | **5817 字节** |
| s9_sse_frames_sse3.txt | 杭州→西安 SSE 帧证据 | **6072 字节** |
| s9_validator.txt | 检出率 pytest 输出 | **64 passed** |
| s9_pytest_full.txt | 全量 pytest 输出（123 passed，基线唯一权威） | 证据 |
| s9_sse_latency.json | 机器可读（可选） | 可选证据 |

**不入库**：GT 校验一次性脚本（已删，仅留输出结论 missing [] / 总引用 62 / 去重 34）。

---

## 链路配置

- **向量引擎**：FAISS IndexFlatIP 34 条 dim=1024（data/vector_index.faiss 139KB）+ BGE-M3 dense-only + bge-reranker-base 精排（懒加载耗时 s9_recall5.txt L286-287：14.22s；L36：7.17s）
- **LLM 路由**：FAST=qwen4-35b-a3b@DashScope / STRONG=deepseek-reasoner
- **S7.5 旧基线对照**：Recall@5 四数字逐字从 milestones.md S7.5 节 L522 复制，零转写

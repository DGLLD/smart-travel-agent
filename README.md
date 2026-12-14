<div align="center">

# 舟游 · 智慧旅行规划系统

**输入出发地、目的地、天数、人数和总预算，得到一份经过规则校验的多日行程，以及配套的双语图文导览和语音——生成过程全程流式可见。**

<p>
  <img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License"/>
  <img src="https://img.shields.io/badge/Flask-SSE%20Streaming-green.svg" alt="Flask"/>
  <img src="https://img.shields.io/badge/LangGraph-State%20Machine-orange.svg" alt="LangGraph"/>
  <img src="https://img.shields.io/badge/RAG-FAISS%20%2B%20BGE--M3-purple.svg" alt="RAG"/>
  <img src="https://img.shields.io/badge/LLM-Mock%20%2F%20Real%20Dual--Route-red.svg" alt="LLM"/>
</p>

</div>

---

## 📖 项目简介

舟游是一个"生成 → 校验 → 回退"闭环的智慧旅行规划系统：LLM 负责生成结构化行程与撰稿，纯 Python 规则引擎负责审查预算、时间与路线可行性，不合规的行程自动回退重新生成。规划、校验、导览的全过程通过 SSE 实时推送到前端，用户能看到系统"正在思考什么"。

> **核心设计原则：LLM 只做生成，不做裁判。**
> 所有业务约束（预算够不够、时间撞不撞、路线通不通）由零 LLM 依赖的规则引擎裁决，模型幻觉无法直接落地为行程。

## ✨ 功能特性

- **一键规划多日行程** —— 一次请求即可生成按天拆分的完整行程，包含景点、交通、住宿与开销明细；每项开销按统一口径核算（门票/城际按人头，住宿 ceil(people/2) 间 × (days-1) 晚，市内交通 50 元/天，餐饮 100 元/人/天），总账可解释、可核对
- **行程质量有兜底** —— 预算可行性、时间碰撞、路线可达三条规则自动审查，不合规行程最多自动回退重生成 3 次，最终交付的行程一定过检
- **过程可视化** —— 基于 SSE 的逐事件流式输出，"生成 → 校验 → 回退 → 出结果"实时呈现，而非黑盒等待
- **双语智能导览** —— 基于 FAISS + BGE-M3 向量检索目的地知识，生成中英双语导览文字，并用 TTS 合成语音，边走边听
- **多模型各司其职** —— 行程生成与导览撰稿分别路由到强推理档与轻量快档模型，兼顾质量与响应速度
- **开箱即用** —— 默认 Mock 模式无需任何 API Key 即可完整体验全部流程；接入真实模型只需填一个 .env 文件

## 🧰 技术栈

| 层次 | 技术 |
|---|---|
| 后端框架 | Flask（SSE 流式接口） |
| 编排 | LangGraph（多节点状态机，条件回退） |
| LLM 接入 | OpenAI 兼容协议，任意厂商可插拔（生产组合：DeepSeek reasoner + Qwen） |
| 检索增强 | FAISS + BGE-M3 向量检索，BM25 降级兜底，bge-reranker-base 重排 |
| 语音合成 | edge-tts |
| 测试 | pytest（校验引擎单测全覆盖） |
| 前端 | Flask Jinja2 模板 + 原生 JavaScript，EventSource 消费 SSE |

## 🚀 快速开始

### 1. 克隆仓库

```bash
git clone https://github.com/DGLLD/smart-travel-agent.git
cd smart-travel-agent
```

### 2. 安装依赖

```bash
pip install -r requirements.txt
pip install torch==2.11.0+cpu --index-url https://download.pytorch.org/whl/cpu
```

### 3. 配置环境变量

```bash
# Windows PowerShell
copy .env.example .env
```

按需编辑 .env：

| 变量 | 必填 | 说明 |
|---|---|---|
| `LLM_PROVIDER` | 是 | `mock`（默认，零配置体验）/ `real` |
| `LLM_API_KEY` | real 时必填 | 全局 API Key |
| `LLM_BASE_URL` | real 时必填 | OpenAI 兼容端点 |
| `LLM_MODEL_STRONG` | 是 | 行程生成档模型（示例：`deepseek-reasoner`） |
| `LLM_MODEL_FAST` | 是 | 导览撰稿档模型（示例：`qwen4-35b-a3b`） |
| `LLM_BASE_URL_FAST` / `LLM_API_KEY_FAST` | 可选 | FAST 档独立端点与 Key，缺失时回退全局值 |

> Mock 模式下其余变量留空即可运行；`.env` 已被 .gitignore 覆盖，不会入库。

### 4. 启动

```bash
python app.py
```

浏览器访问 `http://127.0.0.1:5000`，填写行程参数，即可看到流式规划全过程。

## 🔌 接口说明

```
GET /api/stream?origin=&destination=&days=&people=&total_budget=
```

| 参数 | 必填 | 说明 |
|---|---|---|
| `origin` | 是 | 出发地 |
| `destination` | 是 | 目的地 |
| `days` | 是 | 行程天数 |
| `people` | 是 | 出行人数 |
| `total_budget` | 是 | 总预算（元） |

响应为 `text/event-stream`，统一事件格式：

```json
{"key": "...", "status": "...", "msg": "..."}
```

语义约定：业务无解（如预算无论如何无法满足）以 `result` 事件收尾并说明原因；技术故障才走 `error` 事件——错误语义对调用方稳定，便于二次开发接入自己的前端。

<details>
<summary><b>📁 项目结构（点击展开）</b></summary>

```
smart-travel-agent/
├── app.py                  # Flask 入口（/api/stream SSE + /api/tts 语音）
├── planner.py              # 行程规划编排
├── llm_gateway.py          # LLM 封装层（Mock/真实客户端 + FAST/STRONG 路由）
├── destination_db.py       # 目的地知识库（FAISS + BGE-M3 向量检索 / BM25 降级 / bge-reranker-base 重排）
├── build_vector_index.py   # FAISS + BGE-M3 向量索引构建
├── eval_recall.py          # 检索评测脚本
├── templates/              # 前端页面
├── data/                   # 目的地数据与向量索引
└── docs/                   # 项目设计与开发文档
```

</details>

## 📄 License

[MIT](LICENSE)
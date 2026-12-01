<div align="center">

# Agent V2

**一个能在 8GB 显卡上本地跑起来的多模态 AI Agent 平台**

> 一个聊天入口，自动调度 **23 项 AI 能力** · 全程本地 · 数据不出机器 · 一张 8G 卡就能跑

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com/)
[![VRAM](https://img.shields.io/badge/VRAM-8GB-orange.svg)](#硬件与显存)
[![Skills](https://img.shields.io/badge/Skills-23-purple.svg)](#已注册能力)
[![License](https://img.shields.io/badge/License-Apache_2.0-yellow.svg)](./LICENSE)
[![Stars](https://img.shields.io/github/stars/<your-name>/agent-v2?style=social)](https://github.com/<your-name>/agent-v2)

[English](./README.en.md) · 简体中文 · [架构文档](./docs/architecture.md) · [8GB 调优](./docs/8gb-tuning.md)

</div>

---

## ✨ 这是什么

**Agent V2 是一个你可以自己托管的 AI 助手后端。** 你在一个聊天框里说人话，它会自动判断你想干什么，再把任务派给最合适的"能力"去完成——

- 让它**写代码、找 bug、分析整个项目**；
- 让它**生成 PPT / Word / 思维导图 / 原型图**；
- 让它**画图、改图、做视频、配音、换脸**；
- 让它**联网搜索、查你导入的知识库、读你的文档**。

你不需要懂任何一项背后的模型，也不需要为每一次调用单独付费——所有事情都在**你自己的机器上**完成。

> 🧑‍💼 **不懂代码也能用**：克隆仓库 → 装几个模型 → 启动 → 打开网页聊天。下面有"30 秒跑起来"。
> 👨‍💻 **资深开发者会感兴趣**：它是一套**自研的 Router 范式 Agent 框架**——Skill 插件化、GPU 串行调度、上下文三层记忆、零 LLM 的代码静态索引，全部在 8GB 显存的硬约束下做工程取舍。见[架构](#-架构总览)。

---

## 🔍 为什么选它

### 和云端产品比（ChatGPT / Coze / Dify 云版）

| | 云端产品 | Agent V2 |
|---|---|---|
| **数据** | 上传到别人的服务器 | **全程本地，不出机器** |
| **成本** | 按 token / 按次付费 | **0 API 费用**（用本地开源模型） |
| **硬件** | 用厂商的 GPU 集群 | **自己一张 8GB 显卡就够** |
| **可控性** | 黑盒，模型/提示词不可见 | **全开源，可改可插可替换** |

### 和其他开源平台比（Dify / FastGPT / LangChain）

1. **8GB 显卡友好**：GPU 串行锁 + 模型 `keep_alive` 分级驻留，让 7B/8B 级模型在一张 8G 卡上跑 23 个能力**而不互相挤爆显存**；
2. **Skill 即插件**：新增一个 AI 能力 = 丢一个目录进去，框架**零改动、自动发现**，业务只在 Skill 内实现；
3. **场景化 Prompt 装配**：同一个问题按 `bug_fix` / `arch_review` / `code_qa` 走不同 prompt 与召回策略（**YAML 声明式，非硬编码**）；
4. **代码索引 1–3 秒就绪**：上传上千个代码文件，用 **AST + 正则**静态抽取符号建索引，**零 LLM 调用、不抢 GPU**，秒级可问答。

---

## 🎬 效果演示

<!-- 录制建议（60 秒，工具：LICEcap / Peek / Kap）：
     1) 打开 Web UI  2) 上传一个代码目录
     3) 显示"代码索引完成：42 文件 / 1.2s"
     4) 输入"帮我找出潜在 bug"  5) 流式返回分析结果
     6) 底部叠加 GPU 显存占用曲线 -->

![demo](./docs/demo.gif)

> 还没有 GIF？把 `docs/demo.gif` 换成你录制的演示即可，仓库里留了注释模板。

---

## 🚀 30 秒跑起来

> **最小可跑**：仅"对话 + 代码分析"，不依赖 ComfyUI / TTS / LivePortrait。
> 需预装：[Python 3.11+](https://www.python.org/)、[MySQL 8](https://dev.mysql.com/downloads/)、[Redis 6+](https://redis.io/)、[Ollama](https://ollama.ai/)。

```bash
# 1. 拉代码
git clone https://github.com/<your-name>/agent-v2.git
cd agent-v2

# 2. 安装依赖（国内可加 -i https://pypi.tuna.tsinghua.edu.cn/simple）
python -m pip install -r requirements.txt

# 3. 拉模型（Ollama）
ollama pull qwen2.5:7b            # 主对话
ollama pull deepseek-coder:6.7b   # 代码 Map 阶段
ollama pull deepseek-r1:8b        # 代码 Reduce / 深度推理
ollama pull bge-m3                # 向量检索（可选，接知识库时）

# 4. 初始化配置：填 MySQL / Redis 连接信息
cp app/config/application.yml.example app/config/application.yml

# 5. 启动
python -m app.main
```

启动后浏览器打开 `http://127.0.0.1:8000/docs`（或你配置的前端地址）即可开聊。

> **PowerShell 用户**：把上面的 `cd agent-v2` 后照常执行即可，示例：
> ```powershell
> python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
> python -m app.main
> ```

### 启用图像 / 视频 / 语音能力（可选）

这些能力依赖外部引擎，按需安装后在 `application.yml` 中开启：

| 能力 | 依赖 | 说明 |
|---|---|---|
| 文生图 / 图生图 / 视频 / 换脸 | [ComfyUI](https://github.com/comfyanonymous/ComfyUI) | 工作流驱动，配置工作流 JSON 即可 |
| 语音合成（TTS） | 本地 TTS 引擎 | 走异步任务队列 |
| 人像驱动 / 数字人 | [LivePortrait](https://github.com/KwaiVGI/LivePortrait) | 需额外权重 |

---

## 🧩 已注册能力

> 当前 **23 个 Skill**，按业务域分组。点击展开完整清单 👇

<details>
<summary><b>📋 展开 / 收起 23 个 Skill 清单</b></summary>

| 域 | Skill | Intent | 类型 |
|---|---|---|---|
| **general** | chat | chat | 同步流式 |
| general | english_chat | english_chat | 同步流式 |
| general | code_generate | code_generation | 同步流式 |
| general | translate_text | translation | 同步流式 |
| general | web_search | web_search | 同步流式 |
| general | utility | utility | 同步 |
| general | tts_synthesize | tts | 同步 + 异步 |
| **content** | kb_ask | knowledge_query | 同步 |
| content | document_qa | document_qa | 同步 |
| content | document_summarize | document_summarize | 同步（支持批量） |
| content | generate_ppt | ppt_generation | 异步 |
| content | generate_word | word_generation | 异步 |
| content | generate_mindmap | mindmap | 同步 |
| content | generate_prototype | prototype | 同步 |
| **image** | generate_image | image_generation | 异步 |
| image | edit_image | image_edit | 异步 |
| image | image_understand | image_understanding | 同步 |
| **video** | text_to_video | text_to_video | 异步 |
| video | image_to_video | image_to_video | 异步 |
| video | generate_storyboard | storyboard | 异步 |
| video | generate_standard_anchor | portrait_animation | 异步 |
| video | generate_custom_avatar | custom_avatar | 异步 |
| video | face_swap | face_swap | 同步 + Flow 多轮 |

</details>

---

## 🏗️ 架构总览

自上而下的分层，**每一层只做一件事**：

```
协议层 (FastAPI / SSE)
   ↓
应用编排层 (ConversationOrchestrator)
   ↓
横向能力层  ·  调度层  ·  执行层
   ↓
Skill 层 (23 个能力，业务唯一实现处)
   ↓
基础设施层 (Ollama / ComfyUI / MySQL / Redis / 本地存储)
```

```mermaid
flowchart TD
    A[协议层<br/>FastAPI + SSE] --> B[应用编排层<br/>ConversationOrchestrator]
    B --> C{调度层<br/>Scheduler}
    C -->|当前| C1[RouterScheduler<br/>意图路由]
    C -->|多步规划| C2[PlannerScheduler]
    C -->|Function-Call 预留| C3[FCScheduler]
    C1 --> D[执行层<br/>Executor 唯一执行入口]
    D --> E[Skill 层<br/>execute / stream / on_action]
    B -.-> F[横向能力层]
    F --> F1[ContextProvider<br/>三层上下文记忆]
    F --> F2[ReferenceResolver<br/>引用解析]
    F --> F3[AttachmentResolver<br/>附件解析]
    F --> F4[TaskRunner<br/>全局闸 + 每用户配额]
    E --> G[基础设施层]
    G --> G1[Ollama]
    G --> G2[ComfyUI / TTS / LivePortrait]
    G --> G3[MySQL / Redis / 本地存储]
    C1 --> H[GPU 串行锁<br/>Semaphore + keep_alive 分级]
```

### 几个值得说的工程决策

- **Router 范式为主，FC / Planner 预留**：当前用一级/二级意图路由把请求派到 Skill；`FCScheduler` / `PlannerScheduler` 是留好的扩展位，不强行上 Function-Calling。
- **Skill 插件化 + 自动发现**：一个能力一个目录，业务只在 Skill 内实现（`execute` 为必需，`stream` / `on_action` 可选）。框架本身不因新增能力而改动。
- **GPU 是全局稀缺资源 → 串行锁治理**：8GB 单卡下用 `Semaphore(1)` 串行化 GPU 访问，配合模型 `keep_alive` 分级驻留，避免多模型互相挤爆显存；重负载（ComfyUI）与轻交互（chat）通过租约切换。
- **上下文三层记忆**：滚动摘要 + 近窗原文 + 任务态工件，在不改动核心架构的前提下支撑长会话。
- **零 LLM 的代码索引**：上传代码后先用 AST + 正则建符号索引（秒级、不占 GPU），LLM 仅在需要深度分析时按需介入 Map-Reduce，把宝贵的显存留给真正要推理的环节。
- **统一任务治理**：后台任务经 `TaskRunner` 收口——全局并发闸 + 每用户配额 + trace 透传子线程，避免长任务饿死交互、防止单用户刷爆资源。

---

## 💻 硬件与显存

| 场景 | 最低配置 | 推荐 |
|---|---|---|
| 仅对话 + 代码分析 | 8GB VRAM + 16GB RAM | 12GB VRAM |
| 启用图像/视频（ComfyUI） | 12GB VRAM | 16GB+ VRAM |
| 启用数字人 / 换脸 | 12GB VRAM | 24GB VRAM |

> **为什么强调 8GB？** 这是本项目的核心约束与卖点：在一张消费级 8G 卡上，靠串行锁 + keep_alive + 静态索引的组合，让 23 个能力"排队但不打架"。详见 [8GB 调优指南](./docs/8gb-tuning.md)。

---

## 🗺️ 路线图

- [ ] **KVStore / Retriever 抽象收敛**：把存储与召回统一成接口，为接入向量库 / 混合检索铺路
- [ ] **EventBus 落地**：进度与事件走统一通道，替代当前分散在 DB/Redis/推送三处的实现
- [ ] **异常链路与错误语义收口**：全局 handler 分流、错误响应契约化（前端可按 `body.code` 精确判定）
- [ ] **PlannerScheduler 多步规划**：把预留位补成可用的多步任务编排
- [ ] **FCScheduler（Function-Calling）**：在需要时启用原生工具调用
- [ ] **测试体系**：核心链路的单测与集成测试补全

> 有想优先看到的方向，欢迎开 [Issue](https://github.com/<your-name>/agent-v2/issues) 讨论。

---

## 📁 项目结构

```
app/
├── main.py                 # 启动入口
├── config/                 # 强类型配置（dataclass + yml + dotenv）
├── api/                    # 协议层：路由、SSE
├── core/                   # 框架层：异常、日志、上下文
├── orchestration/          # 应用编排 + 横向能力（ContextProvider / TaskRunner ...）
├── scheduler/              # 调度层：Router / Planner / FC
├── executor/               # 执行层：唯一执行入口
├── skills/                 # Skill 层：每个能力一个目录（23 个）
│   ├── code/               #   代码分析（workspace / validation / store / scanner ...）
│   ├── content/            #   PPT / Word / 思维导图 / 文档问答
│   ├── image/ video/ ...   #   图像 / 视频域
└── utils/                  # 公共工具（纯函数，无业务依赖）
```

---

## 🤝 参与贡献

欢迎 Issue 和 PR！建议：

1. 新增能力请优先做成一个 **Skill 目录**，不动框架层；
2. 提交前请确保 `python -m app.main` 能起、最小对话链路通；
3. Commit 信息用 `feat: / fix: / refactor: / docs:` 前缀。

---

## 📄 License

本项目基于 [Apache-2.0](./LICENSE) 协议开源。

> **免责声明**：Agent V2 为个人学习与研究项目。请在本地、合规、合法的前提下使用图像/视频/换脸等多媒体能力；切勿用于任何侵犯他人肖像权、隐私或违反法律法规的场景，使用者需自行承担相应责任。

---

<div align="center">

**如果这个项目对你有启发，欢迎点一个 ⭐ Star**

[![Star History Chart](https://api.star-history.com/svg?repos=<your-name>/agent-v2&type=Date)](https://star-history.com/#<your-name>/agent-v2&Date)

</div>

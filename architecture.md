<div align="center">


# Agent V2 · 架构文档 (Architecture)

**一个能在 8GB 显卡上本地跑起来的多模态 AI Agent 平台**

> 一个聊天入口，自动调度 **23 项 AI 能力** · 全程本地 · 数据不出机器 · 一张 8G 卡就能跑

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com/)
[![VRAM](https://img.shields.io/badge/VRAM-8GB-orange.svg)](#硬件与显存)
[![Skills](https://img.shields.io/badge/Skills-23-purple.svg)](#已注册能力)
[![License](https://img.shields.io/badge/License-Apache_2.0-yellow.svg)](./LICENSE)
[![Stars](https://img.shields.io/github/stars/<your-name>/agent-v2?style=social)](https://github.com/<your-name>/agent-v2)

[English](./README.en.md) · [简体中文](./README.md) · Architecture · [8GB Tuning](./8gb-tuning.md)
</div>


> 本文档面向两类读者：**想了解系统如何组织的技术决策者**，与**准备贡献/复用代码的工程师**。
> 阅读顺序建议：先看「设计约束」和「总体分层」建立全局图，再按需深入子系统。
> 配套阅读：[README.md](../README.md)（是什么、怎么跑） · 本文（为什么这样设计）。

---

## 1. 设计目标与硬约束

一切架构决策都围绕四条前提展开，理解它们才能理解后面那些"看起来别扭"的取舍。

| 维度 | 目标 / 约束 | 对架构的影响 |
|---|---|---|
| **硬件** | 单张 8GB 显存、单机 | 重模型必须**串行**，不能并发占卡；显存调度是核心矛盾 |
| **部署** | 全程本地、数据不出机器 | 不依赖云端 API；一切模型/存储自托管（Ollama / ComfyUI / MySQL / Redis） |
| **交互** | 会话级、一个入口说人话 | 需要**意图路由**把自然语言分发到正确 Skill；需要跨轮**上下文记忆** |
| **演进** | 能力持续增加、个人迭代 | Skill **插件化**（加目录不改框架）；关键抽象预留升级位（向量库、Planner、FC） |

> 一句话：**在 8GB 显存的物理天花板下，用清晰的层次和明确的取舍，把 23 个 AI 能力稳定地塞进一个本地会话式 Agent。**

---

## 2. 总体分层

```
┌─────────────────────────────────────────────────────────┐
│  协议层        HTTP / SSE / WebSocket（流式与异步回调）     │
├─────────────────────────────────────────────────────────┤
│  应用编排层    ConversationOrchestrator（会话装配、轮次管理） │
├──────────────┬──────────────────┬─────────────────────────┤
│ 横向能力层    │   调度层          │        执行层            │
│ ContextProvider│ RouterScheduler  │      Executor           │
│ ReferenceResolver│ PlannerScheduler │  （唯一执行入口）       │
│ AttachmentResolver│ FCScheduler(stub)│                       │
│ TaskRunner   │                  │                         │
├──────────────┴──────────────────┴─────────────────────────┤
│  Skill 层         23 个能力，每个一个目录，自动发现注册       │
├────────────────────────────────────────────────────────────┤
│  基础设施层   MySQL · Redis · Ollama · ComfyUI · 本地文件存储 │
└─────────────────────────────────────────────────────────────┘
```

**贯穿原则**

- **单一执行入口**：所有能力最终都经 `Executor` 调度，业务逻辑只存在于 Skill 内部，框架层不碰业务。
- **业务唯一实现**：一个能力 = 一个 Skill，实现 `execute`（必须）/ `stream`（可选，流式）/ `on_action`（可选，多轮交互动作）。
- **资源约束下沉**：显存、并发、配额等横切关注点由调度/执行/TaskRunner 统一裁决，Skill 不感知底层 GPU 细节。

---

## 3. 各层职责详解

### 3.1 协议层
对外接口边界。同步流式能力（chat / 代码生成 / 翻译）走 **SSE** 逐 token 返回；重任务（PPT / 视频 / 图像生成）走**异步**——接口立即返回 `job_id`，前端轮询或经进度通道接收完成通知。

### 3.2 应用编排层 — ConversationOrchestrator
会话生命周期的装配者：拉取历史、装配上下文、调用调度层选路、聚合结果、落库。它是"一轮对话"的事务边界，把跨轮状态与单次请求隔离开。

### 3.3 调度层 — Scheduler
决定"这句话交给哪个 Skill、用哪个模型"。三种实现，按演进阶段共存：

| Scheduler | 状态 | 说明 |
|---|---|---|
| `RouterScheduler` | **当前主力** | 意图路由：模型分类 → 命中 intent → 选 Skill。单步、低延迟、可控 |
| `PlannerScheduler` | 预留 | 多步任务分解与编排（规划式） |
| `FCScheduler` | stub | 原生 Function Calling 范式，待底层模型/框架成熟后接入 |

> 选 **Router 范式为主、FC 为预留** 是刻意的：Router 的选路完全可观测、可干预、可降级，在单卡环境下比"让模型自由发起函数调用"更稳、更省。

### 3.4 执行层 — Executor
唯一执行入口。承接调度层选定的 Skill，统一处理：入参组装、附件/上下文注入、异常归一、结果与产物回传。**任何绕过 Executor 直接调 Skill 的路径都是违规的**——这保证了横切关注点（超时、追踪、错误契约）不被分散。

### 3.5 横向能力层（Cross-cutting）
被多个 Skill / 层复用、与具体业务无关的公共能力：

| 组件 | 职责 |
|---|---|
| `ContextProvider` | 组装会话上下文（窗口 + 摘要 + 锚点），产出喂给模型的 prompt |
| `ReferenceResolver` | 解析用户话里的指代（"上面那个文件""刚才的结论"）→ 实体 |
| `AttachmentResolver` | 把上传附件（文档/图片/代码包）解析成可注入的结构化内容 |
| `TaskRunner` | 后台任务治理：全局并发闸 + 每用户配额 + trace 跨线程透传 |
| `ConversationOrchestrator` | 见 3.2（编排与横向能力协同） |

### 3.6 Skill 层
23 个能力，分类见 [README](../README.md)。每个 Skill 是一个自包含目录，框架启动时**自动发现并注册**，新增能力不改任何框架代码。这是整套架构可扩展性的支点。

### 3.7 基础设施层
- **Ollama**：本地 LLM 运行时（对话/代码/视觉/embedding 多模型）；
- **ComfyUI**：图像/视频生成工作流引擎；
- **MySQL**：会话、消息、任务状态等持久化；
- **Redis**：索引、元数据、进度、会话映射等热数据；
- **本地文件存储**：上传原件、生成产物、切片正文。

---

## 4. 关键子系统深入

### 4.1 意图路由与多 Skill 编排
路由是**分层**的，避免"一个超大 prompt 选 23 个工具"的不可控：

```
用户输入
  → 一级路由（粗类：general / content / image / video / code ...）
  → 二级路由（细 intent，如 code 业务下再分 code_fast / code_think）
  → 命中 Skill → 装配 domain/intent prompt → Executor 执行
```

- **domain prompts / intent prompts 分离**：领域人格与意图动作解耦，便于按场景（`bug_fix` / `arch_review` / `code_qa`）切换 prompt 与召回策略，且**由 YAML 定义、非硬编码**。
- **附件注入键需与 resolver 对齐**：历史踩坑——一级路由被"文档附件"绑架、附件注入键对不上，会导致 code 意图无法触发、dump 读不到。路由与附件是两条需要正交清晰的链路。
- **code 业务只保留 `code_fast` / `code_think` 两条模型分支**：轻量问答走 fast、深度分析走 think，不随意增殖分支，保证可观测与显存可控。

### 4.2 GPU 资源调度（8GB 下的核心矛盾）

```
GPU 资源：OLLAMA_CHAT / OLLAMA_CODE / OLLAMA_VISION / OLLAMA_EMBEDDING / COMFYUI / TTS
              └── 全局串行锁 Semaphore(1) ── 同刻只允许一个重负载占卡
卸载策略：切换资源时 unload_ollama()（keep_alive=0）腾显存
保活策略：常用模型 keep_alive 驻留，重负载用完即卸
租约机制：ContextVar 支持嵌套复用；跨线程透传租约
```

- **为什么串行**：8GB 装不下两个大模型同时驻留，串行锁是防 OOM 的硬约束。
- **让锁语义**：分片/分块任务在 chunk 边界主动释放锁，给交互式请求让路，避免长任务把 chat 饿死。
- **已知代价（见 §6）**：当前"让锁 = 全量卸载"，导致 Map 阶段频繁卸载/重载；embedding 与大模型抢同一把锁。这两条是已归档的架构债。

### 4.3 代码分析子系统（code Skill 的内部架构）

一次"上传代码 → 分析"的生命周期：

```
upload_batch
  → validate（逐文件校验/兜底脱敏，不 fail-fast）
  → workspace_store.save_file（原文落本地磁盘 raw/）
  → 静态索引（AST + 正则抽取符号 → CodeMap/FileMeta）  ← 零 LLM、1–3 秒就绪
  → 检索/分析：
       路径A：静态索引秒级起步（大多数 bug_fix / arch_review）
       路径B：Map-Reduce 回退（需要逐片 LLM 精读时）
  → recall / rank_files（词法打分召回相关 chunk/file）→ 注入 prompt → LLM 分析
```

- **静态索引优先**是性能关键：上千文件也**不唤醒 LLM**、不抢 GPU，把宝贵的串行锁留给真正需要生成的环节。
- **Map-Reduce 回退**是精度兜底：索引不够时按切片喂给 `code_think` 模型逐片分析。
- **状态分层**：`code_redis_store`（meta / map / progress / session→bundle 映射）+ 磁盘（正文/切片）。

### 4.4 上下文与记忆（三层）

| 层 | 机制 | 精度 | 作用 |
|---|---|---|---|
| **窗口** | 最近若干轮原文（`window_size≈10`，code 会话 `history_max_turns≈40`） | 无损精确 | 短期连续对话 |
| **滚动摘要** | 更早历史压缩成摘要（`summary_max_chars≈800`） | 有损语义 | 长期"记得聊过什么" |
| **结构化锚点**（规划中） | 关键事实（提到过的文件、已确认结论）单独沉淀进 flow 状态 | 无损 | 跨轮精确回溯 |

> 现状是 **"50 轮语义记忆"，不是"50 轮精确回溯"**——闲聊够用；分析型场景若需第 5 轮的文件在第 60 轮仍可准确引用，需补第三层"结构化锚点"（已列入路线图）。

### 4.5 异步任务治理 — TaskRunner

重任务不能无限并发（否则打爆单卡）。TaskRunner 提供统一治理：

- **全局并发闸**：`BoundedSemaphore` 限制同时在跑的重任务数；
- **每用户配额**：防止单用户刷爆队列；
- **trace 透传**：追踪 ID 跨子线程传递，保证一次请求在多任务链路里可全链路观测。

> 已知重叠（见 §6）：bundle 扫描另有一套独立线程池，与 TaskRunner 语义重叠、互不感知，最终在 GPU 锁那一层才真正串行。

---

## 5. 一次请求的完整链路（时序）

```
浏览器
  │ POST /chat（文本 + 可选附件）
  ▼
协议层（FastAPI 路由）
  │
  ▼
ConversationOrchestrator
  │ ① AttachmentResolver 解析附件 → 结构化内容
  │ ② ContextProvider 组装上下文（窗口+摘要+锚点）
  ▼
RouterScheduler
  │ ③ 一级路由（领域类）→ ④ 二级路由（intent）→ 选定 Skill + 模型分支
  ▼
Executor
  │ ⑤ 组装入参、注入 prompt/上下文
  ▼
Skill.execute / .stream
  │ ⑥ 需要模型 → 申请 GPU 串行锁（TaskRunner 治理并发）
  │ ⑦ 产出结果 / 产物（流式 token 或 job_id）
  ▼
ConversationOrchestrator 落库 → SSE 流式回浏览器 / 异步进度回前端
```

---

## 6. 已知架构债与路线图（诚实清单）

以下问题**已识别、已归档**，不阻塞单条功能流程，按优先级排列，作为演进锚点：

| 优先级 | 议题 | 现状 | 方向 |
|---|---|---|---|
| **P0** | 让锁 = 全量卸载 | Map 阶段每 chunk 让锁即卸载 Ollama，吞吐被重载吃掉 | 区分"让锁保活"与"切换才卸载"；同属 Ollama 家族互切不卸载 |
| **P0** | embedding 与大模型抢锁 | embedding 走同一把串行锁 + 全量卸载，向量检索"自残" | 把 embedding 从串行资源摘出，列为可常驻小模型豁免卸载 |
| **P0** | chunk 正文塞 Redis | 切片原文进 Redis，与 8G 内存模型冲突 | 正文下沉磁盘/对象存储，Redis 只放索引/元数据 |
| **P1** | KVStore 抽象缺位 | redis / flow_state / mysql 各自直连后端 | 收敛统一 KVStore 接口，后端可替换 |
| **P1** | 召回两套重复 | `recall` 与 `rank_files` 各一套词法打分 | 收敛单一 Retriever 接口（也是接向量库的挂载点） |
| **P1** | 两套后台执行并存 | TaskRunner 与 bundle 独立线程池互不感知 | 统一一条后台任务主线 |
| **P1** | 50 轮精确回溯缺口 | 窗口+摘要有损 | 加结构化锚点层 |
| **P2** | dispatcher 无去重/取消/背压 | 重复上传重复扫、无队列上限 | 加 bundle 级幂等门 |
| **P2** | `_summary_locks` 不清理 | 按 session 建锁但泄漏 | 挂会话资源登记表随会话回收 |
| **P2** | token 估算 `ratio=3` 写死 | 代码/CJK 混排误差大 | 按内容类型分档或实测标定 |

**Roadmap 主线**（README 同步）：
- [ ] 抽象收敛：KVStore / Retriever / EventBus
- [ ] 错误契约闭合：全局异常分流 + 统一响应结构
- [ ] 自动化测试体系
- [ ] PlannerScheduler 多步推理
- [ ] FCScheduler 原生 Function Calling

---

## 7. 架构水平自评

> **定位：分层清晰、有真实工程取舍的自研 Agent 框架，介于「高质量个人项目」与「初创公司可上线 MVP」之间，且明显偏向后者。**

- **已达标的**：六层边界干净；Skill 插件化做到"加能力不改框架"；能把 8GB 强约束转成明确设计决策（串行锁 / keep_alive 分级 / 零 LLM 静态索引）——这是架构成熟度的核心标志。
- **压住它够不到"生产级"的**：抽象未收敛（KVStore/Retriever/EventBus）、错误契约未闭合、几乎无测试。下一步台阶不在"加功能"，而在**还掉这三件债**。

---

## 8. 术语表

| 术语 | 含义 |
|---|---|
| **Skill** | 一个原子 AI 能力（如 generate_image），自包含目录，框架自动发现注册 |
| **Intent** | 意图标签，路由把自然语言映射到 intent，再由 intent 绑定 Skill |
| **Router / Planner / FC** | 三种调度范式：规则路由 / 多步规划 / 原生函数调用 |
| **CodeMap / FileMeta** | 代码工程的静态符号索引结构与其文件元数据 |
| **keep_alive** | Ollama 模型驻留时长参数，0 表示立即卸载 |
| **Map-Reduce** | 代码逐片 LLM 分析（Map）再汇总（Reduce）的扫描路径 |
| **锚点（Anchor）** | 跨轮需精确回溯的结构化事实存储位 |

---

*文档随代码演进更新。架构层面的取舍若有更优解，欢迎 Issue / PR 讨论。*

---

内容由 AI 生成

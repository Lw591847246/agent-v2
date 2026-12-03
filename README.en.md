<div align="center">

# Agent V2

**A multimodal AI Agent platform that runs locally on a single 8GB GPU**

One chat entry point orchestrating **24 AI capabilities** · Fully local · Data never leaves your machine · Runs on an 8GB consumer card

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com/)
[![VRAM](https://img.shields.io/badge/VRAM-8GB-orange.svg)](#hardware--vram)
[![Skills](https://img.shields.io/badge/Skills-24-purple.svg)](#registered-capabilities)
[![License](https://img.shields.io/badge/License-Apache_2.0-yellow.svg)](./LICENSE)
[![Stars](https://img.shields.io/github/stars/<your-name>/agent-v2?style=social)](https://github.com/<your-name>/agent-v2)

English · [简体中文](./README.md) · [Architecture](./architecture.md) · [8GB Tuning](./docs/8gb-tuning.md)

</div>

---

## ✨ What is Agent V2

**Agent V2 is a self-hosted AI Agent backend you can run on your own machine.** You type in plain language in a single chat window, and it figures out what you want and routes the request to the most suitable capability:

- **Write code, hunt bugs, review an entire project**;
- **Generate PPTs, Word documents, mind maps, UI prototypes**;
- **Draw images, edit photos, make videos, synthesize speech, face-swap**;
- **Search the web, query your imported knowledge base, read your documents**.

You don't need to understand any of the underlying models, and you never pay per call — everything runs **on your own hardware**.

> 🧑‍💼 **No coding required**: clone the repo → install a few models → start → open the web UI. See "30-second quick start" below.
> 👨‍💻 **For senior engineers**: it's an **in-house Router-style Agent framework** — pluggable Skills, serial GPU scheduling, three-tier context memory, and zero-LLM static code indexing. Every design trade-off is made under the hard 8GB VRAM constraint. See [Architecture](#-architecture-overview).

---

## 🔍 Why Agent V2

### Compared with cloud products (ChatGPT / Coze / Dify Cloud)

| | Cloud products | Agent V2 |
|---|---|---|
| **Data** | Uploaded to someone else's servers | **Fully local, never leaves your machine** |
| **Cost** | Pay per token / per request | **Zero API fees** (local open-source models) |
| **Hardware** | Vendor's GPU cluster | **Your own 8GB GPU is enough** |
| **Control** | Black box — models and prompts hidden | **Fully open source, editable, replaceable** |

### Compared with other open-source platforms (Dify / FastGPT / LangChain)

1. **8GB-friendly**: A global serial GPU lock plus **tiered model `keep_alive`** lets 7B/8B models run 24 capabilities on a single 8GB card **without starving each other's VRAM**.
2. **Skills are plugins**: Adding an AI capability = dropping in a directory. The framework auto-discovers it with **zero framework changes** — business logic lives only inside the Skill.
3. **Scenario-based prompt assembly**: The same question takes different prompts and retrieval strategies based on `bug_fix` / `arch_review` / `code_qa` — **declared in YAML, not hardcoded**.
4. **Code index ready in 1–3 seconds**: Upload thousands of code files; a static **AST + regex symbol index** is built with **zero LLM calls and zero GPU contention** — instant Q&A afterwards.

---

## 🎬 Demo

<!-- Recording suggestions (60s, tools: LICEcap / Peek / Kap):
     1) Open the web UI
     2) Upload a code directory
     3) Show "Indexed 42 files / 1.2s"
     4) Type "Help me find potential bugs"
     5) Streaming analysis result
     6) Overlay GPU VRAM usage curve at the bottom -->

![demo](./docs/demo.gif)

> No GIF yet? Replace `docs/demo.gif` with your own recording — a template comment is left in the repo.

---

## 🚀 30-Second Quick Start

> **Minimal setup**: chat + code analysis only. No ComfyUI / TTS / LivePortrait required.
> Prerequisites: [Python 3.11+](https://www.python.org/), [MySQL 8](https://dev.mysql.com/downloads/), [Redis 6+](https://redis.io/), [Ollama](https://ollama.ai/).

```bash
# 1. Clone
git clone https://github.com/<your-name>/agent-v2.git
cd agent-v2

# 2. Install dependencies
#    Users in mainland China: append -i https://pypi.tuna.tsinghua.edu.cn/simple
python -m pip install -r requirements.txt

# 3. Pull models (Ollama)
ollama pull qwen2.5:7b            # Main chat
ollama pull deepseek-coder:6.7b   # Code map stage
ollama pull deepseek-r1:8b        # Code reduce / deep reasoning
ollama pull bge-m3                # Vector retrieval (optional, for knowledge base)

# 4. Initialize config: fill in MySQL / Redis credentials
cp app/config/application.yml.example app/config/application.yml

# 5. Start
python -m app.main
```
---
## 🧩 Registered Capabilities
> 23 Skills in total, grouped by domain. Click to expand the full list 👇
<details> 
<summary><b>📋 Expand / collapse the 23-Skill list</b></summary>
Domain  Skill  Intent  Mode
general	chat	chat	sync streaming
general	english_chat	english_chat	sync streaming
general	code_generate	code_generation	sync streaming
general	translate_text	translation	sync streaming
general	web_search	web_search	sync streaming
general	utility	utility	sync
general	tts_synthesize	tts	sync + async
content	knowledge_recall	knowledge_query	sync
content	document_qa	document_qa	sync
content	document_summarize	document_summarize	sync (batch-capable)
content	generate_ppt	ppt_generation	async
content	generate_word	word_generation	async
content	generate_mindmap	mindmap	sync
content	generate_prototype	prototype	sync
image	generate_image	image_generation	async
image	edit_image	image_edit	async
image	image_understand	image_understanding	sync
video	text_to_video	text_to_video	async
video	image_to_video	image_to_video	async
video	generate_storyboard	storyboard	async
video	generate_standard_anchor	portrait_animation	async
video	generate_custom_avatar	custom_avatar	async
video	face_swap	face_swap	sync + multi-turn Flow
</details>
---

## 🏗️ Architecture Overview
A clean top-down layering — each layer does exactly one thing:
```
Protocol layer (FastAPI / SSE)
   ↓
Application orchestration (ConversationOrchestrator)
   ↓
Cross-cutting abilities · Scheduler · Executor
   ↓
Skill layer (24 capabilities; the only place business logic lives)
   ↓
Infrastructure layer (Ollama / ComfyUI / MySQL / Redis / local FS)
```

```mermaid
flowchart TD
    A[Protocol<br/>FastAPI + SSE] --> B[Orchestration<br/>ConversationOrchestrator]
    B --> C{Scheduler}
    C -->|Current| C1[RouterScheduler<br/>intent routing]
    C -->|Multi-step| C2[PlannerScheduler]
    C -->|Function-Calling, reserved| C3[FCScheduler]
    C1 --> D[Executor<br/>single execution entry]
    D --> E[Skill layer<br/>execute / stream / on_action]
    B -.-> F[Cross-cutting]
    F --> F1[ContextProvider<br/>three-tier memory]
    F --> F2[ReferenceResolver]
    F --> F3[AttachmentResolver]
    F --> F4[TaskRunner<br/>global gate + per-user quota]
    E --> G[Infrastructure]
    G --> G1[Ollama]
    G --> G2[ComfyUI / TTS / LivePortrait]
    G --> G3[MySQL / Redis / local storage]
    C1 --> H[Serial GPU lock<br/>Semaphore + tiered keep_alive]
```
### Notable engineering decisions
- **Router-first, FC/Planner reserved**: today requests are routed through a two-level intent router. FCScheduler / PlannerScheduler are explicit extension slots — we don't force Function-Calling onto a single-GPU setup.

- **Skills as plugins, auto-discovered**: one capability = one directory. Business logic lives inside the Skill (execute required; stream / on_action optional). The framework never changes when a new skill is added.

- **GPU is the scarce global resource → serial lock**: on 8GB single-card deployments, a Semaphore(1) serializes GPU access, paired with tiered keep_alive so multiple models don't blow up VRAM. Heavy workloads (ComfyUI) and lightweight chat hand off via leases.

- **Three-tier context memory**: rolling summary + recent-window raw text + task state — supporting long conversations without touching core architecture.

- **Zero-LLM code index**: after upload, an AST + regex symbol index is built in seconds with zero GPU. LLM is only invoked on demand through Map-Reduce, keeping precious VRAM for the reasoning stages that actually need it.

- **Unified task governance**: background jobs are funneled through `TaskRunner` — global concurrency gate, per-user quota, and trace propagation into worker threads, so long jobs never starve interactive chat and no single user can flood resources.
---

## 💻 Hardware & VRAM
Scenario	Minimum	Recommended
Chat + code analysis only	8GB VRAM + 16GB RAM	12GB VRAM
Image / video (ComfyUI)	12GB VRAM	16GB+ VRAM
Digital human / face swap	12GB VRAM	24GB VRAM
> **Why 8GB?** It's the core constraint and value proposition of this project: on a single consumer 8GB card, serial locks + tiered keep_alive + static indexing let 24 capabilities "queue without fighting". See the 8GB tuning guide.

---

## 🗺️ Roadmap
- [ ] **KVStore / Retriever abstraction convergence**: unify storage and retrieval behind interfaces, preparing for pluggable vector stores and hybrid search.
- [ ] **EventBus**: funnel progress and events through a single channel, replacing the current DB / Redis / push split.
- [ ] **Error contract closure**: global exception dispatch + typed error responses (frontend can branch on body.code).
- [ ] **PlannerScheduler multi-step planning**: fill in the reserved slot with a usable multi-step planner.
- [ ] **FCScheduler (Function-Calling)**: enable native tool calling once the underlying models mature.
- [ ] **Testing baseline**: unit + integration coverage for core paths.

> If there's a direction you'd like to see prioritized, open an [Issue](https://github.com/Lw591847246/agent-v2/issues).
---

## 📁 Project Structure
```
app/
├── main.py                 # Entry point
├── config/                 # Typed configuration (dataclass + yml + dotenv)
├── api/                    # Protocol layer: routes, SSE
├── core/                   # Framework: exceptions, logging, context
├── orchestration/          # Orchestration + cross-cutting (ContextProvider / TaskRunner ...)
├── scheduler/              # Scheduler: Router / Planner / FC
├── executor/               # Executor: the single execution entry
├── skills/                 # Skill layer: one directory per capability (24 in total)
│   ├── code/               #   Code analysis (workspace / validation / store / scanner ...)
│   ├── content/            #   PPT / Word / mind map / document Q&A
│   ├── image/ video/ ...   #   Image / video domains
└── utils/                  # Pure helpers (no business dependencies)
```

---

## 🤝 Contributing
Issues and PRs welcome! A few guidelines:

1. New capabilities should be added as a **Skill directory**, without touching the framework layer.

2. Before submitting, make sure `python -m app.main` starts and the minimal chat path works.

3. Commit messages use the `feat: / fix: / refactor: / docs:` prefix.

---

## 📄 License
Licensed under the [Apache-2.0](./LICENSE) .

> **Disclaimer**: Agent V2 is a personal learning and research project. Use image / video / face-swap capabilities in a lawful and compliant way, on your local machine only. Do not use it to infringe on anyone's likeness, privacy, or to violate any law. You are solely responsible for your usage.
---
<div align="center">

**If this project inspired you, please consider giving it a ⭐ Star**

[![Star History Chart](https://api.star-history.com/svg?repos=Lw591847246/agent-v2&type=Date)](https://star-history.com/#Lw591847246/agent-v2&Date)

</div>
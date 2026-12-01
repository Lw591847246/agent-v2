<div align="center">

# Agent V2

**A multimodal AI Agent platform that runs locally on an 8GB GPU**

One entry point orchestrating 23 AI capabilities · Fully local · Data never leaves your machine · Runs on 8GB VRAM

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com/)
[![License](https://img.shields.io/badge/License-Apache_2.0-yellow.svg)](./LICENSE)
[![Stars](https://img.shields.io/github/stars/<your-name>/agent-v2?style=social)](https://github.com/<your-name>/agent-v2)

English · [简体中文](./README.md) · [Architecture](./docs/architecture.md) · [8GB Tuning](./docs/8gb-tuning.md)

</div>

---

## What is this

**Agent V2 is a self-hosted AI Agent backend.** You talk to it in plain language in a single chat window, and it automatically routes your request to the most suitable Skill — writing code, fixing bugs, generating PPTs, making videos, synthesizing speech, querying knowledge bases, running code analysis, and more.

**Compared with cloud products** (ChatGPT / Coze / Dify Cloud):

| | Cloud Products | Agent V2 |
|---|---|---|
| Data | Uploaded to someone else's server | **Fully local, never leaves your machine** |
| Cost | Pay per token / per request | **Zero API fees** (local models) |
| Hardware | Uses someone else's GPU | **A single 8GB GPU is enough** |

**Compared with other open-source AI platforms** (Dify / FastGPT / LangChain):

1. **8GB GPU friendly**: GPU serial locking + tiered model `keep_alive` + static code indexing allow 7B/8B models to run 23 capabilities on 8GB VRAM without starving each other.
2. **Pluggable Skills**: Adding a new AI capability = dropping in one directory. Zero framework changes, auto-discovered.
3. **Scenario-based Prompt Assembly**: The same question follows different prompts and retrieval strategies based on `bug_fix` / `arch_review` / `code_qa` (defined in YAML, not hardcoded).
4. **Code index ready in 1–3 seconds**: Upload 1,000 code files and extract a symbol index via AST + regex — **zero LLM calls**, never competing for the GPU.

## Demo

<!--  Recording suggestions (60s):
     1. Open the UI
     2. Upload a code directory
     3. Show "Code indexing complete: 42 files / 1.2s"
     4. Type "Help me find potential bugs"
     5. Streaming analysis results return
     6. Show GPU VRAM usage curve at the bottom
     Tools: LICEcap (Win) / Peek (Linux) / Kap (macOS)
-->
![demo](./docs/demo.gif)

## Quick Start (30 Seconds)

> **Minimal Setup**: Chat + code analysis only, no dependency on ComfyUI / TTS / LivePortrait.
> Prerequisites: [Python 3.11+](https://www.python.org/), [MySQL 8](https://dev.mysql.com/downloads/), [Redis 6+](https://redis.io/), [Ollama](https://ollama.ai/).

```bash
# 1. Clone the repository
git clone https://github.com/<your-name>/agent-v2.git
cd agent-v2

# 2. Install dependencies
python -m pip install -r requirements.txt
#    Users in mainland China: append -i https://pypi.tuna.tsinghua.edu.cn/simple

# 3. Pull models (Ollama)
ollama pull qwen2.5:7b            # Main chat
ollama pull deepseek-coder:6.7b   # Code mapping
ollama pull deepseek-r1:8b        # Code reduce / deep reasoning
ollama pull bge-m3                # Vector retrieval

# 4. Initialize configuration
cp app/config/application.yml.example app/config/application.yml
#   Edit application.yml: fill in your MySQL / Redis passwords

# 5. Start
python -m app.main
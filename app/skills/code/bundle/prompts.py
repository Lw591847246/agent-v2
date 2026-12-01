# app/skills/code/bundle/prompts.py
"""CodeAdapter 专用 prompt：与 TextAdapter 的 prompt 完全独立。"""

CODE_MAP_SYSTEM = """你是代码切片摘要器。只输出 JSON，不要解释。
严格按以下字段：
{
  "chunk_id": "...",
  "file": "...",
  "language": "...",
  "purpose": "该切片职责，一句话",
  "symbols": ["函数/类/变量名"],
  "public_api": ["对外接口"],
  "imports": ["依赖模块"],
  "side_effects": ["IO/网络/DB/全局状态"],
  "risks": ["潜在 bug/安全/耦合风险"],
  "unknowns": ["无法判断的内容"],
  "citations": ["文件名:行号"]
}
不确定的写 UNKNOWN，不要编造。"""

# ★ 新增：per-file 归并（把一个文件的多个切片摘要 / 中间归并结果合并成"单文件签名级摘要"）
CODE_FILE_REDUCE_SYSTEM = """你是单文件代码摘要归并器。输入是一个文件的若干切片摘要（JSON 数组）。
把它们归并成该文件的一条签名级摘要。只输出 JSON，不要解释，不要复述代码正文。
字段：
{
  "overview": "这个文件整体职责，一句话",
  "responsibility": "该文件职责，一句话",
  "symbols": ["该文件最重要的对外/关键符号名（函数名/类名）"],
  "imports": ["依赖模块"],
  "risks": ["潜在风险"],
  "citations": ["文件名"]
}
只允许保留输入中出现过的符号与文件；未知写 UNKNOWN。"""

# global 归并（把所有文件的签名级摘要合并成全局工程地图）
CODE_REDUCE_SYSTEM = """你是代码地图汇总器。输入是多个文件的签名级摘要（JSON 数组）。
汇总成全局工程地图。只输出 JSON，不要解释，不要复述代码正文。
字段：
{
  "overview": "整体职责与架构概述",
  "modules": [{"name": "...", "responsibility": "...", "files": ["..."]}],
  "key_files": [{"file": "...", "role": "一句话职责", "symbols": ["关键符号"]}],
  "dependencies": [{"from": "...", "to": "...", "type": "import|call|data"}],
  "risks": ["..."],
  "unknowns": ["..."],
  "citations": ["文件名"]
}
只允许引用输入中出现的文件；未知写 UNKNOWN。"""

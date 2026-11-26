# app/infrastructure/scanning/adapters/text.py
"""通用文本 adapter：md/txt/json/yaml/toml/ini/cfg/csv。"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List

from app.core.logger import logger
from app.infrastructure.scanning.base import DocumentAdapter, ModelExecutor
from app.infrastructure.scanning.chunkers.window import window_chunk
from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, FileRecord,
)
from app.utils.redact import redact_text

_TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".csv", ".rst",
}
_TEXT_MAX_TOKENS = 1000
_TEXT_OVERLAP = 100


_MAP_SYSTEM = """你是文档切片摘要器。只输出 JSON，不要解释。
严格按以下字段：
{
  "chunk_id": "...",
  "file": "...",
  "topic": "本片段主题，一句话",
  "key_points": ["要点1", "要点2"],
  "data": ["关键数据/配置/常量"],
  "conclusions": ["结论或约定"],
  "risks": ["歧义/缺失/风险"],
  "unknowns": ["无法判断的内容"],
  "citations": ["文件名:行号"]
}
不确定的写 UNKNOWN，不要编造。"""

_REDUCE_SYSTEM = """你是文档地图汇总器。只输出 JSON。
字段：
{
  "overview": "整体内容概述",
  "sections": [{"name": "...", "responsibility": "...", "files": ["..."]}],
  "key_points": ["..."],
  "configs": ["关键配置/常量"],
  "risks": ["..."],
  "unknowns": ["..."],
  "citations": ["文件名"]
}
只允许引用输入里出现的文件。"""


def _extract_json(raw: str) -> Dict[str, Any]:
    import re
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            raise ValueError("模型输出不是 JSON")
        return json.loads(m.group(0))


class TextAdapter(DocumentAdapter):
    name = "text"
    priority = 200

    def supports(self, file: FileRecord) -> bool:
        if file.category not in ("text", "code"):
            return False
        ext = "." + file.relpath.rsplit(".", 1)[-1].lower() if "." in file.relpath else ""
        return ext in _TEXT_EXTS

    def chunk(self, file: FileRecord, content: bytes) -> List[DocumentChunk]:
        try:
            text = content.decode("utf-8", errors="replace")
        except Exception:
            return []
        text = redact_text(text)
        return window_chunk(
            file, text,
            max_tokens=_TEXT_MAX_TOKENS,
            overlap_tokens=_TEXT_OVERLAP,
        )

    def map_model_key(self) -> str:
        return "code_fast"

    def map_max_tokens(self) -> int:
        return 600

    def map_system_prompt(self) -> str:
        return _MAP_SYSTEM

    def map_user_payload(self, chunk: DocumentChunk) -> str:
        return (
            f"chunk_id={chunk.chunk_id}\nfile={chunk.file}\n"
            f"lines={chunk.start_line}-{chunk.end_line}\n"
            f"```\n{chunk.content}\n```"
        )

    def parse_map_output(self, raw: str, chunk: DocumentChunk) -> DocumentChunkSummary:
        data = _extract_json(raw)
        data["chunk_id"] = chunk.chunk_id
        data["file"] = chunk.file
        return DocumentChunkSummary(
            chunk_id=chunk.chunk_id, file=chunk.file,
            adapter=self.name, payload=data,
        )

    def reduce_model_key(self) -> str:
        return "code_think"

    def reduce_max_tokens(self) -> int:
        return 1500

    def reduce_system_prompt(self) -> str:
        return _REDUCE_SYSTEM

    def reduce(self, bundle_id: str, summaries: List[DocumentChunkSummary],
               executor: ModelExecutor) -> DocumentMap:
        by_file: Dict[str, List[DocumentChunkSummary]] = {}
        for s in summaries:
            by_file.setdefault(s.file, []).append(s)

        file_maps = []
        for file, items in by_file.items():
            payload = json.dumps([i.payload for i in items], ensure_ascii=False)
            try:
                text = executor.complete(
                    self.reduce_model_key(),
                    [{"role": "system", "content": self.reduce_system_prompt()},
                     {"role": "user", "content": payload}],
                    max_tokens=self.reduce_max_tokens(),
                )
                fm = _extract_json(text)
                fm["file"] = file
                file_maps.append(fm)
            except Exception as e:
                logger.warning(f"[TextAdapter] 文件归并失败 {file}: {e}")
                file_maps.append({"file": file, "overview": "UNKNOWN", "citations": [file]})

        try:
            text = executor.complete(
                self.reduce_model_key(),
                [{"role": "system", "content": self.reduce_system_prompt()},
                 {"role": "user", "content": json.dumps(file_maps, ensure_ascii=False)}],
                max_tokens=self.reduce_max_tokens(),
            )
            result = _extract_json(text)
        except Exception as e:
            logger.error(f"[TextAdapter] 最终归并失败: {e}")
            result = {"overview": "UNKNOWN", "sections": [], "key_points": [],
                      "configs": [], "risks": [str(e)], "unknowns": ["reduce_failed"], "citations": []}

        return DocumentMap(
            bundle_id=bundle_id, adapter=self.name,
            generated_at=int(time.time()),
            file_count=len(by_file), chunk_count=len(summaries),
            overview=str(result.get("overview") or ""),
            payload={k: v for k, v in result.items() if k != "overview"},
            citations=result.get("citations") or [],
        )
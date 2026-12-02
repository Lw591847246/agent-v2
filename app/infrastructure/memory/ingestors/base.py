# app/infrastructure/memory/ingestors/base.py
"""Processor 基类——提供通用 chunking / 编码 / 文件名判断。"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import List, Optional

from app.infrastructure.memory.ingestors.contracts import (
    ContentChunk, KnowledgeIngestor, Modality, RawSource,
)


class BaseTextProcessor(KnowledgeIngestor):
    """文本类 Processor 的公共基类。

    子类实现 `_extract_pages()`，返回 [(page_no, section, text), ...]，
    基类负责统一切块（按段落 → 按 token 预算兜底）。
    """

    modality = Modality.TEXT
    formats: set = set()

    # 单 chunk 目标 token（按字符估算，中文 1 字≈1 token，英文 4 字符≈1 token）
    max_chunk_chars: int = 2000
    # chunk 之间保留的 overlap 字符数
    chunk_overlap_chars: int = 100

    def can_handle(self, source: RawSource) -> bool:
        ext = self._ext(source.filename)
        return ext in self.formats

    @staticmethod
    def _ext(filename: Optional[str]) -> str:
        if not filename:
            return ""
        return PurePosixPath(filename).suffix.lower().lstrip(".")

    def extract(self, source: RawSource) -> List[ContentChunk]:
        pages = self._extract_pages(source)   # [(page_no, section, text), ...]
        chunks: List[ContentChunk] = []
        seq = 0
        for page_no, section, text in pages:
            if not text or not text.strip():
                continue
            for piece in self._split_text(text):
                chunks.append(ContentChunk(
                    text=piece,
                    seq=seq,
                    metadata={
                        "page": page_no,
                        "section": section,
                    },
                ))
                seq += 1
        return chunks

    def _split_text(self, text: str) -> List[str]:
        """按段落切，单段超长时按字符数硬切（带 overlap）。"""
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        out: List[str] = []
        buf = ""
        for p in paragraphs:
            # 单段本身超长 → 先 flush 已有 buf，再硬切
            if len(p) > self.max_chunk_chars:
                if buf:
                    out.append(buf)
                    buf = ""
                out.extend(self._hard_split(p))
                continue
            if not buf:
                buf = p
            elif len(buf) + len(p) + 2 <= self.max_chunk_chars:
                buf += "\n\n" + p
            else:
                out.append(buf)
                # 带 overlap：拿上一段最后 N 字符
                tail = buf[-self.chunk_overlap_chars:] if self.chunk_overlap_chars else ""
                buf = (tail + "\n\n" + p) if tail else p
        if buf:
            out.append(buf)
        return out

    def _hard_split(self, text: str) -> List[str]:
        step = self.max_chunk_chars - self.chunk_overlap_chars
        return [text[i:i + self.max_chunk_chars]
                for i in range(0, len(text), max(step, 1))]

    def _extract_pages(self, source: RawSource):
        """子类实现：返回 [(page_no, section, text), ...]。page_no 无则 -1，section 无则空串。"""
        raise NotImplementedError
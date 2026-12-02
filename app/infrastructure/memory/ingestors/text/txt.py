# app/infrastructure/memory/ingestors/text/txt.py
"""纯文本 / Markdown / 日志文件。"""
from __future__ import annotations

from typing import List, Tuple

from app.infrastructure.memory.ingestors.base import BaseTextProcessor
from app.infrastructure.memory.ingestors.contracts import RawSource


class TxtProcessor(BaseTextProcessor):
    """处理 .txt / .log / .md / .markdown

    ⚠️ 不处理代码扩展名（.py / .js / .ts ...），代码走 code skill。
    """
    formats = {"txt", "log", "md", "markdown"}
    priority = 100

    def _extract_pages(self, source: RawSource) -> List[Tuple[int, str, str]]:
        text = self._decode(source.content)
        return [(-1, "", text)]

    @staticmethod
    def _decode(raw: bytes) -> str:
        for enc in ("utf-8", "gb18030", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
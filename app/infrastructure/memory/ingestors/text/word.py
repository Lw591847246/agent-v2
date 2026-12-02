# app/infrastructure/memory/ingestors/text/word.py
"""Word 处理：python-docx，按段落抽取。

⚠️ 依赖 python-docx，未安装时抛 RuntimeError（提示用户 pip install python-docx）。
"""
from __future__ import annotations

import io
from typing import List, Tuple

from app.infrastructure.memory.ingestors.base import BaseTextProcessor
from app.infrastructure.memory.ingestors.contracts import RawSource


class WordProcessor(BaseTextProcessor):
    formats = {"docx"}   # ⚠️ 老 .doc 格式不支持，需 LibreOffice 转换
    priority = 100

    def _extract_pages(self, source: RawSource) -> List[Tuple[int, str, str]]:
        try:
            import docx
        except ImportError as e:
            raise RuntimeError(
                "python-docx 未安装，请执行: pip install python-docx"
            ) from e

        doc = docx.Document(io.BytesIO(source.content))
        paragraphs = []
        for p in doc.paragraphs:
            t = (p.text or "").strip()
            if t:
                paragraphs.append(t)

        # Word 没有页码概念，整篇按"page=-1，section=空"返回
        text = "\n\n".join(paragraphs)
        return [(-1, "", text)]
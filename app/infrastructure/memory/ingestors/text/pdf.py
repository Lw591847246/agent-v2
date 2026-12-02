# app/infrastructure/memory/ingestors/text/pdf.py
"""PDF 处理：PyPDF2，逐页抽取。加密 / 损坏时抛异常（由 dispatcher 捕获为 failed）。"""
from __future__ import annotations

import io
from typing import List, Tuple

from app.core.logger import logger
from app.infrastructure.memory.ingestors.base import BaseTextProcessor
from app.infrastructure.memory.ingestors.contracts import RawSource


class PdfProcessor(BaseTextProcessor):
    formats = {"pdf"}
    priority = 100

    def _extract_pages(self, source: RawSource) -> List[Tuple[int, str, str]]:
        import PyPDF2

        try:
            reader = PyPDF2.PdfReader(io.BytesIO(source.content))
        except Exception as e:
            raise RuntimeError(f"PDF 打开失败: {e}") from e

        if reader.is_encrypted:
            # 尝试空密码解密（部分 PDF 只是权限加密）
            try:
                if not reader.decrypt(""):
                    raise RuntimeError("PDF 加密，无法解密")
            except Exception as e:
                raise RuntimeError(f"PDF 加密: {e}") from e

        pages: List[Tuple[int, str, str]] = []
        for idx, page in enumerate(reader.pages):
            try:
                text = page.extract_text() or ""
            except Exception as e:
                logger.warning(f"[PdfProcessor] 第 {idx+1} 页抽取失败: {e}")
                text = ""
            pages.append((idx + 1, "", text))
        return pages
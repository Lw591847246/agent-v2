# app/infrastructure/memory/ingestors/registry.py
"""Processor 注册表——策略模式的 Context。"""
from __future__ import annotations

from typing import List, Optional

from app.core.logger import logger
from app.infrastructure.memory.ingestors.contracts import (
    KnowledgeIngestor, RawSource,
)


class IngestorRegistry:
    def __init__(self):
        self._ingestors: List[KnowledgeIngestor] = []

    def register(self, ingestor: KnowledgeIngestor) -> None:
        self._ingestors.append(ingestor)
        self._ingestors.sort(key=lambda x: x.priority)
        logger.info(
            f"[IngestorRegistry] 注册 {ingestor.__class__.__name__} "
            f"(modality={ingestor.modality.value} formats={ingestor.formats})"
        )

    def find(self, source: RawSource) -> Optional[KnowledgeIngestor]:
        for ing in self._ingestors:
            try:
                if ing.can_handle(source):
                    return ing
            except Exception as e:
                logger.warning(f"[IngestorRegistry] {ing.__class__.__name__} can_handle 异常: {e}")
        return None

    def list_all(self) -> List[KnowledgeIngestor]:
        return list(self._ingestors)


ingestor_registry = IngestorRegistry()


def register_default_ingestors() -> None:
    """启动时注册全部 Processor（bootstrap 里调一次）。

    ⚠️ 只注册阶段 1 的 3 种格式：txt / pdf / docx。
    markdown / pptx / excel / image 在阶段 2 加。
    """
    from app.infrastructure.memory.ingestors.text.txt import TxtProcessor
    from app.infrastructure.memory.ingestors.text.pdf import PdfProcessor
    from app.infrastructure.memory.ingestors.text.word import WordProcessor

    ingestor_registry.register(TxtProcessor())
    ingestor_registry.register(PdfProcessor())
    ingestor_registry.register(WordProcessor())
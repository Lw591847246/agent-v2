# app/infrastructure/scanning/base.py
"""DocumentAdapter：业务差异化的唯一切入点。

通用层只依赖本抽象；CodeAdapter / TextAdapter / 未来的 PptxAdapter 实现它。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, List, Optional

from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, FileRecord,
)


class ModelExecutor(ABC):
    """模型调用抽象：本地实现包 gpu_lock，集群实现发远程 worker。"""

    @abstractmethod
    def complete(self, model_key: str, messages: List[dict], max_tokens: int = 800) -> str:
        ...


class DocumentAdapter(ABC):
    name: str = ""
    priority: int = 100        # 数值越小越优先，用于 registry 冲突时选取

    # ---------- 路由 ----------
    @abstractmethod
    def supports(self, file: FileRecord) -> bool:
        ...

    # ---------- 切片 ----------
    @abstractmethod
    def chunk(self, file: FileRecord, content: bytes) -> List[DocumentChunk]:
        ...

    # ---------- Map ----------
    @abstractmethod
    def map_model_key(self) -> str:
        ...

    @abstractmethod
    def map_max_tokens(self) -> int:
        ...

    @abstractmethod
    def map_system_prompt(self) -> str:
        ...

    @abstractmethod
    def map_user_payload(self, chunk: DocumentChunk) -> str:
        ...

    @abstractmethod
    def parse_map_output(self, raw: str, chunk: DocumentChunk) -> DocumentChunkSummary:
        ...

    # ---------- Reduce ----------
    @abstractmethod
    def reduce_model_key(self) -> str:
        ...

    @abstractmethod
    def reduce_max_tokens(self) -> int:
        ...

    @abstractmethod
    def reduce_system_prompt(self) -> str:
        ...

    @abstractmethod
    def reduce(self, bundle_id: str, summaries: List[DocumentChunkSummary],
               executor: ModelExecutor) -> DocumentMap:
        ...

    # ---------- 召回 ----------
    def recall_score(self, chunk: DocumentChunk, query: str) -> int:
        """默认按文件路径与内容关键词计分；子类可覆盖。"""
        if not query:
            return 0
        kw = query.lower()
        score = 0
        if kw in chunk.file.lower():
            score += 5
        if kw in chunk.content.lower():
            score += 1
        return score
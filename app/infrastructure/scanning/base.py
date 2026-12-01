# app/infrastructure/scanning/base.py
"""DocumentAdapter：业务差异化的唯一切入点。
扫描契约：DocumentAdapter / ModelExecutor / ScanSink。
通用层只依赖本抽象；CodeAdapter / TextAdapter / 未来的 PptxAdapter 实现它。

本版新增（静态索引起步方案）
----------------------------
- ScanSink：扫描期把"原始切片"与"静态符号索引"外发给存储层的回调协议，
  通用层不感知 Redis / store，由 dispatcher 注入具体实现。
- DocumentAdapter.build_symbol_index：可选钩子，代码类 adapter 返回符号索引 dict，
  非代码类返回 None。默认 None，老 adapter 无需改动即可继续工作。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, Dict, List, Optional

from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, FileRecord,
)


class ModelExecutor(ABC):
    """模型调用抽象：本地实现包 gpu_lock，集群实现发远程 worker。"""

    @abstractmethod
    def complete(self, model_key: str, messages: List[dict], max_tokens: int = 800) -> str:
        ...


class ScanSink(ABC):
    """扫描期外发通道：切片落库 + 符号索引落库。dispatcher 提供实现。

    通用扫描层只调用本接口，绝不 import 任何 skills / store，保持分层干净。
    """

    def on_chunks(self, bundle_id: str, chunks: List[DocumentChunk]) -> None:
        """全量切片写入存储，供修 bug 时按相关性取原文片段。"""
        return None

    def on_symbols(self, bundle_id: str, indexes: List[Dict],
                   reverse: Dict[str, List[str]]) -> None:
        """静态符号索引 + 反向索引写入存储，供修 bug 时精准定位文件。"""
        return None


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

    # ---------- 静态符号索引（可选） ----------
    def build_symbol_index(self, file: FileRecord, content: bytes) -> Optional[Dict]:
        """返回该文件的静态符号索引 dict；不支持的返回 None。

        默认 None —— 非代码 adapter（text/doc）无需实现。
        """
        return None

    # ---------- Map（LLM 路径，静态索引方案下可不使用） ----------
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

    # ---------- Reduce（LLM 路径，静态索引方案下可不使用） ----------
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

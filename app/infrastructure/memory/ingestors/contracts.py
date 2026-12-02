# app/infrastructure/memory/ingestors/contracts.py
"""处理管道契约——策略模式的 Strategy 接口。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class Modality(str, Enum):
    """处理模态——决定走哪条抽取管道。共 5 个，不增不减。"""
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    STRUCTURED = "structured"


@dataclass
class RawSource:
    """原始数据源——Processor 的输入。"""
    source_id: str
    source_type: str = "upload_file"   # upload_file / conversation / output
    content: bytes = b""
    filename: Optional[str] = None
    mime_type: Optional[str] = None
    user_id: int = 0
    dept_id: int = -1
    visibility: str = "private"
    file_hash: str = ""


@dataclass
class ContentChunk:
    """统一的内容片段——所有 Processor 的输出格式。"""
    text: str
    seq: int = 0
    metadata: dict = field(default_factory=dict)
    # metadata 里的可选字段：page / section / start_offset / end_offset


class KnowledgeIngestor(ABC):
    """知识库处理器——策略模式 Strategy 接口。

    每个 Processor 声明自己支持的 modality + formats，
    由 registry 按优先级选择。新增一种格式 = 新增一个 Processor。
    """

    modality: Modality = Modality.TEXT
    formats: set = set()          # {"pdf"} / {"png", "jpg"} / {"txt"}
    priority: int = 100           # 数值越小越优先

    @abstractmethod
    def can_handle(self, source: RawSource) -> bool:
        """判断能否处理。"""
        ...

    @abstractmethod
    def extract(self, source: RawSource) -> List[ContentChunk]:
        """抽取为 ContentChunk 列表。失败应抛异常，由 dispatcher 捕获。"""
        ...
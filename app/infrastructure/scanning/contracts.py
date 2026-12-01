# app/infrastructure/scanning/contracts.py
"""通用扫描契约：不感知"代码/PPT/Word"业务语义。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class FileRecord(BaseModel):
    relpath: str
    category: str = "text"       # code | text | doc | binary | unsupported
    language: str = ""
    size: int = 0
    sha256: str = ""
    storage_key: str = ""        # 相对 bundle raw 根目录的路径
    skipped_reason: str = ""


class DocumentChunk(BaseModel):
    chunk_id: str
    file: str
    category: str = "text"
    language: str = ""
    start_line: int = 1
    end_line: int = 1
    content: str = ""
    token_est: int = 0
    metadata: Dict[str, Any] = Field(default_factory=dict)


class DocumentChunkSummary(BaseModel):
    chunk_id: str
    file: str
    adapter: str
    payload: Dict[str, Any] = Field(default_factory=dict)


class DocumentMap(BaseModel):
    bundle_id: str
    adapter: str
    generated_at: int = 0
    file_count: int = 0
    chunk_count: int = 0
    overview: str = ""
    payload: Dict[str, Any] = Field(default_factory=dict)
    citations: List[str] = Field(default_factory=list)


class ScanProgress(BaseModel):
    bundle_id: str
    status: str = "queued"       # queued|scanning|mapping|reducing|done|failed|cancelled
    phase: str = ""
    processed: int = 0
    total: int = 0
    current: str = ""
    error: str = ""
    category_counts: Dict[str, int] = Field(default_factory=dict)
    adapter_counts: Dict[str, int] = Field(default_factory=dict)
    started_at: int = 0
    updated_at: int = 0
    finished_at: int = 0


class ScanResult(BaseModel):
    bundle_id: str
    maps: List[DocumentMap] = Field(default_factory=list)
    skipped: Dict[str, int] = Field(default_factory=dict)
    progress: Optional[ScanProgress] = None
# app/skills/code/bundle/contracts.py
from __future__ import annotations

from typing import Any, Dict, List

from pydantic import BaseModel, Field


class BundleMeta(BaseModel):
    bundle_id: str
    session_id: str
    user_id: int
    status: str = "uploading"      # uploading | queued | scanning | ready | failed
    created_at: int = 0
    updated_at: int = 0
    total_bytes: int = 0
    file_count: int = 0
    last_batch_id: str = ""
    categories: Dict[str, int] = Field(default_factory=dict)
    skipped: Dict[str, int] = Field(default_factory=dict)


class BundleFile(BaseModel):
    relpath: str
    category: str = "text"         # code | text | doc | binary | unsupported
    language: str = ""
    size: int = 0
    sha256: str = ""
    storage_key: str = ""


class MergedCodeMap(BaseModel):
    """多 adapter 地图合并后的 bundle 级地图。"""
    bundle_id: str
    generated_at: int = 0
    file_count: int = 0
    chunk_count: int = 0
    overview: str = ""
    modules: List[Dict[str, Any]] = Field(default_factory=list)
    key_files: List[Dict[str, Any]] = Field(default_factory=list)
    dependencies: List[Dict[str, Any]] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    unknowns: List[str] = Field(default_factory=list)
    citations: List[str] = Field(default_factory=list)
    adapter_maps: Dict[str, Any] = Field(default_factory=dict)
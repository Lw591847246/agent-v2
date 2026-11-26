# app/skills/code/bundle/store.py
"""bundle Redis + 本地原始文件存储。路径锚定项目根，不依赖 cwd。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from app.core import redis_kv
from app.core.exceptions import BadRequestException
from app.skills.code.bundle.contracts import BundleFile, BundleMeta, MergedCodeMap
from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, ScanProgress,
)

# app/skills/code/bundle/store.py -> bundle -> code -> skills -> app -> 项目根
_PROJECT_ROOT = Path(__file__).resolve().parents[4]


def bundle_root(bundle_id: str) -> str:
    return str(_PROJECT_ROOT / "data" / "uploads" / "bundles" / bundle_id)


class CodeBundleStore:
    @staticmethod
    def _k(bundle_id: str, suffix: str) -> str:
        return f"bundle:{bundle_id}:{suffix}"

    # ---------- meta ----------
    def set_meta(self, meta: BundleMeta) -> None:
        redis_kv.set_json(self._k(meta.bundle_id, "meta"), meta.model_dump())

    def get_meta(self, bundle_id: str) -> Optional[BundleMeta]:
        data = redis_kv.get_json(self._k(bundle_id, "meta"), default=None)
        if not data:
            return None
        try:
            return BundleMeta(**data)
        except Exception:
            return None

    # ---------- files ----------
    def set_files(self, bundle_id: str, files: List[BundleFile]) -> None:
        redis_kv.set_json(
            self._k(bundle_id, "files"),
            [f.model_dump() for f in files],
        )

    def get_files(self, bundle_id: str) -> List[BundleFile]:
        rows = redis_kv.get_json(self._k(bundle_id, "files"), default=[]) or []
        out = []
        for r in rows:
            try:
                out.append(BundleFile(**r))
            except Exception:
                continue
        return out

    # ---------- chunks / summaries ----------
    def set_chunks(self, bundle_id: str, chunks: List[DocumentChunk]) -> None:
        key = self._k(bundle_id, "chunks")
        redis_kv.delete(key)
        for c in chunks:
            redis_kv.hset_json(key, c.chunk_id, c.model_dump())

    def get_chunks(self, bundle_id: str) -> List[DocumentChunk]:
        rows = redis_kv.hgetall_json(self._k(bundle_id, "chunks"))
        out = []
        for r in rows.values():
            try:
                out.append(DocumentChunk(**r))
            except Exception:
                continue
        return out

    def set_summary(self, bundle_id: str, s: DocumentChunkSummary) -> None:
        redis_kv.hset_json(self._k(bundle_id, "summaries"), s.chunk_id, s.model_dump())

    # ---------- adapter maps ----------
    def set_adapter_map(self, bundle_id: str, amap: DocumentMap) -> None:
        redis_kv.hset_json(
            self._k(bundle_id, "adapter_maps"), amap.adapter, amap.model_dump(),
        )

    def get_adapter_maps(self, bundle_id: str) -> Dict[str, DocumentMap]:
        rows = redis_kv.hgetall_json(self._k(bundle_id, "adapter_maps"))
        out: Dict[str, DocumentMap] = {}
        for name, r in rows.items():
            try:
                out[name] = DocumentMap(**r)
            except Exception:
                continue
        return out

    # ---------- merged map ----------
    def set_map(self, bundle_id: str, merged: MergedCodeMap) -> None:
        redis_kv.set_json(self._k(bundle_id, "map"), merged.model_dump())

    def get_map(self, bundle_id: str) -> Optional[MergedCodeMap]:
        data = redis_kv.get_json(self._k(bundle_id, "map"), default=None)
        if not data:
            return None
        try:
            return MergedCodeMap(**data)
        except Exception:
            return None

    # ---------- progress ----------
    def set_progress(self, p: ScanProgress) -> None:
        redis_kv.set_json(self._k(p.bundle_id, "progress"), p.model_dump())

    def get_progress(self, bundle_id: str) -> Optional[ScanProgress]:
        data = redis_kv.get_json(self._k(bundle_id, "progress"), default=None)
        if not data:
            return None
        try:
            return ScanProgress(**data)
        except Exception:
            return None

    # ---------- 原始文件读取 ----------
    # 修复说明：
    # 原先复用 app.utils.safe_path.safe_join（为 /asset 单文件上传设计，
    # 契约是入参必须是裸文件名、禁止出现路径分隔符 '/'）。
    # 而 bundle 的 storage_key 是带子目录的多级相对路径（如 app/bootstrap.py），
    # 导致扫描重读时每个文件都被判非法，抛 BadRequestException(400, "invalid filename")，
    # 表现为上传 200 落盘成功，但切片阶段 100% 失败、chunks=0。
    #
    # 现改为与写盘侧（file_upload_service.save_bundle_files 用 os.path.join
    # 建多级子目录落盘）同一口径：允许多级相对路径，
    # 但 resolve 后必须落在 raw 根目录之内，用 base not in target.parents
    # 防 '../' 越界穿越，安全语义不降级。
    def read_raw(self, bundle_id: str, storage_key: str) -> bytes:
        base = (Path(bundle_root(bundle_id)) / "raw").resolve()
        # storage_key 可能是多级相对路径，拼接后统一 resolve 成绝对路径再校验
        target = (base / storage_key).resolve()
        if target != base and base not in target.parents:
            raise BadRequestException("非法文件路径")
        with open(target, "rb") as f:
            return f.read()


code_bundle_store = CodeBundleStore()

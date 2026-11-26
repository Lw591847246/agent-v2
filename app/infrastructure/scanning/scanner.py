# app/infrastructure/scanning/scanner.py
"""通用 MapReduceScanner：状态机 + 进度 + 逐片短租约 GPU 锁。

业务差异全部通过 DocumentAdapter 注入，本文件不感知 code/text/ppt。
"""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Callable, Dict, List, Optional

from app.core.logger import logger
from app.infrastructure.scanning.base import DocumentAdapter, ModelExecutor
from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, FileRecord, ScanProgress, ScanResult,
)
from app.infrastructure.scanning.registry import adapter_registry


class RawFileReader:
    """读原始文件内容的抽象；由 code skill 的 store 实现。"""

    def read(self, bundle_id: str, storage_key: str) -> bytes:
        raise NotImplementedError


class MapReduceScanner:
    def __init__(
        self,
        file_reader: RawFileReader,
        model_executor: ModelExecutor,
        *,
        yield_sleep_ms: int = 150,
        retry: int = 2,
        token_est_ratio: int = 3,
    ):
        self._reader = file_reader
        self._executor = model_executor
        self._yield_sleep_ms = yield_sleep_ms
        self._retry = retry
        self._token_est_ratio = token_est_ratio

    def scan(
        self,
        bundle_id: str,
        files: List[FileRecord],
        progress: ScanProgress,
        on_progress: Callable[[ScanProgress], None],
        adapters: Optional[List[DocumentAdapter]] = None,
    ) -> ScanResult:
        adapter_pool = adapters or adapter_registry.all()
        routed: List[tuple] = []          # (FileRecord, DocumentAdapter)
        skipped: Dict[str, int] = defaultdict(int)
        category_counts: Dict[str, int] = defaultdict(int)
        adapter_counts: Dict[str, int] = defaultdict(int)

        for f in files:
            if f.skipped_reason:
                skipped[f.skipped_reason] += 1
                continue
            picked = None
            for a in sorted(adapter_pool, key=lambda x: x.priority):
                try:
                    if a.supports(f):
                        picked = a
                        break
                except Exception as e:
                    logger.warning(f"[Scan] adapter={a.name} supports 异常: {e}")
            if picked is None:
                skipped["unsupported"] += 1
                continue
            routed.append((f, picked))
            adapter_counts[picked.name] += 1

        category_counts["total"] = len(files)
        category_counts["routed"] = len(routed)
        category_counts.update(skipped)
        progress.category_counts = dict(category_counts)
        progress.adapter_counts = dict(adapter_counts)
        progress.phase = "chunking"
        progress.status = "scanning"
        progress.updated_at = int(time.time())
        on_progress(progress)

        # 1. 切片
        all_chunks: List[tuple] = []      # (adapter, chunk)
        for f, adapter in routed:
            try:
                content = self._reader.read(bundle_id, f.storage_key)
                chunks = adapter.chunk(f, content)
                for c in chunks:
                    all_chunks.append((adapter, c))
            except Exception as e:
                logger.warning(f"[Scan] 切片失败 {f.relpath}: {e}")

        progress.total = len(all_chunks)
        progress.processed = 0
        progress.phase = "mapping"
        progress.status = "mapping"
        on_progress(progress)

        # 2. Map
        summaries_by_adapter: Dict[str, List[DocumentChunkSummary]] = defaultdict(list)
        for i, (adapter, chunk) in enumerate(all_chunks, 1):
            summary = self._map_one(adapter, chunk)
            if summary:
                summaries_by_adapter[adapter.name].append(summary)
            progress.processed = i
            progress.current = chunk.file
            progress.updated_at = int(time.time())
            on_progress(progress)
            if self._yield_sleep_ms > 0:
                time.sleep(self._yield_sleep_ms / 1000.0)

        # 3. Reduce per adapter
        progress.phase = "reducing"
        progress.status = "reducing"
        progress.updated_at = int(time.time())
        on_progress(progress)

        maps: List[DocumentMap] = []
        for name, summaries in summaries_by_adapter.items():
            adapter = next((a for a in adapter_pool if a.name == name), None)
            if not adapter:
                continue
            try:
                maps.append(adapter.reduce(bundle_id, summaries, self._executor))
            except Exception as e:
                logger.error(f"[Scan] adapter={name} reduce 失败: {e}", exc_info=True)

        progress.phase = "done"
        progress.status = "done"
        progress.finished_at = int(time.time())
        progress.updated_at = progress.finished_at
        on_progress(progress)

        return ScanResult(
            bundle_id=bundle_id, maps=maps,
            skipped=dict(skipped), progress=progress,
        )

    def _map_one(self, adapter: DocumentAdapter,
                 chunk: DocumentChunk) -> Optional[DocumentChunkSummary]:
        payload = adapter.map_user_payload(chunk)
        for attempt in range(self._retry + 1):
            try:
                raw = self._executor.complete(
                    adapter.map_model_key(),
                    [{"role": "system", "content": adapter.map_system_prompt()},
                     {"role": "user", "content": payload}],
                    max_tokens=adapter.map_max_tokens(),
                )
                return adapter.parse_map_output(raw, chunk)
            except Exception as e:
                logger.warning(
                    f"[Scan] adapter={adapter.name} chunk={chunk.chunk_id} "
                    f"第 {attempt + 1} 次失败: {e}"
                )
        logger.error(f"[Scan] adapter={adapter.name} chunk={chunk.chunk_id} 放弃")
        return None
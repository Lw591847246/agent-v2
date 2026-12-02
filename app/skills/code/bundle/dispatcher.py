# app/skills/code/bundle/dispatcher.py
"""上传 final 后触发后台扫描；懒加载单例 + shutdown，避免 import 即建线程池。"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

from app.core.gpu_lock import GPUResource, gpu_lock
from app.core.logger import logger
from app.infrastructure.scanning.base import ModelExecutor, ScanSink
from app.infrastructure.scanning.contracts import (
    DocumentMap, FileRecord, ScanProgress, ScanResult,
)
from app.infrastructure.scanning.registry import adapter_registry
from app.infrastructure.scanning.scanner import MapReduceScanner, RawFileReader
from app.skills.code.bundle.adapter import CodeAdapter
from app.skills.code.bundle.config import code_bundle_cfg
from app.skills.code.bundle.contracts import MergedCodeMap
from app.skills.code.bundle.store import code_bundle_store


class _LocalGpuExecutor(ModelExecutor):
    def complete(self, model_key: str, messages: List[dict], max_tokens: int = 800) -> str:
        from app.infrastructure.clients.ollama_client import ollama_client
        ticket = gpu_lock.acquire(
            GPUResource.OLLAMA_CHAT, task="bundle-scan", timeout=600,
        )
        try:
            resp = ollama_client.chat(service="chat", model_key=model_key, messages=messages, keep_alive="10m", )
            if isinstance(resp, dict):
                msg = resp.get("message") or {}
                return str(msg.get("content") or resp.get("response") or "")
            return str(resp or "")
        finally:
            try:
                ticket.release()
            except Exception as e:
                logger.warning(f"[BundleScan] 释放 GPU 租约失败: {e}")


class _BundleReader(RawFileReader):
    def read(self, bundle_id: str, storage_key: str) -> bytes:
        return code_bundle_store.read_raw(bundle_id, storage_key)


class _BundleScanSink(ScanSink):
    """把扫描期的切片 / 符号索引落到 CodeBundleStore。"""

    def on_chunks(self, bundle_id, chunks):
        code_bundle_store.set_chunks(bundle_id, chunks)

    def on_symbols(self, bundle_id, indexes, reverse):
        code_bundle_store.set_symbols(bundle_id, indexes, reverse)


class CodeBundleDispatcher:
    def __init__(self):
        self._executor_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="bundle-scan",
        )
        self._scanner = MapReduceScanner(
            file_reader=_BundleReader(),
            model_executor=_LocalGpuExecutor(),
            yield_sleep_ms=code_bundle_cfg.yield_sleep_ms,
            retry=code_bundle_cfg.retry,
            token_est_ratio=code_bundle_cfg.token_est_ratio,
        )
        self._sink = _BundleScanSink()
        adapter_registry.register(CodeAdapter())

    def dispatch(self, bundle_id: str) -> None:
        self._executor_pool.submit(self._run, bundle_id)

    def shutdown(self) -> None:
        try:
            self._executor_pool.shutdown(wait=False)
        except Exception as e:
            logger.warning(f"[BundleScan] shutdown 失败: {e}")

    def _run(self, bundle_id: str) -> None:
        meta = code_bundle_store.get_meta(bundle_id)
        if not meta:
            logger.warning(f"[BundleScan] bundle={bundle_id} 无 meta，跳过")
            return

        files = code_bundle_store.get_files(bundle_id)
        records = [
            FileRecord(
                relpath=f.relpath,
                category=f.category,
                language=f.language,
                size=f.size,
                sha256=f.sha256,
                storage_key=f.storage_key,
                skipped_reason="doc_unsupported" if f.category == "doc" else (
                    "binary" if f.category == "binary" else ""
                ),
            )
            for f in files
        ]

        progress = ScanProgress(
            bundle_id=bundle_id, status="queued", phase="queued",
            started_at=int(time.time()), updated_at=int(time.time()),
        )
        code_bundle_store.set_progress(progress)
        meta.status = "scanning"
        meta.updated_at = int(time.time())
        code_bundle_store.set_meta(meta)

        def _on_progress(p: ScanProgress) -> None:
            code_bundle_store.set_progress(p)

        try:
            result: ScanResult = self._scanner.scan(
                bundle_id=bundle_id,
                files=records,
                progress=progress,
                on_progress=_on_progress,
                sink=self._sink,
                static_index=code_bundle_cfg.use_static_index,
            )
            for amap in result.maps:
                code_bundle_store.set_adapter_map(bundle_id, amap)
            merged = self._merge_maps(bundle_id, result.maps, len(files))
            code_bundle_store.set_map(bundle_id, merged)
            meta.status = "ready"
            meta.updated_at = int(time.time())
            code_bundle_store.set_meta(meta)
            logger.info(
                f"[BundleScan] 完成 bundle={bundle_id} files={len(files)} "
                f"chunks={sum(m.chunk_count for m in result.maps)}"
            )
        except Exception as e:
            logger.error(f"[BundleScan] bundle={bundle_id} 失败: {e}", exc_info=True)
            p = code_bundle_store.get_progress(bundle_id) or progress
            p.status = "failed"
            p.error = str(e)
            p.finished_at = int(time.time())
            code_bundle_store.set_progress(p)
            meta.status = "failed"
            meta.updated_at = int(time.time())
            code_bundle_store.set_meta(meta)

    @staticmethod
    def _merge_maps(bundle_id: str, maps: List[DocumentMap], file_count: int) -> MergedCodeMap:
        if not maps:
            return MergedCodeMap(bundle_id=bundle_id, generated_at=int(time.time()))
        code_map = next((m for m in maps if m.adapter == "code"), None)
        text_map = next((m for m in maps if m.adapter == "text"), None)

        merged = MergedCodeMap(
            bundle_id=bundle_id, generated_at=int(time.time()),
            file_count=file_count,
            chunk_count=sum(m.chunk_count for m in maps),
            overview=(code_map.overview if code_map else "") or (text_map.overview if text_map else ""),
            citations=list(dict.fromkeys(c for m in maps for c in (m.citations or []))),
            adapter_maps={m.adapter: m.model_dump() for m in maps},
        )
        if code_map:
            payload = code_map.payload
            merged.modules = payload.get("modules") or []
            merged.key_files = payload.get("key_files") or []
            merged.dependencies = payload.get("dependencies") or []
            merged.risks = payload.get("risks") or []
            merged.unknowns = payload.get("unknowns") or []
        if text_map:
            risks = text_map.payload.get("risks") or []
            merged.risks = list(dict.fromkeys([*merged.risks, *risks]))
        return merged


_dispatcher_singleton: Optional[CodeBundleDispatcher] = None
_dispatcher_lock = threading.Lock()


def get_code_bundle_dispatcher() -> CodeBundleDispatcher:
    global _dispatcher_singleton
    if _dispatcher_singleton is None:
        with _dispatcher_lock:
            if _dispatcher_singleton is None:
                _dispatcher_singleton = CodeBundleDispatcher()
    return _dispatcher_singleton


def shutdown_code_bundle_dispatcher() -> None:
    global _dispatcher_singleton
    with _dispatcher_lock:
        if _dispatcher_singleton is not None:
            _dispatcher_singleton.shutdown()
            _dispatcher_singleton = None
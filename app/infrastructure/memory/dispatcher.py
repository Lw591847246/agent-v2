# app/infrastructure/memory/dispatcher.py
"""知识库入库调度器（L2 独立队列）。

照 code/bundle/dispatcher 模式：
  - 独立 ThreadPoolExecutor(max_workers=1) 串行入库
  - 复用 gpu_lock.lease(OLLAMA_EMBEDDING) 与 chat 共存
  - 复用 metrics / trace_context
  - 进度写 Redis（不写 MySQL）
"""
from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from app.core import metrics
from app.core.gpu_lock import GPUResource, gpu_lock
from app.core.logger import logger
from app.infrastructure.clients.ollama_client import ollama_client
from app.infrastructure.memory.ingestors.contracts import RawSource
from app.infrastructure.memory.ingestors.registry import ingestor_registry
from app.infrastructure.memory.progress_store import progress_store
from app.infrastructure.memory.vector_store.chroma_adapter import get_chroma_adapter


def _make_doc_id(user_id: int, file_hash: str) -> str:
    return f"u{user_id}:{file_hash[:16]}"


class KnowledgeDispatcher:

    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-ingest")

    def submit(self, meta: dict, task_id: str) -> str:
        """提交入库任务（非阻塞）。meta 来自 file_registry。"""
        self._pool.submit(self._run, meta, task_id)
        logger.info(f"[KbDispatcher] submitted task={task_id} file={meta.get('file_id')}")
        return task_id

    def shutdown(self) -> None:
        try:
            self._pool.shutdown(wait=False)
        except Exception as e:
            logger.warning(f"[KbDispatcher] shutdown: {e}")

    def _run(self, meta: dict, task_id: str) -> None:
        """后台执行：抽取 → embed → upsert。"""
        file_id = meta.get("file_id", "")
        started = time.time()
        try:
            # 1. 读文件字节
            path = meta.get("path")
            if not path:
                self._fail(task_id, "文件路径缺失", "NO_PATH")
                return
            with open(path, "rb") as f:
                content = f.read()
            if not content:
                self._fail(task_id, "文件为空", "EMPTY_FILE")
                return

            file_hash = hashlib.sha256(content).hexdigest()
            user_id = int(meta.get("user_id") or 0)
            doc_id = _make_doc_id(user_id, file_hash)

            # 2. 内容级幂等
            chroma = get_chroma_adapter()
            if chroma.exists(doc_id, user_id):
                logger.info(f"[KbDispatcher] 已存在跳过 doc={doc_id}")
                progress_store.mark_phase(task_id, "writing", "done")
                progress_store.finish(task_id, chunk_count=0)
                return

            # 3. 选 Processor
            source = RawSource(
                source_id=file_id,
                source_type="upload_file",
                content=content,
                filename=meta.get("filename") or meta.get("name"),
                mime_type=None,
                user_id=user_id,
                dept_id=-1,
                visibility="private",
                file_hash=file_hash,
            )
            processor = ingestor_registry.find(source)
            if not processor:
                self._fail(task_id, f"不支持的类型: {source.filename}", "NO_PROCESSOR")
                return

            # 4. 抽取（在 GPU 锁外）
            t0 = time.time()
            try:
                chunks = processor.extract(source)
            except Exception as e:
                self._fail(task_id, f"解析失败: {e}", "EXTRACT_FAILED")
                return
            if not chunks:
                self._fail(task_id, "解析结果为空", "EMPTY_CHUNKS")
                return
            progress_store.mark_phase(
                task_id, "extracting", "done",
                duration_ms=int((time.time() - t0) * 1000),
            )

            # 5. embed（拿 GPU 锁，与 chat 共存）
            t0 = time.time()
            progress_store.mark_phase(task_id, "embedding", "active")
            try:
                with gpu_lock.lease(
                    GPUResource.OLLAMA_EMBEDDING, task="kb-ingest", timeout=600,
                ):
                    # ⭐ 拿到锁才算"排队完成"
                    progress_store.mark_phase(
                        task_id, "queued", "done",
                        duration_ms=int((time.time() - t0) * 1000),
                    )
                    t_emb = time.time()
                    progress_store.mark_phase(task_id, "embedding", "active")
                    texts = [c.text for c in chunks]
                    vectors = ollama_client.embed_batch(texts)
                if not vectors or len(vectors) != len(chunks):
                    self._fail(task_id, f"embed 返回数量不符: {len(vectors)}/{len(chunks)}", "EMBED_FAILED")
                    return
            except Exception as e:
                self._fail(task_id, f"embed 失败: {e}", "EMBED_FAILED")
                return
            progress_store.mark_phase(
                task_id, "embedding", "done",
                duration_ms=int((time.time() - t_emb) * 1000),
            )

            # 6. 批量写入（文件级原子性）
            t0 = time.time()
            progress_store.mark_phase(task_id, "writing", "active")
            base_metadata = {
                "modality": processor.modality.value,
                "format": (source.filename or "").rsplit(".", 1)[-1].lower() if source.filename and "." in source.filename else "",
                "source_type": "upload_file",
                "layer": "knowledge",
                "user_id": user_id,
                "dept_id": -1,
                "visibility": "private",
                "doc_id": doc_id,
                "file_id": file_id,
                "file_hash": file_hash,
                "filename": source.filename or "",
                "created_at": int(time.time()),
            }
            try:
                n = chroma.upsert(chunks, vectors, base_metadata)
            except Exception as e:
                self._fail(task_id, f"写库失败: {e}", "WRITE_FAILED")
                return
            progress_store.mark_phase(
                task_id, "writing", "done",
                duration_ms=int((time.time() - t0) * 1000),
            )

            # 7. 完成
            progress_store.finish(task_id, chunk_count=n)
            metrics.inc("knowledge_ingest_total", {"result": "success"})
            logger.info(
                f"[KbDispatcher] 完成 task={task_id} file={file_id} "
                f"chunks={n} 耗时={int((time.time()-started)*1000)}ms"
            )

        except Exception as e:
            logger.error(f"[KbDispatcher] 未处理异常 task={task_id}: {e}", exc_info=True)
            self._fail(task_id, f"未处理异常: {e}", "UNHANDLED")

    def _fail(self, task_id: str, error: str, code: str) -> None:
        metrics.inc("knowledge_ingest_total", {"result": "failed"})
        progress_store.fail(task_id, error=error, error_code=code)


_dispatcher: Optional[KnowledgeDispatcher] = None
_lock = threading.Lock()


def get_knowledge_dispatcher() -> KnowledgeDispatcher:
    global _dispatcher
    if _dispatcher is None:
        with _lock:
            if _dispatcher is None:
                _dispatcher = KnowledgeDispatcher()
    return _dispatcher


def shutdown_knowledge_dispatcher() -> None:
    global _dispatcher
    with _lock:
        if _dispatcher is not None:
            _dispatcher.shutdown()
            _dispatcher = None
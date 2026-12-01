# app/infrastructure/scanning/scanner.py
"""
    通用扫描器：静态索引 / LLM MapReduce 双路径。
  - static_index=True （静态索引起步，推荐）：
      切片 → sink 落 chunks → 逐文件抽静态符号索引 → sink 落 symbols →
      本地合成代码地图（零 LLM）。上传秒级就绪。
  - static_index=False（原 MapReduce）：
      切片 → 逐 chunk 调 LLM Map → adapter.reduce 归并出地图。慢，保留作回退。

业务差异全部通过 DocumentAdapter 注入；落库通过 ScanSink 回调，本文件不 import store。
"""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Callable, Dict, List, Optional

from app.core.logger import logger
from app.infrastructure.scanning.base import DocumentAdapter, ModelExecutor, ScanSink
from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, FileRecord, ScanProgress, ScanResult,
)
from app.infrastructure.scanning.registry import adapter_registry
from app.skills.code.bundle.symbol_index import dependency_edges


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

    # ============================ 主入口 ============================
    def scan(
        self,
        bundle_id: str,
        files: List[FileRecord],
        progress: ScanProgress,
        on_progress: Callable[[ScanProgress], None],
        adapters: Optional[List[DocumentAdapter]] = None,
        *,
        sink: Optional[ScanSink] = None,
        static_index: bool = False,
    ) -> ScanResult:
        routed = self._route(files, progress, on_progress, adapters)
        category_counts = progress.category_counts

        # 1. 切片（两条路径共用）
        all_chunks: List[tuple] = []
        indexed_files: List[tuple] = []   # (FileRecord, index dict)
        for f, adapter in routed:
            try:
                content = self._reader.read(bundle_id, f.storage_key)
            except Exception as e:
                logger.warning(f"[Scan] 读取失败 {f.relpath}: {e}")
                continue
            try:
                chunks = adapter.chunk(f, content)
            except Exception as e:
                logger.warning(f"[Scan] 切片失败 {f.relpath}: {e}")
                chunks = []
            for c in chunks:
                all_chunks.append((adapter, c))
            if static_index:
                try:
                    idx = adapter.build_symbol_index(f, content)
                except Exception as e:
                    logger.warning(f"[Scan] 符号索引失败 {f.relpath}: {e}")
                    idx = None
                if idx:
                    indexed_files.append((f, idx))

        progress.total = len(all_chunks)
        progress.processed = 0
        progress.updated_at = int(time.time())
        on_progress(progress)

        # 切片落库（修 bug 取原文用）
        if sink and all_chunks:
            try:
                sink.on_chunks(bundle_id, [c for _, c in all_chunks])
            except Exception as e:
                logger.warning(f"[Scan] chunks 落库失败: {e}")

        if static_index:
            return self._scan_static(
                bundle_id, indexed_files, all_chunks, category_counts,
                progress, on_progress, sink,
            )
        return self._scan_llm(bundle_id, all_chunks, progress, on_progress, adapters)

    # ============================ 路由 ============================
    def _route(self, files, progress, on_progress, adapters):
        adapter_pool = adapters or adapter_registry.all()
        routed: List[tuple] = []
        skipped: Dict[str, int] = defaultdict(int)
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

        category_counts: Dict[str, int] = {"total": len(files), "routed": len(routed)}
        category_counts.update(skipped)
        progress.category_counts = category_counts
        progress.adapter_counts = dict(adapter_counts)
        progress.phase = "indexing"
        progress.status = "scanning"
        progress.updated_at = int(time.time())
        on_progress(progress)
        return routed

    # ==================== 静态索引路径（秒级，零 LLM） ====================
    def _scan_static(self, bundle_id, indexed_files, all_chunks,
                     category_counts, progress, on_progress, sink) -> ScanResult:
        from app.skills.code.bundle.symbol_index import collect_symbols, dependency_edges

        progress.phase = "indexing"
        progress.status = "indexing"
        progress.total = max(1, len(indexed_files))
        progress.processed = 0
        on_progress(progress)

        indexes = [idx for _, idx in indexed_files]
        # 模块点分名 -> bundle 内文件，用于把 import 解析到具体文件
        known: Dict[str, str] = {}
        for idx in indexes:
            mod = idx["file"][:-3] if idx["file"].endswith(".py") else idx["file"]
            known[mod.replace("/", ".")] = idx["file"]

        reverse = collect_symbols(indexes)

        if sink:
            try:
                sink.on_symbols(bundle_id, indexes, reverse)
            except Exception as e:
                logger.warning(f"[Scan] symbols 落库失败: {e}")

        progress.processed = len(indexes)
        progress.phase = "merging"
        progress.status = "reducing"
        progress.updated_at = int(time.time())
        on_progress(progress)

        code_map = self._build_static_map(bundle_id, indexes, all_chunks, known)
        maps = [code_map] if code_map else []

        progress.phase = "done"
        progress.status = "done"
        progress.processed = progress.total
        progress.finished_at = int(time.time())
        progress.updated_at = progress.finished_at
        on_progress(progress)

        return ScanResult(bundle_id=bundle_id, maps=maps,
                          skipped={k: v for k, v in category_counts.items()
                                   if k not in ("total", "routed")},
                          progress=progress)

    @staticmethod
    def _build_static_map(bundle_id, indexes, all_chunks, known) -> Optional[DocumentMap]:
        """由符号索引本地合成 MergedCodeMap 可读原料（不依赖 LLM）。"""
        if not indexes:
            return None
        n_files = len(indexes)
        n_cls = sum(len(i["classes"]) for i in indexes)
        n_fn = sum(len(i["functions"]) for i in indexes)
        n_chunks = len(all_chunks)

        # 模块 = 顶层目录（或包路径首段）
        modules: Dict[str, Dict] = {}
        for i in indexes:
            parts = i["file"].split("/")
            mod = "/".join(parts[:-1]) or "."
            ent = modules.setdefault(mod, {"name": mod, "files": [], "_doc": "", "_w": 0})
            ent["files"].append(i["file"])
            ent["_w"] += len(i["classes"]) + len(i["functions"])
            if not ent["_doc"] and i.get("module_doc"):
                ent["_doc"] = i["module_doc"]

        norm_modules = []
        for mod, ent in sorted(modules.items(), key=lambda kv: -kv[1]["_w"]):
            norm_modules.append({
                "name": ent["name"],
                "responsibility": (ent["_doc"] or f"{len(ent['files'])} 个文件").splitlines()[0][:80],
                "files": ent["files"][:40],
            })

        # 关键文件 = 符号最多
        ranked = sorted(indexes, key=lambda i: -(len(i["classes"]) + len(i["functions"])))
        key_files = []
        for i in ranked[:40]:
            syms = [f["name"] for f in i["functions"]] + [c["name"] for c in i["classes"]]
            key_files.append({
                "file": i["file"],
                "role": i.get("module_doc", "").splitlines()[0][:60] if i.get("module_doc") else "",
                "symbols": syms[:15],
            })

        deps = dependency_edges(indexes, known)
        # 仅保留能落地到 bundle 内文件 或 明显的跨模块引用，限量防爆
        dep_view = [d for d in deps if d["resolved"]][:200]

        overview = (
            f"静态索引概览：{n_files} 个文件 / {n_cls} 个类 / {n_fn} 个函数 / {n_chunks} 个切片。"
            f"代码骨架由 AST/正则离线抽取，未调用大模型。"
        )
        return DocumentMap(
            bundle_id=bundle_id, adapter="code",
            generated_at=int(time.time()),
            file_count=n_files, chunk_count=n_chunks,
            overview=overview,
            payload={
                "modules": norm_modules,
                "key_files": key_files,
                "dependencies": [{"from": d["from"], "to": d["to"], "type": "import"}
                                for d in dep_view],
                "risks": [], "unknowns": [],
            },
            citations=[i["file"] for i in ranked[:40]],
        )

    # ==================== 原 MapReduce LLM 路径（回退用） ====================
    def _scan_llm(self, bundle_id, all_chunks, progress, on_progress, adapters) -> ScanResult:
        summaries_by_adapter: Dict[str, List[DocumentChunkSummary]] = defaultdict(list)
        progress.phase = "mapping"
        progress.status = "mapping"
        on_progress(progress)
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

        progress.phase = "reducing"
        progress.status = "reducing"
        progress.updated_at = int(time.time())
        on_progress(progress)

        adapter_pool = adapters or adapter_registry.all()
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
        return ScanResult(bundle_id=bundle_id, maps=maps, skipped={}, progress=progress)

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

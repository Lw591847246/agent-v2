# app/skills/code/bundle/store.py
"""bundle Redis + 本地原始文件存储 + 轻量静态符号索引 + 召回。路径锚定项目根。
--------------------------
- store.build_overview(bundle_id)：从静态符号索引聚合工程概览，包含：
  · 文件总数 / 类数 / 函数数 / 总行数 / 语言分布
  · 按目录分组的模块摘要（每组含 module_doc 首行、文件数、类/函数名）
  · imports 依赖摘要（跨模块依赖 top N）
  · 文件规模分布（按 loc 排序的前 N 个"大文件"）
  信息量比 assembler 手拼兜底翻 2-3 倍，架构评审更具体。

P2/P3 修复保留：删除 auto_rev / set_symbol_index、修 find_files_by_symbol、
所有 Redis key 加 TTL。
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.core import redis_kv
from app.core.exceptions import BadRequestException
from app.skills.code.bundle.contracts import BundleFile, BundleMeta, MergedCodeMap
from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, ScanProgress,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}")
_PATH_IN_QUERY_RE = re.compile(
    r"[\w./-]+\.(?:py|js|ts|tsx|jsx|vue|java|go|rs|c|cpp|h|cs|php|rb|sql|sh)\b", re.I
)


def bundle_root(bundle_id: str) -> str:
    return str(_PROJECT_ROOT / "data" / "uploads" / "bundles" / bundle_id)


def _ttl_seconds() -> int:
    try:
        from app.config.loader import config
        hours = int(config.get("code.bundle_ttl_hours", 24) or 24)
        return max(0, hours * 3600)
    except Exception:
        return 24 * 3600


def _tokenize(query: str) -> List[str]:
    if not query:
        return []
    toks = [t.lower() for t in _TOKEN_RE.findall(query)]
    return list(dict.fromkeys(toks))


class CodeBundleStore:
    @staticmethod
    def _k(bundle_id: str, suffix: str) -> str:
        return f"bundle:{bundle_id}:{suffix}"

    @staticmethod
    def _ttl() -> Optional[int]:
        n = _ttl_seconds()
        return n if n > 0 else None

    # ---------- meta / files ----------
    def set_meta(self, meta: BundleMeta) -> None:
        redis_kv.set_json(self._k(meta.bundle_id, "meta"), meta.model_dump(), ttl=self._ttl())

    def get_meta(self, bundle_id: str) -> Optional[BundleMeta]:
        data = redis_kv.get_json(self._k(bundle_id, "meta"), default=None)
        if not data:
            return None
        try:
            return BundleMeta(**data)
        except Exception:
            return None

    def set_files(self, bundle_id: str, files: List[BundleFile]) -> None:
        redis_kv.set_json(
            self._k(bundle_id, "files"),
            [f.model_dump() for f in files],
            ttl=self._ttl(),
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

    # ---------- chunks / summaries / maps ----------
    def set_chunks(self, bundle_id: str, chunks: List[DocumentChunk]) -> None:
        key = self._k(bundle_id, "chunks")
        ttl = self._ttl()
        redis_kv.delete(key)
        for c in chunks:
            redis_kv.hset_json(key, c.chunk_id, c.model_dump(), ttl=ttl)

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
        redis_kv.hset_json(
            self._k(bundle_id, "summaries"), s.chunk_id, s.model_dump(), ttl=self._ttl(),
        )

    def set_adapter_map(self, bundle_id: str, amap: DocumentMap) -> None:
        redis_kv.hset_json(
            self._k(bundle_id, "adapter_maps"), amap.adapter, amap.model_dump(), ttl=self._ttl(),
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

    def set_map(self, bundle_id: str, merged: MergedCodeMap) -> None:
        redis_kv.set_json(self._k(bundle_id, "map"), merged.model_dump(), ttl=self._ttl())

    def get_map(self, bundle_id: str) -> Optional[MergedCodeMap]:
        data = redis_kv.get_json(self._k(bundle_id, "map"), default=None)
        if not data:
            return None
        try:
            return MergedCodeMap(**data)
        except Exception:
            return None

    def set_progress(self, p: ScanProgress) -> None:
        redis_kv.set_json(self._k(p.bundle_id, "progress"), p.model_dump(), ttl=self._ttl())

    def get_progress(self, bundle_id: str) -> Optional[ScanProgress]:
        data = redis_kv.get_json(self._k(bundle_id, "progress"), default=None)
        if not data:
            return None
        try:
            return ScanProgress(**data)
        except Exception:
            return None

    # =====================================================================
    # 会话 -> 活跃 bundle
    # =====================================================================
    @staticmethod
    def _session_key(session_id: str) -> str:
        return f"session:{session_id}:bundle"

    def set_session_bundle(self, session_id: str, bundle_id: str) -> None:
        if not session_id or not bundle_id:
            return
        redis_kv.set_json(self._session_key(session_id), bundle_id, ttl=self._ttl())

    def get_session_bundle(self, session_id: str) -> Optional[str]:
        if not session_id:
            return None
        try:
            val = redis_kv.get_json(self._session_key(session_id), default=None)
        except Exception:
            return None
        if isinstance(val, str) and val:
            return val
        if isinstance(val, dict):
            bid = val.get("bundle_id")
            return bid if isinstance(bid, str) and bid else None
        return None

    # =====================================================================
    # 静态符号索引
    # =====================================================================
    def set_symbols(self, bundle_id: str, indexes: List[dict],
                    reverse: Optional[Dict[str, List[str]]] = None) -> None:
        sym_key = self._k(bundle_id, "symbols")
        rev_key = self._k(bundle_id, "sym_rev")
        ttl = self._ttl()
        redis_kv.delete(sym_key)
        redis_kv.delete(rev_key)
        for idx in indexes:
            f = idx.get("file") or idx.get("relpath") or ""
            if f:
                redis_kv.hset_json(sym_key, f, idx, ttl=ttl)
        for sym, files in (reverse or {}).items():
            redis_kv.hset_json(rev_key, sym, files, ttl=ttl)

    def get_symbols(self, bundle_id: str) -> List[dict]:
        rows = redis_kv.hgetall_json(self._k(bundle_id, "symbols")) or {}
        return [v for v in rows.values() if isinstance(v, dict)]

    def get_all_symbol_index(self, bundle_id: str) -> Dict[str, dict]:
        return redis_kv.hgetall_json(self._k(bundle_id, "symbols")) or {}

    def get_symbol_index(self, bundle_id: str, relpath: str) -> Optional[dict]:
        return self.get_all_symbol_index(bundle_id).get(relpath)

    def find_files_by_symbol(self, bundle_id: str, name: str) -> List[str]:
        if not name:
            return []
        rows = redis_kv.hgetall_json(self._k(bundle_id, "sym_rev")) or {}
        return list(rows.get(name.lower()) or [])

    def set_import_edges(self, bundle_id: str, edges: List[dict]) -> None:
        redis_kv.set_json(self._k(bundle_id, "import_edges"), edges, ttl=self._ttl())

    def get_import_edges(self, bundle_id: str) -> List[dict]:
        return redis_kv.get_json(self._k(bundle_id, "import_edges"), default=[]) or []

    # =====================================================================
    # build_overview（新）：架构评审用的工程概览
    # =====================================================================
    def build_overview(self, bundle_id: str, max_modules: int = 30,
                       max_files_per_module: int = 10,
                       max_big_files: int = 20) -> str:
        """从静态符号索引聚合工程概览，信息量比手拼兜底翻 2-3 倍。

        输出结构：
          1. 全局统计：文件数 / 类数 / 函数数 / 总行数 / 语言分布
          2. 模块摘要：按目录聚合，每模块含 doc 首行 / 文件数 / 关键类 / 关键函数
          3. 依赖摘要：跨模块 import 的 top N
          4. 大文件：按 loc 排序的 top N
        """
        symbols = self.get_symbols(bundle_id)
        if not symbols:
            return ""

        # ---- 1. 全局统计 ----
        total_files = len(symbols)
        total_classes = 0
        total_functions = 0
        total_loc = 0
        lang_counter: Dict[str, int] = defaultdict(int)
        loc_counter: List[Tuple[str, int]] = []

        # ---- 2. 按模块（目录）聚合 ----
        # module_key -> {files, classes, functions, doc, loc}
        modules: Dict[str, Dict] = defaultdict(lambda: {
            "files": [], "classes": [], "functions": [], "doc": "", "loc": 0,
        })

        # ---- 3. 依赖边 ----
        # module_a -> module_b -> count
        dep_counter: Dict[Tuple[str, str], int] = defaultdict(int)

        # 模块点分名 -> 模块目录，用于把 import 解析到具体模块
        known_modules: Dict[str, str] = {}
        for idx in symbols:
            f = idx.get("file") or ""
            if not f:
                continue
            mod = f[:-3] if f.endswith(".py") else f
            known_modules[mod.replace("/", ".")] = self._module_of(f)

        for idx in symbols:
            f = idx.get("file") or ""
            if not f:
                continue
            mod_key = self._module_of(f)
            m = modules[mod_key]
            m["files"].append(f)

            cls_list = idx.get("classes") or []
            fn_list = idx.get("functions") or []
            m["classes"].extend(cls_list)
            m["functions"].extend(fn_list)
            total_classes += len(cls_list)
            total_functions += len(fn_list)

            loc = int(idx.get("loc") or 0)
            m["loc"] += loc
            total_loc += loc
            loc_counter.append((f, loc))

            lang = idx.get("language") or "other"
            lang_counter[lang] += 1

            if not m["doc"] and idx.get("module_doc"):
                m["doc"] = str(idx["module_doc"]).strip().splitlines()[0][:120]

            # 依赖：当前文件 import -> 目标模块
            for imp in (idx.get("imports") or []):
                target = known_modules.get(imp) or known_modules.get(imp.split(".")[0])
                if target and target != mod_key:
                    dep_counter[(mod_key, target)] += 1

        # ---- 输出 ----
        lines: List[str] = []
        lines.append("【全局统计】")
        lang_str = " / ".join(f"{k}:{v}" for k, v in sorted(
            lang_counter.items(), key=lambda kv: -kv[1])[:6])
        lines.append(
            f"文件 {total_files} 个 | 类 {total_classes} 个 | 函数 {total_functions} 个 "
            f"| 总行数 {total_loc} | 语言 {lang_str or '未知'}"
        )
        lines.append("")

        # ---- 模块摘要 ----
        lines.append(f"【模块摘要】（按类/函数总数排序，top {max_modules}）")
        sorted_modules = sorted(
            modules.items(),
            key=lambda kv: -(len(kv[1]["classes"]) * 3 + len(kv[1]["functions"])),
        )[:max_modules]
        for mod_key, m in sorted_modules:
            head = f"- {mod_key}  ({len(m['files'])} 文件 / {len(m['classes'])} 类 / {len(m['functions'])} 函数 / {m['loc']} 行)"
            lines.append(head)
            if m["doc"]:
                lines.append(f"  职责: {m['doc']}")
            else:
                # 没 module_doc 时，用函数名前 5 个作为"推断职责"（避免职责字段完全为空）
                _fn_names = [x.get("name") for x in m["functions"][:5] if x.get("name")]
                if _fn_names:
                    lines.append(f"  推断职责: 提供 {', '.join(_fn_names)} 等")
            if m["classes"]:
                cls_names = [c.get("name") for c in m["classes"][:6] if c.get("name")]
                if cls_names:
                    lines.append(f"  核心类: {', '.join(cls_names)}")
            if m["functions"]:
                fn_names = [x.get("name") for x in m["functions"][:8] if x.get("name")]
                if fn_names:
                    lines.append(f"  核心函数: {', '.join(fn_names)}")
            if m["files"]:
                file_sample = m["files"][:max_files_per_module]
                lines.append(f"  文件: {', '.join(file_sample)}")
        lines.append("")

        # ---- 依赖摘要 ----
        if dep_counter:
            lines.append("【跨模块依赖】（top 20）")
            top_deps = sorted(dep_counter.items(), key=lambda kv: -kv[1])[:20]
            for (src, dst), cnt in top_deps:
                lines.append(f"- {src} -> {dst}  ({cnt} 次)")
            lines.append("")

        # ---- 大文件 ----
        if loc_counter:
            lines.append(f"【大文件】（按行数排序，top {max_big_files}）")
            for f, loc in sorted(loc_counter, key=lambda x: -x[1])[:max_big_files]:
                lines.append(f"- {f}  ({loc} 行)")
            lines.append("")

        return "\n".join(lines).strip()

    @staticmethod
    def _module_of(relpath: str) -> str:
        """文件 -> 模块（目录）。根目录文件归到 '.'。"""
        parts = relpath.replace("\\", "/").split("/")
        if len(parts) <= 1:
            return "."
        # 最多取前 2 层作为模块粒度，避免过碎
        return "/".join(parts[:min(2, len(parts) - 1)])

    # =====================================================================
    # 召回（保留为 assembler 的内部 fallback）
    # =====================================================================
    def recall(self, bundle_id: str, query: str,
               top_k: int = 12) -> List[Tuple[DocumentChunk, int]]:
        """Chunk 级召回：按统一权重打分返回 top-K 切片。

        权重来源：code_bundle_cfg.recall_weights（与 resolver.rank_files 共用）。
        """
        toks = _tokenize(query)
        paths = [p.lower() for p in _PATH_IN_QUERY_RE.findall(query or "")]
        if not toks and not paths:
            return []

        from app.skills.code.bundle.config import code_bundle_cfg
        W = code_bundle_cfg.recall_weights

        sym_index = self.get_all_symbol_index(bundle_id)
        file_syms: Dict[str, set] = {}
        for rp, fi in sym_index.items():
            names = set()
            for c in (fi.get("classes") or []):
                nm = c.get("name") if isinstance(c, dict) else getattr(c, "name", "")
                if nm:
                    names.add(str(nm).lower())
            for fn in (fi.get("functions") or []):
                nm = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", "")
                if nm:
                    names.add(str(nm).lower())
            file_syms[rp] = names

        scored: List[Tuple[DocumentChunk, int]] = []
        for c in self.get_chunks(bundle_id):
            score = 0
            cfile = (c.file or "")
            cfile_l = cfile.lower()
            fsyms = file_syms.get(cfile, set())

            # 路径匹配：用户显式提到文件，最强信号
            for p in paths:
                if p and (p in cfile_l or cfile_l.endswith(p) or p.endswith(cfile_l)):
                    score += W["path"]
                    break

            # 符号匹配：命中类名/函数名，强信号；模糊匹配打半折
            for t in toks:
                if t in fsyms:
                    score += W["symbol"]
                elif any((t in s or s in t) for s in fsyms):
                    score += max(1, W["symbol"] // 2)

            # 内容关键词命中：中等信号
            if toks:
                body = c.content.lower()
                hit = sum(1 for t in toks if t in body)
                if hit:
                    score += min(hit, W["keyword"])

            if score > 0:
                scored.append((c, score))

        scored.sort(key=lambda x: (-x[1], x[0].chunk_id))
        return scored[:max(1, top_k)]

    # ---------- 原始文件读取 ----------
    def read_raw(self, bundle_id: str, storage_key: str) -> bytes:
        base = (Path(bundle_root(bundle_id)) / "raw").resolve()
        target = (base / storage_key).resolve()
        if target != base and base not in target.parents:
            raise BadRequestException("非法文件路径")
        with open(target, "rb") as f:
            return f.read()


code_bundle_store = CodeBundleStore()
# app/skills/code/bundle/resolver.py
"""代码包解析器：bundle_id + query -> 精准召回的上下文文本。

本版改动（P1-1 + P1-3 + P3-2）
----------------------------
- P1-1：_PENDING_STATUS 补全 indexing / mapping / reducing / merging。
- P1-3：resolve 增加 top_k 参数（None 时用 config.recall_top_files），
        供 assembler 按 profile 的 recall_top_k 覆盖。
- P3-2：外层 except 统一返回 status="failed"（不再用 "error"），
        与 meta.status="failed" 语义一致。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.core.logger import logger


@dataclass
class CodeBundleResolveResult:
    type: str = "code_bundle"
    status: str = "ok"
    text: str = ""
    bundle_id: str = ""
    files: int = 0
    modules: List[str] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "type": self.type, "status": self.status, "text": self.text,
            "bundle_id": self.bundle_id, "files": self.files,
            "modules": list(self.modules),
        }
        if self.error:
            d["error"] = self.error
        return d


# P1-1：补全所有中间态
_PENDING_STATUS = {
    "uploading", "queued", "scanning",
    "indexing", "mapping", "reducing", "merging",
}
_NOT_READY_TEXT = "代码索引建立中，请稍候后重试。"
_FAILED_TEXT = "代码索引建立失败，请重新上传代码工程。"
_MISSING_TEXT = "代码包不存在或已失效，请重新上传。"

# 召回打分权重（从 code_bundle_cfg 读取，与 store.recall 共用同一来源）
# 注意：值从 code_bundle_cfg 读取，因此本文件顶部不再硬编码权重；
# 具体数值见 app/skills/code/bundle/config.py 的 recall_weights 属性。


def _chunk_to_dict(c) -> dict:
    """把切片统一成 dict：兼容 DocumentChunk 与历史 dict 形态。"""
    if isinstance(c, dict):
        return c
    d = None
    for dump in ("model_dump", "dict"):
        fn = getattr(c, dump, None)
        if callable(fn):
            try:
                d = fn()
                break
            except Exception:
                continue
    if d is None:
        d = {}
        for k in ("file", "path", "relpath", "content", "text",
                  "chunk_id", "id", "start_line", "end_line"):
            if hasattr(c, k):
                d[k] = getattr(c, k)
    d.setdefault("file", d.get("relpath") or d.get("path") or "")
    d.setdefault("content", d.get("text") or "")
    return d


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "have", "been",
    "you", "are", "def", "return", "self", "none", "true", "false", "class",
}
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_FILE_RE = re.compile(r"([\w./\\-]+\.(?:py|vue|ts|tsx|js|jsx|mjs|cjs|java|go))")


def extract_tokens(query: str):
    q = query or ""
    files = [f.replace("\\", "/").lstrip("/") for f in _FILE_RE.findall(q)]
    idents = set()
    for m in _IDENT_RE.findall(q):
        low = m.lower()
        if low in _STOPWORDS or low.isupper():
            continue
        idents.add(low)
    uniq_files = list(dict.fromkeys(files))
    return sorted(idents), uniq_files


def rank_files(query: str, symbols: List[Dict], chunks: List[Dict],
               top_k: int = 6) -> List[Dict]:
    """File 级召回：按统一权重打分返回 top-K 文件（含符号索引）。

    权重来源：code_bundle_cfg.recall_weights（与 store.recall 共用）。
    """
    from app.skills.code.bundle.config import code_bundle_cfg
    W = code_bundle_cfg.recall_weights

    idents, q_files = extract_tokens(query)
    q_files_set = set(q_files)
    scores: Dict[str, float] = {}
    by_file = {s.get("file"): s for s in symbols if s.get("file")}

    # 路径匹配
    for f in by_file:
        base = f.split("/")[-1]
        for qf in q_files_set:
            if qf == f or f.endswith(qf) or qf.endswith(base):
                scores[f] = scores.get(f, 0) + W["path"]

    # 符号匹配
    sym_rev: Dict[str, set] = {}
    for f, s in by_file.items():
        names = [x.get("name", "") for x in s.get("functions", [])]
        for c in s.get("classes", []):
            names.append(c.get("name", ""))
            names.extend(c.get("methods", []))
        for n in names:
            if n:
                sym_rev.setdefault(n.lower(), set()).add(f)
    for tok in idents:
        for f in sym_rev.get(tok, ()):
            scores[f] = scores.get(f, 0) + W["symbol"]

    # 内容关键词命中
    for c in chunks:
        f = c.get("file")
        if not f:
            continue
        low = (c.get("content") or "").lower()
        hit = sum(low.count(tok) for tok in idents)
        if hit:
            scores[f] = scores.get(f, 0) + min(hit, W["keyword"])

    # 邻接加成
    if scores:
        top_seed = [f for f, _ in sorted(scores.items(), key=lambda kv: -kv[1])[:top_k]]
        mod2file, file2mod, importers = {}, {}, {}
        for f in by_file:
            mod = f[:-3] if f.endswith(".py") else f
            mod = mod.replace("/", ".")
            mod2file[mod] = f
            file2mod[f] = mod
            for imp in by_file[f].get("imports", []):
                importers.setdefault(imp, set()).add(f)
        for f in top_seed:
            for imp in by_file.get(f, {}).get("imports", []):
                nb = mod2file.get(imp)
                if nb and nb != f:
                    scores[nb] = scores.get(nb, 0) + W["neighbor"]
            for importer in importers.get(file2mod.get(f, ""), ()):
                if importer != f:
                    scores[importer] = scores.get(importer, 0) + W["neighbor"]

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    out = []
    for f, sc in ranked[:top_k]:
        if sc <= 0:
            continue
        out.append({"file": f, "score": round(sc, 2), "index": by_file.get(f, {})})
    return out


def render_context(ranked: List[Dict], chunks: List[Dict],
                   max_tokens: int = 6000, ratio: int = 3) -> str:
    budget = max(1, max_tokens) * ratio
    chunks_by_file: Dict[str, List[Dict]] = {}
    for c in chunks:
        chunks_by_file.setdefault(c.get("file"), []).append(c)

    lines: List[str] = []
    used = 0
    for item in ranked:
        f = item["file"]
        idx = item.get("index") or {}
        seg: List[str] = []
        seg.append(f"\n===== FILE: {f}  (相关度 {item['score']}) =====")
        sig_syms: List[str] = []
        for c in idx.get("classes", []):
            methods = ",".join(c.get("methods", [])[:12])
            sig_syms.append(f"class {c['name']}(L{c.get('line','?')}){{ {methods} }}")
        for fn in idx.get("functions", []):
            args = ",".join(fn.get("args", [])[:8])
            sig_syms.append(f"def {fn['name']}({args}) (L{fn.get('line','?')})")
        if idx.get("imports"):
            seg.append("imports: " + ", ".join(idx["imports"][:20]))
        if sig_syms:
            seg.append("symbols: " + " | ".join(sig_syms[:25]))
        related = sorted(chunks_by_file.get(f, []),
                         key=lambda c: len(c.get("content") or ""), reverse=True)
        for c in related[:6]:
            code = c.get("content") or ""
            block = f"--- L{c.get('start_line','?')}-{c.get('end_line','?')} ---\n{code}"
            seg.append(block)
        seg_txt = "\n".join(seg)
        if used + len(seg_txt) > budget:
            lines.append(seg_txt[:max(0, budget - used)])
            break
        lines.append(seg_txt)
        used += len(seg_txt)
        if used >= budget:
            break
    return "\n".join(lines).strip()


def _first(d: Dict[str, Any], *keys: str, default: str = "") -> str:
    for k in keys:
        v = d.get(k)
        if v:
            return str(v)
    return default


def _render_merged_code_map(cm) -> str:
    lines: List[str] = ["=== 工程总览 ===", cm.overview or "(无)", ""]
    if cm.modules:
        lines.append("=== 模块 ===")
        for m in cm.modules:
            if isinstance(m, dict):
                name = _first(m, "name", "path", default="module")
                resp = _first(m, "responsibility", "summary", default="")
                lines.append(f"- {name}: {resp}")
        lines.append("")
    if cm.key_files:
        lines.append("=== 关键文件 ===")
        for f in cm.key_files:
            if isinstance(f, dict):
                path = _first(f, "file", "path", default="?")
                role = _first(f, "role", "purpose", default="")
                lines.append(f"- {path} [{role}]")
        lines.append("")
    return "\n".join(lines).strip()


class CodeBundleResolver:
    def resolve(self, bundle_id: str, query: str = "",
                top_k: Optional[int] = None) -> CodeBundleResolveResult:
        bundle_id = str(bundle_id or "").strip()
        if not bundle_id:
            return CodeBundleResolveResult(status="missing", bundle_id="", text=_MISSING_TEXT)
        try:
            from app.skills.code.bundle.store import code_bundle_store
            from app.skills.code.bundle.config import code_bundle_cfg

            meta = code_bundle_store.get_meta(bundle_id)
            if not meta:
                return CodeBundleResolveResult(status="missing", bundle_id=bundle_id, text=_MISSING_TEXT)
            status = (meta.status or "").lower()
            if status in _PENDING_STATUS:
                return CodeBundleResolveResult(status="not_ready", bundle_id=bundle_id, text=_NOT_READY_TEXT)
            if status == "failed":
                return CodeBundleResolveResult(status="failed", bundle_id=bundle_id, text=_FAILED_TEXT)
            if status != "ready":
                return CodeBundleResolveResult(status="not_ready", bundle_id=bundle_id, text=_NOT_READY_TEXT)

            symbols = code_bundle_store.get_symbols(bundle_id)
            symbols = [s if isinstance(s, dict) else _chunk_to_dict(s) for s in (symbols or [])]
            chunks = [_chunk_to_dict(c) for c in (code_bundle_store.get_chunks(bundle_id) or [])]

            if symbols or chunks:
                # P1-3：top_k 参数覆盖 config
                eff_top_k = top_k if top_k is not None else code_bundle_cfg.recall_top_files
                ranked = rank_files(query, symbols, chunks, top_k=eff_top_k)
                if ranked:
                    text = render_context(
                        ranked, chunks,
                        max_tokens=code_bundle_cfg.recall_max_tokens,
                        ratio=code_bundle_cfg.token_est_ratio,
                    )
                    if text:
                        modules = sorted({(r["file"].split("/")[0] if "/" in r["file"] else r["file"])
                                          for r in ranked})
                        return CodeBundleResolveResult(
                            status="ok", text=text, bundle_id=bundle_id,
                            files=len(ranked), modules=list(modules),
                        )

            cm = code_bundle_store.get_map(bundle_id)
            if not cm:
                return CodeBundleResolveResult(status="empty", bundle_id=bundle_id)
            text = _render_merged_code_map(cm)
            if not text:
                return CodeBundleResolveResult(status="empty", bundle_id=bundle_id)
            modules = [_first(m, "name", "path", default="")
                       for m in (cm.modules or []) if isinstance(m, dict)]
            return CodeBundleResolveResult(
                status="ok", text=text, bundle_id=bundle_id,
                files=int(cm.file_count or 0), modules=[m for m in modules if m],
            )
        except Exception as e:
            logger.error(f"[CodeBundleResolver] 解析失败 bundle={bundle_id}: {e}", exc_info=True)
            # P3-2：统一 failed（不再用 error）
            return CodeBundleResolveResult(status="failed", bundle_id=bundle_id, error=str(e)[:200])


code_bundle_resolver = CodeBundleResolver()
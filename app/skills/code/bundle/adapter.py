# app/skills/code/bundle/adapter.py
"""CodeAdapter：代码函数/类感知切片 + 代码 prompt + CodeMap。
--------
- D1：_split_by_token 改为按【整批序列化字符数】切批，不再累加单条 token，
  避免 JSON 数组结构字符导致超限批。
- D3a：_trim_to_budget 改为【分级裁剪 + 每步重算】，risks/unknowns 先清零，
  最后二分减文件并保底 1 个，确保产物压进 project_map_max_tokens。
- 分层：脱敏统一从 app.utils.redact 导入，不再反向依赖 skills。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List

from app.core.logger import logger
from app.infrastructure.scanning.base import DocumentAdapter, ModelExecutor
from app.infrastructure.scanning.contracts import (
    DocumentChunk, DocumentChunkSummary, DocumentMap, FileRecord,
)
from app.skills.code.bundle import prompts
from app.skills.code.bundle.config import code_bundle_cfg
from app.utils.redact import redact_text
from app.skills.code.bundle import symbol_index as _sym


_BLOCK_START_RE = re.compile(
    r"^(?:async\s+def|def|class|function|func|public|private|protected|static|fn|impl)\s",
    re.I,
)


def _extract_json(raw: str) -> Dict[str, Any]:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            raise ValueError("模型输出不是 JSON")
        return json.loads(m.group(0))


def _estimate_tokens(text: str, ratio: int = 3) -> int:
    return max(1, len(text or "") // max(1, ratio))


def _one_line(text: str, limit: int = 80) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return ""
    for sep in ("。", ". ", "；", "; "):
        i = s.find(sep)
        if 0 < i <= limit:
            return s[: i + 1].strip()
    return s[:limit].strip()


class CodeAdapter(DocumentAdapter):
    name = "code"
    priority = 100

    def supports(self, file: FileRecord) -> bool:
        return file.category == "code"

    # ---------------- 切片 ----------------
    def chunk(self, file: FileRecord, content: bytes) -> List[DocumentChunk]:
        try:
            text = content.decode("utf-8", errors="replace")
        except Exception:
            return []
        text = redact_text(text)
        lines = text.splitlines()
        if not lines:
            return []

        max_tokens = code_bundle_cfg.code_chunk_tokens
        ratio = code_bundle_cfg.token_est_ratio

        boundaries = [0]
        for i, line in enumerate(lines):
            if i == 0:
                continue
            if _BLOCK_START_RE.match(line) and not line.startswith((" ", "\t")):
                boundaries.append(i)
        boundaries.append(len(lines))

        chunks: List[DocumentChunk] = []
        for idx in range(len(boundaries) - 1):
            start, end = boundaries[idx], boundaries[idx + 1] - 1
            if end < start:
                continue
            body = "\n".join(lines[start:end + 1])
            if not body.strip():
                continue
            if _estimate_tokens(body, ratio) > max_tokens * 2:
                sub = self._split_by_window(lines, start, end, max_tokens, ratio)
                for j, (s, e) in enumerate(sub):
                    body2 = "\n".join(lines[s:e + 1])
                    chunks.append(DocumentChunk(
                        chunk_id=f"{file.relpath}:{idx}.{j}",
                        file=file.relpath, category="code", language=file.language,
                        start_line=s + 1, end_line=e + 1,
                        content=body2, token_est=_estimate_tokens(body2, ratio),
                    ))
            else:
                chunks.append(DocumentChunk(
                    chunk_id=f"{file.relpath}:{idx}",
                    file=file.relpath, category="code", language=file.language,
                    start_line=start + 1, end_line=end + 1,
                    content=body, token_est=_estimate_tokens(body, ratio),
                ))
        return chunks

    # ---------------- 静态符号索引（静态索引起步方案） ----------------
    def build_symbol_index(self, file: FileRecord, content: bytes):
        """Python/JS/TS/Vue 用 ast/正则毫秒级抽取符号骨架；失败返回 None。"""
        try:
            text = content.decode("utf-8", errors="replace")
        except Exception:
            return None
        idx = _sym.build(file.relpath, text)
        # 至少抽到符号或依赖才算有效索引，否则返回 None 让 scanner 跳过
        if idx and (idx.get("classes") or idx.get("functions") or idx.get("imports")):
            return idx
        return None

    @staticmethod
    def _split_by_window(lines, start, end, max_tokens, ratio):
        out = []
        s = start
        while s <= end:
            buf = []
            e = s
            while e <= end:
                buf.append(lines[e])
                if _estimate_tokens("\n".join(buf), ratio) >= max_tokens:
                    break
                e += 1
            out.append((s, min(e, end)))
            if e >= end:
                break
            s = e
        return out

    # ---------------- Map ----------------
    def map_model_key(self) -> str:
        return code_bundle_cfg.map_model

    def map_max_tokens(self) -> int:
        return code_bundle_cfg.map_max_tokens

    def map_system_prompt(self) -> str:
        return prompts.CODE_MAP_SYSTEM

    def map_user_payload(self, chunk: DocumentChunk) -> str:
        return (
            f"chunk_id={chunk.chunk_id}\nfile={chunk.file}\n"
            f"language={chunk.language}\nlines={chunk.start_line}-{chunk.end_line}\n"
            f"```{chunk.language}\n{chunk.content}\n```"
        )

    def parse_map_output(self, raw: str, chunk: DocumentChunk) -> DocumentChunkSummary:
        data = _extract_json(raw)
        data["chunk_id"] = chunk.chunk_id
        data["file"] = chunk.file
        data.setdefault("language", chunk.language)
        return DocumentChunkSummary(
            chunk_id=chunk.chunk_id, file=chunk.file,
            adapter=self.name, payload=data,
        )

    # ---------------- Reduce ----------------
    def reduce_model_key(self) -> str:
        return code_bundle_cfg.reduce_model

    def reduce_max_tokens(self) -> int:
        return code_bundle_cfg.reduce_max_tokens

    def reduce_system_prompt(self) -> str:
        return prompts.CODE_REDUCE_SYSTEM

    def reduce_file_system_prompt(self) -> str:
        return prompts.CODE_FILE_REDUCE_SYSTEM

    def reduce(self, bundle_id: str, summaries: List[DocumentChunkSummary],
               executor: ModelExecutor) -> DocumentMap:
        by_file: Dict[str, List[DocumentChunkSummary]] = {}
        for s in summaries:
            by_file.setdefault(s.file, []).append(s)

        file_maps: List[Dict[str, Any]] = []
        for file, items in by_file.items():
            file_maps.append(self._reduce_single_file(file, items, executor))

        global_result = self._reduce_global(file_maps, executor)
        global_result = self._trim_to_budget(global_result, file_maps)

        return DocumentMap(
            bundle_id=bundle_id, adapter=self.name,
            generated_at=int(time.time()),
            file_count=len(by_file), chunk_count=len(summaries),
            overview=str(global_result.get("overview") or ""),
            payload={k: v for k, v in global_result.items() if k != "overview"},
            citations=global_result.get("citations") or [],
        )

    # ---------- 分批工具（D1 修复） ----------
    def _input_cap(self) -> int:
        return int(code_bundle_cfg.reduce_input_max_tokens)

    @staticmethod
    def _split_by_token(payloads: List[dict], cap_tokens: int,
                        ratio: int) -> List[List[dict]]:
        """按【整批序列化字符数】切批，保证每批喂模型不超 cap。

        不能累加单条 token：n 条 JSON 数组的 '[', ']', ', ' 结构字符
        会让整批字符数大于单条之和，累加法会切出超限批。
        这里维护 cur_chars = 2(括号) + sum(p_chars) + 2*(n-1)(逗号空格)，
        与 json.dumps(batch) 的字符数严格一致。
        """
        if not payloads:
            return [[]]
        ratio = max(1, int(ratio))
        cap_chars = max(1, int(cap_tokens)) * ratio

        batches: List[List[dict]] = []
        cur: List[dict] = []
        cur_chars = 2  # '[' + ']'
        for p in payloads:
            p_chars = len(json.dumps(p, ensure_ascii=False))
            add = p_chars + (2 if cur else 0)  # 前置 ', '
            if cur and cur_chars + add > cap_chars:
                batches.append(cur)
                cur = [p]
                cur_chars = 2 + p_chars
            else:
                cur.append(p)
                cur_chars += add
        if cur:
            batches.append(cur)
        return batches or [[]]

    def _reduce_batch(self, batch: List[dict], executor: ModelExecutor,
                      system_prompt: str) -> Dict[str, Any]:
        raw = executor.complete(
            self.reduce_model_key(),
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": json.dumps(batch, ensure_ascii=False)}],
            max_tokens=self.reduce_max_tokens(),
        )
        return _extract_json(raw)

    def _reduce_maps_in_batches(self, payloads: List[dict], executor: ModelExecutor,
                                system_prompt: str) -> List[Dict[str, Any]]:
        cap = self._input_cap()
        ratio = code_bundle_cfg.token_est_ratio
        out: List[Dict[str, Any]] = []
        for batch in self._split_by_token(payloads, cap, ratio):
            if not batch:
                continue
            try:
                out.append(self._reduce_batch(batch, executor, system_prompt))
            except Exception as e:
                logger.warning(f"[CodeAdapter] 批次归并失败（跳过该批）: {e}")
        return out

    def _reduce_single_file(self, file: str,
                            items: List[DocumentChunkSummary],
                            executor: ModelExecutor) -> Dict[str, Any]:
        prompt = self.reduce_file_system_prompt()
        payloads = [i.payload for i in items]

        maps = self._reduce_maps_in_batches(payloads, executor, prompt)
        if not maps:
            return {"file": file, "overview": "UNKNOWN", "symbols": [],
                    "responsibility": "", "citations": [file]}

        guard = 0
        while len(maps) > 1 and guard < 8:
            maps = self._reduce_maps_in_batches(maps, executor, prompt) or maps[:1]
            guard += 1

        fm = maps[0] if maps else {"overview": "UNKNOWN"}
        fm["file"] = file
        return self._normalize_file_map(fm)

    def _reduce_global(self, file_maps: List[Dict[str, Any]],
                       executor: ModelExecutor) -> Dict[str, Any]:
        if not file_maps:
            return {"overview": "", "modules": [], "key_files": [],
                    "dependencies": [], "risks": [], "unknowns": [], "citations": []}

        compact = [self._compact_file_map(fm) for fm in file_maps]
        prompt = self.reduce_system_prompt()

        partial = self._reduce_maps_in_batches(compact, executor, prompt)
        if not partial:
            return {"overview": "", "modules": [], "key_files": [],
                    "dependencies": [], "risks": [], "unknowns": [], "citations": []}

        guard = 0
        while len(partial) > 1 and guard < 6:
            partial = self._reduce_maps_in_batches(partial, executor, prompt) or partial[:1]
            guard += 1
        return partial[0]

    # ---------- 规整 ----------
    def _normalize_file_map(self, fm: Dict[str, Any]) -> Dict[str, Any]:
        syms = fm.get("symbols") or fm.get("public_api") or []
        if not isinstance(syms, list):
            syms = [str(syms)]
        return {
            "file": str(fm.get("file") or fm.get("name") or ""),
            "responsibility": _one_line(fm.get("responsibility") or fm.get("overview") or ""),
            "symbols": [str(s) for s in syms][:30],
            "imports": [str(s) for s in (fm.get("imports") or [])][:30],
            "risks": [str(s) for s in (fm.get("risks") or [])][:10],
            "citations": [str(c) for c in (fm.get("citations") or [fm.get("file")])][:20],
        }

    @staticmethod
    def _compact_file_map(fm: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "file": fm.get("file") or "",
            "responsibility": fm.get("responsibility") or "",
            "symbols": (fm.get("symbols") or [])[:15],
        }

    @staticmethod
    def _projection_tokens(overview: str, modules: List[dict], key_files: List[dict],
                           dependencies: List[dict], risks: List[str],
                           unknowns: List[str], ratio: int) -> int:
        parts = [overview or ""]
        for m in modules:
            parts.append(f"{m.get('name','')} {m.get('responsibility','')} "
                         f"{','.join(map(str, m.get('files') or []))}")
        for f in key_files:
            parts.append(f"{f.get('file','')} {f.get('role','')} "
                         f"{','.join(map(str, f.get('symbols') or []))}")
        for d in dependencies:
            if isinstance(d, dict):
                parts.append(f"{d.get('from','')}->{d.get('to','')}{d.get('type','')}")
            else:
                parts.append(str(d))
        parts.extend(risks)
        parts.extend(unknowns)
        return _estimate_tokens("\n".join(parts), ratio)

    # ---------- 反向裁剪（D3a 修复） ----------
    def _trim_to_budget(self, result: Dict[str, Any],
                        file_maps: List[Dict[str, Any]]) -> Dict[str, Any]:
        """分级裁剪 + 每步重算；risks/unknowns 先清零，二分减文件并保底 1 个。"""
        ratio = code_bundle_cfg.token_est_ratio
        budget = int(code_bundle_cfg.project_map_max_tokens)

        overview = str(result.get("overview") or "")
        modules = result.get("modules") or []
        key_files = result.get("key_files") or []
        dependencies = result.get("dependencies") or []
        risks = [str(x) for x in (result.get("risks") or [])]
        unknowns = [str(x) for x in (result.get("unknowns") or [])]
        citations = result.get("citations") or []

        norm_modules: List[dict] = []
        for m in modules:
            if not isinstance(m, dict):
                continue
            norm_modules.append({
                "name": m.get("name") or m.get("path") or "module",
                "responsibility": _one_line(m.get("responsibility") or m.get("summary") or ""),
                "files": [str(f) for f in (m.get("files") or [])][:40],
            })

        norm_files: List[dict] = []
        for f in key_files:
            if not isinstance(f, dict):
                continue
            entry = {
                "file": f.get("file") or f.get("path") or "",
                "role": _one_line(f.get("role") or f.get("purpose") or ""),
            }
            syms = f.get("symbols") or f.get("public_api") or []
            if isinstance(syms, list) and syms:
                entry["symbols"] = [str(s) for s in syms][:15]
            if entry["file"]:
                norm_files.append(entry)

        def _tok() -> int:
            return self._projection_tokens(
                overview, norm_modules, norm_files,
                dependencies, risks, unknowns, ratio,
            )

        def _tok_files(files: List[dict]) -> int:
            return self._projection_tokens(
                overview, norm_modules, files,
                dependencies, risks, unknowns, ratio,
            )

        # 1) 依赖明细先删
        if _tok() > budget:
            dependencies = dependencies[:30]
        if _tok() > budget:
            dependencies = []
        # 2) 压缩 modules
        if _tok() > budget:
            norm_modules = [{**m, "files": m["files"][:6]} for m in norm_modules]
        if _tok() > budget:
            norm_modules = [{**m, "responsibility": _one_line(m["responsibility"], 40)}
                            for m in norm_modules]
        # 3) risks / unknowns 减半 -> 清零（关键：上一版这两项留 10 条就超预算）
        if _tok() > budget:
            risks = risks[:5]
            unknowns = unknowns[:5]
        if _tok() > budget:
            risks = []
            unknowns = []
        # 4) overview 截断
        if _tok() > budget:
            overview = overview[:200]
        # 5) 去 symbols（仍保文件路径 + 职责）
        if _tok() > budget:
            norm_files = [{k: v for k, v in f.items() if k != "symbols"}
                          for f in norm_files]
        # 6) 二分减文件，保底 1 个
        if norm_files and _tok() > budget:
            lo, hi, keep = 1, len(norm_files), 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if _tok_files(norm_files[:mid]) <= budget:
                    keep = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            norm_files = norm_files[:max(1, keep)]
        # 7) 极端兜底：overview 清空、modules 清空（仍保 1 个文件）
        if _tok() > budget:
            overview = ""
        if _tok() > budget:
            norm_modules = []

        return {
            "overview": overview,
            "modules": norm_modules,
            "key_files": norm_files,
            "dependencies": dependencies,
            "risks": risks,
            "unknowns": unknowns,
            "citations": citations,
        }


code_adapter = CodeAdapter()
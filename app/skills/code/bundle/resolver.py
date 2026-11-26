# app/skills/code/bundle/resolver.py
"""代码包解析器：bundle_id -> 代码地图文本。

本版重写（对齐真实 store / 新增 failed / not_ready 态）
------------------------------------------------------
旧实现调的是 code_bundle_store.load_manifest / build_map_text —— 这两个方法在
真实 store 里【根本不存在】，store 只有 get_meta / get_map 等，返回的是 pydantic
对象（BundleMeta / MergedCodeMap），不是 dict。旧实现必然抛异常进 except->error。

本版按真实接口重写，并把 BundleMeta.status 的 5 态完整分流：
    get_meta -> None              => missing    （附件失效，提示重传）
    uploading / queued / scanning => not_ready  （索引建立中，前端应禁用提交）
    failed                        => failed     （扫描失败，前端应停止轮询并报错）
    ready                         => ok + 地图文本
attachment_resolver 依赖 status == "ok" 且 text 非空才把地图注入上下文。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.core.logger import logger


@dataclass
class CodeBundleResolveResult:
    type: str = "code_bundle"
    # status 全集：ok | missing | empty | not_ready | failed | error
    status: str = "ok"
    text: str = ""
    bundle_id: str = ""
    files: int = 0
    modules: List[str] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "type": self.type,
            "status": self.status,
            "text": self.text,
            "bundle_id": self.bundle_id,
            "files": self.files,
            "modules": list(self.modules),
        }
        if self.error:
            d["error"] = self.error
        return d


# 未就绪态：BundleMeta.status 处于这些值时，索引还没好，但【不是失败】
_PENDING_STATUS = {"uploading", "queued", "scanning"}

_NOT_READY_TEXT = "代码索引建立中，请稍候后重试。"
_FAILED_TEXT = "代码索引建立失败，请重新上传代码工程。"
_MISSING_TEXT = "代码包不存在或已失效，请重新上传。"


def _first(d: Dict[str, Any], *keys: str, default: str = "") -> str:
    """从 dict 里按优先级取第一个非空字符串值（modules/key_files 内部键不固定）。"""
    for k in keys:
        v = d.get(k)
        if v:
            return str(v)
    return default


def _render_merged_code_map(cm) -> str:
    """把 MergedCodeMap（pydantic 对象）渲染成喂模型的工程地图文本。

    顶层强类型字段直接用属性访问（overview/file_count/...），
    modules/key_files/dependencies 内部键 pydantic 不约束，保留容错取法。
    """
    lines: List[str] = []
    lines.append("=== 工程总览 ===")
    lines.append(cm.overview or "(无)")
    lines.append("")

    if cm.modules:
        lines.append("=== 模块 ===")
        for m in cm.modules:
            if not isinstance(m, dict):
                continue
            name = _first(m, "name", "path", default="module")
            resp = _first(m, "responsibility", "summary", "desc", default="")
            files = m.get("files") or m.get("file_count") or ""
            files_txt = (", ".join(map(str, files)) if isinstance(files, list)
                         else str(files)) if files else ""
            tail = f" ({files_txt})" if files_txt else ""
            lines.append(f"- {name}: {resp}{tail}")
        lines.append("")

    if cm.key_files:
        lines.append("=== 关键文件 ===")
        for f in cm.key_files:
            if not isinstance(f, dict):
                continue
            path = _first(f, "file", "path", default="?")
            role = _first(f, "role", "purpose", default="")
            syms = f.get("symbols") or f.get("public_api") or []
            syms_txt = ", ".join(map(str, syms)) if isinstance(syms, list) else str(syms)
            sym_part = f" symbols: {syms_txt}" if syms_txt else ""
            lines.append(f"- {path} [{role}]{sym_part}")
        lines.append("")

    if cm.dependencies:
        lines.append("=== 依赖关系 ===")
        for d in cm.dependencies[:50]:   # 截断防膨胀（reduce 已压预算，这里仅保险丝）
            if isinstance(d, dict):
                src = _first(d, "from", "source", default="?")
                dst = _first(d, "to", "target", default="?")
                typ = _first(d, "type", default="")
                typ_part = f" [{typ}]" if typ else ""
                lines.append(f"- {src} -> {dst}{typ_part}")
            else:
                lines.append(f"- {d}")
        lines.append("")

    if cm.risks:
        lines.append("=== 已识别风险 ===")
        for r in cm.risks:
            lines.append(f"- {r}")
        lines.append("")

    if cm.unknowns:
        lines.append("=== 未确认项 ===")
        for u in cm.unknowns[:20]:
            lines.append(f"- {u}")
        lines.append("")

    lines.append(f"[统计] file_count={cm.file_count} chunk_count={cm.chunk_count}")
    return "\n".join(lines).strip()


class CodeBundleResolver:
    """解析代码包：读 store 的真实 get_meta/get_map，按 status 分流。"""

    def resolve(self, bundle_id: str, query: str = "") -> CodeBundleResolveResult:
        bundle_id = str(bundle_id or "").strip()
        if not bundle_id:
            return CodeBundleResolveResult(status="missing", bundle_id="",
                                           text=_MISSING_TEXT)

        try:
            from app.skills.code.bundle.store import code_bundle_store

            meta = code_bundle_store.get_meta(bundle_id)
            if not meta:
                logger.warning(f"[CodeBundleResolver] bundle 不存在: {bundle_id}")
                return CodeBundleResolveResult(status="missing", bundle_id=bundle_id,
                                               text=_MISSING_TEXT)

            status = (meta.status or "").lower()
            if status in _PENDING_STATUS:
                logger.info(f"[CodeBundleResolver] 索引未就绪 bundle={bundle_id} status={status}")
                return CodeBundleResolveResult(status="not_ready", bundle_id=bundle_id,
                                               text=_NOT_READY_TEXT)
            if status == "failed":
                logger.warning(f"[CodeBundleResolver] 索引建立失败 bundle={bundle_id}")
                return CodeBundleResolveResult(status="failed", bundle_id=bundle_id,
                                               text=_FAILED_TEXT)
            # 非 ready 的其它未知态也按未就绪兜底，避免把脏状态喂模型
            if status != "ready":
                return CodeBundleResolveResult(status="not_ready", bundle_id=bundle_id,
                                               text=_NOT_READY_TEXT)

            cm = code_bundle_store.get_map(bundle_id)
            if not cm:
                logger.warning(f"[CodeBundleResolver] map 为空 bundle={bundle_id}")
                return CodeBundleResolveResult(status="empty", bundle_id=bundle_id)

            text = _render_merged_code_map(cm)
            if not text:
                return CodeBundleResolveResult(status="empty", bundle_id=bundle_id)

            modules = [_first(m, "name", "path", default="")
                       for m in (cm.modules or []) if isinstance(m, dict)]
            modules = [m for m in modules if m]
            return CodeBundleResolveResult(
                status="ok", text=text, bundle_id=bundle_id,
                files=int(cm.file_count or 0), modules=modules,
            )
        except Exception as e:
            logger.error(f"[CodeBundleResolver] 解析失败 bundle={bundle_id}: {e}", exc_info=True)
            return CodeBundleResolveResult(
                status="error", bundle_id=bundle_id, error=str(e)[:200])


code_bundle_resolver = CodeBundleResolver()

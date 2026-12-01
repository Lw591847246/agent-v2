# app/context/attachment_resolver.py
"""附件解析：file_id / base64 / code_bundle 三种来源 -> Attachment 列表。

本版改动（P0-3 收尾 + P1-1 补全）
-------------------------------
- ready 态的 code_status 统一用 "ok"（表示索引就绪），code_text 留空由 assembler 注入。
  修复了上一版 ready 态返回 code_status="ready" 导致 _consume_code_bundle 走 notice
  分支的潜在 bug。
- _PENDING_STATUS 补全 indexing / mapping / reducing / merging。
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.core.logger import logger
from app.models.attachment import Attachment
from app.utils.signed_url import thumb_url as signed_thumb_url


_PENDING_STATUS = {
    "uploading", "queued", "scanning",
    "indexing", "mapping", "reducing", "merging",
}


class AttachmentResolver:
    def resolve_many(self, refs: List[dict], query: str = "") -> List[Attachment]:
        from app.utils.file_registry import file_registry

        result: List[Attachment] = []
        for r in refs or []:
            r = r or {}

            if (r.get("type") or "") == "code_bundle":
                result.append(self._resolve_code_bundle_attachment(r))
                continue

            fid = r.get("file_id", "")
            b64 = r.get("base64", "")

            if fid:
                meta = file_registry.get(fid)
                if not meta:
                    logger.warning(f"[AttachResolver] file_id not found: {fid}")
                    continue
                result.append(Attachment(
                    file_id=fid,
                    type=meta.get("type", ""),
                    name=meta.get("name", ""),
                    path=meta.get("path", ""),
                    base64="",
                    thumb_url=(
                        signed_thumb_url(fid) if meta.get("thumb_path") else ""
                    ),
                    size=meta.get("size", 0),
                    duration=meta.get("duration") or 0.0,
                ))
                continue

            if b64:
                name = r.get("name", "")
                result.append(Attachment(
                    file_id="",
                    type=r.get("type") or self._guess_type(name),
                    name=name,
                    path="",
                    base64=b64,
                ))
                continue

        return result

    def _resolve_code_bundle_attachment(self, ref: Dict[str, Any]) -> Attachment:
        bundle_id = str(ref.get("file_id") or "").strip()
        if not bundle_id:
            return Attachment(
                type="code_bundle", name=ref.get("name", ""),
                code_status="missing",
                code_text="代码包不存在或已失效，请重新上传。",
            )
        try:
            from app.skills.code.bundle.store import code_bundle_store
            meta = code_bundle_store.get_meta(bundle_id)
        except Exception as e:
            logger.error(f"[AttachResolver] 读 meta 失败 bundle={bundle_id}: {e}")
            return Attachment(
                file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
                code_status="failed",
                code_text="代码索引读取失败，请稍后重试。",
            )
        if not meta:
            return Attachment(
                file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
                code_status="missing",
                code_text="代码包不存在或已失效，请重新上传。",
            )
        status = (meta.status or "").lower()
        if status in _PENDING_STATUS:
            return Attachment(
                file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
                code_status="not_ready",
                code_text="代码索引建立中，请稍候再试。",
            )
        if status == "failed":
            return Attachment(
                file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
                code_status="failed",
                code_text="代码索引建立失败，请重新上传代码工程。",
            )
        if status != "ready":
            return Attachment(
                file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
                code_status="not_ready",
                code_text="代码索引尚未就绪，请稍候再试。",
            )
        # P0-3 收尾：ready 态用 code_status="ok"（索引就绪），code_text 留空由 assembler 注入
        return Attachment(
            file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
            code_status="ok", code_text="",
        )

    @staticmethod
    def _guess_type(name: str) -> str:
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in {"jpg", "jpeg", "png", "webp", "bmp", "gif"}:
            return "image"
        if ext in {"mp4", "mov", "avi", "mkv", "webm"}:
            return "video"
        if ext in {"mp3", "wav", "m4a", "aac", "ogg", "flac"}:
            return "audio"
        return "doc"


attachment_resolver = AttachmentResolver()
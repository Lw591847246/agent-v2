# app/context/attachment_resolver.py
"""附件解析：file_id / base64 / code_bundle 三种来源 -> Attachment 列表。

本版改动（接入 code_bundle 单路）
--------------------------------
- resolve_many 新增 query 参数：由 context_provider 把本轮用户文本传进来，
  供 code_bundle resolver 做相关性裁剪。
- 循环【最前面】增加 type=="code_bundle" 前置分支：bundle 不在 file_registry 里，
  旧逻辑会对它的 file_id 走 file_registry.get 取不到而 continue 丢弃；这里直接调
  code_bundle_resolver.resolve，把渲染出的地图文本装进统一的 Attachment.code_text，
  状态装进 Attachment.code_status，返回类型仍是 List[Attachment]（类型不破）。
- 删除孤儿方法 _resolve_code_bundle（逻辑并入本循环），它返回 dict、与返回
  List[Attachment] 的 resolve_many 不兼容，且从未被调用。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.core.logger import logger
from app.models.attachment import Attachment
from app.utils.signed_url import thumb_url as signed_thumb_url


class AttachmentResolver:
    def resolve_many(self, refs: List[dict], query: str = "") -> List[Attachment]:
        """
        refs 每条支持：
          1) {"file_id": "xxx", "type": "image"}
          2) {"base64": "xxx", "name": "a.png", "type": "image"}
          3) {"file_id": "<bundle_id>", "type": "code_bundle"}   # 代码包，走 bundle resolver
        """
        from app.utils.file_registry import file_registry

        result: List[Attachment] = []
        for r in refs or []:
            r = r or {}

            # ---- code_bundle 前置分支：代码工程包 ----
            if (r.get("type") or "") == "code_bundle":
                result.append(self._resolve_code_bundle_attachment(r, query=query))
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

    # ---------------- code_bundle 解析（返回统一 Attachment） ----------------
    def _resolve_code_bundle_attachment(
            self, ref: Dict[str, Any], query: str = "") -> Attachment:
        from app.skills.code.bundle.resolver import code_bundle_resolver

        bundle_id = str(ref.get("file_id") or "").strip()
        if not bundle_id:
            return Attachment(
                file_id="", type="code_bundle", name=ref.get("name", ""),
                code_status="missing",
                code_text="代码包不存在或已失效，请重新上传。",
            )
        try:
            res = code_bundle_resolver.resolve(bundle_id, query=query or "")
        except Exception as e:
            logger.error(f"[AttachResolver] code_bundle 解析异常 bundle={bundle_id}: {e}")
            return Attachment(
                file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
                code_status="failed",
                code_text="代码索引建立失败，请重新上传代码工程。",
            )
        # error 态没有可读 text，统一兜底为失败文案
        text = res.text or ("代码索引建立失败，请重新上传代码工程。"
                            if res.status == "error" else "")
        logger.info(
            f"[AttachResolver] code_bundle bundle={bundle_id[:16]} status={res.status} "
            f"map_chars={len(res.text)} files={res.files}"
        )
        return Attachment(
            file_id=bundle_id, type="code_bundle", name=ref.get("name", ""),
            size=res.files,
            code_text=text,
            code_status=res.status,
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

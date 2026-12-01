# app/application/file_upload_service.py
"""文件上传服务：通用类型（image / video / doc / audio）+ 代码 bundle。

本版改动
--------
- 脱敏统一从 app.utils.redact 导入（与 scanning/adapter 共用同一实现），
  消除 skills/infrastructure 反向依赖，也修复 A.0 冒烟找不到真实模块的问题。
- save_bundle_files 在写盘前对可文本解码的内容调用 redact_bytes，
  盘上内容、参与扫描的内容、sha256/size 全部基于脱敏后字节。
- final=True 定稿时，绑定 session_id -> bundle_id（写 Redis），
  使后续 chat 请求无需前端再传 bundle_id，后端按会话自查即可自动召回代码。
"""
from __future__ import annotations

import os
import re
import time
import uuid
from typing import Optional

from fastapi import HTTPException

from app.config.loader import config
from app.core.logger import logger
from app.utils.file_magic import check_magic, sniff_magic
from app.utils.file_registry import file_registry
from app.utils.redact import redact_bytes as _redact_code_text
from app.utils.safe_path import data_root, ensure_under

UPLOAD_ROOT = data_root("uploads")
THUMB_ROOT = data_root("uploads_thumbs")

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "bmp", "gif"}
VIDEO_EXTS = {"mp4", "mov", "avi", "mkv", "webm"}
AUDIO_EXTS = {"mp3", "wav", "m4a", "aac", "ogg", "flac"}
DOC_EXTS = {
    "pdf", "doc", "docx", "xls", "xlsx",
    "ppt", "pptx", "txt", "md", "csv", "json",
}

_SUPPORTED_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | DOC_EXTS

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _cfg_int(key: str, default: int) -> int:
    try:
        v = config.get(key, default)
        return int(v) if v not in (None, "") else default
    except Exception:
        return default


MAX_SIZE_MB = _cfg_int("upload.max_size_mb", _cfg_int("file.max_file_size_mb", 20))
MAX_TOTAL_MB = _cfg_int("upload.max_total_mb", 100)
MAX_FILE_BYTES = MAX_SIZE_MB * 1024 * 1024
MAX_TOTAL_BYTES = MAX_TOTAL_MB * 1024 * 1024

_raw_exts = config.get("upload.allowed_extensions") or []
ALLOWED_EXTS = {
    str(x).lower().lstrip(".")
    for x in _raw_exts
    if str(x).strip()
} or set(_SUPPORTED_EXTS)

MAGIC_CHECK = bool(config.get("upload.magic_check", True))


def _ext_of(filename: str) -> str:
    name = (filename or "").strip()
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _detect_kind(filename: str) -> str:
    ext = _ext_of(filename)
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in DOC_EXTS:
        return "doc"
    return ""


def _safe_session_dir(session_id: str) -> str:
    v = (session_id or "").strip()
    if not v:
        return "default"
    if not _SESSION_RE.match(v):
        logger.warning("[FileUpload] 非法 session_id 被拒绝: %r" % (session_id,))
        raise HTTPException(status_code=400, detail="invalid session_id")
    return v


def _safe_user_dir(user_id) -> str:
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="invalid user_id")
    if uid <= 0:
        raise HTTPException(status_code=400, detail="invalid user_id")
    return str(uid)


def validate_upload(content: bytes, filename: str) -> str:
    if not content:
        raise HTTPException(status_code=400, detail="empty file")
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="文件过大：%.1fMB > %dMB" % (len(content) / 1024 / 1024, MAX_SIZE_MB),
        )
    ext = _ext_of(filename)
    if not ext:
        raise HTTPException(status_code=400, detail="文件名缺少扩展名")
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的文件类型: %s" % ext)
    if MAGIC_CHECK and not check_magic(content, ext):
        sniffed = sniff_magic(content) or "unknown"
        logger.warning("[FileUpload] 魔数校验失败 name=%r ext=%s sniffed=%s size=%d"
                       % (filename, ext, sniffed, len(content)))
        raise HTTPException(status_code=400,
                            detail="文件内容与扩展名不匹配（检测为 %s）" % sniffed)
    return ext


def _video_duration(path: str) -> Optional[float]:
    try:
        import cv2
        cap = cv2.VideoCapture(path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        cap.release()
        if fps > 0 and frames > 0:
            return round(frames / fps, 2)
    except Exception as e:
        logger.warning("[FileUpload] duration failed: %s" % e)
    return None


def _video_thumb(path: str, thumb_path: str) -> bool:
    try:
        import cv2
        cap = cv2.VideoCapture(path)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            return False
        cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            return False
        h, w = frame.shape[:2]
        if max(h, w) > 400:
            scale = 400 / max(h, w)
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)))
        os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
        cv2.imwrite(thumb_path, frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
        return True
    except Exception as e:
        logger.warning("[FileUpload] video thumb failed: %s" % e)
        return False


def _image_thumb(path: str, thumb_path: str) -> bool:
    try:
        from PIL import Image
        img = Image.open(path)
        if img.mode in ("RGBA", "P", "LA"):
            img = img.convert("RGB")
        img.thumbnail((300, 300))
        os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
        img.save(thumb_path, format="JPEG", quality=70, optimize=True)
        return True
    except Exception as e:
        logger.warning("[FileUpload] image thumb failed: %s" % e)
        return False


class FileUploadService:

    def save_asset(self, content: bytes, filename: str,
                   user_id, session_id: str) -> dict:
        ext = validate_upload(content, filename)
        kind = _detect_kind(filename)
        if not kind:
            raise HTTPException(status_code=400, detail="不支持的文件类型: %s" % filename)
        prefix = {"image": "img_", "video": "vid_", "audio": "aud_", "doc": "doc_"}[kind]
        file_id = prefix + uuid.uuid4().hex
        user_dir_name = _safe_user_dir(user_id)
        session_dir_name = _safe_session_dir(session_id)
        user_dir = ensure_under(UPLOAD_ROOT, os.path.join(UPLOAD_ROOT, user_dir_name, session_dir_name))
        os.makedirs(user_dir, exist_ok=True)
        save_path = ensure_under(UPLOAD_ROOT, os.path.join(user_dir, "%s.%s" % (file_id, ext)))
        with open(save_path, "wb") as f:
            f.write(content)
        thumb_dir = ensure_under(THUMB_ROOT, os.path.join(THUMB_ROOT, user_dir_name, session_dir_name))
        thumb_path = ensure_under(THUMB_ROOT, os.path.join(thumb_dir, "%s.jpg" % file_id))
        duration = None
        thumb_ok = False
        if kind == "video":
            duration = _video_duration(save_path)
            thumb_ok = _video_thumb(save_path, thumb_path)
        elif kind == "image":
            thumb_ok = _image_thumb(save_path, thumb_path)
        meta = {
            "file_id": file_id, "type": kind, "name": filename,
            "size": len(content), "path": save_path,
            "thumb_path": thumb_path if thumb_ok else None,
            "duration": duration, "user_id": int(user_dir_name),
            "session_id": session_id if session_dir_name != "default" else "",
            "created_at": time.time(),
        }
        file_registry.save(file_id, meta)
        logger.info("[FileUpload] saved %s kind=%s ext=%s size=%d"
                    % (file_id, kind, ext, len(content)))
        return meta

    def get_meta(self, file_id: str) -> Optional[dict]:
        return file_registry.get(file_id)

    def get_thumb_bytes(self, file_id: str) -> Optional[bytes]:
        meta = file_registry.get(file_id)
        if not meta:
            return None
        thumb = meta.get("thumb_path")
        if not thumb or not os.path.isfile(thumb):
            return None
        try:
            ensure_under(THUMB_ROOT, thumb)
        except Exception:
            logger.warning("[FileUpload] 缩略图路径越界，拒绝读取: %s" % thumb)
            return None
        with open(thumb, "rb") as f:
            return f.read()

    def delete_asset(self, file_id: str) -> None:
        meta = file_registry.get(file_id)
        if meta:
            for p in (meta.get("path"), meta.get("thumb_path")):
                try:
                    if p and os.path.isfile(p):
                        os.remove(p)
                except Exception as e:
                    logger.warning("[FileUpload] delete failed %s: %s" % (p, e))
        file_registry.delete(file_id)

    def save_bundle_files(self, bundle_id: str, session_id: str, user_id: int,
                          batch_id: str, files: list, final: bool) -> dict:
        """分批上传代码目录；final=true 时绑定会话并触发后台扫描。"""
        import hashlib

        from app.skills.code.bundle.contracts import BundleFile, BundleMeta
        from app.skills.code.bundle.store import bundle_root, code_bundle_store
        from app.skills.code.bundle.validation import classify, normalize_relpath

        if not bundle_id:
            bundle_id = uuid.uuid4().hex[:32]

        meta = code_bundle_store.get_meta(bundle_id)
        if not meta:
            meta = BundleMeta(
                bundle_id=bundle_id, session_id=session_id, user_id=user_id,
                status="uploading", created_at=int(time.time()),
            )
        if meta.user_id and int(meta.user_id) != int(user_id):
            raise PermissionError("bundle 不属于当前用户")

        existing_files = {f.relpath: f for f in code_bundle_store.get_files(bundle_id)}
        cats = dict(meta.categories or {})
        skipped = dict(meta.skipped or {})

        for relpath, content in files:
            try:
                rel = normalize_relpath(relpath)
            except Exception:
                continue
            category, language, skip = classify(rel, content)
            if skip:
                skipped[skip] = int(skipped.get(skip, 0)) + 1
                continue

            masked = _redact_code_text(content)
            sha = hashlib.sha256(masked).hexdigest()
            storage_key = rel
            target = os.path.join(bundle_root(bundle_id), "raw", storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(masked)
            existing_files[rel] = BundleFile(
                relpath=rel, category=category, language=language,
                size=len(masked), sha256=sha, storage_key=storage_key,
            )
            cats[category] = int(cats.get(category, 0)) + 1

        files_list = list(existing_files.values())
        code_bundle_store.set_files(bundle_id, files_list)
        meta.file_count = len(files_list)
        meta.total_bytes = sum(f.size for f in files_list)
        meta.categories = cats
        meta.skipped = skipped
        meta.last_batch_id = batch_id
        meta.updated_at = int(time.time())
        if final:
            meta.status = "queued"
        code_bundle_store.set_meta(meta)

        if final:
            # 关键：绑定 session -> bundle，使 chat 端可凭会话自动召回，无需前端再传 bundle_id
            if session_id:
                try:
                    code_bundle_store.set_session_bundle(session_id, bundle_id)
                    logger.info("[FileUpload] 已绑定 session=%s -> bundle=%s"
                                % (session_id[:8] if session_id else "-", bundle_id[:8]))
                except Exception as e:
                    logger.warning("[FileUpload] 绑定 session->bundle 失败（忽略）: %s" % e)
            from app.skills.code.bundle.dispatcher import get_code_bundle_dispatcher
            get_code_bundle_dispatcher().dispatch(bundle_id)

        return {
            "bundle_id": bundle_id, "file_count": meta.file_count,
            "total_bytes": meta.total_bytes, "categories": meta.categories,
            "skipped": meta.skipped, "status": meta.status,
        }

    def get_bundle_meta(self, bundle_id: str) -> dict:
        from app.skills.code.bundle.store import code_bundle_store
        meta = code_bundle_store.get_meta(bundle_id)
        progress = code_bundle_store.get_progress(bundle_id)
        return {
            "meta": meta.model_dump() if meta else None,
            "progress": progress.model_dump() if progress else None,
        }


file_upload_service = FileUploadService()

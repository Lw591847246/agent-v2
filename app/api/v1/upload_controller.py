# app/api/v1/upload_controller.py
"""通用文件上传接口。

鉴权分工
--------
- `router`        : /asset  需登录（router.py 的 protected 组）
- `thumb_router`  : /thumb  公开无状态路由，端点内强校验：
      1) 带 exp/sig 且签名有效 -> 放行（浏览器 <img src> 走这条）
      2) 带 Authorization     -> 校验 file_registry 里的 user_id 与登录用户一致
      3) 都没有               -> 404
  （file_id 本身也已提升到 128 bit 随机）

本版加固
--------
- **分段读取 + 上限**：不再 `await file.read()` 一口气读进内存，
  改为 1MB 分块累积，超过 `upload.max_size_mb` 立即 413 —— 防内存打爆；
- 真正的类型/魔数校验在 `file_upload_service.validate_upload()`，这里只做入口闸。
"""
from fastapi.responses import Response

from app.api.deps import (
    CurrentUser, OptionalUser, assert_session_owned, authorize_download, uid_of,
)
from app.application.file_upload_service import (
    MAX_FILE_BYTES, MAX_SIZE_MB, file_upload_service,
)
from app.core.logger import logger
from app.utils.signed_url import thumb_url, verify_url
import time
import uuid as _uuid
from app.infrastructure.memory.dispatcher import get_knowledge_dispatcher
from app.infrastructure.memory.progress_store import progress_store
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from typing import List
import json


router = APIRouter(prefix="/agent/v1/upload", tags=["上传"])
thumb_router = APIRouter(prefix="/agent/v1/upload", tags=["上传"])
bundle_router = APIRouter(prefix="/agent/v1/bundle", tags=["上传"])


_CHUNK = 1024 * 1024


async def read_upload_capped(upload: UploadFile) -> bytes:
    """分块读取并封顶，避免大文件把内存打爆。"""
    buf = bytearray()
    while True:
        chunk = await upload.read(_CHUNK)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > MAX_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"文件过大：超过 {MAX_SIZE_MB}MB 上限",
            )
    return bytes(buf)


@router.post("/asset")
async def upload_asset(
    file: UploadFile = File(...),
    session_id: str = Form(""),
    client_request_id: str = Form(""),      # ⭐ 新增（请求级幂等）
    user=CurrentUser,
):
    user_id = uid_of(user)

    # ⭐ 请求级幂等（30s）
    if client_request_id:
        from app.core.redis_client import redis_client
        idem_key = f"idem:upload:{user_id}:{client_request_id}"
        prev = redis_client.get(idem_key)
        if prev:
            import json
            try:
                return json.loads(prev if isinstance(prev, str) else prev.decode())
            except Exception:
                pass

    content = await read_upload_capped(file)
    if not content:
        raise HTTPException(status_code=400, detail="empty file")

    session_id = (session_id or "").strip()
    if session_id:
        session_id = assert_session_owned(session_id, user_id)

    try:
        meta = file_upload_service.save_asset(
            content=content,
            filename=file.filename or "unnamed",
            user_id=user_id,
            session_id=session_id,
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[Upload] save failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="upload failed")

    # ⭐ 入库钩子（只对支持的类型；代码文件跳过）
    task_id = None
    ext = (file.filename or "").rsplit(".", 1)[-1].lower() if "." in (file.filename or "") else ""
    if ext in {"txt", "log", "md", "markdown", "pdf", "docx"}:
        task_id = f"ingest_{_uuid.uuid4().hex[:16]}"
        progress_store.init(
            task_id,
            file_id=meta["file_id"],
            filename=meta["name"],
            size=int(meta.get("size") or len(content)),
        )
        try:
            get_knowledge_dispatcher().submit(meta, task_id)
        except Exception as e:
            logger.error(f"[Upload] 入库提交失败: {e}", exc_info=True)
            progress_store.fail(task_id, error=str(e), error_code="SUBMIT_FAILED")

    resp = {
        "file_id": meta["file_id"],
        "type": meta["type"],
        "name": meta["name"],
        "size": meta["size"],
        "duration": meta.get("duration"),
        "thumb_url": thumb_url(meta["file_id"]) if meta.get("thumb_path") else None,
        "task_id": task_id,                    # ⭐ 新增
        "ingest_status": "queued" if task_id else None,
    }

    # ⭐ 缓存请求级幂等结果（30s）
    if client_request_id:
        import json
        from app.core.redis_client import redis_client
        redis_client.setex(
            f"idem:upload:{user_id}:{client_request_id}",
            30, json.dumps(resp, ensure_ascii=False),
        )
    return resp


def _check_thumb_owner(file_id: str, user_id: int) -> None:
    meta = file_upload_service.get_meta(file_id)
    if not meta:
        raise HTTPException(status_code=404, detail="thumb not found")
    if int(meta.get("user_id") or 0) != int(user_id):
        logger.warning(
            f"[Upload] 缩略图归属拒绝 file={file_id} "
            f"owner={meta.get('user_id')} req={user_id}"
        )
        raise HTTPException(status_code=404, detail="thumb not found")


@thumb_router.get("/thumb/{file_id}")
def get_thumb(file_id: str, exp: str = "", sig: str = "", user=OptionalUser):
    authorize_download(
        sig_ok=verify_url("upload_thumb", file_id, exp, sig),
        user=user,
        check_owner=lambda uid: _check_thumb_owner(file_id, uid),
    )

    data = file_upload_service.get_thumb_bytes(file_id)
    if not data:
        raise HTTPException(status_code=404, detail="thumb not found")

    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@bundle_router.post("/upload")
async def upload_bundle(
    session_id: str = Form(...),
    bundle_id: str = Form(""),
    batch_id: str = Form(...),
    paths: str = Form(...),
    final: bool = Form(False),
    files: List[UploadFile] = File(...),
    user=CurrentUser,
):
    from app.api.deps import assert_session_owned, uid_of
    from app.application.file_upload_service import file_upload_service
    from app.core.exceptions import BadRequestException

    uid = uid_of(user)
    sid = assert_session_owned(session_id, uid)

    try:
        rel_paths = json.loads(paths)
    except Exception:
        raise HTTPException(status_code=400, detail="paths 必须是 JSON 数组")
    if not isinstance(rel_paths, list) or len(rel_paths) != len(files):
        raise HTTPException(status_code=400, detail="paths 与 files 数量不一致")

    pairs = []
    for rel, f in zip(rel_paths, files):
        try:
            content = await f.read()
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"读取文件失败: {rel}")
        pairs.append((rel, content))

    try:
        result = file_upload_service.save_bundle_files(
            bundle_id=bundle_id, session_id=sid, user_id=uid,
            batch_id=batch_id, files=pairs, final=final,
        )
    except BadRequestException:
        raise
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"上传失败: {e}")
    return JSONResponse(result)


@bundle_router.get("/{bundle_id}/progress")
async def bundle_progress(bundle_id: str, user=CurrentUser):
    from app.api.deps import uid_of
    from app.skills.code.bundle.store import code_bundle_store

    uid = uid_of(user)
    meta = code_bundle_store.get_meta(bundle_id)
    if not meta or int(meta.user_id or 0) != uid:
        raise HTTPException(status_code=404, detail="not found")
    progress = code_bundle_store.get_progress(bundle_id)
    return JSONResponse({
        "bundle_id": bundle_id,
        "status": meta.status,
        "progress": progress.model_dump() if progress else None,
        "categories": meta.categories,
        "skipped": meta.skipped,
        "file_count": meta.file_count,
    })
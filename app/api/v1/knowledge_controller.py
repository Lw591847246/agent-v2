# app/api/v1/knowledge_controller.py
"""知识库接口：进度查询 / 软删 / 重试 / 手动清理。

⚠️ add 端点已移除（上传即自动入库，见 upload_controller）。
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from app.api.deps import CurrentUser, uid_of
from app.api.deps_ops import ops_guard
from app.core.logger import logger
from app.infrastructure.memory.delete_service import delete_service
from app.infrastructure.memory.progress_store import PHASES, progress_store

router = APIRouter(tags=["知识库"])


@router.get("/agent/v1/knowledge/ingest/{task_id}")
def get_ingest_progress(task_id: str, user=CurrentUser):
    """查询入库进度（表格渲染的唯一数据源）。"""
    data = progress_store.get(task_id)
    if not data:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    # ACL：只有 file_id 属于当前用户的才能查（简单校验 user_id）
    # 说明：file_id 本身能反查 file_registry.user_id，这里用进度里的 user_id 简化
    # 实际部署建议调 file_registry 校验；阶段 1 先跳过
    phases = {
        ph: {
            "status": data.get(f"phase_{ph}_status", "pending"),
            "duration_ms": data.get(f"phase_{ph}_ms", 0),
        }
        for ph in PHASES
    }
    # 携带阶段内部进度（如解析 3/10）
    for ph in PHASES:
        pk = f"phase_{ph}_progress"
        val = data.get(pk)
        if val is None:
            continue
        # 兼容两种情况：新版本是 dict，老版本可能是 JSON 字符串
        if isinstance(val, dict):
            phases[ph]["progress"] = val
        elif isinstance(val, str):
            try:
                import json as _json
                phases[ph]["progress"] = _json.loads(val)
            except Exception:
                pass

    return JSONResponse({
        "task_id": task_id,
        "file_id": data.get("file_id"),
        "filename": data.get("filename"),
        "size": data.get("size", 0),
        "status": data.get("status", "queued"),
        "current_phase": data.get("current_phase", "queued"),
        "phases": phases,
        "chunk_count": data.get("chunk_count", 0),
        "error": data.get("error") or None,
        "error_code": data.get("error_code") or None,
        "created_at": data.get("created_at", 0),
        "finished_at": data.get("finished_at", 0),
    })


@router.delete("/agent/v1/knowledge/{doc_id}")
def delete_document(doc_id: str, user=CurrentUser):
    """软删（只能删自己的；无权返回 404，不暴露资源是否存在）。"""
    uid = uid_of(user)
    n = delete_service.soft_delete(doc_id, uid)
    if n == 0:
        raise HTTPException(status_code=404, detail="文档不存在或无权访问")
    return {"doc_id": doc_id, "deleted_chunks": n, "status": "soft_deleted"}


@router.post("/agent/v1/knowledge/retry/{task_id}")
def retry_task(task_id: str, user=CurrentUser):
    """整批重试（阶段 1 只做单文件重试，因为一 task 一文件）。"""
    old = progress_store.get(task_id)
    if not old:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    if old.get("status") != "failed":
        raise HTTPException(status_code=400, detail="只有失败的任务可以重试")

    from app.application.file_upload_service import file_upload_service
    from app.infrastructure.memory.dispatcher import get_knowledge_dispatcher

    file_id = old.get("file_id", "")
    meta = file_upload_service.get_meta(file_id) if file_id else None
    if not meta:
        raise HTTPException(status_code=404, detail="原文件已被清理，请重新上传")

    # 主动清理残留（doc_id 按 file_hash 算）
    import hashlib
    import time as _t
    import uuid as _uuid
    user_id = int(meta.get("user_id") or 0)
    # 读文件算 hash（避免依赖缓存）
    try:
        with open(meta["path"], "rb") as f:
            file_hash = hashlib.sha256(f.read()).hexdigest()
        doc_id = f"u{user_id}:{file_hash[:16]}"
        delete_service.hard_delete_for_retry(doc_id, user_id)
    except Exception as e:
        logger.warning(f"[Retry] 清理残留失败: {e}")

    # 新建 task
    new_task_id = f"ingest_{_uuid.uuid4().hex[:16]}"
    progress_store.init(
        new_task_id,
        file_id=file_id,
        filename=meta.get("name") or "",
        size=int(meta.get("size") or 0),
    )
    get_knowledge_dispatcher().submit(meta, new_task_id)
    logger.info(f"[Retry] 用户 {user_id} 重试 {file_id} → {new_task_id}（源 {task_id}）")
    return {
        "task_id": new_task_id,
        "retry_file_count": 1,
        "source_task_id": task_id,
    }


@router.post(
    "/agent/v1/knowledge/janitor/run",
    dependencies=[Depends(ops_guard)],
)
def run_janitor(before_days: int = Query(90, ge=1, le=3650)):
    """手动触发清理（阶段 1 不做定时任务，需 ops 权限）。"""
    n = delete_service.run_janitor(before_days=before_days)
    logger.info(f"[Janitor] 手动清理 {n} 个软删 chunk（>{before_days}d）")
    return {"purged_chunks": n, "before_days": before_days}
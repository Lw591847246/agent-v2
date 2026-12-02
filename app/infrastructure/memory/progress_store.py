# app/infrastructure/memory/progress_store.py
"""Redis 进度存储（一 task 一文件）。

设计：
  - 整个 task dict 存为一个 JSON（用 redis_kv.set_json / get_json）
    避免依赖 redis_client 的 hset / hgetall / expire 等未暴露的方法
  - active 索引单独维护（JSON 数组），用于启动恢复
  - 阶段内部进度（如"解析 3/10 页"）作为嵌套 dict 存进 task dict 里
"""
from __future__ import annotations

import time
from typing import Optional

from app.core import redis_kv
from app.core.logger import logger

_TTL_DONE = 86400       # 完成后保留 24h
_TTL_PENDING = 172800   # 未完成保留 48h

PHASES = ("received", "queued", "extracting", "embedding", "writing")

_ACTIVE_KEY = "ingest:active_tasks"   # 所有未完成任务 ID 的 JSON 数组


# ─────────────── active 索引（JSON 数组）───────────────

def _load_active() -> list:
    try:
        val = redis_kv.get_json(_ACTIVE_KEY, default=[])
        return val if isinstance(val, list) else []
    except Exception:
        return []


def _save_active(ids: list) -> None:
    try:
        redis_kv.set_json(_ACTIVE_KEY, ids, ttl=None)
    except Exception as e:
        logger.warning(f"[Progress] save_active 失败: {e}")


def _add_active(task_id: str) -> None:
    ids = _load_active()
    if task_id not in ids:
        ids.append(task_id)
        _save_active(ids)


def _remove_active(task_id: str) -> None:
    ids = _load_active()
    if task_id in ids:
        ids.remove(task_id)
        _save_active(ids)


# ─────────────── key 工具 ───────────────

def _key(task_id: str) -> str:
    return f"ingest:task:{task_id}"


# ─────────────── ProgressStore ───────────────

class ProgressStore:

    def init(self, task_id: str, *, file_id: str, filename: str, size: int) -> None:
        now = int(time.time())
        data = {
            "task_id": task_id,
            "file_id": file_id,
            "filename": filename,
            "size": int(size),
            "status": "queued",
            "current_phase": "queued",
            "chunk_count": 0,
            "error": "",
            "error_code": "",
            "created_at": now,
            "finished_at": 0,
        }
        for ph in PHASES:
            data[f"phase_{ph}_status"] = "pending"
            data[f"phase_{ph}_ms"] = 0
        data["phase_received_status"] = "done"   # 上传完成即 received done
        try:
            redis_kv.set_json(_key(task_id), data, ttl=_TTL_PENDING)
            _add_active(task_id)
            logger.info(f"[Progress] init task={task_id}")
        except Exception as e:
            logger.warning(f"[Progress] init 失败 {task_id}: {e}")

    def mark_phase(
        self, task_id: str, phase: str, status: str,
        *,
        duration_ms: int = 0,
        progress: Optional[dict] = None,
    ) -> None:
        data = self.get(task_id)
        if not data:
            return
        data[f"phase_{phase}_status"] = status
        data["current_phase"] = phase
        data["status"] = "processing" if status != "failed" else "failed"
        if duration_ms:
            data[f"phase_{phase}_ms"] = int(duration_ms)
        if progress is not None:
            data[f"phase_{phase}_progress"] = progress
        try:
            redis_kv.set_json(_key(task_id), data, ttl=_TTL_PENDING)
        except Exception as e:
            logger.warning(f"[Progress] mark_phase 失败 {task_id}/{phase}: {e}")

    def finish(self, task_id: str, *, chunk_count: int) -> None:
        data = self.get(task_id)
        if not data:
            return
        data["status"] = "done"
        data["chunk_count"] = int(chunk_count)
        data["finished_at"] = int(time.time())
        try:
            redis_kv.set_json(_key(task_id), data, ttl=_TTL_DONE)
            _remove_active(task_id)
            logger.info(f"[Progress] finish task={task_id} chunks={chunk_count}")
        except Exception as e:
            logger.warning(f"[Progress] finish 失败 {task_id}: {e}")

    def fail(self, task_id: str, *, error: str, error_code: str = "") -> None:
        data = self.get(task_id)
        if not data:
            return
        # ⭐ 把当前 active 的 phase 标为 failed（否则 UI 上"embedding 永远转圈"）
        cur = data.get("current_phase", "")
        if cur and data.get(f"phase_{cur}_status") == "active":
            data[f"phase_{cur}_status"] = "failed"
        data["status"] = "failed"
        data["error"] = (error or "")[:500]
        data["error_code"] = (error_code or "")[:64]
        data["finished_at"] = int(time.time())
        try:
            redis_kv.set_json(_key(task_id), data, ttl=_TTL_DONE)
            _remove_active(task_id)
            logger.info(f"[Progress] fail task={task_id} code={error_code}")
        except Exception as e:
            logger.warning(f"[Progress] fail 失败 {task_id}: {e}")

    def get(self, task_id: str) -> Optional[dict]:
        try:
            data = redis_kv.get_json(_key(task_id), default=None)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def list_interrupted(self, limit: int = 1000) -> list:
        """启动恢复：从 active 列表里筛出 queued/processing 的 task。"""
        out = []
        try:
            for tid in _load_active():
                if len(out) >= limit:
                    break
                data = self.get(tid)
                if not data:
                    continue
                if data.get("status") in ("queued", "processing"):
                    out.append(tid)
        except Exception as e:
            logger.warning(f"[Progress] list_interrupted 失败: {e}")
        return out


progress_store = ProgressStore()
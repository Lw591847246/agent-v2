# app/services/code_memory.py
"""Code 会话的"工作区 / 任务态"轻量记忆层（不依赖向量库）。

为什么需要
----------
conversation_service 已有【近窗原文 + 滚动摘要】两层；但纯文本摘要会丢"上一个改动改了
哪个文件"这类关键事实，导致 50 轮后跑题。本层补上第三层——**任务态工件**：把
当前目标、已涉及文件、关键决策、待办，作为结构化状态独立持久化（Redis，code: 前缀），
每轮优先注入，摘要再怎么漂移都不丢骨架。同时缓存整库【项目地图】，避免重复解析。

隔离：全部 key 以 code: 前缀，与知识库等业务物理分开；Redis 不可用时静默降级为 noop，
不影响主链路（只是失去跨请求缓存，单请求内仍可用参数传递）。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from app.core.logger import logger

_MAP_PREFIX = "code:map:"
_TASK_PREFIX = "code:task:"
_TTL = 60 * 60 * 24 * 7            # 7 天


def _redis():
    try:
        from app.core.redis_client import redis_client
        return redis_client
    except Exception as e:                       # 没装/没配 Redis：降级
        logger.debug(f"[CodeMemory] Redis 不可用，记忆层降级为进程内 noop: {e}")
        return None


class CodeMemoryService:

    # ---------- 项目地图缓存（避免每轮重复解析 dump）----------
    def save_project_map(self, session_id: str, map_text: str) -> None:
        r = _redis()
        if not r or not session_id or not map_text:
            return
        try:
            r.setex(f"{_MAP_PREFIX}{session_id}", _TTL, map_text)
        except Exception as e:
            logger.warning(f"[CodeMemory] save_project_map failed: {e}")

    def get_project_map(self, session_id: str) -> str:
        r = _redis()
        if not r or not session_id:
            return ""
        try:
            raw = r.get(f"{_MAP_PREFIX}{session_id}")
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            return raw or ""
        except Exception as e:
            logger.warning(f"[CodeMemory] get_project_map failed: {e}")
            return ""

    # ---------- 任务态工件（结构化记忆，防摘要漂移丢关键事实）----------
    def get_task_state(self, session_id: str) -> Dict[str, Any]:
        r = _redis()
        empty = {"goal": "", "touched_files": [], "decisions": [],
                 "next_steps": [], "round": 0, "updated_at": 0}
        if not r or not session_id:
            return empty
        try:
            raw = r.get(f"{_TASK_PREFIX}{session_id}")
            if not raw:
                return empty
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            data = json.loads(raw)
            for k, v in empty.items():
                data.setdefault(k, v)
            return data
        except Exception as e:
            logger.warning(f"[CodeMemory] get_task_state failed: {e}")
            return empty

    def update_task_state(
        self, session_id: str,
        goal: Optional[str] = None,
        touched_files: Optional[List[str]] = None,
        decisions: Optional[List[str]] = None,
        next_steps: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """合并更新任务态：goal 覆盖、touched_files/decisions 去重追加、round+1。"""
        state = self.get_task_state(session_id)
        if goal:
            state["goal"] = goal[:300]
        for field, incoming in (("touched_files", touched_files),
                                ("decisions", decisions),
                                ("next_steps", next_steps)):
            if incoming:
                merged = list(dict.fromkeys((state.get(field) or []) + list(incoming)))
                state[field] = merged[-40:]          # 只留最近 40 条，防无限膨胀
        state["round"] = int(state.get("round", 0)) + 1
        state["updated_at"] = time.time()

        r = _redis()
        if r and session_id:
            try:
                r.setex(f"{_TASK_PREFIX}{session_id}", _TTL,
                        json.dumps(state, ensure_ascii=False))
            except Exception as e:
                logger.warning(f"[CodeMemory] update_task_state failed: {e}")
        return state

    # ---------- 渲染成注入文本 ----------
    @staticmethod
    def render_task_state(state: Dict[str, Any]) -> str:
        if not state or not (state.get("goal") or state.get("touched_files")
                             or state.get("decisions")):
            return ""
        lines = ["【当前任务态·请优先遵循，勿与历史冲突】"]
        if state.get("goal"):
            lines.append(f"- 目标：{state['goal']}")
        if state.get("touched_files"):
            lines.append("- 已涉及/改动文件：" + ", ".join(state["touched_files"][-15:]))
        if state.get("decisions"):
            lines.append("- 关键决策：" + " | ".join(state["decisions"][-8:]))
        if state.get("next_steps"):
            lines.append("- 待办：" + " | ".join(state["next_steps"][-8:]))
        lines.append(f"- 已累计轮次：{state.get('round', 0)}")
        return "\n".join(lines)


code_memory_service = CodeMemoryService()

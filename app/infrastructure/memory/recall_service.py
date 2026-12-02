# app/infrastructure/memory/recall_service.py
"""知识库检索服务——被 knowledge_recall skill 调用。

⚠️ 设计依赖（R3）：
  recall() 内部会调 ollama_client.embed()，embed 内部会尝试 acquire
  GPUResource.OLLAMA_EMBEDDING。当 recall 在 chat 流程里运行时：
    - 外层已有 OLLAMA_CHAT 租约（chat_controller 持有）
    - embed 的 acquire 会命中 ContextVar 嵌套识别 → 返回子 ticket
    - gpu_lock._should_unload_for(CHAT→EMBEDDING) 命中"小模型共存"→ 不卸载
    - 8GB 显存同时容纳 chat(4.7GB) + bge(1.2GB)
  这个链条成立的前提是：
    ① gpu_lock 的 _OLLAMA_FAMILY + _SMALL_OLLAMA 常量正确
    ② chat 模型 size + embedding 模型 size < GPU 显存 * 0.9
  bootstrap._self_check_security 会检查 ②，不满足时打 warning。

【配置化】
  top_k / max_context_chars / rerank_strategy 全部从 knowledge.recall.* 读，
  默认值与历史行为一致（10 / 12000 / none），改配置不改代码。
"""
from __future__ import annotations

import time
from typing import List

from app.core.logger import logger
from app.infrastructure.clients.ollama_client import ollama_client
from app.infrastructure.memory.vector_store.chroma_adapter import get_chroma_adapter


def _cfg(key: str, default):
    from app.config.loader import config
    try:
        return config.get(f"knowledge.recall.{key}", default)
    except Exception:
        return default


class RecallService:

    def recall(
        self,
        query: str,
        *,
        user_id: int,
        dept_id: int = -1,
        layer: str = "knowledge",
        top_k: int | None = None,
        max_context_chars: int | None = None,
    ) -> List[dict]:
        """检索知识库。

        top_k / max_context_chars 为 None 时读 knowledge.recall.* 配置。
        返回 [{chunk_id, text, metadata, score}, ...]，按 max_context_chars 裁剪。
        """
        if not query or not query.strip():
            return []

        # ⭐ 配置优先级：显式入参 > yml 配置 > 硬编码兜底
        if top_k is None:
            top_k = int(_cfg("top_k", 10))
        if max_context_chars is None:
            max_context_chars = int(_cfg("max_context_chars", 12000))
        rerank = str(_cfg("rerank_strategy", "none") or "none").strip().lower()

        t0 = time.time()
        try:
            qvec = ollama_client.embed(query)
        except Exception as e:
            logger.warning(f"[Recall] embed 失败: {e}")
            return []
        if not qvec:
            return []

        rows = get_chroma_adapter().query(
            qvec, user_id=user_id, dept_id=dept_id,
            layer=layer, top_k=top_k,
        )

        # ⭐ 重排策略：可插拔，默认 none 不执行任何逻辑
        if rerank == "filename_boost":
            weight = float(_cfg("filename_boost_weight", 0.0) or 0.0)
            if weight > 0:
                rows = self._apply_filename_boost(rows, query, weight)
        elif rerank == "score_threshold":
            threshold = float(_cfg("min_score_threshold", 0.0) or 0.0)
            if threshold > 0:
                before = len(rows)
                rows = [r for r in rows if r.get("score", 0.0) >= threshold]
                logger.info(
                    f"[Recall] score_threshold={threshold} 过滤 {before}→{len(rows)}"
                )
        # none / 未知策略 → 原样返回

        # 上下文预算裁剪
        out: List[dict] = []
        used = 0
        for r in rows:
            text = r.get("text") or ""
            if used + len(text) > max_context_chars:
                if not out:
                    out.append(r)
                break
            out.append(r)
            used += len(text)

        logger.info(
            f"[Recall] user={user_id} query={query[:30]!r} "
            f"hits={len(out)}/{len(rows)} chars={used} "
            f"top_k={top_k} ctx_max={max_context_chars} rerank={rerank} "
            f"cost={int((time.time()-t0)*1000)}ms"
        )
        return out

    @staticmethod
    def _apply_filename_boost(rows: List[dict], query: str, weight: float) -> List[dict]:
        """filename boost：query 中出现文件名时给对应 chunk 加分。

        仅在 knowledge.recall.rerank_strategy=filename_boost 且 weight>0 时生效。
        文件名去掉扩展名后长度 >= 2 才参与匹配（避免"a.txt"之类误命中）。
        """
        q_lower = (query or "").lower()
        if not q_lower:
            return rows
        for r in rows:
            meta = r.get("metadata") or {}
            filename = (meta.get("filename") or "").lower()
            if not filename:
                continue
            name = filename.rsplit(".", 1)[0] if "." in filename else filename
            if len(name) >= 2 and name in q_lower:
                old = r.get("score", 0.0)
                r["score"] = min(1.0, old + weight)
                logger.info(f"[Recall] filename_boost {filename} {old:.3f}→{r['score']:.3f}")
        rows.sort(key=lambda x: -x.get("score", 0.0))
        return rows


recall_service = RecallService()
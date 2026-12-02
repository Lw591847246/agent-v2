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
"""
from __future__ import annotations

import time
from typing import List

from app.core.logger import logger
from app.infrastructure.clients.ollama_client import ollama_client
from app.infrastructure.memory.vector_store.chroma_adapter import get_chroma_adapter


class RecallService:

    def recall(
        self,
        query: str,
        *,
        user_id: int,
        dept_id: int = -1,
        layer: str = "knowledge",
        top_k: int = 10,
        max_context_chars: int = 12000,
    ) -> List[dict]:
        """检索知识库。

        返回 [{chunk_id, text, metadata, score}, ...]
        按 max_context_chars 做二次预算裁剪（防止 LLM 上下文爆炸）。
        """
        if not query or not query.strip():
            return []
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

        # 上下文预算裁剪
        out: List[dict] = []
        used = 0
        for r in rows:
            text = r.get("text") or ""
            if used + len(text) > max_context_chars:
                if not out:  # 至少放一个
                    out.append(r)
                break
            out.append(r)
            used += len(text)

        logger.info(
            f"[Recall] user={user_id} query={query[:30]!r} "
            f"hits={len(out)}/{len(rows)} chars={used} "
            f"cost={int((time.time()-t0)*1000)}ms"
        )
        return out


recall_service = RecallService()
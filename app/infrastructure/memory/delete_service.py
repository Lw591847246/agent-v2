# app/infrastructure/memory/delete_service.py
"""知识库删除服务——软删 + 物理清理入口。

⚠️ 删除接口不暴露给 LLM（无对应 skill / intent），只能用户手动调 API。
"""
from __future__ import annotations

from app.core.logger import logger
from app.infrastructure.memory.vector_store.chroma_adapter import get_chroma_adapter


class DeleteService:

    def soft_delete(self, doc_id: str, user_id: int) -> int:
        """软删：返回删除的 chunk 数，0 = 不存在或无权（上层返回 404）。"""
        n = get_chroma_adapter().soft_delete(doc_id, user_id)
        if n:
            logger.info(f"[Delete] user={user_id} soft_delete doc={doc_id} chunks={n}")
        return n

    def hard_delete_for_retry(self, doc_id: str, user_id: int) -> int:
        """重试前清理残留（仅限本人）。"""
        n = get_chroma_adapter().hard_delete(doc_id, user_id)
        if n:
            logger.info(f"[Delete] 重试清理 doc={doc_id} chunks={n}")
        return n

    def run_janitor(self, before_days: int = 90) -> int:
        """物理清理 N 天前软删的 chunk（阶段 1 手动触发）。"""
        return get_chroma_adapter().purge_soft_deleted(before_days=before_days)


delete_service = DeleteService()
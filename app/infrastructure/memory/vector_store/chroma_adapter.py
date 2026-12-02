# app/infrastructure/memory/vector_store/chroma_adapter.py
"""Chroma 适配器——知识库唯一的向量库访问入口。

关键设计：
  - 所有检索强制带 ACL + is_deleted + layer 过滤
  - 软删用 update_metadata（两步：先查 ids，再批量 update）
  - 写入必须批量 upsert（文件级原子性）
  - 物理清理入口 hard_delete(doc_id) 保留，阶段 2 定时任务调
"""
from __future__ import annotations

import os
from typing import List, Optional

from app.core.logger import logger
from app.infrastructure.memory.ingestors.contracts import ContentChunk

_COLLECTION_NAME = "knowledge_v2"     # 新集合，不和旧数据混


def _get_client():
    import chromadb
    from app.config.loader import config
    persist_dir = config.get("vector_store.path", "./data/chroma")
    os.makedirs(persist_dir, exist_ok=True)
    return chromadb.PersistentClient(path=persist_dir)


class ChromaAdapter:

    def __init__(self):
        self._client = _get_client()
        self._collection = self._client.get_or_create_collection(
            name=_COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
        logger.info(f"[ChromaAdapter] collection={_COLLECTION_NAME}")

    # ---------- 写入 ----------

    def upsert(
        self,
        chunks: List[ContentChunk],
        vectors: List[List[float]],
        base_metadata: dict,
    ) -> int:
        """批量 upsert（文件级原子性）。

        base_metadata 必须含：user_id / dept_id / visibility / doc_id / file_id
                             / file_hash / filename / layer / modality / format
                             / source_type / created_at
        chunk 特有字段（page / section / chunk_seq / is_deleted）在这里补齐。
        """
        if not chunks:
            return 0
        if len(chunks) != len(vectors):
            raise ValueError(f"chunks({len(chunks)}) 与 vectors({len(vectors)}) 数量不一致")

        ids = [f"{base_metadata['doc_id']}:{c.seq:04d}" for c in chunks]
        metadatas = []
        documents = []
        for c in chunks:
            meta = dict(base_metadata)
            meta["chunk_seq"] = c.seq
            meta["is_deleted"] = False
            meta["page"] = int(c.metadata.get("page", -1))
            meta["section"] = str(c.metadata.get("section", ""))
            metadatas.append(meta)
            documents.append(c.text)

        # 批量写入（一次调用，非循环）
        self._collection.upsert(
            ids=ids,
            embeddings=vectors,
            metadatas=metadatas,
            documents=documents,
        )
        logger.info(
            f"[ChromaAdapter] upsert doc={base_metadata['doc_id']} "
            f"chunks={len(ids)}"
        )
        return len(ids)

    # ---------- 检索 ----------

    def query(
        self,
        query_vec: List[float],
        *,
        user_id: int,
        dept_id: int = -1,
        layer: str = "knowledge",
        top_k: int = 10,
    ) -> List[dict]:
        """检索：ACL + is_deleted + layer 三重过滤。"""
        where = self._build_where(user_id, dept_id, layer)
        try:
            res = self._collection.query(
                query_embeddings=[query_vec],
                n_results=top_k,
                where=where,
                include=["documents", "metadatas", "distances"],
            )
        except Exception as e:
            logger.warning(f"[ChromaAdapter] query 失败: {e}")
            return []

        rows: List[dict] = []
        ids = (res.get("ids") or [[]])[0]
        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        for i, cid in enumerate(ids):
            rows.append({
                "chunk_id": cid,
                "text": docs[i] if i < len(docs) else "",
                "metadata": metas[i] if i < len(metas) else {},
                "score": 1.0 - float(dists[i]) if i < len(dists) else 0.0,
            })
        return rows

    def _build_where(self, user_id: int, dept_id: int, layer: str) -> dict:
        conds: List[dict] = [
            {"is_deleted": False},
            {"layer": layer},
        ]
        acl_options: List[dict] = [{"user_id": user_id}]
        if dept_id and dept_id > 0:
            acl_options.append({"dept_id": dept_id})
        acl_options.append({"visibility": "public"})
        conds.append({"$or": acl_options} if len(acl_options) > 1 else acl_options[0])
        return {"$and": conds}

    # ---------- 删除 ----------

    def soft_delete(self, doc_id: str, user_id: int) -> int:
        """软删：返回删除的 chunk 数；0 = 不存在或无权。"""
        try:
            rows = self._collection.get(
                where={"$and": [
                    {"doc_id": doc_id},
                    {"user_id": user_id},
                    {"is_deleted": False},
                ]},
                include=["metadatas"],
            )
        except Exception as e:
            logger.warning(f"[ChromaAdapter] soft_delete 查询失败: {e}")
            return 0
        ids = rows.get("ids") or []
        if not ids:
            return 0
        metas = rows.get("metadatas") or []
        new_metas = [{**m, "is_deleted": True} for m in metas]
        self._collection.update(ids=ids, metadatas=new_metas)
        logger.info(f"[ChromaAdapter] soft_delete doc={doc_id} chunks={len(ids)}")
        return len(ids)

    def hard_delete(self, doc_id: str, user_id: Optional[int] = None) -> int:
        """物理删除（重试清理 / Janitor 用）。user_id=None 表示系统级删除。"""
        where: dict = {"doc_id": doc_id}
        if user_id is not None:
            where = {"$and": [{"doc_id": doc_id}, {"user_id": user_id}]}
        try:
            rows = self._collection.get(where=where, include=["metadatas"])
        except Exception as e:
            logger.warning(f"[ChromaAdapter] hard_delete 查询失败: {e}")
            return 0
        ids = rows.get("ids") or []
        if not ids:
            return 0
        self._collection.delete(ids=ids)
        logger.info(f"[ChromaAdapter] hard_delete doc={doc_id} chunks={len(ids)}")
        return len(ids)

    def purge_soft_deleted(self, before_days: int = 90) -> int:
        """Janitor：物理清理 N 天前软删的 chunk（阶段 1 手动触发）。"""
        import time
        cutoff = int(time.time()) - before_days * 86400
        try:
            rows = self._collection.get(
                where={"$and": [
                    {"is_deleted": True},
                    {"created_at": {"$lt": cutoff}},
                ]},
                include=["metadatas"],
            )
        except Exception as e:
            logger.warning(f"[ChromaAdapter] purge 查询失败: {e}")
            return 0
        ids = rows.get("ids") or []
        if not ids:
            return 0
        self._collection.delete(ids=ids)
        logger.info(f"[ChromaAdapter] purge_soft_deleted {len(ids)} chunks (>{before_days}d)")
        return len(ids)

    def exists(self, doc_id: str, user_id: int) -> bool:
        """内容级幂等检查：同 doc_id 且未删的记录是否存在。"""
        try:
            rows = self._collection.get(
                where={"$and": [
                    {"doc_id": doc_id},
                    {"user_id": user_id},
                    {"is_deleted": False},
                ]},
                include=[],
            )
            return bool(rows.get("ids"))
        except Exception:
            return False

    def exists_any(self, user_id: int) -> bool:
        """判断该用户是否有任何未删除的知识库记录。"""
        try:
            rows = self._collection.get(
                where={"$and": [
                    {"user_id": user_id},
                    {"is_deleted": False},
                ]},
                include=[],
                limit=1,
            )
            return bool(rows.get("ids"))
        except Exception:
            return False


_chroma_adapter: Optional[ChromaAdapter] = None


def get_chroma_adapter() -> ChromaAdapter:
    global _chroma_adapter
    if _chroma_adapter is None:
        _chroma_adapter = ChromaAdapter()
    return _chroma_adapter
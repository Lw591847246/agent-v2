# app/skills/knowledge_recall/skill.py
"""知识库检索 Skill——方案 A：skill 自己调 LLM 生成回答。

原 kb_ask 的替代品：
  - intent 仍是 knowledge_query（前端无需改）
  - 底层从 knowledge_service.ask() 换成 recall_service.recall() + LLM
"""
from __future__ import annotations

from app.contracts.result import Result, text_part
from app.contracts.skill import BaseSkill
from app.core.logger import logger
from app.infrastructure.clients.ollama_client import ollama_client
from app.infrastructure.memory.recall_service import recall_service
from app.skills.knowledge_recall.prompts import KNOWLEDGE_QA_PROMPT


class KnowledgeRecallSkill(BaseSkill):
    name = "knowledge_recall"
    description = (
        "查询个人/组织知识库。适用于：'我之前上传的XXX讲了什么'/"
        "'知识库里关于XXX的内容'/'根据我的资料回答XXX'。"
    )
    schema = {
        "type": "object",
        "properties": {"question": {"type": "string"}},
        "required": ["question"],
    }
    intent = "knowledge_query"
    category = "content"
    sync = True
    returns = ["text"]
    requires_attachments = []
    produces_outputs = False

    def execute(self, question: str, **kwargs) -> Result:
        question = (question or "").strip()
        if not question:
            return Result(parts=[text_part("请描述你要查询的问题。")])

        user_id = int(kwargs.get("user_id") or 0)
        dept_id = int(kwargs.get("dept_id") or -1)

        # 1. 检索
        chunks = recall_service.recall(
            query=question,
            user_id=user_id,
            dept_id=dept_id,
            layer="knowledge",
            top_k=10,
            max_context_chars=12000,
        )

        # 2. 空结果引导
        if not chunks:
            return Result(parts=[text_part(
                "📚 知识库里没有找到相关内容。\n\n"
                "你可以：\n"
                "1. 上传相关文档后再问（PDF / Word / TXT / Markdown）\n"
                "2. 换个说法试试"
            )])

        # 3. 拼 prompt + 调 LLM
        context = "\n\n".join([
            f"【片段 {i+1}】{c['metadata'].get('filename', 'unknown')}"
            + (f" 第 {c['metadata'].get('page')} 页" if c['metadata'].get('page', -1) > 0 else "")
            + f"（相似度 {c['score']:.2f}）\n{c['text']}"
            for i, c in enumerate(chunks)
        ])
        prompt = KNOWLEDGE_QA_PROMPT.format(context=context, question=question)

        try:
            answer = ollama_client.chat(
                service="chat",
                model_key="chat",
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as e:
            logger.error(f"[KnowledgeRecall] LLM 生成失败: {e}")
            return Result(parts=[text_part(f"回答生成失败：{e}")])

        # ⭐ 8G 显存策略：回答完主动释放 embedding 模型（不等 keep_alive 到期）
        try:
            from app.config.loader import config as _cfg
            import requests as _requests

            emb_model = _cfg.get("ollama.models.embedding", "")
            if emb_model:
                base = _cfg.get("ollama.base_url", "http://127.0.0.1:11434").rstrip("/")
                _requests.post(
                    f"{base}/api/generate",
                    json={"model": emb_model, "keep_alive": 0, "prompt": "", "stream": False},
                    timeout=5,
                )
                logger.info(f"[KnowledgeRecall] 回答完成，主动释放 {emb_model}（8G 显存策略）")
        except Exception as e:
            logger.debug(f"[KnowledgeRecall] 主动释放 embedding 失败（忽略）: {e}")

        return Result(parts=[text_part(answer or "未能生成回答")])


skill = KnowledgeRecallSkill()
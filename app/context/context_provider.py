# app/context/context_provider.py
"""上下文构建：window/summary/recent_intents + 附件解析 + 引用注入。
上下文构建：会话窗口 + summary + 附件解析 + 引用注入。
本版改动
--------
resolve_many 透传本轮用户文本作为 query，供 code_bundle resolver 做相关性裁剪。
会话权威绑定：若本轮 raw_attachments 未带 code_bundle，则按 session_id 查回
上传时绑定的活跃 bundle（store.get_session_bundle），自动补一条
{"file_id": bundle_id, "type": "code_bundle"}，使 code_bundle 召回分支被无条件
激活——前端无需再传 bundle_id，后端只要会话收到请求就自动带代码。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.application.conversation_service import conversation_service
from app.context.attachment_resolver import attachment_resolver
from app.context.reference_resolver import reference_resolver
from app.contracts.context import RequestContext
from app.core.logger import logger
from app.models.attachment import Attachment


class ContextProvider:
    def build(
        self,
        session_id: str,
        text: str,
        user_id: int = 0,
        raw_attachments: Optional[List[dict]] = None,
        flow_context: Optional[Dict[str, Any]] = None,
        want_stream: bool = False,
    ) -> RequestContext:
        # 1. 拿上下文
        context = {"summary": "", "window": [], "recent_intents": []}
        try:
            context = conversation_service.get_context(session_id, current_text=text)
        except Exception as e:
            logger.warning(f"[ContextProvider] get_context failed: {e}")

        # 2. 会话权威绑定：本轮没显式带 code_bundle 时，按 session 查回活跃 bundle 补进去
        raw = list(raw_attachments or [])
        try:
            has_bundle = any(
                isinstance(r, dict) and (r.get("type") or "") == "code_bundle"
                for r in raw
            )
            if not has_bundle and session_id:
                from app.skills.code.bundle.store import code_bundle_store
                bid = code_bundle_store.get_session_bundle(session_id)
                if bid:
                    raw.append({"file_id": bid, "type": "code_bundle"})
                    logger.info(
                        f"[ContextProvider] 会话绑定自动注入 code_bundle "
                        f"session={session_id[:8]} bundle={bid[:8]}"
                    )
        except Exception as e:
            logger.warning(f"[ContextProvider] 注入会话 bundle 失败（忽略）: {e}")

        # 3. 解析附件（把本轮 text 作为 query 透传，供 code_bundle 相关性裁剪）
        attachments = attachment_resolver.resolve_many(raw, query=text)

        # 4. 引用解析（没附件时才尝试注入）
        if not attachments and text:
            try:
                injected = reference_resolver.resolve(
                    text, history=context.get("window", []), default_kind="image",
                )
                if injected:
                    attachments = injected
                    logger.info(f"[ContextProvider] 引用注入 {len(injected)} 个附件")
            except Exception as e:
                logger.warning(f"[ContextProvider] 引用解析失败: {e}")

        # 5. 组装
        return RequestContext(
            text=text,
            user_id=user_id,
            session_id=session_id,
            attachments=attachments,
            history=context.get("window", []),
            full_history=context.get("window", []),
            summary=context.get("summary", ""),
            recent_intents=context.get("recent_intents", []),
            flow_context=flow_context,
            want_stream=want_stream,
        )


context_provider = ContextProvider()

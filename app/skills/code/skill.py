# app/skills/code/skill.py
"""Code Skill：代码生成，支持快速模式(code_fast)与 Think 模式(code_think)。

本版改动（code_bundle 单路收敛）
--------------------------------
1) 透传身份：router_provider 已在 kwargs 注入 user_id / session_id，本版把它们
   （及缺省的 scope/module_id）透传给 code_service.generate/generate_stream。
2) 单一上下文真源 = code_bundle 地图文本：attachments 里若带 type=="code_bundle"，
   直接吃它的 code_text 作 project_map；非就绪态(not_ready/failed/missing)直接回
   文案、不进模型。命中 code_bundle 后【不再】走旧的单文件 build_project_context
   分支，彻底消除双地图并存。
3) 仅当本轮没有 code_bundle 附件时，才回退到旧的"对话单文件代码附件 -> 项目地图"
   兜底逻辑（兼容非 bundle 通道上传的单文件）。
"""
from __future__ import annotations

import re
from typing import Iterator, List, Optional, Tuple

from app.contracts.result import Result, text_part
from app.contracts.skill import BaseSkill
from app.core.logger import logger
from app.skills.code.service import code_service


_THINK_KEYWORDS = (
    "算法", "重构", "排查", "设计", "复杂", "优化", "架构",
    "分析", "调优", "深度", "思考", "逐步", "详细解释", "原理",
    "根因", "定位", "报错", "异常", "bug", "修复",
)
_FORCE_THINK_KEYWORDS = ("think", "深度思考", "r1", "请思考", "先思考")

_CODE_BLOCK_RE = re.compile(r"```(?:[a-zA-Z0-9_+\-]*)\n(.*?)```", re.DOTALL)

_CODE_EXTS = ("txt", "md", "py", "js", "ts", "java", "go", "c", "cpp", "h",
              "json", "yaml", "yml", "sql", "html", "css", "sh", "rs")


class CodeSkill(BaseSkill):
    name = "code_generate"
    description = (
        "根据需求生成或修改代码。适用于：'写一个函数/实现XX/改这段代码/"
        "这段代码报错/帮我排查XX问题/用Python写XX'，以及"
        "'上传代码工程后帮我分析有哪些bug/审查代码/重构'。"
        "复杂逻辑（算法/重构/排查 bug）自动启用 Think 模式（r1 思考过程）。"
        "不适用于：解释代码含义（用 chat）、执行代码（后续 code_execute）。"
    )
    schema = {
        "type": "object",
        "properties": {
            "requirement": {"type": "string", "description": "代码需求描述"},
            "language": {"type": "string", "description": "编程语言，可空"},
            "use_think": {"type": "boolean", "description": "是否启用 Think 模式，可空"},
            "history": {"type": "array", "description": "历史对话"},
        },
        "required": ["requirement"],
    }
    intent = "code_generation"
    category = "general"
    sync = True
    returns = ["text"]
    requires_attachments = []
    produces_outputs = False
    visible_to_l2 = True
    visible_to_planner = True

    def execute(self, requirement, language="", use_think=None, history=None, **kwargs) -> Result:
        if not requirement or not requirement.strip():
            return Result(parts=[text_part("请描述你的代码需求。")])
        history = history or []
        session_id = kwargs.get("session_id") or ""
        user_id = int(kwargs.get("user_id") or 0)
        scope = kwargs.get("scope") or "all"
        module_id = kwargs.get("module_id") or ""
        attachments = self._get_attachments(kwargs)
        current_code = self._extract_last_code(history)
        think = self._should_think(requirement, use_think)

        kind, value = self._consume_code_bundle(attachments)
        if kind == "notice":
            return Result(parts=[text_part(value)])
        if kind == "ok":
            project_map = value
        else:
            project_map = self._load_project_map(attachments, requirement, session_id)
        task_state_text = self._load_task_state(session_id, requirement)

        logger.info(
            f"[CodeSkill] requirement_len={len(requirement)} use_think={think} "
            f"map_len={len(project_map)} map_src={'bundle' if kind=='ok' else 'legacy'} "
            f"attachments={len(attachments)} user={user_id} "
            f"session={session_id[:8] if session_id else '-'}"
        )
        answer = code_service.generate(
            requirement=requirement, language=language, current_code=current_code,
            use_think=think, history=history,
            project_map=project_map, task_state_text=task_state_text,
            user_id=user_id, session_id=session_id, scope=scope, module_id=module_id,
        )
        self._update_task_state(session_id, requirement, current_code)
        return Result(parts=[text_part(answer)])

    def stream(self, requirement, language="", use_think=None, history=None, **kwargs):
        if not requirement or not requirement.strip():
            yield "请描述你的代码需求。"
            return
        history = history or []
        session_id = kwargs.get("session_id") or ""
        user_id = int(kwargs.get("user_id") or 0)
        scope = kwargs.get("scope") or "all"
        module_id = kwargs.get("module_id") or ""
        attachments = self._get_attachments(kwargs)
        current_code = self._extract_last_code(history)
        think = self._should_think(requirement, use_think)

        kind, value = self._consume_code_bundle(attachments)
        if kind == "notice":
            yield value
            return
        if kind == "ok":
            project_map = value
        else:
            project_map = self._load_project_map(attachments, requirement, session_id)
        task_state_text = self._load_task_state(session_id, requirement)

        logger.info(
            f"[CodeSkill.stream] requirement_len={len(requirement)} use_think={think} "
            f"map_len={len(project_map)} map_src={'bundle' if kind=='ok' else 'legacy'} "
            f"attachments={len(attachments)}"
        )
        yield from code_service.generate_stream(
            requirement=requirement, language=language, current_code=current_code,
            use_think=think, history=history,
            project_map=project_map, task_state_text=task_state_text,
            user_id=user_id, session_id=session_id, scope=scope, module_id=module_id,
        )
        self._update_task_state(session_id, requirement, current_code)

    @staticmethod
    def _get_attachments(kwargs: dict) -> list:
        atts = kwargs.get("attachments_obj")
        if atts is None:
            atts = kwargs.get("attachments")
        return list(atts) if atts else []

    @staticmethod
    def _att_field(att, name: str, default: str = "") -> str:
        if isinstance(att, dict):
            return att.get(name, default) or default
        return getattr(att, name, default) or default

    def _consume_code_bundle(self, attachments) -> tuple:
        """本轮附件里若有 code_bundle，作为地图唯一真源消费掉。

        返回 (kind, value)：
          ("ok", <地图文本>)       -> 用作 project_map
          ("notice", <提示文案>)   -> 直接回给用户，不进模型
          ("none", "")             -> 无 code_bundle，交给旧兜底
        多个 code_bundle 按顺序拼接（各自带分隔标题）。
        """
        bundles = [a for a in (attachments or [])
                   if self._att_field(a, "type") == "code_bundle"]
        if not bundles:
            return ("none", "")
        texts: List[str] = []
        for a in bundles:
            status = self._att_field(a, "code_status")
            text = self._att_field(a, "code_text")
            if status == "ok":
                if text:
                    texts.append(text)
                continue
            return ("notice", text or "代码索引尚未就绪，请稍后重试。")
        if not texts:
            return ("notice", "代码索引尚未就绪，请稍后重试。")
        sep = "\n\n===== 下一个代码工程 =====\n\n"
        return ("ok", sep.join(texts))

    def _load_project_map(self, attachments, requirement: str, session_id: str) -> str:
        """仅用于非 bundle 通道的单文件代码附件；带 code_bundle 时不会走到这里。"""
        from app.skills.code.code_memory import code_memory_service
        from app.config.loader import config
        for att in (attachments or []):
            fid = self._att_field(att, "file_id")
            if not fid:
                continue
            try:
                from app.utils.file_registry import file_registry
                meta = file_registry.get(fid) or {}
                path = meta.get("path")
                name = meta.get("name") or self._att_field(att, "name")
                ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
                if ext not in _CODE_EXTS:
                    continue
                import os
                if not path or not os.path.isfile(path):
                    continue
                with open(path, "rb") as f:
                    raw = f.read()
                text = self._decode_text(raw)
                from app.utils.project_context import build_project_context
                m = build_project_context(
                    text, filename=name, requirement=requirement,
                    project_budget_tokens=int(config.get("code.project_map_max_tokens", 12000)),
                )
                if m:
                    logger.info(f"[CodeSkill] 单文件地图已生成并缓存 name={name} chars={len(m)}")
                    code_memory_service.save_project_map(session_id, m)
                    return m
            except Exception as e:
                logger.warning(f"[CodeSkill] 生成项目地图失败（忽略）: {e}")
        cached = code_memory_service.get_project_map(session_id)
        if cached:
            logger.info(f"[CodeSkill] 复用本会话缓存的项目地图 chars={len(cached)}")
        return cached

    @staticmethod
    def _decode_text(raw: bytes) -> str:
        for enc in ("utf-8", "utf-16", "gb18030"):
            try:
                return raw.decode(enc)
            except Exception:
                continue
        return raw.decode("utf-8", errors="ignore")

    def _load_task_state(self, session_id: str, requirement: str) -> str:
        if not session_id:
            return ""
        try:
            from app.skills.code.code_memory import code_memory_service
            return code_memory_service.render_task_state(
                code_memory_service.get_task_state(session_id))
        except Exception:
            return ""

    def _update_task_state(self, session_id: str, requirement: str, current_code: str) -> None:
        if not session_id:
            return
        try:
            from app.skills.code.code_memory import code_memory_service
            files = re.findall(r"[\w./\-]+\.(?:py|js|ts|java|go|c|cpp|json|md|txt)", requirement or "")
            code_memory_service.update_task_state(
                session_id, goal=requirement[:200], touched_files=files[:10] or None)
        except Exception as e:
            logger.debug(f"[CodeSkill] 更新任务态失败（忽略）: {e}")

    @staticmethod
    def _should_think(requirement: str, explicit: Optional[bool]) -> bool:
        if explicit is not None:
            return explicit
        text = (requirement or "").lower()
        if any(kw in text for kw in _FORCE_THINK_KEYWORDS):
            return True
        if any(kw in text for kw in _THINK_KEYWORDS):
            return True
        if len(text) > 300:
            return True
        return False

    @classmethod
    def _extract_last_code(cls, history: List[dict]) -> str:
        if not history:
            return ""
        for msg in reversed(history):
            if msg.get("role") != "assistant":
                continue
            content = msg.get("content") or ""
            if not isinstance(content, str):
                continue
            stripped = content.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                try:
                    from app.utils.content_parser import parse_content_for_llm
                    content = parse_content_for_llm(content) or content
                except Exception:
                    pass
            blocks = _CODE_BLOCK_RE.findall(content)
            if blocks:
                return blocks[-1].strip()
        return ""


skill = CodeSkill()

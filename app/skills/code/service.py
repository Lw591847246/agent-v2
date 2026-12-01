"""Code 业务：装配 project_map + 任务态 + 近窗历史 + 本轮需求后交给模型。
--------------------------
- generate / generate_stream 新增 system_prompt 与 model_params 入参。
- _build_messages 优先用 system_prompt 覆盖默认 SYSTEM_PROMPT_*，实现场景模板接管。
- model_params 透传到 ollama_client（若客户端支持；当前 ollama_client 未接 options，
  先放入 ctx.params 备查，不影响主流程）。
"""
from __future__ import annotations

import re
from typing import Iterator, List, Optional

from app.config.loader import config
from app.core.logger import logger
from app.infrastructure.clients.ollama_client import ollama_client
from app.utils.context_budget import estimate_tokens, fit, fit_messages
from app.skills.code.prompts import (
    SYSTEM_PROMPT_FAST,
    SYSTEM_PROMPT_THINK_GENERATE,
    SYSTEM_PROMPT_THINK_FIX,
)


_FIX_KEYWORDS = (
    "报错", "异常", "bug", "修复", "排查", "定位", "根因",
    "不工作", "失败", "错误", "为什么", "怎么解决", "怎么修",
    "crash", "error", "exception", "traceback", "stack trace",
)


class CodeService:

    # ---------------- token 预算 ----------------
    def _history_budget(self) -> int:
        return int(config.get("code.history_max_tokens", 6000) or 6000)

    def _map_budget(self) -> int:
        return int(config.get("code.project_map_max_tokens", 12000) or 12000)

    def _task_budget(self) -> int:
        return int(config.get("code.task_state_max_tokens", 600) or 600)

    # ---------------- 对外入口 ----------------
    def generate(
        self, requirement: str, language: str = "", current_code: str = "",
        use_think: bool = False, history: Optional[List[dict]] = None,
        project_map: str = "", task_state_text: str = "",
        user_id: int = 0, session_id: str = "", scope: str = "all",
        module_id: str = "",
        system_prompt: str = "", model_params: Optional[dict] = None,
    ) -> str:
        model_key = "code_think" if use_think else "code_fast"
        task_type = self._detect_task_type(requirement, current_code)
        messages = self._build_messages(
            requirement, language, current_code, use_think, history, task_type,
            project_map, task_state_text,
            system_prompt=system_prompt,
        )
        total_chars = sum(len(m["content"]) for m in messages)
        logger.info(
            f"[CodeService.generate] model={model_key} task={task_type} "
            f"history_msgs={len(history or [])} map_chars={len(project_map)} "
            f"sys_prompt={'custom' if system_prompt else 'default'} "
            f"model_params={bool(model_params)} "
            f"messages_total_chars={total_chars}"
        )
        try:
            return ollama_client.chat(service="chat", model_key=model_key, messages=messages)
        except Exception as e:
            logger.error(f"[CodeService] generate 失败 model={model_key}: {e}")
            return f"代码生成失败：{e}"

    def generate_stream(
        self, requirement: str, language: str = "", current_code: str = "",
        use_think: bool = False, history: Optional[List[dict]] = None,
        project_map: str = "", task_state_text: str = "",
        user_id: int = 0, session_id: str = "", scope: str = "all",
        module_id: str = "",
        system_prompt: str = "", model_params: Optional[dict] = None,
    ) -> Iterator[str]:
        model_key = "code_think" if use_think else "code_fast"
        task_type = self._detect_task_type(requirement, current_code)
        messages = self._build_messages(
            requirement, language, current_code, use_think, history, task_type,
            project_map, task_state_text,
            system_prompt=system_prompt,
        )
        logger.info(
            f"[CodeService.stream] model={model_key} task={task_type} "
            f"history_msgs={len(history or [])} map_chars={len(project_map)} "
            f"sys_prompt={'custom' if system_prompt else 'default'} "
            f"model_params={bool(model_params)}"
        )
        try:
            yield from ollama_client.stream(service="chat", model_key=model_key, messages=messages)
        except Exception as e:
            logger.error(f"[CodeService] stream 失败 model={model_key}: {e}")
            yield f"代码生成失败：{e}"

    # ---------------- 任务类型识别 ----------------
    @staticmethod
    def _detect_task_type(requirement: str, current_code: str) -> str:
        text_lower = (requirement or "").lower()
        if any(kw in text_lower for kw in _FIX_KEYWORDS):
            return "fix"
        if current_code and len(current_code) > 100:
            if "重写" not in text_lower and "从零" not in text_lower:
                return "fix"
        return "generate"

    # ---------------- messages 装配 ----------------
    def _build_messages(
        self, requirement: str, language: str = "", current_code: str = "",
        use_think: bool = False, history: Optional[List[dict]] = None,
        task_type: str = "generate", project_map: str = "",
        task_state_text: str = "",
        system_prompt: str = "",
    ) -> list:
        # 优先级：显式 system_prompt（场景模板）> 默认 SYSTEM_PROMPT_*
        if system_prompt:
            effective_system = system_prompt
        elif use_think:
            effective_system = (SYSTEM_PROMPT_THINK_FIX if task_type == "fix"
                                else SYSTEM_PROMPT_THINK_GENERATE)
        else:
            effective_system = SYSTEM_PROMPT_FAST

        messages: List[dict] = [{"role": "system", "content": effective_system}]

        # 1) 项目地图（来自 code_bundle 渲染的地图文本，或场景化召回结果）
        if project_map:
            pm = fit(project_map, self._map_budget(), keep="head_tail")
            messages.append({
                "role": "system",
                "content": "【项目全库地图（结构骨架，非全文）——定位代码时优先参考，"
                           "需要某文件完整实现时在回答里说明需我补充该文件】\n" + pm,
            })

        # 2) 任务态
        if task_state_text:
            messages.append({
                "role": "system",
                "content": fit(task_state_text, self._task_budget(), keep="head"),
            })

        # 3) 近窗历史
        hist_msgs = self._build_history_messages(history or [])
        hist_msgs = fit_messages(hist_msgs, self._history_budget(), protect_roles=())
        messages.extend(hist_msgs)

        # 4) 本轮需求（含当前工作区代码快照）
        parts = []
        if language:
            parts.append(f"请用 {language} 实现：")
        parts.append(requirement)
        if current_code:
            parts.append("\n\n【当前工作区的代码版本如下，请在此基础上修改】：\n```\n"
                         + current_code + "\n```")
        messages.append({"role": "user", "content": "\n".join(parts)})
        return messages

    def _build_history_messages(self, history: List[dict]) -> list:
        if not history:
            return []
        recent = history[-(int(config.get("code.history_max_turns", 40)) * 2):]
        result: list = []
        for msg in recent:
            role = msg.get("role")
            if role not in ("user", "assistant"):
                continue
            content = msg.get("content") or ""
            if not isinstance(content, str) or not content.strip():
                continue
            content = self._normalize_content(content)
            if role == "assistant":
                content = self._truncate_code_blocks(content)
            result.append({"role": role, "content": content})
        return result

    @staticmethod
    def _normalize_content(content: str) -> str:
        if not content:
            return ""
        stripped = content.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                from app.utils.content_parser import parse_content_for_llm
                return parse_content_for_llm(content) or content
            except Exception:
                return content
        return content

    @staticmethod
    def _truncate_code_blocks(content: str, max_block: int = 4000) -> str:
        code_re = re.compile(r"```(?:[a-zA-Z0-9_+\-]*)\n(.*?)```", re.DOTALL)

        def _shrink(m):
            inner = m.group(1)
            if len(inner) <= max_block:
                return m.group(0)
            head = inner[: int(max_block * 0.6)]
            tail = inner[-int(max_block * 0.4):]
            return "```\n" + head + "\n...[历史代码块已压缩]...\n" + tail + "\n```"

        return code_re.sub(_shrink, content)


code_service = CodeService()
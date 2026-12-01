"""对话主流程：context -> scheduler -> executor -> orchestrator。

本版改动（P1-2 动态 skill）
--------------------------
- _apply_task_profiles 不再写死 code_skill：
  · 按 decision.skill.name（cur_skill_name）从 skill_registry 动态取 skill 实例；
  · assembler 无场景命中（task.scene_id == ""）时，走 _fallback_code_skill 降级；
  · 取不到 skill 实例时，同样走 fallback。
- _fallback_code_skill 保持 code 专属语义：它处理的是"code bundle 无法场景化"的兜底，
  未来 PPT/Word 有自己的 fallback，此处不改。
- _skill_accepts 不再因 **kwargs 误判全支持，只认显式 named params（P0-2 保留）。
"""
from __future__ import annotations

import inspect
import json
import time
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Union

from app.application.conversation_service import conversation_service
from app.context.context_provider import context_provider
from app.context.conversation_orchestrator import conversation_orchestrator
from app.contracts.context import RequestContext
from app.contracts.result import Result, StreamResult, error_part
from app.contracts.scheduler import RoutingDecision
from app.core.gpu_lock import GPUResource, gpu_lock
from app.core.logger import logger
from app.core.token_recorder import token_recorder
from app.core.trace_context import get_trace_id, set_trace_context
from app.executor.executor import executor
from app.infrastructure.repositories.task_repo import task_repo
from app.scheduler.router_scheduler import router_scheduler


@dataclass
class ChatHandleResult:
    result: Union[Result, StreamResult]
    is_stream: bool
    ctx: RequestContext
    decision: Optional[RoutingDecision] = None
    session_id: str = ""


class ChatService:

    def __init__(self, scheduler=None):
        self.scheduler = scheduler or router_scheduler

    def handle(
        self,
        text: str,
        history: List[Dict],
        user_id: int,
        session_id: str,
        attachments: List[Dict] = None,
        flow_context: Optional[Dict] = None,
        want_stream: bool = False,
        client_id: str = "",
    ) -> ChatHandleResult:
        current_trace = get_trace_id()
        set_trace_context(trace_id=current_trace, session_id=session_id, user_id=user_id)
        start_ms = int(time.time() * 1000)

        with gpu_lock.lease(GPUResource.OLLAMA_CHAT, task="chat-service", timeout=600):
            if session_id and (
                not client_id
                or not conversation_service.exists_user_message_by_client_id(session_id, client_id)
            ):
                try:
                    conversation_service.save_message(
                        session_id, "user", text, client_id=client_id or None,
                    )
                except Exception as e:
                    logger.warning(f"[ChatService] 保存用户消息失败: {e}")

            if session_id and conversation_service.message_count(session_id) <= 1:
                try:
                    conversation_service.generate_title(session_id, text)
                except Exception:
                    pass

            ctx = context_provider.build(
                session_id=session_id,
                text=text,
                user_id=user_id,
                raw_attachments=attachments or [],
                flow_context=flow_context,
                want_stream=want_stream,
            )

            decision = self.scheduler.route(ctx)

            # 4.1 场景配置驱动：走 global_registry 查 assembler（按 skill 名）
            decision = self._apply_task_profiles(ctx, decision)

            if decision and decision.skill:
                result = executor.run(decision.skill, decision.kwargs, ctx)
            else:
                result = Result(parts=[error_part("无法识别意图")])

        ctx.params["_duration_ms"] = int(time.time() * 1000) - start_ms
        is_stream = isinstance(result, StreamResult)
        return ChatHandleResult(
            result=result,
            is_stream=is_stream,
            ctx=ctx,
            decision=decision,
            session_id=session_id,
        )

    # ------------------------------------------------------------------
    # 通用 task_profiles 入口：按当前 skill 名查 assembler，按 name 动态取 skill
    # ------------------------------------------------------------------
    def _apply_task_profiles(self, ctx: RequestContext, decision):
        from app.infrastructure.task_profiles import get_assembler

        bundle_id, code_att = self._extract_bundle(ctx)
        if not code_att:
            return decision

        cur_skill_name = getattr(getattr(decision, "skill", None), "name", "") if decision else ""
        if not cur_skill_name:
            logger.info("[TaskProfiles] decision.skill 为空，跳过场景装配")
            return decision

        assembler = get_assembler(cur_skill_name)
        if assembler is None:
            # P2 修复：只有当 cur_skill_name 属于代码域时才走 code fallback；
            # 非代码域 skill 未注册 assembler 时，原 decision 不动，
            # 避免"非 code skill + 带 code_bundle"被强切到 code skill。
            if self._is_code_skill(cur_skill_name):
                logger.info(
                    f"[TaskProfiles] skill={cur_skill_name} 未注册 assembler，走 code fallback"
                )
                return self._fallback_code_skill(ctx, decision, bundle_id, code_att)
            logger.info(
                f"[TaskProfiles] skill={cur_skill_name} 未注册 assembler 且非代码域，"
                f"保留原 decision"
            )
            return decision

        try:
            task = assembler.assemble(
                ctx.text, session_id=ctx.session_id, bundle_id=bundle_id,
            )
        except Exception as e:
            logger.warning(f"[TaskProfiles] assemble 失败，回退: {e}", exc_info=True)
            if self._is_code_skill(cur_skill_name):
                return self._fallback_code_skill(ctx, decision, bundle_id, code_att)
            return decision

        # 无场景命中：走 fallback（code 域）或保留原 decision（非 code 域）
        if not task.scene_id or task.profile is None:
            logger.info(
                f"[TaskProfiles] skill={cur_skill_name} 无场景命中，"
                f"{'走 code fallback' if self._is_code_skill(cur_skill_name) else '保留原 decision'}"
            )
            if self._is_code_skill(cur_skill_name):
                return self._fallback_code_skill(ctx, decision, bundle_id, code_att)
            return decision

        # 按 skill_name 从 registry 动态取 skill 实例
        try:
            from app.registry.skill_registry import registry as skill_registry
            target_skill = skill_registry.by_name(cur_skill_name)
        except Exception as e:
            logger.warning(f"[TaskProfiles] 从 registry 取 skill={cur_skill_name} 失败: {e}")
            target_skill = getattr(decision, "skill", None)

        if target_skill is None:
            logger.warning(
                f"[TaskProfiles] 无法按名找到 skill={cur_skill_name}，走 fallback"
            )
            if self._is_code_skill(cur_skill_name):
                return self._fallback_code_skill(ctx, decision, bundle_id, code_att)
            return decision

        injected = False
        if task.project_map:
            injected = self._inject_project_map(code_att, task.project_map)

        try:
            ctx.params["task_profiles_scene"] = task.scene_id
            ctx.params["task_profiles_skill"] = cur_skill_name
            ctx.params["task_profiles_model_params"] = dict(task.model_params or {})
            ctx.params["task_profiles_recall_debug"] = dict(task.recall_debug or {})
            ctx.params["task_profiles_method"] = task.method
        except Exception:
            pass

        accepts = self._skill_accepts(target_skill)

        requirement = ctx.text
        if not accepts["system_prompt"]:
            header = self._mode_header(task)
            if header:
                requirement = header + "\n\n【用户原文】\n" + ctx.text

        mp = dict(task.model_params or {})
        explicit_think = mp.pop("use_think", None)

        kwargs: Dict[str, Any] = {
            "requirement": requirement,
            "language": "",
            "use_think": explicit_think,
            "history": ctx.history or [],
            "attachments_obj": ctx.attachments,
            "session_id": ctx.session_id,
            "user_id": ctx.user_id,
            "scope": "all",
            "module_id": "",
        }
        if accepts["system_prompt"]:
            kwargs["system_prompt"] = task.system_prompt
        if accepts["project_map"]:
            kwargs["project_map"] = task.project_map or ""
        if accepts["model_params"]:
            kwargs["model_params"] = mp

        logger.info(
            f"[TaskProfiles] scene={task.scene_id} skill={cur_skill_name} "
            f"via={task.method} recall_mode={task.recall_debug.get('recall_mode')} "
            f"map_chars={task.recall_debug.get('map_chars')} "
            f"injected={injected} tpl_override={accepts['system_prompt']}"
        )

        if decision is not None:
            try:
                return replace(decision, skill=target_skill, kwargs=kwargs)
            except Exception:
                decision.skill = target_skill
                decision.kwargs = kwargs
                return decision
        return RoutingDecision(skill=target_skill, kwargs=kwargs)

    @staticmethod
    def _is_code_skill(name: str) -> bool:
        """判断 skill 名是否属于代码域（供 fallback 进入条件使用）。"""
        if not name:
            return False
        return name == "code_generate" or name.startswith("code_")

    # ------------------------- 辅助：读 code_bundle 附件 -------------------------
    @staticmethod
    def _extract_bundle(ctx: RequestContext):
        for a in (getattr(ctx, "attachments", None) or []):
            if isinstance(a, dict):
                t = a.get("type")
            else:
                t = getattr(a, "type", "")
            if t == "code_bundle":
                bid = None
                if isinstance(a, dict):
                    bid = a.get("file_id") or a.get("bundle_id")
                else:
                    bid = getattr(a, "file_id", None) or getattr(a, "bundle_id", None)
                return (str(bid) if bid else None), a
        return None, None

    # ------------------------- 辅助：写 project_map 进 code_text -------------------------
    @staticmethod
    def _inject_project_map(att: Any, project_map: str) -> bool:
        """把场景化召回结果写进 code_bundle 附件的 code_text（skill 读它当 project_map）。"""
        try:
            if isinstance(att, dict):
                att["code_text"] = project_map
                return True
            if hasattr(att, "code_text"):
                object.__setattr__(att, "code_text", project_map)
                return True
            inner = getattr(att, "attachment", None) or getattr(att, "data", None)
            if inner is not None and hasattr(inner, "code_text"):
                object.__setattr__(inner, "code_text", project_map)
                return True
        except Exception as e:
            logger.warning(f"[TaskProfiles] 注入 project_map 到 code_text 失败: {e}")
        return False

    # ------------------------- 辅助：探测 skill 可接受的入参（P0-2） -------------------------
    @staticmethod
    def _skill_accepts(code_skill) -> Dict[str, bool]:
        """探测 skill 是否显式声明 system_prompt / project_map / model_params。

        **kwargs 不视为"全支持"，只认显式 named params。
        """
        def probe(fn) -> set:
            try:
                sig = inspect.signature(fn)
            except (TypeError, ValueError):
                return set()
            names = set(sig.parameters.keys())
            return names - {"self", "cls", "kwargs", "args"}

        names: set = set()
        for attr in ("stream", "execute", "run", "handle"):
            fn = getattr(code_skill, attr, None)
            if callable(fn):
                names |= probe(fn)
        return {
            "system_prompt": "system_prompt" in names,
            "project_map": "project_map" in names,
            "model_params": ("model_params" in names) or ("params" in names),
        }

    # ------------------------- 辅助：场景任务指令头 -------------------------
    @staticmethod
    def _mode_header(task) -> str:
        prof = getattr(task, "profile", None)
        schema = getattr(prof, "output_schema", "answer") if prof else "answer"
        disp = getattr(prof, "display_name", task.scene_id) if prof else task.scene_id
        base = f"（本轮任务类型：{disp}）"
        if schema == "review":
            return (base + "这是分析/评述任务：请输出结论、评分区间、逐项评估与"
                    "按性价比排序的优化建议；严禁凭空生成或重写任何代码文件、"
                    "严禁输出完整类实现；只依据【工程概览】里真实存在的内容评价，"
                    "未覆盖处明确说明信息不足。")
        if schema == "patch":
            return (base + "这是修复/生成任务：请基于召回的代码片段输出完整可替换代码。")
        return (base + "这是代码问答任务：请基于召回的上下文直接、准确作答，不要臆造。")

    # ------------------------------------------------------------------
    # 兜底：assembler 不可用 / 无场景命中时，走旧版 code bundle 强制路由
    # 说明：这是 code bundle 专属兜底，未来 PPT/Word 有自己的 _fallback_xxx
    # ------------------------------------------------------------------
    @staticmethod
    def _has_code_bundle(ctx: RequestContext) -> bool:
        _bid, att = ChatService._extract_bundle(ctx)
        return att is not None

    def _fallback_code_skill(self, ctx: RequestContext, decision,
                             bundle_id: Optional[str], code_att) -> Any:
        """assembler 不可用 / 无场景命中时的兜底：显式 resolver 召回 + 强制路由 code_generate。"""
        try:
            from app.config.loader import config
            if not bool(config.get("code_bundle.force_code_skill", True)):
                return decision
        except Exception:
            pass

        if code_att is None:
            return decision

        cur_name = getattr(getattr(decision, "skill", None), "name", "") if decision else ""
        if cur_name == "code_generate":
            return decision

        try:
            from app.skills.code.skill import skill as code_skill
        except Exception as e:
            logger.warning(f"[ChatService] 加载 code skill 失败，沿用原路由: {e}")
            return decision

        # fallback 召回：assembler 不可用，由本方法显式调 resolver 并注入 code_text
        if bundle_id:
            try:
                from app.skills.code.bundle.resolver import code_bundle_resolver
                res = code_bundle_resolver.resolve(bundle_id, query=ctx.text)
                if res.status == "ok" and res.text:
                    self._inject_project_map(code_att, res.text)
                    logger.info(
                        f"[ChatService] fallback 召回注入 code_text "
                        f"bundle={bundle_id[:8]} chars={len(res.text)}"
                    )
                elif res.status != "ok":
                    logger.info(
                        f"[ChatService] fallback 召回 status={res.status}，"
                        f"不注入 code_text（由 skill 走 notice 分支）"
                    )
            except Exception as e:
                logger.warning(f"[ChatService] fallback 召回失败: {e}")

        try:
            kwargs = {
                "requirement": ctx.text,
                "language": "",
                "use_think": None,
                "history": ctx.history or [],
                "attachments_obj": ctx.attachments,
                "session_id": ctx.session_id,
                "user_id": ctx.user_id,
                "scope": "all",
                "module_id": "",
            }
            logger.info(
                f"[ChatService] 会话带 code_bundle（回退路径），强制路由 code_generate "
                f"（原 skill={cur_name or 'none'}）"
            )
            if decision is not None:
                try:
                    return replace(decision, skill=code_skill, kwargs=kwargs)
                except Exception:
                    decision.skill = code_skill
                    decision.kwargs = kwargs
                    return decision
            return RoutingDecision(skill=code_skill, kwargs=kwargs)
        except Exception as e:
            logger.warning(f"[ChatService] 强制 code skill 失败，沿用原路由: {e}")
            return decision

    # ------------------------------------------------------------------
    # finalize（落库 + orchestrator）：与原版一致，未改
    # ------------------------------------------------------------------
    def finalize(
        self,
        hr: ChatHandleResult,
        parts: List[dict],
        outputs: Optional[List[dict]] = None,
        full_text: str = "",
    ) -> int:
        duration_ms = hr.ctx.params.get("_duration_ms", 0)
        msg_id = 0

        try:
            token_stats = token_recorder.pop_trace_stats(get_trace_id()) or {}
            input_tokens = token_stats.get("input_tokens", 0) or 0
            output_tokens = token_stats.get("output_tokens", 0) or 0
            total_cost = token_stats.get("cost", 0.0) or 0.0

            if self._is_failure(parts):
                failure_parts = self._build_failure_parts(parts)
                content = json.dumps(failure_parts, ensure_ascii=False)
                message_type = "multi"
                outputs = []
                logger.info("[ChatService] 检测到失败，归一化落库")
            else:
                content = full_text if full_text else self._parts_to_content(parts)
                message_type = self._infer_type(parts)

            msg_id = conversation_service.save_assistant_message(
                session_id=hr.session_id,
                content=content,
                message_type=message_type,
                outputs=outputs,
                duration_ms=duration_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_cost=total_cost,
            )
            logger.info(f"[ChatService] 落库 msg_id={msg_id} type={message_type}")

            if msg_id and hr.result is not None and getattr(hr.result, "task_id", None):
                try:
                    task_repo.set_msg_id(hr.result.task_id, msg_id)
                except Exception as e:
                    logger.warning(f"[ChatService] 回写 task.msg_id 失败: {e}")
        except Exception as e:
            logger.error(f"[ChatService] 落库失败: {e}", exc_info=True)

        try:
            conversation_orchestrator.after_turn(
                hr.ctx,
                hr.decision,
                hr.decision.skill.name if hr.decision and hr.decision.skill else "",
            )
        except Exception as e:
            logger.warning(f"[ChatService] orchestrator 失败: {e}")

        return msg_id

    _ERR_PREFIX = "\u274c"
    _FAILURE_TEXT_PREFIXES = ("任务失败", "生成失败", "执行失败", "请求失败", "处理失败")

    @classmethod
    def _extract_error_message(cls, parts: List[dict]) -> Optional[str]:
        if not parts:
            return None

        for p in parts:
            if not isinstance(p, dict):
                continue
            ptype = p.get("type")
            if ptype == "error":
                return str(p.get("error") or p.get("content") or p.get("message") or "未知错误").strip()
            if p.get("is_error") or p.get("isError") or p.get("error"):
                return str(p.get("error") or p.get("content") or "未知错误").strip()
            if ptype == "text":
                c = str(p.get("content", "")).strip()
                if c.startswith(cls._ERR_PREFIX):
                    return c[len(cls._ERR_PREFIX):].strip() or "未知错误"

        text_parts = [p for p in parts if isinstance(p, dict) and p.get("type") == "text"]
        if len(parts) == 1 and len(text_parts) == 1:
            c = str(text_parts[0].get("content", "")).strip()
            for pref in cls._FAILURE_TEXT_PREFIXES:
                if c.startswith(pref):
                    return c
        return None

    @classmethod
    def _is_failure(cls, parts: List[dict]) -> bool:
        return cls._extract_error_message(parts) is not None

    @classmethod
    def _build_failure_parts(cls, parts: List[dict]) -> List[dict]:
        msg = cls._extract_error_message(parts) or "任务执行失败"
        if msg.startswith(cls._ERR_PREFIX):
            msg = msg[len(cls._ERR_PREFIX):].strip()
        if not msg.startswith("任务失败"):
            msg = f"任务失败：{msg}"
        return [{"type": "text", "content": msg}]

    @staticmethod
    def _parts_to_content(parts: List[dict]) -> str:
        return json.dumps(parts, ensure_ascii=False)

    @staticmethod
    def _infer_type(parts: List[dict]) -> str:
        types = {p.get("type") for p in parts}
        if "video" in types:
            return "video"
        if "image" in types:
            return "image"
        if "audio" in types:
            return "audio"
        if "card" in types:
            return "card"
        if len(parts) > 1:
            return "multi"
        return "text"


chat_service = ChatService()
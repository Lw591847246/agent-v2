"""CodeTaskAssembler：selector + registry + renderer + store/resolver 串成一次装配。

- store/resolver 是 code 特有的召回源；
- 用鸭子类型 + 全防御调用，签名不匹配处自动跳过；
- overview 手拼时 cls 取 name（P1-2 已修）。

本版改动（P1-1 配套）
--------------------
- assemble() 处理 sel.profile is None 的情况：返回 scene_id="" + profile=None 的
  空 AssembledTask，由 chat_service 走 fallback 降级，不再向上抛异常。

recall_mode:
  snippet -> resolver.resolve / store.recall 精准片段
  overview-> store.build_overview；缺则手拼工程概览
  hybrid  -> overview + 少量片段
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.core.logger import logger
from app.infrastructure.task_profiles import (
    AssembledTask, ProfileContext, SceneSelector, TaskProfile,
)
from app.infrastructure.task_profiles.renderer import PromptRenderer

_NL = chr(10)


class CodeTaskAssembler:
    def __init__(self, selector: SceneSelector, renderer: PromptRenderer,
                 store: Any = None, resolver: Any = None):
        self.selector = selector
        self.renderer = renderer
        self.store = store
        self.resolver = resolver

    # ---------- 会话 -> bundle ----------
    def _read_bundle_id(self, session_id: Optional[str]) -> Optional[str]:
        if not session_id or self.store is None:
            return None
        fn = getattr(self.store, "get_session_bundle", None)
        if callable(fn):
            try:
                return fn(session_id)
            except Exception:
                return None
        return None

    # ---------- 召回 ----------
    def _collect_snippets(self, bundle_id: str, question: str, top_k: int) -> str:
        if self.resolver is not None:
            fn = getattr(self.resolver, "resolve", None)
            if callable(fn):
                try:
                    res = fn(bundle_id, question, top_k=top_k)
                except TypeError:
                    try:
                        res = fn(bundle_id, question)
                    except Exception as e:
                        logger.warning(f"[CodeAssembler] resolver 降级调用失败: {e}")
                        res = None
                except Exception as e:
                    logger.warning(f"[CodeAssembler] resolver 调用失败: {e}")
                    res = None
                if res is None:
                    return ""
                if isinstance(res, str):
                    return res
                text = getattr(res, "text", "") or ""
                status = getattr(res, "status", "") or ""
                if status and status != "ok":
                    logger.info(f"[CodeAssembler] resolver status={status} 跳过片段召回")
                    return ""
                return text
        if self.store is not None:
            fn = getattr(self.store, "recall", None)
            if callable(fn):
                try:
                    hits = fn(bundle_id, question, top_k=top_k)
                except Exception:
                    return ""
                parts: List[str] = []
                for item in hits or []:
                    if isinstance(item, tuple) and len(item) == 2:
                        chunk, score = item
                    else:
                        chunk, score = item, 0
                    cfile = getattr(chunk, "file", "") or ""
                    content = getattr(chunk, "content", "") or ""
                    if content:
                        parts.append(f"--- {cfile} (score={score}) ---{_NL}{content}")
                return _NL.join(parts)
        return ""

    def _collect_overview(self, bundle_id: str) -> str:
        if self.store is not None:
            for name in ("build_overview", "project_overview", "overview"):
                fn = getattr(self.store, name, None)
                if callable(fn):
                    try:
                        return fn(bundle_id) or ""
                    except Exception:
                        continue
        # 兜底手拼：get_symbols -> 文件 + 类 + 函数签名
        symbols: List = []
        gfn = getattr(self.store, "get_symbols", None) if self.store else None
        if callable(gfn):
            try:
                symbols = gfn(bundle_id) or []
            except Exception:
                symbols = []

        lines: List[str] = []
        for s in symbols:
            if isinstance(s, dict):
                f = s.get("file") or s.get("relpath") or s.get("path") or ""
                funcs = s.get("functions") or []
                cls = s.get("classes") or []
            else:
                f = getattr(s, "file", "") or getattr(s, "relpath", "") or ""
                funcs = getattr(s, "functions", []) or []
                cls = getattr(s, "classes", []) or []
            head = "【文件】" + str(f)
            body: List[str] = []
            if cls:
                cls_names = [
                    (x.get("name") if isinstance(x, dict) else getattr(x, "name", ""))
                    for x in list(cls)[:12]
                ]
                cls_names = [n for n in cls_names if n]
                if cls_names:
                    body.append("  类: " + ", ".join(cls_names))
            if funcs:
                fn_names = [
                    (x.get("name") if isinstance(x, dict) else getattr(x, "name", ""))
                    for x in list(funcs)[:20]
                ]
                fn_names = [n for n in fn_names if n]
                if fn_names:
                    body.append("  函数: " + ", ".join(fn_names))
            lines.append(head + _NL + _NL.join(body))
        return _NL.join(lines)

    # ---------- 主入口 ----------
    def assemble(self, question: str, session_id: Optional[str] = None,
                 bundle_id: Optional[str] = None,
                 extra_context: Optional[Dict[str, Any]] = None) -> AssembledTask:
        if bundle_id is None:
            bundle_id = self._read_bundle_id(session_id)

        sel = self.selector.select(question)
        prof: Optional[TaskProfile] = sel.profile

        # P1-1 配套：无场景命中，返回空 task，由 chat_service 走 fallback
        if prof is None:
            logger.info(
                f"[CodeAssembler] 无场景命中 method={sel.method} "
                f"bundle={bundle_id[:8] if bundle_id else '-'}，返回空 task"
            )
            return AssembledTask(
                scene_id="", profile=None, method=sel.method,
                project_map="", system_prompt="", user_prompt=question,
                model_params={},
                recall_debug={"reason": "no_scene", "bundle_id": bundle_id},
            )

        budget = prof.context_budget_chars
        recall_debug = {"bundle_id": bundle_id, "recall_mode": prof.recall_mode}
        project_map = ""
        if bundle_id:
            if prof.recall_mode == "snippet":
                project_map = self._collect_snippets(bundle_id, question, prof.recall_top_k)
            elif prof.recall_mode == "overview":
                project_map = self._collect_overview(bundle_id)
            else:  # hybrid
                ov = self._collect_overview(bundle_id)
                sn = self._collect_snippets(
                    bundle_id, question, max(3, prof.recall_top_k // 2),
                )
                project_map = (ov + _NL + _NL + "--- 相关片段 ---" + _NL + sn).strip()
        if len(project_map) > budget:
            project_map = project_map[:budget]
        recall_debug["map_chars"] = len(project_map)

        pctx = ProfileContext(
            requirement=question,
            project_map=project_map or "（本轮未召回到代码上下文）",
            output_schema=prof.output_schema,
            display_name=prof.display_name,
            scene_id=prof.scene_id,
            extra=dict(extra_context or {}),
        )
        system_prompt = self.renderer.render(prof.prompt_template, pctx.to_dict())
        user_prompt = question

        return AssembledTask(
            scene_id=prof.scene_id,
            profile=prof,
            method=sel.method,
            project_map=project_map,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model_params=dict(prof.model_params),
            recall_debug=recall_debug,
        )
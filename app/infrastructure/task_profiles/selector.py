"""SceneSelector：规则优先、LLM 兜底、default_scene 最终兜底。

本版修复（P1-1）
----------------
- default_scene 改为 Optional[str] = None：通用层不再写死业务场景名（原默认 "arch_review"
  是 code 域的业务语义，泄漏到通用层）。
- select() 在 default_scene=None 或注册表无该场景时，返回 method="unclassified" 的
  SelectionResult（profile=None），由上层决定降级策略，不再 raise RuntimeError。
- 各 skill 自己的 bootstrap 显式传 default_scene（如 code skill 传 "arch_review"）。
"""
from __future__ import annotations

import re
from typing import Optional

from .contracts import SelectionResult, TaskProfile
from .registry import ProfileRegistry


class SceneSelector:
    def __init__(self, registry: ProfileRegistry,
                 default_scene: Optional[str] = None,
                 rule_conf_threshold: float = 2.0, llm_fn=None):
        self.registry = registry
        self.default_scene = default_scene
        self.rule_conf_threshold = rule_conf_threshold
        self.llm_fn = llm_fn

    def _score_rule(self, question: str, p: TaskProfile):
        s = p.signals
        q = question or ""
        if s.forbid_regex:
            for pat in s.forbid_regex:
                try:
                    if re.search(pat, q, re.IGNORECASE):
                        return (-1.0, True)
                except re.error:
                    continue
        score = 0.0
        ql = q.lower()
        for kw in s.keywords_any:
            if kw and kw.lower() in ql:
                score += 1.0
        if s.keywords_all:
            if all((k and k.lower() in ql) for k in s.keywords_all):
                score += 2.0
            else:
                score -= 2.0
        for pat in s.regex:
            try:
                if re.search(pat, q, re.IGNORECASE):
                    score += 1.5
            except re.error:
                continue
        return (score, False)

    def select_rule(self, question: str) -> SelectionResult:
        ranked = []
        for p in self.registry.list_enabled():
            sc, veto = self._score_rule(question, p)
            if veto:
                continue
            ranked.append((p, sc))
        ranked.sort(key=lambda x: (-x[1], x[0].priority, x[0].scene_id))
        top = [(p.scene_id, sc) for p, sc in ranked]
        if ranked and ranked[0][1] >= self.rule_conf_threshold:
            p, sc = ranked[0]
            return SelectionResult(p.scene_id, p, "rule", sc, top)
        return SelectionResult("", None, "rule", 0.0, top)

    def select_llm(self, question: str) -> SelectionResult:
        if not self.llm_fn:
            return SelectionResult("", None, "llm", 0.0)
        catalog = []
        sep = chr(10)
        for p in self.registry.list_enabled():
            line = "- %s | %s | %s" % (p.scene_id, p.display_name, p.description)
            if p.signals.examples:
                line += " | 例：" + " / ".join(p.signals.examples[:2])
            catalog.append(line)
        catalog_text = sep.join(catalog)
        try:
            out = self.llm_fn(question, catalog_text) or {}
            sid = (out.get("scene_id") or "").strip()
        except Exception:
            sid = ""
        prof = self.registry.get(sid) if sid else None
        if prof:
            return SelectionResult(prof.scene_id, prof, "llm", 1.0)
        return SelectionResult("", None, "llm", 0.0)

    def select(self, question: str) -> SelectionResult:
        # 1. 规则命中
        r = self.select_rule(question)
        if r.profile is not None:
            return r
        # 2. LLM 命中
        l = self.select_llm(question)
        if l.profile is not None:
            return l
        # 3. default_scene 兜底（P1-1：None 时不抛错，返回 unclassified）
        if self.default_scene:
            prof = self.registry.get(self.default_scene)
            if prof is not None:
                return SelectionResult(prof.scene_id, prof, "fallback", 0.0, r.top)
        # 无 default_scene 或注册表缺该场景：返回空 SelectionResult，由上层处理
        return SelectionResult("", None, "unclassified", 0.0, r.top)
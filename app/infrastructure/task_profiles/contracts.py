"""通用 task_profiles 契约：只承载字段结构，不感知业务。

- TaskProfile / Signals：一个"场景"的声明式描述
- SelectionResult：selector 的输出
- ProfileContext：渲染模板的上下文
- AssembledTask：assembler 的输出（各 skill 的 assembler 都构造这个类型）

本版改动（P1-1 配套）
--------------------
- AssembledTask.profile 改为 Optional[TaskProfile]：支持"无场景命中"状态
  （scene_id="" + profile=None + method="unclassified"），由上层（chat_service）
  决定降级策略，不再要求 assembler 必须选出一个场景。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


@dataclass
class Signals:
    """命中信号（规则模式用）。全部可选，缺省表示不约束。"""
    keywords_any: List[str] = field(default_factory=list)
    keywords_all: List[str] = field(default_factory=list)
    regex: List[str] = field(default_factory=list)
    forbid_regex: List[str] = field(default_factory=list)
    examples: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "Signals":
        d = d or {}
        return cls(
            keywords_any=list(d.get("keywords_any") or []),
            keywords_all=list(d.get("keywords_all") or []),
            regex=list(d.get("regex") or []),
            forbid_regex=list(d.get("forbid_regex") or []),
            examples=list(d.get("examples") or []),
        )


@dataclass
class TaskProfile:
    scene_id: str
    display_name: str
    description: str
    recall_mode: str = "snippet"          # snippet | overview | hybrid
    context_budget_chars: int = 6000
    recall_top_k: int = 8
    prompt_template: str = "default.txt"
    output_schema: str = "answer"         # patch | review | answer
    model_params: Dict[str, Any] = field(default_factory=dict)
    signals: Signals = field(default_factory=Signals)
    enabled: bool = True
    priority: int = 100
    skill: str = ""                       # 归属 skill 名（可选，用于未来分组）

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TaskProfile":
        return cls(
            scene_id=str(d["scene_id"]),
            display_name=str(d.get("display_name") or d["scene_id"]),
            description=str(d.get("description") or ""),
            recall_mode=str(d.get("recall_mode") or "snippet"),
            context_budget_chars=int(d.get("context_budget_chars") or 6000),
            recall_top_k=int(d.get("recall_top_k") or 8),
            prompt_template=str(d.get("prompt_template") or "default.txt"),
            output_schema=str(d.get("output_schema") or "answer"),
            model_params=dict(d.get("model_params") or {}),
            signals=Signals.from_dict(d.get("signals")),
            enabled=bool(d.get("enabled", True)),
            priority=int(d.get("priority") or 100),
            skill=str(d.get("skill") or ""),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SelectionResult:
    scene_id: str
    profile: Optional[TaskProfile]
    method: str                    # rule | llm | fallback | unclassified
    score: float = 0.0
    top: List[tuple] = field(default_factory=list)

    def __repr__(self):
        return "Selection(%s via %s score=%.2f top=%s)" % (
            self.scene_id, self.method, self.score, self.top[:3])


@dataclass
class ProfileContext:
    """渲染模板的上下文。assembler 会往 extra 里塞业务特有字段。"""
    requirement: str = ""
    project_map: str = ""
    output_schema: str = "answer"
    display_name: str = ""
    scene_id: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "requirement": self.requirement,
            "project_map": self.project_map,
            "output_schema": self.output_schema,
            "display_name": self.display_name,
            "scene_id": self.scene_id,
        }
        d.update(self.extra or {})
        return d


@dataclass
class AssembledTask:
    """assembler 的输出：场景化 prompt + 召回上下文 + 模型参数。

    P1-1 配套：profile 可为 None（无场景命中），此时 scene_id=""、method="unclassified"，
    调用方（chat_service）据此决定走 fallback 降级，而不是被 assembler 抛异常卡住。
    """
    scene_id: str
    profile: Optional[TaskProfile]
    method: str
    project_map: str
    system_prompt: str
    user_prompt: str
    model_params: Dict[str, Any] = field(default_factory=dict)
    recall_debug: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        """无场景命中（供 chat_service 判断是否走 fallback）。"""
        return not self.scene_id or self.profile is None
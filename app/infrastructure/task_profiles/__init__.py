"""task_profiles 通用抽象层：不感知任何业务 skill 语义。

业务差异化通过两个方式注入：
1. 各 skill 在自己的 task_profiles/ 目录放 profiles（YAML）和 templates；
2. 各 skill 在自己的 bootstrap 里注册一个 assembler 到 global_registry。
"""
from .contracts import (
    TaskProfile, Signals, AssembledTask, ProfileContext, SelectionResult,
)
from .registry import (
    ProfileProvider, YamlProfileProvider, MysqlProfileProvider,
    ProfileRegistry, build_registry,
)
from .selector import SceneSelector
from .renderer import PromptRenderer
from .global_registry import (
    register_assembler, unregister_assembler, get_assembler,
    list_registered_skills, clear_assemblers,
)

__all__ = [
    "TaskProfile", "Signals", "AssembledTask", "ProfileContext", "SelectionResult",
    "ProfileProvider", "YamlProfileProvider", "MysqlProfileProvider",
    "ProfileRegistry", "build_registry",
    "SceneSelector", "PromptRenderer",
    "register_assembler", "unregister_assembler", "get_assembler",
    "list_registered_skills", "clear_assemblers",
]
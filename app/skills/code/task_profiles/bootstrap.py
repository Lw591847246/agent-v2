"""code skill 的 task_profiles 装配入口：构建 assembler 并注册到 global_registry。

本版改动（P1 修正）
------------------
- default_scene 从 "arch_review" 改为 "code_qa"：
  arch_review 输出长篇结构化评述，误判代价大；code_qa 输出普通问答，误判危害小，
  更适合作为"规则不命中 + 无 llm_fn"时的保守兜底。
"""
from __future__ import annotations

import os
from typing import Any, Optional

from app.core.logger import logger
from app.infrastructure.task_profiles import (
    build_registry, SceneSelector, PromptRenderer,
    register_assembler, unregister_assembler,
)
from .assembler import CodeTaskAssembler

SKILL_NAME = "code_generate"
_HERE = os.path.dirname(os.path.abspath(__file__))


def init_code_task_profiles(
    store: Any = None,
    resolver: Any = None,
    mysql_connection: Any = None,
    mysql_dsn: Optional[str] = None,
    config_dir: Optional[str] = None,
    templates_dir: Optional[str] = None,
    default_scene: str = "code_qa",        # ← P1 修正：从 arch_review 改为 code_qa
    rule_conf_threshold: float = 2.0,
    llm_fn: Any = None,
) -> bool:
    """启动时调用一次：构建 code 的 assembler 并注册到 global_registry。"""
    try:
        if config_dir is None:
            config_dir = os.path.join(_HERE, "profiles")
        if templates_dir is None:
            templates_dir = os.path.join(_HERE, "templates")

        registry = build_registry(
            mysql_connection=mysql_connection,
            mysql_dsn=mysql_dsn,
            config_dir=config_dir,
        )
        selector = SceneSelector(
            registry,
            default_scene=default_scene,
            rule_conf_threshold=rule_conf_threshold,
            llm_fn=llm_fn,
        )
        renderer = PromptRenderer(template_dir=templates_dir)
        assembler = CodeTaskAssembler(
            selector=selector, renderer=renderer, store=store, resolver=resolver,
        )
        register_assembler(SKILL_NAME, assembler)
        scenes = [p.scene_id for p in registry.list_enabled()]
        logger.info(
            f"[CodeTaskProfiles] 装配完成 skill={SKILL_NAME} "
            f"config_dir={config_dir} templates_dir={templates_dir} "
            f"default_scene={default_scene} 启用场景={scenes}"
        )
        if default_scene not in scenes and scenes:
            logger.warning(
                f"[CodeTaskProfiles] default_scene={default_scene} 不在启用场景内，"
                f"兜底会失败；请补该 profile 或改 default_scene"
            )
        return True
    except Exception as e:
        logger.warning(f"[CodeTaskProfiles] 装配失败，回退旧版强制路由: {e}", exc_info=True)
        return False


def shutdown_code_task_profiles() -> None:
    """对称清理。"""
    try:
        unregister_assembler(SKILL_NAME)
    except Exception:
        pass
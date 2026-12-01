"""code skill 的场景配置层。

通用抽象在 app.infrastructure.task_profiles，本包放 code 专属的 assembler 与配置。
"""
from .assembler import CodeTaskAssembler
from .bootstrap import init_code_task_profiles, shutdown_code_task_profiles

__all__ = ["CodeTaskAssembler", "init_code_task_profiles", "shutdown_code_task_profiles"]
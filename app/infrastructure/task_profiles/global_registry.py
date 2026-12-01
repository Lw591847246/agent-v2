"""全局 assembler 注册表：skill_name -> assembler 实例。

- 各 skill 的 task_profiles/bootstrap.py 启动时注册自己的 assembler；
- chat_service 按当前 skill 名查 assembler；
- 未来新增 PPT/Word 场景化，只需在自己的 bootstrap 里注册，chat_service 不改。
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

_assemblers: Dict[str, Any] = {}
_lock = threading.RLock()


def register_assembler(skill_name: str, assembler: Any) -> None:
    if not skill_name:
        raise ValueError("skill_name 不能为空")
    with _lock:
        _assemblers[skill_name] = assembler


def unregister_assembler(skill_name: str) -> None:
    if not skill_name:
        return
    with _lock:
        _assemblers.pop(skill_name, None)


def get_assembler(skill_name: str) -> Optional[Any]:
    if not skill_name:
        return None
    with _lock:
        return _assemblers.get(skill_name)


def list_registered_skills() -> List[str]:
    with _lock:
        return sorted(_assemblers.keys())


def clear_assemblers() -> None:
    with _lock:
        _assemblers.clear()
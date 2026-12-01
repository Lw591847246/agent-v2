# app/infrastructure/scanning/registry.py

"""Adapter 注册表：按优先级选择适配器。"""

from __future__ import annotations

from typing import Dict, List, Optional

from app.core.logger import logger
from app.infrastructure.scanning.base import DocumentAdapter
from app.infrastructure.scanning.contracts import FileRecord


class AdapterRegistry:
    def __init__(self):
        self._adapters: Dict[str, DocumentAdapter] = {}

    def register(self, adapter: DocumentAdapter) -> None:
        if not adapter.name:
            raise ValueError("adapter.name 不能为空")
        self._adapters[adapter.name] = adapter
        logger.info(f"[Scanning] 注册 adapter={adapter.name}")

    def get(self, name: str) -> Optional[DocumentAdapter]:
        return self._adapters.get(name)

    def pick(self, file: FileRecord) -> Optional[DocumentAdapter]:
        """按 priority 从低到高选第一个 supports 的 adapter。"""
        for a in sorted(self._adapters.values(), key=lambda x: x.priority):
            try:
                if a.supports(file):
                    return a
            except Exception as e:
                logger.warning(f"[Scanning] adapter={a.name} supports 异常: {e}")
        return None

    def all(self) -> List[DocumentAdapter]:
        return list(self._adapters.values())


adapter_registry = AdapterRegistry()


def _bootstrap_default_adapters() -> None:
    from app.infrastructure.scanning.adapters.text import TextAdapter
    adapter_registry.register(TextAdapter())


_bootstrap_default_adapters()
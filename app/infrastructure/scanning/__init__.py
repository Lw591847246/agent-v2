# app/infrastructure/scanning/__init__.py
from app.infrastructure.scanning.base import DocumentAdapter
from app.infrastructure.scanning.registry import adapter_registry
from app.infrastructure.scanning.scanner import MapReduceScanner

__all__ = ["DocumentAdapter", "adapter_registry", "MapReduceScanner"]
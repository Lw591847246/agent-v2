# app/infrastructure/scanning/chunkers/__init__.py
from app.infrastructure.scanning.chunkers.window import window_chunk

__all__ = ["window_chunk"]
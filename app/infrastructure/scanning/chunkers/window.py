# app/infrastructure/scanning/chunkers/window.py
"""通用行窗口切片：按 token 估算聚行，留 overlap 行回退。"""
from __future__ import annotations

from typing import List

from app.infrastructure.scanning.contracts import DocumentChunk, FileRecord


def _estimate_tokens(text: str, ratio: int = 3) -> int:
    return max(1, len(text or "") // max(1, ratio))


def window_chunk(
    file: FileRecord,
    text: str,
    *,
    max_tokens: int = 1200,
    overlap_tokens: int = 120,
    token_est_ratio: int = 3,
) -> List[DocumentChunk]:
    lines = text.splitlines()
    if not lines:
        return []
    chunks: List[DocumentChunk] = []
    start = 0
    idx = 0
    while start < len(lines):
        buf: List[str] = []
        end = start
        while end < len(lines):
            buf.append(lines[end])
            if _estimate_tokens("\n".join(buf), token_est_ratio) >= max_tokens:
                break
            end += 1
        end = min(end, len(lines) - 1)
        body = "\n".join(lines[start:end + 1])
        if body.strip():
            chunks.append(DocumentChunk(
                chunk_id=f"{file.relpath}:{idx}",
                file=file.relpath,
                category=file.category,
                language=file.language,
                start_line=start + 1,
                end_line=end + 1,
                content=body,
                token_est=_estimate_tokens(body, token_est_ratio),
            ))
            idx += 1
        if end >= len(lines) - 1:
            break
        back = max(1, overlap_tokens // max(1, token_est_ratio * 20))
        start = max(start + 1, end - back + 1)
    return chunks
# app/skills/code/bundle/validation.py
from __future__ import annotations

import re
from pathlib import PurePosixPath

from app.core.exceptions import BadRequestException
from app.utils.redact import redact_text


IGNORED_DIRS = {
    ".git", "__pycache__", "venv", ".venv", "node_modules", ".idea", ".vscode",
    "dist", "build", ".eggs", ".tox", ".mypy_cache", ".pytest_cache", "htmlcov",
    "logs", "data",
}
IGNORED_SUFFIXES = {
    ".pyc", ".pyo", ".so", ".dll", ".dylib", ".exe", ".bin", ".zip", ".tar",
    ".gz", ".7z", ".rar", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
    ".mp4", ".mp3", ".wav", ".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls",
    ".xlsx", ".sqlite", ".db", ".lock",
}
SECRET_NAME_RE = re.compile(
    r"(^\.env|secret|credential|password|passwd|private[_-]?key|id_rsa|token)", re.I
)
SECRET_CONTENT_RE = re.compile(
    r"(API[_-]?KEY|SECRET[_-]?KEY|ACCESS[_-]?TOKEN|PRIVATE[_-]?KEY)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,}",
    re.I,
)

_CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".vue", ".java", ".go", ".rs",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".php", ".rb", ".sh", ".sql",
}
_TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".csv", ".rst",
}
_DOC_EXTS = {".docx", ".pdf", ".pptx", ".xlsx", ".doc", ".ppt", ".xls"}


def normalize_relpath(raw: str) -> str:
    s = (raw or "").replace("\\", "/").strip().lstrip("/")
    if not s or "\x00" in s:
        raise BadRequestException("非法文件路径")
    p = PurePosixPath(s)
    if p.is_absolute() or any(part in ("..", "") for part in p.parts):
        raise BadRequestException("非法文件路径")
    return str(p)


def classify(relpath: str, content: bytes | None = None) -> tuple[str, str, str]:
    """返回 (category, language, skip_reason)。skip_reason 非空即跳过。"""
    p = PurePosixPath(relpath)
    if any(part in IGNORED_DIRS for part in p.parts[:-1]):
        return "binary", "", "ignored_dir"
    ext = p.suffix.lower()
    if ext in IGNORED_SUFFIXES:
        return ("doc" if ext in _DOC_EXTS else "binary"), "", ("doc_unsupported" if ext in _DOC_EXTS else "ignored_ext")
    if SECRET_NAME_RE.search(p.name):
        return "binary", "", "secret_name"
    if content is not None and b"\x00" in content[:8192]:
        return "binary", "", "binary"
    if ext in _CODE_EXTS:
        return "code", _lang_of(ext), ""
    if ext in _TEXT_EXTS:
        return "text", "text", ""
    if ext in _DOC_EXTS:
        return "doc", ext.lstrip("."), "doc_unsupported"
    return "text", "text", ""


def _lang_of(ext: str) -> str:
    return {
        ".py": "python", ".js": "javascript", ".ts": "typescript",
        ".tsx": "tsx", ".jsx": "jsx", ".vue": "vue", ".java": "java",
        ".go": "go", ".rs": "rust", ".c": "c", ".h": "c", ".cpp": "cpp",
        ".hpp": "cpp", ".cs": "csharp", ".php": "php", ".rb": "ruby",
        ".sh": "shell", ".sql": "sql",
    }.get(ext, "text")


# def redact_secrets(text: str) -> str:
#     return SECRET_CONTENT_RE.sub(lambda m: m.group(0).split("=")[0] + "=***", text)
def redact_secrets(text: str) -> str:
    return redact_text(text)


def estimate_tokens(text: str, ratio: int = 3) -> int:
    return max(1, len(text or "") // max(1, int(ratio)))
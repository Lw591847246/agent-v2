# app/skills/code/bundle/symbol_index.py
"""静态符号索引：用 Python 原生 ast + 正则，毫秒级抽取代码骨架，替代 LLM mapping。

设计目标
--------
- 上传阶段不碰任何 LLM：解析 1000 个文件通常 1~3 秒，相比逐块 LLM 的数十分钟是数量级飞跃；
- 产物是结构化"代码地图"原料：每个文件的类 / 函数 / 方法 / import 依赖；
- Python 用 ast 精确抽取；前端(JS/TS/JSX/Vue)用正则兜底；其余语言只做轻量行扫描。
- 任意文件解析失败都【静默退化】为空索引，绝不让扫描整体失败。

返回的统一结构（dict，便于直接 JSON 落 Redis）::

    {
      "file": "app/store.py",
      "language": "python",
      "module_doc": "首行模块 docstring，截断 200",
      "classes":   [{"name": str, "line": int, "methods": [str]}],
      "functions": [{"name": str, "line": int, "args": [str]}],
      "imports":   [str],
      "loc": int,
    }
"""
from __future__ import annotations

import ast
import re
from typing import Dict, List

_JS_IMP_RE = re.compile(
    r"""^\s*import\s+(?:type\s+)?(?:[*{][^}]*[}]?\s*from\s+)?['"]([^'"]+)['"]""", re.M)
_JS_DYN_RE = re.compile(r"""import\(\s*['"]([^'"]+)['"]\s*\)""")
_JS_FN_RE = re.compile(r"(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)")
_JS_CLASS_RE = re.compile(r"(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
_JS_ARROW_RE = re.compile(
    r"(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>")
_JS_IFACE_RE = re.compile(r"(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][\w$]*)")

_PY = (".py",)
_JS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue")


def _norm(relpath: str) -> str:
    return (relpath or "").replace("\\", "/").lstrip("/")


def _empty(relpath: str, language: str, text: str = "") -> Dict:
    return {
        "file": relpath, "language": language, "module_doc": "",
        "classes": [], "functions": [], "imports": [],
        "loc": text.count("\n") + 1 if text else 0,
    }


def _py_index(relpath: str, text: str) -> Dict:
    out = _empty(relpath, "python", text)
    try:
        tree = ast.parse(text)
    except Exception:
        # 语法错误：退化为按行扫 import，仍尽量留依赖信息
        for m in re.finditer(r"^\s*(?:from\s+([\w\.]+)\s+import|import\s+([\w\.]+))", text, re.M):
            out["imports"].append(m.group(1) or m.group(2))
        return out

    doc = ast.get_docstring(tree)
    if doc:
        out["module_doc"] = doc.strip()[:200]

    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                out["imports"].append(a.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                out["imports"].append(node.module)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out["functions"].append({
                "name": node.name,
                "line": node.lineno,
                "args": [a.arg for a in node.args.args if a.arg not in ("self", "cls")],
            })
        elif isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body
                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            out["classes"].append({
                "name": node.name, "line": node.lineno, "methods": methods,
            })
    return out


def _js_index(relpath: str, text: str) -> Dict:
    low = relpath.lower()
    if low.endswith(".vue"):
        language = "vue"
    elif low.endswith((".ts", ".tsx")):
        language = "ts"
    else:
        language = "js"
    out = _empty(relpath, language, text)

    for rx, sink in (
        (_JS_IMP_RE, lambda g: out["imports"].append(g)),
        (_JS_DYN_RE, lambda g: out["imports"].append(g)),
    ):
        for m in rx.finditer(text):
            sink(m.group(1))

    def _line(pos: int) -> int:
        return text.count("\n", 0, pos) + 1

    seen = set()
    for rx, kind in ((_JS_FN_RE, "f"), (_JS_ARROW_RE, "f"),
                     (_JS_CLASS_RE, "c"), (_JS_IFACE_RE, "c")):
        for m in rx.finditer(text):
            name = m.group(1)
            if name in seen:
                continue
            seen.add(name)
            item = {"name": name, "line": _line(m.start())}
            if kind == "f":
                out["functions"].append(item)
            else:
                out["classes"].append(item)
    return out


def build(relpath: str, text: str) -> Dict:
    """入口：按扩展名分派抽取器；未知语言返回空骨架（仍含 loc，便于统计）。"""
    rel = _norm(relpath)
    if not text:
        return _empty(rel, "other")
    if rel.lower().endswith(_PY):
        return _py_index(rel, text)
    if rel.lower().endswith(_JS):
        return _js_index(rel, text)
    return _empty(rel, "other", text)


def collect_symbols(indexes: List[Dict]) -> Dict[str, List[str]]:
    """由符号索引列表构建反向索引：symbol(小写) -> 命中的文件列表。

    涵盖类名、类方法名、函数名——修 bug 时可按报错里的标识符反查候选文件。
    """
    rev: Dict[str, set] = {}
    for idx in indexes:
        f = idx.get("file") or ""
        names = [x["name"] for x in idx.get("functions", [])]
        for c in idx.get("classes", []):
            names.append(c.get("name", ""))
            names.extend(c.get("methods", []))
        for n in names:
            if not n:
                continue
            rev.setdefault(n.lower(), set()).add(f)
    return {k: sorted(v) for k, v in rev.items()}


def dependency_edges(indexes: List[Dict], known_modules: Dict[str, str]) -> List[Dict]:
    """把每个文件的 import 解析成依赖边：{from, to, resolved}。

    known_modules: 模块点分名 -> bundle 内文件相对路径（用于把 import 落地到具体文件）。
    """
    edges: List[Dict] = []
    for idx in indexes:
        f = idx.get("file") or ""
        for imp in idx.get("imports", []):
            edge = {"from": f, "to": imp, "resolved": known_modules.get(imp, "")}
            edges.append(edge)
    return edges

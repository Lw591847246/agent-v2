# tests/conftest.py
"""
分层验收测试的公共桩（Stub）与夹具。
提供 FakeStore / FakeResolver / make_assembler 等，
让 test_01 / test_02 / test_03 在隔离环境下运行，不依赖真实 Redis / MySQL / 索引。
"""
import os
import sys
import types
import pytest

# ── 路径注入：兼容 pytest --import-mode=importlib ──────────────────────
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.join(_TESTS_DIR, "..")
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# ── 内置场景配置目录（YAML 兜底，测试环境自给自足） ────────────────────
_TEST_PROFILE_DIR = os.path.join(
    _PROJECT_ROOT, "app", "task_profiles", "config", "task_profiles"
)


# ═══════════════════════════════════════════════════════════════════════
#  FakeStore：模拟工程地图存储（bundle 的符号索引）
# ═══════════════════════════════════════════════════════════════════════
class FakeStore:
    """
    模拟 CodeBundleStore。
    - bundles: {bundle_id: {"symbols": [...], "overview": str}}
    - 支持 dict 形态和对象形态的 symbol，覆盖真实项目里 DocumentChunk 类型漂移的情况。
    """

    def __init__(self, bundles=None):
        self._bundles = bundles or {}

    def get_symbols(self, bundle_id):
        bundle = self._bundles.get(bundle_id, {})
        return bundle.get("symbols", [])

    def build_overview(self, bundle_id):
        bundle = self._bundles.get(bundle_id, {})
        return bundle.get("overview", "")

    def get_snippet(self, bundle_id, symbol_name):
        bundle = self._bundles.get(bundle_id, {})
        for sym in bundle.get("symbols", []):
            name = sym.get("name") if isinstance(sym, dict) else getattr(sym, "name", "")
            if name == symbol_name:
                return sym.get("code") if isinstance(sym, dict) else getattr(sym, "code", "")
        return ""


# ═══════════════════════════════════════════════════════════════════════
#  FakeResolver：模拟场景选择器的依赖解析
# ═══════════════════════════════════════════════════════════════════════
class FakeResolver:
    """
    模拟 SceneResolver，提供 recall_mode 和 context_budget_chars。
    """

    def __init__(self, recall_mode="overview", context_budget_chars=4000):
        self._recall_mode = recall_mode
        self._budget = context_budget_chars

    def resolve(self, profile):
        return types.SimpleNamespace(
            recall_mode=getattr(profile, "recall_mode", self._recall_mode),
            context_budget_chars=getattr(profile, "context_budget_chars", self._budget),
        )


# ═══════════════════════════════════════════════════════════════════════
#  make_assembler：构造一个带 FakeStore 的 CodeTaskAssembler
# ═══════════════════════════════════════════════════════════════════════
def make_assembler(bundle_id="B1", overview="", snippet="", symbols=None):
    """
    构造 CodeTaskAssembler 实例，注入 FakeStore。
    - overview: build_overview 的返回值
    - snippet:  预留，当前 assembler 走 get_symbols 手拼
    - symbols:  自定义符号列表（dict 或对象形态）
    """
    from app.infrastructure.task_profiles.registry import build_registry
    from app.infrastructure.task_profiles import CodeTaskAssembler

    # ★ 修复点：传入 config_dir，让 build_registry 从内置 YAML 加载场景
    reg = build_registry(config_dir=_TEST_PROFILE_DIR)

    store_bundles = {
        bundle_id: {
            "symbols": symbols if symbols is not None else [
                {"name": "main", "code": "def main(): pass", "file": "main.py"},
                {"name": "helper", "code": "def helper(): return 1", "file": "utils.py"},
            ],
            "overview": overview,
        }
    }
    fake_store = FakeStore(store_bundles)
    fake_resolver = FakeResolver()

    assembler = CodeTaskAssembler(
        registry=reg,
        store=fake_store,
        resolver=fake_resolver,
    )
    return assembler


# ═══════════════════════════════════════════════════════════════════════
#  辅助：构造 code_bundle 附件（三种形态）
# ═══════════════════════════════════════════════════════════════════════
def make_code_bundle_dict(bundle_id="B1", code_text=""):
    """dict 形态的 code_bundle 附件。"""
    return {
        "type": "code_bundle",
        "bundle_id": bundle_id,
        "code_text": code_text,
    }


def make_code_bundle_object(bundle_id="B1", code_text=""):
    """对象形态的 code_bundle 附件（模拟 Pydantic model）。"""
    return types.SimpleNamespace(
        type="code_bundle",
        bundle_id=bundle_id,
        code_text=code_text,
    )


def make_code_bundle_nested(bundle_id="B1", code_text=""):
    """嵌套 dict 形态（附件嵌在 metadata 里）。"""
    return {
        "type": "code_bundle",
        "metadata": {
            "bundle_id": bundle_id,
            "code_text": code_text,
        },
    }


# ═══════════════════════════════════════════════════════════════════════
#  Pytest Fixtures
# ═══════════════════════════════════════════════════════════════════════
@pytest.fixture
def fake_store():
    """提供一个空的 FakeStore，测试用例可自行填充。"""
    return FakeStore()


@pytest.fixture
def sample_symbols():
    """一组标准测试符号（dict 形态）。"""
    return [
        {"name": "app", "code": "class App:\n    pass", "file": "app.py"},
        {"name": "run", "code": "def run():\n    App()", "file": "main.py"},
        {"name": "config", "code": "DEBUG = True", "file": "config.py"},
    ]


@pytest.fixture
def sample_symbols_obj(sample_symbols):
    """同一组符号，对象形态（模拟 DocumentChunk）。"""
    return [types.SimpleNamespace(**s) for s in sample_symbols]
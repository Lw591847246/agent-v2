# app/skills/code/bundle/config.py
from __future__ import annotations

from app.config.loader import config


def _get(key: str, default):
    try:
        return config.get(key, default)
    except Exception:
        return default


class CodeBundleConfig:
    # ---------- 上传 / 体量 ----------
    @property
    def max_total_mb(self) -> int:
        return int(_get("code.bundle_max_total_mb", 200))

    @property
    def max_file_mb(self) -> int:
        return int(_get("code.bundle_max_file_mb", 2))

    @property
    def max_files(self) -> int:
        return int(_get("code.bundle_max_files", 3000))

    @property
    def upload_batch_files(self) -> int:
        return int(_get("code.bundle_upload_batch_files", 30))

    # ---------- 切片 ----------
    @property
    def code_chunk_tokens(self) -> int:
        return int(_get("code_scan.chunk_tokens", 1200))

    @property
    def code_chunk_overlap_tokens(self) -> int:
        return int(_get("code_scan.chunk_overlap_tokens", 120))

    # ---------- LLM 路径（静态索引关闭时使用） ----------
    @property
    def map_model(self) -> str:
        return str(_get("code_scan.map_model", "code_fast"))

    @property
    def reduce_model(self) -> str:
        return str(_get("code_scan.reduce_model", "code_think"))

    @property
    def map_max_tokens(self) -> int:
        return int(_get("code_scan.map_max_tokens", 800))

    @property
    def reduce_max_tokens(self) -> int:
        return int(_get("code_scan.reduce_max_tokens", 2000))

    @property
    def reduce_input_max_tokens(self) -> int:
        return int(_get("code_scan.reduce_input_max_tokens", 6000))

    @property
    def retry(self) -> int:
        return int(_get("code_scan.retry", 2))

    @property
    def token_est_ratio(self) -> int:
        return int(_get("code_scan.token_est_ratio", 3))

    @property
    def yield_sleep_ms(self) -> int:
        return int(_get("code_scan.yield_sleep_ms", 150))

    @property
    def project_map_max_tokens(self) -> int:
        return int(_get("code.project_map_max_tokens", 12000))

    @property
    def slices_max_tokens(self) -> int:
        return int(_get("code.code_slices_max_tokens", 6000))

    # ---------- 静态索引起步方案 ----------
    @property
    def use_static_index(self) -> bool:
        """True=上传秒级建静态索引、修 bug 走召回（默认）；False=退回 LLM MapReduce。"""
        v = _get("code_scan.use_static_index", True)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)

    @property
    def recall_top_files(self) -> int:
        return int(_get("code.recall_top_files", 6))

    @property
    def recall_max_tokens(self) -> int:
        return int(_get("code.recall_max_tokens", 6000))

    # ---------- ⭐ 召回权重（统一） ----------
    @property
    def recall_weights(self) -> dict:
        """召回打分权重，store.recall 与 resolver.rank_files 共用。

        语义：
          path     —— 用户显式提到了文件路径（强意图，权重最高）
          symbol   —— 用户提到了类名 / 函数名（强意图，次高）
          keyword  —— 内容关键词命中（中等）
          neighbor —— import 邻接（弱相关，加成）

        可覆盖：在 application.yml 里配 code.recall_weights.{key}。
        """
        return {
            "path": int(_get("code.recall_weights.path", 10)),
            "symbol": int(_get("code.recall_weights.symbol", 8)),
            "keyword": int(_get("code.recall_weights.keyword", 4)),
            "neighbor": int(_get("code.recall_weights.neighbor", 2)),
        }


code_bundle_cfg = CodeBundleConfig()
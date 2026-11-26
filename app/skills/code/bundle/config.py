# app/skills/code/bundle/config.py
from __future__ import annotations

from app.config.loader import config


def _get(key: str, default):
    try:
        return config.get(key, default)
    except Exception:
        return default


class CodeBundleConfig:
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

    @property
    def code_chunk_tokens(self) -> int:
        return int(_get("code_scan.chunk_tokens", 1200))

    @property
    def code_chunk_overlap_tokens(self) -> int:
        return int(_get("code_scan.chunk_overlap_tokens", 120))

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

    # ★ 新增：单次归并调用【输入侧】的 token 上限（分批/树状归并的切批依据）。
    #   与 reduce_max_tokens（模型【输出】上限）区分开；必须小于模型上下文窗口。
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


code_bundle_cfg = CodeBundleConfig()

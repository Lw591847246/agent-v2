# app/infrastructure/scanning/janitor.py
"""预留 TTL 清理入口；第一阶段空实现，跑通后再开启。"""


def run_once() -> dict:
    return {"deleted_bundles": 0, "deleted_keys": 0}
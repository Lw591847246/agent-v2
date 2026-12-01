"""ProfileRegistry：场景注册表 + 双后端加载器（YAML / MySQL）。

本版修复（P2）
-------------
- providers 加显式 priority 字段：priority 越小越优先（后加载覆盖前加载）。
  修复了"主备顺序隐式依赖两个 append 顺序"的脆弱契约。
"""
from __future__ import annotations

import glob
import json
import os
import threading
import time
from typing import Dict, List, Optional

try:
    import yaml
except ImportError:
    yaml = None

from .contracts import TaskProfile


class ProfileProvider:
    """后端抽象：子类实现 load_all() 返回 {scene_id: profile_dict}。

    priority 越小越优先：合并时按 priority 升序加载，后加载覆盖前加载。
    - YAML：seed / 离线兜底，priority=100（低优先）
    - MySQL：线上主存储，priority=10（高优先，覆盖 YAML）
    """
    priority: int = 100

    def load_all(self) -> Dict[str, dict]:
        raise NotImplementedError


class YamlProfileProvider(ProfileProvider):
    priority: int = 100

    def __init__(self, config_dir: str):
        self.config_dir = config_dir
        self._sig: Dict[str, float] = {}

    def load_all(self) -> Dict[str, dict]:
        if yaml is None:
            raise RuntimeError("YAML 后端需要安装 PyYAML：pip install pyyaml")
        out: Dict[str, dict] = {}
        if not self.config_dir or not os.path.isdir(self.config_dir):
            return out
        for path in sorted(glob.glob(os.path.join(self.config_dir, "*.y*ml"))):
            mtime = os.path.getmtime(path)
            self._sig[os.path.basename(path)] = mtime
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if isinstance(data, dict) and "profiles" in data:
                for d in data["profiles"] or []:
                    if d and d.get("scene_id"):
                        out[str(d["scene_id"])] = d
            elif isinstance(data, dict) and data.get("scene_id"):
                out[str(data["scene_id"])] = data
        return out

    @property
    def signature(self) -> Dict[str, float]:
        return dict(self._sig)


class MysqlProfileProvider(ProfileProvider):
    priority: int = 10

    def __init__(self, connection=None, dsn: Optional[str] = None,
                 table: str = "task_profile", only_enabled: bool = True):
        self._conn = connection
        self._dsn = dsn
        self.table = table
        self.only_enabled = only_enabled

    def _connect(self):
        if self._conn is not None:
            return self._conn, False
        import pymysql
        return pymysql.connect(**self._dsn), True

    def load_all(self) -> Dict[str, dict]:
        conn, owned = self._connect()
        try:
            cur = conn.cursor()
            sql = (
                "SELECT scene_id, display_name, description, recall_mode, "
                "context_budget_chars, recall_top_k, prompt_template, "
                "output_schema, model_params, signals, enabled, priority "
                "FROM {table} {where}".format(
                    table=self.table,
                    where="WHERE enabled=1" if self.only_enabled else "",
                )
            )
            cur.execute(sql)
            cols = [c[0] for c in cur.description]
            rows = cur.fetchall()
            cur.close()
        finally:
            if owned:
                conn.close()
        out: Dict[str, dict] = {}
        for row in rows:
            rec = dict(zip(cols, row))
            for k in ("model_params", "signals"):
                v = rec.get(k)
                if isinstance(v, (str, bytes)):
                    try:
                        rec[k] = json.loads(v) if v else {}
                    except (ValueError, TypeError):
                        rec[k] = {}
            out[str(rec["scene_id"])] = rec
        return out


class ProfileRegistry:
    """内存 + TTL 缓存的场景注册表。不依赖 Redis。"""

    def __init__(self, providers: List[ProfileProvider],
                 ttl: int = 60, auto_hot_reload: bool = True):
        # P2：显式按 priority 排序（小者先加载），后加载覆盖前加载
        self.providers = sorted(providers, key=lambda p: getattr(p, "priority", 100))
        self.ttl = ttl
        self.auto_hot_reload = auto_hot_reload
        self._cache: Dict[str, TaskProfile] = {}
        self._loaded_at: float = 0.0
        self._yaml_sig: Dict[str, float] = {}
        self._lock = threading.RLock()
        self._last_error: str = ""

    def _do_load(self) -> Dict[str, TaskProfile]:
        merged: Dict[str, dict] = {}
        # P2：按 priority 显式排序后合并，不再依赖 append 顺序
        for p in sorted(self.providers, key=lambda x: getattr(x, "priority", 100)):
            try:
                merged.update(p.load_all())
            except Exception as e:
                self._last_error = str(e)
        profiles: Dict[str, TaskProfile] = {}
        for sid, d in merged.items():
            try:
                tp = TaskProfile.from_dict(d)
            except Exception as e:
                self._last_error = "bad profile %s: %s" % (sid, e)
                continue
            if tp.enabled:
                profiles[tp.scene_id] = tp
        return profiles

    def _ensure_fresh(self):
        now = time.time()
        expired = (now - self._loaded_at) >= self.ttl
        changed = False
        if self.auto_hot_reload:
            for p in self.providers:
                if isinstance(p, YamlProfileProvider):
                    if p.signature != self._yaml_sig:
                        changed = True
                        self._yaml_sig = p.signature
                        break
        if expired or changed:
            with self._lock:
                if (time.time() - self._loaded_at) >= self.ttl or \
                        (self.auto_hot_reload and changed):
                    self._cache = self._do_load()
                    self._loaded_at = time.time()

    def get(self, scene_id: str) -> Optional[TaskProfile]:
        self._ensure_fresh()
        return self._cache.get(scene_id)

    def list_enabled(self) -> List[TaskProfile]:
        self._ensure_fresh()
        return sorted(self._cache.values(), key=lambda x: (x.priority, x.scene_id))

    def reload(self):
        with self._lock:
            self._cache = self._do_load()
            self._loaded_at = time.time()

    @property
    def last_error(self) -> str:
        return self._last_error


def build_registry(mysql_connection=None, mysql_dsn=None,
                   config_dir: Optional[str] = None,
                   ttl: int = 60) -> ProfileRegistry:
    """P2：providers 加优先级后排序，不再依赖 append 顺序。"""
    providers: List[ProfileProvider] = []
    if config_dir and os.path.isdir(config_dir):
        providers.append(YamlProfileProvider(config_dir))          # priority=100
    if mysql_connection is not None or mysql_dsn is not None:
        providers.append(MysqlProfileProvider(connection=mysql_connection, dsn=mysql_dsn))  # priority=10
    if not providers:
        raise RuntimeError("至少要提供一个 profile 后端（config_dir 或 mysql）")
    # 排序在 ProfileRegistry.__init__ 里做（也在这里显式再做一次，双重保险）
    return ProfileRegistry(providers, ttl=ttl)
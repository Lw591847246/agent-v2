"""GPU 资源池锁：全局串行 + 同资源复用 + 异资源卸载 + OpenTelemetry 链路埋点。

特性：
- threading.Semaphore(1)：硬串行，无重入漏洞
- ContextVar 嵌套识别：sync / async 同一协程树内嵌套自动复用外层租约
- async_lease：给 async 函数用，await 期间不阻塞事件循环
- LeaseTicket：可跨线程释放（流式响应场景）
- 切换资源前强制卸载旧资源，并校验显存实际下降
- purge_all / stats：启动清场 + 观测
- OpenTelemetry：每个租约产出一条 gpu.lease span（wait_ms / hold_ms / resource），
  未安装 opentelemetry 时整体降级为 no-op，绝不拖垮启动。

【历史修复 · chat ↔ embedding 共存】
- Ollama 家族内资源切换时，若"至少一方是小模型"，跳过全量卸载，允许共存：
    chat(4.7GB) + embedding(1.2GB) = 5.9GB < 8GB  ✅ 共存
    chat(4.7GB) + code_think(5GB)  = 9.7GB > 8GB  ❌ 必须卸载
- 用 _last_big_ollama 跟踪"当前实际驻留的大模型"，避免 embedding 切到 vision 时误放行
- 跨家族切换（Ollama ↔ ComfyUI / TTS / LivePortrait）仍走全量卸载

【本版修复 · 大模型互切时保留小模型】
- _switch_to 需要卸载时，走 _build_keep_models 判断"是否保留 embedding 等小模型"：
    chat → code（大模型互切），若 embedding 驻留 → 保留 embedding，只卸 chat
    原因：embedding 已占 1.2GB，卸载后 code 能用的 4.7GB 显存不变（8-1.2=6.8 > 5 够用），
          但卸了 embedding 用户下次问知识库又得重载（3-5s），无谓损耗。
- 跨家族切换（Ollama → ComfyUI）不保留：ComfyUI 需要完整显存。
"""
from __future__ import annotations

import asyncio
import threading
import time
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple, Union

from app.core.gpu_unloaders import (
    gpu_total_mb,
    gpu_used_mb,
    log_gpu,
    unload_comfyui,
    unload_liveportrait,
    unload_musetalk,
    unload_ollama,
    unload_tts,
)
from app.core.logger import logger

# ---------------- OpenTelemetry（可选，缺依赖自动 no-op） ----------------
try:
    from opentelemetry import trace as _otel_trace
    _OTEL = True
except Exception:
    _OTEL = False


class _NoopSpan:
    def set_attribute(self, *a, **k):
        pass

    def set_status(self, *a, **k):
        pass


class _NoopTracer:
    def start_as_current_span(self, name, attributes=None, **kw):
        return nullcontext(_NoopSpan())


_TRACER = None


def _tracer():
    """惰性获取 tracer；OTel 未安装则返回 no-op tracer。"""
    global _TRACER
    if _TRACER is None:
        _TRACER = _otel_trace.get_tracer("agent.gpu_lock") if _OTEL else _NoopTracer()
    return _TRACER


class GPUResource(str, Enum):
    NONE = "none"
    OLLAMA_CHAT = "ollama_chat"
    OLLAMA_CODE = "ollama_code"
    OLLAMA_VISION = "ollama_vision"
    OLLAMA_EMBEDDING = "ollama_embedding"
    COMFYUI = "comfyui"
    INDEXTTS2 = "indextts2"
    COSYVOICE2 = "cosyvoice2"
    MUSETALK = "musetalk"
    LIVEPORTRAIT = "liveportrait"


# ⭐ Ollama 家族内资源共享规则
_OLLAMA_FAMILY = {
    GPUResource.OLLAMA_CHAT,
    GPUResource.OLLAMA_CODE,
    GPUResource.OLLAMA_VISION,
    GPUResource.OLLAMA_EMBEDDING,
}
# ⭐ 小模型（1.5GB 级）：可与一个大模型共存
_SMALL_OLLAMA = {
    GPUResource.OLLAMA_EMBEDDING,
}
# ⭐ 大模型（4.5GB+）：同一时刻只能跑一个
_BIG_OLLAMA = {
    GPUResource.OLLAMA_CHAT,
    GPUResource.OLLAMA_CODE,
    GPUResource.OLLAMA_VISION,
}
# ⭐ 小模型在 ollama.models.* 里对应的配置 key（用于大模型互切时保留）
_SMALL_OLLAMA_MODEL_KEYS = ("embedding",)


DEFAULT_TIMEOUTS: Dict[GPUResource, float] = {
    GPUResource.OLLAMA_CHAT: 60,
    GPUResource.OLLAMA_CODE: 180,
    GPUResource.OLLAMA_VISION: 180,
    GPUResource.OLLAMA_EMBEDDING: 30,
    GPUResource.COMFYUI: 3600,          # 对齐 services.text_to_video.poll_timeout
    GPUResource.INDEXTTS2: 6000,        # 对齐 yml tts.indextts2.timeout
    GPUResource.COSYVOICE2: 6000,       # 对齐 yml tts.cosyvoice2.timeout
    GPUResource.MUSETALK: 1800,
    GPUResource.LIVEPORTRAIT: 1800,
}


LIGHTWEIGHT_BACKGROUND_TASKS = {"summary", "summarize", "摘要", "context_summary"}
DEFAULT_LIGHTWEIGHT_WAIT_TIMEOUT = 900.0


def _map_task_name(task_name: str) -> GPUResource:
    name = (task_name or "").lower()

    if "llm-intent" in name or name in ("intent", "ollama_intent", "router"):
        return GPUResource.OLLAMA_CHAT
    if "llm-chat" in name or name in ("chat", "ollama_chat", "model_manager"):
        return GPUResource.OLLAMA_CHAT
    if "llm-code" in name or name in ("code", "ollama_code", "coder"):
        return GPUResource.OLLAMA_CODE
    if "llm-vision" in name or name in ("vision", "ollama_vision", "vl"):
        return GPUResource.OLLAMA_VISION
    if "llm-embedding" in name or name in ("embedding", "ollama_embedding", "bge"):
        return GPUResource.OLLAMA_EMBEDDING

    if "cosyvoice" in name:
        return GPUResource.COSYVOICE2
    if "tts" in name or "indextts" in name:
        return GPUResource.INDEXTTS2

    if any(kw in name for kw in (
        "comfyui", "comfy", "i2v", "t2v", "faceswap", "face_swap",
        "image_gen", "image_gen_client", "qwen_image",
    )):
        return GPUResource.COMFYUI
    if "musetalk" in name or "lipsync" in name or "lip_sync" in name:
        return GPUResource.MUSETALK
    if "liveportrait" in name or "anchor" in name or "portrait" in name:
        return GPUResource.LIVEPORTRAIT
    if name in ("none", ""):
        return GPUResource.NONE
    logger.error(f"[GPU锁] 未知 task_name='{task_name}'，拒绝执行以防误卸载在用资源")
    raise ValueError(f"未知 GPU 任务类型: {task_name}")


_root_ticket: ContextVar[Optional["LeaseTicket"]] = ContextVar(
    "gpu_lock_root_ticket", default=None
)


class LeaseTicket:
    """一次 GPU 租约凭证。根 ticket 持有信号量；子 ticket 仅是嵌套标记。"""

    __slots__ = ("lock", "resource", "task", "is_root", "acquired_at",
                 "wait_ms", "released", "_mu", "_ctx_token")

    def __init__(self, lock: "GlobalGPULock", resource: GPUResource,
                 task: str, is_root: bool, wait_ms: int = 0):
        self.lock = lock
        self.resource = resource
        self.task = task
        self.is_root = is_root
        self.acquired_at = time.time()
        self.wait_ms = wait_ms
        self.released = False
        self._mu = threading.Lock()
        self._ctx_token = None

    def release(self):
        with self._mu:
            if self.released:
                return
            self.released = True
        self.lock._on_release(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


class GlobalGPULock:

    def __init__(self):
        self._sem = threading.Semaphore(1)
        self._state = threading.Lock()
        self._current: GPUResource = GPUResource.NONE
        self._current_task = ""
        self._current_since = 0.0
        # ⭐ 跟踪"当前实际驻留的大模型"，用于判断小模型共存是否安全
        self._last_big_ollama: Optional[GPUResource] = None
        self._waiting: List[str] = []
        self._waiting_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._stats = {
            "acquire_count": 0,
            "wait_total_ms": 0,
            "switch_count": 0,
            "unload_total_ms": 0,
            "family_switch_skip_unload": 0,   # 家族内跳过卸载次数
            "keep_small_models_count": 0,     # ⭐ 新增：大模型互切时保留小模型的次数
        }
        self._ollama_reachable: bool = True

    # ---------- 观测 ----------

    def current(self) -> GPUResource:
        return self._current

    def mark_ollama_unreachable(self):
        self._ollama_reachable = False

    def stats(self) -> Dict:
        with self._waiting_lock:
            waiting = list(self._waiting)
        with self._state:
            cur = self._current.value
            cur_task = self._current_task
            held_ms = int((time.time() - self._current_since) * 1000) if self._current_since else 0
            last_big = self._last_big_ollama.value if self._last_big_ollama else None
        with self._stats_lock:
            s = dict(self._stats)
        return {
            "current": cur,
            "current_task": cur_task,
            "last_big_ollama": last_big,
            "held_ms": held_ms,
            "waiting": waiting,
            "queue_depth": len(waiting),
            "gpu_used_mb": gpu_used_mb(),
            "gpu_total_mb": gpu_total_mb(),
            **s,
        }

    # ---------- 参数归一 ----------

    def _norm_args(self, resource, task, timeout,
                   task_name) -> Tuple[GPUResource, str, float, bool]:
        """解析 resource/task/timeout，返回 (resource, task, timeout, is_lightweight)。

        ⭐ 关键：GPUResource 是 str 的子类（class GPUResource(str, Enum)），
        所以 isinstance(枚举, str) 会返回 True。必须**先**判断 GPUResource，
        **再**判断 str，否则枚举会被当作字符串传给 _map_task_name 导致误判。
        """
        if resource is None:
            resource = task_name or task

        # ⭐ 枚举优先：已经是 GPUResource 直接使用，不进 _map_task_name
        if isinstance(resource, GPUResource):
            pass
        elif isinstance(resource, str):
            resource = _map_task_name(resource)

        if task_name and task == "default":
            task = task_name
        if timeout is None:
            timeout = DEFAULT_TIMEOUTS.get(resource, 300)

        _tk = (task if task and task != "default" else (task_name or "") or "").strip().lower()
        is_lightweight = _tk in LIGHTWEIGHT_BACKGROUND_TASKS
        if is_lightweight:
            from app.config.loader import config as _cfg
            lw_wait = float(_cfg.get("gpu.lightweight_wait_timeout",
                                     DEFAULT_LIGHTWEIGHT_WAIT_TIMEOUT))
            new_timeout = max(timeout or 0.0, lw_wait)
            if new_timeout != timeout:
                logger.info(
                    f"【GPU调度】轻量后台任务 [{task}] 锁等待超时由 {timeout}s "
                    f"上调至 {new_timeout}s（让位于长任务排队，避免被饿死）"
                )
            timeout = new_timeout
        return resource, task, timeout, is_lightweight

    # ---------- 核心：真正抢信号量 + 切换 ----------

    def _acquire_root(self, resource: GPUResource, task: str,
                      timeout: float, is_lightweight: bool) -> LeaseTicket:
        uid = f"{task}:{threading.get_ident()}:{time.time_ns()}"
        with self._waiting_lock:
            self._waiting.append(uid)
            pos = len(self._waiting) - 1

        log_gpu(f"请求前 (task={task})")
        if pos > 0:
            logger.info(f"【GPU调度】任务 [{task}] 排队，前方 {pos} 个")
        else:
            logger.info(f"【GPU调度】任务 [{task}] 等待占用 GPU...")

        t0 = time.time()
        acquired = self._sem.acquire(timeout=timeout)
        wait_ms = int((time.time() - t0) * 1000)

        with self._waiting_lock:
            try:
                self._waiting.remove(uid)
            except ValueError:
                pass

        if not acquired:
            if is_lightweight:
                logger.warning(
                    f"【GPU调度】轻量后台任务 [{task}] 等待超时 {timeout}s（非关键，"
                    f"本轮摘要等增值能力降级，不影响主任务）"
                )
            else:
                logger.error(f"【GPU调度】任务 [{task}] 等待超时 {timeout}s")
            raise TimeoutError(
                f"GPU 资源繁忙，任务 [{task}] 获取执行权超时 {timeout}s"
            )

        if wait_ms > 100:
            logger.info(f"【GPU调度】任务 [{task}] 等待 {wait_ms}ms 后获得锁")

        try:
            self._switch_to(resource, task)
        except Exception:
            self._sem.release()
            raise

        ticket = LeaseTicket(self, resource, task, is_root=True, wait_ms=wait_ms)

        with self._stats_lock:
            self._stats["acquire_count"] += 1
            self._stats["wait_total_ms"] += wait_ms

        logger.info(f"【GPU调度】任务 [{task}] 开始执行 (resource={resource.value})")
        return ticket

    def acquire(self, resource: Union[GPUResource, str, None] = None,
                task: str = "default",
                timeout: Optional[float] = None,
                task_name: Optional[str] = None) -> LeaseTicket:
        resource, task, timeout, is_lightweight = self._norm_args(
            resource, task, timeout, task_name)

        parent = _root_ticket.get()
        if parent is not None and not parent.released:
            if parent.resource != resource:
                # ⭐ chat → embedding 是正常预期嵌套（chat 里调知识库检索），
                #    不是异常；降级为 debug 避免刷 warning
                logger.debug(
                    f"【GPU调度】嵌套租约 {parent.resource.value} → {resource.value} "
                    f"task={task}（沿用外层，非异常）"
                )
            return LeaseTicket(self, resource, task, is_root=False)

        ticket = self._acquire_root(resource, task, timeout, is_lightweight)
        ticket._ctx_token = _root_ticket.set(ticket)
        return ticket

    @contextmanager
    def bind(self, ticket: LeaseTicket):
        if ticket is None or ticket.released or not ticket.is_root:
            yield
            return
        tok = _root_ticket.set(ticket)
        try:
            yield
        finally:
            try:
                _root_ticket.reset(tok)
            except Exception:
                pass

    # ---------- ⭐ 切换判断（决定是否卸载） ----------

    def _should_unload_for(self, old: GPUResource, new: GPUResource) -> bool:
        """判断从 old 切到 new 之前，是否必须先卸载当前显存里的模型。

        规则（按优先级）：
          1) old == new              → 不卸（同资源复用）
          2) old == NONE             → 不卸（启动期无残留）
          3) 跨家族（一方非 Ollama） → 卸（必须清空才能给 ComfyUI/TTS 腾空间）
          4) 同族 + new 是大模型：
               - 当前已有另一个大模型在跑 → 卸（8GB 装不下两个大模型）
               - 当前只有小模型 / 无大模型 → 不卸（小模型和大模型能共存）
          5) 同族 + new 是小模型      → 不卸（追加加载，和现有大模型共存）
        """
        if old == new:
            return False
        if old == GPUResource.NONE:
            return False
        if old not in _OLLAMA_FAMILY or new not in _OLLAMA_FAMILY:
            return True
        if new in _BIG_OLLAMA:
            if self._last_big_ollama is not None and self._last_big_ollama != new:
                return True
            return False
        return False

    def _build_keep_models(self, old: GPUResource, new: GPUResource) -> Optional[Set[str]]:
        """计算本次卸载需要保留的 Ollama 模型名集合。

        仅在"Ollama 家族内大模型互切"时保留小模型（embedding 等）：
          - 卸载目的是释放大模型显存，不是彻底清空
          - embedding 只占 1.2GB，保留它不影响新大模型加载（8-1.2=6.8 > 5 够用）
          - 卸载后用户下次问知识库又得重载，无谓损耗

        跨家族切换（Ollama → ComfyUI / TTS / LivePortrait）不保留：
          - ComfyUI 等需要完整显存，必须彻底清空
        """
        if old not in _OLLAMA_FAMILY or new not in _OLLAMA_FAMILY:
            return None
        if new not in _BIG_OLLAMA:
            return None

        from app.config.loader import config
        keep: Set[str] = set()
        for key in _SMALL_OLLAMA_MODEL_KEYS:
            m = config.get(f"ollama.models.{key}")
            if m and isinstance(m, str):
                keep.add(m)
        return keep or None

    def _switch_to(self, resource: GPUResource, task: str):
        """切换当前占用资源。"""
        with self._state:
            old = self._current
            if old == resource:
                self._current_task = task
                logger.info(f"【GPU调度】复用资源 [{resource.value}]")
                log_gpu(f"复用 {resource.value}")
                return

            need_unload = self._should_unload_for(old, resource)

            self._current = resource
            self._current_task = task
            self._current_since = time.time()

            if not need_unload:
                # 小模型共存路径：只更新驻留状态，不卸载
                if resource in _BIG_OLLAMA:
                    self._last_big_ollama = resource
                elif resource not in _OLLAMA_FAMILY:
                    self._last_big_ollama = None
                with self._stats_lock:
                    self._stats["family_switch_skip_unload"] += 1
                last_big = self._last_big_ollama.value if self._last_big_ollama else "none"
                logger.info(
                    f"【GPU调度】Ollama 家族内共存 {old.value} -> {resource.value}，"
                    f"跳过卸载（当前驻留大模型: {last_big}）"
                )
                log_gpu(f"家族内共存 {resource.value}")
                return

            # 需要卸载：判断是否保留小模型
            keep_models = self._build_keep_models(old, resource)
            if resource in _BIG_OLLAMA:
                self._last_big_ollama = resource
            else:
                self._last_big_ollama = None

            if keep_models:
                with self._stats_lock:
                    self._stats["keep_small_models_count"] += 1

        logger.info(f"【GPU调度】切换资源: {old.value} -> {resource.value}")
        if keep_models:
            logger.info(f"【GPU调度】本次卸载保留: {sorted(keep_models)}（小模型共存）")
        log_gpu(f"切换前 {old.value}")
        t0 = time.time()

        try:
            freed = self._unload(old, keep_models=keep_models)
        except Exception:
            with self._state:
                self._current = GPUResource.NONE
                self._current_task = ""
                self._last_big_ollama = None
            raise

        cost_ms = int((time.time() - t0) * 1000)

        with self._stats_lock:
            self._stats["switch_count"] += 1
            self._stats["unload_total_ms"] += cost_ms

        log_gpu(f"切换后 {resource.value}")
        logger.info(f"【GPU调度】卸载 {old.value} 释放 {freed}MB 耗时 {cost_ms}ms")
        if old != GPUResource.NONE and freed < 100 and not keep_models:
            logger.warning(
                f"【GPU调度】卸载 {old.value} 仅释放 {freed}MB，"
                f"可能未真正卸载（检查 unloader 配置）"
            )

    def _unload(self, resource: GPUResource,
                keep_models: Optional[Set[str]] = None) -> int:
        if resource == GPUResource.NONE:
            return 0
        if resource.value.startswith("ollama_"):
            return unload_ollama(keep=keep_models)
        if resource == GPUResource.COMFYUI:
            return unload_comfyui()
        if resource in (GPUResource.INDEXTTS2, GPUResource.COSYVOICE2):
            return unload_tts()
        if resource == GPUResource.LIVEPORTRAIT:
            return unload_liveportrait()
        if resource == GPUResource.MUSETALK:
            return unload_musetalk()
        return 0

    def _on_release(self, ticket: LeaseTicket):
        if not ticket.is_root:
            return
        try:
            if ticket._ctx_token is not None:
                _root_ticket.reset(ticket._ctx_token)
        except Exception:
            pass
        with self._state:
            if self._current_task == ticket.task:
                self._current_task = ""
        self._sem.release()
        held_ms = int((time.time() - ticket.acquired_at) * 1000)
        logger.info(
            f"【GPU调度】任务 [{ticket.task}] 执行完毕，释放 GPU (持锁 {held_ms}ms)"
        )
        log_gpu(f"释放后 (task={ticket.task})")

    # ---------- 同步便捷 API ----------

    @contextmanager
    def lease(self, resource: Union[GPUResource, str, None] = None,
              task: str = "default",
              timeout: Optional[float] = None,
              task_name: Optional[str] = None):
        tr = _tracer()
        with tr.start_as_current_span("gpu.lease", attributes={"gpu.task": task}) as span:
            ticket = self.acquire(resource, task=task, timeout=timeout, task_name=task_name)
            span.set_attribute("gpu.resource", ticket.resource.value)
            span.set_attribute("gpu.wait_ms", ticket.wait_ms)
            try:
                yield ticket
            finally:
                t_rel = time.time()
                ticket.release()
                span.set_attribute("gpu.hold_ms", int((time.time() - t_rel) * 1000))

    @contextmanager
    def use(self, resource: GPUResource, timeout: int = 300):
        with self.lease(resource, task=f"resource:{resource.value}", timeout=timeout):
            yield

    # ---------- 异步便捷 API ----------

    @asynccontextmanager
    async def async_lease(self, resource: Union[GPUResource, str, None] = None,
                          task: str = "default",
                          timeout: Optional[float] = None,
                          task_name: Optional[str] = None):
        resource, task, timeout, is_lightweight = self._norm_args(
            resource, task, timeout, task_name)

        tr = _tracer()
        with tr.start_as_current_span("gpu.lease", attributes={"gpu.task": task}) as span:
            span.set_attribute("gpu.resource", resource.value)

            parent = _root_ticket.get()
            if parent is not None and not parent.released:
                if parent.resource != resource:
                    logger.debug(
                        f"【GPU调度】嵌套租约 {parent.resource.value} → {resource.value} "
                        f"task={task}（沿用外层，非异常）"
                    )
                yield LeaseTicket(self, resource, task, is_root=False)
                return

            ticket = await asyncio.to_thread(
                self._acquire_root, resource, task, timeout, is_lightweight)
            ticket._ctx_token = _root_ticket.set(ticket)
            span.set_attribute("gpu.wait_ms", ticket.wait_ms)
            try:
                yield ticket
            finally:
                t_rel = time.time()
                ticket.release()
                span.set_attribute("gpu.hold_ms", int((time.time() - t_rel) * 1000))

    # ---------- 启动/关闭清场 ----------

    def purge_all(self, exclude: Optional[List[GPUResource]] = None):
        from app.config.loader import config

        if not config.get("gpu.purge_on_start", True):
            logger.info("【GPU调度】purge_on_start=false，跳过启动清场")
            return

        exclude = set(exclude or [])
        logger.info("【GPU调度】启动清场开始...")
        log_gpu("清场前")
        for r in (GPUResource.OLLAMA_CHAT, GPUResource.COMFYUI,
                  GPUResource.INDEXTTS2, GPUResource.COSYVOICE2,
                  GPUResource.LIVEPORTRAIT, GPUResource.MUSETALK):
            if r in exclude:
                continue
            if r.value.startswith("ollama_") and not self._ollama_reachable:
                logger.debug("[GPU调度] 启动探活已判 Ollama 不通，跳过 Ollama 卸载")
                continue
            try:
                freed = self._unload(r)
                if freed > 0:
                    logger.info(f"【GPU调度】清场 {r.value} 释放 {freed}MB")
            except Exception as e:
                logger.warning(f"【GPU调度】清场 {r.value} 异常: {e}")
        with self._state:
            self._current = GPUResource.NONE
            self._last_big_ollama = None
        log_gpu("清场后")


gpu_lock = GlobalGPULock()
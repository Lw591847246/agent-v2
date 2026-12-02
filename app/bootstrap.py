# app/bootstrap.py
"""启动装配 + Skill 自检 + 安全基线自检 + task_profiles 场景装配。

【本轮改动（P0-1）】
task_profiles 拆层后，装配入口从 chat_service 下沉到 code skill 自己的 bootstrap：
- 通用抽象在 app.infrastructure.task_profiles；
- code 专属装配在 app.skills.code.task_profiles.bootstrap.init_code_task_profiles；
- bootstrap.py 只负责调各 skill 的 bootstrap，不感知具体 skill 语义。
"""

import inspect
import os
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config.loader import config
from app.config.settings import app_settings, auth_settings, cors_settings
from app.core.logger import logger
from app.infrastructure.repositories.mysql_pool import mysql_pool
from app.middleware.access_log import AccessLogMiddleware
from app.middleware.exception import register_exception_handlers
from app.middleware.rate_limit import RateLimitMiddleware
from app.middleware.request_id import RequestIdMiddleware
from app.utils.signed_url import assert_secure_config


def _load_code_runtime():
    """显式 import code 域 store / resolver。fail-fast：导入失败直接抛异常。

    P2-7：不再探测式 import，契约清晰，启动期即暴露错误。
    """
    try:
        from app.skills.code.bundle.store import code_bundle_store
        from app.skills.code.bundle.resolver import code_bundle_resolver
    except Exception as e:
        raise RuntimeError(
            f"[Bootstrap] 无法导入 code store/resolver，请检查模块路径: {e}"
        ) from e
    return code_bundle_store, code_bundle_resolver


def _init_skill_task_profiles() -> None:
    """装配各 skill 的 task_profiles。每个 skill 自己注册 assembler 到 global_registry。"""
    from app.skills.code.task_profiles.bootstrap import init_code_task_profiles

    store, resolver = _load_code_runtime()
    mysql_connection = None
    ok = init_code_task_profiles(
        store=store, resolver=resolver, mysql_connection=mysql_connection,
    )
    if not ok:
        logger.warning(
            "[Bootstrap] code task_profiles 装配失败，chat 将走 fallback 强制路由；"
            "请检查 profiles/ 与 templates/ 目录"
        )


def create_app(lifespan=None) -> FastAPI:
    assert_secure_config()

    docs_enabled = config.get("app.docs_enabled", None)
    if docs_enabled is None:
        docs_enabled = str(app_settings.env or "").strip().lower() not in {
            "prod", "production", "prd"
        }
    docs_enabled = bool(docs_enabled)
    _yml_env = str(config.get("app.env") or "").strip().lower()
    _deploy_env = (os.getenv("APP_ENV") or os.getenv("ENV") or "").strip().lower()
    if _deploy_env and _yml_env and _deploy_env != _yml_env:
        logger.warning(
            f"[Security] APP_ENV={_deploy_env} disagrees with application.yml app.env={_yml_env}: "
            f"env decision uses APP_ENV (docs / signing secret). Unify both configs to avoid "
            f"silent \"thought docs were off but they were on\" mistakes."
        )
    if not docs_enabled:
        logger.info("[Security] /docs、/redoc、/openapi.json 已关闭（app.docs_enabled=false）")

    app = FastAPI(
        title=app_settings.name,
        version=app_settings.version,
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    origins = list(cors_settings.allow_origins or [])
    allow_credentials = bool(cors_settings.allow_credentials)
    if allow_credentials and ("*" in origins or not origins):
        logger.warning(
            "[Security] CORS：allow_credentials=true 与 allow_origins=* 不能并存，"
            "已强制 allow_credentials=false；请显式配置 cors.allow_origins 白名单"
        )
        allow_credentials = False

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["*"],
        allow_methods=list(cors_settings.allow_methods or ["*"]),
        allow_headers=list(cors_settings.allow_headers or ["*"]),
        allow_credentials=allow_credentials,
    )
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIdMiddleware)

    register_exception_handlers(app)
    mysql_pool.init()

    from app.registry import auto_discover_skills
    skill_count = auto_discover_skills()
    logger.info(f"[Bootstrap] 共注册 {skill_count} 个 Skill")

    # ⭐ 新增 1：注册知识库 Processor（必须在 auto_discover_skills 之后）
    from app.infrastructure.memory.ingestors.registry import register_default_ingestors
    register_default_ingestors()
    # ⭐ 新增 2：恢复中断的入库任务（启动时 queued/processing → failed）
    _recover_interrupted_ingest_tasks()

    _init_skill_task_profiles()

    _self_check_intents()
    _self_check_security()

    from app.api.router import api_router
    app.include_router(api_router)

    logger.info(f"应用启动 env={app_settings.env}")
    return app


def _recover_interrupted_ingest_tasks() -> None:
    """启动恢复：把上次进程遗留的 queued/processing 任务标为 failed。"""
    try:
        from app.infrastructure.memory.progress_store import progress_store
        interrupted = progress_store.list_interrupted()
        for tid in interrupted:
            progress_store.fail(
                tid,
                error="服务重启中断，请重试",
                error_code="INTERRUPTED_BY_RESTART",
            )
        if interrupted:
            logger.warning(
                f"[Bootstrap] 恢复 {len(interrupted)} 个中断的入库任务（已标记 failed）"
            )
        else:
            logger.info("[Bootstrap] 无中断的入库任务")
    except Exception as e:
        logger.warning(f"[Bootstrap] 恢复中断任务失败（忽略）: {e}")


def _self_check_intents() -> None:
    from app.registry.skill_registry import registry
    from app.scheduler.intents import Intent

    covered = set(registry.intents())
    missing = [i.value for i in Intent if i.value not in covered]

    if missing:
        logger.warning(f"[Bootstrap] 未注册的 Intent（将降级到 chat）：{missing}")
    else:
        logger.info(f"[Bootstrap] ✅ 所有 {len(list(Intent))} 个 Intent 已注册")


def _self_check_security() -> None:
    bad = []

    try:
        require_dl = bool(config.get("auth.require_download_auth", True))
    except Exception:
        require_dl = True
    if not require_dl:
        bad.append(
            "auth.require_download_auth=false —— 未签名且未登录的下载会被放行"
            "（只该在灰度期短暂使用，请立刻置 true）"
        )

    _BIZ_HINTS = ("/agent", "/tts", "/upload", "/download", "/sign", "/job")
    for rule in (auth_settings.white_list or []):
        r = (rule or "").strip()
        if r and any(h in r for h in _BIZ_HINTS):
            bad.append(f"auth.white_list 含业务路径：{r}（会让业务接口匿名可访问）")

    if not auth_settings.ops_token and not auth_settings.ops_allow_ips:
        logger.info(
            "[Security] 未配置 auth.ops_token / auth.ops_allow_ips："
            f"运维端点 {auth_settings.ops_paths} 将统一返回 404（预期行为）"
        )

    # ⭐ R3 新增：chat + embedding 共存显存检查
    try:
        from app.config.loader import config
        from app.core.gpu_unloaders import gpu_total_mb
        chat_m = config.get("ollama.models.chat", "")
        emb_m = config.get("ollama.models.embedding", "")
        total_mb = gpu_total_mb()
        if total_mb > 0 and chat_m and emb_m:
            # 粗略估算：7B 4bit ≈ 4700MB，8B 4bit ≈ 5000MB，bge-m3 ≈ 1200MB
            # 这里只用"数量级判断"，具体数值由 Ollama 自己算
            est = 4700 + 1200   # 保守估计：chat 4.7G + emb 1.2G
            if est > total_mb * 0.9:
                logger.warning(
                    f"[Security] ⚠️ 显存告警：chat({chat_m}) + embedding({emb_m}) "
                    f"预估占用 {est}MB > 90% of {total_mb}MB。"
                    f"知识库检索与 chat 并发时可能 OOM。"
                )
    except Exception as e:
        logger.debug(f"[Security] 显存检查跳过: {e}")

    if bad:
        for b in bad:
            logger.error(f"[Security][BASELINE] {b}")

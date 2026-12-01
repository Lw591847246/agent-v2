# app/api/router.py

"""API 路由注册：protected / public / download 三组，避免默认鉴权误伤签名下载。"""
from fastapi import APIRouter, Depends

from app.api.deps import current_user
from app.api.v1 import (
    action_controller,
    chat_controller,
    conversation_controller,
    custom_avatar_controller,
    file_controller,
    health_controller,
    image_controller,
    job_controller,
    knowledge_controller,
    liveportrait_controller,
    ppt_controller,
    sign_controller,
    skill_download_controller,
    storyboard_controller,
    tts_controller,
    upload_controller,
    word_controller,
)

protected = APIRouter(dependencies=[Depends(current_user)])
for _mod in (
    chat_controller,
    action_controller,
    conversation_controller,
    job_controller,
    file_controller,
    upload_controller,
    ppt_controller,
    word_controller,
    storyboard_controller,
    custom_avatar_controller,
    liveportrait_controller,
    tts_controller,
    knowledge_controller,
    skill_download_controller,
    sign_controller,
):
    protected.include_router(_mod.router)

# bundle 上传/进度挂到 protected
protected.include_router(upload_controller.bundle_router)

public = APIRouter()
public.include_router(image_controller.router)
public.include_router(upload_controller.thumb_router)
public.include_router(health_controller.router)

for _mod in (
    job_controller,
    ppt_controller,
    word_controller,
    storyboard_controller,
    custom_avatar_controller,
    liveportrait_controller,
    skill_download_controller,
    tts_controller,
):
    public.include_router(_mod.download_router)

api_router = APIRouter()
api_router.include_router(protected)
api_router.include_router(public)

# app/scheduler/intent_router.py
"""双层 LLM 意图路由：L0 fast-path → L1 领域 → L2 意图 → 难例升级 → 降级兜底。

方案 C：L0 命中长文本强指令时只产 hint，L1 的 LLM 仍是最终决策者。
"""
import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app.core.logger import logger
from app.scheduler.cache import intent_cache
from app.scheduler.fast_path import try_fast_path
from app.scheduler.intents import Intent, INTENT_CATEGORIES
from app.scheduler.prompts import domain_prompt, intent_prompts


MODEL_KEY_L1 = "intent"
MODEL_KEY_L2 = "intent"
MODEL_KEY_L2_UPGRADE = "intent_large"

L1_CONFIDENCE_DROP = 0.5
L2_CONFIDENCE_DROP = 0.5
L2_UPGRADE_CONFIDENCE = 0.6
CACHE_L1_THRESHOLD = 0.85
CACHE_L2_THRESHOLD = 0.85

# L1 输入截断：头部 2000 + 尾部 500，防止长故事挤占 num_ctx 让 LLM 忘记指令
_L1_MAX_CHARS = 2500
_L1_HEAD_CHARS = 2000
_L1_TAIL_CHARS = 500

VALID_DOMAINS = {"general", "content", "image", "video"}


@dataclass
class RoutingResult:
    intent: Intent
    confidence: float
    params: Dict = field(default_factory=dict)
    source: str = "llm"
    reasoning: str = ""
    needs_agent: bool = False
    domain: str = ""
    upgraded: bool = False


class IntentRouter:

    def route(
        self,
        text: str,
        has_attachment: bool = False,
        attachment_types: Optional[List[str]] = None,
        recent_intents: Optional[List[str]] = None,
        has_knowledge: bool = False,  # ⭐ 新增
    ) -> RoutingResult:
        text = (text or "").strip()
        attachment_types = attachment_types or []

        # ========== 0. fast-path ==========
        l1_hint: Optional[str] = None
        fast = try_fast_path(text, has_attachment, attachment_types)

        if fast:
            if fast.get("intent") is not None:
                # 短路路径（原逻辑：短文本强关键词 / 短文本强指令）
                logger.info(
                    f"【Router.fast】{fast['intent'].value} "
                    f"src={fast['source']} | {text[:40]}"
                )
                return RoutingResult(
                    intent=fast["intent"],
                    confidence=fast["confidence"],
                    source=fast["source"],
                )
            elif fast.get("hint"):
                # 方案 C：产 hint，不短路，继续走 L1
                l1_hint = fast["hint"]
                logger.info(
                    f"【Router.fast.hint】hint={l1_hint} "
                    f"src={fast['source']} | {text[:40]}"
                )

        # ========== 1. L1 缓存 ==========
        ck_l1 = intent_cache.key_l1(text, has_attachment, attachment_types, MODEL_KEY_L1)
        cached_l1 = intent_cache.get(ck_l1)

        if cached_l1:
            domain = cached_l1["domain"]
            logger.info(f"【Router.cache.L1】domain={domain} | {text[:40]}")
            if l1_hint:
                logger.info(
                    f"【Router.cache.L1】hint={l1_hint} 被缓存短路（缓存已判 domain={domain}）"
                )
        else:
            try:
                l1_data = self._call_l1(text, has_attachment, attachment_types, hint=l1_hint, has_knowledge=has_knowledge,)
            except Exception as e:
                logger.error(f"【Router.L1】异常，降级 CHAT: {e}")
                return RoutingResult(intent=Intent.CHAT, confidence=0.0, source="l1_error")

            domain = (l1_data.get("domain") or "").strip()
            l1_conf = float(l1_data.get("confidence", 0.0))
            l1_reason = l1_data.get("reasoning", "")

            logger.info(f"【Router.L1】domain={domain} conf={l1_conf:.2f} reason={l1_reason}")

            if domain not in VALID_DOMAINS:
                logger.warning(f"【Router.L1】非法 domain={domain}，降级 CHAT")
                return RoutingResult(
                    intent=Intent.CHAT, confidence=0.0,
                    source="l1_invalid", reasoning=l1_reason,
                )

            if l1_conf < L1_CONFIDENCE_DROP:
                logger.info(
                    f"【Router.L1】domain={domain} conf={l1_conf:.2f} "
                    f"< {L1_CONFIDENCE_DROP} 降级 CHAT"
                )
                return RoutingResult(
                    intent=Intent.CHAT, confidence=l1_conf,
                    source="l1_low_conf", domain=domain, reasoning=l1_reason,
                )

            if l1_conf >= CACHE_L1_THRESHOLD:
                intent_cache.set(ck_l1, {"domain": domain, "confidence": l1_conf})

        # ========== 4. L2 缓存 ==========
        ck_l2 = intent_cache.key_l2(domain, text, has_attachment, attachment_types, MODEL_KEY_L2)
        cached_l2 = intent_cache.get(ck_l2)
        if cached_l2:
            logger.info(f"【Router.cache.L2】domain={domain} intent={cached_l2.get('intent')}")
            return self._build_result_from_l2(domain, cached_l2)

        # ========== 5. L2 ==========
        try:
            l2_data = self._call_l2(
                text, domain, has_attachment, attachment_types, model_key=MODEL_KEY_L2, has_knowledge=has_knowledge,
            )
        except Exception as e:
            logger.error(f"【Router.L2】异常，降级 CHAT: {e}")
            return RoutingResult(intent=Intent.CHAT, confidence=0.0, source="l2_error", domain=domain)

        # ========== 6. L2 校验 ==========
        validated = self._validate_l2(l2_data, domain)
        if validated is None:
            raw_intent = l2_data.get("intent")
            # ⭐ domain 智能 fallback：不直接降到 chat
            fallback = self._domain_fallback(domain, has_attachment)
            logger.info(
                f"【Router.L2】domain={domain} raw_intent={raw_intent} "
                f"OUT_OF_DOMAIN/非法 → 域内兜底 {fallback.value}"
            )
            return RoutingResult(
                intent=fallback, confidence=0.3,
                source="l2_domain_fallback", domain=domain,
            )

        l2_intent, l2_conf, l2_needs_agent, l2_reason, l2_params = validated
        logger.info(
            f"【Router.L2】domain={domain} intent={l2_intent.value} "
            f"conf={l2_conf:.2f} needs_agent={l2_needs_agent} params={list(l2_params.keys())}"
        )

        # ========== 7. 升级 ==========
        upgraded = False
        if l2_conf < L2_CONFIDENCE_DROP:
            logger.info(
                f"【Router.L2.upgrade】intent={l2_intent.value} "
                f"conf={l2_conf:.2f} → {MODEL_KEY_L2_UPGRADE}"
            )
            try:
                l2_up = self._call_l2(
                    text, domain, has_attachment, attachment_types,
                    model_key=MODEL_KEY_L2_UPGRADE, has_knowledge=has_knowledge,
                )
                up_val = self._validate_l2(l2_up, domain)
                if up_val:
                    up_intent, up_conf, up_needs, up_reason, up_params = up_val
                    if up_conf >= L2_UPGRADE_CONFIDENCE:
                        l2_intent, l2_conf = up_intent, up_conf
                        l2_needs_agent, l2_reason, l2_params = up_needs, up_reason, up_params
                        upgraded = True
                    else:
                        l2_conf = up_conf
            except Exception as e:
                logger.warning(f"【Router.L2.upgrade】异常: {e}")

        # ========== 8. 兜底 ==========
        if l2_conf < L2_CONFIDENCE_DROP:
            logger.info(
                f"【Router.L2】最终 conf={l2_conf:.2f} < {L2_CONFIDENCE_DROP} → CHAT"
            )
            return RoutingResult(
                intent=Intent.CHAT, confidence=l2_conf,
                source="l2_final_low_conf", domain=domain, upgraded=upgraded,
            )

        # ========== 9. 缓存 ==========
        if l2_conf >= CACHE_L2_THRESHOLD and not upgraded:
            intent_cache.set(ck_l2, {
                "intent": l2_intent.value, "confidence": l2_conf,
                "needs_agent": l2_needs_agent, "reasoning": l2_reason, "params": l2_params,
            })

        return RoutingResult(
            intent=l2_intent, confidence=l2_conf, params=l2_params,
            source="l2_llm_upgraded" if upgraded else "l2_llm",
            reasoning=l2_reason, needs_agent=l2_needs_agent,
            domain=domain, upgraded=upgraded,
        )

    @staticmethod
    def _domain_fallback(domain: str, has_attachment: bool) -> Intent:
        """L2 判 OUT_OF_DOMAIN 时的域内兜底（不直接降到 chat）。

        理由：L1 已经判了 domain（置信度通常 0.85+），说明领域是可信的；
        L2 判 OUT_OF_DOMAIN 只是"说不出具体意图"，不代表该降级到 chat。
        chat skill 没有领域上下文，降级过去只会瞎答，体验更差。
        """
        if domain == "content":
            # content 域：无附件 → 大概率问历史知识库；有附件 → 问本次附件
            return Intent.KNOWLEDGE_QUERY if not has_attachment else Intent.DOCUMENT_QA
        if domain == "image":
            return Intent.IMAGE_UNDERSTANDING if has_attachment else Intent.IMAGE_GENERATION
        # video 域意图很细分，无明确意图时降 chat 更安全
        return Intent.CHAT

    # ==================== LLM 调用 ====================
    def _call_l1(
        self, text, has_att, att_types, hint: Optional[str] = None, has_knowledge: bool = False,   # ⭐ 新增
    ) -> dict:
        from app.infrastructure.clients.model_manager import model_manager

        # ⭐ 长文本截断保护：头 2000 + 尾 500，防止长故事挤占 num_ctx
        if len(text) > _L1_MAX_CHARS:
            head = text[:_L1_HEAD_CHARS]
            tail = text[-_L1_TAIL_CHARS:]
            text_for_l1 = (
                f"{head}\n\n...[中间省略 {len(text) - _L1_MAX_CHARS} 字]...\n\n{tail}"
            )
            logger.info(
                f"【Router.L1】输入过长({len(text)}字)，截断为 {len(text_for_l1)} 字送入分类"
            )
        else:
            text_for_l1 = text

        # 有 hint 时格式化为提示行；无 hint 时填空
        if hint:
            hint_line = f"{hint}（规则层预判，仅供参考，你有最终决策权）"
        else:
            hint_line = "无"

        user_msg = domain_prompt.DOMAIN_USER_TEMPLATE.format(
            text=text_for_l1,
            has_attachment="是" if has_att else "否",
            attachment_types="、".join(att_types) if att_types else "无",
            has_knowledge="是" if has_knowledge else "否",
            hint=hint_line,
        )
        raw = model_manager.chat(
            task_type=MODEL_KEY_L1,
            messages=[
                {"role": "system", "content": domain_prompt.DOMAIN_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            format="json",
        )
        return self._parse_json(raw)

    def _call_l2(self, text, domain, has_att, att_types, model_key: str = MODEL_KEY_L2, has_knowledge: bool = False) -> dict:
        from app.infrastructure.clients.model_manager import model_manager
        prompt = intent_prompts.L2_PROMPTS.get(domain, intent_prompts.L2_PROMPTS["general"])
        user_msg = intent_prompts.L2_USER_TEMPLATE.format(
            text=text,
            has_attachment="是" if has_att else "否",
            attachment_types="、".join(att_types) if att_types else "无",
            has_knowledge="是" if has_knowledge else "否",  # ⭐ 新增
        )
        raw = model_manager.chat(
            task_type=model_key,
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": user_msg},
            ],
            format="json",
        )
        return self._parse_json(raw)

    # ==================== 校验 ====================

    def _validate_l2(self, data: dict, domain: str):
        intent_str = (data.get("intent") or "").strip()
        if intent_str == "OUT_OF_DOMAIN" or not intent_str:
            return None

        try:
            intent = Intent(intent_str)
        except ValueError:
            logger.warning(f"【Router.L2】非法 intent={intent_str}")
            return None

        if intent not in INTENT_CATEGORIES.get(domain, []):
            logger.warning(f"【Router.L2】intent={intent.value} 不属于 domain={domain} → OUT_OF_DOMAIN")
            return None

        conf = float(data.get("confidence", 0.0))
        needs_agent = bool(data.get("needs_agent", False))
        reasoning = data.get("reasoning", "")
        params = data.get("params", {}) or {}
        if not isinstance(params, dict):
            params = {}

        return intent, conf, needs_agent, reasoning, params

    @staticmethod
    def _build_result_from_l2(domain: str, cached: dict) -> RoutingResult:
        try:
            intent = Intent(cached["intent"])
        except (ValueError, KeyError):
            return RoutingResult(intent=Intent.CHAT, confidence=0.0, source="cache_invalid", domain=domain)
        return RoutingResult(
            intent=intent,
            confidence=float(cached.get("confidence", 0.0)),
            params=cached.get("params", {}) or {},
            source="cache",
            reasoning=cached.get("reasoning", ""),
            needs_agent=bool(cached.get("needs_agent", False)),
            domain=domain,
        )

    @staticmethod
    def _parse_json(raw: str) -> dict:
        raw = (raw or "").strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            l, r = raw.find("{"), raw.rfind("}")
            if l >= 0 and r > l:
                try:
                    return json.loads(raw[l:r + 1])
                except Exception:
                    pass
            return {}


intent_router = IntentRouter()
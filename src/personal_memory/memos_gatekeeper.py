"""Two-stage Memos gatekeeper: deterministic rules, tag routing, quote framing, and optional AI classification."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

import httpx
from pydantic import BaseModel

logger = logging.getLogger(__name__)

FORCE_ALLOW_TAGS: frozenset[str] = frozenset({"入记忆", "memory"})

BLACKLIST_ALLOW_SUBTAGS: tuple[str, ...] = (
    "言论/感悟",
)

BLACKLIST_EXACT_OR_PREFIX_TAGS: tuple[str, ...] = (
    "不入记忆",
    "skip-memory",
    "nomemory",
    "言论",
    "金句",
    "词条",
    "段子",
    "随想/梦境",
    "梦境",
    "账单",
    "财务/账单",
    "发票",
    "订单",
    "剪藏",
)

QUOTE_FRAMING_PREFIX_TAGS: tuple[str, ...] = (
    "言论/金句",
    "言论",
    "读书笔记",
    "摘抄",
    "人物/",
)

TAG_DOMAIN_ROUTES: tuple[tuple[str, str], ...] = (
    ("私密/", "emotion_private"),
    ("情感/私密", "emotion_private"),
    ("关系/私密", "emotion_private"),
    ("技术/", "work"),
    ("工作/", "work"),
    ("成长/职业选择", "work"),
    ("健康/", "health"),
    ("财务/", "finance"),
    ("金融/", "finance"),
)

REJECT_AI_KINDS: frozenset[str] = frozenset(
    {"bill_or_receipt", "joke", "dream", "trivial", "quote_only"}
)

QUOTE_FRAMING_AI_KINDS: frozenset[str] = frozenset(
    {"reading_reflection", "quote_with_reflection"}
)

QUOTE_FRAMING_PREFIX = (
    "[背景说明：以下内容包含用户收藏的名言、书摘或他人观点，并非用户本人的亲身经历。"
    "请仅提取用户明确表达的个人认同、兴趣方向或自我反思，切勿将引文中的第一人称叙述当作用户本人的客观事实。]\n\n"
)

_TAG_TOKEN_RE = re.compile(r"#[^\s#]+")
_INLINE_TAG_RE = re.compile(r"(?:^|\s)#([^\s#]+)")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMOJI_PLACEHOLDER_RE = re.compile(r"\[表情[^\]]*\]")
_PUNCT_AND_SPACE_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)

_AI_SYSTEM_PROMPT = """你是一个个人认知记忆库的准入分类器。用户会把各种杂乱笔记存进 Memos（个人思考、读书感悟、名言摘抄、段子、梦境、账单截图、订单报价、打卡等）。请判断这条笔记是否值得进入长期个人记忆库，并返回严格 JSON 对象（不要输出多余文字）：

{
  "ingest": true/false,
  "kind": "self_thought" | "reading_reflection" | "quote_with_reflection" | "quote_only" | "joke" | "dream" | "bill_or_receipt" | "trivial",
  "domain": "thought" | "work" | "health" | "finance" | "emotion_private",
  "needs_quote_framing": true/false,
  "reason": "简短中文原因"
}

判断标准：
1. 拒绝（ingest=false）：
   - bill_or_receipt：账单、订单号、酒店/商品报价、消费流水、发票
   - joke：段子、梗、网络笑话、调侃吐槽无个人经历
   - dream：梦境记录（虚构场景，不应作为现实记忆）
   - trivial：纯打卡、无信息量短句、纯链接无评价、软件引导文案
   - quote_only：纯名人名言/书摘/词条抄录，且**没有任何**用户自己的评论、反思或应用
2. 放行（ingest=true）：
   - self_thought：用户本人的经历、感受、决策、计划、观点、偏好、技术探索
   - reading_reflection：读书/看视频/听课后的心得，且包含用户自己的思考
   - quote_with_reflection：引用他人观点并附带了用户明确的认同/反思
3. needs_quote_framing：只要正文含有他人引文、书摘、名言、转述观点，就设为 true，防止把他人第一人称误认成用户事实。
4. domain 归类：技术/工作/研发/职业选择 -> work；身体/医疗/作息/锻炼 -> health；理财/投资/资产 -> finance；高度私密的亲密关系/创伤倾诉 -> emotion_private；其余 -> thought。"""

AIClassifierFn = Callable[[str, list[str], int], Awaitable[dict[str, Any]]]


class GatekeeperDecision(BaseModel):
    """Outcome of evaluating a single Memos note before memory ingestion."""

    ingest: bool
    domain: str = "thought"
    kind: str = "self_thought"
    needs_quote_framing: bool = False
    stage: Literal["rule", "ai", "force_allow", "disabled"] = "rule"
    reason: str = ""


def _normalize_tags(tags: Sequence[str], *, content: str = "") -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    candidates: list[str] = [str(raw) for raw in tags]
    if content:
        # Strip URLs first so URL fragments (https://...#anchor) are not treated as tags
        content_no_urls = _URL_RE.sub(" ", content)
        candidates.extend(_INLINE_TAG_RE.findall(content_no_urls))
    for raw in candidates:
        cleaned = raw.strip().lstrip("#").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)
    return normalized


def _matches_rule_tag(tag: str, rule: str) -> bool:
    if rule.endswith("/"):
        return tag.startswith(rule) or tag == rule[:-1]
    return tag == rule or tag.startswith(f"{rule}/")


def _extract_tag_domain(tags: Sequence[str]) -> str | None:
    for tag in tags:
        for rule, domain in TAG_DOMAIN_ROUTES:
            if _matches_rule_tag(tag, rule):
                return domain
    return None


def _is_blacklist_allow_subtag(tag: str) -> bool:
    return any(_matches_rule_tag(tag, allow) for allow in BLACKLIST_ALLOW_SUBTAGS)


def _has_quote_tag(tags: Sequence[str]) -> bool:
    return any(
        _matches_rule_tag(tag, rule)
        for tag in tags
        if not _is_blacklist_allow_subtag(tag)
        for rule in QUOTE_FRAMING_PREFIX_TAGS
    )


def _has_blacklist_tag(tags: Sequence[str]) -> str | None:
    for tag in tags:
        if _is_blacklist_allow_subtag(tag):
            continue
        for rule in BLACKLIST_EXACT_OR_PREFIX_TAGS:
            if _matches_rule_tag(tag, rule):
                return tag
    return None


def _is_flomo_boilerplate(content: str) -> bool:
    lowered = content.lower()
    if "help.flomoapp.com" in lowered:
        return True
    if "👋，吾友" in content and "flomo" in lowered:
        return True
    return False


def _strip_noise_for_length(content: str) -> str:
    text = _TAG_TOKEN_RE.sub(" ", content)
    text = _URL_RE.sub(" ", text)
    text = _EMOJI_PLACEHOLDER_RE.sub(" ", text)
    return _PUNCT_AND_SPACE_RE.sub("", text)


def _constrain_domain(
    candidate: str | None,
    *,
    allowed_domains: Sequence[str] | None,
    default_domain: str,
) -> str:
    allowed = [d.strip() for d in (allowed_domains or ()) if d and d.strip()]
    if not allowed:
        return (candidate or default_domain).strip() or "thought"
    if candidate and candidate in allowed:
        return candidate
    if default_domain in allowed:
        return default_domain
    return allowed[0]


def _parse_ai_json(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    match = _CODE_FENCE_RE.search(text)
    if match:
        payload = match.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("No JSON object found in AI gatekeeper response")
        payload = text[start : end + 1]
    parsed = json.loads(payload)
    if not isinstance(parsed, dict):
        raise ValueError("AI gatekeeper response is not a JSON object")
    return parsed


def apply_quote_framing(content: str, decision: GatekeeperDecision) -> str:
    """Prepend anti-misattribution framing when needed without duplicating it."""
    if not decision.needs_quote_framing:
        return content
    if content.startswith(QUOTE_FRAMING_PREFIX):
        return content
    return f"{QUOTE_FRAMING_PREFIX}{content}"


class MemosGatekeeper:
    """Two-stage gatekeeper filtering noisy Memos notes and routing domains safely."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        ai_enabled: bool = False,
        min_chars: int = 12,
        llm_base_url: str = "",
        llm_api_key: str = "",
        llm_model: str = "deepseek-flash",
        timeout_seconds: float = 15.0,
        max_tokens: int = 4096,
        stream: bool = True,
        reasoning_effort: str | None = "none",
        ai_classifier: AIClassifierFn | None = None,
    ) -> None:
        self.enabled = enabled
        self.ai_enabled = ai_enabled
        self.min_chars = max(0, int(min_chars))
        self.llm_base_url = llm_base_url.strip().rstrip("/")
        self.llm_api_key = llm_api_key.strip()
        self.llm_model = llm_model.strip() or "deepseek-flash"
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.max_tokens = max(256, int(max_tokens))
        self.stream = bool(stream)
        self.reasoning_effort = reasoning_effort
        self._ai_classifier = ai_classifier

    async def _classify_with_ai(
        self,
        content: str,
        tags: list[str],
        attachment_count: int,
    ) -> dict[str, Any]:
        if self._ai_classifier is not None:
            return await self._ai_classifier(content, tags, attachment_count)

        user_payload = json.dumps(
            {
                "tags": tags,
                "attachment_count": attachment_count,
                "content": content[:3000],
            },
            ensure_ascii=False,
        )
        headers = {
            "Authorization": f"Bearer {self.llm_api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": self.llm_model,
            "messages": [
                {"role": "system", "content": _AI_SYSTEM_PROMPT},
                {"role": "user", "content": user_payload},
            ],
            "temperature": 0,
            "max_tokens": self.max_tokens,
        }
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        if self.stream:
            body["stream"] = True
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                async with client.stream(
                    "POST",
                    f"{self.llm_base_url}/chat/completions",
                    headers=headers,
                    json=body,
                ) as resp:
                    resp.raise_for_status()
                    content_type = (resp.headers.get("content-type") or "").lower()
                    if content_type.startswith("application/json"):
                        data = json.loads((await resp.aread()).decode("utf-8"))
                        message_content = data["choices"][0]["message"]["content"]
                    else:
                        parts: list[str] = []
                        async for raw_line in resp.aiter_lines():
                            line = raw_line.strip()
                            if not line or not line.startswith("data:"):
                                continue
                            payload = line[5:].strip()
                            if payload == "[DONE]":
                                break
                            chunk = json.loads(payload)
                            choices = chunk.get("choices") or []
                            if not choices:
                                continue
                            delta = choices[0].get("delta") or {}
                            text = delta.get("content")
                            if isinstance(text, str) and text:
                                parts.append(text)
                        message_content = "".join(parts)
            return _parse_ai_json(str(message_content or ""))

        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(
                f"{self.llm_base_url}/chat/completions",
                headers=headers,
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()
        message_content = data["choices"][0]["message"]["content"]
        return _parse_ai_json(str(message_content or ""))

    async def evaluate(
        self,
        *,
        content: str,
        tags: Sequence[str],
        attachment_count: int = 0,
        allowed_domains: Sequence[str] | None = None,
        default_domain: str = "thought",
    ) -> GatekeeperDecision:
        if not self.enabled:
            return GatekeeperDecision(
                ingest=True,
                domain=_constrain_domain(
                    default_domain,
                    allowed_domains=allowed_domains,
                    default_domain=default_domain,
                ),
                kind="self_thought",
                stage="disabled",
                reason="gatekeeper_disabled",
            )

        norm_tags = _normalize_tags(tags, content=content)
        tag_domain = _extract_tag_domain(norm_tags)
        rule_quote = _has_quote_tag(norm_tags)

        # Force-allow tags override blacklist, length checks, and AI rejection
        if any(tag in FORCE_ALLOW_TAGS or tag.lower() in FORCE_ALLOW_TAGS for tag in norm_tags):
            return GatekeeperDecision(
                ingest=True,
                domain=_constrain_domain(
                    tag_domain,
                    allowed_domains=allowed_domains,
                    default_domain=default_domain,
                ),
                kind="reading_reflection" if rule_quote else "self_thought",
                needs_quote_framing=rule_quote,
                stage="force_allow",
                reason="force_allow_tag",
            )

        matched_blacklist = _has_blacklist_tag(norm_tags)
        if matched_blacklist is not None:
            return GatekeeperDecision(
                ingest=False,
                domain=_constrain_domain(
                    default_domain,
                    allowed_domains=allowed_domains,
                    default_domain=default_domain,
                ),
                kind="blacklisted",
                stage="rule",
                reason=f"blacklist_tag:{matched_blacklist}",
            )

        if _is_flomo_boilerplate(content):
            return GatekeeperDecision(
                ingest=False,
                domain=_constrain_domain(
                    default_domain,
                    allowed_domains=allowed_domains,
                    default_domain=default_domain,
                ),
                kind="boilerplate",
                stage="rule",
                reason="flomo_onboarding_boilerplate",
            )

        substantive = _strip_noise_for_length(content)
        if len(substantive) < self.min_chars:
            return GatekeeperDecision(
                ingest=False,
                domain=_constrain_domain(
                    default_domain,
                    allowed_domains=allowed_domains,
                    default_domain=default_domain,
                ),
                kind="trivial",
                stage="rule",
                reason="too_short_after_stripping_tags",
            )

        stage1_decision = GatekeeperDecision(
            ingest=True,
            domain=_constrain_domain(
                tag_domain,
                allowed_domains=allowed_domains,
                default_domain=default_domain,
            ),
            kind="reading_reflection" if rule_quote else "self_thought",
            needs_quote_framing=rule_quote,
            stage="rule",
            reason=f"tag_route:{tag_domain}" if tag_domain else "default_allow",
        )

        if not self.ai_enabled:
            return stage1_decision
        if self._ai_classifier is None and not (self.llm_base_url and self.llm_api_key):
            logger.debug("Memos AI gatekeeper enabled but LLM endpoint/key missing; falling back to rule stage")
            return stage1_decision

        try:
            ai_res = await self._classify_with_ai(content, norm_tags, attachment_count)
            ai_kind = str(ai_res.get("kind") or "self_thought").strip()
            ai_ingest = bool(ai_res.get("ingest", True))
            ai_reason = str(ai_res.get("reason") or "").strip()
            ai_domain_raw = str(ai_res.get("domain") or "").strip() or None
            ai_quote = bool(ai_res.get("needs_quote_framing", False))

            if not ai_ingest or ai_kind in REJECT_AI_KINDS:
                return GatekeeperDecision(
                    ingest=False,
                    domain=stage1_decision.domain,
                    kind=ai_kind if ai_kind in REJECT_AI_KINDS else "trivial",
                    stage="ai",
                    reason=ai_reason or f"ai_rejected:{ai_kind}",
                )

            resolved_domain = _constrain_domain(
                tag_domain or ai_domain_raw,
                allowed_domains=allowed_domains,
                default_domain=default_domain,
            )
            needs_quote_framing = (
                rule_quote or ai_quote or ai_kind in QUOTE_FRAMING_AI_KINDS
            )
            return GatekeeperDecision(
                ingest=True,
                domain=resolved_domain,
                kind=ai_kind,
                needs_quote_framing=needs_quote_framing,
                stage="ai",
                reason=ai_reason or f"ai_allowed:{ai_kind}",
            )
        except Exception as exc:
            logger.warning(
                "Memos AI gatekeeper failed; failing open to Stage-1 rule decision: %s",
                exc,
            )
            return stage1_decision

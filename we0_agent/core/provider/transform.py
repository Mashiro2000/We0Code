"""Provider-specific message transformation and caching."""
import re
from typing import Any, Dict, List, Literal


# ---------------------------------------------------------------------------
# Provider 判断辅助
# ---------------------------------------------------------------------------

def _is_anthropic(provider_id: str, model_id: str) -> bool:
    """Check if provider/model is Anthropic."""
    pid = provider_id.lower()
    mid = model_id.lower()
    return (
            pid == "anthropic"
            or "anthropic" in pid
            or "anthropic" in mid
            or "claude" in mid
    )


def _is_bedrock(provider_id: str) -> bool:
    return "bedrock" in provider_id.lower()


def _is_mistral(provider_id: str, model_id: str) -> bool:
    pid = provider_id.lower()
    mid = model_id.lower()
    return pid == "mistral" or "mistral" in mid or "devstral" in mid


def _is_claude(model_id: str) -> bool:
    """Check if model is Claude."""
    return "claude" in model_id.lower()


# ---------------------------------------------------------------------------
# normalize_messages
# ---------------------------------------------------------------------------

def _normalize_tool_call_id_claude(tc_id: str) -> str:
    """Claude: 只保留 [a-zA-Z0-9_-]，其余替换为 _"""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", tc_id)


def _normalize_tool_call_id_mistral(tc_id: str) -> str:
    """Mistral: 移除非字母数字，截断为9位，不足补0"""
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", tc_id)
    return cleaned[:9].ljust(9, "0")


def _normalize_tool_id_in_part(part: Dict[str, Any], normalizer) -> Dict[str, Any]:
    """Normalize tool_call_id in tool-call / tool-result parts."""
    part_type = part.get("type", "")
    if part_type not in ("tool_call", "tool_result", "tool-call", "tool-result"):
        return part
    new_part = dict(part)
    if "tool_call_id" in part:
        new_part["tool_call_id"] = normalizer(part["tool_call_id"])
    if "toolCallId" in part:
        new_part["toolCallId"] = normalizer(part["toolCallId"])
    return new_part


def normalize_messages(
        msgs: List[Dict[str, Any]],
        provider_id: str,
        model_id: str,
) -> List[Dict[str, Any]]:
    if _is_anthropic(provider_id, model_id):
        cleaned: List[Dict[str, Any]] = []
        for msg in msgs:
            content = msg.get("content")
            if isinstance(content, str):
                if content == "" and not msg.get("tool_calls"):
                    continue
                cleaned.append(msg)
            elif isinstance(content, list):
                filtered = [
                    p for p in content
                    if not (
                            isinstance(p, dict)
                            and p.get("type") in ("text", "reasoning")
                            and p.get("text", "") == ""
                    )
                ]
                if not filtered:
                    continue
                cleaned.append({**msg, "content": filtered})
            else:
                cleaned.append(msg)
        msgs = cleaned

    if _is_claude(model_id):
        result: List[Dict[str, Any]] = []
        for msg in msgs:
            role = msg.get("role", "")
            content = msg.get("content")
            if role in ("assistant", "tool") and isinstance(content, list):
                new_content = [
                    _normalize_tool_id_in_part(p, _normalize_tool_call_id_claude)
                    if isinstance(p, dict) else p
                    for p in content
                ]
                result.append({**msg, "content": new_content})
            else:
                result.append(msg)
        return result

    if _is_mistral(provider_id, model_id):
        result2: List[Dict[str, Any]] = []
        for i, msg in enumerate(msgs):
            role = msg.get("role", "")
            content = msg.get("content")
            next_msg = msgs[i + 1] if i + 1 < len(msgs) else None

            if role in ("assistant", "tool") and isinstance(content, list):
                new_content = [
                    _normalize_tool_id_in_part(p, _normalize_tool_call_id_mistral)
                    if isinstance(p, dict) else p
                    for p in content
                ]
                result2.append({**msg, "content": new_content})
            else:
                result2.append(msg)

            if role == "tool" and next_msg and next_msg.get("role") == "user":
                result2.append({
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Done."}],
                })
        return result2

    return msgs


# ---------------------------------------------------------------------------
# apply_caching
# ---------------------------------------------------------------------------

def _set_cache_on_content_block(msg: Dict[str, Any], cache_field: str, cache_value: Dict[str, Any]) -> None:
    """Set cache marker on last cacheable content block."""
    content = msg.get("content")
    if isinstance(content, str):
        if not content:
            return
        msg["content"] = [{"type": "text", "text": content, cache_field: cache_value}]
    elif isinstance(content, list) and content:
        for index in range(len(content) - 1, -1, -1):
            block = content[index]
            if not isinstance(block, dict):
                continue
            block_map: dict[str, object] = {
                key: value for key, value in block.items() if isinstance(key, str)
            }
            if block_map.get("type") != "tool_reference":
                block_map[cache_field] = cache_value
                content[index] = block_map
                return


def _set_cache_on_message(msg: Dict[str, Any], cache_field: str, cache_value: Dict[str, Any]) -> None:
    """Set cache marker at message level."""
    msg[cache_field] = cache_value


def _dedupe_cache_targets(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    targets: List[Dict[str, Any]] = []
    seen_ids: set[int] = set()
    for msg in candidates:
        obj_id = id(msg)
        if obj_id in seen_ids:
            continue
        seen_ids.add(obj_id)
        targets.append(msg)
    return targets


def apply_caching(
        msgs: List[Dict[str, Any]],
        provider_id: str,
        strategy: Literal["default", "last_user_only"] = "default",
) -> List[Dict[str, Any]]:
    system = [m for m in msgs if m.get("role") == "system"][:2]
    non_system = [m for m in msgs if m.get("role") != "system"]

    if strategy == "last_user_only":
        last_user = next((m for m in reversed(non_system) if m.get("role") == "user"), None)
        targets = _dedupe_cache_targets(system + ([last_user] if last_user is not None else []))
    else:
        targets = _dedupe_cache_targets(system + non_system[-2:])

    for msg in targets:
        if _is_bedrock(provider_id):
            _set_cache_on_message(msg, "cache_point", {"type": "default"})
        else:
            _set_cache_on_content_block(msg, "cache_control", {"type": "ephemeral"})

    return msgs


# ---------------------------------------------------------------------------
# message() — composition entry point
# ---------------------------------------------------------------------------

def message(
        msgs: List[Dict[str, Any]],
        provider_id: str,
        model_id: str,
        cache_strategy: Literal["default", "off", "last_user_only"] = "default",
) -> List[Dict[str, Any]]:
    msgs = normalize_messages(msgs, provider_id, model_id)

    if _is_anthropic(provider_id, model_id) and cache_strategy != "off":
        msgs = apply_caching(msgs, provider_id, strategy=cache_strategy)

    return msgs

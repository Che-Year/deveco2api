# -*- coding: utf-8 -*-
"""用量归一化：上游 usage 字段 -> Anthropic 三段式 / OpenAI 去伪缓存 / 估算口径。

从 anthropic.py 抽出（anthropic.py 保留旧名字的 re-export）。上游 DevEco 的
``prompt_tokens_details.cached_tokens`` 恒等于 ``prompt_tokens - 1``，是伪缓存，不采信；
只认明确的 ``prompt_cache_hit_tokens`` / ``cache_read_input_tokens`` / ``cache_creation_input_tokens``。
"""

from __future__ import annotations

from typing import Any, Optional


def _cache_hits(usage: dict) -> int | None:
    """优先采用明确的命中计数，过滤 DevEco 新请求也返回的总输入减一。"""
    prompt = usage.get("prompt_tokens")
    for key in ("cache_read_input_tokens", "prompt_cache_hit_tokens"):
        hits = usage.get(key)
        if type(hits) is int and hits >= 0 and (type(prompt) is not int or hits <= prompt):
            return hits
    details = usage.get("prompt_tokens_details")
    hits = details.get("cached_tokens") if isinstance(details, dict) else None
    if type(prompt) is not int or type(hits) is not int or not 0 <= hits <= prompt:
        return None
    if hits > 0 and hits == prompt - 1:
        return None
    return hits


def _extract_anthropic_usage(usage: Any) -> dict[str, int]:
    """将上游输入总数拆分为普通输入、缓存读取和缓存写入。"""
    if not isinstance(usage, dict):
        return {
            "input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 0,
        }
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    cache_read = _cache_hits(usage) or 0
    cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
    # OpenAI 的总输入包含读取和写入缓存的部分；Anthropic 分三项报告。
    # 若上游是 Anthropic 原生形态（input_tokens 本身已是不含缓存的值），不做扣除。
    if "prompt_tokens" in usage:
        input_tokens = max(0, prompt_tokens - cache_read - cache_creation)
    else:
        input_tokens = max(0, prompt_tokens)
    return {
        "input_tokens": input_tokens,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_creation,
        "output_tokens": output_tokens,
    }


def normalize_openai_cache(usage: Any, cumulative: dict | None = None) -> None:
    """OpenAI 透传路径：两种协议采用相同的命中数，保留其他 token 明细。"""
    if not isinstance(usage, dict):
        return
    hits = _cache_hits(cumulative if cumulative is not None else usage)
    details = usage.get("prompt_tokens_details")
    if hits is not None:
        if not isinstance(details, dict):
            details = usage["prompt_tokens_details"] = {}
        details["cached_tokens"] = hits
    elif isinstance(details, dict):
        details.pop("cached_tokens", None)
        if not details:
            del usage["prompt_tokens_details"]


def _estimate_text_tokens(text: str) -> int:
    """粗略估算一段文本的 token 数（英文约 4 字符/token，CJK 约 1 字/token）。"""
    if not text:
        return 0
    wide = sum(1 for ch in text if ord(ch) >= 0x2E80)  # CJK 及全角标点
    narrow = len(text) - wide
    return wide + (narrow + 3) // 4


# 四个分量的统一名字：普通输入 / 缓存读取 / 缓存写入 / 输出。
USAGE_FIELDS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
)


def _nonneg_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 0 else None


def normalize_monitor_usage(usage: Any) -> Optional[dict[str, Any]]:
    """把上游 usage 归一化为监控用的四项口径，并标注统计是否完整。

    与 ``_extract_anthropic_usage``（面向客户端、尽力给出一个数）不同，监控只采信可核验字段：

    - 上游没给 usage（None / 空 dict）→ 返回 ``None``，表示这次请求“未上报”。
    - OpenAI 形态（有 prompt_tokens）：prompt_tokens 是“未缓存 + 缓存读 + 缓存写”的总数，
      普通输入 = prompt_tokens − cache_read − cache_creation（下限 0，负数视为不完整），
      绝不与拆分项重复相加。缓存读/写字段若缺失或不是非负整数，则无法确认是否完整 → 不完整。
    - Anthropic 原生形态（无 prompt_tokens、有 input_tokens）：三项本身互不重叠，直接相加得总数。
    - 输出数（completion_tokens / output_tokens）缺失或不是非负整数 → 不完整。
    - 缓存读取对 prompt_tokens_details.cached_tokens 仍过滤 DevEco 的“总输入减一”假值；
      假值过滤掉后同样视为不完整。
    - 不完整时仍保留已知道的数（供展示），但 ``complete=False``；缓存命中率只统计完整记录。
    """
    if not isinstance(usage, dict) or not usage:
        return None
    result: dict[str, Any] = {
        "prompt_tokens": 0,
        "input_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "output_tokens": 0,
        "complete": False,
    }
    out_raw = usage.get("completion_tokens") if "completion_tokens" in usage else usage.get("output_tokens")
    output_ok = _nonneg_int(out_raw) is not None
    if output_ok:
        result["output_tokens"] = out_raw

    if "prompt_tokens" in usage:
        prompt = _nonneg_int(usage.get("prompt_tokens"))
        if prompt is None:
            return result
        read_reliable = (
            _nonneg_int(usage.get("cache_read_input_tokens")) is not None
            or _nonneg_int(usage.get("prompt_cache_hit_tokens")) is not None
            or (
                isinstance(usage.get("prompt_tokens_details"), dict)
                and "cached_tokens" in usage["prompt_tokens_details"]
                and _cache_hits(usage) is not None
            )
            or usage.get("cache_read_input_tokens") == 0
            or usage.get("prompt_cache_hit_tokens") == 0
            or (
                isinstance(usage.get("prompt_tokens_details"), dict)
                and _nonneg_int(usage["prompt_tokens_details"].get("cached_tokens")) == 0
            )
        )
        cache_read = _cache_hits(usage)
        cache_read_ok = cache_read is not None
        cache_read = cache_read if cache_read is not None else 0
        creation = _nonneg_int(usage.get("cache_creation_input_tokens")) if "cache_creation_input_tokens" in usage else 0
        creation_ok = creation is not None
        creation = creation if creation is not None else 0
        result["prompt_tokens"] = prompt
        result["cache_read_input_tokens"] = cache_read
        result["cache_creation_input_tokens"] = creation
        uncached = prompt - cache_read - creation
        result["input_tokens"] = max(0, uncached)
        result["complete"] = bool(output_ok and cache_read_ok and read_reliable and creation_ok and uncached >= 0)
        return result

    if "input_tokens" in usage:
        raw_in = _nonneg_int(usage.get("input_tokens"))
        cache_read = _nonneg_int(usage.get("cache_read_input_tokens", 0))
        creation = _nonneg_int(usage.get("cache_creation_input_tokens", 0))
        if raw_in is None:
            return result
        cache_read = cache_read if cache_read is not None else -1
        creation = creation if creation is not None else -1
        result["input_tokens"] = raw_in
        result["cache_read_input_tokens"] = max(0, cache_read)
        result["cache_creation_input_tokens"] = max(0, creation)
        complete = output_ok and cache_read >= 0 and creation >= 0
        result["prompt_tokens"] = raw_in + max(0, cache_read) + max(0, creation)
        result["complete"] = complete
        return result

    return result

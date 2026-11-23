"""Token usage normalization and approximate cost calculation.

The model service is the source of truth for tokens. Prices change, so the
app does not silently assume a tariff: rates live in ``ai.pricing`` and a
zero rate means "not configured" rather than "free".
"""

TOKEN_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_hit_tokens",
    "cache_miss_tokens",
)


def _as_int(value):
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def normalize_usage(raw):
    """Return a stable usage dict, or {} when the provider supplied none."""
    if not isinstance(raw, dict):
        return {}
    prompt = _as_int(raw.get("prompt_tokens") or raw.get("input_tokens"))
    completion = _as_int(raw.get("completion_tokens") or raw.get("output_tokens"))
    total = _as_int(raw.get("total_tokens")) or (prompt + completion)
    if not (prompt or completion or total):
        return {}

    cache_hit = _as_int(raw.get("prompt_cache_hit_tokens"))
    if not cache_hit:
        details = raw.get("prompt_tokens_details")
        if isinstance(details, dict):
            cache_hit = _as_int(details.get("cached_tokens"))
    cache_miss = _as_int(raw.get("prompt_cache_miss_tokens"))
    if not cache_miss and prompt:
        cache_miss = max(0, prompt - cache_hit)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": cache_miss,
    }


def empty_usage():
    return {key: 0 for key in TOKEN_KEYS}


def add_usage(total, item):
    for key in TOKEN_KEYS:
        total[key] = int(total.get(key, 0)) + int(item.get(key, 0))
    return total


def pricing_from_config(config):
    ai = config.get("ai", {}) if isinstance(config, dict) else {}
    raw = ai.get("pricing", {}) if isinstance(ai, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    fallback_input = float(raw.get("input", 0) or 0)

    def rate(*names):
        for name in names:
            if name in raw:
                try:
                    return max(0.0, float(raw.get(name) or 0))
                except (TypeError, ValueError):
                    return 0.0
        return fallback_input

    return {
        "currency": str(raw.get("currency", "CNY") or "CNY"),
        "input_cache_hit": rate("input_cache_hit", "cache_hit"),
        "input_cache_miss": rate("input_cache_miss", "cache_miss", "input"),
        "output": rate("output", "output_per_million"),
    }


def estimate_cost(usage, pricing):
    """Return an estimated cost, or None when no usable rates are configured."""
    if not isinstance(usage, dict) or not pricing:
        return None
    hit_rate = float(pricing.get("input_cache_hit", 0) or 0)
    miss_rate = float(pricing.get("input_cache_miss", 0) or 0)
    output_rate = float(pricing.get("output", 0) or 0)
    if not (hit_rate or miss_rate or output_rate):
        return None
    prompt = int(usage.get("prompt_tokens", 0) or 0)
    hit = int(usage.get("cache_hit_tokens", 0) or 0)
    miss = int(usage.get("cache_miss_tokens", 0) or 0)
    if not (hit or miss):
        miss = prompt
    elif prompt and hit + miss != prompt:
        # Be conservative: unexplained prompt tokens are charged as misses.
        miss = max(miss, prompt - hit)
    completion = int(usage.get("completion_tokens", 0) or 0)
    return (
        hit * hit_rate / 1_000_000
        + miss * miss_rate / 1_000_000
        + completion * output_rate / 1_000_000
    )


def format_tokens(value):
    return f"{int(value or 0):,}"


def format_cost(value, currency="CNY"):
    if value is None:
        return "单价未配置"
    amount = max(0.0, float(value))
    symbol = {
        "CNY": "¥", "RMB": "¥", "元": "¥",
        "USD": "$", "EUR": "€",
    }.get(str(currency or "CNY").upper(), "")
    prefix = symbol or (str(currency or "").strip() + " " if currency else "")
    if amount and amount < 0.001:
        number = f"{amount:.6f}"
    elif amount < 0.1:
        number = f"{amount:.4f}"
    elif amount < 10:
        number = f"{amount:.3f}"
    else:
        number = f"{amount:.2f}"
    return prefix + number

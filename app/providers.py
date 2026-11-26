"""模型预设表：一个下拉里同时给出付费主力与免费兜底。

每条预设 = 供应商 + 接口地址 + 模型名 + 需要哪把 Key。
Key 按供应商分开存（DPAPI 加密文件里的一个映射），互不覆盖。
`tools_ok` 记录的是本机实测结论，不是宣传口径。
"""

# provider id -> 环境变量名（也用于 DPAPI 映射的键）
PROVIDER_ENV = {
    "deepseek": "DEEPSEEK_API_KEY",
    "zhipu": "ZHIPU_API_KEY",
    "agnes": "AGNES_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}

PROVIDER_LABELS = {
    "deepseek": "DeepSeek",
    "zhipu": "智谱 BigModel",
    "agnes": "Agnes",
    "openrouter": "OpenRouter",
}

PRESETS = [
    {
        "id": "deepseek-flash",
        "label": "DeepSeek 官方 · deepseek-flash（主力，收费）",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
        "tools_ok": True,
        "note": "工具调用最稳，长对话缓存便宜。",
    },
    {
        "id": "deepseek-chat",
        "label": "DeepSeek 官方 · deepseek-chat（收费）",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "tools_ok": True,
        "note": "旧名，行为与 flash 接近。",
    },
    {
        "id": "zhipu-glm-4-flash",
        "label": "智谱 GLM-4-Flash（免费兜底，实测可用）",
        "provider": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "tools_ok": True,
        "note": "2026-11-24 本机实测：带 tools 200，0.8 秒。适合小任务。",
    },
    {
        "id": "zhipu-glm-4.7-flash",
        "label": "智谱 GLM-4.7-Flash（免费，容易限流）",
        "provider": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4.7-flash",
        "tools_ok": False,
        "note": "实测多次 429（访问量过大），带 tools 会超时。当心。",
    },
    {
        "id": "zhipu-glm-4.6v-flash",
        "label": "智谱 GLM-4.6V-Flash（免费，视觉）",
        "provider": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4.6v-flash",
        "tools_ok": False,
        "note": "纯聊天可用，带 tools 实测 429；看图任务再选。",
    },
    {
        "id": "agnes-3.0-flash",
        "label": "Agnes · agnes-3.0-flash（消耗 Agnes 额度）",
        "provider": "agnes",
        "base_url": "https://apihub.agnes-ai.com/v1",
        "model": "agnes-3.0-flash",
        "tools_ok": True,
        "note": "实测带 tools 200，约 2 秒；会吃 Agnes 月度 Credits。",
    },
    {
        "id": "openrouter-custom",
        "label": "OpenRouter（模型名手填，有免费档）",
        "provider": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "",
        "tools_ok": None,
        "note": "账号下有 15 个免费模型；把模型名填进「模型」框，如 inclusionai/ling-3.2-flash:free。",
    },
]


def by_id(preset_id):
    for item in PRESETS:
        if item["id"] == preset_id:
            return item
    return None


def resolve_model_name(value):
    """把下拉显示名（label）还原成真模型名；已是模型名或自定义名则原样返回。

    v0.39.0：设置页曾把 currentText()（如「DeepSeek 官方 · deepseek-flash（主力，收费）」）
    直接存进 ai.model，请求时当模型 ID 发出去 → API 400。这里做纯字符串兜底：
    只精确匹配 PRESETS 的 label，绝不猜、不改自定义模型名。
    """
    text = str(value or "").strip()
    if not text:
        return text
    def _normalize(s):
        return (s.replace("（", "(").replace("）", ")")
                 .replace("，", ",").replace(" ", ""))

    normalized = _normalize(text)
    for item in PRESETS:
        label = str(item["label"] or "")
        if text == label or (label and normalized == _normalize(label)):
            return item["model"]
    return text


def find_for(provider, model, base_url=""):
    """按 provider+model 找回对应预设（用于设置页回显）。"""
    model = str(model or "").strip()
    base = str(base_url or "").strip().rstrip("/")
    for item in PRESETS:
        if item["provider"] != provider:
            continue
        if item["model"] != model:
            continue
        if base and item["base_url"].rstrip("/") != base:
            continue
        return item
    return None


def env_name(provider):
    return PROVIDER_ENV.get(str(provider or ""), "")


def label(provider):
    return PROVIDER_LABELS.get(str(provider or ""), str(provider or "未知"))

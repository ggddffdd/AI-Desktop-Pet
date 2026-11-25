"""ProviderAdapter：按供应商配置解析视觉模型路由（v0.14.0，阶段 2）。

问题背景（意见书 P1 + 决策 5）：视觉路由此前硬编码 ``deepseek-flash``，
而请求的 base_url / key 来自当前 ai.provider。切到 Agnes / OpenRouter 等
供应商时，会把 DeepSeek 的模型名发给别家 API——模型名与供应商不匹配，
轻则视觉请求失败，重则静默降级成非视觉模型。

当前真实配置就是 ``provider=agnes`` + ``model=agnes-3.0-flash``，却仍把
``deepseek-flash`` 当视觉模型——本模块修正它。

解析优先级：
1. ``ai.vision_model`` 显式配置 → 最高优先（用户/管理员明确指定）；
2. ``ai.provider`` 已知 → 按供应商能力选择：
   - deepseek → ``deepseek-flash``（该供应商专用视觉模型）；
   - 其他供应商 → 用 ``ai.model`` 主模型（多数现代主模型原生多模态；
     Agnes 3.0 flash 支持图文），**绝不把 deepseek-flash 发给别家**；
3. 无 provider 配置（历史缺省）→ ``deepseek-flash``，兼容 v0.12.0 既有行为
   与既有判据。

边界：本模块只做"模型名 → 供应商"的纯配置解析，不发网络、不碰 Qt、
不读密钥；调用方（ChatWorker）把返回的模型名作为 model_override 传给
既有 API 通道，base_url/key 仍由原供应商配置决定。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

DEEPSEEK_VISION_MODEL = "deepseek-flash"


def _provider_of(ai_cfg: Dict[str, Any]) -> str:
    provider = ai_cfg.get("provider") if isinstance(ai_cfg, dict) else None
    return str(provider or "").strip().lower()


def _main_model_of(ai_cfg: Dict[str, Any]) -> str:
    model = ai_cfg.get("model") if isinstance(ai_cfg, dict) else None
    return str(model or "").strip()


def vision_model_for(config: Optional[Dict[str, Any]]) -> str:
    """解析当前配置下应该使用的视觉模型名（永不返回空串）。

    ``ai.vision_model`` 显式配置优先；否则按 provider 能力选：
    DeepSeek 用专用视觉模型，其它供应商用其主模型；无 provider 时
    回落历史默认 ``deepseek-flash``（兼容既有缺省配置与判据）。
    """
    ai_cfg = config.get("ai", {}) if isinstance(config, dict) else {}
    if not isinstance(ai_cfg, dict):
        ai_cfg = {}
    configured = str(ai_cfg.get("vision_model") or "").strip()
    if configured:
        return configured
    provider = _provider_of(ai_cfg)
    if provider and provider != "deepseek":
        # 关键修复：别家的请求绝不带 DeepSeek 模型名。
        main_model = _main_model_of(ai_cfg)
        if main_model:
            return main_model
    return DEEPSEEK_VISION_MODEL


class ProviderAdapter:
    """供应商能力适配器（当前只做视觉模型解析，接口为将来扩展留位）。"""

    def __init__(self, config: Optional[Dict[str, Any]]):
        self.config = config if isinstance(config, dict) else {}

    @property
    def provider(self) -> str:
        ai_cfg = self.config.get("ai", {})
        return _provider_of(ai_cfg)

    def vision_model(self) -> str:
        return vision_model_for(self.config)

    def supports_explicit_vision_model(self) -> bool:
        """是否配置里显式指定了视觉模型（供日志/诊断用）。"""
        ai_cfg = self.config.get("ai", {})
        return bool(str(ai_cfg.get("vision_model") or "").strip()) if isinstance(ai_cfg, dict) else False

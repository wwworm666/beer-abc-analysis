"""Выбор модели на один вопрос. Старый ответ /api/bot/config означает Anthropic.

Клиент фиксирует ключ, модель и усилие для вопроса и всех его агентов. Изменение
настроек в соседнем потоке не меняет уже начатое исследование.

Провайдеры — только официальные API: Anthropic (Claude) и OpenAI (GPT-6 Astra, Responses).
ClaudeHub убран 2026-12-15 (docs/archive/kultura-claudehub.md): прежняя настройка «claudehub»
со старой версии сайта читается как OpenAI.
"""
from dataclasses import dataclass

from kultura_bot import settings
from kultura_bot.engine import claude

PROVIDERS = ('anthropic', 'openai')
LEGACY_PROVIDERS = {'claudehub': 'openai'}     # сайт до 2026-12-15 мог прислать прежний выбор


@dataclass(frozen=True)
class Selection:
    provider: str = 'anthropic'
    model: str = settings.MODEL
    effort: str = settings.EFFORT
    agent_effort: str = settings.AGENT_EFFORT


def selection(config=None):
    config = config or {}
    provider = config.get('provider') or 'anthropic'
    legacy = provider in LEGACY_PROVIDERS
    provider = LEGACY_PROVIDERS.get(provider, provider)
    if provider not in PROVIDERS:
        raise ValueError('Неизвестный провайдер модели')
    model = (None if legacy else config.get('model')) or (
        settings.OPENAI_MODEL if provider == 'openai' else settings.MODEL)
    if provider == 'openai' and model not in settings.OPENAI_MODELS:
        raise ValueError('Модели OpenAI нет в каталоге бота (settings.OPENAI_MODELS): ' + str(model))
    effort = config.get('effort') or (settings.OPENAI_EFFORT if provider == 'openai' else settings.EFFORT)
    agent_effort = config.get('agent_effort') or effort
    if effort not in settings.MODEL_EFFORTS or agent_effort not in settings.MODEL_EFFORTS:
        raise ValueError('Неизвестное усилие модели')
    if provider == 'openai':
        effort, agent_effort = fit_effort(model, effort), fit_effort(model, agent_effort)
    return Selection(provider, model, effort, agent_effort)


def fit_effort(model, wanted):
    """Уровень рассуждения, который модель OpenAI принимает: wanted, если он в её списке
    (settings.OPENAI_MODELS[model]['efforts']); иначе ближайший ниже по шкале MODEL_EFFORTS
    (GPT-6.2 Sol и «max» -> «xhigh»); ниже нет — самый низкий из её списка."""
    allowed = settings.OPENAI_MODELS[model]['efforts']
    if wanted in allowed:
        return wanted
    scale = settings.MODEL_EFFORTS
    lower = [e for e in allowed if wanted in scale and scale.index(e) < scale.index(wanted)]
    return max(lower, key=scale.index) if lower else min(allowed, key=scale.index)


def api_key(config, selected):
    return str((config or {}).get(selected.provider + '_key') or '')


class BoundClient:
    def __init__(self, client, selected):
        self.client = client
        self.provider = selected.provider
        self.model = selected.model
        self.effort = selected.effort
        self.agent_effort = selected.agent_effort

    def __getattr__(self, name):
        return getattr(self.client, name)


def client_for(key, selected):
    if selected.provider == 'openai':
        from kultura_bot.engine import astra
        return BoundClient(astra.client_for(key), selected)
    return BoundClient(claude.client_for(key), selected)


def check_key(key, selected):
    if selected.provider == 'openai':
        from kultura_bot.engine import astra
        return astra.check_key(key, selected.model)
    return claude.check_key(key)


def describe_error(exc, selected, secrets=()):
    if selected.provider == 'openai':
        from kultura_bot.engine import astra
        return astra.describe_error(exc, secrets, selected.model)
    return claude.describe_error(exc, secrets)


def cost_usd(client, model, usage, speed):
    if getattr(client, 'provider', '') == 'openai':
        from kultura_bot.engine import astra
        # Снимок с датой или незнакомое имя в ответе — по цене модели, которую запросили.
        return astra.cost_usd(usage, speed, model if astra.catalog_model(model) else client.model)
    return claude.cost_usd(model, usage, speed)


def timing_profile(mode, selected, fast=False):
    """Astra learns its own timings; retain legacy Anthropic statistics unchanged."""
    if selected.provider != 'openai':
        return mode
    return ':'.join((mode, selected.provider, selected.model, selected.effort,
                     selected.agent_effort, 'fast' if fast else 'standard'))

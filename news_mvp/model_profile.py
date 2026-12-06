"""Persistable admin settings for the existing two-stage model adapters."""

import ipaddress
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from .models import ChatCompletionsModels, HF_DEEPSEEK_ID, HuggingFaceDeepSeekModels, OllamaModels


class InvalidProfile(ValueError):
    """Input validation with a public message that never quotes submitted values."""


def saved_profile(news_db):
    """CLI readers honor the web selection without creating a job or touching its state."""
    state = Path(str(Path(news_db).resolve()) + ".jobs.sqlite3")
    if state.is_file():
        with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_profile'").fetchone():
                row = db.execute("SELECT settings FROM model_profile WHERE id=1").fetchone()
                if row:
                    return normalize_profile(json.loads(row[0]))
    return {"provider": "environment"}


def normalize_profile(data):
    if not isinstance(data, dict):
        raise InvalidProfile("Ожидается объект с параметрами модели")
    provider = data.get("provider")
    if provider in ("environment", "huggingface", "qwen-demo") and set(data) == {"provider"}:
        return {"provider": provider}
    if provider not in ("openai-compatible", "ollama"):
        raise InvalidProfile("Выберите поддерживаемый тип подключения")
    if set(data) - {"provider", "base_url", "model", "key_env"}:
        raise InvalidProfile("Укажите только тип подключения, адрес API, модель и имя переменной ключа")
    url, model, key = (data.get(field, "") for field in ("base_url", "model", "key_env"))
    if not all(isinstance(value, str) for value in (url, model, key)):
        raise InvalidProfile("Адрес, модель и имя переменной должны быть текстом")
    url, model, key = url.strip().rstrip("/"), model.strip(), key.strip()
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # Validate the optional port before persisting.
    except ValueError:
        raise InvalidProfile("Некорректный адрес API") from None
    if (not host or not url.isascii() or len(url) > 500 or any(ord(x) <= 32 or ord(x) == 127 for x in url)
            or "\\" in url or "@" in parts.netloc or "?" in url or "#" in url):
        raise InvalidProfile("Укажите базовый адрес API без ключа, параметров и фрагмента")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise InvalidProfile("Для внешнего API нужен HTTPS. HTTP доступен для localhost и loopback-адресов")
    if not model or len(model) > 200 or not model.isprintable():
        raise InvalidProfile("Укажите идентификатор модели из каталога API")
    if key and (provider != "openai-compatible" or not re.fullmatch(r"NEWS_API_KEY_[A-Z0-9_]{1,64}", key)):
        raise InvalidProfile("Введите имя переменной окружения вида NEWS_API_KEY_PROVIDER")
    return {"provider": provider, "base_url": url, "model": model, "key_env": key}


def models_from_profile(profile):
    provider = profile["provider"]
    if provider == "environment":
        from .__main__ import configured_models

        return configured_models()
    if provider == "huggingface":
        return HuggingFaceDeepSeekModels(api_key=os.environ.get("HF_TOKEN"))
    if provider == "qwen-demo":
        from .gradio_qwen import GradioQwenModels

        return GradioQwenModels()
    url, model = profile["base_url"], profile["model"]
    if provider == "ollama":
        return OllamaModels(url, extract_model=model, impact_model=model)
    name = profile["key_env"]
    key = os.environ.get(name) if name else None
    if name and not key:
        raise ValueError(f"В окружении сервера отсутствует переменная {name}")
    return ChatCompletionsModels(url, model, api_key=key)


def profile_status(profile):
    provider = profile["provider"]
    if provider == "environment":
        from .__main__ import news_model_status

        return news_model_status()
    if provider == "qwen-demo":
        from .gradio_qwen import MODEL_ID

        return {"provider": provider, "model": MODEL_ID, "configured": True,
                "note": "Текст новости и данные кандидатов передаются в публичный Space Qwen на Hugging Face. "
                        "Доступность зависит от очереди и квоты сервиса."}
    model = HF_DEEPSEEK_ID if provider == "huggingface" else profile["model"]
    name = "HF_TOKEN" if provider == "huggingface" else profile["key_env"]
    configured = not name or bool(os.environ.get(name))
    note = ("Параметры сохранены. Доступность API проверяется при обработке новости."
            if configured else f"В окружении сервера отсутствует переменная {name}")
    return {"provider": provider, "model": model, "configured": configured, "note": note}

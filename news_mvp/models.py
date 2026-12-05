"""Structured news extraction, scope and impact with interchangeable model transports."""

import hashlib
from http.client import HTTPException
import json
import math
import re
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .funnel import REGISTRY_FIELDS, all_smes_quote


PROMPTS = Path(__file__).resolve().parents[1] / "docs" / "prompts" / "mvp"
STAGES = ("proposed", "open", "decided", "occurred", "unchanged", "cancelled",
          "corrected", "unknown")
ROLES = {"extract": "01-extract.txt", "scope": "02-scope.txt", "impact": "03-impact.txt"}
TEXT = {"type": "string", "minLength": 1}
MAYBE_TEXT = {"type": ["string", "null"], "minLength": 1}


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def _array(items):
    return {"type": "array", "items": items}


def _schemas():
    criteria = _object(**{field: {"type": [kind, "null"]} for field, kind in REGISTRY_FIELDS.items()})
    subject = _object(role=TEXT, quote=TEXT, fields=criteria)
    filters = _object(**{key: MAYBE_TEXT for key in ("region", "okved", "category", "type")})
    scope = _object(filters=filters, unverified_conditions=_array(TEXT),
                    explicit_all={"type": "boolean"}, quote=TEXT)
    event = _object(fact=TEXT, quote=TEXT, stage={"type": "string", "enum": list(STAGES)},
                    subjects=_array(subject), scope={"anyOf": [scope, {"type": "null"}]})
    classification = {"type": "string", "enum": ["direct", "group", "mixed", "none"]}
    impact = {"enum": [-1, -0.5, 0, 0.5, 1, None], "type": ["number", "null"]}
    return {"extract": _object(events=_array(event)),
            "scope": _object(scope=classification, is_global={"type": "boolean"}, keys=_array(TEXT), quote=MAYBE_TEXT),
            "impact": _object(impact=impact, quote=MAYBE_TEXT)}


def _validate(value, schema, path="$"):
    """Validate the small JSON Schema subset sent to Ollama; bool is not a number."""
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                _validate(value, option, path)
                return
            except ValueError:
                continue
        raise ValueError(f"{path}: значение не соответствует ни одной допустимой форме")
    kinds = schema["type"]
    if isinstance(kinds, str):
        kinds = [kinds]
    actual = {type(None): "null", str: "string", bool: "boolean", int: "integer",
              float: "number", dict: "object", list: "array"}.get(type(value))
    if actual not in kinds and not (actual == "integer" and "number" in kinds):
        raise ValueError(f"{path}: ожидался тип {kinds}")
    if actual == "number" and not math.isfinite(value):
        raise ValueError(f"{path}: неконечное число")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: значение вне шкалы")
    if actual == "string" and not value.strip():
        raise ValueError(f"{path}: пустая строка")
    if actual == "object":
        fields = schema["properties"]
        if set(value) != set(fields):
            raise ValueError(f"{path}: пропущены или добавлены поля {sorted(set(value) ^ set(fields))}")
        for key, sub in fields.items():
            _validate(value[key], sub, f"{path}.{key}")
    if actual == "array":
        for i, item in enumerate(value):
            _validate(item, schema["items"], f"{path}[{i}]")


def _article(article):
    return {name: article[name] for name in ("title", "text", "published_at")}


def _target(target):
    return {name: target[name] for name in ("key", "kind", "role", "profile")}


def _event_quotes(event):
    quotes = [event["quote"]] + [item["quote"] for item in event["subjects"]]
    if event["scope"]:
        quotes.append(event["scope"]["quote"])
    return quotes


def _grounded(quote, texts):
    if not quote or not any(quote in text for text in texts):
        raise ValueError("Цитата модели отсутствует в источнике")


def _number_mentioned(value, quote):
    return re.search(r"(?<!\d)(?<!\d\.)" + re.escape(value) + r"(?!\d|\.\d)", quote) is not None


def _check_event(event, article):
    for quote in _event_quotes(event):
        _grounded(quote, (article["title"], article["text"]))
    for subject in event["subjects"]:
        fields = subject["fields"]
        for key, sizes in (("inn", (10, 12)), ("ogrn", (13, 15))):
            value = fields.get(key)
            if value is not None and (not value.isascii() or not value.isdigit()
                                      or len(value) not in sizes or not _number_mentioned(value, subject["quote"])):
                raise ValueError(f"Недействительный или неподтверждённый {key}")
        for key, value in fields.items():
            if key.startswith(("has_", "is_")) and value not in (0, 1, None):
                raise ValueError(f"Некорректный флаг {key}")
    scope = event["scope"]
    if scope:
        okved = scope["filters"]["okved"]
        if okved is not None and not _number_mentioned(okved, scope["quote"]):
            raise ValueError("ОКВЭД общей меры отсутствует в подтверждающей цитате")


def _not_yet_published(article, as_of):
    return date.fromisoformat(article["published_at"]) > date.fromisoformat(as_of)


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class _StructuredModels:
    def __init__(self, base_url, extract_model, scope_model, impact_model, timeout=180,
                 num_ctx=32768, extract_output_tokens=4096, scope_output_tokens=512,
                 impact_output_tokens=256):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.num_ctx = num_ctx
        self.models = {"extract": extract_model, "scope": scope_model, "impact": impact_model}
        self.output_tokens = {"extract": extract_output_tokens, "scope": scope_output_tokens,
                              "impact": impact_output_tokens}
        if timeout <= 0 or any(budget <= 0 or budget >= num_ctx for budget in self.output_tokens.values()):
            raise ValueError("Проверьте timeout, размер контекста и лимиты вывода")
        self.schemas = _schemas()
        self.prompts = {role: (PROMPTS / name).read_text(encoding="utf-8") for role, name in ROLES.items()}

    def settings(self):
        return {"provider": self.provider, "models": dict(self.models), "temperature": 0,
                "endpoint_sha256": hashlib.sha256(self.base_url.encode()).hexdigest(),
                "num_ctx": self.num_ctx, "num_predict": dict(self.output_tokens),
                "prompt_sha256": {k: hashlib.sha256(v.encode()).hexdigest() for k, v in self.prompts.items()},
                "schema_sha256": {k: hashlib.sha256(_json(v).encode()).hexdigest()
                                  for k, v in self.schemas.items()}}

    def _messages(self, role, payload):
        schema = self.schemas[role]
        system = self.prompts[role] + "\nСхема ответа JSON:\n" + _json(schema)
        data = _json(payload)
        # Byte-level upper bound for the default Qwen tokenizer, plus chat-template overhead.
        # Avoid Ollama silently dropping the article or the beginning of a long instruction.
        if len(system.encode()) + len(data.encode()) + 256 + self.output_tokens[role] > self.num_ctx:
            raise ValueError(f"{role}: превышен консервативный бюджет контекста {self.num_ctx}; "
                             "разделите исходный материал на самостоятельные события или "
                             "укажите больший контекст, поддерживаемый моделью")
        return [{"role": "system", "content": system}, {"role": "user", "content": data}]

    def extract(self, article):
        result = self._call("extract", {"article": _article(article)})
        for event in result["events"]:
            _check_event(event, article)
        return result["events"]

    def scope(self, article, event, targets, as_of):
        if not targets or _not_yet_published(article, as_of):
            return {"scope": "none", "is_global": False, "keys": [], "quote": None}
        available = {target["key"]: target["kind"] for target in targets}
        result = self._call("scope", {"as_of": as_of, "article": _article(article), "event": event,
                                      "targets": [_target(target) for target in targets]})
        keys = result["keys"]
        if len(set(keys)) != len(keys) or not set(keys).issubset(available):
            raise ValueError("LLM 2 вернула повторные ключи или адресата вне воронки")
        kinds = {available[key] for key in keys}
        labels = {frozenset(): "none", frozenset({"direct"}): "direct",
                  frozenset({"group"}): "group", frozenset({"direct", "group"}): "mixed"}
        if result["scope"] != labels.get(frozenset(kinds)):
            raise ValueError("Тип охвата не согласуется с выбранными адресатами")
        if "group" in kinds and (not event["scope"] or event["scope"]["unverified_conditions"]):
            raise ValueError("Групповая оценка требует подтверждения всех условий")
        group_selected = [t for t in targets if t["key"] in keys and t["kind"] == "group"]
        nationwide = bool(group_selected and event["scope"]["explicit_all"]
                          and not any(event["scope"]["filters"].values())
                          and all(not t["profile"] for t in group_selected))
        if result["is_global"] != nationwide:
            raise ValueError("is_global несовместим с подтверждённым охватом воронки")
        if nationwide:
            quote = result["quote"] or ""
            if quote not in event["scope"]["quote"] or not all_smes_quote(quote):
                raise ValueError("Цитата о глобальной мере должна прямо подтверждать охват всех МСП")
        if keys:
            _grounded(result["quote"], _event_quotes(event))
        elif result["quote"] is not None:
            raise ValueError("При пустой воронке quote должен быть null")
        return result

    def impact(self, article, event, target, as_of):
        if _not_yet_published(article, as_of):
            return {"impact": None, "quote": None}
        result = self._call("impact", {"as_of": as_of, "article": _article(article),
                                       "event": event, "target": _target(target)})
        if result["impact"] is None:
            if result["quote"] is not None:
                raise ValueError("При неизвестном импакте quote должен быть null")
        else:
            _grounded(result["quote"], _event_quotes(event))
        return result

class OllamaModels(_StructuredModels):
    provider = "ollama"

    def __init__(self, base_url="http://localhost:11434", extract_model="qwen2.5:7b",
                 scope_model="qwen2.5:7b", impact_model="qwen2.5:7b", timeout=180,
                 num_ctx=32768, extract_output_tokens=4096, scope_output_tokens=512,
                 impact_output_tokens=256):
        super().__init__(base_url, extract_model, scope_model, impact_model, timeout,
                         num_ctx, extract_output_tokens, scope_output_tokens, impact_output_tokens)

    def settings(self):
        return {**super().settings(), "seed": 42}

    def _call(self, role, payload):
        body = {"model": self.models[role], "stream": False, "format": self.schemas[role],
                "messages": self._messages(role, payload),
                "options": {"temperature": 0, "seed": 42, "num_ctx": self.num_ctx,
                            "num_predict": self.output_tokens[role]}}
        request = Request(self.base_url + "/api/chat", data=_json(body).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                envelope = json.load(response)
        except HTTPError as exc:
            detail = exc.read(1000).decode(errors="replace")
            raise RuntimeError(f"Ollama {role} ({self.models[role]}), HTTP {exc.code}: {detail}") from exc
        except (OSError, HTTPException) as exc:
            raise RuntimeError(f"Ollama {role} ({self.models[role]}) недоступна: {exc.reason if isinstance(exc, URLError) else exc}") from exc
        if not isinstance(envelope, dict):
            raise ValueError(f"Ollama {role}: ожидался JSON-объект")
        if envelope.get("error"):
            raise RuntimeError(f"Ollama {role}: {envelope['error']}")
        if envelope.get("done") is not True or envelope.get("done_reason") != "stop":
            raise ValueError(f"Ollama {role}: неполный ответ ({envelope.get('done_reason')}); "
                             "проверьте лимит вывода")
        message = envelope.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ValueError(f"Ollama {role}: отсутствует текст ответа в message.content")
        result = json.loads(message["content"])
        _validate(result, self.schemas[role])
        return result


class ChatCompletionsModels(_StructuredModels):
    """JSON-mode adapter for an explicitly configured OpenAI-compatible bank endpoint."""

    provider = "openai-compatible"

    def __init__(self, base_url, model, *, api_key=None, extract_model=None,
                 scope_model=None, impact_model=None, num_ctx=65536, **options):
        parts = urlsplit(base_url or "")
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
                or parts.password or parts.query or parts.fragment):
            raise ValueError("Укажите базовый адрес API модели, включая префикс версии при необходимости")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Укажите идентификатор развёрнутой модели")
        super().__init__(base_url, extract_model or model, scope_model or model,
                         impact_model or model, num_ctx=num_ctx, **options)
        self.api_key = api_key

    def _call(self, role, payload):
        body = {"model": self.models[role], "messages": self._messages(role, payload),
                "temperature": 0, "max_tokens": self.output_tokens[role], "stream": False,
                "response_format": {"type": "json_object"}}
        headers = {"Content-Type": "application/json"}
        request = Request(self.base_url + "/chat/completions", data=_json(body).encode(),
                          headers=headers)
        if self.api_key:
            request.add_unredirected_header("Authorization", "Bearer " + self.api_key)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                envelope = json.load(response)
        except HTTPError as exc:
            # Gateway error bodies may echo submitted article text or auth details.
            raise RuntimeError(f"API модели, этап {role}: HTTP {exc.code}") from exc
        except (OSError, HTTPException) as exc:
            raise RuntimeError(f"API модели недоступен на этапе {role}") from exc
        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError(f"{role}: в ответе API отсутствует результат")
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise ValueError(f"{role}: неполный ответ модели, причина {choice.get('finish_reason')}")
        msg = choice.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), str) or not msg["content"].strip():
            raise ValueError(f"{role}: в ответе модели отсутствует JSON")
        result = json.loads(msg["content"])
        _validate(result, self.schemas[role])
        return result

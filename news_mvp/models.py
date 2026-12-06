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
HF_DEEPSEEK_ID = "deepseek-ai/DeepSeek-V4-Flash-0731"
_DEEPSEEK_RELEASE = HF_DEEPSEEK_ID.rsplit("/", 1)[-1].lower()
_DEEPSEEK_ALIASES = {_DEEPSEEK_RELEASE, "deepseek/" + _DEEPSEEK_RELEASE, HF_DEEPSEEK_ID.lower()}
STAGES = ("proposed", "open", "decided", "occurred", "unchanged", "cancelled",
          "corrected", "unknown")
ROLES = {"extract": "01-extract.txt", "impact": "02-scope-impact.txt"}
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
    assessment = _object(key=TEXT, impact=impact, quote=MAYBE_TEXT)
    decision = _object(event_no={"type": "integer"}, scope=classification, is_global={"type": "boolean"},
                       quote=MAYBE_TEXT, assessments=_array(assessment))
    return {"extract": _object(events=_array(event)), "impact": _object(decisions=_array(decision))}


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


def _quote_fields(event):
    yield "quote", event["quote"]
    for i, subject in enumerate(event["subjects"]):
        yield f"subjects[{i}].quote", subject["quote"]
    if event["scope"]:
        yield "scope.quote", event["scope"]["quote"]


def _event_quotes(event):
    return [quote for _, quote in _quote_fields(event)]


def _event_for_scoring(event):
    # Numeric fields and flags emitted by extraction are hypotheses, not a financial
    # statement. The assessment sees participant quotations and registry targets.
    return {**event, "subjects": [{"role": s["role"], "quote": s["quote"]}
                                  for s in event["subjects"]]}


class _UnmatchedQuote(ValueError):
    def __init__(self, path, quote, sources):
        super().__init__(f"Цитата модели отсутствует в источнике (поле {path})")
        self.path = path
        self.sources = sources
        self.sample = (quote or "")[:160]


def _grounded(quote, texts, path="$.quote"):
    if not quote or not any(quote in text for text in texts):
        raise _UnmatchedQuote(path, quote, texts)


def empty_assessment():
    return {"scope": "none", "is_global": False, "quote": None, "assessments": []}


def _check_assessment(result, event, targets, path):
    available = {target["key"]: target["kind"] for target in targets}
    keys = [item["key"] for item in result["assessments"]]
    selected = set(keys)
    if len(keys) != len(selected) or not selected.issubset(available):
        raise ValueError("Повторный ключ или адресат вне воронки")
    kinds = {available[key] for key in keys}
    labels = {frozenset(): "none", frozenset({"direct"}): "direct",
              frozenset({"group"}): "group", frozenset({"direct", "group"}): "mixed"}
    if result["scope"] != labels.get(frozenset(kinds)):
        raise ValueError("Тип охвата не согласуется с выбранными адресатами")
    if "group" in kinds and (not event["scope"] or event["scope"]["unverified_conditions"]):
        raise ValueError("Групповая оценка требует подтверждения всех условий")
    group_selected = [t for t in targets if t["key"] in selected and t["kind"] == "group"]
    nationwide = bool(group_selected and event["scope"]["explicit_all"]
                      and not any(event["scope"]["filters"].values())
                      and all(not t["profile"] for t in group_selected))
    if result["is_global"] != nationwide:
        raise ValueError("is_global несовместим с подтверждённым охватом воронки")
    if nationwide:
        quote = result["quote"] or ""
        if quote not in event["scope"]["quote"] or not all_smes_quote(quote):
            raise ValueError("Цитата о глобальной мере должна прямо подтверждать охват всех МСП")
    quotes = _event_quotes(event)
    if keys:
        _grounded(result["quote"], quotes, path + ".quote")
    elif result["quote"] is not None:
        raise ValueError("При пустой воронке quote должен быть null")
    for i, item in enumerate(result["assessments"]):
        impact, quote = item["impact"], item["quote"]
        if impact is None:
            if quote is not None:
                raise ValueError("При неизвестном импакте quote должен быть null")
        else:
            if type(impact) not in (int, float) or impact not in (-1, -0.5, 0, 0.5, 1):
                raise ValueError("Значение вне шкалы импакта")
            _grounded(quote, quotes, f"{path}.assessments[{i}].quote")


def check_decisions(result, events):
    """Match by event number, independently checking each event's candidates and citations."""
    expected = {case["event_no"]: case for case in events}
    by_event = {}
    for i, decision in enumerate(result["decisions"]):
        number = decision["event_no"]
        if type(number) is not int or number not in expected or number in by_event:
            raise ValueError("Повторный или неизвестный номер события")
        case = expected[number]
        _check_assessment(decision, case["event"], case["targets"], f"$.decisions[{i}]")
        by_event[number] = decision
    if by_event.keys() != expected.keys():
        raise ValueError("Отсутствует решение по одному из переданных событий")
    return by_event


def _number_mentioned(value, quote):
    return re.search(r"(?<!\d)(?<!\d\.)" + re.escape(value) + r"(?!\d|\.\d)", quote) is not None


def _unscaled_amount(result):
    if result["impact"] not in (-1, 1):
        return False
    quote = (result["quote"] or "").casefold()
    if not re.search(r"\b(?:рубл|руб\b|доллар|евро|юан)|[₽$€]", quote):
        return False
    scale = re.search(r"%|процент|дол[яюи]|трет[ьи]|четверт|половин|сопоставим|превы"
                      r"|покрыв|эквивалент|вдвое|полност|целиком|равн", quote)
    baseline = re.search(r"выручк|оборот|расход|прибыл|затрат|бюджет|актив|долг|убыт", quote)
    operations = re.search(r"банкрот|останов|закрыти|возобнов|прекраще|ликвидац|лицензи", quote)
    return not (operations or (scale and baseline))


def _check_event(event, article, path="$.event"):
    for field, quote in _quote_fields(event):
        _grounded(quote, (article["title"], article["text"]), f"{path}.{field}")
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


class _ContextLimit(ValueError):
    """The local adapter rejected an input before submitting it to the provider."""


def _split_text(text):
    # Split near the middle, preferring intact paragraphs, then sentences, then
    # words. A short overlap keeps names and conditions close to the boundary.
    low, high = len(text) // 3, 2 * len(text) // 3
    middle = len(text) // 2
    for boundary in (r"\n+", r"(?<=[.!?…])\s+", r"\s+"):
        cuts = [m.end() for m in re.finditer(boundary, text[low:high])]
        if cuts:
            middle = low + min(cuts, key=lambda offset: abs(low + offset - middle))
            break
    overlap = min(512, middle // 4)
    return text[:middle], text[middle - overlap:]


class _StructuredModels:
    def __init__(self, base_url, extract_model, impact_model, timeout=180,
                 num_ctx=32768, extract_output_tokens=4096, scope_output_tokens=512,
                 impact_output_tokens=256):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.num_ctx = num_ctx
        self.models = {"extract": extract_model, "impact": impact_model}
        # The old per-role budgets now reserve one shared scope and one assessment per candidate.
        self.output_tokens = {"extract": extract_output_tokens, "scope_overhead": scope_output_tokens,
                              "per_target": impact_output_tokens}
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

    def _output_budget(self, role, payload):
        if role == "extract":
            return self.output_tokens["extract"]
        return sum(self.output_tokens["scope_overhead"] + len(case["targets"]) * self.output_tokens["per_target"]
                   for case in payload["events"])

    def _messages(self, role, payload):
        schema = self.schemas[role]
        system = self.prompts[role] + "\nСхема ответа JSON:\n" + _json(schema)
        data = _json(payload)
        # Byte-level upper bound for the default Qwen tokenizer, plus chat-template overhead.
        # Avoid Ollama silently dropping the article or the beginning of a long instruction.
        if len(system.encode()) + len(data.encode()) + 256 + self._output_budget(role, payload) > self.num_ctx:
            raise _ContextLimit(f"{role}: запрос не помещается в консервативный бюджет контекста "
                                f"{self.num_ctx} с учётом инструкции, схемы и места для ответа")
        return [{"role": "system", "content": system}, {"role": "user", "content": data}]

    def extract(self, article):
        return [event for _, event in self.extract_with_context(article)]

    def extract_with_context(self, article, *, heartbeat=None):
        """Return verified events alongside the source passage visible to the model."""
        parts = [_article(article)]
        seen = set()
        while parts:
            part = parts.pop()
            if heartbeat:
                heartbeat()
            try:
                result = self._call("extract", {"article": part})
            except _ContextLimit:
                # If even an empty body cannot fit, splitting the body cannot help.
                # Oversized headlines are processed as their own source text.
                try:
                    self._messages("extract", {"article": {**part, "text": ""}})
                except _ContextLimit:
                    if not part["title"]:
                        raise
                    parts.extend(({**part, "title": ""}, {**part, "title": "", "text": part["title"]}))
                    continue
                if len(part["text"]) < 2:
                    raise
                left, right = _split_text(part["text"])
                parts.extend(({**part, "text": right}, {**part, "text": left}))
                continue
            current = set()
            for event in result["events"]:
                _check_event(event, part)
                # Key on grounded evidence, not the model's paraphrase of a fact.
                participants = tuple(sorted((s["quote"], s["fields"]["inn"] or s["fields"]["ogrn"]
                                             or s["fields"]["name"] or "") for s in event["subjects"]))
                key = (event["stage"], event["quote"], participants,
                       event["scope"]["quote"] if event["scope"] else None)
                if key not in seen:
                    yield part, event
                current.add(key)
            seen.update(current)

    def _call_assessment(self, payload):
        try:
            return self._call("impact", payload)
        except _ContextLimit:
            # First shorten the article to the exact evidence the assessment may cite.
            quotes = dict.fromkeys(quote for case in payload["events"] for quote in _event_quotes(case["event"]))
            article = {**payload["article"], "title": "", "text": "\n\n".join(quotes)}
            return self._call("impact", {**payload, "article": article})

    def _assess_group(self, payload, heartbeat):
        if heartbeat:
            heartbeat()
        result = self._call_assessment(payload)
        decisions = check_decisions(result, payload["events"])
        unscaled = [(number, item) for number, decision in decisions.items()
                    for item in decision["assessments"] if _unscaled_amount(item)]
        if unscaled:
            # One corrective generation for all unsupported extremes. Preserve the
            # original scope, other recipients, and already-grounded assessments.
            selected = {number: [item["key"] for item in decision["assessments"]]
                        for number, decision in decisions.items()}
            if heartbeat:
                heartbeat()
            corrected = self._call_assessment({**payload, "selected_keys": selected,
                "previous_assessments": [{"event_no": n, **item} for n, item in unscaled],
                "verification": "Сохрани охват и ключи адресатов каждого события из selected_keys. "
                                "Для баллов из previous_assessments подтверди масштаб для адресата цитатой. "
                                "Если известны лишь сумма и направление, используй средний балл. "
                                "Если направление неизвестно, верни null. Верни полный JSON по схеме."})
            revised = check_decisions(corrected, payload["events"])
            corrections = {}
            for number, decision in revised.items():
                scores = {item["key"]: item for item in decision["assessments"]}
                if scores.keys() != set(selected[number]):
                    raise ValueError("При перепроверке масштаба изменился состав адресатов")
                corrections[number] = scores
            for number, item in unscaled:
                correction = corrections[number][item["key"]]
                if _unscaled_amount(correction):
                    raise ValueError("Максимальный балл требует подтверждения масштаба для компании в цитате")
                item.update(correction)
        return decisions

    def assess(self, article, events, as_of, *, heartbeat=None):
        """One joint request for all matched events in a passage when they fit the context."""
        decisions = {}
        cases = []
        future = _not_yet_published(article, as_of)
        for case in events:
            number = case["event_no"]
            if future or not case["targets"]:
                decisions[number] = {"event_no": number, **empty_assessment()}
            else:
                cases.append({"event_no": number, "event": _event_for_scoring(case["event"]),
                              "targets": [_target(target) for target in case["targets"]]})
        batches = [cases] if cases else []
        while batches:
            batch = batches.pop()
            try:
                payload = {"as_of": as_of, "article": _article(article), "events": batch}
                decisions.update(self._assess_group(payload, heartbeat))
            except _ContextLimit:
                # The local preflight rejected even the compact input. Split between
                # independent events, keeping every candidate for an event together.
                if len(batch) == 1:
                    raise
                middle = len(batch) // 2
                batches.extend((batch[middle:], batch[:middle]))
        return {"decisions": [decisions[case["event_no"]] for case in events]}


class OllamaModels(_StructuredModels):
    provider = "ollama"

    def __init__(self, base_url="http://localhost:11434", extract_model="qwen2.5:7b",
                 scope_model=None, impact_model=None, timeout=180,
                 num_ctx=32768, extract_output_tokens=4096, scope_output_tokens=512,
                 impact_output_tokens=256):
        super().__init__(base_url, extract_model, impact_model or scope_model or "qwen2.5:7b", timeout,
                         num_ctx, extract_output_tokens, scope_output_tokens, impact_output_tokens)

    def settings(self):
        return {**super().settings(), "seed": 42}

    def _call(self, role, payload):
        body = {"model": self.models[role], "stream": False, "format": self.schemas[role],
                "messages": self._messages(role, payload),
                "options": {"temperature": 0, "seed": 42, "num_ctx": self.num_ctx,
                            "num_predict": self._output_budget(role, payload)}}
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
        super().__init__(base_url, extract_model or model, impact_model or scope_model or model,
                         num_ctx=num_ctx, **options)
        self.api_key = api_key

    def _call(self, role, payload):
        body = {"model": self.models[role], "messages": self._messages(role, payload),
                "temperature": 0, "max_tokens": self._output_budget(role, payload), "stream": False,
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
            hints = {401: "проверьте токен доступа", 402: "проверьте доступный лимит провайдера",
                     403: "проверьте разрешение на вызов модели", 404: "проверьте адрес и ID модели",
                     429: "превышен лимит запросов модели"}
            hint = hints.get(exc.code, "проверьте доступность и конфигурацию шлюза")
            raise RuntimeError(f"API модели, этап {role}: HTTP {exc.code}, {hint}") from exc
        except (OSError, HTTPException) as exc:
            raise RuntimeError(f"API модели недоступен на этапе {role}") from exc
        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError(f"{role}: в ответе API отсутствует результат")
        if self.models[role].lower().split(":")[0] in _DEEPSEEK_ALIASES:
            served = str(envelope.get("model", "")).lower().split(":")[0]
            if served not in _DEEPSEEK_ALIASES:
                raise RuntimeError(f"{role}: провайдер не подтвердил версию {HF_DEEPSEEK_ID}")
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise ValueError(f"{role}: неполный ответ модели, причина {choice.get('finish_reason')}")
        msg = choice.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), str) or not msg["content"].strip():
            raise ValueError(f"{role}: в ответе модели отсутствует JSON")
        result = json.loads(msg["content"])
        _validate(result, self.schemas[role])
        return result


class HuggingFaceDeepSeekModels(ChatCompletionsModels):
    """Explicit external backend pinned to the bank's release for both stages."""

    provider = "huggingface"

    def __init__(self, *, api_key, num_ctx=65536, timeout=180):
        if not api_key or not api_key.strip():
            raise ValueError("Для Hugging Face задайте HF_TOKEN с правом вызова Inference Providers")
        super().__init__("https://router.huggingface.co/v1", HF_DEEPSEEK_ID,
                         api_key=api_key, num_ctx=num_ctx, timeout=timeout)

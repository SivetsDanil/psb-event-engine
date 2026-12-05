"""Text-only client for the published Gradio API of Qwen's official Omni Space."""

import json
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .models import _StructuredModels, _UnmatchedQuote, _check_event, _event_quotes, _grounded, _json, _validate


SPACE_URL = "https://qwen-qwen3-5-omni-offline-demo.hf.space"
MODEL_ID = "qwen3.5-omni-plus"
_CALL = "/gradio_api/call/chat_predict"
_MAX_LINE = 1024 * 1024
_TEMPERATURE = 0.1  # Minimum admitted by this Space's parameter control.


class QwenRequestRejected(RuntimeError):
    """The queue accepted this request, then returned an error without a cause."""


def _read_answer(stream, deadline):
    event = None
    while time.monotonic() < deadline:
        line = stream.readline(_MAX_LINE + 1)
        if not line:
            raise RuntimeError("Qwen Space завершил поток до получения полного ответа")
        if len(line) > _MAX_LINE:
            raise RuntimeError("Qwen Space прислал слишком длинную строку ответа")
        if line.startswith(b"event:"):
            event = line[6:].strip()
        if not line.startswith(b"data:"):
            continue
        if event == b"error":
            detail = line[5:].decode(errors="replace").strip()[:300]
            if detail in ("", "null"):
                raise QwenRequestRejected("Публичный сервис Qwen отклонил запрос без указания причины")
            raise RuntimeError(f"Qwen Space не выполнил запрос: {detail}")
        if event == b"complete":
            data = json.loads(line[5:])
            # chat_predict's fifth output is a Gradio Chatbot in messages format.
            if isinstance(data, list) and len(data) > 4 and isinstance(data[4], list) and data[4]:
                answer = data[4][-1]
                if isinstance(answer, dict) and answer.get("role") == "assistant":
                    content = answer.get("content")
                    if isinstance(content, str) and content.strip():
                        return content
            raise RuntimeError("Qwen Space не вернул итоговый текст ассистента")
    raise TimeoutError("истекло время ожидания ответа Qwen Space")


def _quote_feedback(error, role, payload):
    sources = ([payload["article"]["title"], payload["article"]["text"]] if role == "extract"
               else _event_quotes(payload["event"]))
    feedback = {"поле": error.path, "начало_ошибочной_цитаты": error.sample,
                "задача": "Проверь этот фрагмент прошлого ответа. Скопируй короткую непрерывную "
                          "цитату из допустимого источника дословно, включая знаки и пробелы. "
                          "Если доказательства нет, пропусти неподтверждённое событие или "
                          "верни пустую оценку по схеме роли. Верни полный JSON."}
    # A unique literal phrase can locate the passage. It is only a reading
    # aid for the second model call; it never replaces or validates a quote.
    for match in re.finditer(r"\w+(?:\s+\w+){2}", error.sample):
        anchor = match.group()
        if len(anchor) < 14:
            continue
        locations = [(source, source.find(anchor)) for source in dict.fromkeys(sources) if anchor in source]
        if len(locations) == 1:
            source, pos = locations[0]
            if source.find(anchor, pos + 1) < 0:
                feedback["отрывок_источника_для_сверки"] = source[max(0, pos - 60):pos + 140]
                break
    return feedback


class GradioQwenModels(_StructuredModels):
    provider = "qwen-demo"

    def __init__(self, *, timeout=180, num_ctx=65536):
        super().__init__(SPACE_URL, MODEL_ID, MODEL_ID, MODEL_ID, timeout, num_ctx)

    def settings(self):
        settings = super().settings()
        # This Space controls the output-token limit on its server.
        settings.pop("num_predict")
        return {**settings, "space": "Qwen/Qwen3.5-Omni-Offline-Demo",
                "api_name": "chat_predict", "temperature": _TEMPERATURE, "top_p": 0.8, "top_k": 20,
                "validation_retry": "schema_or_quote_v1"}

    def _call(self, role, payload):
        messages = self._messages(role, payload)
        for attempt in range(2):
            answer = self._generate(role, messages)
            try:
                # The public chat UI can wrap a JSON answer in one Markdown code block.
                fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", answer, re.DOTALL | re.IGNORECASE)
                result = json.loads(fenced.group(1) if fenced else answer)
                _validate(result, self.schemas[role])
                if role == "extract":
                    for i, event in enumerate(result["events"]):
                        _check_event(event, payload["article"], path=f"$.events[{i}]")
                elif result["quote"] is not None:
                    _grounded(result["quote"], _event_quotes(payload["event"]))
                return result
            except ValueError as exc:
                if attempt:
                    raise
                feedback = (_quote_feedback(exc, role, payload) if isinstance(exc, _UnmatchedQuote)
                            else f"Исправь ошибку {str(exc)[:300]} и верни полный JSON по исходной схеме.")
                messages = self._messages(role, {**payload, "проверка_предыдущего_ответа": feedback})

    def _generate(self, role, messages):
        system, user = messages
        # text, audio, image, video, history, system_prompt, temperature, top_p, top_k
        body = {"data": [user["content"], None, None, None, [], system["content"], _TEMPERATURE, 0.8, 20]}
        endpoint = self.base_url + _CALL
        request = Request(endpoint, data=_json(body).encode(), headers={"Content-Type": "application/json"})
        deadline = time.monotonic() + self.timeout
        try:
            with urlopen(request, timeout=self.timeout) as response:
                ticket = json.loads(response.read(8192))
            event_id = ticket.get("event_id") if isinstance(ticket, dict) else None
            if not isinstance(event_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", event_id):
                raise RuntimeError("Qwen Space не подтвердил постановку запроса в очередь")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("истекло время ожидания очереди")
            with urlopen(endpoint + "/" + event_id, timeout=remaining) as stream:
                return _read_answer(stream, deadline).strip()
        except HTTPError as exc:
            with exc:
                detail = exc.read(512).decode(errors="replace")
            raise RuntimeError(f"Qwen Space {role}, HTTP {exc.code}: {detail}") from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError(f"Qwen Space {role}: нечитаемый ответ очереди") from exc
        except (OSError, HTTPException) as exc:
            raise RuntimeError(f"Qwen Space {role} недоступен: {exc}") from exc

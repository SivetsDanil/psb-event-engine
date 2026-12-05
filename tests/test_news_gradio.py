import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from news_mvp.batch import _evaluate
from news_mvp.funnel import Registry, REGISTRY_FIELDS
from news_mvp.gradio_qwen import GradioQwenModels


def responses(content):
    history = [{"role": "assistant", "content": content}]
    data = json.dumps([None, None, None, None, history])
    return [io.BytesIO(b'{"event_id":"ticket-1"}'),
            io.BytesIO(("event: generating\ndata: null\n\nevent: complete\ndata: " + data + "\n\n").encode())]


class QwenSpaceTest(unittest.TestCase):
    article = {"title": "Грант", "published_at": "2026-10-10",
               "text": "ООО Вектор получило грант. ИНН 9900000017."}

    def test_scoring_with_the_shared_prompts_and_registry(self):
        inn = "9900000017"
        row = dict.fromkeys(REGISTRY_FIELDS)
        row.update(inn=inn, name="ООО Вектор", clean_name="Вектор")
        quote = self.article["text"]
        event = {"fact": "Получен грант", "quote": quote, "stage": "occurred", "scope": None,
                 "subjects": [{"role": "получатель", "fields": row, "quote": quote}]}
        scope = {"scope": "direct", "keys": [f"inn:{inn}"], "is_global": False, "quote": quote}
        impact = {"impact": 0.5, "quote": quote}
        model = GradioQwenModels()
        network = []
        for value in ({"events": [event]}, scope, impact):
            network.extend(responses("```json\n" + json.dumps(value, ensure_ascii=False) + "\n```"))
        with patch("news_mvp.gradio_qwen.urlopen", side_effect=network) as exchange:
            scores, _ = _evaluate(self.article, Registry([row]), model, "2026-10-10", False)
        self.assertEqual(len(scores), 1)
        self.assertEqual(scores[0][1]["inns"], [inn])
        self.assertEqual(scores[0][2:], (0.5, quote, False))
        for role, post in zip(("extract", "scope", "impact"), exchange.call_args_list[::2]):
            data = json.loads(post.args[0].data)["data"]
            self.assertTrue(data[5].startswith(model.prompts[role]))
            self.assertEqual(data[6], model.settings()["temperature"])
            self.assertEqual(json.loads(data[0])["article"], self.article)
            self.assertEqual(data[1:5], [None, None, None, []])

    def test_quota_timeout_and_incomplete_generation(self):
        model = GradioQwenModels(timeout=10)
        quota = HTTPError(model.base_url, 429, "Too Many Requests", {}, io.BytesIO(b"quota exceeded"))
        for failure, error in [(quota, "429"), (TimeoutError("timeout"), "timeout")]:
            with self.subTest(error=error), patch("news_mvp.gradio_qwen.urlopen", side_effect=failure):
                with self.assertRaisesRegex(RuntimeError, error):
                    model.extract(self.article)
        for stream, error in [(b'event: error\ndata: {"error":"quota"}\n', "quota"),
                              (b"event: generating\ndata: []\n", "до получения")]:
            with self.subTest(stream=stream), patch(
                "news_mvp.gradio_qwen.urlopen", side_effect=[io.BytesIO(b'{"event_id":"id"}'), io.BytesIO(stream)]
            ):
                with self.assertRaisesRegex(RuntimeError, error):
                    model.extract(self.article)

    def test_rejects_nonconforming_response(self):
        network = responses('{"events": {}}') + responses('{"events": {}}')
        with patch("news_mvp.gradio_qwen.urlopen", side_effect=network) as exchange:
            with self.assertRaises(ValueError):
                GradioQwenModels().extract(self.article)
        self.assertEqual(exchange.call_count, 4)
        self.assertIn("проверка_предыдущего_ответа", json.loads(exchange.call_args_list[2].args[0].data)["data"][0])

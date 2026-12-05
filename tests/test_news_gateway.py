import io
import json
import unittest
from unittest.mock import patch

from news_mvp.models import ChatCompletionsModels


class NewsGatewayTests(unittest.TestCase):
    def setUp(self):
        self.model = ChatCompletionsModels("https://bank.invalid/internal/v1/", "bank-flash",
                                          impact_model="bank-impact", api_key="fixture-only-key")
        self.article = {"title": "Ставка сохранена", "text": "Для фирмы сбор остался прежним.",
                        "published_at": "2026-10-10"}

    def response(self, message, finish="stop"):
        body = {"choices": [{"message": {"content": message}, "finish_reason": finish}]}
        return patch("news_mvp.models.urlopen", return_value=io.BytesIO(json.dumps(body).encode()))

    def test_gateway_contract_and_secret(self):
        with self.response('{"events":[]}') as post:
            self.assertEqual(self.model.extract(self.article), [])
        req = post.call_args.args[0]
        self.assertEqual(req.full_url, "https://bank.invalid/internal/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer fixture-only-key")
        self.assertNotIn("Authorization", req.headers)
        payload = json.loads(req.data)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["model"], "bank-flash")
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {"article": self.article})
        self.assertIn("JSON", payload["messages"][0]["content"])
        self.assertEqual(self.model.settings()["models"]["impact"], "bank-impact")
        self.assertNotIn("fixture-only-key", json.dumps(self.model.settings()))

    def test_invalid_or_incomplete_results_never_become_zero(self):
        for message, finish in [('{"events":{}}', "stop"), (" ", "stop"), ("{}", "length")]:
            with self.subTest(message=message), self.response(message, finish):
                with self.assertRaises(ValueError):
                    self.model.extract(self.article)

    def test_gateway_requires_explicit_endpoint_and_identifier(self):
        for base_url, model in [("", "anything"), ("file:///tmp/x", "anything"),
                                ("https://bank.invalid/v1", "")]:
            with self.subTest(base_url=base_url), self.assertRaises(ValueError):
                ChatCompletionsModels(base_url, model)

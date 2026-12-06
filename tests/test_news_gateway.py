import io
import json
import os
import unittest
from unittest.mock import patch

from news_mvp.__main__ import check_model, configured_models, news_model_status
from news_mvp.demo import DIRECT, INN
from news_mvp.funnel import REGISTRY_FIELDS
from news_mvp.models import ChatCompletionsModels, HF_DEEPSEEK_ID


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

    def test_explicit_hf_route_only_uses_hf_key_and_exact_release(self):
        with patch.dict(os.environ, {"HF_TOKEN": "fixture-hf", "NEWS_LLM_API_KEY": "bank-only",
                                     "NEWS_LLM_BASE_URL": "https://bank.invalid/v1"}, clear=True):
            self.assertEqual(configured_models().provider, "openai-compatible")
            model = configured_models("huggingface")
            self.assertEqual(set(model.models.values()), {HF_DEEPSEEK_ID})
            envelope = {"choices": [{"message": {"content": '{"events":[]}'}, "finish_reason": "stop"}],
                        "model": "deepseek/deepseek-v4-flash-0731"}
            with patch("news_mvp.models.urlopen", return_value=io.BytesIO(json.dumps(envelope).encode())) as post:
                self.assertEqual(model.extract(self.article), [])
            req = post.call_args.args[0]
            self.assertEqual(req.full_url, "https://router.huggingface.co/v1/chat/completions")
            self.assertEqual(req.get_header("Authorization"), "Bearer fixture-hf")
            self.assertEqual(json.loads(req.data)["model"], HF_DEEPSEEK_ID)
            for other in ("deepseek-flash", "deepseek/deepseek-v4.1-flash-1017", None):
                envelope.update(model=other)
                with patch("news_mvp.models.urlopen", return_value=io.BytesIO(json.dumps(envelope).encode())):
                    with self.assertRaisesRegex(RuntimeError, "версию"):
                        model.extract(self.article)

    def test_status_distinguishes_configuration_from_live_result(self):
        with patch.dict(os.environ, {"HF_TOKEN": "unused"}, clear=True):
            status = news_model_status()
            self.assertFalse(status["configured"])
            self.assertIn("NEWS_LLM_BASE_URL", status["note"])
        with patch.dict(os.environ, {"NEWS_LLM_PROVIDER": "huggingface"}, clear=True):
            self.assertFalse(news_model_status()["configured"])
            with patch.dict(os.environ, {"HF_TOKEN": "fixture-token"}), patch("news_mvp.models.urlopen") as post:
                status = news_model_status()
                self.assertTrue(status["configured"])
                self.assertNotIn("fixture-token", json.dumps(status))
                post.assert_not_called()

    def test_legacy_scope_override_falls_back_to_the_combined_model(self):
        environment = {"NEWS_SCOPE_MODEL": "old-scope", "NEWS_EXTRACT_MODEL": "extract",
                       "NEWS_LLM_BASE_URL": "https://bank.invalid/v1", "NEWS_LLM_MODEL": "shared"}
        with patch.dict(os.environ, environment, clear=True):
            self.assertEqual(configured_models().models, {"extract": "extract", "impact": "old-scope"})
            with patch.dict(os.environ, {"NEWS_IMPACT_MODEL": "preferred"}):
                self.assertEqual(configured_models().models["impact"], "preferred")

    def test_smoke_checks_two_calls_and_real_projection_on_temporary_data(self):
        fields = dict.fromkeys(REGISTRY_FIELDS)
        fields.update(inn=INN, name="ООО «Учебная Аэрофото»")
        def fake_server(req, timeout):
            payload = json.loads(json.loads(req.data)["messages"][1]["content"])
            if "events" not in payload:
                reply = {"events": [{"quote": DIRECT, "fact": DIRECT, "stage": "occurred", "scope": None,
                         "subjects": [{"role": "поставщик", "fields": fields, "quote": DIRECT}]}]}
            else:
                case, = payload["events"]
                reply = {"decisions": [{"event_no": case["event_no"], "scope": "direct", "is_global": False,
                                        "quote": DIRECT, "assessments": [{"key": case["targets"][0]["key"],
                                                                           "impact": -1, "quote": DIRECT}]}]}
            env = {"choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}]}
            return io.BytesIO(json.dumps(env).encode())
        with patch("news_mvp.models.urlopen", side_effect=fake_server) as post:
            result = check_model(self.model)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(result["input"], "учебная новость")
        self.assertEqual(result["inn"], INN)
        self.assertAlmostEqual(result["impact"], -0.75)

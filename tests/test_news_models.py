import io
import json
import unittest
from unittest.mock import patch

from news_mvp.models import OllamaModels, REGISTRY_FIELDS


class ModelContractsTest(unittest.TestCase):
    def setUp(self):
        self.models = OllamaModels(impact_model="impact-test")
        self.quote = "ООО Вектор погасило недоимку. ИНН 9900000017."
        self.article = {"published_at": "2026-12-01", "title": "Событие", "text": self.quote}
        self.fields = dict.fromkeys(REGISTRY_FIELDS)
        self.fields.update(inn="9900000017", name="ООО Вектор")
        self.event = {"fact": "Погашена недоимка", "stage": "occurred", "quote": self.quote,
                      "subjects": [{"role": "плательщик", "fields": self.fields, "quote": self.quote}],
                      "scope": None}
        self.target = {"key": "c1", "role": "плательщик", "profile": {}, "kind": "direct",
                       "inns": ["sensitive-inn"]}

    def mock_chat(self, content, reason="stop"):
        envelope = {"done": True, "done_reason": reason, "message": {"content": json.dumps(content)}}
        return patch("news_mvp.models.urlopen", return_value=io.BytesIO(json.dumps(envelope).encode()))

    def test_extract_fields_and_three_model_options(self):
        with self.mock_chat({"events": [self.event]}) as urlopen:
            self.assertEqual(self.models.extract(self.article), [self.event])
            body = json.loads(urlopen.call_args.args[0].data)
        schema = body["format"]["properties"]["events"]["items"]
        fields = schema["properties"]["subjects"]["items"]["properties"]["fields"]
        self.assertEqual(set(fields["required"]), set(REGISTRY_FIELDS))
        self.assertEqual(body["options"]["temperature"], 0)
        self.assertIs(body["stream"], False)
        self.assertEqual(self.models.settings()["models"]["impact"], "impact-test")
        self.assertEqual(set(self.models.settings()["prompt_sha256"]), {"extract", "scope", "impact"})

    def test_unquoted_input_and_missing_criteria_are_errors(self):
        self.fields["inn"] = "9900000024"
        with self.mock_chat({"events": [self.event]}), self.assertRaisesRegex(ValueError, "inn"):
            self.models.extract(self.article)
        del self.fields["inn"]
        with self.mock_chat({"events": [self.event]}), self.assertRaises(ValueError):
            self.models.extract(self.article)

    def test_strong_cash_amount_without_scale_is_sent_back_for_confirmation(self):
        quote = 'Компания получила грант в 20 миллионов рублей.'
        self.event.update(quote=quote, subjects=[])
        self.article["text"] = quote
        initial = {"impact": 1, "quote": quote}
        moderate = {"impact": 0.5, "quote": quote}
        with patch.object(self.models, "_call", side_effect=[initial, moderate]) as call:
            self.assertEqual(self.models.impact(self.article, self.event, self.target, "2026-12-01"), moderate)
            self.assertEqual(call.call_args.args[1]["previous_assessment"], initial)
        with patch.object(self.models, "_call", return_value=initial), self.assertRaisesRegex(ValueError, "масштаба"):
            self.models.impact(self.article, self.event, self.target, "2026-12-01")
        quote += " Это треть годовой выручки компании."
        self.event["quote"] = self.article["text"] = quote
        with patch.object(self.models, "_call", return_value={"impact": 1, "quote": quote}) as call:
            self.models.impact(self.article, self.event, self.target, "2026-12-01")
            call.assert_called_once()

    def test_scope_accepts_only_existing_targets_and_matched_kinds(self):
        for result in [{"scope": "direct", "keys": ["c2"], "quote": self.quote},
                       {"scope": "group", "keys": ["c1"], "quote": self.quote},
                       {"scope": "direct", "keys": ["c1", "c1"], "quote": self.quote}]:
            with self.subTest(result=result), self.mock_chat(dict(result, is_global=False)), self.assertRaises(ValueError):
                self.models.scope(self.article, self.event, [self.target], "2026-12-02")

    def test_impact_validates_quotes_scores_and_never_sends_membership(self):
        for impact, quote in [(True, self.quote), (0.25, self.quote), (None, self.quote), (1, "иная статья")]:
            with self.subTest(impact=impact, quote=quote), self.mock_chat({"impact": impact, "quote": quote}):
                with self.assertRaises(ValueError):
                    self.models.impact(self.article, self.event, self.target, "2026-12-02")
        result = {"impact": 0.5, "quote": "погасило недоимку"}
        with self.mock_chat(result) as urlopen:
            self.assertEqual(self.models.impact(self.article, self.event, self.target, "2026-12-02"), result)
            self.assertNotIn(b"sensitive-inn", urlopen.call_args.args[0].data)

    def test_budget_and_incomplete_generation(self):
        with self.mock_chat({"events": []}, reason="length"), self.assertRaisesRegex(ValueError, "неполный"):
            self.models.extract(self.article)
        small = OllamaModels(num_ctx=4200)
        with patch("news_mvp.models.urlopen") as urlopen, self.assertRaisesRegex(ValueError, "контекста"):
            small.extract(self.article)
        urlopen.assert_not_called()

    def test_long_article_keeps_end_and_deduplicates_grounded_events(self):
        headline = self.quote
        last = "Поставщик получил новый заказ."
        article = {**self.article, "title": headline, "text": "Материалы обзора.\n" * 2500 + last}
        parts = []

        def fake_server(req, timeout):
            part = json.loads(json.loads(req.data)["messages"][1]["content"])["article"]
            parts.append(part["text"])
            events = [self.event]
            if last in part["text"]:
                events.append({**self.event, "fact": last, "quote": last, "subjects": []})
            result = {"events": events}
            env = {"done": True, "done_reason": "stop", "message": {"content": json.dumps(result)}}
            return io.BytesIO(json.dumps(env).encode())

        with patch("news_mvp.models.urlopen", side_effect=fake_server):
            output = list(self.models.extract_with_context(article))
        self.assertGreater(len(parts), 1)
        self.assertEqual([event["quote"] for _, event in output], [headline, last])
        self.assertIn(last, output[-1][0]["text"])
        self.assertTrue(all(part in article["text"] for part in parts))

    def test_scoring_large_article_uses_grounded_event_evidence(self):
        article = {**self.article, "text": "Длинный обзор. " * 9000 + self.quote}
        scope = {"scope": "direct", "keys": ["c1"], "is_global": False, "quote": self.quote}
        impact = {"impact": 0.5, "quote": self.quote}
        with self.mock_chat(scope) as call:
            self.assertEqual(self.models.scope(article, self.event, [self.target], "2026-12-01"), scope)
            self.assertEqual(json.loads(json.loads(call.call_args.args[0].data)["messages"][1]["content"])
                             ["article"]["text"], self.quote)
        with self.mock_chat(impact):
            self.assertEqual(self.models.impact(article, self.event, self.target, "2026-12-01"), impact)

    def test_global_scope_requires_confirmed_unrestricted_group(self):
        quote = "Всем МСП России разрешена отсрочка."
        self.article["text"] = quote
        filters = dict.fromkeys(("region", "okved", "category", "type"))
        self.event.update(quote=quote, subjects=[], scope={"quote": quote, "filters": filters,
                          "explicit_all": True, "unverified_conditions": []})
        group = dict(self.target, kind="group", key="group", profile={})
        reply = {"scope": "group", "is_global": True, "keys": ["group"], "quote": quote}
        with self.mock_chat(reply):
            self.assertTrue(self.models.scope(self.article, self.event, [group], "2026-12-01")["is_global"])
        with self.mock_chat(dict(reply, quote="разрешена отсрочка")), self.assertRaisesRegex(ValueError, "всех МСП"):
            self.models.scope(self.article, self.event, [group], "2026-12-01")
        group["profile"] = {"region": "Тульская"}
        filters["region"] = "Тульская"
        with self.mock_chat(reply), self.assertRaisesRegex(ValueError, "is_global"):
            self.models.scope(self.article, self.event, [group], "2026-12-01")

    def test_future_article_does_not_get_an_impact(self):
        with patch("news_mvp.models.urlopen") as urlopen:
            self.assertIsNone(self.models.impact(self.article, self.event, self.target, "2026-11-30")["impact"])
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

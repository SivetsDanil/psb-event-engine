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

    @staticmethod
    def bundle(decision):
        return {"decisions": [{"event_no": 1, **decision}]}

    def assess_case(self, article, event, targets, day):
        case = {"event_no": 1, "event": event, "targets": targets}
        decision, = self.models.assess(article, [case], day)["decisions"]
        self.assertEqual(decision["event_no"], 1)
        return {key: value for key, value in decision.items() if key != "event_no"}

    def mock_chat(self, content, reason="stop"):
        if "assessments" in content:
            content = self.bundle(content)
        envelope = {"done": True, "done_reason": reason, "message": {"content": json.dumps(content)}}
        return patch("news_mvp.models.urlopen", return_value=io.BytesIO(json.dumps(envelope).encode()))

    def decision(self, items, *, scope="direct", quote=None, is_global=False):
        return {"scope": scope, "is_global": is_global, "quote": self.quote if quote is None else quote,
                "assessments": [{"key": key, "impact": impact, "quote": evidence}
                                for key, impact, evidence in items]}

    def test_extract_fields_and_two_model_options(self):
        with self.mock_chat({"events": [self.event]}) as urlopen:
            self.assertEqual(self.models.extract(self.article), [self.event])
            body = json.loads(urlopen.call_args.args[0].data)
        schema = body["format"]["properties"]["events"]["items"]
        fields = schema["properties"]["subjects"]["items"]["properties"]["fields"]
        self.assertEqual(set(fields["required"]), set(REGISTRY_FIELDS))
        self.assertEqual(body["options"]["temperature"], 0)
        self.assertIs(body["stream"], False)
        self.assertEqual(self.models.settings()["models"]["impact"], "impact-test")
        self.assertEqual(set(self.models.settings()["prompt_sha256"]), {"extract", "impact"})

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
        initial = self.decision([("c1", 1, quote)], quote=quote)
        moderate = self.decision([("c1", .5, quote)], quote=quote)
        with patch.object(self.models, "_call", return_value=self.bundle(initial)), self.assertRaisesRegex(ValueError, "масштаба"):
            self.assess_case(self.article, self.event, [self.target], "2026-12-01")
        with patch.object(self.models, "_call", side_effect=[self.bundle(initial), self.bundle(moderate)]) as call:
            self.assertEqual(self.assess_case(self.article, self.event, [self.target], "2026-12-01"), moderate)
            self.assertEqual(call.call_args.args[1]["selected_keys"], {1: ["c1"]})
            self.assertEqual(call.call_count, 2)
        quote += " Это треть годовой выручки компании."
        self.event["quote"] = self.article["text"] = quote
        with patch.object(self.models, "_call", return_value=self.bundle(self.decision([("c1", 1, quote)], quote=quote))) as call:
            self.assess_case(self.article, self.event, [self.target], "2026-12-01")
            call.assert_called_once()

    def test_scope_accepts_only_existing_targets_and_matched_kinds(self):
        for kind, keys in [("direct", ["c2"]), ("group", ["c1"]), ("direct", ["c1","c1"])]:
            answer = self.decision([(key, .5, self.quote) for key in keys], scope=kind)
            with self.subTest(answer=answer), self.mock_chat(answer), self.assertRaises(ValueError):
                self.assess_case(self.article, self.event, [self.target], "2026-12-02")

    def test_impact_validates_quotes_scores_and_never_sends_membership(self):
        for impact, quote in [(True, self.quote), (0.25, self.quote), (None, self.quote), (1, "иная статья"),
                              (0, None)]:
            with self.subTest(impact=impact, quote=quote), self.mock_chat(self.decision([("c1", impact, quote)])):
                with self.assertRaises(ValueError):
                    self.assess_case(self.article, self.event, [self.target], "2026-12-02")
        result = self.decision([("c1", .5, "погасило недоимку")])
        with self.mock_chat(result) as urlopen:
            self.assertEqual(self.assess_case(self.article, self.event, [self.target], "2026-12-02"), result)
            urlopen.assert_called_once()
            self.assertNotIn(b"sensitive-inn", urlopen.call_args.args[0].data)

    def test_mixed_targets_get_distinct_estimates_in_one_request(self):
        group = dict(self.target, kind="group", key="group", profile={"region": "Тульская"})
        region = "Малым предприятиям Тульской области доступна отсрочка."
        self.event["scope"] = {"quote": region, "filters": {"region": "Тульская"},
                               "unverified_conditions": [], "explicit_all": False}
        self.article["text"] += " " + region
        expected = self.decision([("group", .5, region), ("c1", None, None)], scope="mixed", quote=region)
        with self.mock_chat(expected) as calls:
            self.assertEqual(self.assess_case(self.article, self.event, [self.target, group], "2026-12-01"), expected)
            calls.assert_called_once()
            body = json.loads(calls.call_args.args[0].data)
            self.assertEqual(len(json.loads(body["messages"][1]["content"])["events"][0]["targets"]), 2)
            self.assertEqual(body["model"], "impact-test")
            self.assertEqual(body["options"]["num_predict"], 512 + 2 * 256)
        self.event["scope"]["unverified_conditions"] = ["лицензия"]
        with self.mock_chat(expected), self.assertRaisesRegex(ValueError, "условий"):
            self.assess_case(self.article, self.event, [self.target, group], "2026-12-01")

    def test_budget_and_incomplete_generation(self):
        with self.mock_chat({"events": []}, reason="length"), self.assertRaisesRegex(ValueError, "неполный"):
            self.models.extract(self.article)
        small = OllamaModels(num_ctx=4200)
        with patch("news_mvp.models.urlopen") as urlopen, self.assertRaisesRegex(ValueError, "контекста"):
            small.extract(self.article)
        urlopen.assert_not_called()

    def test_roundup_key_and_evidence_are_scoped_to_their_event(self):
        other = "Другой поставщик сохранил цену."
        article = {**self.article, "text": self.quote + "\n" + other}
        cases = [{"event_no": 1, "event": self.event, "targets": [self.target]},
                 {"event_no": 3, "event": {**self.event, "quote": other, "subjects": []},
                  "targets": [{**self.target, "key": "other"}]}]
        first = {"event_no": 1, **self.decision([("c1", .5, self.quote)])}
        second = {"event_no": 3, **self.decision([("other", 0, other)], quote=other)}
        with self.mock_chat({"decisions": [second, first]}) as post:
            response = self.models.assess(article, cases, "2026-12-01")
            self.assertEqual(response["decisions"], [first, second])
            post.assert_called_once()
        cross_key = {"key": "c1", "impact": 0, "quote": other}
        cross_quote = {"key": "other", "impact": .5, "quote": self.quote}
        for decisions in ([first], [first, first], [first, {**second, "event_no": 2}],
                          [first, {**second, "assessments": [cross_key]}],
                          [first, {**second, "assessments": [cross_quote]}]):
            with self.subTest(decisions=decisions), self.mock_chat({"decisions": decisions}), self.assertRaises(ValueError):
                self.models.assess(article, cases, "2026-12-01")

    def test_empty_scope_and_direct_null_remain_distinct(self):
        case = {"event_no": 7, "event": self.event, "targets": [self.target]}
        for result in ({"scope": "none", "is_global": False, "quote": None, "assessments": []},
                       self.decision([("c1", None, None)])):
            expected = {"decisions": [{"event_no": 7, **result}]}
            with self.mock_chat(expected):
                self.assertEqual(self.models.assess(self.article, [case], "2026-12-01"), expected)

    def test_context_limit_splits_between_events_before_sending(self):
        cases = [{"event_no": number, "event": self.event,
                  "targets": [{**self.target, "profile": {"name": "А" * 1600}}]} for number in (1, 2)]
        batches = []

        def fake_server(req, timeout):
            payload = json.loads(json.loads(req.data)["messages"][1]["content"])
            numbers = [case["event_no"] for case in payload["events"]]
            batches.append(numbers)
            decisions = [{"event_no": n, **self.decision([("c1", .5, self.quote)])} for n in numbers]
            reply = {"done": True, "done_reason": "stop", "message": {"content": json.dumps({"decisions": decisions})}}
            return io.BytesIO(json.dumps(reply).encode())

        # Measure the actual single-event request, then give the adapter just enough
        # context for that event. A preflight failure must cost no provider calls.
        with patch("news_mvp.models.urlopen", side_effect=fake_server) as post:
            self.models.assess(self.article, cases[:1], "2026-12-01")
            single = json.loads(post.call_args.args[0].data)
            self.models.num_ctx = sum(len(m["content"].encode()) for m in single["messages"]) + 256 + single["options"]["num_predict"]
            batches.clear()
            result = self.models.assess(self.article, cases, "2026-12-01")
        self.assertEqual(batches, [[1], [2]])
        self.assertEqual([d["event_no"] for d in result["decisions"]], [1, 2])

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
        expected = self.decision([("c1", .5, self.quote)])
        with self.mock_chat(expected) as call:
            self.assertEqual(self.assess_case(article, self.event, [self.target], "2026-12-01"), expected)
            call.assert_called_once()
            self.assertEqual(json.loads(json.loads(call.call_args.args[0].data)["messages"][1]["content"])
                             ["article"]["text"], self.quote)

    def test_global_scope_requires_confirmed_unrestricted_group(self):
        quote = "Всем МСП России разрешена отсрочка."
        self.article["text"] = quote
        filters = dict.fromkeys(("region", "okved", "category", "type"))
        self.event.update(quote=quote, subjects=[], scope={"quote": quote, "filters": filters,
                          "explicit_all": True, "unverified_conditions": []})
        group = dict(self.target, kind="group", key="group", profile={})
        reply = self.decision([("group", .5, quote)], scope="group", is_global=True, quote=quote)
        with self.mock_chat(reply):
            self.assertTrue(self.assess_case(self.article, self.event, [group], "2026-12-01")["is_global"])
        with self.mock_chat(dict(reply, quote="разрешена отсрочка")), self.assertRaisesRegex(ValueError, "всех МСП"):
            self.assess_case(self.article, self.event, [group], "2026-12-01")
        group["profile"] = {"region": "Тульская"}
        filters["region"] = "Тульская"
        with self.mock_chat(reply), self.assertRaisesRegex(ValueError, "is_global"):
            self.assess_case(self.article, self.event, [group], "2026-12-01")

    def test_future_article_or_empty_funnel_skips_joint_request(self):
        with patch("news_mvp.models.urlopen") as urlopen:
            for targets, day in (([self.target], "2026-11-30"), ([], "2026-12-02")):
                decision = self.assess_case(self.article, self.event, targets, day)
                self.assertEqual(decision, {"scope": "none", "is_global": False, "quote": None, "assessments": []})
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

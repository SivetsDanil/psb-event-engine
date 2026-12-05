import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from news_mvp.funnel import REGISTRY_FIELDS, load_registry


def subject(quote, role="поставщик", **values):
    return {"role": role, "quote": quote, "fields": {**dict.fromkeys(REGISTRY_FIELDS), **values}}


def scope(quote, *, explicit_all=False, conditions=(), **filters):
    return {"quote": quote, "explicit_all": explicit_all, "unverified_conditions": list(conditions),
            "filters": {**dict.fromkeys(("region", "okved", "category", "type")), **filters}}


class NewsFunnelTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "registry #1.sqlite3"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE companies(inn,ogrn,name,clean_name,region,okved,category,type)")
            db.executemany("INSERT INTO companies VALUES(?,?,?,?,?,?,?,?)", [
                ("7700000001", "1000000000001", 'ООО "Вектор"', "Вектор", "Москва", "74.20", "SMALL", "UL"),
                ("5000000002", "1000000000002", 'ООО "Вектор"', "Вектор", "Московская", "74.20.1", "MICRO", "UL"),
                ("7100000003", "1000000000003", 'ООО "Фотогео"', "Фотогео", "Тульская", "74.20", "SMALL", "UL"),
                ("7100000004", "1000000000004", 'АО "Метрия"', "Метрия", "Тульская", "26.51.1", "SMALL", "UL"),
            ])
            db.commit()
        self.registry = load_registry(self.path)

    def match(self, *subjects, group=None):
        return self.registry.match({"fact": "", "stage": "occurred", "quote": "",
                                    "subjects": list(subjects), "scope": group})

    def test_prefilter_identifier_and_full_names(self):
        self.assertTrue(self.registry.mentions("Договор исполнило ООО «Вектор»."))
        self.assertTrue(self.registry.mentions("Фотогео объявило набор."))
        self.assertTrue(self.registry.mentions("В извещении указан ИНН 7700000001."))
        self.assertFalse(self.registry.mentions("Экономический вектор. Объект № 177000000010."))

    def test_direct_funnel(self):
        self.assertEqual(self.match(subject('ООО «Вектор»', name="ООО Вектор")), [])
        hit = self.match(subject('ООО «Вектор» из Московской области', name="ООО Вектор",
                                 region="Московская область", type="UL"))
        self.assertEqual(hit[0]["inns"], ["5000000002"])
        self.assertEqual(hit[0]["profile"]["region"], "Московская")
        self.assertNotIn("revenue", hit[0]["profile"])
        hit = self.match(subject('ИНН 7700000001', inn="7700000001"),
                         subject('ИНН 7100000003', role="заказчик", inn="7100000003"))
        self.assertEqual({row["role"]: row["inns"][0] for row in hit},
                         {"поставщик":"7700000001", "заказчик":"7100000003"})

    def test_legal_form_is_a_direct_clue_but_not_all_legal_entities(self):
        quote = 'ООО «Вектор», ИНН 7700000001, поставило приборы.'
        hit = self.match(subject(quote, inn="7700000001", name="ООО Вектор", type="UL"))
        self.assertEqual(hit[0]["inns"], ["7700000001"])
        for fragment in ("Для всех ООО", "Для юридических лиц в форме ООО"):
            self.assertEqual(self.match(group=scope(fragment, type="UL")), [])

    def test_uncited_metadata_may_only_corroborate_unique_quoted_name(self):
        quote = 'Грант достался заводу "Фотогео".'
        fields = dict(name="Фотогео", region="Тульская область", type="UL")
        self.assertEqual(self.match(subject(quote, **fields))[0]["inns"], ["7100000003"])
        self.assertEqual(self.match(subject(quote, **{**fields, "region": "Москва"})), [])
        self.assertEqual(self.match(subject('Получатель «Вектор».', name="Вектор",
                                            region="Москва", type="UL")), [])
        self.assertEqual(self.match(subject('Упомянут Фотогео.', **fields)), [])

    def test_conflicting_or_ungrounded_identifier_never_falls_back_to_name(self):
        for quote, fields in [
            ('ООО «Фотогео»', {"name":"Фотогео", "inn":"7100000003"}),
            ('ООО «Фотогео», ИНН 7700000001', {"name":"Фотогео"}),
            ('ИНН 7700000001 и ОГРН 1000000000002', {"inn":"7700000001", "ogrn":"1000000000002"}),
            ('ИНН 7700000001', {"inn":"7700000001", "name":"Фотогео"}),
        ]:
            with self.subTest(quote=quote):
                self.assertEqual(self.match(subject(quote, **fields)), [])

    def test_group_intersection_and_parent_okved(self):
        hit = self.match(group=scope("Для малых предприятий Тульской области с ОКВЭД 74.2",
                                     region="Тульская область", category="SMALL", okved="74.2"))
        self.assertEqual(hit[0]["inns"], ["7100000003"])
        self.assertEqual(hit[0]["profile"]["okved"], "74.2")
        hit = self.match(group=scope("Для МСП Московской области", region="50"))
        self.assertEqual(hit[0]["inns"], ["5000000002"])
        hit = self.match(group=scope("Для МСП в Москве", region="Москва"))
        self.assertEqual(hit[0]["inns"], ["7700000001"])

    def test_missing_conditions_never_expand_audience(self):
        scopes = [
            scope("Всем МСП Тульской области", explicit_all=True),
            scope("Малые предприятия Тульской области", region="Тульская"),
            scope("Всем МСП на УСН в Тульской области", region="Тульская"),
            scope("МСП, работающим в Тульской области", region="Тульская"),
            scope("Для всех МСП", explicit_all=True, conditions=["требуется лицензия"]),
            scope("Проект принят в Тульской области", region="Тульская"),
            scope("Всем МСП", explicit_all=False),
            scope("Всем МСП Казахстана разрешена отсрочка.", explicit_all=True),
            scope("Всем МСП разрешена отсрочка.", explicit_all=True),
            scope("Все субъекты малого и среднего предпринимательства из сельской местности", explicit_all=True),
        ]
        for group in scopes:
            with self.subTest(group=group):
                self.assertEqual(self.match(group=group), [])
        hit = self.match(group=scope("Все субъекты малого и среднего предпринимательства России",
                                     explicit_all=True))
        self.assertEqual(len(hit[0]["inns"]), 4)

    def test_all_fields_represent_actual_registry(self):
        path = Path(__file__).resolve().parents[1] / "data" / "drones.db"
        if not path.exists():
            self.skipTest("Нет полной выгрузки")
        fields = set()
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for table in ("companies", "features", "worker_history", "ml_dataset"):
                fields.update(row[1] for row in db.execute("PRAGMA table_info(" + table + ")"))
        self.assertEqual(fields, set(REGISTRY_FIELDS))

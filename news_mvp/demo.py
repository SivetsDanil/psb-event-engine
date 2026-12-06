"""Вымышленные данные и фиксированные ответы для прогона без модели и интернета."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .funnel import REGISTRY_FIELDS


INN = "9900000017"
DIRECT = "ООО «Учебная Аэрофото» (ИНН 9900000017) потеряло контракт на 35% годовой выручки."
GROUP = "Все малые предприятия, зарегистрированные в Тульской области, вправе подать заявку на налоговую отсрочку."


def prepare(directory):
    root = Path(directory)
    root.mkdir(exist_ok=True, parents=True)
    registry_path, jsonl = root / "demo-registry.sqlite3", root / "demo-input.jsonl"
    with closing(sqlite3.connect(registry_path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS companies(inn TEXT PRIMARY KEY, ogrn TEXT,
            name TEXT, clean_name TEXT, region TEXT, okved TEXT, category TEXT, type TEXT,
            registry_date TEXT, worker_count INTEGER, revenue REAL)""")
        db.executemany("INSERT OR IGNORE INTO companies VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (INN, None, "ООО «Учебная Аэрофото»", "Учебная Аэрофото", "Тульская", "74.20",
             "SMALL", "UL", None, None, None),
            ("9900000024", None, "ООО «Учебная Геодезия»", "Учебная Геодезия", "Тульская",
             "71.12.6", "SMALL", "UL", None, None, None),
            ("9900000031", None, "ООО «Учебная Картография»", "Учебная Картография", "Московская",
             "74.20", "SMALL", "UL", None, None, None),
        ])
    examples = [("Потеря контракта", DIRECT), ("Налоговая отсрочка", GROUP),
                ("Открытие магазина", "Дрон снял открытие магазина.")]
    with jsonl.open("w", encoding="utf-8") as out:
        for i, (title, text) in enumerate(examples):
            article = {"title": title, "text": text, "source": "Учебный пример",
                       "published_at": "2026-12-01", "url": "https://example.invalid/" + str(i)}
            out.write(json.dumps(article, ensure_ascii=False) + "\n")
    return registry_path, jsonl


class FixtureModels:
    """Два заранее известных ответа; используется только с примерами выше."""

    def settings(self):
        return {"provider": "synthetic-fixtures", "version": 1}

    def extract(self, article):
        quote = article["text"]
        event = {"fact": quote, "quote": quote, "stage": "open", "subjects": [], "scope": None}
        if quote == DIRECT:
            fields = dict.fromkeys(REGISTRY_FIELDS)
            fields.update(inn=INN, name="ООО «Учебная Аэрофото»")
            event.update(stage="occurred", subjects=[{"role": "поставщик", "fields": fields, "quote": quote}])
        elif quote == GROUP:
            event["scope"] = {"filters": {"region": "Тульская область", "category": "SMALL",
                                          "type": None, "okved": None},
                              "explicit_all": False, "unverified_conditions": [], "quote": quote}
        elif quote == "Дрон снял открытие магазина.":
            return []
        else:
            raise ValueError("Для реальных новостей выберите OllamaModels")
        return [event]

    def assess(self, article, events, as_of, *, heartbeat=None):
        decisions = []
        for case in events:
            event, targets = case["event"], case["targets"]
            kinds = {target["kind"] for target in targets}
            impact = -1 if event["quote"] == DIRECT else 0.5
            decisions.append({"event_no": case["event_no"], "scope": "mixed" if len(kinds) > 1 else targets[0]["kind"],
                              "is_global": False, "quote": event["quote"],
                              "assessments": [{"key": target["key"], "impact": impact, "quote": event["quote"]}
                                              for target in targets]})
        return {"decisions": decisions}

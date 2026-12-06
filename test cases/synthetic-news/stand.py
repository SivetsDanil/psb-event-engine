"""Автономный стенд новостей с вымышленными компаниями и заданной разметкой."""

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from random import Random
from typing import Optional
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "docs/event-demo")]

from news_mvp.collector import poll_sources
from news_mvp.funnel import REGISTRY_FIELDS, load_registry
from news_mvp.models import _check_event
from news_mvp.parser import parse_pending
from portfolio import workspace
from prepare import prepare_registry


SOURCES = ("Бюллетень первичных документов", "Региональная деловая редакция", "Отраслевой дайджест")
PLACES = (("Тульская", "Тульской области", "Тула"), ("Пермский край", "Пермском крае", "Пермь"),
          ("Новосибирская", "Новосибирской области", "Новосибирск"), ("Томская", "Томской области", "Томск"),
          ("Ярославская", "Ярославской области", "Ярославль"), ("Иркутская", "Иркутской области", "Иркутск"))
NAMES = ("Геосвод", "Контур карт", "Кадастровый атлас", "Полевой меридиан", "Карта рельефа",
         "Точка плана", "Масштаб работ", "Геолиния")
PATTERNS = (
    ("Предприятие получило аванс", "{org} заключило контракт на картографирование и получило аванс в размере {share}% годовой выручки.", 1),
    ("Заказчик оплатил работы", "Заказчик перечислил {org} окончательный платёж по договору. Оплата покрыла треть годовых расходов на материалы.", 1),
    ("Завершено расширение производства", "{org} открыло новую площадку. На первый квартал работы подписаны заказы с авансом на {amount} тыс. рублей.", .5),
    ("Начался набор сотрудников", "{org} объявило набор сотрудников для исполнения подписанного договора. В проектном офисе открыто {count} вакансий.", .5),
    ("Экспорт услуг принёс первую выручку", "{org} получило от зарубежного заказчика {amount} тыс. рублей за цифровой план местности.", .5),
    ("Проект выиграл грант", "{org} получило грант на расширение лаборатории. Средства покрывают {share}% годовых расходов по утверждённой смете.", 1),
    ("Победа в муниципальной закупке", "{org} признано победителем закупки. Стороны подписали договор на проверку городских карт стоимостью {amount} тыс. рублей.", .5),
    ("Заключён договор с новой сетью заказчиков", "{org} заключило контракт на обновление планов территорий. Заказчик уже внёс первый платёж в размере {amount} тыс. рублей.", .5),
    ("Суд удовлетворил иск к подрядчику", "Суд постановил взыскать с {org} сумму в размере {share}% годовой выручки. Решение вступило в силу.", -1),
    ("Инспекция подтвердила налоговую недоимку", "У {org} подтверждена недоимка, равная {share}% годовой выручки. Срок уплаты по требованию инспекции истёк.", -1),
    ("Заказчик расторг договор", "Заказчик расторг договор с {org}. На этот договор приходилось {share}% годовой выручки исполнителя.", -1),
    ("Выездные работы перенесены", "{org} сообщило о простое бригады на {count} рабочих дней. Предприятие продолжит платить аренду оборудования.", -.5),
    ("Просрочен договорный платёж", "{org} уведомило поставщика о просрочке платежа за расходные материалы. Сумма обязательства составляет {amount} тыс. рублей.", -.5),
    ("Заказчик уменьшил объём работ", "Из договора с {org} исключены работы на {amount} тыс. рублей. Остальные этапы заказчик сохранил.", -.5),
    ("Возросли расходы на аренду", "Расходы {org} на аренду лаборатории вырастут на {amount} тыс. рублей в год. Дополнительное соглашение уже подписано.", -.5),
    ("Взыскана неустойка за опоздание", "Суд удовлетворил иск заказчика о взыскании с {org} неустойки в сумме {amount} тыс. рублей за нарушение срока поставки.", -.5),
    ("Согласован новый график приёмки", "{org} и заказчик перенесли дату промежуточной приёмки на {count} дней. Цена договора, сроки оплаты и итоговой сдачи сохранены.", 0),
    ("Обновлены реквизиты офиса", "{org} уведомило клиентов о смене адреса для переписки. Условия действующих договоров и платёжные реквизиты сохранены.", 0),
    ("Стороны обсуждают закупку", "{org} провело переговоры о закупке оборудования. Решение о покупке, сумма и способ оплаты пока неизвестны.", None),
)


def inn(number):
    stem = f"9907{number:05d}"
    control = sum(int(d) * w for d, w in zip(stem, (2, 4, 10, 3, 5, 9, 4, 6, 8))) % 11 % 10
    return stem + str(control)


@dataclass(frozen=True)
class Story:
    title: str
    quote: str
    text: str
    published: date
    rank: int
    impact: Optional[float]
    inn: str = ""
    region: str = ""


def material(day):
    """Первые три компании образуют контроль доверия, четвёртая — пустую карточку."""
    companies = [(inn(i + 1), "Учебный " + name, "Самарская", "71.12") for i, name in
                 enumerate(("Контур А", "Контур Б", "Контур В", "Контур Г"))]
    stories = []
    for rank, (key, name, *_) in enumerate(companies[:3], 1):
        title = f"Синтетика · Налоговое требование к компании «{name}»"
        quote = (f"У ООО «{name}» (ИНН {key}) подтверждена недоимка 2 млн рублей, равная 20% годовой "
                 "выручки. Срок исполнения требования истёк.")
        stories.append(Story(title, quote, quote + " Инспекция направила организации акт сверки расчётов.",
                             day, rank, -1, key))

    rng = Random(6371)
    # Каждая компания получает собственную историю из разных событий за восемь месяцев.
    for region_no, (region, location, city) in enumerate(PLACES):
        for company_no, label in enumerate(NAMES):
            key = inn(len(companies) + 1)
            name = f"{label}-{city} (демо)"
            companies.append((key, name, region, "71.12" if company_no % 2 == 0 else "74.20"))
            track = (company_no + region_no) % 3
            pool = list(range(len(PATTERNS)))
            if track == 0:
                pool = list(range(8)) + [11, 13, 16, 17, 18]
            elif track == 1:
                pool = list(range(8, 19)) + [2, 4]
            for seq, pattern in enumerate(rng.sample(pool, 12)):
                headline, template, impact = PATTERNS[pattern]
                org = f"ООО «{name}» (ИНН {key})"
                quote = template.format(org=org, share=rng.choice((15, 20, 25, 30)), count=rng.randint(3, 9),
                                        amount=rng.randrange(125, 875, 25))
                title = f"Синтетика · {name}. {headline}"
                text = f"{city}. {quote} Учебная публикация, данные вымышлены."
                published = day - timedelta(days=seq * 18 + rng.randrange(3, 16))
                stories.append(Story(title, quote, text, published, rng.randint(1, 3), impact, key))
        quote = (f"Все МСП, зарегистрированные в {location} с основным ОКВЭД 71.12, получили "
                 "право на компенсацию затрат на расширение производства.")
        stories.append(Story(f"Синтетика · Региональная компенсация ({region})", quote,
                             quote + " Приём заявлений на компенсацию открыт.", day - timedelta(days=2),
                             1, .5, region=region))
    return companies, stories


class ScenarioLabels:
    """Эталонная разметка доступна только при создании нового изолированного стенда."""
    def __init__(self, stories):
        self.labels = {s.title: s for s in stories}

    def settings(self):
        return {"provider": "synthetic-editorial-labels", "models": {"impact": "Синтетика · сценарная разметка"},
                "version": 1}

    def extract(self, article):
        s = self.labels[article["title"]]
        subjects, scope = [], None
        if s.inn:
            fields = dict.fromkeys(REGISTRY_FIELDS)
            fields["inn"] = s.inn
            subjects.append({"fields": fields, "quote": s.quote, "role": "участник события"})
        else:
            scope = {"filters": {"region": s.region, "category": None, "type": None, "okved": "71.12"},
                     "quote": s.quote, "explicit_all": False, "unverified_conditions": []}
        event = {"fact": s.quote, "quote": s.quote, "stage": "occurred", "subjects": subjects, "scope": scope}
        _check_event(event, article)
        return [event]

    def assess(self, article, events, as_of, *, heartbeat=None):
        s = self.labels[article["title"]]
        scope = "direct" if s.inn else "group"
        return {"decisions": [{"event_no": case["event_no"], "scope": scope, "is_global": False, "quote": s.quote,
                               "assessments": [{"key": t["key"], "impact": s.impact,
                                                "quote": s.quote if s.impact is not None else None}
                                               for t in case["targets"]]} for case in events]}


def write_sources(site, stories, port, day):
    base = f"http://127.0.0.1:{port}"
    sources = []
    for rank, name in enumerate(SOURCES, 1):
        name = "Синтетика · " + name
        feed = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
        ET.SubElement(feed, "title").text = name
        url = f"{base}/feed-{rank}.xml"
        ET.SubElement(feed, "id").text = url
        ET.SubElement(feed, "updated").text = day.isoformat() + "T00:00:00Z"
        ET.SubElement(ET.SubElement(feed, "author"), "name").text = name
        sources.append(dict(name=name, rank=rank, url=url))
        for i, s in enumerate(stories):
            # Та же статья в источнике третьего ранга проверяет дедупликацию.
            if s.rank != rank and not (i == 0 and rank == 3):
                continue
            filename = f"article-{i+1}-{rank}.html"
            article_url = base + "/" + filename
            stamp = s.published.isoformat()
            entry = ET.SubElement(feed, "entry")
            ET.SubElement(entry, "title").text = s.title
            ET.SubElement(entry, "id").text = article_url
            ET.SubElement(entry, "link", href=article_url)
            ET.SubElement(entry, "published").text = stamp + "T00:00:00Z"
            ET.SubElement(entry, "updated").text = stamp + "T00:00:00Z"
            ET.SubElement(entry, "summary").text = s.title
            html = (f'<!doctype html><html lang="ru"><meta charset="utf-8"><title>{escape(s.title)}</title>'
                    f'<header>{escape(name)} · Вымышленная публикация</header><h1>{escape(s.title)}</h1>'
                    f'<time datetime="{stamp}">{stamp}</time><article><p>{escape(s.text)}</p></article></html>')
            (site / filename).write_text(html, encoding="utf-8")
        ET.ElementTree(feed).write(site/f"feed-{rank}.xml", encoding="utf-8", xml_declaration=True)
    return sources


def populate(root, day, port):
    companies, stories = material(day)
    site = root/"site"
    site.mkdir()
    registry, news, app = (root/f"{s}.sqlite3" for s in ("registry", "news", "app"))
    prepare_registry(registry, day, companies)
    with closing(sqlite3.connect(registry)) as db, db:
        for number, (key, *_) in enumerate(companies[4:]):
            income = 13_000_000 + number * 740_000
            cost = income * (84 + (number * 7) % 27) // 100
            db.execute("UPDATE features SET revenue_sum=?, expense_sum=? WHERE inn=?", (income, cost, key))
            db.execute("UPDATE raw_documents SET text=? WHERE inn=? AND event_type='revenue'",
                       (f"Доход: {income} руб. Расход: {cost} руб.", key))
    idx = load_registry(registry)
    workspace.init(app, idx.by_inn)
    sources = write_sources(site, stories, port, day)
    (root/"sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")

    def fetch(url, origin, headers):
        return (site/urlsplit(url).path.lstrip("/")).read_bytes(), "utf-8", url, {}
    collected = poll_sources(news, sources, registry=idx, triggers=workspace.list_triggers(app),
                             fetch=fetch, per_source=len(stories)+1)
    if collected["articles"] != len(stories) or collected["duplicates"] != 1 or collected["failures"]:
        raise RuntimeError(f"Сбор неполон: {collected}")
    parsed = parse_pending(news, registry, ScenarioLabels(stories), as_of=day.isoformat(),
                           workspace_path=app, limit=len(stories))
    if parsed["errors"] or parsed["done"] != len(stories):
        raise RuntimeError(f"Разбор неполон: {parsed}")
    with closing(sqlite3.connect(news)) as db:
        totals = dict(db.execute("SELECT kind, count(*) FROM news_scores JOIN news_audiences ON "
                                 "audience_id=id GROUP BY kind"))
    if totals != {"direct": len(stories)-len(PLACES), "group": len(PLACES)}:
        raise ValueError(f"Число найденных адресатов расходится с разметкой: {totals}")
    manifest = {"dataset": "СИНТЕТИКА · компании, публикации и сценарные оценки вымышлены",
                "day": day.isoformat(), "companies": len(companies), "collection": collected, "parser": parsed}
    (root/"manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{manifest['dataset']}. Компаний {len(companies)}, уникальных статей {len(stories)}. Срез {day}.",
          flush=True)


def build(root, day, port):
    if not 1 <= port <= 65535:
        raise ValueError("Порт источников должен быть от 1 до 65535")
    if root.exists() and any(root.iterdir()):
        raise ValueError(f"Для нового стенда нужен пустой каталог: {root}")
    root.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        result = Path(tmp)/"result"
        result.mkdir()
        populate(result, day, port)
        if root.exists():
            root.rmdir()
        result.rename(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    make = cmd.add_parser("build", help="Подготовить SQLite, источники и журнал в пустой папке")
    make.add_argument("directory", type=Path)
    make.add_argument("--day", type=date.fromisoformat, default=date.today())
    make.add_argument("--sources-port", type=int, default=8876)
    show = cmd.add_parser("show", help="Открыть свежий временный стенд и локальные источники")
    show.add_argument("--port", type=int, default=0, help="Порт интерфейса, 0 выбирает свободный")
    show.add_argument("--no-browser", action="store_true")
    show.add_argument("--saved", action="store_true", help="Открыть сохранённый выпуск из snapshot.zip")
    args = parser.parse_args()
    if args.command == "build":
        build(args.directory.resolve(), args.day, args.sources_port)
        return
    with tempfile.TemporaryDirectory(prefix="psb-synthetic-news-") as tmp:
        root = Path(tmp)
        source_port = 0
        if args.saved:
            with ZipFile(Path(__file__).with_name("snapshot.zip")) as archive:
                archive.extractall(root)
            sources = json.loads((root/"sources.json").read_text(encoding="utf-8"))
            source_port = urlsplit(sources[0]["url"]).port
            manifest = json.loads((root/"manifest.json").read_text(encoding="utf-8"))
            print(f"{manifest['dataset']}. Сохранённый срез {manifest['day']}.", flush=True)
        handler = partial(SimpleHTTPRequestHandler, directory=str(root/"site"))
        with ThreadingHTTPServer(("127.0.0.1", source_port), handler) as http:
            if not args.saved:
                populate(root, date.today(), http.server_port)
            threading.Thread(target=http.serve_forever, daemon=True).start()
            try:
                command = [sys.executable, str(PROJECT/"main.py"), "--port", str(args.port),
                           "--registry-db", str(root/"registry.sqlite3"), "--news-db", str(root/"news.sqlite3"),
                           "--app-db", str(root/"app.sqlite3"), "--news-sources", str(root/"sources.json")]
                if args.no_browser:
                    command.append("--no-browser")
                subprocess.run(command, check=True)
            except KeyboardInterrupt:
                pass
            finally:
                http.shutdown()


if __name__ == "__main__":
    main()

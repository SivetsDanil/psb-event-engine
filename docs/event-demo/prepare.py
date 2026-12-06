"""Подготовить учебный реестр и две локальные ленты Atom для штатного сборщика."""

import argparse
import json
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import date
from html import escape
from pathlib import Path


SCHEMA_SOURCE = Path(__file__).resolve().parents[2] / "data" / "drones.db"
BASE_URL = "http://127.0.0.1:8876"
PAGE_STYLE = ("<style>body{max-width:52rem;margin:3rem auto;padding:0 1.5rem;"
              "font:1.15rem/1.5 system-ui,sans-serif}h1{line-height:1.15}"
              "header,time{color:#4c5865}a{color:#194e83}li{margin:.45rem 0}</style>")
COMPANIES = [
    ("9900000017", "Учебный Азимут", "Тульская", "71.12"),
    ("9900000024", "Учебный Репер", "Тульская", "71.12"),
    ("9900000031", "Учебный Меридиан", "Тульская", "74.20"),
    ("9900000049", "Учебный Меридиан", "Московская", "71.12"),
]
ARTICLES = {
    "A": ("Завод подписал экспортный контракт",
          "Поставщик ООО «Учебный Азимут» (ИНН 9900000017) заключил контракт на экспорт "
          "измерительного оборудования с подтверждённой предоплатой в размере 20% годовой выручки."),
    "B": ("Решение о налоговой недоимке вступило в силу",
          "По вступившему в силу решению налоговой инспекции недоимка ООО «Учебный Репер» "
          "(ИНН 9900000024) составила четверть годовой выручки предприятия."),
    "C": ("Площадка объявила результат закупки",
          "Согласно протоколу площадки, ООО «Учебный Меридиан» (ИНН 9900000994) "
          "стало победителем закупки измерительной техники."),
    "D": ("Вечером будет облачно", "После полудня облачность усилится. К вечеру ожидается слабый дождь."),
    "E": ("Вступила в силу программа субсидий для предприятий региона",
          "Всем МСП, зарегистрированным в Тульской области с основным ОКВЭД 71.12, "
          "предоставлена субсидия в размере 20% расходов на расширение производства."),
}


def prepare_registry(path, day, companies=COMPANIES):
    # Используем только определения таблиц. Ни одна запись рабочего реестра не копируется.
    with closing(sqlite3.connect(SCHEMA_SOURCE.as_uri() + "?mode=ro", uri=True)) as source:
        schema = [source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
                  for table in ("companies", "features", "raw_documents")]
    with closing(sqlite3.connect(path)) as db, db:
        for statement in schema:
            db.execute(statement)
        for inn, name, region, okved in companies:
            db.execute("""INSERT INTO companies (inn, name, clean_name, region, okved, category, type, registry_date)
                          VALUES (?, ?, ?, ?, ?, 'SMALL', 'UL', ?)""",
                       (inn, f"ООО «{name}»", name, region, okved, f"01.01.{day.year - 3}"))
            db.execute("""INSERT INTO features (inn, revenue_sum, expense_sum, last_updated)
                          VALUES (?, 10000000, 9800000, ?)""", (inn, day.isoformat()))
            db.execute("""INSERT INTO raw_documents (inn, source_name, event_type, event_date, text)
                          VALUES (?, 'Учебная отчётность', 'revenue', ?, ?)""",
                       (inn, f"31.12.{day.year - 1}", "Доход: 10000000 руб. Расход: 9800000 руб."))


def prepare_feed(site, filename, label, stories, day):
    feed = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    ET.SubElement(feed, "title").text = label
    stamp = day.isoformat() + "T00:00:00Z"
    ET.SubElement(feed, "id").text = f"{BASE_URL}/{filename}"
    ET.SubElement(feed, "updated").text = stamp
    ET.SubElement(ET.SubElement(feed, "author"), "name").text = label
    for slug, (title, body) in stories.items():
        url = f"{BASE_URL}/{slug}.html"
        entry = ET.SubElement(feed, "entry")
        ET.SubElement(entry, "id").text = url
        ET.SubElement(entry, "title").text = title
        ET.SubElement(entry, "link", href=url)
        ET.SubElement(entry, "published").text = stamp
        ET.SubElement(entry, "updated").text = stamp
        ET.SubElement(entry, "summary").text = title  # Тело сборщик загружает по ссылке.
        (site / (slug + ".html")).write_text(
            f'<!doctype html><html lang="ru"><meta charset="utf-8"><title>{escape(title)}</title>{PAGE_STYLE}'
            f'<body><header>{escape(label)} · вымышленные данные</header><h1>{escape(title)}</h1>'
            f'<time datetime="{day}">{day}</time><article><p>{escape(body)}</p></article></body></html>',
            encoding="utf-8")
    ET.ElementTree(feed).write(site / filename, encoding="utf-8", xml_declaration=True)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("directory", type=Path, help="Новый или пустой каталог демонстрации")
    root = args.parse_args().directory.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        args.error("Выберите пустой каталог для нового прогона.")
    day = date.today()
    site = root / "site"
    site.mkdir()
    prepare_registry(root / "registry.sqlite3", day)
    sources = []
    sections = []
    for filename, name, rank, stories in (
            ("feed.xml", "Учебный бюллетень", 1, ARTICLES),
            ("mirror.xml", "Учебный дайджест", 3, {"A-copy": ARTICLES["A"]})):
        prepare_feed(site, filename, name, stories, day)
        sources.append({"name": name, "rank": rank, "url": f"{BASE_URL}/{filename}"})
        items = "".join(f'<li><a href="{slug}.html">{slug} · {escape(title)}</a></li>'
                        for slug, (title, _) in stories.items())
        sections.append(f'<h2>{name}</h2><a href="{filename}">Лента Atom</a> · ранг {rank}<ul>{items}</ul>')
    (site / "index.html").write_text(
        '<!doctype html><html lang="ru"><meta charset="utf-8"><title>Входные публикации</title>'
        + PAGE_STYLE + f'<header>Учебные источники · {day}</header><h1>Входные публикации</h1>'
        + '<p>Компании, реквизиты и сообщения вымышлены.</p>' + "".join(sections) + '</html>', encoding="utf-8")
    (root / "sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Подготовлены 4 вымышленных юрлица, 5 разных публикаций и 1 перепечатка за {day}. Каталог {root}")


if __name__ == "__main__":
    main()

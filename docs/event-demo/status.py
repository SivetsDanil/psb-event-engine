"""Фактическое состояние учебной ленты. Запуск: python status.py КАТАЛОГ [--detail A]."""

import argparse
import sqlite3
import time
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.parse import urlsplit


CASES = ("A", "B", "C", "D", "E", "A-copy")


def open_readonly(stack, path):
    if not path.is_file():
        return None
    db = stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)))
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    return db


def has_table(db, name):
    return db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()


def live_version(db, table):
    if has_table(db, table):
        row = db.execute(f"SELECT run_id FROM {table} WHERE slot='live'").fetchone()
        if row:
            return row[0]
    return None


def job_result(news, version, article_id):
    if version is None:
        return "ожидает разбора", None
    params = (version, article_id)
    if news.execute("SELECT 1 FROM news_done WHERE run_id=? AND article_id=?", params).fetchone():
        return "завершён", None
    work = news.execute("SELECT * FROM news_stream_work WHERE run_id=? AND article_id=?", params).fetchone()
    if work and work["token"] and work["available_at"] > time.time():
        return "в работе", None
    if work and work["last_error"]:
        return "ошибка, повтор", work["last_error"]
    return "ожидает разбора", None


def estimates(news, version, article_id):
    if not version:
        return []
    # Like the card, prefer the direct result (even NULL) for the same INN/event.
    return news.execute("""
        WITH results AS (
          SELECT m.inn, s.event_no, s.raw_impact, s.impact, s.excerpt, g.kind,
                 ROW_NUMBER() OVER (PARTITION BY m.inn,s.event_no ORDER BY (g.kind='direct') DESC) AS priority
          FROM news_weighted_scores s JOIN news_members m USING(audience_id)
          JOIN news_audiences g ON g.id=s.audience_id
          WHERE s.run_id=? AND s.article_id=?)
        SELECT * FROM results WHERE priority=1 ORDER BY event_no,inn
    """, (version, article_id)).fetchall()


def attributed_signals(app, article_id):
    if not has_table(app, "trigger_signal_sources"):
        return []
    rows = app.execute("""
        SELECT src.inn,src.code,t.title,t.action FROM trigger_signal_sources src
        JOIN news_triggers t ON t.code=src.code WHERE src.article_id=? ORDER BY src.inn,src.code
    """, (article_id,)).fetchall()
    result = []
    for row in rows:
        cells = app.execute("SELECT * FROM news_signals WHERE inn=?", (row["inn"],)).fetchone()
        result.append((row, cells[row["code"]]))
    return result


def number(value):
    if value is None:
        return "NULL"
    return f"{value:+.3f}".rstrip("0").rstrip(".") if value else "0"


def report(root, detail):
    with ExitStack() as stack:
        news = open_readonly(stack, root / "news.sqlite3")
        app = open_readonly(stack, root / "app.sqlite3")
        registry = open_readonly(stack, root / "registry.sqlite3")
        version = live_version(news, "news_stream_requested")
        active = live_version(news, "news_stream_active")
        print(f"Разбор live {(version or '—')[:10]}   |   Опубликовано {(active or '—')[:10]}")
        print("Кейс | Сборщик | Разбор | ИНН и итоговая оценка | Записанные ячейки триггеров")
        links = {}
        if has_table(news, "publisher_links"):
            for row in news.execute("SELECT * FROM publisher_links ORDER BY id"):
                url = urlsplit(row["url"])
                if url.hostname in ("localhost", "127.0.0.1"):
                    links[Path(url.path).stem] = row
        for case in (detail,) if detail else CASES:
            link = links.get(case)
            if link is None or link["status"] != "saved":
                status = "ссылка не обнаружена" if link is None else {
                    "filtered": "отфильтровано", "pending": "URL в очереди"
                }[link["status"]]
                print(f"{case} | {status} | — | — | —")
                if detail and link is not None:
                    print(" ".join(filter(None, (link["url"], link["last_error"]))))
                continue
            article_id = link["article_id"]
            original = links.get("A")
            duplicate = case == "A-copy" and original is not None and original["article_id"] == article_id
            if duplicate and not detail:
                print(f"{case} | та же статья, что A | см. A | см. A | см. A")
                continue
            status, error = job_result(news, version, article_id)
            scores = estimates(news, version, article_id)
            signals = attributed_signals(app, article_id)
            addresses = ", ".join(f"{s['inn']} {number(s['impact'])}" for s in scores) or "—"
            codes = ", ".join(dict.fromkeys(row["code"] for row, value in signals if value is not None))
            print(f"{case} | {'та же статья, что A' if duplicate else 'статья в БД'} | {status} | "
                  f"{addresses} | {codes or ('—' if has_table(app, 'news_signals') else 'БД не открыта')}")
            if not detail:
                continue
            article = news.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
            matched = news.execute("SELECT code FROM article_triggers WHERE article_id=? ORDER BY code", (article_id,))
            print(f"{article['title']}\nИсточник: {article['source']}, ранг {article['source_rank']}, "
                  f"{article['published_at']}\n{article['url']}\nID: {article_id}")
            print("Категории при сборе:", ", ".join(row[0] for row in matched) or "нет")
            if error:
                print("Последняя ошибка разбора:", error)
            for s in scores:
                print(f"Событие {s['event_no']} · {s['inn']} · {s['kind']} · "
                      f"модель {number(s['raw_impact'])} → с весом источника {number(s['impact'])}")
                if has_table(registry, "companies"):
                    company = registry.execute("SELECT name,region,okved FROM companies WHERE inn=?", (s["inn"],)).fetchone()
                    if company:
                        print(f"  {company['name']} · {company['region']} · ОКВЭД {company['okved']}")
                print("  Цитата:", s["excerpt"])
            for row, value in signals:
                print(f"Ячейка {row['inn']} / {row['code']} = {number(value)} · {row['title']} · {row['action']}")
            if status == "завершён":
                numeric = sum(s["impact"] is not None for s in scores)
                print(f"Итог: числовых оценок по ИНН — {numeric}.", end=" ")
                if has_table(app, "news_signals"):
                    print(f"Текущих ячеек от этой статьи — {len(signals)}.")
                else:
                    print("БД ячеек недоступна.")
        print("«—» означает отсутствие записи на этом этапе. 0 — числовая оценка, NULL — значение не определено.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, metavar="КАТАЛОГ")
    parser.add_argument("--detail", choices=CASES, help="Показать источник, цитату и основания ячеек")
    args = parser.parse_args()
    report(args.directory, args.detail)

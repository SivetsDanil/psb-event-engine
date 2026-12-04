"""Собрать историю доходов по ИНН реестра из годовых ZIP проекта «Если быть точным».

Для разовой сборки нужен duckdb. Приложение читает готовый SQLite стандартной
библиотекой. Пример: python import_fns_turnover.py отчет-2024.zip отчет-2025.zip
"""

import argparse
import os
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from portfolio.registry import REGISTRY, _report_amounts


VERSION = "20260605"
FIRST_YEAR = 2024
LAST_YEAR = 2025
SOURCE = "https://tochno.st/datasets/sme"
OUTPUT = REGISTRY.with_name("fns_turnover_history.sqlite3")


def local_incomes(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        inns = [r[0] for r in db.execute("SELECT inn FROM companies")]
        documents = defaultdict(list)
        for inn, body in db.execute(
            "SELECT inn, text FROM raw_documents WHERE event_type = 'revenue' AND event_date = ?",
            (f"31.12.{LAST_YEAR}",),
        ):
            if isinstance(body, str):
                documents[inn].append(body)
    incomes = {inn: _report_amounts(texts)[0] for inn, texts in documents.items()}
    return inns, incomes


def archive_incomes(db, archive, year, folder):
    member = f"entire/data_sme_153_entire_year_{year}_v{VERSION}.parquet"
    parquet = folder / f"{year}.parquet"
    with ZipFile(archive) as source, source.open(member) as compressed, parquet.open("wb") as target:
        shutil.copyfileobj(compressed, target, 1024 * 1024)
    # При изменении атрибутов МСП один ИНН может встречаться несколько раз в году.
    # Доход учитывается один раз, если все непустые значения совпали.
    rows = db.execute("""
        SELECT s.tax_number, min(s.revenue),
               CASE WHEN COUNT(DISTINCT s.expenditure) = 1 AND MIN(s.expenditure) >= 0
                          AND isfinite(MAX(s.expenditure)) THEN MIN(s.expenditure) END
        FROM read_parquet(?) AS s JOIN registry AS r ON r.inn = s.tax_number
        WHERE s.year = ? AND s.revenue IS NOT NULL
        GROUP BY s.tax_number
        HAVING COUNT(DISTINCT s.revenue) = 1 AND MIN(s.revenue) >= 0 AND isfinite(MAX(s.revenue))
    """, (str(parquet), year)).fetchall()
    return {inn: (revenue, expense) for inn, revenue, expense in rows}


def build(previous_zip, current_zip, registry, output):
    import duckdb

    if output.resolve() in {path.resolve() for path in (previous_zip, current_zip, registry)}:
        raise ValueError("Для истории доходов нужен отдельный файл SQLite")
    inns, local = local_incomes(registry)
    with tempfile.TemporaryDirectory() as work, closing(duckdb.connect()) as db:
        db.execute("CREATE TABLE registry AS SELECT unnest(?) AS inn", (inns,))
        previous = archive_incomes(db, previous_zip, FIRST_YEAR, Path(work))
        current = archive_incomes(db, current_zip, LAST_YEAR, Path(work))
    pairs = []
    for inn, (before, expense) in sorted(previous.items()):
        # Локальная выгрузка на 04.12.2026 собрана позднее июньского архива.
        source = "registry" if inn in local else "archive"
        now = local.get(inn) if source == "registry" else current.get(inn, (None, None))[0]
        if now is not None and now >= 0:
            pairs.append((inn, before, now, source, expense))
    if not pairs:
        raise ValueError("Не найдено ни одной сопоставимой пары отчётов по ИНН")
    overlap = set(current) & {inn for inn, amount in local.items() if amount is not None}
    matches = sum(current[inn][0] == local[inn] for inn in overlap)
    metadata = {
        "previous_year": str(FIRST_YEAR), "current_year": str(LAST_YEAR), "currency": "RUB",
        "source": "ФНС России, обработка «Если быть точным»", "source_url": SOURCE, "source_version": VERSION,
        "previous_archive_url": archive_url(FIRST_YEAR), "current_archive_url": archive_url(LAST_YEAR),
        "measure": "Годовые доходы и расходы организации по данным бухгалтерской отчётности ФНС, рубли",
        "method": "Выборка по ИНН реестра. Повторы сведены по годовым суммам. "
                  "Для текущего года приоритет имеет датированный документ в выгрузке реестра.",
        "current_registry_matches": str(matches), "current_registry_compared": str(len(overlap)),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        prepared = Path(folder) / "history.sqlite3"
        with closing(sqlite3.connect(prepared)) as target, target:
            target.executescript("""
                CREATE TABLE metadata(key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
                CREATE TABLE turnover(inn TEXT PRIMARY KEY NOT NULL, previous REAL NOT NULL CHECK(previous>=0),
                                      current REAL NOT NULL CHECK(current>=0), current_source TEXT NOT NULL,
                                      prior_expense REAL CHECK(prior_expense>=0));
            """)
            target.executemany("INSERT INTO metadata VALUES (?, ?)", sorted(metadata.items()))
            target.executemany("INSERT INTO turnover VALUES (?, ?, ?, ?, ?)", pairs)
        os.replace(prepared, output)
    print(f"Архив за {FIRST_YEAR}: {len(previous)} ИНН, за {LAST_YEAR}: {len(current)}.")
    print(f"Суммы архива и реестра за {LAST_YEAR} совпали у {matches} из {len(overlap)} сопоставленных ИНН.")
    print(f"Годовые пары: {len(pairs)}. Файл: {output}.")


def archive_url(year):
    return (f"https://storage.yandexcloud.net/tochno-st-catalog/FNS/data_sme_153_v{VERSION}/"
            f"data_sme_153_year_{year}_v{VERSION}_parquet.zip")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_zip", type=Path)
    parser.add_argument("current_zip", type=Path)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    build(args.previous_zip, args.current_zip, args.registry, args.output)

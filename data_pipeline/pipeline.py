"""Собрать проверенный срез открытых данных МСП для приложения ПСБ. Python 3.9+."""

import argparse
import codecs
import configparser
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


RELEASES = {"msp": "rsmp", "debtam": "debtam", "revexp": "revexp",
            "disqualified": "registerdisqualified", "support": "rsmppp"}
BLOCK = 1024 * 1024
VERSION = 1
UA = "PSB-MSP-ETL/1.0"


def log(message):
    print(message, flush=True)


@contextmanager
def file_lock(path):
    """Межпроцессная блокировка. ОС снимает её и при аварийном завершении."""
    with path.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError(f"Уже идёт сборка с блокировкой {path}") from exc
        yield


class ReleaseLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href") or "")


def retry(action):
    for attempt in range(3):
        try:
            return action()
        except (OSError, HTTPException) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt == 2:
                raise
            log(f"  Сбой передачи ({exc}). Повтор {attempt + 2}/3.")
            time.sleep(2 ** attempt)


def latest_release(key):
    group = "7707329152-" + RELEASES[key]
    page = f"https://www.nalog.gov.ru/opendata/{group}/"
    extension = "csv" if key == "disqualified" else "zip"

    def fetch():
        with urlopen(Request(page, headers={"User-Agent": UA}), timeout=60) as response:
            return response.read(8 * BLOCK).decode("utf-8-sig")

    links = ReleaseLinks()
    links.feed(retry(fetch))
    for href in links.links:
        url = urljoin(page, href)
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname in {"data.nalog.ru", "file.nalog.ru"}
                and re.fullmatch(rf"/opendata/{group}/data-[0-9]+-structure-[0-9]+\.{extension}", parts.path)):
            return url
    raise ValueError(f"{key}: в паспорте ФНС не найдена ссылка на текущий выпуск ({page})")


@dataclass(frozen=True)
class Source:
    name: str
    path: Path
    origin: str
    sha256: str


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(BLOCK), b""):
            h.update(chunk)
    return h.hexdigest()


def remote_source(name, url, cache, refresh=False):
    """Потоковая запись. Датированные выпуски ФНС неизменяемы по URL.

    Для изменяемых URL используем HTTP-валидаторы. Без них скачиваем заново.
    Все записи одного ключа кэша сериализованы, в том числе из разных сборок.
    """
    key = hashlib.sha256(url.encode()).hexdigest()
    metadata = cache / (key + ".json")
    frozen = (urlsplit(url).hostname in {"file.nalog.ru", "data.nalog.ru"}
              and re.search(r"/data-\d+-structure-\d+\.(zip|csv)$", url))
    with file_lock(cache / (key + ".lock")):
        saved = {}
        if metadata.is_file() and not refresh:
            try:
                saved = json.loads(metadata.read_text(encoding="utf-8"))
                if not re.fullmatch(r"[0-9a-f]{64}", saved["sha256"]):
                    raise ValueError("SHA-256")
                old = cache / saved["sha256"]
                if old.stat().st_size != saved["size"] or digest(old) != saved["sha256"]:
                    saved = {}
            except (OSError, KeyError, ValueError, TypeError):
                saved = {}
        if saved and frozen:
            return Source(name, old, url, saved["sha256"])
        headers = {"User-Agent": UA, "Accept-Encoding": "identity"}
        if saved:
            for field, header in (("etag", "If-None-Match"), ("modified", "If-Modified-Since")):
                if saved.get(field):
                    headers[header] = saved[field]

        def download():
            try:
                response = urlopen(Request(url, headers=headers), timeout=120)
            except HTTPError as exc:
                if exc.code == 304 and saved:
                    exc.close()
                    return Source(name, old, url, saved["sha256"])
                raise
            with response, tempfile.TemporaryDirectory(dir=cache) as folder:
                if response.status != 200:
                    raise OSError(f"Для полной загрузки ожидался HTTP 200, получен {response.status}")
                length = response.headers.get("Content-Length")
                h = hashlib.sha256()
                part = Path(folder) / "download"
                with part.open("wb") as target:
                    for chunk in iter(lambda: response.read(BLOCK), b""):
                        target.write(chunk)
                        h.update(chunk)
                size = part.stat().st_size
                if not size or (length is not None and size != int(length)):
                    raise OSError(f"Получено {size} байт, заголовок Content-Length: {length}")
                sha = h.hexdigest()
                dest = cache / sha
                if not dest.is_file() or not saved or saved["sha256"] != sha:
                    os.replace(part, dest)
                info = {"sha256": sha, "size": size, "etag": response.headers.get("ETag"),
                        "modified": response.headers.get("Last-Modified")}
                meta = Path(folder) / "metadata"
                meta.write_text(json.dumps(info), encoding="utf-8")
                os.replace(meta, metadata)
                return Source(name, dest, url, sha)

        return retry(download)


def resolve_source(name, value, base, cache, refresh):
    if value.lower() == "auto":
        value = latest_release(name)
    if urlsplit(value).scheme in {"http", "https"}:
        return remote_source(name, value, cache, refresh)
    path = (base / value).resolve()
    return Source(name, path, path.as_uri(), digest(path))


SCHEMA = """
CREATE TABLE companies (
    inn TEXT PRIMARY KEY, ogrn TEXT, name TEXT NOT NULL, clean_name TEXT,
    type TEXT NOT NULL CHECK(type='UL'), region TEXT, region_code TEXT, okved TEXT,
    category TEXT, category_code TEXT, worker_count INTEGER, registry_date TEXT, doc_date TEXT
) WITHOUT ROWID;
CREATE TABLE fiscal (
    inn TEXT NOT NULL, kind TEXT NOT NULL, period TEXT NOT NULL, issued TEXT NOT NULL,
    first_cents INTEGER, second_cents INTEGER, record_id TEXT,
    PRIMARY KEY (inn,kind,period)
) WITHOUT ROWID;
CREATE TRIGGER fiscal_agreement BEFORE INSERT ON fiscal WHEN EXISTS (
    SELECT 1 FROM fiscal f WHERE f.inn=NEW.inn AND f.kind=NEW.kind AND f.period=NEW.period
    AND f.issued=NEW.issued AND (f.first_cents IS NOT NEW.first_cents OR f.second_cents IS NOT NEW.second_cents)
) BEGIN SELECT RAISE(ABORT,'Противоречивые суммы ФНС за один период и дату документа'); END;
CREATE TABLE disqualification_records (
    inn TEXT, record_id TEXT, start_date TEXT, end_date TEXT, PRIMARY KEY (inn,record_id)
) WITHOUT ROWID;
CREATE TABLE grant_records (
    inn TEXT, source TEXT, record_id TEXT, event_date TEXT, PRIMARY KEY (inn,source,record_id)
) WITHOUT ROWID;
CREATE TABLE source_runs (
    source TEXT PRIMARY KEY, status TEXT NOT NULL, origin TEXT, sha256 TEXT,
    rows_read INTEGER, matched_companies INTEGER
);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE features (
    inn TEXT PRIMARY KEY, revenue_sum REAL, expense_sum REAL, has_tax_debt INTEGER, tax_debt_sum REAL,
    has_grants INTEGER, has_bortnik_grant INTEGER, has_pres_grant INTEGER,
    has_disqualification_record INTEGER, has_disqualified_director INTEGER, last_updated TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE raw_documents (
    id INTEGER PRIMARY KEY, inn TEXT NOT NULL, source_name TEXT NOT NULL, source_url TEXT NOT NULL,
    event_type TEXT NOT NULL, event_date TEXT, text TEXT NOT NULL, collected_at TEXT NOT NULL, source_record TEXT
);
CREATE VIEW final_ml_data AS
    SELECT c.inn,c.ogrn,c.name,c.type,c.region_code,c.okved,c.category_code AS category,c.worker_count,
           c.registry_date,c.doc_date,f.has_tax_debt,f.tax_debt_sum,f.has_disqualified_director,
           f.revenue_sum,f.expense_sum,f.has_bortnik_grant AS has_grants,f.has_pres_grant,
           f.has_disqualification_record
    FROM companies c JOIN features f USING (inn);
"""


def xml_documents(source):
    """Сохраняем всех детей Документа до конца записи. Проверяем число записей каждого файла."""
    with zipfile.ZipFile(source.path) as archive:
        members = [n for n in archive.namelist() if n.lower().endswith(".xml")]
        if not members:
            raise ValueError(f"{source.name}: в ZIP нет XML")
        for index, name in enumerate(members, 1):
            with archive.open(name) as handle:
                stream = ET.iterparse(handle, events=("start", "end"))
                _, root = next(stream)
                ns = root.tag.rpartition("}")[0] + "}" if "}" in root.tag else ""
                if root.tag != ns + "Файл":
                    raise ValueError(f"{source.name}/{name}: ожидался корень Файл")
                expected = root.get("КолДок")
                count = 0
                tag = ns + "Документ"
                for event, node in stream:
                    if event == "end" and node.tag == tag:
                        if ns:
                            for child in node.iter():
                                child.tag = child.tag.rpartition("}")[2]
                        count += 1
                        yield node
                        root.clear()
                if expected is not None and count != int(expected):
                    raise ValueError(f"{source.name}/{name}: прочитано {count}, заявлено {expected}")
            if index % 500 == 0:
                log(f"  {source.name}: XML {index}/{len(members)}")


@lru_cache(maxsize=32768)
def iso_date(value):
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        value = "-".join(reversed(value.split(".")))
    return date.fromisoformat(value).isoformat()


def ul_inn(value):
    return bool(value and re.fullmatch(r"[0-9]{10}", value))


def attr(node, path, name):
    child = node.find(path)
    return child.get(name) if child is not None else None


def cents(value):
    if value is None or not value.strip():
        return None
    try:
        amount = Decimal(value.replace(",", ".")) * 100
        if not amount.is_finite() or amount != amount.to_integral_value() or not 0 <= amount < 2**63:
            raise ValueError(value)
        return int(amount)
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(f"Некорректная денежная сумма: {value!r}") from exc


def batches(rows, size=500):
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def insert_selected(db, sql, rows):
    """Память и число параметров запроса ограничены даже для общероссийского среза."""
    for batch in batches(rows):
        inns = list({row[0] for row in batch})
        placeholders = ",".join("?" for _ in inns)
        selected = {row[0] for row in db.execute(
            f"SELECT inn FROM companies WHERE inn IN ({placeholders})", inns)}
        db.executemany(sql, (row for row in batch if row[0] in selected))


def read_registry(db, source, stats, prefixes, cohort):
    categories = {"1": "MICRO", "2": "SMALL", "3": "MIDDLE"}

    def rows():
        for doc in xml_documents(source):
            stats["read"] += 1
            org = doc.find("ОргВклМСП")
            if org is None:
                if doc.find("ИПВклМСП") is None:
                    raise ValueError("МСП: неизвестная структура субъекта")
                continue
            inn = org.get("ИННЮЛ")
            if not ul_inn(inn):
                raise ValueError("МСП: неверный ИНН юридического лица")
            if cohort is not None and inn not in cohort:
                continue
            code = (attr(doc, "СвОКВЭДотч/СвОКВЭДОсн", "КодОКВЭД")
                    or attr(doc, "СвОКВЭД/СвОКВЭДОсн", "КодОКВЭД"))
            if prefixes and not (code or "").startswith(prefixes):
                continue
            name = org.get("НаимОрг") or org.get("НаимОргСокр")
            if not name:
                raise ValueError("МСП: пустое название юридического лица")
            region_code = attr(doc, "СведМН", "КодРегион")
            region = attr(doc, "СведМН/Регион", "Наим")
            category = doc.get("КатСубМСП")
            workers = doc.get("ССЧР")
            for field in ("ДатаВклМСП", "ДатаСост"):
                iso_date(doc.get(field))
            yield (inn, org.get("ОГРН"), name, org.get("НаимОргСокр") or name, "UL", region or region_code,
                   region_code, code, categories.get(category), category, int(workers) if workers else None,
                   doc.get("ДатаВклМСП"), doc.get("ДатаСост"))

    for batch in batches(rows()):
        db.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
    return db.execute("SELECT COUNT(*) FROM companies").fetchone()[0]


def read_fiscal(db, source, stats):
    def rows():
        for doc in xml_documents(source):
            stats["read"] += 1
            inn = attr(doc, "СведНП", "ИННЮЛ")
            period = iso_date(doc.get("ДатаСост"))
            if not ul_inn(inn) or not period:
                raise ValueError(f"{source.name}: нужны ИННЮЛ и ДатаСост")
            if source.name == "debtam":
                items = doc.findall("СведНедоим")
                totals = [cents(item.get("ОбщСумНедоим")) for item in items]
                if not items or None in totals:
                    raise ValueError("debtam: отсутствует итог ОбщСумНедоим по налогу")
                first, second = sum(totals), None
            else:
                account = doc.find("СведДохРасх")
                if account is None:
                    raise ValueError("revexp: отсутствует СведДохРасх")
                first, second = cents(account.get("СумДоход")), cents(account.get("СумРасход"))
                if first is None and second is None:
                    raise ValueError("revexp: не распознаны поля доходов и расходов")
            yield (inn, source.name, period, iso_date(doc.get("ДатаДок")) or "", first, second, doc.get("ИдДок"))

    insert_selected(db, """
        INSERT INTO fiscal VALUES (?,?,?,?,?,?,?) ON CONFLICT(inn,kind,period) DO UPDATE SET
        issued=excluded.issued, first_cents=excluded.first_cents, second_cents=excluded.second_cents,
        record_id=excluded.record_id WHERE excluded.issued>fiscal.issued
    """, rows())
    return db.execute("SELECT COUNT(DISTINCT inn) FROM fiscal WHERE kind=?", (source.name,)).fetchone()[0]


@contextmanager
def csv_reader(source):
    """CSV, в том числе в ZIP. Названия столбцов не зависят от порядка полей."""
    from contextlib import ExitStack
    with ExitStack() as stack:
        if zipfile.is_zipfile(source.path):
            z = stack.enter_context(zipfile.ZipFile(source.path))
            files = [x for x in z.namelist() if x.lower().endswith(".csv") and not x.startswith("__MACOSX/")]
            if len(files) != 1:
                raise ValueError(f"{source.name}: ожидался один CSV в ZIP, найдено {len(files)}")
            raw = stack.enter_context(z.open(files[0]))
        else:
            raw = stack.enter_context(source.path.open("rb"))
        sample = raw.read(8192)
        raw.seek(0)
        try:
            header = sample.splitlines()[0].decode("utf-8-sig")
            encoding = "utf-8-sig"
            # Заголовок CSV может быть латинским даже при кодировке Windows-1251.
            codecs.getincrementaldecoder("utf-8-sig")().decode(sample, final=False)
        except UnicodeDecodeError:
            encoding = "cp1251"
            header = sample.splitlines()[0].decode(encoding)
        except IndexError as exc:
            raise ValueError(f"{source.name}: пустой CSV") from exc
        delimiter = max((";", ",", "\t"), key=header.count)
        text = stack.enter_context(io.TextIOWrapper(raw, encoding=encoding, newline=""))
        csv.field_size_limit(16 * BLOCK)
        reader = csv.reader(text, delimiter=delimiter, strict=True)
        names = [s.strip().lower() for s in next(reader)]
        if len(set(names)) != len(names) or not all(names):
            raise ValueError(f"{source.name}: неоднозначные заголовки CSV")
        yield names, reader


def checked_rows(reader, width, stats):
    for row in reader:
        if not any(row):
            continue
        if len(row) != width:
            raise ValueError(f"CSV: строка {reader.line_num}, ожидалось полей {width}, получено {len(row)}")
        stats["read"] += 1
        yield row


def read_disqualifications(db, source, stats):
    def rows():
        with csv_reader(source) as (names, reader):
            if names not in ([f"g{i}" for i in range(1, 15)], ["ga", "gb"] + [f"g{i}" for i in range(1, 13)]):
                raise ValueError("Реестр дисквалификаций: изменилась схема CSV ФНС")
            for row in checked_rows(reader, len(names), stats):
                inn = row[5].strip()
                if not inn or inn == "-" or re.fullmatch(r"[0-9]{12}", inn):
                    continue
                if not ul_inn(inn):
                    # В официальном поле встречаются текстовые прочерки и неполные реквизиты.
                    continue
                record = row[0].strip()
                if not record:
                    raise ValueError("Реестр дисквалификаций: нет номера записи")
                yield inn, record, iso_date(row[12].strip()), iso_date(row[13].strip())

    insert_selected(db, "INSERT OR IGNORE INTO disqualification_records VALUES (?,?,?,?)", rows())
    return db.execute("SELECT COUNT(DISTINCT inn) FROM disqualification_records").fetchone()[0]


GRANT_SQL = "INSERT OR IGNORE INTO grant_records VALUES (?,?,?,?)"
FSI_INN = "7736004350"
# Классификатор ФНС объединяет субсидии и гранты в виде 0103.
# Дополнительно требуем явное указание гранта в регламентирующем документе.
GRANT_TEXT = re.compile(r"\b(?:предоставлени[еяию]|выделени[еяию]|получени[еяию])\s+(?:денежного\s+)?грант"
                        r"|\bгрантов(?:ой|ая|ую)\s+поддержк|\bгрант\s+на\b", re.I)


def read_support(db, source, stats):
    def rows():
        for doc in xml_documents(source):
            stats["read"] += 1
            org = doc.find("СвЮЛ")
            if org is None:
                if doc.find("СвФЛ") is None:
                    raise ValueError("Реестр поддержки: неизвестная структура получателя")
                continue
            inn = org.get("ИННЮЛ")
            if not ul_inn(inn):
                raise ValueError("Реестр поддержки: неверный ИНН получателя")
            for award in doc.iterfind("СвПредПод"):
                if award.get("ИННЮЛ") != FSI_INN:
                    continue
                if not any(k.get("КодВид") == "0103" for k in award.iter("ВидПод")):
                    continue
                titles = " ".join(n.get("НаимРД", "") for n in award.iter("РегДок"))
                if not GRANT_TEXT.search(titles):
                    continue
                record = award.get("НомерПод")
                if not record:
                    raise ValueError("Реестр поддержки: отсутствует номер записи")
                yield inn, source.name, record, iso_date(award.get("ДатаПрин"))

    insert_selected(db, GRANT_SQL, rows())
    return grant_count(db, source.name)


def grant_count(db, name):
    return db.execute("SELECT COUNT(DISTINCT inn) FROM grant_records WHERE source=?", (name,)).fetchone()[0]


def read_grants(db, source, stats, winners_only):
    def rows():
        with csv_reader(source) as (names, reader):
            def column(*options):
                return next((names.index(n) for n in options if n in names), None)

            inn_col = column("inn", "инн", "org_inn", "инн организации")
            result = column("winner", "is_winner", "победитель", "статус", "status")
            identifier = column("req_num", "project_id", "номер заявки", "номер проекта")
            # Дата подачи заявки и дата начала проекта не являются датой присуждения.
            awarded = column("award_date", "дата решения", "дата присуждения")
            if inn_col is None or (result is None and not winners_only):
                raise ValueError(f"{source.name}: нужны ИНН и признак победы (либо режим списка победителей)")
            granted = {"true", "1", "да", "победитель", "победил", "поддержан", "победитель конкурса"}
            rejected = {"false", "0", "нет", "не победил", "не поддержан", "участник", "на рассмотрении", ""}
            for row in checked_rows(reader, len(names), stats):
                inn = row[inn_col].strip()
                if not inn or re.fullmatch(r"[0-9]{12}", inn):
                    continue
                if not ul_inn(inn):
                    raise ValueError(f"{source.name}: некорректный ИНН в строке {reader.line_num}")
                if result is not None:
                    decision = row[result].strip().lower()
                    if decision in rejected:
                        continue
                    if decision not in granted:
                        raise ValueError(f"{source.name}: неизвестное значение признака победы {decision!r}")
                key = row[identifier].strip() if identifier is not None else ""
                yield inn, source.name, key or f"csv:{reader.line_num}", iso_date(row[awarded]) if awarded is not None else None

    insert_selected(db, GRANT_SQL, rows())
    return grant_count(db, source.name)


def finish_tables(db, stamp):
    db.execute("""
        INSERT INTO features
        SELECT c.inn, r.first_cents/100.0, r.second_cents/100.0, d.first_cents>0, d.first_cents/100.0,
            CASE WHEN g.inn IS NOT NULL THEN 1 END, g.fsi, g.pres,
            CASE WHEN EXISTS (SELECT 1 FROM disqualification_records q WHERE q.inn=c.inn) THEN 1 END,
            NULL, ?
        FROM companies c
        LEFT JOIN fiscal r ON r.inn=c.inn AND r.kind='revexp' AND r.period=(
            SELECT MAX(period) FROM fiscal WHERE inn=c.inn AND kind='revexp')
        LEFT JOIN fiscal d ON d.inn=c.inn AND d.kind='debtam' AND d.period=(
            SELECT MAX(period) FROM fiscal WHERE inn=c.inn AND kind='debtam')
        LEFT JOIN (SELECT inn, MAX(CASE WHEN source IN ('support','bortnik') THEN 1 END) AS fsi,
                   MAX(CASE WHEN source='pres' THEN 1 END) AS pres FROM grant_records GROUP BY inn) g ON g.inn=c.inn
    """, (stamp[:10],))
    # Документы содержат суммы буквально в копейках источника. Портфель читает
    # обе метки «Доход» и «Расход» и связывает их с концом отчётного периода.
    db.execute("""
        INSERT INTO raw_documents (inn,source_name,source_url,event_type,event_date,text,collected_at,source_record)
        SELECT f.inn, f.kind, s.origin, CASE f.kind WHEN 'revexp' THEN 'revenue' ELSE 'tax_debt' END,
            strftime('%d.%m.%Y', f.period),
            CASE WHEN f.kind='debtam' THEN printf('Задолженность: %d.%02d руб.',first_cents/100,first_cents%100)
            ELSE trim(
                CASE WHEN first_cents IS NOT NULL THEN printf('Доход: %d.%02d руб. ',first_cents/100,first_cents%100) ELSE '' END ||
                CASE WHEN second_cents IS NOT NULL THEN printf('Расход: %d.%02d руб.',second_cents/100,second_cents%100) ELSE '' END)
            END, ?, f.record_id FROM fiscal f JOIN source_runs s ON s.source=f.kind
    """, (stamp,))
    db.execute("""
        INSERT INTO raw_documents (inn,source_name,source_url,event_type,event_date,text,collected_at,source_record)
        SELECT g.inn,g.source,s.origin,'grant',strftime('%d.%m.%Y',g.event_date),
            CASE WHEN g.source='pres' THEN 'Победитель конкурса Фонда президентских грантов.'
                 ELSE 'Грант Фонда содействия инновациям.' END, ?,g.record_id
        FROM grant_records g JOIN source_runs s ON s.source=g.source
    """, (stamp,))
    db.execute("""
        INSERT INTO raw_documents (inn,source_name,source_url,event_type,event_date,text,collected_at,source_record)
        SELECT d.inn,s.source,s.origin,'disqualification_record',strftime('%d.%m.%Y',d.start_date),
            'Организация указана в записи о дисквалификации на момент нарушения.', ?, d.record_id
        FROM disqualification_records d JOIN source_runs s ON s.source='disqualified'
    """, (stamp,))
    db.execute("CREATE INDEX documents_type_inn ON raw_documents(event_type,inn,event_date)")


PRES_CSV = ("https://storage.yandexcloud.net/tochno-st-catalog/PresGrantFund/"
            "data_pres_grants_114_auto/latest/data_pres_grants_114_csv.zip")


def inputs(config, base):
    entries = {}
    for key in ("msp", "debtam", "revexp", "disqualified"):
        value = config.get("FNS", key + "_url", fallback="auto").strip()
        if not value:
            raise ValueError(f"[FNS] {key}_url пуст")
        entries[key] = value
    for key, filename in (("bortnik", "bortnik_grants.csv"), ("pres", "pres_grants.csv")):
        value = config.get("grants", key, fallback="local").strip()
        if value.lower() in {"auto", "local"}:
            if (base / filename).is_file():
                entries[key] = filename
            elif value.lower() == "auto":
                if key == "bortnik":
                    entries["support"] = config.get("FNS", "support_url", fallback="auto")
                else:
                    entries[key] = PRES_CSV
        elif value.lower() not in {"", "off"}:
            entries[key] = value
    return entries


def demo_inputs(base):
    """Вымышленные документы в тех же форматах, что принимает обычный загрузчик."""
    inn, other = "9900001010", "0100001022"
    docs = {}
    docs["msp"] = "".join(
        f'<Документ ДатаВклМСП="10.02.2019" ДатаСост="10.11.2026" КатСубМСП="1">'
        f'<ОргВклМСП ИННЮЛ="{number}" НаимОрг="{name}"/><СведМН КодРегион="01"/>'
        f'<СвОКВЭД><СвОКВЭДОсн КодОКВЭД="{code}"/></СвОКВЭД></Документ>'
        for number, name, code in ((inn, "Учебная типография", "18.12"), (other, "Учебное кафе", "56.10"))
    ) + '<Документ><ИПВклМСП ИННФЛ="000000000184"/></Документ>'
    firm = f'<СведНП ИННЮЛ="{inn}"/>'
    docs["debtam"] = (f'<Документ ДатаСост="01.11.2026">{firm}<СведНедоим ОбщСумНедоим="1050.00"/>'
                      '<СведНедоим ОбщСумНедоим="2100.00"/></Документ>')
    docs["revexp"] = (f'<Документ ДатаСост="31.12.2025">{firm}'
                      '<СведДохРасх СумДоход="1200000" СумРасход="900000"/></Документ>')
    result = {}
    for key, records in docs.items():
        path = base / (key + ".zip")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(zipfile.ZipInfo("demo.xml"), ("<Файл>" + records + "</Файл>").encode())
        result[key] = path
    files = {
        "disqualified": ",".join(f"G{i}" for i in range(1, 15)) + "\n" +
            ",".join(["1", "", "", "", "", other] + [""] * 6 + ["01.01.2020", "01.01.2021"]) + "\n",
        "bortnik": f"inn;project_id\n{other};FSI-TEST\n",
        "pres": f"inn;winner;req_num\n{inn};True;FPG-TEST\n{other};False;FPG-NO\n",
    }
    for key, data in files.items():
        path = base / (key + ".csv")
        path.write_bytes(data.encode("utf-8"))
        result[key] = path
    return {key: Source(key, path, "demo://" + key, digest(path)) for key, path in result.items()}


def previous_build(output, mode):
    if not output.exists():
        return {}
    if any(Path(str(output) + ext).exists() for ext in ("-wal", "-shm", "-journal")):
        raise ValueError(f"У {output} есть активный журнал SQLite. Закройте запись в эту базу.")
    with closing(sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        if "final_ml_data" not in tables:
            raise ValueError(f"{output} уже существует и не является результатом этого загрузчика")
        state = dict(db.execute("SELECT key,value FROM metadata")) if "metadata" in tables else {}
        if mode != state.get("mode", "live"):
            raise ValueError("Для учебных и рабочих данных нужны разные выходные файлы")
        return state


def build(target, sources, stamp, mode, fingerprint, prefixes, cohort, policies):
    with closing(sqlite3.connect(target)) as db, db:
        db.executescript(SCHEMA)
        for key in ("msp", "debtam", "revexp", "disqualified", "support", "bortnik", "pres"):
            src = sources.get(key)
            if src is None:
                db.execute("INSERT INTO source_runs(source,status) VALUES (?, 'not_configured')", (key,))
                continue
            log(f"Чтение {key}")
            stats = {"read": 0}
            try:
                if key == "msp":
                    matched = read_registry(db, src, stats, prefixes, cohort)
                    if not matched:
                        raise ValueError("в выбранной области не найдено ни одного ЮЛ")
                elif key in {"revexp", "debtam"}:
                    matched = read_fiscal(db, src, stats)
                elif key == "disqualified":
                    matched = read_disqualifications(db, src, stats)
                elif key == "support":
                    matched = read_support(db, src, stats)
                else:
                    matched = read_grants(db, src, stats, policies[key])
                if not stats["read"]:
                    raise ValueError("пустая выгрузка или неизвестная структура записей")
            except (ValueError, ET.ParseError, sqlite3.Error, zipfile.BadZipFile, csv.Error) as exc:
                raise ValueError(f"{key}: {exc}") from exc
            db.execute("INSERT INTO source_runs VALUES (?,?,?,?,?,?)",
                       (key, "ok", src.origin, src.sha256, stats["read"], matched))
            log(f"  {key}: записей {stats['read']:,}, сопоставлено ИНН {matched:,}")
        finish_tables(db, stamp)
        db.executemany("INSERT INTO metadata VALUES (?,?)",
                       [("fingerprint", fingerprint), ("mode", mode), ("collected_at", stamp),
                        ("format_version", str(VERSION)), ("okved_prefixes", ",".join(prefixes))])
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite не прошла проверку целостности")
        sizes = db.execute("SELECT (SELECT count(*) FROM companies), (SELECT count(*) FROM features)").fetchone()
        if sizes[0] != sizes[1]:
            raise ValueError("Количество строк companies и features различается")


def run(args):
    requested = args.config or (Path("config.ini") if Path("config.ini").is_file()
                                else Path(__file__).with_name("config.ini"))
    config_path = requested.resolve()
    config = configparser.ConfigParser(interpolation=None)
    if config_path.is_file() or args.config or not args.demo:
        with config_path.open(encoding="utf-8-sig") as handle:
            config.read_file(handle)
    base = config_path.parent
    default_output = "MSP-demo.db" if args.demo else config.get("output", "database", fallback="MSP.db")
    output = (args.output or (base / default_output)).resolve()
    cache = (args.cache_dir or (base / config.get("output", "cache", fallback=".msp-cache"))).resolve()
    mode = "demo" if args.demo else "live"
    selection = args.okved if args.okved is not None else ("" if args.demo else config.get("scope", "okved_prefixes", fallback=""))
    prefixes = tuple(sorted({s.strip() for s in selection.split(",") if s.strip()}))
    if any(not re.fullmatch(r"[0-9]{2}(?:\.[0-9]{1,2}(?:\.[0-9]{1,2})?)?", p) for p in prefixes):
        raise ValueError("Некорректный префикс ОКВЭД в области отбора")
    cohort = None
    cohort_file = "" if args.demo else config.get("scope", "inn_file", fallback="").strip()
    if cohort_file:
        with (base / cohort_file).open(encoding="utf-8-sig") as handle:
            cohort = {line.strip() for line in handle if line.strip() and line.strip().lower() not in {"inn", "инн"}}
        if not cohort or not all(ul_inn(i) for i in cohort):
            raise ValueError("Список ИНН должен содержать 10-значные ИНН ЮЛ, по одному в строке")
    output.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with file_lock(Path(str(output) + ".build.lock")), tempfile.TemporaryDirectory(dir=output.parent) as folder:
        previous = previous_build(output, mode)
        sources = {}
        if args.demo:
            sources = demo_inputs(Path(folder))
        else:
            cache.mkdir(parents=True, exist_ok=True)
            for name, value in inputs(config, base).items():
                log(f"Проверка источника {name}")
                try:
                    sources[name] = resolve_source(name, value, base, cache, args.refresh)
                except (OSError, HTTPException, ValueError) as exc:
                    raise ValueError(f"Источник {name}: {exc}") from exc
        policies = {key: args.demo or config.getboolean("grants", key + "_winners_only",
                    fallback=key in sources and sources[key].path.name == filename)
                    for key, filename in (("bortnik", "bortnik_grants.csv"), ("pres", "pres_grants.csv"))}
        manifest = [VERSION, mode, sorted((k, s.origin, s.sha256) for k, s in sources.items()),
                    prefixes, sorted(cohort) if cohort is not None else None, policies]
        fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        if previous.get("fingerprint") == fingerprint and not args.refresh:
            with closing(sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA quick_check").fetchall() == [("ok",)]:
                    log(f"Срез актуален: {output}")
                    return
        target = Path(folder) / "prepared.sqlite3"
        build(target, sources, stamp, mode, fingerprint, prefixes, cohort, policies)
        os.replace(target, output)
        log(f"Опубликован {'учебный' if args.demo else 'рабочий'} срез: {output}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Путь к config.ini")
    parser.add_argument("--output", type=Path, help="Выходной SQLite")
    parser.add_argument("--cache-dir", type=Path, help="Каталог кэша HTTP")
    parser.add_argument("--okved", help="Основные ОКВЭД через запятую, включая подклассы")
    parser.add_argument("--refresh", action="store_true", help="Повторно получить источники и пересобрать срез")
    parser.add_argument("--demo", action="store_true", help="Автономный пример на вымышленных данных без интернета")
    args = parser.parse_args(argv)
    try:
        run(args)
    except (OSError, HTTPException, ValueError, sqlite3.Error, zipfile.BadZipFile, ET.ParseError,
            csv.Error, configparser.Error, OverflowError) as exc:
        print(f"Ошибка сборки. Новый срез не опубликован. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

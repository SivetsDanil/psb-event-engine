"""Catalogue of polling URLs. Spreadsheet examples are not collecting endpoints."""

import json
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import urlsplit


DEFAULT_SOURCES = Path(__file__).resolve().parents[1] / "data" / "news_sources.json"
_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _rels(book, path):
    return {entry.get("Id"): entry.get("Target") for entry in ET.fromstring(book.read(path))}


def _sheet_rows(path):
    with zipfile.ZipFile(path) as book:
        workbook = ET.fromstring(book.read("xl/workbook.xml"))
        sheet = next((s for s in workbook.iter(_SHEET + "sheet")
                      if s.get("name") == "Новостные источники"), None)
        if sheet is None:
            raise ValueError("Нет листа «Новостные источники»")
        target = _rels(book, "xl/_rels/workbook.xml.rels")[sheet.get(_REL)]
        part = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
        root = ET.fromstring(book.read(part))
        link_file = posixpath.join(posixpath.dirname(part), "_rels",
                                  posixpath.basename(part) + ".rels")
        relations = _rels(book, link_file) if link_file in book.namelist() else {}
        links = {a.get("ref"): relations.get(a.get(_REL))
                 for a in root.iter(_SHEET + "hyperlink")}
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = ["".join(node.itertext()) for node in
                       ET.fromstring(book.read("xl/sharedStrings.xml"))]
        for row in root.iter(_SHEET + "row"):
            values = {}
            for cell in row.findall(_SHEET + "c"):
                ref = cell.get("r")
                value = cell.findtext(_SHEET + "v", "")
                if cell.get("t") == "s":
                    value = strings[int(value)]
                if cell.get("t") == "inlineStr":
                    inline = cell.find(_SHEET + "is")
                    value = "" if inline is None else "".join(inline.itertext())
                values[re.sub(r"\d+$", "", ref)] = (value.strip(), links.get(ref))
            yield values


def _xlsx(path):
    columns = None
    for row in _sheet_rows(path):
        labels = {v[0]: k for k, v in row.items()}
        if columns is None:
            if "Доверие" in labels and "Новостной источник" in labels:
                columns = (labels["Доверие"], labels["Новостной источник"])
            continue
        trust = row.get(columns[0], ("", None))[0]
        name, url = row.get(columns[1], ("", None))
        if not trust and not name:
            continue
        grade = re.split(r"[\s·.:-]+", trust.strip().upper())[0]
        rank = {"A": 1, "B": 2, "C": 3}.get(grade)
        if rank is None and grade.isdecimal():
            rank = int(grade)
        yield {"name": name, "url": url or name, "rank": rank}
    if columns is None:
        raise ValueError("Не найдены столбцы «Доверие» и «Новостной источник»")


def validate_sources(rows):
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValueError("Каталог источников должен быть непустым списком")
    urls, sources = set(), []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Каждый источник должен содержать name, url, rank")
        name, url, rank = (row.get(k) for k in ("name", "url", "rank"))
        if not isinstance(name, str) or not name.strip():
            raise ValueError("У источника отсутствует название")
        if type(rank) is not int or rank < 1:
            raise ValueError(f"{name}: ранг должен быть целым положительным числом")
        parsed = urlsplit(url) if isinstance(url, str) else None
        if not parsed or not parsed.hostname or parsed.scheme not in ("https", "http") or parsed.username:
            raise ValueError(f"{name}: нужен абсолютный http(s) URL источника")
        if url in urls:
            raise ValueError(f"Повторный URL источника: {url}")
        urls.add(url)
        sources.append({"name": name.strip(), "url": url, "rank": rank})
    return sorted(sources, key=lambda source: source["rank"])


def load_sources(path=DEFAULT_SOURCES):
    """Read either the runtime JSON catalogue or the supplied workbook format."""
    path = Path(path)
    if path.suffix.lower() == ".xlsx":
        return validate_sources(list(_xlsx(path)))
    return validate_sources(json.loads(path.read_text(encoding="utf-8-sig")))

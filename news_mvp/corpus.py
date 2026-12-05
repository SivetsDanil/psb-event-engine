"""Однократный сбор новостей из JSONL и выбранных лент RSS/Atom в SQLite."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


_FEED_LIMIT = 12 * 1024 * 1024
_BREAKS = {"p", "div", "br", "li", "h1", "h2", "h3", "tr", "blockquote"}
_HIDDEN = {"script", "style", "footer", "nav", "aside", "noscript"}


def _words(pattern):
    return re.compile(r"(?<!\w)(?:" + pattern + r")(?!\w)")


_SECTOR = _words(
    r"дрон\w*|агродрон\w*|беспилот\w*|бпла|бас|бвс|квадрокоптер\w*|мультикоптер\w*|"
    r"аэро(?:фото)?съем\w*|ортофото\w*|фотограмметр\w*|топограф\w*|геодез\w*|"
    r"картограф\w*|агромониторинг\w*|цифров\w* план\w* местност\w*|авиацион\w* работ\w*|"
    r"внешн\w* пилот\w*|лесн\w* инвентаризаци\w*|кадастров\w* съем\w*"
)
_EVENT = _words(
    r"поставк\w*|поставил\w*|поставит\w*|поставля\w*|поставщик\w*|отгруз\w*|заказ\w*|"
    r"закуп\w*|тендер\w*|аукцион\w*|конкурс\w*|контракт\w*|договор\w*|расторг\w*|"
    r"дефицит\w*|спрос\w*|просто[йяеи]\w*|производств\w*|субсиди\w*|компенсаци\w*|"
    r"разрешени\w*|сертификац\w*|аккредитац\w*|грант\w*|налог\w*|огранич\w*|запрет\w*|"
    r"отмен\w*|приостанов\w*|расход\w*|выручк\w*|убыт\w*|подорож\w*|взыск\w*|обанкрот\w*|"
    r"долг\w*|платеж\w*|выплат\w*|обучени\w*|обслуживани\w*|инвестици\w*"
)
_MEASURE = _words(
    r"налог\w*|ндс|усн|льгот\w*|отсроч\w*|субсиди\w*|грант\w*|компенсаци\w*|"
    r"пошлин\w*|тариф\w*|страхов\w* взнос\w*|возмещени\w*|ставк\w* сбор\w*|"
    r"поручительств\w*|запрет\w*|ограничени\w*|обязательн\w* сбор\w*"
)
_AUDIENCE = _words(
    r"мсп|предпринимател\w*|предприяти\w*|производител\w*|перевозчик\w*|плательщик\w*|"
    r"резидент\w*|организаци\w*|компани\w*|бизнес\w*|эксплуатант\w*|микропредприяти\w*"
)


class _VisibleHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in _HIDDEN:
            self.hidden += 1
        if tag in _BREAKS and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        if tag in _BREAKS and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _clean(value):
    if not isinstance(value, str):
        raise ValueError("Заголовок и текст новости должны быть строками")
    if re.search(r"</?[a-zA-Z][^>]*>", value):
        parser = _VisibleHTML()
        parser.feed(value)
        parser.close()
        value = "".join(parser.parts)
    else:
        value = unescape(value)
    lines = (" ".join(line.split()) for line in value.splitlines())
    return "\n".join(line for line in lines if line)


def _normalized(text):
    return " ".join(text.lower().replace("ё", "е").split())


def _matches(title, text, registry, extras):
    full_text = title + "\n" + text
    if registry is not None and registry.mentions(full_text):
        return True
    head = _normalized(title)
    for paragraph in text.splitlines():
        fragment = head + " " + _normalized(paragraph)
        if extras and extras.search(fragment):
            return True
        if _SECTOR.search(fragment) and _EVENT.search(fragment):
            return True
        if _MEASURE.search(fragment) and _AUDIENCE.search(fragment):
            return True
    return False


def _web_url(value):
    if not isinstance(value, str):
        raise ValueError("Отсутствует URL источника")
    value = value.strip()
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError("Нужен абсолютный URL http(s): " + value)
    return value


def _day(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Отсутствует дата публикации")
    value = value.strip()
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError) as error:
            raise ValueError("Непонятная дата публикации: " + value) from error
    return date.date().isoformat()


def _article(row):
    if not isinstance(row, dict):
        raise ValueError("Строка новости должна быть JSON-объектом")
    title = _clean(row.get("title"))
    text = _clean(row.get("text"))
    if not title or not text:
        raise ValueError("Нужны непустые title и text")
    url = _web_url(row.get("url"))
    day = _day(row.get("published_at"))
    source = row.get("source") or urlsplit(url).netloc
    if not isinstance(source, str):
        raise ValueError("source должен быть строкой")
    # Идентичные перепечатки в день публикации используют одну запись.
    # Изменившееся сообщение даже по старому URL остаётся в срезе отдельно.
    content = json.dumps([day, title, text], ensure_ascii=False).encode("utf-8")
    key = hashlib.sha256(content).hexdigest()
    return (key, title, text, url, day, source.strip() or urlsplit(url).netloc)


def _from_jsonl(path):
    with Path(path).open(encoding="utf-8-sig") as file:
        for line_num, line in enumerate(file, 1):
            if line.strip():
                try:
                    yield _article(json.loads(line))
                except ValueError as error:
                    raise ValueError(f"{path}, строка {line_num}: {error}") from error


def _local(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def _children(node, name):
    return [child for child in node if _local(child) == name]


def _element_text(node):
    if len(node):
        return " ".join(node.itertext()).strip()
    return (node.text or "").strip()


def _first(node, *names):
    for name in names:
        for child in _children(node, name):
            value = _element_text(child)
            if value:
                return value
    return ""


def _feed_rows(url, stats):
    request = Request(_web_url(url), headers={"User-Agent": "PSB-news-MVP/1.0"})
    with urlopen(request, timeout=30) as response:
        data = response.read(_FEED_LIMIT + 1)
        base = response.geturl()
    if len(data) > _FEED_LIMIT:
        raise ValueError(f"Лента превышает {_FEED_LIMIT} байт; используйте JSONL: {url}")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"Некорректный XML ленты {url}: {error}") from error
    kind = _local(root)
    if kind == "feed":
        channel, entries = root, _children(root, "entry")
    elif kind == "rss" and _children(root, "channel"):
        channel = _children(root, "channel")[0]
        entries = _children(channel, "item")
    elif kind == "rdf" and _children(root, "channel"):
        channel, entries = _children(root, "channel")[0], _children(root, "item")
    else:
        raise ValueError(f"Ожидалась лента RSS/Atom: {url}")
    if any(link.get("rel") == "next" for link in _children(channel, "link")):
        stats["feeds_with_next"] += 1
    for number, entry in enumerate(entries, 1):
        full = _first(entry, "encoded", "content")
        summary = _first(entry, "summary", "description")
        if not full and summary:
            stats["feed_summaries"] += 1
        link = _first(entry, "link")
        if not link:
            link = next((item.get("href") for item in _children(entry, "link")
                         if item.get("rel", "alternate") == "alternate" and item.get("href")), "")
        try:
            yield _article({"title": _first(entry, "title"), "text": full or summary,
                            "url": urljoin(base, link) if link else "",
                            "published_at": _first(entry, "published", "pubdate", "date"),
                            "source": _first(channel, "title")})
        except ValueError as error:
            raise ValueError(f"{url}, запись {number}: {error}") from error


def _read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _saved_stats(path):
    with closing(_read_only(path)) as db:
        row = db.execute("SELECT stats FROM snapshot_meta WHERE version=1").fetchone()
        if row is None:
            raise ValueError(f"Неизвестный формат снимка: {path}")
        return {**json.loads(row[0]), "reused": True}


def iter_articles(snapshot_path):
    """Читать строки неизменяемого снимка без сети, по дате и идентификатору."""
    with closing(_read_only(snapshot_path)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute("SELECT * FROM articles ORDER BY published_at, id"):
            yield dict(row)


def collect_snapshot(output_path, *, jsonl_paths=(), feed_urls=(), registry=None,
                     extra_keywords=(), keep_all=False):
    """Создать снимок однажды. Повторный запуск возвращает исходную статистику.

    JSONL: по одному объекту {title,text,url,published_at,source?} в строке.
    Ленты читаются только по переданным URL, без обхода сайтов и архива.
    Для текста полного выпуска используйте JSONL; лента может содержать анонсы.
    filter: точное упоминание компании, отрасль + событие, мера + адресат либо
    заданное пользователем ключевое выражение. keep_all принимает готовый отбор.
    Ошибка любой записи или источника прерывает подготовку снимка.
    """
    path = Path(output_path)
    if path.exists():
        return _saved_stats(path)
    jsonl_paths = (jsonl_paths,) if isinstance(jsonl_paths, (str, Path)) else tuple(jsonl_paths)
    feed_urls = (feed_urls,) if isinstance(feed_urls, str) else tuple(feed_urls)
    extra_keywords = (extra_keywords,) if isinstance(extra_keywords, str) else extra_keywords
    if not jsonl_paths and not feed_urls:
        raise ValueError("Для нового снимка укажите JSONL или URL ленты")
    path.parent.mkdir(parents=True, exist_ok=True)
    values = [re.escape(_normalized(word)) for word in extra_keywords if word.strip()]
    extras = _words("|".join(values)) if values else None
    stats = dict(articles=0, seen=0, filtered=0, duplicates=0, feed_summaries=0,
                 feeds_with_next=0)
    streams = [_from_jsonl(item) for item in jsonl_paths]
    streams.extend(_feed_rows(item, stats) for item in feed_urls)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
    try:
        with closing(sqlite3.connect(temp)) as db, db:
            db.execute("""CREATE TABLE articles (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, text TEXT NOT NULL,
                url TEXT NOT NULL, published_at TEXT NOT NULL, source TEXT NOT NULL)""")
            db.execute("CREATE TABLE snapshot_meta(version INTEGER PRIMARY KEY, stats TEXT NOT NULL)")
            for stream in streams:
                for article in stream:
                    stats["seen"] += 1
                    if not keep_all and not _matches(article[1], article[2], registry, extras):
                        stats["filtered"] += 1
                        continue
                    added = db.execute("INSERT OR IGNORE INTO articles VALUES (?,?,?,?,?,?)",
                                       article).rowcount
                    stats["articles"] += added
                    stats["duplicates"] += 1 - added
            db.execute("INSERT INTO snapshot_meta VALUES(1,?)", (json.dumps(stats),))
        # Публикация готового файла без перезаписи параллельно созданного снимка.
        try:
            os.link(temp, path)
        except FileExistsError:
            return _saved_stats(path)
        return {**stats, "reused": False}
    finally:
        temp.unlink(missing_ok=True)

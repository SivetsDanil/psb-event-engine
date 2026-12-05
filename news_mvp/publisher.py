"""Public publisher listings and articles. Only follow links belonging to the configured site."""

import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .corpus import _children, _clean, _day, _first, _local


_PATTERNS = {
    "favt.gov.ru": r"^/novosti-sertifikacii-avia-tehniky/\?(?:[^#]*&)?id=\d+(?:&|$)",
    "interfax.ru": r"^/business/\d+/?$",
    "kommersant.ru": r"^/doc/\d+/?$",
    "rbc.ru": r"^/(?:[^/?]+/)+\d{2}/\d{2}/\d{4}/[0-9a-f]{24}/?$",
    "finam.ru": r"^/publications/item/[^/]+/?$",
    "ysia.ru": r"^/[\w]+(?:-[\w]+){2,}/?$",
    "cnews.ru": r"^/news/(?:line|top)/\d{4}-\d{2}-\d{2}_.+",
    "gtrksakha.ru": r"^/news/\d{4}/\d{2}/\d{2}/[^/]+/?$",
    "news.sarbc.ru": r"^/main/\d{4}/\d{2}/\d{2}/\d+\.html$",
    "aviaport.ru": r"^/news/[^/]*-[^/]+/?$",
}
_VOID = {"meta", "link", "input", "img", "br", "hr", "source", "area", "wbr", "base",
         "embed", "param", "track", "col"}
_SKIP = {"script", "style", "nav", "footer", "aside", "noscript", "form"}
_BODY_CLASSES = {"article_text_wrapper", "news__detail", "entry-content", "article__text",
                 "article-body", "article-text", "article-content", "news-detail-text"}
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


def canonical_url(value):
    p = urlsplit(value)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise ValueError("Недопустимый URL публикации")
    hostname = p.hostname.lower()
    if ":" in hostname:
        hostname = "[" + hostname + "]"
    port = p.port
    if port and (p.scheme, port) not in {("http", 80), ("https", 443)}:
        hostname += ":" + str(port)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in ("from", "fbclid", "yclid")]
    return urlunsplit((p.scheme, hostname, p.path or "/", urlencode(query), ""))


def _site(url):
    return urlsplit(url).hostname.lower().removeprefix("www.")


def is_section_link(url):
    return _site(url) == "aviaport.ru" and urlsplit(url).path.rstrip("/") == "/news/press-releases"


def owned_url(value, source_url):
    full = canonical_url(urljoin(source_url, value))
    host, site = _site(full), _site(source_url)
    # The RBC directory links to regional editions under the same publisher.
    if host == site or (site == "rbc.ru" and host.endswith(".rbc.ru")):
        return full
    return None


class PublisherHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.links = []
        self.meta = {}
        self.dates = []
        self.script = []
        self.structured = []
        self.sections = {}
        self.active = {}
        self.used = set()
        self.paragraphs = []
        self.paragraph_depth = 0
        self.excluded_depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        hidden = any(t in _SKIP for t in self.stack)
        if tag == "meta" and a.get("content"):
            for key in ("name", "property", "itemprop"):
                if a.get(key):
                    self.meta.setdefault(a[key].lower(), a["content"].strip())
        if not hidden and tag == "a" and a.get("href") and "header" not in self.stack:
            self.links.append((a["href"], "article" in self.stack))
        if not hidden and tag == "time" and a.get("datetime"):
            self.dates.append(a["datetime"])
        if tag == "br" or tag in ("p", "div", "li"):
            self._append("\n")
        if tag in _VOID:
            return
        self.stack.append(tag)
        if tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self.script = [len(self.stack), []]
        if hidden:
            return
        if not self.excluded_depth and cls.intersection(
                {"news__detail__top", "news__detail__share", "inner__comment", "related_plot__block"}):
            self.excluded_depth = len(self.stack)
        if tag == "p" and "article" in self.active and (not cls or "paragraph" in cls):
            self.paragraphs.append([])
            self.paragraph_depth = len(self.stack)
        if tag == "h1":
            self._start("title")
        if tag == "article":
            self._start("article")
        if cls.intersection(_BODY_CLASSES) or a.get("itemprop", "").lower() == "articlebody":
            self._start("body")
        if tag == "time" or "news__detail__top__data__share" in cls:
            self._start("date")

    def _start(self, role):
        if role not in self.used:
            self.active[role] = len(self.stack)
            self.sections[role] = []
            self.used.add(role)

    def _append(self, text):
        for role in self.active:
            if role != "body" or not self.excluded_depth:
                self.sections[role].append(text)

    def handle_data(self, data):
        if self.script:
            self.script[1].append(data)
        if any(t in _SKIP for t in self.stack):
            return
        self._append(data)
        if self.paragraph_depth:
            self.paragraphs[-1].append(data)

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        depth = len(self.stack) - self.stack[::-1].index(tag)
        if depth <= self.paragraph_depth:
            self.paragraph_depth = 0
        if depth <= self.excluded_depth:
            self.excluded_depth = 0
        if self.script and depth <= self.script[0]:
            try:
                self.structured.extend(_news_json(json.loads("".join(self.script[1]))))
            except (ValueError, RecursionError):
                pass
            self.script = []
        self.active = {k: v for k, v in self.active.items() if v < depth}
        del self.stack[depth-1:]

    def content(self, role):
        return _clean("".join(self.sections.get(role, [])))


def _news_json(value):
    if isinstance(value, list):
        for item in value:
            yield from _news_json(item)
    elif isinstance(value, dict):
        types = value.get("@type", [])
        types = types if isinstance(types, list) else [types]
        if any(str(t).lower().endswith("article") for t in types):
            yield value
        yield from _news_json(value.get("@graph", []))


def _decode(data, charset):
    if not charset:
        match = re.search(rb"""charset\s*=\s*["']?([\w-]+)""", data[:4096], re.I)
        charset = match[1].decode("ascii") if match else "utf-8-sig"
    return data.decode(charset, errors="replace")


def _rss_entries(root, source_url):
    name = _local(root)
    if name == "feed":
        items = _children(root, "entry")
    elif name == "rss" and _children(root, "channel"):
        items = _children(_children(root, "channel")[0], "item")
    elif name == "rdf":
        items = _children(root, "item")
    else:
        raise ValueError("Ожидалась лента RSS/Atom")
    for item in items:
        href = _first(item, "link") or next((l.get("href") for l in _children(item, "link")
                      if l.get("rel", "alternate") == "alternate" and l.get("href")), "")
        if href:
            url = owned_url(href, source_url)
            if url and not is_section_link(url):
                yield {"url": url, "title": _first(item, "title"),
                       "text": _first(item, "encoded", "content"),
                       "published_at": _first(item, "published", "pubdate", "date")}


def discover(data, charset, source_url):
    if re.match(rb"\s*(?:<\?xml\s|<(?:feed|rss|rdf:RDF)\b)", data.lstrip(b"\xef\xbb\xbf"), re.I):
        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise ValueError("Повреждён XML источника") from exc
        return list(_rss_entries(root, source_url))
    page = PublisherHTML()
    page.feed(_decode(data, charset))
    site = _site(source_url)
    pattern = _PATTERNS.get(site)
    links = {}
    for href, in_article in page.links:
        try:
            url = owned_url(href, source_url)
            if not url or url == canonical_url(source_url) or is_section_link(url):
                continue
            parsed = urlsplit(url)
            path = parsed.path + ("?" + parsed.query if site == "favt.gov.ru" else "")
            is_article = bool(re.search(pattern, path)) if pattern else in_article
            if is_article:
                links[url] = {"url": url}
        except ValueError:
            continue
    if not links:
        raise ValueError("На странице нет распознанных ссылок на публикации; проверьте доступ и разметку")
    return list(links.values())


def _publication_day(candidates, url):
    path = urlsplit(url).path
    url_day = re.search(r"/(20\d\d)[/-](\d\d)[/-](\d\d)(?=[/_-])", path)
    for value in [*candidates, "-".join(url_day.groups()) if url_day else ""]:
        if not isinstance(value, str) or not value:
            continue
        try:
            return _day(value)
        except ValueError:
            match = re.search(r"\b(\d{1,2})\s+([а-я]+)\s+(20\d{2})\b", value.lower())
            if match and match[2] in _MONTHS:
                return _day(f"{match[3]}-{_MONTHS.index(match[2])+1:02d}-{int(match[1]):02d}")
    raise ValueError("В публикации не найдена дата выпуска")


def article_from_page(data, charset, url, hints):
    page = PublisherHTML()
    page.feed(_decode(data, charset))
    doc = page.structured[0] if page.structured else {}
    title = page.content("title") or doc.get("headline") or page.meta.get("og:title") or hints.get("title")
    paragraphs = "\n".join("".join(parts) for parts in page.paragraphs)
    body = doc.get("articleBody") or page.content("body") or _clean(paragraphs) or page.content("article")
    if not isinstance(body, str) or not body.strip() or body.strip() == title:
        raise ValueError("В публикации не удалось выделить основной текст")
    date = _publication_day([doc.get("datePublished"), page.meta.get("article:published_time"),
                             page.meta.get("datepublished"), hints.get("published_at"),
                             page.content("date"), *page.dates[:1]], url)
    return {"title": title, "text": body, "published_at": date, "url": url}

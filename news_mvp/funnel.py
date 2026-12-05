"""Read-only registry snapshot and evidence-bound candidate selection for the news MVP."""

import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path


# Union of the company-level fields in companies, features, worker_history and ml_dataset.
REGISTRY_FIELDS = {
    **dict.fromkeys(("inn", "ogrn", "name", "region", "okved", "category", "registry_date",
                     "type", "clean_name", "last_updated", "status"), "string"),
    **dict.fromkeys(("worker_count", "has_tax_debt", "has_disqualified_director",
                     "has_state_support", "has_enforcements", "tender_wins_count",
                     "vacancy_growth", "vacancy_count", "has_vacancies", "has_grants",
                     "worker_trend", "has_pres_grant", "worker_count_old", "worker_count_new",
                     "worker_diff", "company_age", "is_unprofitable"), "integer"),
    **dict.fromkeys(("revenue", "tax_debt_sum", "revenue_sum", "expense_sum"), "number"),
}

_WORD = re.compile(r"[а-яa-z0-9]+")
_ID = re.compile(r"(?<!\w)(?:\d{10}|\d{12}|\d{13}|\d{15})(?!\w)")
_OKVED = re.compile(r"\d{2}(?:\.\d{1,2}){0,2}")
_FORMS = {
    "общество с ограниченной ответственностью": "ооо",
    "непубличное акционерное общество": "ао",
    "открытое акционерное общество": "оао",
    "публичное акционерное общество": "пао",
    "закрытое акционерное общество": "зао",
    "акционерное общество": "ао",
    "индивидуальный предприниматель": "ип",
}
_GENERIC = {"центр", "школа", "вектор", "энергия", "система", "поставка", "налог",
            "дрон", "сервис", "союз", "развитие", "успех", "проект", "партнер", "компания"}

# Two-digit FNS subject codes (order ЕД-7-14/617@, appendix 1); distinct from vehicle codes.
_REGION_CODES = {
    "01":"Адыгея", "02":"Башкортостан", "03":"Бурятия", "04":"Алтай", "05":"Дагестан",
    "06":"Ингушетия", "07":"Кабардино-Балкарская", "08":"Калмыкия", "09":"Карачаево-Черкесская",
    "10":"Карелия", "11":"Коми", "12":"Марий Эл", "13":"Мордовия", "14":"Саха (Якутия)",
    "15":"Северная Осетия - Алания", "16":"Татарстан", "17":"Тыва", "18":"Удмуртская",
    "19":"Хакасия", "20":"Чеченская", "21":"Чувашская", "22":"Алтайский", "23":"Краснодарский",
    "24":"Красноярский", "25":"Приморский", "26":"Ставропольский", "27":"Хабаровский",
    "28":"Амурская", "29":"Архангельская", "30":"Астраханская", "31":"Белгородская",
    "32":"Брянская", "33":"Владимирская", "34":"Волгоградская", "35":"Вологодская",
    "36":"Воронежская", "37":"Ивановская", "38":"Иркутская", "39":"Калининградская",
    "40":"Калужская", "41":"Камчатский", "42":"Кемеровская", "43":"Кировская",
    "44":"Костромская", "45":"Курганская", "46":"Курская", "47":"Ленинградская",
    "48":"Липецкая", "49":"Магаданская", "50":"Московская", "51":"Мурманская",
    "52":"Нижегородская", "53":"Новгородская", "54":"Новосибирская", "55":"Омская",
    "56":"Оренбургская", "57":"Орловская", "58":"Пензенская", "59":"Пермский",
    "60":"Псковская", "61":"Ростовская", "62":"Рязанская", "63":"Самарская",
    "64":"Саратовская", "65":"Сахалинская", "66":"Свердловская", "67":"Смоленская",
    "68":"Тамбовская", "69":"Тверская", "70":"Томская", "71":"Тульская", "72":"Тюменская",
    "73":"Ульяновская", "74":"Челябинская", "75":"Забайкальский", "76":"Ярославская",
    "77":"Москва", "78":"Санкт-Петербург", "79":"Еврейская", "83":"Ненецкий",
    "86":"Ханты-Мансийский", "87":"Чукотский", "89":"Ямало-Ненецкий", "90":"Запорожская",
    "91":"Крым", "92":"Севастополь", "93":"Донецкая Народная", "94":"Луганская Народная",
    "95":"Херсонская",
}
_REGION_ALIAS = {
    "подмосковье":"московская", "подмосковья":"московская", "подмосковью":"московская",
    "кузбасс":"кемеровская", "кемеровская кузбасс":"кемеровская",
    "саха якутия":"якутия", "саха":"якутия", "рс я":"якутия",
    "хмао":"ханты мансийский", "хмао югра":"ханты мансийский",
    "ханты мансийский югра":"ханты мансийский", "югра":"ханты мансийский",
    "янао":"ямало ненецкий", "спб":"санкт петербург", "башкирия":"башкортостан",
    "удмуртия":"удмуртская", "чувашия":"чувашская", "татария":"татарстан",
}
_GEO_NOISE = re.compile(r"\b(?:г|город|обл|область|области|республика|республики|"
                        r"республике|автономный|округ|край|края)\b")


def _words(text):
    return " ".join(_WORD.findall((text or "").casefold().replace("ё", "е")))


def _name(value):
    name = _words(value)
    for long, short in _FORMS.items():
        name = re.sub(r"\b" + long + r"\b", short, name)
    return name


def _in_words(phrase, text):
    return bool(phrase) and " " + phrase + " " in " " + text + " "


@lru_cache(maxsize=512)
def _region(value):
    name = _words(_REGION_CODES.get(value, value))
    name = " ".join(_GEO_NOISE.sub(" ", name).split())
    return _REGION_ALIAS.get(name, name)


def _geo_word(word):
    if word in ("москве", "москвы", "москву", "москвой"):
        return "москва"
    return re.sub(r"(ск|цк)(?:ая|ий|ой|ом|ого|ому|им|ую|ою)$", r"\1", word)


def _region_in(value, quote):
    region = _region(value)
    normalized = _words(quote)
    tokens = " ".join(_geo_word(word) for word in normalized.split())
    spellings = [region] + [alias for alias, full in _REGION_ALIAS.items() if full == region]
    for spelling in spellings:
        key = " ".join(_geo_word(word) for word in spelling.split())
        if _in_words(key, tokens):
            return True
        # Noun declension (Татарстане, Якутии, Санкт-Петербурге).
        if key and re.search(r"\b" + re.escape(key.rstrip("аяиь")) + r"(?:а|у|е|и|ии|ия|ом)\b", tokens):
            return True
    code = next((code for code, full in _REGION_CODES.items() if _region(full) == region), None)
    return bool(code and re.search(r"\bкод\w*\s+(?:субъект\w*|регион\w*)\s+" + code + r"\b", normalized))


_CATEGORIES = {
    "SMALL": r"мал(?:ое|ые|ых|ым|ому|ого|ыми)\s+предприяти\w*",
    "MICRO": r"микро\s?предприяти\w*",
    "MIDDLE": r"средн(?:ее|ие|их|им|ему|его|ими)\s+предприяти\w*",
}
_TYPES = {"IP": r"(?:ип|индивидуальн\w*\s+предпринимател\w*)",
          "UL": r"(?:юл|юридическ\w*\s+лиц\w*)"}
_FILTER_KEYS = {"region", "category", "type", "okved"}


def _code(value, patterns):
    value = _words(value)
    if patterns is _CATEGORIES:
        value = {"малое": "small", "среднее": "middle", "микро": "micro"}.get(value, value)
    for code, expression in patterns.items():
        if value == code.lower() or re.fullmatch(expression, value):
            return code
    return None


def _filters(filters, quote, *, direct=False):
    """Validate normalized values against the actual scope/party quotation."""
    normalized = _words(quote)
    result = {}
    for key, value in filters.items():
        if value is None:
            continue
        if key not in _FILTER_KEYS or not isinstance(value, str) or not value.strip():
            return None
        if key == "region":
            if not _region_in(value, quote):
                return None
            result[key] = _region(value)
        elif key == "okved":
            if not _OKVED.fullmatch(value) or not re.search(r"(?<![\d.])" + re.escape(value) + r"(?![\d.]?\d)", quote):
                return None
            if len(value) == 2 and "оквэд" not in normalized:
                return None
            result[key] = value
        else:
            patterns = _CATEGORIES if key == "category" else _TYPES
            code = _code(value, patterns)
            if direct and key == "type" and (code == "UL" or _words(value) in (set(_FORMS.values()) - {"ип"})):
                if set(_name(quote).split()) & (set(_FORMS.values()) - {"ип"}):
                    result[key] = "UL"
                    continue
            if not code or not re.search(r"\b(?:" + patterns[code] + "|" + code.lower() + r")\b", normalized):
                return None
            result[key] = code
    return result


def _okved_ancestors(code):
    if not code or not _OKVED.fullmatch(code):
        return ()
    return tuple(code[:end] for end in range(2, len(code) + 1) if code[end - 1].isdigit())


def _matches(profile, filters):
    for key, expected in filters.items():
        value = profile[key]
        if key == "okved":
            if expected not in _okved_ancestors(value):
                return False
        elif key == "region":
            if _region(value) != expected:
                return False
        elif value != expected:
            return False
    return True


def _consistent_metadata(fields, profile):
    """Uncited model metadata can veto an independent identity, never establish one."""
    for key in _FILTER_KEYS:
        value = fields.get(key)
        if value is None:
            continue
        if key == "region":
            value = _region(value)
        elif key in ("category", "type"):
            value = _code(value, _CATEGORIES if key == "category" else _TYPES)
        if not value or not _matches(profile, {key: value}):
            return False
    return True


def _generic_sme(text):
    return re.sub(r"\bмал\w* и средн\w* (?:предпринима\w*|предприяти\w*)\b", "мсп", text)


def all_smes_quote(quote):
    """Does the citation itself claim universal coverage rather than a subset?"""
    text = _generic_sme(_words(quote))
    universal = re.search(r"\b(?:все|всем|всех|каждому|каждое)\s+"
                          r"(?:российск\w*\s+)?(?:(?:субъект\w*|предприяти\w*)\s+)?мсп\b", text)
    # A universal qualifier in a local or foreign announcement does not cover
    # the whole Russian registry. Require country-wide evidence in the quotation.
    russian_scope = re.search(r"\b(?:рф|росси[ияю]|российской федерации|российск\w* (?:субъект\w* )?мсп)\b", text)
    if not universal or not russian_scope:
        return False
    tail = text[universal.end():].strip()
    tail = re.sub(r"^(?:(?:в|по всей|на территории) )?(?:россии|рф|российской федерации|стране)\b",
                  "", tail).strip()
    # "С 2027 года" qualifies the effective date, unlike "с задолженностью".
    tail = re.sub(r"^(?:с|в)\s+(?:\d{4}\s+(?:года|году)|\d{1,2}\s+"
                  r"(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
                  r"(?:\s+\d{4}(?: года)?)?)\b", "", tail).strip()
    if re.match(r"(?:из|кроме|за исключением|при условии|если|с|со|в|во|на|котор\w*|"
                r"осуществляющ\w*|производящ\w*|расположенн\w*|работающ\w*|зарегистрированн\w*)\b", tail):
        return False
    return not re.search(r"\b(?:если|условии|оквэд|района|отрасли|области|усн|исключением|кроме|исключая)\b",
                         text)


class Registry:
    """Candidate retrieval from a frozen companies snapshot."""

    def __init__(self, rows):
        self.by_inn = {}
        self.filter_index = {key: defaultdict(set) for key in _FILTER_KEYS}
        self.by_ogrn = defaultdict(set)
        self.names = defaultdict(set)
        for row in rows:
            inn = row["inn"]
            self.by_inn[inn] = row
            for key in ("region", "category", "type"):
                value = _region(row[key]) if key == "region" else row[key]
                if value:
                    self.filter_index[key][value].add(inn)
            for code in _okved_ancestors(row["okved"]):
                self.filter_index["okved"][code].add(inn)
            if row["ogrn"]:
                self.by_ogrn[row["ogrn"]].add(inn)
            full = _name(row["name"])
            aliases = {full, _name(row["clean_name"])}
            form, _, tail = full.partition(" ")
            if form in _FORMS.values() and tail:
                aliases.add(tail)
            if row["type"] == "IP" and not full.startswith("ип "):
                aliases.add("ип " + full)
            for alias in aliases - {""}:
                self.names[alias].add(inn)
        frequencies = Counter(word for alias in self.names for word in set(alias.split()))
        self.by_token = defaultdict(list)
        for alias in self.names:
            words = alias.split()
            if len(words) == 1 and (len(alias) < 4 or alias in _GENERIC):
                continue
            anchor = min(words, key=frequencies.__getitem__)
            self.by_token[anchor].append(alias)

    def mentions(self, text):
        if any(value in self.by_inn or value in self.by_ogrn for value in _ID.findall(text)):
            return True
        normalized = _name(text)
        return any(_in_words(alias, normalized) for word in set(normalized.split())
                   for alias in self.by_token.get(word, ()))

    def _direct(self, subject):
        fields, quote = subject["fields"], subject["quote"]
        candidate_sets = []
        cited_ids = set(_ID.findall(quote))
        for key in ("inn", "ogrn"):
            value = fields.get(key)
            if value is not None:
                if value not in cited_ids:
                    return None
                if key == "inn":
                    candidate_sets.append({value} if value in self.by_inn else set())
                else:
                    candidate_sets.append(self.by_ogrn.get(value, set()))
        normalized = _name(quote)
        for key in ("name", "clean_name"):
            if fields.get(key) is None:
                continue
            candidate = _name(fields[key])
            if not _in_words(candidate, normalized):
                return None
            candidate_sets.append(self.names.get(candidate, set()))
        if not candidate_sets:
            return None
        candidates = set.intersection(*candidate_sets)
        constraints = _filters({key: fields.get(key) for key in _FILTER_KEYS}, quote, direct=True)
        if constraints is None:
            # A source may introduce a region elsewhere and call the party a factory.
            # Its independently cited INN or unique quoted trading name still identifies it.
            quoted_names = {_name(s) for s in re.findall(r'["«„“]([^"»“”]+)["»“”]', quote)}
            names = {_name(fields.get(key)) for key in ("name", "clean_name")} - {""}
            identifiers = fields.get("inn") or fields.get("ogrn")
            if (len(candidates) != 1 or not (identifiers or (names & quoted_names) - _GENERIC)
                    or not _consistent_metadata(fields, self.by_inn[next(iter(candidates))])):
                return None
        else:
            candidates = [inn for inn in candidates if _matches(self.by_inn[inn], constraints)]
        if len(candidates) != 1:
            return None
        profile = self.by_inn[next(iter(candidates))]
        for field, marker in (("inn", "инн"), ("ogrn", "огрн(?:ип)?")):
            explicit = re.findall(r"\b" + marker + r"\s+(\d{10,15})\b", normalized)
            if explicit and profile[field] not in explicit:
                return None
        return profile

    def _group(self, scope):
        if not scope or scope["unverified_conditions"]:
            return None
        quote = scope["quote"]
        normalized = _words(quote)
        filters = _filters(scope["filters"], quote)
        if filters is None or re.search(r"\b(?:кроме|исключая|усн|патенте|исключением)\b", normalized):
            return None
        if "region" in filters and re.search(r"\b(?:работающ\w*|ведущ\w* деятельность|"
                                             r"осуществляющ\w* деятельность|выполняющ\w* работы)\b", normalized):
            return None
        # One company's location alone does not establish a collective addressee.
        if not re.search(r"\b(?:мсп|оквэд|ип|юл|предприяти\w*|предпринимател\w*|"
                         r"компани(?:и|й|ям|ями|ях)|организаци(?:и|й|ям|ях)|юридическ\w* лиц\w*|"
                         r"микро\s?предприяти\w*|субъект\w*)\b", normalized):
            return None
        if re.search(r"\b(?:оператор\w* (?:бпла|бас|дрон\w*)|производител\w* дрон\w*|"
                     r"выполняющ\w* аэросъемк\w*|оказывающ\w* услуг\w*)\b", normalized):
            return None
        broad_sme = _generic_sme(normalized)
        # Each explicit eligibility condition must survive extraction. Otherwise a lost
        # filter could silently widen a local measure to thousands of companies.
        for key, patterns in (("category", _CATEGORIES), ("type", _TYPES)):
            for code, pattern in patterns.items():
                if re.search(r"\b(?:" + pattern + r")\b", broad_sme) and filters.get(key) != code:
                    return None
        if "оквэд" in normalized and "okved" not in filters:
            return None
        if "region" not in filters and (re.search(r"\b(?:региона|регионе|области|района)\b", normalized)
                                        or any(_region_in(region, quote) for region in self.filter_index["region"])):
            return None
        # UL combines different legal forms in the registry. A measure limited to
        # e.g. LLCs cannot be expanded to all legal entities on this basis.
        if set(_name(quote).split()) & (set(_FORMS.values()) - {"ип"}):
            return None
        if not filters and (not scope["explicit_all"] or not all_smes_quote(quote)):
            return None
        candidates = [self.filter_index[key].get(value, set()) for key, value in filters.items()]
        inns = sorted(set.intersection(*candidates) if candidates else self.by_inn)
        if not inns:
            return None
        return {"key":"group", "kind":"group", "role":"адресаты меры", "inns":inns,
                "profile":{key: scope["filters"][key] for key in sorted(filters)}}

    def match(self, event):
        roles = defaultdict(list)
        for subject in event["subjects"]:
            profile = self._direct(subject)
            if profile and subject["role"] not in roles[profile["inn"]]:
                roles[profile["inn"]].append(subject["role"])
        result = [{"key":"inn:" + inn, "kind":"direct", "role":", ".join(roles[inn]),
                   "inns":[inn], "profile":self.by_inn[inn].copy()} for inn in sorted(roles)]
        group = self._group(event["scope"])
        if group:
            result.append(group)
        return result


def load_registry(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT inn, ogrn, name, clean_name, region, okved, category, type "
                          "FROM companies ORDER BY inn")
        return Registry(dict(row) for row in rows)

"""Read one registry snapshot and publish a separate, provenance-labelled training database."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np

from portfolio.registry_risk import DEBT_FLAG_WEIGHT, GRANT_CREDIT, NEWS_LIMIT_PP, OPERATING_WEIGHT, WEIGHTS


FEATURE_NAMES = (
    "operating_balance", "tax_debt_sum", "registry_date", "has_disqualified_director",
    "worker_trend", "has_grants", "news_impact", "region_event", "industry_event",
    "category_support_loss", "staff_shortage", "legal_form_funding_restriction",
)
# These are reference contrasts for the recovery experiment. The live news
# limit is in percentage points; the other reference weights are index points.
REFERENCE_POINTS = (
    OPERATING_WEIGHT, WEIGHTS["tax_debt_sum"], WEIGHTS["registry_date"],
    WEIGHTS["has_disqualified_director"], WEIGHTS["worker_trend"], -GRANT_CREDIT,
    NEWS_LIMIT_PP, 10, 6, 4, 3, 2,
)
OPTIONAL_FIELDS = (
    "revenue_sum", "expense_sum", "tax_debt_sum", "has_tax_debt", "company_age",
    "has_disqualified_director", "worker_trend", "has_grants", "news_impact",
    "industry_news_flag", *FEATURE_NAMES[7:], "avg_industry_revenue", "worker_count",
)
APPLICATION_ID = 0x50534254


@dataclass
class Dataset:
    inn: list
    observed: np.ndarray
    dropped: np.ndarray
    audit: dict
    source_path: Path


def _identifier(name):
    if not isinstance(name, str) or not name or "\0" in name:
        raise ValueError("Некорректное имя таблицы или колонки.")
    return '"' + name.replace('"', '""') + '"'


def _numbers(values):
    try:
        result = np.asarray(values, dtype=float)
    except (ValueError, TypeError, OverflowError):
        parsed = []
        for value in values:
            try:
                parsed.append(float(value))
            except (ValueError, TypeError, OverflowError):
                parsed.append(np.nan)
        result = np.asarray(parsed)
    result[~np.isfinite(result)] = np.nan
    return result


def _nonnegative(values):
    return np.where(values >= 0, values, np.nan)


def _binary(values):
    return np.where((values == 0) | (values == 1), values, np.nan)


def _signed(values):
    return np.where(abs(values) <= 1, values, np.nan)


def _features(v):
    revenue = _nonnegative(v["revenue_sum"])
    expense = _nonnegative(v["expense_sum"])
    debt = _nonnegative(v["tax_debt_sum"])
    # Divide by scale first, so even very large valid currency amounts are safe.
    scale = np.maximum(revenue, expense)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        balance = revenue / scale - expense / scale
        flow = np.minimum(revenue, expense) / scale / 12
        operating = (1 - balance / (abs(balance) + flow)) / 2
        operating[scale == 0] = WEIGHTS["revenue_sum"] / OPERATING_WEIGHT
        pressure = 1 / (1 + (revenue / debt) / 12)
    # This coordinate encodes numerator points / 20. With only revenue known
    # the registry awards 8 points for zero revenue, zero for positive revenue;
    # its separate coverage and available denominator are not regression inputs.
    income_only = np.isfinite(revenue) & ~np.isfinite(expense)
    operating[income_only] = (revenue[income_only] == 0) * WEIGHTS["revenue_sum"] / OPERATING_WEIGHT
    flag = _binary(v["has_tax_debt"])
    recorded = (debt > 0) | (flag == 1)
    pressure = np.where(recorded & ((~np.isfinite(revenue)) | ~(debt > 0)),
                        DEBT_FLAG_WEIGHT / WEIGHTS["tax_debt_sum"], pressure)
    pressure = np.where(~recorded & ((debt == 0) | (flag == 0)), 0.0, pressure)
    pressure[~recorded & ~np.isfinite(revenue)] = np.nan
    age = 1 / (1 + _nonnegative(v["company_age"]))
    staff = np.where(np.isin(v["worker_trend"], (-1, 0, 1)), -v["worker_trend"], np.nan)
    grant = _binary(v["has_grants"])
    grant_effect = np.where(grant == 0, 0.0, grant * operating)
    grant_effect[(grant == 0) & ~np.isfinite(revenue)] = np.nan
    # Economic news scores have favorable-positive polarity. The original
    # industry_news_flag has adverse-positive polarity. Both refer to the same factor.
    news = -_signed(v["news_impact"])
    news = np.where(np.isfinite(news), news, _signed(v["industry_news_flag"]))
    return np.column_stack((operating, pressure, age, _binary(v["has_disqualified_director"]),
                            staff, grant_effect, news, _signed(v["region_event"]),
                            _signed(v["industry_event"]), _binary(v["category_support_loss"]),
                            _binary(v["staff_shortage"]), _binary(v["legal_form_funding_restriction"])))


@lru_cache(maxsize=16384)
def _age_at_reference_day(text):
    """Audit the suspected frozen age field; never use the reconstructed age to train."""
    try:
        if isinstance(text, str) and len(text) == 10 and text[2] == "." and text[5] == ".":
            day = date(int(text[6:]), int(text[3:5]), int(text[:2]))
        else:
            day = date.fromisoformat(text)
    except (ValueError, TypeError):
        return np.nan, False
    reference = date(2022, 12, 1)
    age = reference.year - day.year - ((reference.month, reference.day) < (day.month, day.day))
    return max(0, age), day > reference


def load_data(path, table="final_ml_data"):
    """Read one row per company. Unknown fields become NULL, never a favorable observation."""
    source = Path(path).resolve(strict=True)
    table_sql = _identifier(table)
    inns = []
    audit = {"table": table, "income_equals_industry": 0, "expense_equals_80pct_income": 0,
             "missing_worker_count": 0, "age_reference_test_day": "2022-12-01",
             "by_dropped": {str(label): {"rows": 0, "missing_worker_count": 0,
                                         "valid_age_and_entry_date": 0, "age_matches_reference": 0,
                                         "registered_after_reference": 0} for label in (0, 1)}}
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table_sql})")}
        required = {"inn", "dropped"} - columns
        if required:
            raise ValueError(f"В таблице {table!r} отсутствуют обязательные поля {sorted(required)}.")
        fields = [k for k in OPTIONAL_FIELDS if k in columns]
        audit["missing_fields"] = [k for k in OPTIONAL_FIELDS if k not in columns]
        n = db.execute(f"SELECT COUNT(*) FROM {table_sql}").fetchone()[0]
        if n == 0:
            raise ValueError("Входная таблица пуста.")
        observed = np.empty((n, len(FEATURE_NAMES)), dtype=float)
        dropped = np.empty(n, dtype=np.uint8)
        projection = ", ".join(map(_identifier, ["inn", "dropped", *fields]))
        projection += ', "registry_date"' if "registry_date" in columns else ", NULL"
        rows = db.execute(f"SELECT {projection} FROM {table_sql} ORDER BY CAST(inn AS TEXT) COLLATE BINARY")
        offset = 0
        while block := rows.fetchmany(8192):
            cols = list(zip(*block))
            if any(k is None or not str(k).strip() for k in cols[0]):
                raise ValueError("Для разбиения по компаниям требуется непустой ИНН каждой строки.")
            inns.extend(str(k).strip() for k in cols[0])
            labels = _numbers(cols[1])
            if not np.all(np.isin(labels, (0, 1))):
                raise ValueError("В dropped допускаются только известные значения 0 и 1.")
            unknown = np.full(len(block), np.nan)
            v = dict.fromkeys(OPTIONAL_FIELDS, unknown)
            v.update({k: _numbers(col) for k, col in zip(fields, cols[2:])})
            portion = slice(offset, offset + len(block))
            dropped[portion] = labels
            observed[portion] = _features(v)
            audit["income_equals_industry"] += int(np.count_nonzero(v["revenue_sum"] == v["avg_industry_revenue"]))
            audit["expense_equals_80pct_income"] += int(np.count_nonzero(np.isclose(
                v["expense_sum"], v["revenue_sum"] * .8, atol=.005, rtol=1e-12)))
            audit["missing_worker_count"] += int(np.count_nonzero(~np.isfinite(v["worker_count"])))
            reference_ages, after_reference = map(np.asarray, zip(*map(_age_at_reference_day, cols[-1])))
            valid_ages = np.isfinite(reference_ages) & (v["company_age"] >= 0)
            for value in (0, 1):
                group = labels == value
                subset = audit["by_dropped"][str(value)]
                subset["rows"] += int(group.sum())
                subset["missing_worker_count"] += int((group & ~np.isfinite(v["worker_count"])).sum())
                subset["valid_age_and_entry_date"] += int((group & valid_ages).sum())
                subset["age_matches_reference"] += int((group & valid_ages & (reference_ages == v["company_age"])).sum())
                subset["registered_after_reference"] += int((group & after_reference).sum())
            offset += len(block)
    if len(set(inns)) != n:
        raise ValueError("Нужно по одной строке на ИНН. Для датированных наблюдений сначала выберите общий срез.")
    audit.update(rows=n, unique_inns=n, dropped_count=int(dropped.sum()), features={})
    for i, name in enumerate(FEATURE_NAMES):
        known = observed[:, i][np.isfinite(observed[:, i])]
        audit["features"][name] = {
            "known": len(known), "min": float(known.min()) if len(known) else None,
            "max": float(known.max()) if len(known) else None,
            "variable": bool(len(known) and np.ptp(known) > 1e-9),
        }
    return Dataset(inns, observed, dropped, audit, source)


def simulate(n, seed):
    """Generate an independent designed experiment in risk-factor coordinates.

    Values span plausible factor ranges and deliberately oversample rare cases to
    measure recovery. Frequencies are experimental design choices, not prevalence.
    """
    rng = np.random.default_rng(seed)
    operating = rng.uniform(0, 1, n)
    debt = rng.uniform(0, 1, n) * rng.binomial(1, .6, n)
    # A uniform age-pressure coordinate gives old and young observations leverage.
    age = rng.uniform(1 / 26, 1, n)
    director = rng.binomial(1, .25, n)
    staff = rng.integers(-1, 2, n)
    grant = operating * rng.binomial(1, .5, n)
    raw_news = rng.choice((-1, -.5, 0, .5, 1), n)
    ranks = rng.integers(1, 4, n)
    news = raw_news * np.minimum(1.0, 1.5 / ranks)
    region = rng.integers(-1, 2, n)
    industry = rng.integers(-1, 2, n)
    binary_events = rng.binomial(1, .35, (n, 3))
    return np.column_stack((operating, debt, age, director, staff, grant, news, region,
                            industry, binary_events))


def _owned_database(path):
    if not path.is_file() or path.is_symlink():
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return (db.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID and
                    db.execute("SELECT value FROM training_metadata WHERE key='format'").fetchone()
                    == ('"risk-training-v1"',))
    except sqlite3.Error:
        return False


def write_sidecar(path, dataset, simulated, simulated_target, split, *, positive_exit_share=.1, seed=None,
                  simulated_columns=()):
    """Atomically publish or refresh an owned artifact. Never overwrite the source or a foreign DB."""
    if not np.isfinite(positive_exit_share) or not 0 <= positive_exit_share <= 1:
        raise ValueError("Доля благополучных выходов должна лежать в пределах от 0 до 1.")
    replaced = set(simulated_columns)
    if not replaced.issubset(FEATURE_NAMES):
        raise ValueError("Неизвестный признак в списке заменяемых колонок.")
    target = Path(path).absolute()
    if target.is_symlink() or target.resolve() == dataset.source_path:
        raise ValueError("Выберите отдельный путь для учебной базы.")
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = target.stat() if target.exists() else None
    if previous and (os.path.samefile(target, dataset.source_path) or not _owned_database(target)):
        raise FileExistsError(f"Путь уже занят сторонним файлом: {target}")
    n = len(dataset.inn)
    simulated_target = np.asarray(simulated_target)
    split = np.asarray(split)
    if split.dtype.kind in "iu" and np.all(np.isin(split, (0, 1, 2))):
        split = np.asarray(("train", "val", "test"))[split]
    if (simulated.shape != dataset.observed.shape or simulated_target.shape != (n,) or
        split.shape != (n,) or not np.all(np.isin(split, ("train", "val", "test"))) or
        not np.isfinite(simulated).all() or not np.all(np.isin(simulated_target, (0, 1)))):
        raise ValueError("Некорректные размеры или значения обучающей выборки.")
    fd, filename = tempfile.mkstemp(prefix=".risk-training-", suffix=".sqlite3", dir=target.parent)
    os.close(fd)
    tmp = Path(filename)
    try:
        with closing(sqlite3.connect(tmp)) as db, db:
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute("CREATE TABLE training_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            metadata = {"format": "risk-training-v1", "source_table": dataset.audit["table"],
                        "source_audit": dataset.audit, "features": FEATURE_NAMES,
                        "positive_exit_share": positive_exit_share,
                        "experiment_seed": seed, "generator_version": 1,
                        "simulated_columns": [name for name in FEATURE_NAMES if name in replaced],
                        "reference_points": REFERENCE_POINTS}
            db.executemany("INSERT INTO training_metadata VALUES (?,?)",
                           ((key, json.dumps(value, ensure_ascii=False)) for key, value in metadata.items()))
            features = [f"observed_{name} REAL" for name in FEATURE_NAMES]
            features += [f"synthetic_{name} REAL NOT NULL" for name in FEATURE_NAMES]
            db.execute("CREATE TABLE training_cases(inn TEXT PRIMARY KEY, split TEXT NOT NULL, "
                       "dropped INTEGER NOT NULL, adverse_exit_target REAL NOT NULL, synthetic_target INTEGER NOT NULL, "
                       + ", ".join(features) + ") WITHOUT ROWID")
            filled = []
            for name in FEATURE_NAMES:
                expression = (f"synthetic_{name}" if name in replaced else
                              f"coalesce(observed_{name}, synthetic_{name})")
                filled.append(f"{expression} AS {name}")
            db.execute("CREATE VIEW filled_cases AS SELECT inn, split, dropped, adverse_exit_target, "
                       + ", ".join(filled) + " FROM training_cases")
            placeholders = ",".join(["?"] * (5 + 2 * len(FEATURE_NAMES)))
            for begin in range(0, n, 4096):
                end = min(begin + 4096, n)
                # Python sqlite3 persists float NaN as SQL NULL. Convert NumPy scalars
                # to native numbers to avoid sqlite3 treating int64 columns as BLOB.
                db.executemany(f"INSERT INTO training_cases VALUES ({placeholders})", (
                    (dataset.inn[i], str(split[i]), int(dataset.dropped[i]),
                     float(dataset.dropped[i]) * (1 - positive_exit_share), int(simulated_target[i]),
                     *dataset.observed[i].tolist(), *simulated[i].tolist())
                    for i in range(begin, end)))
        if previous is None:
            os.link(tmp, target)  # Atomic create without replacing an intervening file.
        else:
            current = target.stat()
            if (target.is_symlink() or not os.path.samestat(previous, current)
                    or previous.st_ctime_ns != current.st_ctime_ns
                    or any(Path(str(target) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
                raise FileExistsError("Выходной файл изменился во время записи.")
            tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target

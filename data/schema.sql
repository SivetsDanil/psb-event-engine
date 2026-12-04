PRAGMA foreign_keys = ON;

CREATE TABLE snapshot (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    period_end TEXT NOT NULL
);

CREATE TABLE companies (
    inn TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    activity TEXT NOT NULL,
    segment TEXT NOT NULL CHECK (segment IN ('current', 'potential')),
    turnover_rub INTEGER NOT NULL CHECK (turnover_rub >= 0),
    previous_turnover_rub INTEGER NOT NULL CHECK (previous_turnover_rub >= 0),
    exposure_rub INTEGER NOT NULL DEFAULT 0 CHECK (exposure_rub >= 0),
    CHECK (segment = 'current' OR exposure_rub = 0)
);
CREATE INDEX companies_segment ON companies(segment);

CREATE TABLE categories (
    code TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL UNIQUE
);

CREATE TABLE company_news (
    inn TEXT NOT NULL REFERENCES companies(inn) ON DELETE CASCADE,
    category_code TEXT NOT NULL REFERENCES categories(code),
    news_text TEXT NOT NULL CHECK (length(trim(news_text)) > 0),
    scaled_score REAL CHECK (scaled_score BETWEEN -1.0 AND 1.0),
    PRIMARY KEY (inn, category_code)
);

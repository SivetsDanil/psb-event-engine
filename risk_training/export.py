"""Publish per-company model predictions and a comparison of the fitted weights."""
import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np

from .data import FEATURE_NAMES
from .regression import predict_probability


def _write_coefficients(path, report):
    observed = report["observed_exit"]
    recovery = report["synthetic_recovery"]["recovery"]
    with path.open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow((
            "feature", "observed_status", "observed_beta_log_odds", "expert_reference_points",
            "generator_points", "fitted_points", "fitted_minus_expert_points",
            "fitted_minus_generator_points", "fitted_ci95_low_points", "fitted_ci95_high_points",
            "proposed_midpoint_points",
        ))
        for name in FEATURE_NAMES:
            row = recovery[name]
            lower, upper = row["ci95_points"] or (None, None)
            writer.writerow((
                name, observed["feature_status"][name], observed["coefficients"][name],
                row["reference_points"], row["generator_points"], row["estimated_points"],
                row["difference_from_reference_points"], row["error_points"], lower, upper,
                row["proposed_midpoint_points"],
            ))


def write_exports(stage, dataset, split, synthetic, report):
    """Enrich the freshly staged training DB. The caller publishes the entire directory atomically."""
    stage = Path(stage)
    observed = report["observed_exit"]
    control = report["filled_exit_control"]
    experiment = report["synthetic_recovery"]
    replace_column = np.isin(FEATURE_NAMES, control["fully_simulated_columns"])
    positive_share = report["config"]["positive_exit_share"]

    groups, counts = np.unique(split, return_counts=True)
    metadata = {
        "generator_version": 3,
        "scenario": experiment["scenario"],
        "generator_points": {name: row["generator_points"] for name, row in experiment["recovery"].items()},
        "points_per_log_odds": experiment["points_per_log_odds"],
        "source_sha256": report["config"]["source_sha256"],
        "split_counts": dict(zip(groups.tolist(), counts.tolist())),
        "score_units": "probability in [0, 1]",
    }

    uri = (stage / "training.sqlite3").resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN")
        db.execute("""
            CREATE TABLE scores(
                inn TEXT PRIMARY KEY REFERENCES training_cases(inn),
                p_observed_exit REAL NOT NULL CHECK(p_observed_exit BETWEEN 0 AND 1),
                p_assumed_adverse_exit REAL NOT NULL CHECK(p_assumed_adverse_exit BETWEEN 0 AND 1),
                p_filled_exit_control REAL NOT NULL CHECK(p_filled_exit_control BETWEEN 0 AND 1),
                p_synthetic_event REAL NOT NULL CHECK(p_synthetic_event BETWEEN 0 AND 1)
            ) WITHOUT ROWID
        """)
        # Keep prediction memory bounded for registries larger than the reference snapshot.
        for start in range(0, len(dataset.inn), 16384):
            batch = slice(start, start + 16384)
            raw, simulated = dataset.observed[batch], synthetic[batch]
            filled = np.where(replace_column | np.isnan(raw), simulated, raw)
            p_exit = predict_probability(observed, raw, FEATURE_NAMES)
            p_control = predict_probability(control["model"], filled, FEATURE_NAMES)
            p_event = predict_probability(experiment["model"], simulated, FEATURE_NAMES)
            db.executemany("INSERT INTO scores VALUES (?,?,?,?,?)", zip(
                dataset.inn[batch], p_exit.tolist(), ((1 - positive_share) * p_exit).tolist(),
                p_control.tolist(), p_event.tolist(),
            ))
        db.executemany("INSERT OR REPLACE INTO training_metadata VALUES (?,?)",
                       ((k, json.dumps(v, ensure_ascii=False, allow_nan=False)) for k, v in metadata.items()))
        _write_coefficients(stage / "coefficients.csv", report)

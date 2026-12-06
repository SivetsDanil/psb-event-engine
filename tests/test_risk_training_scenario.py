"""Integration checks for perturbed synthetic targets and the published model scores."""
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

try:
    import numpy as np
except ModuleNotFoundError:
    np = None


@unittest.skipIf(np is None, "обучение требует NumPy")
class RiskTrainingScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from risk_training.__main__ import train

        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        cls.source = cls.root / "source.db"
        rng = np.random.default_rng(125)
        cls.n = 550
        with closing(sqlite3.connect(cls.source)) as db, db:
            db.execute("CREATE TABLE sample(inn TEXT PRIMARY KEY, dropped INTEGER, company_age INTEGER)")
            db.executemany("INSERT INTO sample VALUES (?,?,?)", (
                (str(7100000000 + i), int(rng.random() < .4), None if i % 9 == 0 else i % 13)
                for i in range(cls.n)))
        cls.runs = {}
        for case, profile, scenario_seed in (
            ("base", "baseline", 42), ("shift", "shifted", 42),
            ("repeat", "shifted", 42), ("other", "shifted", 83)
        ):
            output = cls.root / case
            train(cls.source, "sample", output, 1337, .15, scenario=profile, scenario_seed=scenario_seed)
            cls.runs[case] = json.loads((output / "results.json").read_text(encoding="utf-8"))

    def test_scenario_changes_all_generating_weights_and_preserves_observations(self):
        from risk_training.data import FEATURE_NAMES

        def changed_weights(report):
            return {k: v["generator_points"] for k, v in report["synthetic_recovery"]["recovery"].items()
                    if v["generator_points"] != v["reference_points"]}

        self.assertEqual(changed_weights(self.runs["base"]), {})
        for profile in ("shift", "other"):
            self.assertEqual(set(changed_weights(self.runs[profile])), set(FEATURE_NAMES))
            recovery = self.runs[profile]["synthetic_recovery"]["recovery"]
            shifts = [row["generator_points"] - row["reference_points"] for row in recovery.values()]
            self.assertTrue(all(1.5 <= abs(value) <= 3 for value in shifts))
            self.assertLess(min(shifts), 0)
            self.assertGreater(max(shifts), 0)
        self.assertNotEqual(changed_weights(self.runs["shift"]), changed_weights(self.runs["other"]))
        self.assertEqual(self.runs["shift"]["synthetic_recovery"], self.runs["repeat"]["synthetic_recovery"])
        for case, report in self.runs.items():
            experiment = report["synthetic_recovery"]
            self.assertEqual(experiment["scenario"]["name"], "baseline" if case == "base" else "shifted")
            self.assertEqual(report["observed_exit"], self.runs["base"]["observed_exit"])
            self.assertEqual(report["filled_exit_control"], self.runs["base"]["filled_exit_control"])
            for name, result in experiment["recovery"].items():
                estimate = result["estimated_points"]
                self.assertEqual(estimate, experiment["model"]["scaled_coefficients"][name])
                self.assertAlmostEqual(result["proposed_midpoint_points"], (estimate + result["reference_points"]) / 2)
                self.assertAlmostEqual(result["difference_from_reference_points"], estimate - result["reference_points"])
                self.assertAlmostEqual(result["error_points"], estimate - result["generator_points"])
                self.assertEqual(result["within_tolerance"], abs(result["error_points"]) <= experiment["tolerance_points"])
        query = "SELECT inn, split, dropped FROM training_cases ORDER BY inn"
        with closing(sqlite3.connect(self.root / "base/training.sqlite3")) as db:
            base = db.execute(query).fetchall()
        for case in ("shift", "other"):
            with closing(sqlite3.connect(self.root / case / "training.sqlite3")) as db:
                self.assertEqual(db.execute(query).fetchall(), base)

    def test_per_inn_export_matches_three_fitted_models_and_scenario(self):
        from risk_training.data import FEATURE_NAMES
        from risk_training.regression import predict_probability

        run = self.root / "shift"
        report = self.runs["shift"]
        with closing(sqlite3.connect(run / "training.sqlite3")) as db:
            score_rows = db.execute("""
                SELECT inn,p_observed_exit,p_assumed_adverse_exit,p_filled_exit_control,p_synthetic_event
                FROM scores ORDER BY inn
            """).fetchall()
            self.assertEqual(len(score_rows), self.n)
            self.assertEqual([r[0] for r in score_rows], [r[0] for r in db.execute(
                "SELECT inn FROM training_cases ORDER BY inn")])
            scores = np.asarray([r[1:] for r in score_rows], dtype=float)
            self.assertTrue(np.all((scores >= 0) & (scores <= 1)))
            for table, prefix, model, column in (
                ("training_cases", "observed_", report["observed_exit"], 0),
                ("filled_cases", "", report["filled_exit_control"]["model"], 2),
                ("training_cases", "synthetic_", report["synthetic_recovery"]["model"], 3)
            ):
                fields = ", ".join(prefix + name for name in FEATURE_NAMES)
                features = np.asarray(db.execute(f"SELECT {fields} FROM {table} ORDER BY inn").fetchall(), dtype=float)
                np.testing.assert_allclose(scores[:, column], predict_probability(model, features, FEATURE_NAMES),
                                           atol=1e-12, rtol=1e-12)
            np.testing.assert_allclose(scores[:, 1], .85 * scores[:, 0], atol=1e-12, rtol=1e-12)

        with (run / "coefficients.csv").open(newline="", encoding="utf-8-sig") as file:
            rows = list(csv.DictReader(file))
        self.assertCountEqual([row["feature"] for row in rows], FEATURE_NAMES)
        for row in rows:
            name = row["feature"]
            model_beta = report["observed_exit"]["coefficients"][name]
            self.assertEqual(row["observed_status"], report["observed_exit"]["feature_status"][name])
            if model_beta is None:
                self.assertEqual(row["observed_beta_log_odds"], "")
            else:
                self.assertAlmostEqual(float(row["observed_beta_log_odds"]), model_beta)
            result = report["synthetic_recovery"]["recovery"][name]
            for csv_name, json_name in (
                ("expert_reference_points", "reference_points"), ("generator_points", "generator_points"),
                ("fitted_points", "estimated_points"), ("fitted_minus_expert_points", "difference_from_reference_points"),
                ("fitted_minus_generator_points", "error_points"), ("proposed_midpoint_points", "proposed_midpoint_points")
            ):
                self.assertAlmostEqual(float(row[csv_name]), result[json_name])
            np.testing.assert_allclose([float(row["fitted_ci95_low_points"]), float(row["fitted_ci95_high_points"])],
                                       result["ci95_points"])

    def test_unidentifiable_synthetic_estimate_is_absent_in_report_and_export(self):
        from risk_training.__main__ import train
        from risk_training.data import FEATURE_NAMES, simulate

        def without_news(n, seed):
            features = simulate(n, seed)
            features[:, FEATURE_NAMES.index("news_impact")] = 0
            return features

        output = self.root / "no-news"
        with patch("risk_training.__main__.simulate", side_effect=without_news):
            report = train(self.source, "sample", output, 1337, .15)
        result = report["synthetic_recovery"]["recovery"]["news_impact"]
        for key in ("estimated_points", "error_points", "difference_from_reference_points", "ci95_points",
                    "proposed_midpoint_points"):
            self.assertIsNone(result[key])
        self.assertFalse(result["within_tolerance"])
        with (output / "coefficients.csv").open(newline="", encoding="utf-8-sig") as file:
            record = next(r for r in csv.DictReader(file) if r["feature"] == "news_impact")
        for key in ("fitted_points", "fitted_minus_generator_points", "fitted_minus_expert_points",
                    "fitted_ci95_low_points", "fitted_ci95_high_points"):
            self.assertEqual(record[key], "")

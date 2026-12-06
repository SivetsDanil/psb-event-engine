"""Fit the observed, filled-control and synthetic models, then publish one run."""
import argparse
import hashlib
import json
import math
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .data import FEATURE_NAMES, REFERENCE_POINTS, load_data, simulate, write_sidecar
from .export import write_exports
from .regression import fit_logistic, predict_probability, split_by_inn


# Ten nominal risk points double the odds in the designed experiment. This
# conversion is specified before training and never used to fit observed exits.
POINTS_PER_LOG_ODDS = 10 / math.log(2)
RECOVERY_TOLERANCE = 2.0
SCENARIO_JITTER = .15
# Signed changes in nominal POINTS, used only to sample the synthetic outcome.
# They describe one sensitivity scenario, not estimates of economic effects.
SHIFT_CENTRES = {
    "operating_balance": -2.20,
    "tax_debt_sum": 2.30,
    "registry_date": -2.40,
    "has_disqualified_director": 2.15,
    "worker_trend": -1.95,
    "has_grants": 2.05,
    "news_impact": -2.25,
    "region_event": -2.30,
    "industry_event": 2.35,
    "category_support_loss": 2.40,
    "staff_shortage": -2.00,
    "legal_form_funding_restriction": 2.45,
}


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scenario_weights(name, seed):
    if name not in ("baseline", "shifted"):
        raise ValueError("Допустимые сценарии: baseline и shifted.")
    if seed < 0:
        raise ValueError("Seed сценария должен быть неотрицательным.")
    points = dict(zip(FEATURE_NAMES, REFERENCE_POINTS))
    adjustments = {}
    if name == "shifted":
        rng = np.random.default_rng(seed)
        for feature, centre in SHIFT_CENTRES.items():
            shift = round(centre + float(rng.uniform(-SCENARIO_JITTER, SCENARIO_JITTER)), 3)
            points[feature] += shift
            adjustments[feature] = {"centre_points": centre, "shift_points": shift}
    return points, {"name": name, "seed": seed if name == "shifted" else None,
                    "jitter_half_width_points": SCENARIO_JITTER if name == "shifted" else 0,
                    "adjustments": adjustments}


def synthetic_experiment(n, split, seed, *, scenario="shifted", scenario_seed=42):
    generator_points, profile = scenario_weights(scenario, scenario_seed)
    feature_seed, target_seed = np.random.SeedSequence(seed).spawn(2)
    features = simulate(n, feature_seed)
    logits = features @ np.array([generator_points[k] for k in FEATURE_NAMES]) / POINTS_PER_LOG_ODDS
    # Center on the training design to keep both outcomes frequent. Never read
    # company outcome labels or the held-out features to set the intercept.
    intercept = -float(logits[split == "train"].mean())
    probability = 1 / (1 + np.exp(-intercept - logits))
    target = np.random.default_rng(target_seed).binomial(1, probability)
    model = fit_logistic(features, target, FEATURE_NAMES, split, weight_scale=POINTS_PER_LOG_ODDS)
    recovery = {}
    for name, reference in zip(FEATURE_NAMES, REFERENCE_POINTS):
        estimate = model["scaled_coefficients"][name]
        ci = model["ci95_hc0"][name]
        truth = generator_points[name]
        recovery[name] = {
            "reference_points": reference, "generator_points": truth, "estimated_points": estimate,
            "difference_from_reference_points": None if estimate is None else estimate - reference,
            "proposed_midpoint_points": None if estimate is None else (estimate + reference) / 2,
            "error_points": None if estimate is None else estimate - truth,
            "within_tolerance": estimate is not None and abs(estimate - truth) <= RECOVERY_TOLERANCE,
            "ci95_points": None if ci is None else [v * POINTS_PER_LOG_ODDS for v in ci],
        }
    return features, target, {"model": model, "generator_intercept": intercept, "scenario": profile,
                              "points_per_log_odds": POINTS_PER_LOG_ODDS,
                              "tolerance_points": RECOVERY_TOLERANCE, "recovery": recovery}


def exit_scenarios(dropped, test_prediction, positive_share):
    # A company that remains in the sample has no adverse EXIT. It can still
    # experience other adverse outcomes, including loan delinquency.
    sensitivity = []
    for q in sorted({0., positive_share, .10, .25}):
        adverse = (1 - q) * dropped
        p = (1 - q) * test_prediction
        sensitivity.append({
            "positive_share_among_dropped": q,
            "assumed_adverse_rate": float(adverse.mean()), "predicted_adverse_rate": float(p.mean()),
            "expected_brier_under_assumption": float(np.mean(adverse * (1 - p)**2 + (1 - adverse) * p**2)),
        })
    return sensitivity


def fit_filled_control(dataset, split, synthetic, feature_status):
    """Measure what filling unavailable inputs can explain about the ORIGINAL label."""
    replaced = [name for name in FEATURE_NAMES if feature_status[name] in ("constant", "missing")]
    filled = np.where(np.isnan(dataset.observed), synthetic, dataset.observed)
    for i, name in enumerate(FEATURE_NAMES):
        if name in replaced:
            filled[:, i] = synthetic[:, i]
    return replaced, fit_logistic(filled, dataset.dropped, FEATURE_NAMES, split)


def train(source, table, output, seed, positive_share, *, scenario="shifted", scenario_seed=42):
    source = Path(source)
    if not math.isfinite(positive_share) or not 0 <= positive_share <= 1:
        raise ValueError("Доля благополучных выбытий должна быть от 0 до 1.")
    if seed < 0:
        raise ValueError("Seed должен быть неотрицательным.")
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Выберите новый каталог для результатов. Путь уже занят: {output}")
    dataset = load_data(source, table)
    split = split_by_inn(dataset.inn, seed)
    empirical = fit_logistic(dataset.observed, dataset.dropped, FEATURE_NAMES, split)
    held_out = split == "test"
    pred = predict_probability(empirical, dataset.observed[held_out], FEATURE_NAMES)
    synthetic, synthetic_target, experiment = synthetic_experiment(
        len(split), split, seed, scenario=scenario, scenario_seed=scenario_seed)
    replaced, control = fit_filled_control(dataset, split, synthetic, empirical["feature_status"])
    config = {"seed": seed, "source_file": source.name, "source_sha256": file_digest(source),
              "source_table": table, "numpy_version": np.__version__, "positive_exit_share": positive_share}
    report = {
        "format": "psb-logistic-experiment-v3", "config": config, "audit": dataset.audit,
        "observed_exit": empirical,
        "filled_exit_control": {"fully_simulated_columns": replaced, "model": control},
        "assumed_adverse_exit": {
            "formula": "(1 - positive_exit_share) * P(dropped=1 | X)",
            "expected_positive_exits_in_sample": float(positive_share * dataset.dropped.sum()),
            "test_sensitivity": exit_scenarios(dataset.dropped[held_out], pred, positive_share),
        },
        "synthetic_recovery": experiment,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    # All deliverables become visible together. A failed run leaves the input
    # and any previously published experiment intact.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".train-") as tmp:
        stage = Path(tmp) / "result"
        stage.mkdir()
        write_sidecar(stage / "training.sqlite3", dataset, synthetic, synthetic_target,
                      split, positive_exit_share=positive_share, seed=seed, simulated_columns=replaced)
        write_exports(stage, dataset, split, synthetic, report)
        (stage / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
                                           + "\n", encoding="utf-8")
        os.rename(stage, output)
    return report


def main():
    parser = argparse.ArgumentParser(description="Обучение логистической регрессии по реестру МСП")
    parser.add_argument("database", type=Path, help="Снимок входной SQLite в режиме чтения")
    parser.add_argument("--table", default="final_ml_data")
    parser.add_argument("--output", type=Path, help="Новый каталог. По умолчанию отдельный запуск в output/risk-training")
    parser.add_argument("--positive-exit-share", type=float, default=.10, help="Сценарная доля среди выбывших")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--scenario", choices=("baseline", "shifted"), default="shifted",
                        help="Исходные ориентиры или учебный сценарий со сдвигом каждого из 12 весов")
    parser.add_argument("--scenario-seed", type=int, default=42, help="Seed разброса сценарных весов")
    args = parser.parse_args()
    output = args.output or Path("output/risk-training") / datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%S%fZ")
    try:
        result = train(args.database, args.table, output, args.seed, args.positive_exit_share,
                       scenario=args.scenario, scenario_seed=args.scenario_seed)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"Ошибка обучения: {exc}\n")
    model = result["observed_exit"]
    print("Компаний:", result["audit"]["rows"], "| train/val/test:", model["split_counts"])
    print("Оцениваемые признаки выбытия:", ", ".join(k for k, v in model["coefficients"].items() if v is not None) or "нет")
    recovery = result["synthetic_recovery"]["recovery"]
    print("Сценарий:", args.scenario, "| восстановлены в пределах ±2 пунктов от весов генератора:",
          sum(v["within_tolerance"] for v in recovery.values()), "из", len(recovery))
    print("Результаты:", output.resolve())


if __name__ == "__main__":
    main()

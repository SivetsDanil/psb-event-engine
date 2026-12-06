"""Logistic regression on per-company risk features. Only NumPy is required."""

import hashlib

import numpy as np


SPLITS = ("train", "val", "test")
PENALTIES = (0.00001, 0.0001, 0.001)
# Inputs are normalized risk exposures. Dividing floating-point money amounts
# can give different representations of the same margin, far below its precision.
CONSTANT_TOLERANCE = 1e-10


def split_by_inn(inns, seed=42):
    """Stable 70/15/15 partition. All rows for an INN stay together on reordering."""
    labels = []
    prefix = f"{seed}:".encode()
    for inn in inns:
        key = "" if inn is None else str(inn).strip()
        if not key or key.lower() == "nan":
            raise ValueError("Для разбиения каждой записи нужен ИНН")
        digest = hashlib.blake2b(prefix + key.encode(), digest_size=8).digest()
        bucket = int.from_bytes(digest, "big") % 10000
        labels.append("train" if bucket < 7000 else "val" if bucket < 8500 else "test")
    return np.asarray(labels)


def _sigmoid(z):
    exp_abs = np.exp(-np.abs(z))
    return np.where(z >= 0, 1, exp_abs) / (1 + exp_abs)


def _loss(z, y):
    # Stable even when a test case has extremely surprising observed outcomes.
    return float(np.mean(y * np.logaddexp(0, -z) + (1 - y) * np.logaddexp(0, z)))


def _auc(y, p):
    """Pairwise concordance with half credit for ties and distinct observations."""
    order = np.argsort(p, kind="stable")
    values, labels = p[order], y[order]
    starts = np.r_[0, np.flatnonzero(values[1:] != values[:-1]) + 1]
    positive = np.add.reduceat(labels, starts)
    negative = np.add.reduceat(1 - labels, starts)
    same_row = np.dot(y, 1 - y)
    pairs = positive.sum() * negative.sum() - same_row
    if pairs <= 0:
        return None
    concordant = np.dot(positive, np.cumsum(negative) - 0.5 * negative)
    return float(np.clip((concordant - 0.5 * same_row) / pairs, 0, 1))


def _metrics(y, z, train_rate):
    p = _sigmoid(z)
    # For soft targets, average the two possible Bernoulli losses analytically.
    def brier(probability):
        return float(np.mean(y * (1 - probability)**2 + (1 - y) * probability**2))
    base_logit = np.log(train_rate / (1 - train_rate))
    return {
        "n": int(len(y)), "observed_rate": float(np.mean(y)), "mean_probability": float(p.mean()),
        "log_loss": _loss(z, y), "brier": brier(p), "roc_auc": _auc(y, p),
        "baseline_log_loss": _loss(base_logit, y), "baseline_brier": brier(train_rate),
    }


def _fit_design(x, y, penalty):
    """Damped Newton steps on mean log loss + penalty * ||beta||² / 2."""
    n, d = x.shape
    beta = np.zeros(d)
    rate = np.mean(y)
    beta[0] = np.log(rate / (1 - rate))
    ridge = np.diag([0.] + [penalty] * (d - 1))
    z = x @ beta
    for _ in range(80):
        p = _sigmoid(z)
        gradient = x.T @ (p - y) / n + ridge @ beta
        if np.max(np.abs(gradient)) < 1e-8:
            return beta
        hessian = x.T @ (x * (p * (1 - p))[:, None]) / n + ridge
        step = np.linalg.solve(hessian, gradient)
        direction = x @ step
        descent = float(gradient @ step)
        old = _loss(z, y) + 0.5 * penalty * (beta[1:] @ beta[1:])
        alpha = 1.
        while alpha >= 1e-8:
            candidate = beta - alpha * step
            trial = z - alpha * direction
            loss = _loss(trial, y) + 0.5 * penalty * (candidate[1:] @ candidate[1:])
            if loss <= old - 1e-4 * alpha * descent + 1e-15:
                beta, z = candidate, trial
                break
            alpha *= 0.5
        else:
            raise RuntimeError("Поиск шага логистической регрессии не сошёлся")
    raise RuntimeError("Логистическая регрессия не сошлась за 80 шагов")


def _prepare(X, train, names):
    """Train-only medians and scaling. Diagnose non-identifiability on that same fold."""
    matrix = X.copy()
    statuses, fills = {}, []
    active = []
    for j, name in enumerate(names):
        column = matrix[train, j]
        known = column[~np.isnan(column)]
        fill = float(np.median(known)) if known.size else 0.
        fills.append(fill)
        matrix[np.isnan(matrix[:, j]), j] = fill
        if not known.size:
            statuses[name] = "missing"
        elif np.ptp(known) <= CONSTANT_TOLERANCE:
            statuses[name] = "constant"
        else:
            statuses[name] = "estimated"
            active.append(j)
    design = np.ones((len(matrix), len(active) + 1))
    if not active:
        return design, design[train], active, np.empty(0), np.empty(0), fills, statuses
    matrix = matrix[:, active]
    observed = matrix[train]
    means = observed.mean(axis=0)
    scales = observed.std(axis=0)
    design[:, 1:] = (matrix - means) / scales
    train_design = design[train]
    xt = train_design[:, 1:]
    eigenvalues, vectors = np.linalg.eigh(xt.T @ xt / len(xt))
    null_space = vectors[:, eigenvalues <= 1e-12 * eigenvalues[-1]]
    # Even if ridge gives a numerical answer, the data cannot separate
    # individual slopes with a component in the null space.
    for j in np.flatnonzero((null_space**2).sum(axis=1) > 1e-10):
        statuses[names[active[j]]] = "collinear"
    return design, train_design, active, means, scales, fills, statuses


def _hc0(x, y, beta, penalty):
    """Row-level HC0 variances of the ridge estimator, conditional on the penalty."""
    p = _sigmoid(x @ beta)
    hessian = x.T @ (x * (p * (1 - p))[:, None])
    hessian += np.diag([0.] + [len(x) * penalty] * (x.shape[1] - 1))
    bread = np.linalg.inv(hessian)
    meat = x.T @ (x * (y - p)[:, None]**2)
    return np.sqrt(np.maximum(0., np.diag(bread @ meat @ bread.T)))


def fit_logistic(X, y, feature_names, split, *, penalties=PENALTIES, weight_scale=None):
    """Choose L2 by validation log loss. Test rows never affect fits or model selection.

    Slopes refer to one unit on the input feature scale, in log odds.
    weight_scale is optional and only expresses a known unit conversion, e.g.
    from simulated log odds back to the generator's nominal weight units.
    """
    names = list(feature_names)
    X = np.asarray(X, dtype=float)
    y = np.asarray(y, dtype=float)
    split = np.asarray(split)
    if X.ndim != 2 or X.shape[1] != len(names) or len(set(names)) != len(names):
        raise ValueError("Матрица должна иметь один столбец на уникальное имя признака")
    if len(X) == 0 or y.shape != (len(X),) or split.shape != y.shape:
        raise ValueError("Нужны одинаковые ненулевые числа строк X, y и разбиения")
    if np.isinf(X).any() or not np.isfinite(y).all() or np.any((y < 0) | (y > 1)):
        raise ValueError("Допустимы конечные X или NaN и метки y в [0, 1]")
    if set(np.unique(split)) != set(SPLITS):
        raise ValueError("Разбиение должно иметь непустые train, val и test")
    grid = sorted(set(map(float, penalties)), reverse=True)
    if not grid or not all(np.isfinite(v) and v > 0 for v in grid):
        raise ValueError("Коэффициенты L2 должны быть положительными и конечными")
    if weight_scale is not None and not np.isfinite(weight_scale):
        raise ValueError("Множитель шкалы должен быть конечным")
    train, val = split == "train", split == "val"
    train_y = y[train]
    rate = float(np.mean(train_y))
    if not 0 < rate < 1:
        raise ValueError("Для обучения нужны оба исхода в train")
    design, x, active, means, scales, fills, status = _prepare(X, train, names)
    val_x, val_y = design[val], y[val]
    validation = []
    best_loss = np.inf
    for penalty in grid:
        fitted = _fit_design(x, train_y, penalty)
        loss = _loss(val_x @ fitted, val_y)
        validation.append({"penalty": penalty, "log_loss": loss})
        if loss < best_loss:
            beta, best_penalty, best_loss = fitted, penalty, loss
    coef = np.zeros(len(names))
    coef[active] = beta[1:] / scales
    intercept = float(beta[0] - means @ coef[active])
    estimated = {name: float(coef[i]) if status[name] == "estimated" else None
                 for i, name in enumerate(names)}
    ci = {name: None for name in names}
    standard_errors = {name: None for name in names}
    if np.all((train_y == 0) | (train_y == 1)):
        se = _hc0(x, train_y, beta, best_penalty)[1:] / scales
        for j, s in zip(active, se):
            if estimated[names[j]] is not None:
                standard_errors[names[j]] = float(s)
                ci[names[j]] = [float(coef[j] - 1.96*s), float(coef[j] + 1.96*s)]
    z = design @ beta
    metrics = {group: _metrics(y[split == group], z[split == group], rate) for group in SPLITS}
    return {
        "feature_names": names, "feature_status": status, "coefficients": estimated,
        "scaled_coefficients": (None if weight_scale is None else {
            k: v * weight_scale if v is not None else None for k, v in estimated.items()}),
        "weight_scale": weight_scale, "ci95_hc0": ci, "standard_errors_hc0": standard_errors,
        "intercept": intercept,
        "model_coefficients": dict(zip(names, coef.tolist())), "imputation_medians": dict(zip(names, fills)),
        "train_rate": rate, "selected_penalty": best_penalty, "validation": validation,
        "split_counts": {group: m["n"] for group, m in metrics.items()}, "metrics": metrics,
    }


def predict_probability(result, X, feature_names):
    """Predict from the serialized fold-trained model, in its original feature units."""
    names = list(feature_names)
    if names != result["feature_names"]:
        raise ValueError("Состав и порядок признаков должны совпадать с обученной моделью")
    X = np.asarray(X, dtype=float)
    if X.ndim != 2 or X.shape[1] != len(names) or np.isinf(X).any():
        raise ValueError("Проверьте размерность матрицы и значения признаков")
    fills = np.asarray([result["imputation_medians"][name] for name in names])
    slopes = np.asarray([result["model_coefficients"][name] for name in names])
    return _sigmoid(np.where(np.isnan(X), fills, X) @ slopes + result["intercept"])

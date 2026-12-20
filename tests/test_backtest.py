"""Tests mínimos de métricas y no-fuga del backtest (sin red)."""

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from backtest import (  # noqa: E402
    Params, brier, ic_bootstrap, logloss, predecir, prob_sin_margen,
    probs_over, simular,
)


def _pred(prob_25, goles, cuota=None):
    return {
        "fecha": date(2025, 1, 1), "goles": goles,
        "probs": {"over_1_5": prob_25, "over_2_5": prob_25, "over_3_5": prob_25},
        "cuota_maxc": cuota,
    }


def test_brier_y_logloss():
    preds = [_pred(0.5, 3), _pred(0.5, 1)]
    assert abs(brier(preds, "over_2_5") - 0.25) < 1e-9
    assert abs(logloss(preds, "over_2_5") - 0.6931) < 1e-3
    perfectas = [_pred(0.99, 4), _pred(0.01, 0)]
    assert logloss(perfectas, "over_2_5") < 0.02


def test_prob_sin_margen():
    assert abs(prob_sin_margen(2.0, 2.0) - 0.5) < 1e-9
    assert prob_sin_margen(None, 2.0) is None
    assert prob_sin_margen(1.0, 2.0) is None


def test_probs_over_ordenadas():
    probs = probs_over(1.6, 1.2, -0.11)
    assert probs["over_1_5"] > probs["over_2_5"] > probs["over_3_5"]
    assert all(0 < p < 1 for p in probs.values())


def test_simular_suelo_y_ev():
    preds = [
        _pred(0.60, 3, cuota=1.90),   # EV +14%, pasa suelo: apuesta y gana
        _pred(0.60, 1, cuota=1.90),   # apuesta y pierde
        _pred(0.90, 5, cuota=1.60),   # bajo suelo 1,70: no apuesta
        _pred(0.50, 5, cuota=1.90),   # EV -5%: no apuesta
    ]
    sim = simular(preds, "cuota_maxc", ev_minimo=0.05)
    assert sim["n"] == 2
    assert abs(sim["beneficio"] - (-0.10)) < 1e-9
    assert sim["drawdown"] >= 1.0


def test_ic_bootstrap():
    lo, hi = ic_bootstrap([0.9, -1.0] * 100)
    assert lo < -0.05 < hi


def _partido(dia, local, visitante, gl, gv):
    return {
        "liga": "PL", "temporada": "2425",
        "fecha": date(2024, 8, 1) + timedelta(days=dia),
        "local": local, "visitante": visitante,
        "goles_l": gl, "goles_v": gv,
        "hs": 12, "as": 9, "hst": 5, "ast": 3,
        "cuota_max": None, "cuota_max_u": None, "cuota_maxc": 1.9,
        "cuota_maxc_u": 1.9, "cuota_avgc": None, "cuota_avgc_u": None,
        "cuota_pc": None, "cuota_pc_u": None,
    }


def test_walk_forward_sin_fuga():
    # 40 partidos previos idénticos + uno objetivo; cambiar el resultado
    # del objetivo no debe cambiar su predicción.
    base = [_partido(i, "A", "B", 2, 1) for i in range(40)]
    objetivo_gana = _partido(100, "A", "B", 5, 0)
    objetivo_pierde = _partido(100, "A", "B", 0, 0)
    pred1 = predecir(base + [objetivo_gana], Params())[-1]
    pred2 = predecir(base + [objetivo_pierde], Params())[-1]
    assert pred1["probs"] == pred2["probs"]
    # Y un partido futuro no altera predicciones pasadas.
    futuro = _partido(200, "A", "B", 9, 9)
    pred3 = predecir(base + [objetivo_gana, futuro], Params())
    assert pred3[-2]["probs"] == pred1["probs"]

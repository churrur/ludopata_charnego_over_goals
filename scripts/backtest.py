#!/usr/bin/env python3
"""Backtest walk-forward de «El Chivato del Over» (fase 2).

Replica la lógica de scripts/analizar_overs.py sin fuga de datos: la
predicción de cada partido usa solo partidos de la misma liga y temporada
con fecha estrictamente anterior. Datos: CSV de football-data.co.uk
(descarga directa con caché local; cero llamadas a football-data.org y a
OddsPapi).

Hallazgo previo: los CSV de las 8 ligas europeas NO traen columnas HxG/AxG,
así que en producción el modelo va en modo tiros (csv_tiros), no xG nativo.
El Brasileirão no está en CSV_LIGAS: producción usa solo goles; aquí se
backtestea igual (calibración, sin cuotas Over: su CSV solo trae 1X2).

Desviaciones respecto a producción (documentadas en docs/backtest.md):
- La escala de tiros se calcula solo con partidos anteriores (en producción
  se calcula con los partidos ya jugados de la temporada: equivalente).
- Equipo sin partidos previos: entra con el prior de liga dentro del modo
  tiros; en producción, si un equipo no empareja en el CSV, se cae a goles.
- Se predicen todos los partidos con al menos MIN_PREVIOS partidos de liga
  previos en la temporada (producción predice también a principio de
  temporada, con prior casi puro: eso se mide aparte si se quiere).

Uso:
    python scripts/backtest.py                 # informe completo (markdown)
    python scripts/backtest.py --sin-sensibilidad
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

LIGAS_CSV: dict[str, str] = {  # código app -> slug football-data.co.uk
    "PL": "E0", "ELC": "E1", "PD": "SP1", "SA": "I1",
    "BL1": "D1", "FL1": "F1", "DED": "N1", "PPL": "P1",
}
TEMPORADAS = ["2324", "2425", "2526"]  # completas a fecha del análisis
TEMPORADAS_BRA = ["2023", "2024", "2025"]  # calendario anual
MIN_PREVIOS = 30  # partidos de liga previos para predecir (evita prior puro)
CUOTAS_MINIMAS = {"over_1_5": 1.40, "over_2_5": 1.70, "over_3_5": 2.20}
LINEAS = {"over_1_5": 2, "over_2_5": 3, "over_3_5": 4}  # goles mínimos


@dataclass(frozen=True)
class Params:
    """Pesos del modelo; por defecto, los de producción (analizar_overs.py)."""

    peso_tiros: float = 0.55       # PESO_XG_TIROS
    prior: float = 4.0             # PRIOR_PARTIDOS
    peso_casa_fuera: float = 0.55  # PESO_CASA_FUERA (global = 1 - esto)
    exponente: float = 0.92        # EXPONENTE_AMORTIGUACION
    decaimiento: float = 0.0045    # DECAIMIENTO_DIARIO
    rho: float = -0.11             # RHO_DIXON_COLES


# --------------------------------------------------------------------------
# Descarga con caché
# --------------------------------------------------------------------------

def descargar(url: str, cache_dir: Path, nombre: str) -> str:
    ruta = cache_dir / nombre
    if ruta.exists():
        return ruta.read_text(encoding="utf-8-sig", errors="replace")
    cache_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        texto = resp.read().decode("utf-8-sig", errors="replace")
    ruta.write_text(texto, encoding="utf-8")
    return texto


def _f(valor: Any) -> float | None:
    try:
        num = float(str(valor).strip())
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _fecha(raw: str | None) -> date | None:
    if not raw:
        return None
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    return None


def cargar_partidos(cache_dir: Path) -> list[dict[str, Any]]:
    """Partidos jugados de las 9 ligas, con cuotas Over 2.5 si existen."""
    partidos: list[dict[str, Any]] = []
    for temporada in TEMPORADAS:
        for liga, slug in LIGAS_CSV.items():
            texto = descargar(
                f"https://www.football-data.co.uk/mmz4281/{temporada}/{slug}.csv",
                cache_dir, f"{temporada}_{slug}.csv",
            )
            for row in csv.DictReader(io.StringIO(texto)):
                fthg, ftag = _f(row.get("FTHG")), _f(row.get("FTAG"))
                fecha = _fecha(row.get("Date"))
                if fthg is None or ftag is None or fecha is None:
                    continue
                partidos.append({
                    "liga": liga, "temporada": temporada, "fecha": fecha,
                    "local": (row.get("HomeTeam") or "").strip(),
                    "visitante": (row.get("AwayTeam") or "").strip(),
                    "goles_l": fthg, "goles_v": ftag,
                    "hs": _f(row.get("HS")), "as": _f(row.get("AS")),
                    "hst": _f(row.get("HST")), "ast": _f(row.get("AST")),
                    # Cuotas Over/Under 2.5: apertura y cierre, mejor y media
                    "cuota_max": _f(row.get("Max>2.5")), "cuota_max_u": _f(row.get("Max<2.5")),
                    "cuota_maxc": _f(row.get("MaxC>2.5")), "cuota_maxc_u": _f(row.get("MaxC<2.5")),
                    "cuota_avgc": _f(row.get("AvgC>2.5")), "cuota_avgc_u": _f(row.get("AvgC<2.5")),
                    "cuota_pc": _f(row.get("PC>2.5")), "cuota_pc_u": _f(row.get("PC<2.5")),
                })
    texto = descargar("https://www.football-data.co.uk/new/BRA.csv",
                      cache_dir, "BRA.csv")
    for row in csv.DictReader(io.StringIO(texto)):
        if (row.get("Season") or "").strip() not in TEMPORADAS_BRA:
            continue
        hg, ag = _f(row.get("HG")), _f(row.get("AG"))
        fecha = _fecha(row.get("Date"))
        if hg is None or ag is None or fecha is None:
            continue
        partidos.append({
            "liga": "BSA", "temporada": row["Season"].strip(), "fecha": fecha,
            "local": (row.get("Home") or "").strip(),
            "visitante": (row.get("Away") or "").strip(),
            "goles_l": hg, "goles_v": ag,
            "hs": None, "as": None, "hst": None, "ast": None,
            "cuota_max": None, "cuota_max_u": None, "cuota_maxc": None,
            "cuota_maxc_u": None, "cuota_avgc": None, "cuota_avgc_u": None,
            "cuota_pc": None, "cuota_pc_u": None,
        })
    partidos.sort(key=lambda p: (p["liga"], p["temporada"], p["fecha"]))
    return partidos


# --------------------------------------------------------------------------
# Modelo (réplica de analizar_overs.py)
# --------------------------------------------------------------------------

def _peligro(tiros: float | None, a_puerta: float | None) -> float | None:
    if tiros is None or a_puerta is None:
        return None
    return 0.30 * a_puerta + 0.06 * max(0.0, tiros - a_puerta)


class EstadoLiga:
    """Agregados ponderados por time-decay de una liga-temporada.

    Guarda por separado goles y peligro de tiros para poder aplicar la
    escala de tiros vigente en la fecha de predicción, como producción.
    """

    def __init__(self, params: Params) -> None:
        self.params = params
        self.fecha_ref: date | None = None
        self.n = 0
        self.con_tiros = 0
        # sumas sin ponderar para la escala de tiros
        self.suma_goles_l = self.suma_goles_v = 0.0
        self.suma_pel_l = self.suma_pel_v = 0.0
        # agregados ponderados de liga: [peso, goles_l, pel_l, goles_v, pel_v]
        self.liga = [0.0] * 5
        # equipo -> {pj_local, gol_gf_local, pel_gf_local, gol_gc_local, ...}
        self.equipos: dict[str, dict[str, float]] = defaultdict(
            lambda: defaultdict(float))

    def _avanzar_a(self, fecha: date) -> None:
        if self.fecha_ref is None:
            self.fecha_ref = fecha
            return
        dias = (fecha - self.fecha_ref).days
        if dias > 0 and self.params.decaimiento > 0:
            factor = math.exp(-self.params.decaimiento * dias)
            self.liga = [x * factor for x in self.liga]
            for est in self.equipos.values():
                for k in est:
                    est[k] *= factor
        self.fecha_ref = fecha

    def registrar(self, p: dict[str, Any]) -> None:
        self._avanzar_a(p["fecha"])
        pel_l = _peligro(p["hs"], p["hst"])
        pel_v = _peligro(p["as"], p["ast"])
        if pel_l is not None and pel_v is not None:
            self.con_tiros += 1
            self.suma_goles_l += p["goles_l"]
            self.suma_goles_v += p["goles_v"]
            self.suma_pel_l += pel_l
            self.suma_pel_v += pel_v
        pel_l = pel_l or 0.0
        pel_v = pel_v or 0.0
        self.n += 1
        self.liga[0] += 1.0
        self.liga[1] += p["goles_l"]; self.liga[2] += pel_l
        self.liga[3] += p["goles_v"]; self.liga[4] += pel_v
        loc, vis = self.equipos[p["local"]], self.equipos[p["visitante"]]
        loc["pj_local"] += 1; loc["gol_gf_local"] += p["goles_l"]
        loc["pel_gf_local"] += pel_l; loc["gol_gc_local"] += p["goles_v"]
        loc["pel_gc_local"] += pel_v
        vis["pj_vis"] += 1; vis["gol_gf_vis"] += p["goles_v"]
        vis["pel_gf_vis"] += pel_v; vis["gol_gc_vis"] += p["goles_l"]
        vis["pel_gc_vis"] += pel_l

    def _escalas(self) -> tuple[float, float, bool]:
        usar_tiros = self.n > 0 and (self.con_tiros / self.n) >= 0.70
        if not usar_tiros or self.suma_pel_l <= 0 or self.suma_pel_v <= 0:
            return 1.0, 1.0, False
        return (self.suma_goles_l / self.suma_pel_l,
                self.suma_goles_v / self.suma_pel_v, True)

    def lambdas(self, local: str, visitante: str, fecha: date) -> tuple[float, float]:
        self._avanzar_a(fecha)
        esc_l, esc_v, usar_tiros = self._escalas()
        peso = self.params.peso_tiros if usar_tiros else 0.0

        def val(gol: float, pel: float, esc: float) -> float:
            return peso * pel * esc + (1.0 - peso) * gol

        w, gl, pl, gv, pv = self.liga
        media_l = max(val(gl, pl, esc_l) / w, 0.4) if w else 1.45
        media_v = max(val(gv, pv, esc_v) / w, 0.4) if w else 1.15

        def stats(nombre: str) -> dict[str, float]:
            est = self.equipos.get(nombre, {})
            g = lambda k: est.get(k, 0.0)
            return {
                "pj_local": g("pj_local"), "pj_vis": g("pj_vis"),
                "gf_local": val(g("gol_gf_local"), g("pel_gf_local"), esc_l),
                "gc_local": val(g("gol_gc_local"), g("pel_gc_local"), esc_v),
                "gf_vis": val(g("gol_gf_vis"), g("pel_gf_vis"), esc_v),
                "gc_vis": val(g("gol_gc_vis"), g("pel_gc_vis"), esc_l),
            }

        return _lambdas_estabilizadas(
            media_l, media_v, stats(local), stats(visitante), self.params)


def _lambdas_estabilizadas(media_l, media_v, est_l, est_v, params: Params):
    """Copia de calcular_lambdas_estabilizadas con pesos parametrizados."""
    prior = params.prior
    media_global = max((media_l + media_v) / 2.0, 0.4)
    atq_l_esp = ((est_l["gf_local"] + prior * media_l) / (est_l["pj_local"] + prior)) / media_l
    def_l_esp = ((est_l["gc_local"] + prior * media_v) / (est_l["pj_local"] + prior)) / media_v
    atq_v_esp = ((est_v["gf_vis"] + prior * media_v) / (est_v["pj_vis"] + prior)) / media_v
    def_v_esp = ((est_v["gc_vis"] + prior * media_l) / (est_v["pj_vis"] + prior)) / media_l

    def glob(est, gf, gc):
        pj = est["pj_local"] + est["pj_vis"]
        atq = ((est[gf[0]] + est[gf[1]] + prior * media_global) / (pj + prior)) / media_global
        dfn = ((est[gc[0]] + est[gc[1]] + prior * media_global) / (pj + prior)) / media_global
        return atq, dfn

    atq_l_glob, def_l_glob = glob(est_l, ("gf_local", "gf_vis"), ("gc_local", "gc_vis"))
    atq_v_glob, def_v_glob = glob(est_v, ("gf_vis", "gf_local"), ("gc_vis", "gc_local"))

    pc, pg = params.peso_casa_fuera, 1.0 - params.peso_casa_fuera
    f_atq_l = pc * atq_l_esp + pg * atq_l_glob
    f_def_l = pc * def_l_esp + pg * def_l_glob
    f_atq_v = pc * atq_v_esp + pg * atq_v_glob
    f_def_v = pc * def_v_esp + pg * def_v_glob
    e = params.exponente
    lam_l = (f_atq_l ** e) * (f_def_v ** e) * media_l
    lam_v = (f_atq_v ** e) * (f_def_l ** e) * media_v
    return max(0.15, min(lam_l, 5.0)), max(0.15, min(lam_v, 5.0))


def probs_over(lam_l: float, lam_v: float, rho: float) -> dict[str, float]:
    """Poisson + Dixon-Coles, como calcular_mercados_over."""
    def pmf(k: int, lam: float) -> float:
        return math.exp(-lam) * lam ** k / math.factorial(k)

    rho_ef = max(rho, -0.85 / max(lam_l, lam_v, 1.0))
    total = 0.0
    acum = {clave: 0.0 for clave in LINEAS}
    for i in range(13):
        for j in range(13):
            if i == 0 and j == 0:
                tau = 1.0 - lam_l * lam_v * rho_ef
            elif i == 1 and j == 0:
                tau = 1.0 + lam_v * rho_ef
            elif i == 0 and j == 1:
                tau = 1.0 + lam_l * rho_ef
            elif i == 1 and j == 1:
                tau = 1.0 - rho_ef
            else:
                tau = 1.0
            p = max(0.0, pmf(i, lam_l) * pmf(j, lam_v) * tau)
            total += p
            for clave, minimo in LINEAS.items():
                if i + j >= minimo:
                    acum[clave] += p
    return {clave: acum[clave] / total for clave in LINEAS}


def predecir(partidos: list[dict[str, Any]], params: Params) -> list[dict[str, Any]]:
    """Walk-forward por liga-temporada; predice por fecha en bloque."""
    predicciones: list[dict[str, Any]] = []
    grupos: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for p in partidos:
        grupos[(p["liga"], p["temporada"])].append(p)
    for (liga, temporada), lista in sorted(grupos.items()):
        estado = EstadoLiga(params)
        por_fecha: dict[date, list[dict[str, Any]]] = defaultdict(list)
        for p in lista:
            por_fecha[p["fecha"]].append(p)
        for fecha in sorted(por_fecha):
            if estado.n >= MIN_PREVIOS:
                for p in por_fecha[fecha]:
                    lam_l, lam_v = estado.lambdas(p["local"], p["visitante"], fecha)
                    predicciones.append({
                        **p, "lam_l": lam_l, "lam_v": lam_v,
                        "probs": probs_over(lam_l, lam_v, params.rho),
                        "goles": p["goles_l"] + p["goles_v"],
                    })
            for p in por_fecha[fecha]:
                estado.registrar(p)
    predicciones.sort(key=lambda p: p["fecha"])
    return predicciones


# --------------------------------------------------------------------------
# Métricas
# --------------------------------------------------------------------------

def brier(preds: list[dict[str, Any]], clave: str) -> float:
    return sum((p["probs"][clave] - (p["goles"] >= LINEAS[clave])) ** 2
               for p in preds) / len(preds)


def logloss(preds: list[dict[str, Any]], clave: str,
            probs: list[float] | None = None) -> float:
    total = 0.0
    for i, p in enumerate(preds):
        prob = probs[i] if probs is not None else p["probs"][clave]
        prob = min(max(prob, 1e-9), 1 - 1e-9)
        y = 1.0 if p["goles"] >= LINEAS[clave] else 0.0
        total -= y * math.log(prob) + (1 - y) * math.log(1 - prob)
    return total / len(preds)


def prob_sin_margen(cuota_over: float | None, cuota_under: float | None) -> float | None:
    if not cuota_over or not cuota_under or cuota_over <= 1 or cuota_under <= 1:
        return None
    io_, iu = 1.0 / cuota_over, 1.0 / cuota_under
    return io_ / (io_ + iu)


def simular(preds: list[dict[str, Any]], campo_cuota: str,
            ev_minimo: float = 0.05, clave: str = "over_2_5",
            usar_suelo: bool = True) -> dict[str, Any]:
    """Stake plano 1u; apuesta si cuota >= suelo y EV modelo >= ev_minimo."""
    suelo = CUOTAS_MINIMAS[clave] if usar_suelo else 1.01
    apuestas = []
    for p in preds:
        cuota = p.get(campo_cuota)
        if not cuota or cuota < suelo:
            continue
        if p["probs"][clave] * cuota - 1.0 < ev_minimo:
            continue
        gana = p["goles"] >= LINEAS[clave]
        apuestas.append((p["fecha"], cuota, gana, (cuota - 1.0) if gana else -1.0))
    apuestas.sort()
    n = len(apuestas)
    beneficio = sum(a[3] for a in apuestas)
    # drawdown máximo sobre la curva de beneficio acumulado (stake plano)
    curva = pico = drawdown = 0.0
    for *_, resultado in apuestas:
        curva += resultado
        pico = max(pico, curva)
        drawdown = max(drawdown, pico - curva)
    return {
        "n": n,
        "acierto": (sum(a[2] for a in apuestas) / n) if n else 0.0,
        "cuota_media": (sum(a[1] for a in apuestas) / n) if n else 0.0,
        "beneficio": beneficio,
        "roi": (beneficio / n) if n else 0.0,  # = yield con stake plano
        "drawdown": drawdown,
        "resultados": [a[3] for a in apuestas],
    }


def simular_bank(preds: list[dict[str, Any]], campo_cuota: str = "cuota_maxc",
                 ev_minimo: float = 0.05, bank_inicial: float = 2000.0,
                 stake_plano: float = 20.0, fraccion_kelly: float = 0.25,
                 tope_kelly: float = 0.02) -> dict[str, dict[str, Any]]:
    """Bank en euros: stake plano fijo vs Kelly fraccionado con tope.

    Kelly: f = (p·cuota − 1)/(cuota − 1) con p del modelo; se apuesta
    fraccion_kelly·f del bank corriente, con tope tope_kelly del bank.
    Ojo: si p está mal calibrada, Kelly amplifica el error; el tope manda.
    """
    suelo = CUOTAS_MINIMAS["over_2_5"]
    seleccion = []
    for p in preds:
        cuota = p.get(campo_cuota)
        if not cuota or cuota < suelo:
            continue
        prob = p["probs"]["over_2_5"]
        if prob * cuota - 1.0 < ev_minimo:
            continue
        seleccion.append((p["fecha"], cuota, prob, p["goles"] >= 3))
    seleccion.sort()

    def correr(modo: str) -> dict[str, Any]:
        bank = bank_inicial
        pico = bank
        drawdown = 0.0
        apostado = 0.0
        for _, cuota, prob, gana in seleccion:
            if modo == "plano":
                stake = stake_plano
            else:
                f = (prob * cuota - 1.0) / (cuota - 1.0)
                stake = bank * min(fraccion_kelly * f, tope_kelly)
            stake = min(stake, bank)
            apostado += stake
            bank += stake * (cuota - 1.0) if gana else -stake
            pico = max(pico, bank)
            drawdown = max(drawdown, pico - bank)
            if bank <= 0:
                break
        return {"n": len(seleccion), "bank_final": bank,
                "beneficio": bank - bank_inicial, "apostado": apostado,
                "roi_apostado": (bank - bank_inicial) / apostado if apostado else 0.0,
                "drawdown_eur": drawdown}

    return {"plano": correr("plano"), "kelly": correr("kelly")}


def ic_bootstrap(resultados: list[float], semilla: int = 42,
                 repeticiones: int = 2000) -> tuple[float, float]:
    """IC 95% del ROI medio por bootstrap sobre apuestas."""
    if len(resultados) < 20:
        return (float("nan"), float("nan"))
    rng = random.Random(semilla)
    n = len(resultados)
    medias = sorted(
        sum(rng.choice(resultados) for _ in range(n)) / n
        for _ in range(repeticiones))
    return medias[int(0.025 * repeticiones)], medias[int(0.975 * repeticiones)]


def calibracion(preds: list[dict[str, Any]], clave: str) -> list[dict[str, Any]]:
    bins: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for p in preds:
        prob = p["probs"][clave]
        bins[min(int(prob * 10), 9)].append(
            (prob, 1.0 if p["goles"] >= LINEAS[clave] else 0.0))
    return [{
        "bin": f"{b / 10:.1f}–{b / 10 + 0.1:.1f}", "n": len(v),
        "predicha": sum(x[0] for x in v) / len(v),
        "real": sum(x[1] for x in v) / len(v),
    } for b, v in sorted(bins.items()) if len(v) >= 30]


# --------------------------------------------------------------------------
# Informe
# --------------------------------------------------------------------------

def _pct(x: float, dec: int = 1) -> str:
    return f"{x * 100:+.{dec}f}%" if x == x else "—"


def informe(preds: list[dict[str, Any]], sensibilidad: list[dict[str, Any]] | None) -> str:
    lineas: list[str] = []
    add = lineas.append
    add(f"Predicciones walk-forward: **{len(preds)}** partidos "
        f"({preds[0]['fecha']} → {preds[-1]['fecha']}), "
        f"mínimo {MIN_PREVIOS} partidos previos de liga-temporada.\n")

    add("## Calibración y precisión por mercado (todas las ligas)\n")
    add("| Mercado | n | Prob. media | Frecuencia real | Brier | Log-loss |")
    add("|---|---:|---:|---:|---:|---:|")
    for clave in LINEAS:
        media = sum(p["probs"][clave] for p in preds) / len(preds)
        real = sum(p["goles"] >= LINEAS[clave] for p in preds) / len(preds)
        add(f"| {clave} | {len(preds)} | {media:.3f} | {real:.3f} | "
            f"{brier(preds, clave):.4f} | {logloss(preds, clave):.4f} |")
    add("")
    for clave in LINEAS:
        add(f"Bins {clave}: " + "; ".join(
            f"{b['bin']}: pred {b['predicha']:.2f} vs real {b['real']:.2f} (n={b['n']})"
            for b in calibracion(preds, clave)) + "\n")

    add("## Por liga (Over 2.5)\n")
    add("| Liga | n | Prob. media | Real | Brier | Log-loss | Log-loss mercado cierre (AvgC sin margen) |")
    add("|---|---:|---:|---:|---:|---:|---:|")
    for liga in sorted({p["liga"] for p in preds}):
        sub = [p for p in preds if p["liga"] == liga]
        media = sum(p["probs"]["over_2_5"] for p in sub) / len(sub)
        real = sum(p["goles"] >= 3 for p in sub) / len(sub)
        con_mercado = [p for p in sub
                       if prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])]
        ll_mercado = (
            logloss(con_mercado, "over_2_5",
                    [prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])
                     for p in con_mercado]) if con_mercado else float("nan"))
        add(f"| {liga} | {len(sub)} | {media:.3f} | {real:.3f} | "
            f"{brier(sub, 'over_2_5'):.4f} | {logloss(sub, 'over_2_5'):.4f} | "
            f"{ll_mercado:.4f} (n={len(con_mercado)}) |" if con_mercado else
            f"| {liga} | {len(sub)} | {media:.3f} | {real:.3f} | "
            f"{brier(sub, 'over_2_5'):.4f} | {logloss(sub, 'over_2_5'):.4f} | sin cuotas |")
    add("")

    con_avgc = [p for p in preds if prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])]
    if con_avgc:
        ll_modelo = logloss(con_avgc, "over_2_5")
        ll_mercado = logloss(con_avgc, "over_2_5",
                             [prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])
                              for p in con_avgc])
        add(f"Over 2.5, mismos {len(con_avgc)} partidos: log-loss modelo "
            f"**{ll_modelo:.4f}** vs mercado al cierre sin margen "
            f"**{ll_mercado:.4f}** (menor = mejor).\n")
        add("Encoger el modelo hacia el mercado de cierre "
            "(p = a·modelo + (1−a)·mercado), log-loss Over 2.5:")
        for a in (1.0, 0.75, 0.5, 0.25, 0.0):
            mezcla = [a * p["probs"]["over_2_5"]
                      + (1 - a) * prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])
                      for p in con_avgc]
            add(f"- a={a:.2f}: {logloss(con_avgc, 'over_2_5', mezcla):.4f}")
        add("")

    add("## Simulación de apuestas Over 2.5 (suelo 1,70, stake plano 1u)\n")
    add("| Cuota usada | EV mín. | n | Acierto | Cuota media | Beneficio (u) | ROI/yield | IC95% ROI | Drawdown máx. (u) |")
    add("|---|---:|---:|---:|---:|---:|---:|---|---:|")
    for campo, nombre in (("cuota_max", "Max apertura"),
                          ("cuota_maxc", "Max cierre"),
                          ("cuota_avgc", "Avg cierre"),
                          ("cuota_pc", "Pinnacle cierre")):
        for ev in (0.0, 0.05, 0.10, 0.15):
            sim = simular(preds, campo, ev)
            if sim["n"] == 0:
                continue
            lo, hi = ic_bootstrap(sim["resultados"])
            add(f"| {nombre} | {ev:.0%} | {sim['n']} | {sim['acierto']:.1%} | "
                f"{sim['cuota_media']:.2f} | {sim['beneficio']:+.1f} | "
                f"{_pct(sim['roi'])} | [{_pct(lo)}, {_pct(hi)}] | {sim['drawdown']:.1f} |")
    add("")

    add("## Suelos sí/no × umbral de EV (Over 2.5, stake plano)\n")
    add("Los suelos de John (1,40/1,70/2,20) se pusieron «por poner»: "
        "esto mide si protegen o si solo recortan volumen.\n")
    add("| Cuota | Suelo 1,70 | EV mín. | n | ROI | IC95% |")
    add("|---|---|---:|---:|---:|---|")
    for campo, nombre in (("cuota_maxc", "Max cierre"), ("cuota_avgc", "Avg cierre")):
        for usar_suelo in (True, False):
            for ev in (0.0, 0.03, 0.05, 0.08, 0.10):
                sim = simular(preds, campo, ev, usar_suelo=usar_suelo)
                lo, hi = ic_bootstrap(sim["resultados"])
                add(f"| {nombre} | {'sí' if usar_suelo else 'no'} | {ev:.0%} | "
                    f"{sim['n']} | {_pct(sim['roi'])} | [{_pct(lo)}, {_pct(hi)}] |")
    add("")

    add("## ROI por banda de cuota (Max cierre, sin suelo)\n")
    add("| Banda cuota | EV>0% n | ROI | EV>5% n | ROI | IC95% | EV>10% n | ROI |")
    add("|---|---:|---:|---:|---:|---|---:|---:|")
    bandas = [(1.01, 1.40), (1.40, 1.70), (1.70, 2.00),
              (2.00, 2.20), (2.20, 2.60), (2.60, 99.0)]
    for baja, alta in bandas:
        sub = [p for p in preds if p.get("cuota_maxc")
               and baja <= p["cuota_maxc"] < alta]
        celdas = []
        for ev in (0.0, 0.05, 0.10):
            sim = simular(sub, "cuota_maxc", ev, usar_suelo=False)
            celdas.append(sim)
        lo, hi = ic_bootstrap(celdas[1]["resultados"])
        add(f"| {baja:.2f}–{alta if alta < 90 else '∞'} | {celdas[0]['n']} | "
            f"{_pct(celdas[0]['roi'])} | {celdas[1]['n']} | {_pct(celdas[1]['roi'])} | "
            f"[{_pct(lo)}, {_pct(hi)}] | {celdas[2]['n']} | {_pct(celdas[2]['roi'])} |")
    add("")

    add("## Stake con bank de 2.000 € (Max cierre, suelo 1,70)\n")
    add("Plano = 20 € fijos (1% del bank inicial). Kelly = ¼ Kelly sobre el "
        "bank corriente con tope del 2% del bank por apuesta.\n")
    add("| EV mín. | n | Plano: beneficio | Plano: drawdown | ¼ Kelly: bank final | "
        "¼ Kelly: beneficio | ¼ Kelly: drawdown |")
    add("|---:|---:|---:|---:|---:|---:|---:|")
    for ev in (0.0, 0.05, 0.10):
        res = simular_bank(preds, "cuota_maxc", ev)
        pl, ke = res["plano"], res["kelly"]
        add(f"| {ev:.0%} | {pl['n']} | {pl['beneficio']:+.0f} € | "
            f"{pl['drawdown_eur']:.0f} € | {ke['bank_final']:.0f} € | "
            f"{ke['beneficio']:+.0f} € | {ke['drawdown_eur']:.0f} € |")
    add("")

    add("## ROI por liga (Max cierre, EV ≥ 5%, suelo 1,70)\n")
    add("| Liga | n apuestas | Acierto | ROI | IC95% |")
    add("|---|---:|---:|---:|---|")
    for liga in sorted({p["liga"] for p in preds}):
        sim = simular([p for p in preds if p["liga"] == liga], "cuota_maxc", 0.05)
        if sim["n"] == 0:
            add(f"| {liga} | 0 | — | — | — |")
            continue
        lo, hi = ic_bootstrap(sim["resultados"])
        add(f"| {liga} | {sim['n']} | {sim['acierto']:.1%} | {_pct(sim['roi'])} | "
            f"[{_pct(lo)}, {_pct(hi)}] |")
    add("")

    add("## ROI por temporada (Max cierre, EV ≥ 5%)\n")
    for temporada in sorted({p["temporada"] for p in preds}):
        sim = simular([p for p in preds if p["temporada"] == temporada],
                      "cuota_maxc", 0.05)
        if sim["n"] == 0:
            continue
        lo, hi = ic_bootstrap(sim["resultados"])
        add(f"- {temporada}: n={sim['n']}, ROI {_pct(sim['roi'])} "
            f"IC95% [{_pct(lo)}, {_pct(hi)}], beneficio {sim['beneficio']:+.1f}u")
    add("")

    if sensibilidad:
        add("## Sensibilidad de pesos (uno a uno)\n")
        add("Entrenamiento = temporadas 2324+2425 (+BRA 2023+2024); "
            "validación = 2526 (+BRA 2025). Log-loss Over 2.5 y ROI Max cierre EV≥5%.\n")
        add("| Variante | Log-loss train | Log-loss validación | ROI train (n) | ROI validación (n) |")
        add("|---|---:|---:|---:|---:|")
        for s in sensibilidad:
            add(f"| {s['nombre']} | {s['ll_train']:.4f} | {s['ll_val']:.4f} | "
                f"{_pct(s['roi_train'])} ({s['n_train']}) | "
                f"{_pct(s['roi_val'])} ({s['n_val']}) |")
        add("")
    return "\n".join(lineas)


def variantes_sensibilidad() -> list[tuple[str, Params]]:
    base = Params()
    variantes: list[tuple[str, Params]] = [("producción (base)", base)]
    for v in (0.0, 0.35, 0.75):
        variantes.append((f"peso_tiros={v}", replace(base, peso_tiros=v)))
    for v in (2.0, 8.0):
        variantes.append((f"prior={v:g}", replace(base, prior=v)))
    for v in (0.85, 1.0):
        variantes.append((f"exponente={v}", replace(base, exponente=v)))
    for v in (0.0, -0.06, -0.16):
        variantes.append((f"rho={v}", replace(base, rho=v)))
    for v in (0.0, 0.009):
        variantes.append((f"decaimiento={v}", replace(base, decaimiento=v)))
    for v in (0.40, 0.70):
        variantes.append((f"peso_casa_fuera={v}", replace(base, peso_casa_fuera=v)))
    return variantes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/backtest"))
    parser.add_argument("--sin-sensibilidad", action="store_true")
    parser.add_argument("--json", type=Path, help="guardar predicciones base en JSON")
    args = parser.parse_args()

    partidos = cargar_partidos(args.cache_dir)
    preds = predecir(partidos, Params())
    if args.json:
        args.json.write_text(json.dumps(
            [{k: (str(v) if isinstance(v, date) else v)
              for k, v in p.items()} for p in preds],
            ensure_ascii=False, indent=1), encoding="utf-8")

    sensibilidad = None
    if not args.sin_sensibilidad:
        sensibilidad = []
        es_val = lambda p: p["temporada"] in ("2526", "2025")
        for nombre, params in variantes_sensibilidad():
            sub = preds if params == Params() else predecir(partidos, params)
            train = [p for p in sub if not es_val(p)]
            val = [p for p in sub if es_val(p)]
            sim_train = simular(train, "cuota_maxc", 0.05)
            sim_val = simular(val, "cuota_maxc", 0.05)
            sensibilidad.append({
                "nombre": nombre,
                "ll_train": logloss(train, "over_2_5"),
                "ll_val": logloss(val, "over_2_5"),
                "roi_train": sim_train["roi"], "n_train": sim_train["n"],
                "roi_val": sim_val["roi"], "n_val": sim_val["n"],
            })
    print(informe(preds, sensibilidad))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

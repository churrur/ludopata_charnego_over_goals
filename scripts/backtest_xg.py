#!/usr/bin/env python3
"""Experimento xG vs tiros para «El Chivato del Over» (walk-forward).

Compara, EN LOS MISMOS partidos de las 5 grandes ligas (PL, PD, SA, BL1, FL1,
temporadas 2023/24-2025/26), la línea base de producción (peligro de tiros
0,30·a puerta + 0,06·fuera, mezcla 55% tiros / 45% goles, escala a goles de
liga) contra xG real por partido sustituyendo el peligro de tiros:

  - xg55: mezcla 55% xG·0,90 / 45% goles (comparación justa, mismo peso)
  - xg65: mezcla 65% xG·0,90 / 35% goles (lo que producción pretendía con
    PESO_XG_NATIVO=0,65 y FACTOR_CALIBRACION_XG=0,90 en analizar_overs.py)
  - xg65_cal (diagnóstico): 65% xG escalado a goles de liga con datos previos
    (como se escala el peligro de tiros), en vez del factor fijo 0,90.
  - goles (referencia): solo goles, peso de señal 0.

Réplica de la lógica de scripts/backtest.py (fase 2): predicción por fecha en
bloque usando solo partidos de la misma liga-temporada con fecha estrictamente
anterior, mínimo 30 partidos previos, time-decay 0,0045/día, prior 4, mezcla
casa-fuera/global 55/45, exponente 0,92, Poisson + Dixon-Coles rho -0,11.
Solo entran partidos emparejados con xG en TODAS las variantes (también en el
historial previo), para que la comparación sea sobre el mismo universo.

Fuentes (con caché local y pausas; cero llamadas a football-data.org/OddsPapi):
  - football-data.co.uk: CSV por liga-temporada (resultados, tiros, cuotas
    Over 2.5 MaxC/AvgC). Uso privado; su aviso limita la descarga automatizada
    a como máximo dos veces por semana: no usar este script en un cron diario.
  - Understat vía xGTables: xG por partido del archivo histórico de Understat
    (2017/18-2025/26) republicado como CSV gratuitos en xgtables.io, con
    crédito a Understat. A 2026-12-20 understat.com está caído desde el
    2026-11-02 («We will come back soon», HTTP 200 sin datos) y el archivo de
    xGTables termina en 2025/26 (su 2026/27 usa Sportmonks, otro modelo, sin
    descarga): sirve para este experimento histórico, NO como fuente de
    producción futura. Understat no tiene API oficial ni licencia abierta y
    su robots.txt cerraba el sitio a agentes automatizados.

Uso:
    python backtest_xg.py                 # descarga con caché e informe md
    python backtest_xg.py --offline       # solo caché
    python backtest_xg.py --cache-dir .cache/backtest_xg
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import random
import re
import time
import unicodedata
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

LIGAS_FD = {"PL": "E0", "PD": "SP1", "SA": "I1", "BL1": "D1", "FL1": "F1"}
LIGAS_XGTABLES = {"PL": "epl", "PD": "la-liga", "SA": "serie-a",
                  "BL1": "bundesliga", "FL1": "ligue-1"}
TEMPORADAS = ["2324", "2425", "2526"]
ANIOS_UNDERSTAT = [2023, 2024, 2025]
MIN_PREVIOS = 30
SUELO = 1.70

ALIAS = {  # nombre football-data.co.uk -> nombre Understat (tras normalizar)
    "man city": "manchester city", "man united": "manchester united",
    "newcastle": "newcastle united", "nottm forest": "nottingham forest",
    "wolves": "wolverhampton wanderers",
    "ath bilbao": "athletic club", "ath madrid": "atletico madrid",
    "betis": "real betis", "celta": "celta vigo", "espanol": "espanyol",
    "sociedad": "real sociedad", "vallecano": "rayo vallecano",
    "oviedo": "real oviedo", "valladolid": "real valladolid",
    "milan": "ac milan", "parma": "parma calcio 1913",
    "dortmund": "borussia dortmund", "ein frankfurt": "eintracht frankfurt",
    "fc koln": "fc cologne", "mgladbach": "borussia m gladbach",
    "leverkusen": "bayer leverkusen", "mainz": "mainz 05",
    "stuttgart": "vfb stuttgart", "rb leipzig": "rasenballsport leipzig",
    "hamburg": "hamburger sv", "heidenheim": "fc heidenheim",
    "paris sg": "paris saint germain", "st etienne": "saint etienne",
    "clermont": "clermont foot",
}


def normalizar(nombre: str) -> str:
    s = unicodedata.normalize("NFKD", nombre or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("&", " and ").replace("'", "")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def canonico(nombre_fd: str) -> str:
    n = normalizar(nombre_fd)
    return ALIAS.get(n, n)


def _get(url: str, tries: int = 4) -> bytes:
    last: Exception | None = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (personal research; cached)",
                "Accept-Encoding": "identity",
            })
            with urllib.request.urlopen(req, timeout=90) as r:
                b = r.read()
            return gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b
        except Exception as e:
            last = e
            time.sleep(8 * (i + 1))
    raise RuntimeError(f"descarga fallida: {url}") from last


def descargar_fd(cache: Path, offline: bool) -> dict[tuple[str, str], str]:
    textos = {}
    for temporada in TEMPORADAS:
        for liga, slug in LIGAS_FD.items():
            ruta = cache / "fd" / f"{temporada}_{slug}.csv"
            if not ruta.exists():
                if offline:
                    raise FileNotFoundError(ruta)
                ruta.parent.mkdir(parents=True, exist_ok=True)
                ruta.write_bytes(_get(
                    f"https://www.football-data.co.uk/mmz4281/{temporada}/{slug}.csv"))
                time.sleep(1.0)
            textos[(liga, temporada)] = ruta.read_text(
                encoding="utf-8-sig", errors="replace")
    return textos


def descargar_xg(cache: Path, offline: bool) -> dict[tuple[str, str], list[dict]]:
    """fixtures.csv de xGTables (archivo Understat) por liga-temporada.

    Usa home_published_xg/away_published_xg (xG publicado por Understat) y
    excluye los partidos marcados totals_unreliable en el propio archivo.
    """
    idx: dict[tuple[str, str], list[dict]] = {}
    for liga, slug in LIGAS_XGTABLES.items():
        for anio in ANIOS_UNDERSTAT:
            temporada = f"{anio % 100:02d}{(anio + 1) % 100:02d}"
            ruta = cache / "xgtables" / f"{liga}_{anio}_fixtures.csv"
            if not ruta.exists():
                if offline:
                    raise FileNotFoundError(ruta)
                ruta.parent.mkdir(parents=True, exist_ok=True)
                ruta.write_bytes(_get(
                    f"https://www.xgtables.io/history/{slug}/{anio}/fixtures.csv"))
                time.sleep(1.0)
            lista = []
            for row in csv.DictReader(io.StringIO(
                    ruta.read_text(encoding="utf-8-sig", errors="replace"))):
                if (row.get("totals_unreliable") or "").strip().lower() == "true":
                    continue
                xg_l = _f(row.get("home_published_xg")) or _f(row.get("home_xg"))
                xg_v = _f(row.get("away_published_xg")) or _f(row.get("away_xg"))
                marcador = re.match(r"(\d+)-(\d+)", (row.get("score") or "").strip())
                if xg_l is None or xg_v is None or not marcador:
                    continue
                lista.append({
                    "fecha": datetime.strptime(row["date"][:10], "%Y-%m-%d").date(),
                    "local_u": row["home"], "visitante_u": row["away"],
                    "local_n": normalizar(row["home"]),
                    "visitante_n": normalizar(row["away"]),
                    "goles_l": float(marcador.group(1)),
                    "goles_v": float(marcador.group(2)),
                    "xg_l": xg_l, "xg_v": xg_v,
                })
            idx[(liga, temporada)] = lista
    return idx


def _f(v: Any) -> float | None:
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _fecha_fd(raw: str | None) -> date | None:
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime((raw or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


def cargar_fd(textos: dict[tuple[str, str], str]) -> list[dict[str, Any]]:
    partidos = []
    for (liga, temporada), texto in sorted(textos.items()):
        for row in csv.DictReader(io.StringIO(texto)):
            gl, gv, fecha = _f(row.get("FTHG")), _f(row.get("FTAG")), _fecha_fd(row.get("Date"))
            if gl is None or gv is None or fecha is None:
                continue
            partidos.append({
                "liga": liga, "temporada": temporada, "fecha": fecha,
                "local": (row.get("HomeTeam") or "").strip(),
                "visitante": (row.get("AwayTeam") or "").strip(),
                "goles_l": gl, "goles_v": gv,
                "hs": _f(row.get("HS")), "as": _f(row.get("AS")),
                "hst": _f(row.get("HST")), "ast": _f(row.get("AST")),
                "cuota_maxc": _f(row.get("MaxC>2.5")),
                "cuota_avgc": _f(row.get("AvgC>2.5")),
                "cuota_avgc_u": _f(row.get("AvgC<2.5")),
            })
    return partidos


def emparejar(partidos: list[dict], idx: dict) -> tuple[list[dict], dict]:
    usados: set[int] = set()
    por_clave: dict[tuple, list[tuple[int, dict]]] = defaultdict(list)
    for (liga, temporada), lista in idx.items():
        for m in lista:
            por_clave[(liga, temporada, m["fecha"], m["local_n"], m["visitante_n"])].append((id(m), m))
    auditoria = {"exacto": 0, "fallback": 0, "sin_emparejar": [], "alias_usados": set()}
    salida = []
    for p in partidos:
        clave = (p["liga"], p["temporada"], p["fecha"],
                 canonico(p["local"]), canonico(p["visitante"]))
        for nombre in (p["local"], p["visitante"]):
            if normalizar(nombre) in ALIAS:
                auditoria["alias_usados"].add(f"{nombre} -> {canonico(nombre)}")
        candidatos = [(i, m) for i, m in por_clave.get(clave, []) if i not in usados]
        metodo = "exacto"
        if not candidatos:
            metodo = "fallback"
            for m in idx.get((p["liga"], p["temporada"]), []):
                if id(m) in usados or abs((m["fecha"] - p["fecha"]).days) > 1:
                    continue
                if m["goles_l"] != p["goles_l"] or m["goles_v"] != p["goles_v"]:
                    continue
                if canonico(p["local"]) == m["local_n"] or canonico(p["visitante"]) == m["visitante_n"]:
                    candidatos.append((id(m), m))
            if len(candidatos) != 1:
                candidatos = []
        if not candidatos:
            auditoria["sin_emparejar"].append(
                f"{p['liga']} {p['temporada']} {p['fecha']} {p['local']}-{p['visitante']}")
            continue
        i, m = candidatos[0]
        usados.add(i)
        auditoria[metodo] += 1
        salida.append({**p, "xg_l": m["xg_l"], "xg_v": m["xg_v"],
                       "local_u": m["local_u"], "visitante_u": m["visitante_u"],
                       "metodo_match": metodo})
    auditoria["alias_usados"] = sorted(auditoria["alias_usados"])
    auditoria["xg_sin_usar"] = sum(len(v) for v in idx.values()) - len(usados)
    return salida, auditoria


def peligro_tiros(tiros: float | None, a_puerta: float | None) -> float | None:
    if tiros is None or a_puerta is None:
        return None
    return 0.30 * a_puerta + 0.06 * max(0.0, tiros - a_puerta)


VARIANTES = {  # nombre: (señal, peso, escala)  escala: liga|fija090
    "tiros55": ("tiros", 0.55, "liga"),
    "xg55": ("xg", 0.55, "fija090"),
    "xg65": ("xg", 0.65, "fija090"),
    "xg65_cal": ("xg", 0.65, "liga"),
    "goles": ("xg", 0.0, "fija090"),
}
PRIOR, PESO_CASA_FUERA, EXPONENTE, DECAIMIENTO, RHO = 4.0, 0.55, 0.92, 0.0045, -0.11


class EstadoLiga:
    def __init__(self, variante: str) -> None:
        self.senal, self.peso, self.escala = VARIANTES[variante]
        self.fecha_ref: date | None = None
        self.n = 0
        self.con_senal = 0
        self.suma_goles_l = self.suma_goles_v = 0.0
        self.suma_sen_l = self.suma_sen_v = 0.0
        self.liga = [0.0] * 5
        self.equipos: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))

    def _senal(self, p: dict) -> tuple[float | None, float | None]:
        if self.senal == "tiros":
            return peligro_tiros(p["hs"], p["hst"]), peligro_tiros(p["as"], p["ast"])
        return p["xg_l"], p["xg_v"]

    def _avanzar_a(self, fecha: date) -> None:
        if self.fecha_ref is None:
            self.fecha_ref = fecha
            return
        dias = (fecha - self.fecha_ref).days
        if dias > 0:
            f = math.exp(-DECAIMIENTO * dias)
            self.liga = [x * f for x in self.liga]
            for est in self.equipos.values():
                for k in est:
                    est[k] *= f
        self.fecha_ref = fecha

    def registrar(self, p: dict) -> None:
        self._avanzar_a(p["fecha"])
        sen_l, sen_v = self._senal(p)
        if sen_l is not None and sen_v is not None:
            self.con_senal += 1
            self.suma_goles_l += p["goles_l"]; self.suma_goles_v += p["goles_v"]
            self.suma_sen_l += sen_l; self.suma_sen_v += sen_v
        sen_l, sen_v = sen_l or 0.0, sen_v or 0.0
        self.n += 1
        self.liga[0] += 1.0
        self.liga[1] += p["goles_l"]; self.liga[2] += sen_l
        self.liga[3] += p["goles_v"]; self.liga[4] += sen_v
        loc, vis = self.equipos[p["local"]], self.equipos[p["visitante"]]
        loc["pj_local"] += 1; loc["gol_gf_local"] += p["goles_l"]
        loc["sen_gf_local"] += sen_l; loc["gol_gc_local"] += p["goles_v"]
        loc["sen_gc_local"] += sen_v
        vis["pj_vis"] += 1; vis["gol_gf_vis"] += p["goles_v"]
        vis["sen_gf_vis"] += sen_v; vis["gol_gc_vis"] += p["goles_l"]
        vis["sen_gc_vis"] += sen_l

    def _escalas(self) -> tuple[float, float, bool]:
        usar = self.n > 0 and (self.con_senal / self.n) >= 0.70
        if not usar:
            return 1.0, 1.0, False
        if self.escala == "fija090":
            return 0.90, 0.90, True
        if self.suma_sen_l <= 0 or self.suma_sen_v <= 0:
            return 1.0, 1.0, False
        return self.suma_goles_l / self.suma_sen_l, self.suma_goles_v / self.suma_sen_v, True

    def lambdas(self, local: str, visitante: str, fecha: date) -> tuple[float, float]:
        self._avanzar_a(fecha)
        esc_l, esc_v, usar = self._escalas()
        peso = self.peso if usar else 0.0

        def val(gol: float, sen: float, esc: float) -> float:
            return peso * sen * esc + (1.0 - peso) * gol

        w, gl, sl, gv, sv = self.liga
        media_l = max(val(gl, sl, esc_l) / w, 0.4) if w else 1.45
        media_v = max(val(gv, sv, esc_v) / w, 0.4) if w else 1.15

        def stats(nombre: str) -> dict[str, float]:
            est = self.equipos.get(nombre, {})
            g = lambda k: est.get(k, 0.0)  # noqa: E731
            return {
                "pj_local": g("pj_local"), "pj_vis": g("pj_vis"),
                "gf_local": val(g("gol_gf_local"), g("sen_gf_local"), esc_l),
                "gc_local": val(g("gol_gc_local"), g("sen_gc_local"), esc_v),
                "gf_vis": val(g("gol_gf_vis"), g("sen_gf_vis"), esc_v),
                "gc_vis": val(g("gol_gc_vis"), g("sen_gc_vis"), esc_l),
            }

        return _lambdas(media_l, media_v, stats(local), stats(visitante))


def _lambdas(media_l, media_v, est_l, est_v):
    media_global = max((media_l + media_v) / 2.0, 0.4)
    atq_l = ((est_l["gf_local"] + PRIOR * media_l) / (est_l["pj_local"] + PRIOR)) / media_l
    def_l = ((est_l["gc_local"] + PRIOR * media_v) / (est_l["pj_local"] + PRIOR)) / media_v
    atq_v = ((est_v["gf_vis"] + PRIOR * media_v) / (est_v["pj_vis"] + PRIOR)) / media_v
    def_v = ((est_v["gc_vis"] + PRIOR * media_l) / (est_v["pj_vis"] + PRIOR)) / media_l

    def glob(est, gf, gc):
        pj = est["pj_local"] + est["pj_vis"]
        return (((est[gf[0]] + est[gf[1]] + PRIOR * media_global) / (pj + PRIOR)) / media_global,
                ((est[gc[0]] + est[gc[1]] + PRIOR * media_global) / (pj + PRIOR)) / media_global)

    atq_l_g, def_l_g = glob(est_l, ("gf_local", "gf_vis"), ("gc_local", "gc_vis"))
    atq_v_g, def_v_g = glob(est_v, ("gf_vis", "gf_local"), ("gc_vis", "gc_local"))
    pc, pg = PESO_CASA_FUERA, 1.0 - PESO_CASA_FUERA
    lam_l = ((pc * atq_l + pg * atq_l_g) ** EXPONENTE) * ((pc * def_v + pg * def_v_g) ** EXPONENTE) * media_l
    lam_v = ((pc * atq_v + pg * atq_v_g) ** EXPONENTE) * ((pc * def_l + pg * def_l_g) ** EXPONENTE) * media_v
    return max(0.15, min(lam_l, 5.0)), max(0.15, min(lam_v, 5.0))


def prob_over25(lam_l: float, lam_v: float) -> float:
    def pmf(k: int, lam: float) -> float:
        return math.exp(-lam) * lam ** k / math.factorial(k)
    rho = max(RHO, -0.85 / max(lam_l, lam_v, 1.0))
    total = acum = 0.0
    for i in range(13):
        for j in range(13):
            tau = (1.0 - lam_l * lam_v * rho if (i, j) == (0, 0) else
                   1.0 + lam_v * rho if (i, j) == (1, 0) else
                   1.0 + lam_l * rho if (i, j) == (0, 1) else
                   1.0 - rho if (i, j) == (1, 1) else 1.0)
            p = max(0.0, pmf(i, lam_l) * pmf(j, lam_v) * tau)
            total += p
            if i + j >= 3:
                acum += p
    return acum / total


def predecir(partidos: list[dict]) -> list[dict]:
    grupos: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for p in partidos:
        grupos[(p["liga"], p["temporada"])].append(p)
    preds = []
    for (liga, temporada), lista in sorted(grupos.items()):
        estados = {v: EstadoLiga(v) for v in VARIANTES}
        por_fecha: dict[date, list[dict]] = defaultdict(list)
        for p in lista:
            por_fecha[p["fecha"]].append(p)
        for fecha in sorted(por_fecha):
            if estados["tiros55"].n >= MIN_PREVIOS:
                for p in por_fecha[fecha]:
                    fila = {**p, "goles": p["goles_l"] + p["goles_v"],
                            "over25": 1.0 if p["goles_l"] + p["goles_v"] >= 3 else 0.0,
                            "probs": {}}
                    for v, est in estados.items():
                        lam_l, lam_v = est.lambdas(p["local"], p["visitante"], fecha)
                        fila["probs"][v] = prob_over25(lam_l, lam_v)
                    preds.append(fila)
            for p in por_fecha[fecha]:
                for est in estados.values():
                    est.registrar(p)
    preds.sort(key=lambda p: (p["fecha"], p["liga"]))
    return preds


def _ll_uno(prob: float, y: float) -> float:
    prob = min(max(prob, 1e-9), 1 - 1e-9)
    return -(y * math.log(prob) + (1 - y) * math.log(1 - prob))


def metricas(preds: list[dict], variante: str) -> dict:
    n = len(preds)
    return {
        "n": n,
        "prob_media": sum(p["probs"][variante] for p in preds) / n,
        "frecuencia": sum(p["over25"] for p in preds) / n,
        "logloss": sum(_ll_uno(p["probs"][variante], p["over25"]) for p in preds) / n,
        "brier": sum((p["probs"][variante] - p["over25"]) ** 2 for p in preds) / n,
    }


def prob_sin_margen(over: float | None, under: float | None) -> float | None:
    if not over or not under or over <= 1 or under <= 1:
        return None
    io_, iu = 1.0 / over, 1.0 / under
    return io_ / (io_ + iu)


def simular(preds: list[dict], variante: str, campo: str, ev_min: float = 0.05) -> dict:
    resultados, cuotas, aciertos = [], [], 0
    for p in preds:
        cuota = p.get(campo)
        if not cuota or cuota < SUELO:
            continue
        if p["probs"][variante] * cuota - 1.0 < ev_min:
            continue
        gana = p["over25"] == 1.0
        aciertos += gana
        cuotas.append(cuota)
        resultados.append(cuota - 1.0 if gana else -1.0)
    n = len(resultados)
    return {"n": n, "acierto": aciertos / n if n else 0.0,
            "cuota_media": sum(cuotas) / n if n else 0.0,
            "beneficio": sum(resultados), "roi": sum(resultados) / n if n else 0.0,
            "resultados": resultados}


def ic_bootstrap(valores: list[float], semilla: int = 42, rep: int = 2000) -> tuple[float, float]:
    if len(valores) < 20:
        return float("nan"), float("nan")
    rng = random.Random(semilla)
    n = len(valores)
    medias = sorted(sum(rng.choices(valores, k=n)) / n for _ in range(rep))
    return medias[int(0.025 * rep)], medias[int(0.975 * rep)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-dir", default="/tmp/xg_exp/cache")
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    cache = Path(args.cache_dir)

    fd = cargar_fd(descargar_fd(cache, args.offline))
    idx = descargar_xg(cache, args.offline)
    partidos, auditoria = emparejar(fd, idx)
    preds = predecir(partidos)

    total_fd, total_xg = len(fd), sum(len(v) for v in idx.values())
    print(f"FD partidos: {total_fd}; Understat con xG: {total_xg}; "
          f"emparejados: {len(partidos)} ({len(partidos)/total_fd:.2%} de FD; "
          f"exacto {auditoria['exacto']}, fallback {auditoria['fallback']}, "
          f"xG sin usar {auditoria['xg_sin_usar']})")
    for liga in LIGAS_FD:
        for temporada in TEMPORADAS:
            n_fd = sum(1 for p in fd if p["liga"] == liga and p["temporada"] == temporada)
            n_m = sum(1 for p in partidos if p["liga"] == liga and p["temporada"] == temporada)
            print(f"  {liga} {temporada}: FD {n_fd}, Understat {len(idx[(liga, temporada)])}, emparejados {n_m}")
    print("Sin emparejar:", auditoria["sin_emparejar"] or "ninguno")
    print("Alias usados:", "; ".join(auditoria["alias_usados"]))
    print(f"\nPredicciones walk-forward (mismos partidos, >={MIN_PREVIOS} previos): "
          f"{len(preds)} ({preds[0]['fecha']} a {preds[-1]['fecha']})")

    print("\nGoles/xG Understat por liga-temporada:")
    for liga in LIGAS_FD:
        fila = []
        for temporada in TEMPORADAS:
            sub = [p for p in partidos if p["liga"] == liga and p["temporada"] == temporada]
            goles = sum(p["goles_l"] + p["goles_v"] for p in sub)
            xg = sum(p["xg_l"] + p["xg_v"] for p in sub)
            fila.append(f"{temporada}: {goles/xg:.3f} (xg/p {xg/len(sub):.2f}, goles/p {goles/len(sub):.2f})")
        print(f"  {liga}: " + " | ".join(fila))
    goles = sum(p["goles_l"] + p["goles_v"] for p in partidos)
    xg = sum(p["xg_l"] + p["xg_v"] for p in partidos)
    print(f"  TOTAL goles/xG = {goles/xg:.4f}")

    print("\n| Variante | n | Prob media | Frec real | Log-loss | Brier | Δlogloss vs tiros55 [IC95% pareado] |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    base_ll = [_ll_uno(p["probs"]["tiros55"], p["over25"]) for p in preds]
    resumen: dict[str, Any] = {"emparejamiento": {
        "fd": total_fd, "understat": total_xg, "emparejados": len(partidos),
        "exacto": auditoria["exacto"], "fallback": auditoria["fallback"],
        "sin_emparejar": auditoria["sin_emparejar"],
        "alias": auditoria["alias_usados"]}, "variantes": {}}
    for v in VARIANTES:
        m = metricas(preds, v)
        dif = [_ll_uno(p["probs"][v], p["over25"]) - b for p, b in zip(preds, base_ll)]
        lo, hi = ic_bootstrap(dif)
        print(f"| {v} | {m['n']} | {m['prob_media']:.3f} | {m['frecuencia']:.3f} | "
              f"{m['logloss']:.4f} | {m['brier']:.4f} | {sum(dif)/len(dif):+.4f} [{lo:+.4f}, {hi:+.4f}] |")
        resumen["variantes"][v] = {**m, "delta_logloss_vs_tiros": sum(dif) / len(dif),
                                   "delta_ic95": [lo, hi]}

    con_mercado = [p for p in preds if prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])]
    ll_mercado = sum(_ll_uno(prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"]), p["over25"])
                     for p in con_mercado) / len(con_mercado)
    print(f"\nMercado AvgC sin margen, mismos {len(con_mercado)} partidos: log-loss {ll_mercado:.4f}")
    for v in VARIANTES:
        ll = sum(_ll_uno(p["probs"][v], p["over25"]) for p in con_mercado) / len(con_mercado)
        encogido = []
        for a in (1.0, 0.5, 0.25, 0.0):
            mezcla = [a * p["probs"][v] + (1 - a) * prob_sin_margen(p["cuota_avgc"], p["cuota_avgc_u"])
                      for p in con_mercado]
            encogido.append(f"a={a}: {sum(_ll_uno(x, p['over25']) for x, p in zip(mezcla, con_mercado))/len(con_mercado):.4f}")
        print(f"  {v}: log-loss {ll:.4f}; encoger a mercado " + ", ".join(encogido))
        resumen["variantes"][v]["logloss_mismos_mercado"] = ll
    resumen["mercado"] = {"n": len(con_mercado), "logloss_avgc_sin_margen": ll_mercado}

    print("\nROI Over 2.5, suelo 1,70, stake plano 1u:")
    print("| Variante | Cuota | EV mín | n | Acierto | Cuota media | ROI | IC95% |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for v in VARIANTES:
        for campo, nombre in (("cuota_maxc", "MaxC"), ("cuota_avgc", "AvgC")):
            for ev in (0.0, 0.05, 0.10):
                s = simular(preds, v, campo, ev)
                lo, hi = ic_bootstrap(s["resultados"])
                print(f"| {v} | {nombre} | {ev:.0%} | {s['n']} | {s['acierto']:.1%} | "
                      f"{s['cuota_media']:.2f} | {s['roi']*100:+.1f}% | [{lo*100:+.1f}%, {hi*100:+.1f}%] |")
                resumen["variantes"][v][f"roi_{nombre}_ev{int(ev*100)}"] = {
                    k: s[k] for k in ("n", "acierto", "cuota_media", "beneficio", "roi")}
                resumen["variantes"][v][f"roi_{nombre}_ev{int(ev*100)}"]["ic95"] = [lo, hi]

    print("\nLog-loss por liga y por temporada:")
    for liga in LIGAS_FD:
        sub = [p for p in preds if p["liga"] == liga]
        print(f"  {liga} n={len(sub)}: " + " | ".join(
            f"{v} {metricas(sub, v)['logloss']:.4f}" for v in VARIANTES))
    for temporada in TEMPORADAS:
        sub = [p for p in preds if p["temporada"] == temporada]
        print(f"  {temporada} n={len(sub)}: " + " | ".join(
            f"{v} {metricas(sub, v)['logloss']:.4f}" for v in VARIANTES))
    print("\nROI MaxC/AvgC EV>=5% por liga / temporada:")
    for liga in LIGAS_FD:
        sub = [p for p in preds if p["liga"] == liga]
        print(f"  {liga}: " + " | ".join(
            f"{v} MaxC {simular(sub, v, 'cuota_maxc')['roi']*100:+.1f}% (n={simular(sub, v, 'cuota_maxc')['n']})"
            f" AvgC {simular(sub, v, 'cuota_avgc')['roi']*100:+.1f}% (n={simular(sub, v, 'cuota_avgc')['n']})"
            for v in ("tiros55", "xg55", "xg65")))
    for temporada in TEMPORADAS:
        sub = [p for p in preds if p["temporada"] == temporada]
        print(f"  {temporada}: " + " | ".join(
            f"{v} MaxC {simular(sub, v, 'cuota_maxc')['roi']*100:+.1f}% (n={simular(sub, v, 'cuota_maxc')['n']})"
            f" AvgC {simular(sub, v, 'cuota_avgc')['roi']*100:+.1f}% (n={simular(sub, v, 'cuota_avgc')['n']})"
            for v in ("tiros55", "xg55", "xg65")))

    (cache / "results_xg.json").write_text(json.dumps(resumen, indent=2, default=str))
    with open(cache / "predicciones_xg.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["liga", "temporada", "fecha", "local", "visitante", "goles",
                    "over25", "cuota_maxc", "cuota_avgc"] + [f"p_{v}" for v in VARIANTES])
        for p in preds:
            w.writerow([p["liga"], p["temporada"], p["fecha"], p["local"], p["visitante"],
                        p["goles"], p["over25"], p["cuota_maxc"], p["cuota_avgc"]]
                       + [round(p["probs"][v], 6) for v in VARIANTES])
    print(f"\nGuardado: {cache/'results_xg.json'} y {cache/'predicciones_xg.csv'}")


if __name__ == "__main__":
    main()

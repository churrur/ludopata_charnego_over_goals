#!/usr/bin/env python3
"""Analizador de partidos Over: CSVs football-data.co.uk (xG/tiros) + Time-Decay + Dixon-Coles."""

from __future__ import annotations

import csv
import difflib
import io
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

# ==============================================================================
# CONFIGURACIÓN
# ==============================================================================
API_BASE_URL = "https://api.football-data.org/v4"
DIAS_ADELANTE = 7

# Estabilización del modelo + decaimiento temporal (Time-Decay)
PRIOR_PARTIDOS = 4.0
PESO_CASA_FUERA = 0.55
PESO_GLOBAL = 0.45
EXPONENTE_AMORTIGUACION = 0.92
DECAIMIENTO_DIARIO = 0.0045  # Semivida ~154 días: prima forma reciente sin perder muestra

# Pesos y calibración de football-data.co.uk (xG nativo o tiros) frente a goles reales
FACTOR_CALIBRACION_XG = 0.90  # Corrige la ligera sobreestimación (~10%) del xG bruto frente a goles
PESO_XG_NATIVO = 0.65
PESO_XG_TIROS = 0.55

# Matriz de Poisson + corrección de Dixon-Coles en marcadores bajos (0-0, 1-0, 0-1, 1-1)
MAX_GOLES_POISSON = 12
RHO_DIXON_COLES = -0.11
UMBRAL_EV_MINIMO = 1.05  # +5% EV mínimo

# Regla anti-chiquicuotas: suelos mínimos obligatorios por mercado
CUOTAS_MINIMAS: dict[str, float] = {
    "over_1_5": 1.40,
    "over_2_5": 1.70,
    "over_3_5": 2.20,
}
FACTOR_CHIQUICUOTA = 0.88

# Pausa estricta para respetar el límite gratuito de 10 peticiones/minuto en football-data.org
PAUSA_ENTRE_LLAMADAS_SEG = 6.5
PAUSA_RATE_LIMIT_429_SEG = 65.0
MAX_REINTENTOS_HTTP = 3

LIGAS_VALIDAS: dict[str, str] = {
    "PD": "LaLiga EA Sports",
    "PL": "Premier League",
    "SA": "Serie A",
    "BL1": "Bundesliga",
    "FL1": "Ligue 1",
    "DED": "Eredivisie",
    "PPL": "Primeira Liga",
    "ELC": "Championship",
    "BSA": "Brasileirão Série A",
}

# Códigos de CSV en https://www.football-data.co.uk/mmz4281/<temporada>/<codigo>.csv
CSV_LIGAS: dict[str, str] = {
    "PL": "E0",
    "ELC": "E1",
    "PD": "SP1",
    "SA": "I1",
    "BL1": "D1",
    "FL1": "F1",
    "DED": "N1",
    "PPL": "P1",
}

# Alias frecuentes entre football-data.org y football-data.co.uk
ALIAS_EQUIPOS: dict[str, str] = {
    # Premier & Championship
    "man city": "man city",
    "manchester city": "man city",
    "man united": "man united",
    "man utd": "man united",
    "manchester united": "man united",
    "spurs": "tottenham",
    "tottenham hotspur": "tottenham",
    "wolves": "wolves",
    "wolverhampton": "wolves",
    "wolverhampton wanderers": "wolves",
    "brighton hove albion": "brighton",
    "nottingham": "nott m forest",
    "nottingham forest": "nott m forest",
    "nottm forest": "nott m forest",
    "newcastle": "newcastle",
    "newcastle united": "newcastle",
    "west ham": "west ham",
    "west ham united": "west ham",
    "sheffield utd": "sheffield united",
    "sheffield wed": "sheffield weds",
    "sheffield wednesday": "sheffield weds",
    "west bromwich albion": "west brom",
    "queens park rangers": "qpr",
    "preston north end": "preston",
    "blackburn rovers": "blackburn",
    "oxford united": "oxford",
    "leeds united": "leeds",
    "leicester city": "leicester",
    "ipswich town": "ipswich",
    "norwich city": "norwich",
    "coventry city": "coventry",
    "bristol city": "bristol city",
    "stoke city": "stoke",
    "swansea city": "swansea",
    "cardiff city": "cardiff",
    "hull city": "hull",
    "derby county": "derby",
    "plymouth argyle": "plymouth",
    "luton town": "luton",
    # LaLiga
    "atleti": "ath madrid",
    "atletico": "ath madrid",
    "atletico madrid": "ath madrid",
    "atletico de madrid": "ath madrid",
    "athletic": "ath bilbao",
    "athletic bilbao": "ath bilbao",
    "athletic club": "ath bilbao",
    "barca": "barcelona",
    "real betis": "betis",
    "celta vigo": "celta",
    "celta de vigo": "celta",
    "deportivo alaves": "alaves",
    "espanyol": "espanol",
    "rayo vallecano": "vallecano",
    "real sociedad": "sociedad",
    "real valladolid": "valladolid",
    "real madrid": "real madrid",
    "real oviedo": "oviedo",
    # Serie A
    "internazionale": "inter",
    "internazionale milano": "inter",
    "ac milan": "milan",
    "hellas verona": "verona",
    "como 1907": "como",
    # Bundesliga
    "bayern": "bayern munich",
    "bayern munchen": "bayern munich",
    "borussia dortmund": "dortmund",
    "rasenballsport leipzig": "rb leipzig",
    "leipzig": "rb leipzig",
    "bayer leverkusen": "leverkusen",
    "bayer 04 leverkusen": "leverkusen",
    "gladbach": "m gladbach",
    "monchengladbach": "m gladbach",
    "borussia monchengladbach": "m gladbach",
    "borussia m gladbach": "m gladbach",
    "eintracht frankfurt": "ein frankfurt",
    "frankfurt": "ein frankfurt",
    "mainz 05": "mainz",
    "cologne": "fc koln",
    "koln": "fc koln",
    "werder": "werder bremen",
    "union": "union berlin",
    "heidenheim 1846": "heidenheim",
    "holstein kiel": "holstein kiel",
    # Ligue 1
    "psg": "paris sg",
    "paris saint germain": "paris sg",
    "olympique marseille": "marseille",
    "olympique de marseille": "marseille",
    "olympique lyonnais": "lyon",
    "olympique lyon": "lyon",
    "stade rennais": "rennes",
    "stade brestois 29": "brest",
    "stade brestois": "brest",
    "stade de reims": "reims",
    "saint etienne": "st etienne",
    "rc strasbourg alsace": "strasbourg",
    "le havre": "le havre",
    # Eredivisie & Primeira Liga
    "psv": "psv eindhoven",
    "az": "az alkmaar",
    "nec": "nijmegen",
    "nec nijmegen": "nijmegen",
    "nac": "nac breda",
    "pec zwolle": "zwolle",
    "go ahead eagles": "go ahead eagles",
    "sparta": "sparta rotterdam",
    "sporting": "sp lisbon",
    "sporting cp": "sp lisbon",
    "sporting lisbon": "sp lisbon",
    "braga": "sp braga",
    "sporting braga": "sp braga",
    "vitoria": "guimaraes",
    "vitoria guimaraes": "guimaraes",
    "vitoria sc": "guimaraes",
    "estrela": "estrela",
    "estrela amadora": "estrela",
    "santa clara": "santa clara",
    "gil vicente": "gil vicente",
    "rio ave": "rio ave",
    "casa pia": "casa pia",
    "famalicao": "famalicao",
    "boavista": "boavista",
    "moreirense": "moreirense",
    "arouca": "arouca",
    "estoril": "estoril",
    "estoril praia": "estoril",
    "nacional": "nacional",
    "farense": "farense",
    "avs": "avs",
}

ESTADOS_PROXIMOS = {"SCHEDULED", "TIMED"}

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT_DIR / "data" / "partidos_hoy.json"


# ==============================================================================
# UTILIDADES DE TEXTO, FECHAS Y PARSEO
# ==============================================================================
def normalizar_nombre(nombre: str) -> str:
    """Normaliza nombres de equipos quitando acentos, puntuación y prefijos/sufijos comunes."""
    texto = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode("ascii")
    texto = texto.lower()
    texto = re.sub(r"[^a-z0-9\s]", " ", texto)
    tokens_ruido = {
        "fc", "cf", "afc", "sc", "sv", "as", "rc", "rcd", "ud", "cd", "sd",
        "ca", "ogc", "osc", "aj", "ssc", "us", "ss", "tsg", "vfl", "vfb",
        "fsv", "bsc", "tsv", "fk", "sk", "de", "club", "calcio", "sad",
        "1899", "1904", "1907", "1909", "1913", "04", "05", "98",
    }
    palabras = [p for p in texto.split() if p not in tokens_ruido]
    limpio = " ".join(palabras).strip()
    return ALIAS_EQUIPOS.get(limpio, limpio)


def parse_float(valor: Any) -> float | None:
    """Convierte a float si es un número finito válido; si no, devuelve None."""
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    try:
        num = float(texto)
        return num if math.isfinite(num) else None
    except ValueError:
        return None


def peso_temporal(fecha_partido: datetime | None, ahora_utc: datetime) -> float:
    """Calcula el peso exponencial por antigüedad del partido (Time-Decay)."""
    if fecha_partido is None:
        return 1.0
    dias = max(0.0, (ahora_utc - fecha_partido).total_seconds() / 86400.0)
    return math.exp(-DECAIMIENTO_DIARIO * dias)


def parsear_fecha_csv(raw: str | None) -> datetime | None:
    """Parsea fechas dd/mm/YYYY o dd/mm/YY de football-data.co.uk."""
    if not raw:
        return None
    texto = raw.strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def codigo_temporada_csv() -> str:
    """Devuelve el código de temporada de 4 dígitos para football-data.co.uk (ej. 2627)."""
    ahora = datetime.now(timezone.utc)
    inicio = ahora.year if ahora.month >= 8 else ahora.year - 1
    fin = inicio + 1
    return f"{inicio % 100:02d}{fin % 100:02d}"


# ==============================================================================
# CLIENTE HTTP PARA FOOTBALL-DATA.ORG
# ==============================================================================
def crear_sesion(api_key: str) -> requests.Session:
    """Crea una sesión HTTP autenticada con X-Auth-Token."""
    sesion = requests.Session()
    sesion.headers.update(
        {
            "X-Auth-Token": api_key,
            "Accept": "application/json",
            "User-Agent": "ElChivatoDelOver/1.4",
        }
    )
    return sesion


def pedir_api(
    sesion: requests.Session,
    endpoint: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Realiza una petición GET gestionando HTTP 429 y errores transitorios."""
    url = f"{API_BASE_URL}{endpoint}"
    for intento in range(1, MAX_REINTENTOS_HTTP + 1):
        try:
            resp = sesion.get(url, params=params, timeout=30)
        except requests.RequestException as exc:
            if intento == MAX_REINTENTOS_HTTP:
                raise RuntimeError(f"Error de red consultando {url}: {exc}") from exc
            print(f"[AVISO] Error de red ({exc}). Reintentando en 5s...", file=sys.stderr)
            time.sleep(5)
            continue

        if resp.status_code == 429:
            if intento == MAX_REINTENTOS_HTTP:
                raise RuntimeError(f"Rate limit HTTP 429 persistente en {url}")
            print(
                f"[RATE LIMIT] HTTP 429 en {endpoint}. Esperando {PAUSA_RATE_LIMIT_429_SEG}s...",
                file=sys.stderr,
            )
            time.sleep(PAUSA_RATE_LIMIT_429_SEG)
            continue

        if resp.status_code >= 500 and intento < MAX_REINTENTOS_HTTP:
            print(
                f"[AVISO] Error {resp.status_code} del servidor en {endpoint}. Reintentando en 5s...",
                file=sys.stderr,
            )
            time.sleep(5)
            continue

        if not resp.ok:
            raise RuntimeError(
                f"Error HTTP {resp.status_code} en {url}: {resp.text[:300]}"
            )

        return resp.json()

    raise RuntimeError(f"No se pudo completar la petición a {url}")


# ==============================================================================
# CAPA DE CSVs DE FOOTBALL-DATA.CO.UK (XG NATIVO O TIROS CALIBRADOS + TIME-DECAY)
# ==============================================================================
def obtener_stats_csv(codigo_liga: str, ahora_utc: datetime) -> dict[str, Any] | None:
    """Descarga el CSV de la temporada en football-data.co.uk y extrae señal ofensiva/defensiva."""
    slug = CSV_LIGAS.get(codigo_liga)
    if not slug:
        return None

    temporada = codigo_temporada_csv()
    url = f"https://www.football-data.co.uk/mmz4281/{temporada}/{slug}.csv"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv,text/plain,*/*",
    }

    try:
        resp = requests.get(url, headers=headers, timeout=25)
        if not resp.ok:
            print(f"  [CSV] {codigo_liga} ({slug}): HTTP {resp.status_code}, usando solo API.")
            return None
        texto = resp.content.decode("utf-8-sig", errors="replace")
        if "<html" in texto[:300].lower():
            print(f"  [CSV] {codigo_liga} ({slug}): respuesta HTML inesperada, usando solo API.")
            return None
    except Exception as exc:
        print(f"  [CSV] {codigo_liga} ({slug}): error de red ({exc}), usando solo API.")
        return None

    lector = csv.DictReader(io.StringIO(texto))
    filas_validas: list[dict[str, Any]] = []
    con_xg_nativo = 0
    con_tiros = 0

    for row in lector:
        home_raw = (row.get("HomeTeam") or "").strip()
        away_raw = (row.get("AwayTeam") or "").strip()
        fthg = parse_float(row.get("FTHG"))
        ftag = parse_float(row.get("FTAG"))
        if not home_raw or not away_raw or fthg is None or ftag is None:
            continue

        hxg = parse_float(row.get("HxG"))
        axg = parse_float(row.get("AxG"))
        hs = parse_float(row.get("HS"))
        as_ = parse_float(row.get("AS"))
        hst = parse_float(row.get("HST"))
        ast = parse_float(row.get("AST"))

        if hxg is not None and axg is not None:
            con_xg_nativo += 1
        if hs is not None and as_ is not None and hst is not None and ast is not None:
            con_tiros += 1

        filas_validas.append(
            {
                "home": normalizar_nombre(home_raw),
                "away": normalizar_nombre(away_raw),
                "fecha": parsear_fecha_csv(row.get("Date")),
                "fthg": fthg,
                "ftag": ftag,
                "hxg": hxg,
                "axg": axg,
                "hs": hs,
                "as": as_,
                "hst": hst,
                "ast": ast,
            }
        )

    total_filas = len(filas_validas)
    if total_filas < 10:
        print(f"  [CSV] {codigo_liga} ({slug}): muy pocos partidos ({total_filas}), usando solo API.")
        return None

    # Decidir señal: xG nativo (HxG/AxG) > xG proxy por tiros (HST/AST/HS/AS) > fallback
    usar_xg_nativo = (con_xg_nativo / total_filas) >= 0.70
    usar_tiros = (not usar_xg_nativo) and ((con_tiros / total_filas) >= 0.70)

    if not usar_xg_nativo and not usar_tiros:
        print(f"  [CSV] {codigo_liga} ({slug}): sin columnas de xG ni tiros, usando solo API.")
        return None

    # Si usamos tiros, calibramos el peligro bruto para que iguale los goles reales de la liga
    escala_tiros_l = 1.0
    escala_tiros_v = 1.0
    if usar_tiros:
        suma_gl = 0.0
        suma_gv = 0.0
        suma_pel_l = 0.0
        suma_pel_v = 0.0
        for f in filas_validas:
            if f["hs"] is None or f["as"] is None or f["hst"] is None or f["ast"] is None:
                continue
            pel_l = 0.30 * f["hst"] + 0.06 * max(0.0, f["hs"] - f["hst"])
            pel_v = 0.30 * f["ast"] + 0.06 * max(0.0, f["as"] - f["ast"])
            suma_gl += f["fthg"]
            suma_gv += f["ftag"]
            suma_pel_l += pel_l
            suma_pel_v += pel_v
        if suma_pel_l > 0 and suma_pel_v > 0:
            escala_tiros_l = suma_gl / suma_pel_l
            escala_tiros_v = suma_gv / suma_pel_v

    equipos: dict[str, dict[str, float]] = {}

    def asegurar_equipo(clave: str) -> dict[str, float]:
        if clave not in equipos:
            equipos[clave] = {
                "pj_local": 0.0,
                "gf_local": 0.0,
                "gc_local": 0.0,
                "pj_vis": 0.0,
                "gf_vis": 0.0,
                "gc_vis": 0.0,
            }
        return equipos[clave]

    suma_pesos = 0.0
    suma_l = 0.0
    suma_v = 0.0

    for f in filas_validas:
        w = peso_temporal(f["fecha"], ahora_utc)

        if usar_xg_nativo and f["hxg"] is not None and f["axg"] is not None:
            hxg_cal = f["hxg"] * FACTOR_CALIBRACION_XG
            axg_cal = f["axg"] * FACTOR_CALIBRACION_XG
            val_l = PESO_XG_NATIVO * hxg_cal + (1.0 - PESO_XG_NATIVO) * f["fthg"]
            val_v = PESO_XG_NATIVO * axg_cal + (1.0 - PESO_XG_NATIVO) * f["ftag"]
        elif usar_tiros and f["hs"] is not None and f["as"] is not None and f["hst"] is not None and f["ast"] is not None:
            pel_l = (0.30 * f["hst"] + 0.06 * max(0.0, f["hs"] - f["hst"])) * escala_tiros_l
            pel_v = (0.30 * f["ast"] + 0.06 * max(0.0, f["as"] - f["ast"])) * escala_tiros_v
            val_l = PESO_XG_TIROS * pel_l + (1.0 - PESO_XG_TIROS) * f["fthg"]
            val_v = PESO_XG_TIROS * pel_v + (1.0 - PESO_XG_TIROS) * f["ftag"]
        else:
            val_l = f["fthg"]
            val_v = f["ftag"]

        suma_pesos += w
        suma_l += w * val_l
        suma_v += w * val_v

        est_l = asegurar_equipo(f["home"])
        est_l["pj_local"] += w
        est_l["gf_local"] += w * val_l
        est_l["gc_local"] += w * val_v

        est_v = asegurar_equipo(f["away"])
        est_v["pj_vis"] += w
        est_v["gf_vis"] += w * val_v
        est_v["gc_vis"] += w * val_l

    if suma_pesos <= 0 or not equipos:
        return None

    modo = "csv_xg_nativo" if usar_xg_nativo else "csv_tiros"
    return {
        "modo": modo,
        "total_partidos": total_filas,
        "media_local": max(suma_l / suma_pesos, 0.4),
        "media_visitante": max(suma_v / suma_pesos, 0.4),
        "equipos": equipos,
    }


def buscar_equipo_csv(
    equipos_csv: dict[str, dict[str, float]],
    candidatos_nombre: list[str],
) -> dict[str, float] | None:
    """Empareja un equipo de football-data.org con su entrada normalizada del CSV."""
    claves = list(equipos_csv.keys())
    for raw in candidatos_nombre:
        if not raw:
            continue
        norm = normalizar_nombre(raw)
        if not norm:
            continue
        if norm in equipos_csv:
            return equipos_csv[norm]

        for ck in claves:
            if len(norm) >= 4 and (norm in ck or ck in norm):
                return equipos_csv[ck]

        cercanos = difflib.get_close_matches(norm, claves, n=1, cutoff=0.75)
        if cercanos:
            return equipos_csv[cercanos[0]]

    return None


# ==============================================================================
# MODELO DE POISSON ESTABILIZADO + DIXON-COLES
# ==============================================================================
def poisson_pmf(k: int, lam: float) -> float:
    """Probabilidad puntual de Poisson P(X = k) dado lambda."""
    if lam <= 0.0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam) * (lam**k) / math.factorial(k)


def factor_dixon_coles(i: int, j: int, lam_l: float, lam_v: float, rho: float) -> float:
    """Factor tau de Dixon-Coles para ajustar la correlación en marcadores bajos."""
    if i == 0 and j == 0:
        return 1.0 - lam_l * lam_v * rho
    if i == 1 and j == 0:
        return 1.0 + lam_v * rho
    if i == 0 and j == 1:
        return 1.0 + lam_l * rho
    if i == 1 and j == 1:
        return 1.0 - rho
    return 1.0


def calcular_estadisticas_liga(
    partidos_finalizados: list[dict[str, Any]],
    ahora_utc: datetime,
) -> dict[str, Any]:
    """Calcula medias de liga y estadísticas ponderadas por Time-Decay desde football-data.org."""
    total_partidos = 0
    suma_pesos = 0.0
    suma_goles_local = 0.0
    suma_goles_visitante = 0.0
    equipos: dict[str, dict[str, float]] = {}

    def asegurar_equipo(clave: str) -> dict[str, float]:
        if clave not in equipos:
            equipos[clave] = {
                "pj_local": 0.0,
                "gf_local": 0.0,
                "gc_local": 0.0,
                "pj_vis": 0.0,
                "gf_vis": 0.0,
                "gc_vis": 0.0,
            }
        return equipos[clave]

    for partido in partidos_finalizados:
        marcador = partido.get("score", {}).get("fullTime", {})
        goles_l = marcador.get("home")
        goles_v = marcador.get("away")
        if goles_l is None or goles_v is None:
            continue

        home_team = partido.get("homeTeam") or {}
        away_team = partido.get("awayTeam") or {}
        clave_l = str(home_team.get("id") or home_team.get("name") or "")
        clave_v = str(away_team.get("id") or away_team.get("name") or "")
        if not clave_l or not clave_v:
            continue

        fecha_str = partido.get("utcDate")
        fecha_dt = None
        if fecha_str:
            try:
                fecha_dt = datetime.fromisoformat(fecha_str.replace("Z", "+00:00"))
            except ValueError:
                fecha_dt = None

        w = peso_temporal(fecha_dt, ahora_utc)
        gl = float(goles_l)
        gv = float(goles_v)

        total_partidos += 1
        suma_pesos += w
        suma_goles_local += w * gl
        suma_goles_visitante += w * gv

        est_l = asegurar_equipo(clave_l)
        est_l["pj_local"] += w
        est_l["gf_local"] += w * gl
        est_l["gc_local"] += w * gv

        est_v = asegurar_equipo(clave_v)
        est_v["pj_vis"] += w
        est_v["gf_vis"] += w * gv
        est_v["gc_vis"] += w * gl

    if suma_pesos <= 0.0:
        media_local = 1.45
        media_visitante = 1.15
    else:
        media_local = max(suma_goles_local / suma_pesos, 0.4)
        media_visitante = max(suma_goles_visitante / suma_pesos, 0.4)

    return {
        "total_partidos": total_partidos,
        "media_local": media_local,
        "media_visitante": media_visitante,
        "equipos": equipos,
    }


def calcular_lambdas_estabilizadas(
    media_l: float,
    media_v: float,
    est_l: dict[str, float],
    est_v: dict[str, float],
    prior: float = PRIOR_PARTIDOS,
) -> tuple[float, float]:
    """Combina casa/fuera (55%) + global (45%) con prior bayesiano y exponente amortiguador."""
    media_global = max((media_l + media_v) / 2.0, 0.4)

    # 1. Fuerzas específicas casa (local) y fuera (visitante)
    atq_l_esp = ((est_l["gf_local"] + prior * media_l) / (est_l["pj_local"] + prior)) / media_l
    def_l_esp = ((est_l["gc_local"] + prior * media_v) / (est_l["pj_local"] + prior)) / media_v

    atq_v_esp = ((est_v["gf_vis"] + prior * media_v) / (est_v["pj_vis"] + prior)) / media_v
    def_v_esp = ((est_v["gc_vis"] + prior * media_l) / (est_v["pj_vis"] + prior)) / media_l

    # 2. Fuerzas globales de toda la temporada (duplica muestra efectiva)
    pj_l_tot = est_l["pj_local"] + est_l["pj_vis"]
    gf_l_tot = est_l["gf_local"] + est_l["gf_vis"]
    gc_l_tot = est_l["gc_local"] + est_l["gc_vis"]

    pj_v_tot = est_v["pj_local"] + est_v["pj_vis"]
    gf_v_tot = est_v["gf_local"] + est_v["gf_vis"]
    gc_v_tot = est_v["gc_local"] + est_v["gc_vis"]

    atq_l_glob = ((gf_l_tot + prior * media_global) / (pj_l_tot + prior)) / media_global
    def_l_glob = ((gc_l_tot + prior * media_global) / (pj_l_tot + prior)) / media_global

    atq_v_glob = ((gf_v_tot + prior * media_global) / (pj_v_tot + prior)) / media_global
    def_v_glob = ((gc_v_tot + prior * media_global) / (pj_v_tot + prior)) / media_global

    # 3. Mezcla casa/fuera + global
    fuerza_atq_l = PESO_CASA_FUERA * atq_l_esp + PESO_GLOBAL * atq_l_glob
    fuerza_def_l = PESO_CASA_FUERA * def_l_esp + PESO_GLOBAL * def_l_glob
    fuerza_atq_v = PESO_CASA_FUERA * atq_v_esp + PESO_GLOBAL * atq_v_glob
    fuerza_def_v = PESO_CASA_FUERA * def_v_esp + PESO_GLOBAL * def_v_glob

    # 4. Amortiguación del producto para evitar cuotas disparatadas
    lam_l = (fuerza_atq_l**EXPONENTE_AMORTIGUACION) * (fuerza_def_v**EXPONENTE_AMORTIGUACION) * media_l
    lam_v = (fuerza_atq_v**EXPONENTE_AMORTIGUACION) * (fuerza_def_l**EXPONENTE_AMORTIGUACION) * media_v

    return max(0.15, min(lam_l, 5.0)), max(0.15, min(lam_v, 5.0))


def estimar_lambdas(
    stats_liga: dict[str, Any],
    clave_local: str,
    clave_visitante: str,
    nombres_local: list[str],
    nombres_visitante: list[str],
    stats_csv: dict[str, Any] | None = None,
    sin_match_csv: set[str] | None = None,
) -> tuple[float, float, str]:
    """Estima lambdas usando CSV (xG nativo o tiros + goles) o fallback de goles API."""
    if stats_csv:
        csv_l = buscar_equipo_csv(stats_csv["equipos"], nombres_local)
        csv_v = buscar_equipo_csv(stats_csv["equipos"], nombres_visitante)
        if csv_l and csv_v:
            lam_l, lam_v = calcular_lambdas_estabilizadas(
                stats_csv["media_local"],
                stats_csv["media_visitante"],
                csv_l,
                csv_v,
            )
            return lam_l, lam_v, f"{stats_csv['modo']}+dixon_coles"

        if sin_match_csv is not None:
            if not csv_l and nombres_local:
                sin_match_csv.add(nombres_local[0] or nombres_local[-1])
            if not csv_v and nombres_visitante:
                sin_match_csv.add(nombres_visitante[0] or nombres_visitante[-1])

    vacio = {
        "pj_local": 0.0,
        "gf_local": 0.0,
        "gc_local": 0.0,
        "pj_vis": 0.0,
        "gf_vis": 0.0,
        "gc_vis": 0.0,
    }
    est_l = stats_liga["equipos"].get(clave_local, vacio)
    est_v = stats_liga["equipos"].get(clave_visitante, vacio)

    lam_l, lam_v = calcular_lambdas_estabilizadas(
        stats_liga["media_local"],
        stats_liga["media_visitante"],
        est_l,
        est_v,
    )
    return lam_l, lam_v, "goles_time_decay+dixon_coles"


def calcular_mercados_over(
    lambda_local: float,
    lambda_visitante: float,
    max_goles: int = MAX_GOLES_POISSON,
) -> dict[str, dict[str, Any]]:
    """Calcula Over 1.5, 2.5 y 3.5 con matriz de Poisson corregida por Dixon-Coles."""
    probs_l = [poisson_pmf(i, lambda_local) for i in range(max_goles + 1)]
    probs_v = [poisson_pmf(j, lambda_visitante) for j in range(max_goles + 1)]

    # Acotar rho para garantizar factores tau estrictamente positivos en toda la matriz
    rho_ef = max(RHO_DIXON_COLES, -0.85 / max(lambda_local, lambda_visitante, 1.0))

    suma_total = 0.0
    prob_15 = 0.0
    prob_25 = 0.0
    prob_35 = 0.0

    for i, pl in enumerate(probs_l):
        for j, pv in enumerate(probs_v):
            tau = factor_dixon_coles(i, j, lambda_local, lambda_visitante, rho_ef)
            p_marcador = max(0.0, pl * pv * tau)
            suma_total += p_marcador
            total = i + j
            if total >= 2:
                prob_15 += p_marcador
            if total >= 3:
                prob_25 += p_marcador
            if total >= 4:
                prob_35 += p_marcador

    if suma_total > 0.0:
        prob_15 /= suma_total
        prob_25 /= suma_total
        prob_35 /= suma_total

    def formatear_mercado(prob: float, clave: str) -> dict[str, Any]:
        prob_segura = max(min(prob, 0.9999), 1e-4)
        cuota_justa = round(1.0 / prob_segura, 2)
        cuota_value = round(UMBRAL_EV_MINIMO / prob_segura, 2)
        cuota_minima = CUOTAS_MINIMAS[clave]
        cuota_objetivo = round(max(cuota_value, cuota_minima), 2)
        es_chiquicuota = cuota_justa < round(cuota_minima * FACTOR_CHIQUICUOTA, 2)

        return {
            "prob": round(prob_segura, 4),
            "prob_pct": round(prob_segura * 100.0, 1),
            "cuota_justa": cuota_justa,
            "cuota_value": cuota_value,
            "cuota_minima": cuota_minima,
            "cuota_objetivo": cuota_objetivo,
            "capada_por_minimo": cuota_value < cuota_minima,
            "es_chiquicuota": es_chiquicuota,
        }

    return {
        "over_1_5": formatear_mercado(prob_15, "over_1_5"),
        "over_2_5": formatear_mercado(prob_25, "over_2_5"),
        "over_3_5": formatear_mercado(prob_35, "over_3_5"),
    }


def asignar_veredicto(prob_25_pct: float, xg_total: float, match_id: int) -> tuple[str, str]:
    """Asigna nivel y veredicto en tono charnego/lumpen de barrio."""
    frases = {
        "fuego": [
            "Festival de chicharros: aquí se reparten goles como churros en la rambla",
            "Más abierto que el portal de mi bloque: lluvia de chicharros asegurada",
            "Esto es puro rock & roll de extrarradio, los porteros ni la huelen",
        ],
        "chicha": [
            "Huele a goles, compara cuota antes de palmar la paga",
            "Tiene chicha de la buena, pero no entres a ciegas sin mirar valor",
            "Calentito pal over: si tu casa paga bien, dale sin miedo",
        ],
        "trampa": [
            "Partido trampa pa quedarte tieso: mitad callejón, mitad lotería",
            "Aquí te la juegas a cara o cruz, cuidao con el sablazo del chiringuito",
            "Ni fu ni fa, huele a empate racano si se duermen arriba",
        ],
        "cerrojo": [
            "Más aburrido que esperar el Rodalies",
            "Cerrojo de hormigón armado: aquí no mete gol ni el tato",
            "Tostón de domingo resacoso, guarda los pavos pa otra jarana",
        ],
    }

    if prob_25_pct >= 64.0 or (prob_25_pct >= 61.0 and xg_total >= 3.15):
        nivel = "fuego"
    elif prob_25_pct >= 50.0:
        nivel = "chicha"
    elif prob_25_pct >= 41.0:
        nivel = "trampa"
    else:
        nivel = "cerrojo"

    opciones = frases[nivel]
    veredicto = opciones[abs(match_id) % len(opciones)]
    return nivel, veredicto


# ==============================================================================
# FLUJO PRINCIPAL
# ==============================================================================
def obtener_partidos_proximos(sesion: requests.Session) -> list[dict[str, Any]]:
    """Descarga partidos SCHEDULED o TIMED de ligas válidas para los próximos DIAS_ADELANTE días."""
    ahora_utc = datetime.now(timezone.utc)
    limite_utc = ahora_utc + timedelta(days=DIAS_ADELANTE)

    params = {
        "dateFrom": ahora_utc.strftime("%Y-%m-%d"),
        "dateTo": (ahora_utc + timedelta(days=DIAS_ADELANTE + 1)).strftime("%Y-%m-%d"),
        "competitions": ",".join(LIGAS_VALIDAS.keys()),
    }
    data = pedir_api(sesion, "/matches", params=params)
    crudos = data.get("matches", [])

    filtrados: list[dict[str, Any]] = []
    for partido in crudos:
        estado = partido.get("status")
        codigo_liga = (partido.get("competition") or {}).get("code")
        fecha_str = partido.get("utcDate")
        if estado not in ESTADOS_PROXIMOS or codigo_liga not in LIGAS_VALIDAS or not fecha_str:
            continue

        fecha_dt = datetime.fromisoformat(fecha_str.replace("Z", "+00:00"))
        if ahora_utc - timedelta(minutes=5) <= fecha_dt <= limite_utc:
            filtrados.append(partido)

    return filtrados


def construir_payload(partidos_analizados: list[dict[str, Any]]) -> dict[str, Any]:
    """Construye el JSON de salida ordenado de mayor a menor Over 2.5."""
    ordenados = sorted(
        partidos_analizados,
        key=lambda p: (
            p["mercados"]["over_2_5"]["prob_pct"],
            p["xg"]["total"],
        ),
        reverse=True,
    )

    conteo_niveles = {"fuego": 0, "chicha": 0, "trampa": 0, "cerrojo": 0}
    total_con_csv = 0
    for p in ordenados:
        nivel = p["nivel"]
        if nivel in conteo_niveles:
            conteo_niveles[nivel] += 1
        if str(p.get("fuente_modelo", "")).startswith("csv_"):
            total_con_csv += 1

    return {
        "actualizado_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cuotas_minimas": CUOTAS_MINIMAS,
        "configuracion": {
            "dias_adelante": DIAS_ADELANTE,
            "prior_partidos": PRIOR_PARTIDOS,
            "peso_casa_fuera": PESO_CASA_FUERA,
            "peso_global": PESO_GLOBAL,
            "exponente_amortiguacion": EXPONENTE_AMORTIGUACION,
            "factor_calibracion_xg": FACTOR_CALIBRACION_XG,
            "decaimiento_diario": DECAIMIENTO_DIARIO,
            "rho_dixon_coles": RHO_DIXON_COLES,
            "max_goles_poisson": MAX_GOLES_POISSON,
            "ev_minimo_pct": round((UMBRAL_EV_MINIMO - 1.0) * 100, 1),
            "cuotas_minimas": CUOTAS_MINIMAS,
            "factor_chiquicuota": FACTOR_CHIQUICUOTA,
            "ligas": LIGAS_VALIDAS,
        },
        "resumen": {
            "total_partidos": len(ordenados),
            "total_con_csv": total_con_csv,
            "total_fuego": conteo_niveles["fuego"],
            "total_chicha": conteo_niveles["chicha"],
            "total_trampa": conteo_niveles["trampa"],
            "total_cerrojo": conteo_niveles["cerrojo"],
        },
        "partidos": ordenados,
    }


def guardar_json(payload: dict[str, Any], ruta: Path = OUTPUT_PATH) -> None:
    """Guarda el JSON en disco creando directorios si es necesario."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def main() -> int:
    api_key = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()
    if not api_key:
        print(
            "[ERROR] Falta la variable de entorno FOOTBALL_DATA_API_KEY.",
            file=sys.stderr,
        )
        return 1

    ahora_utc = datetime.now(timezone.utc)
    sesion = crear_sesion(api_key)
    print(f"Consultando partidos próximos ({DIAS_ADELANTE} días)...")
    partidos_proximos = obtener_partidos_proximos(sesion)
    print(f"Encontrados {len(partidos_proximos)} partidos próximos en ligas válidas.")

    if not partidos_proximos:
        payload_vacio = construir_payload([])
        guardar_json(payload_vacio)
        print(f"Sin partidos próximos. JSON vacío válido guardado en {OUTPUT_PATH}.")
        return 0

    ligas_activas = sorted(
        {
            partido["competition"]["code"]
            for partido in partidos_proximos
            if partido.get("competition", {}).get("code") in LIGAS_VALIDAS
        }
    )

    stats_por_liga: dict[str, dict[str, Any]] = {}
    csv_por_liga: dict[str, dict[str, Any] | None] = {}

    for codigo_liga in ligas_activas:
        print(f"Esperando {PAUSA_ENTRE_LLAMADAS_SEG}s antes de pedir historial de {codigo_liga}...")
        time.sleep(PAUSA_ENTRE_LLAMADAS_SEG)
        hist = pedir_api(
            sesion,
            f"/competitions/{codigo_liga}/matches",
            params={"status": "FINISHED"},
        )
        partidos_fin = hist.get("matches", [])
        stats_por_liga[codigo_liga] = calcular_estadisticas_liga(partidos_fin, ahora_utc)
        print(
            f"  -> {codigo_liga} ({LIGAS_VALIDAS[codigo_liga]}): "
            f"{stats_por_liga[codigo_liga]['total_partidos']} partidos finalizados."
        )

        if codigo_liga in CSV_LIGAS:
            c_stats = obtener_stats_csv(codigo_liga, ahora_utc)
            csv_por_liga[codigo_liga] = c_stats
            if c_stats:
                print(
                    f"  -> [CSV] {codigo_liga}: cargado ({c_stats['modo']}, "
                    f"{c_stats['total_partidos']} partidos, {len(c_stats['equipos'])} equipos)."
                )

    analizados: list[dict[str, Any]] = []
    con_csv = 0
    sin_match_csv: set[str] = set()

    for partido in partidos_proximos:
        codigo_liga = partido["competition"]["code"]
        stats_liga = stats_por_liga.get(codigo_liga)
        if not stats_liga:
            continue

        home = partido.get("homeTeam") or {}
        away = partido.get("awayTeam") or {}
        clave_l = str(home.get("id") or home.get("name") or "")
        clave_v = str(away.get("id") or away.get("name") or "")
        nombre_l = home.get("shortName") or home.get("name") or "Local"
        nombre_v = away.get("shortName") or away.get("name") or "Visitante"

        nombres_l = [home.get("shortName") or "", home.get("name") or ""]
        nombres_v = [away.get("shortName") or "", away.get("name") or ""]

        lam_l, lam_v, fuente_modelo = estimar_lambdas(
            stats_liga,
            clave_l,
            clave_v,
            nombres_l,
            nombres_v,
            stats_csv=csv_por_liga.get(codigo_liga),
            sin_match_csv=sin_match_csv,
        )
        if fuente_modelo.startswith("csv_"):
            con_csv += 1

        xg_total = round(lam_l + lam_v, 2)
        mercados = calcular_mercados_over(lam_l, lam_v)
        match_id = int(partido.get("id") or 0)
        nivel, veredicto = asignar_veredicto(
            mercados["over_2_5"]["prob_pct"], xg_total, match_id
        )

        analizados.append(
            {
                "id": match_id,
                "liga": {
                    "codigo": codigo_liga,
                    "nombre": LIGAS_VALIDAS[codigo_liga],
                },
                "fecha_utc": partido.get("utcDate"),
                "estado": partido.get("status"),
                "local": nombre_l,
                "visitante": nombre_v,
                "fuente_modelo": fuente_modelo,
                "xg": {
                    "local": round(lam_l, 2),
                    "visitante": round(lam_v, 2),
                    "total": xg_total,
                },
                "mercados": mercados,
                "nivel": nivel,
                "veredicto": veredicto,
            }
        )

    if sin_match_csv:
        print(f"[AVISO CSV] Equipos sin emparejar (usaron API): {sorted(sin_match_csv)}")

    payload = construir_payload(analizados)
    guardar_json(payload)
    print(
        f"Análisis completado: {len(analizados)} partidos guardados "
        f"({con_csv} con CSV xG/tiros + Dixon-Coles) en {OUTPUT_PATH}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

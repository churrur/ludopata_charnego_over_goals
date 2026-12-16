#!/usr/bin/env python3
"""Analizador de partidos Over usando Poisson estabilizado + xG real de Understat."""

from __future__ import annotations

import difflib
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

# Estabilización del modelo (Opción 1)
PRIOR_PARTIDOS = 6
PESO_CASA_FUERA = 0.55
PESO_GLOBAL = 0.45
EXPONENTE_AMORTIGUACION = 0.80

# Mezcla con xG real de Understat (Opción 2)
PESO_XG_UNDERSTAT = 0.65
PESO_GOLES_REALES = 0.35

MAX_GOLES_POISSON = 12
UMBRAL_EV_MINIMO = 1.05  # +5% EV mínimo

# Regla anti-chiquicuotas: suelos mínimos obligatorios por mercado
CUOTAS_MINIMAS: dict[str, float] = {
    "over_1_5": 1.40,
    "over_2_5": 1.70,
    "over_3_5": 2.20,
}
FACTOR_CHIQUICUOTA = 0.88

# Pausa estricta para respetar el límite gratuito de 10 peticiones/minuto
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

# Equivalencia de códigos football-data -> slugs de Understat (5 grandes ligas)
UNDERSTAT_LIGAS: dict[str, str] = {
    "PL": "EPL",
    "PD": "La_liga",
    "SA": "Serie_A",
    "BL1": "Bundesliga",
    "FL1": "Ligue_1",
}

# Alias frecuentes entre football-data.org y Understat
ALIAS_UNDERSTAT: dict[str, str] = {
    "man city": "manchester city",
    "man united": "manchester united",
    "man utd": "manchester united",
    "spurs": "tottenham",
    "tottenham hotspur": "tottenham",
    "wolves": "wolverhampton wanderers",
    "wolverhampton": "wolverhampton wanderers",
    "brighton hove albion": "brighton",
    "nottingham": "nottingham forest",
    "newcastle": "newcastle united",
    "west ham": "west ham",
    "sheffield utd": "sheffield united",
    "leicester": "leicester",
    "ipswich": "ipswich",
    "atleti": "atletico madrid",
    "atletico": "atletico madrid",
    "atletico de madrid": "atletico madrid",
    "athletic": "athletic club",
    "athletic bilbao": "athletic club",
    "barca": "barcelona",
    "betis": "real betis",
    "celta": "celta vigo",
    "celta de vigo": "celta vigo",
    "alaves": "alaves",
    "deportivo alaves": "alaves",
    "espanyol": "espanyol",
    "rayo": "rayo vallecano",
    "sociedad": "real sociedad",
    "valladolid": "real valladolid",
    "inter": "inter",
    "internazionale": "inter",
    "internazionale milano": "inter",
    "milan": "ac milan",
    "verona": "verona",
    "hellas verona": "verona",
    "roma": "roma",
    "bayern": "bayern munich",
    "bayern munchen": "bayern munich",
    "dortmund": "borussia dortmund",
    "rb leipzig": "rasenballsport leipzig",
    "leipzig": "rasenballsport leipzig",
    "leverkusen": "bayer leverkusen",
    "gladbach": "borussia m gladbach",
    "m gladbach": "borussia m gladbach",
    "monchengladbach": "borussia m gladbach",
    "borussia monchengladbach": "borussia m gladbach",
    "frankfurt": "eintracht frankfurt",
    "stuttgart": "vfb stuttgart",
    "mainz": "mainz 05",
    "fsv mainz 05": "mainz 05",
    "koln": "fc cologne",
    "st pauli": "st pauli",
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "olympique marseille": "marseille",
    "olympique de marseille": "marseille",
    "olympique lyonnais": "lyon",
    "olympique lyon": "lyon",
    "stade rennais": "rennes",
    "stade brestois 29": "brest",
    "stade de reims": "reims",
    "saint etienne": "saint etienne",
}

ESTADOS_PROXIMOS = {"SCHEDULED", "TIMED"}

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT_DIR / "data" / "partidos_hoy.json"


# ==============================================================================
# CLIENTE HTTP CON CONTROL DE RATE LIMIT
# ==============================================================================
def crear_sesion(api_key: str) -> requests.Session:
    """Crea una sesión HTTP autenticada con X-Auth-Token."""
    sesion = requests.Session()
    sesion.headers.update(
        {
            "X-Auth-Token": api_key,
            "Accept": "application/json",
            "User-Agent": "ElChivatoDelOver/1.2",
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
# CAPA DE XG REAL (UNDERSTAT) CON FALLBACK SEGURO
# ==============================================================================
def normalizar_nombre(nombre: str) -> str:
    """Normaliza nombres de equipos quitando acentos, puntuación y prefijos/sufijos comunes."""
    texto = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode("ascii")
    texto = texto.lower()
    texto = re.sub(r"[^a-z0-9\s]", " ", texto)
    tokens_ruido = {
        "fc", "cf", "afc", "sc", "sv", "as", "rc", "rcd", "ud", "cd", "sd",
        "ca", "ogc", "osc", "aj", "ssc", "us", "ss", "tsg", "vfl", "vfb",
        "fsv", "bsc", "tsv", "fk", "sk", "de", "club", "calcio", "1899",
        "1904", "1907", "1909", "1913", "04", "05", "98",
    }
    palabras = [p for p in texto.split() if p not in tokens_ruido]
    limpio = " ".join(palabras).strip()
    return ALIAS_UNDERSTAT.get(limpio, limpio)


def temporada_understat_actual() -> int:
    """Devuelve el año de inicio de la temporada europea actual (ej. dic 2026 -> 2026)."""
    ahora = datetime.now(timezone.utc)
    return ahora.year if ahora.month >= 8 else ahora.year - 1


def obtener_stats_understat(codigo_liga: str) -> dict[str, Any] | None:
    """Descarga y agrega xG/xGA casa y fuera desde Understat (API AJAX o HTML)."""
    slug = UNDERSTAT_LIGAS.get(codigo_liga)
    if not slug:
        return None

    temporada = temporada_understat_actual()
    url_pagina = f"https://understat.com/league/{slug}/{temporada}"
    url_ajax = f"https://understat.com/getLeagueData/{slug}/{temporada}"

    headers_base = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    teams_data: dict[str, Any] | None = None

    # 1. Intento principal: endpoint AJAX JSON directo de Understat
    try:
        headers_ajax = {
            **headers_base,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": url_pagina,
        }
        resp_ajax = requests.get(url_ajax, headers=headers_ajax, timeout=20)
        if resp_ajax.ok:
            data_json = resp_ajax.json()
            if isinstance(data_json, dict) and isinstance(data_json.get("teams"), dict):
                teams_data = data_json["teams"]
        else:
            print(f"  [Understat] {codigo_liga} AJAX HTTP {resp_ajax.status_code}")
    except Exception as exc:
        print(f"  [Understat] {codigo_liga} AJAX error: {exc}")

    # 2. Respaldo: HTML clásico con regex flexible (comillas simples o dobles)
    if not teams_data:
        try:
            resp = requests.get(url_pagina, headers=headers_base, timeout=20)
            if not resp.ok:
                print(f"  [Understat] {codigo_liga}: HTML HTTP {resp.status_code}, usando fallback.")
                return None

            match = re.search(r"teamsData\s*=\s*JSON\.parse\(\s*(['\"])(.+?)\1\s*\)", resp.text)
            if match:
                json_decodificado = match.group(2).encode("utf-8").decode("unicode_escape")
                teams_data = json.loads(json_decodificado)
            else:
                titulo = re.search(r"<title[^>]*>(.*?)</title>", resp.text, re.IGNORECASE | re.DOTALL)
                titulo_txt = titulo.group(1).strip() if titulo else "sin title"
                muestra = re.sub(r"\s+", " ", resp.text[:160]).strip()
                print(
                    f"  [Understat] {codigo_liga}: formato no reconocido "
                    f"(title='{titulo_txt}', inicio='{muestra}'). Usando fallback."
                )
                return None
        except Exception as exc:
            print(f"  [Understat] {codigo_liga}: error HTML ({exc}), usando fallback.")
            return None

    equipos: dict[str, dict[str, float]] = {}
    total_pj_local = 0
    total_xg_local = 0.0
    total_xg_vis = 0.0

    for team_info in teams_data.values():
        titulo = str(team_info.get("title") or "").strip()
        if not titulo:
            continue
        clave_norm = normalizar_nombre(titulo)
        est = {
            "pj_local": 0.0,
            "gf_local": 0.0,
            "gc_local": 0.0,
            "pj_vis": 0.0,
            "gf_vis": 0.0,
            "gc_vis": 0.0,
        }

        for h in team_info.get("history", []):
            xg = float(h.get("xG", 0.0))
            xga = float(h.get("xGA", 0.0))
            if h.get("h_a") == "h":
                est["pj_local"] += 1.0
                est["gf_local"] += xg
                est["gc_local"] += xga
                total_pj_local += 1
                total_xg_local += xg
                total_xg_vis += xga
            elif h.get("h_a") == "a":
                est["pj_vis"] += 1.0
                est["gf_vis"] += xg
                est["gc_vis"] += xga

        equipos[clave_norm] = est

    if total_pj_local == 0 or not equipos:
        return None

    return {
        "total_partidos": total_pj_local,
        "media_local": max(total_xg_local / total_pj_local, 0.4),
        "media_visitante": max(total_xg_vis / total_pj_local, 0.4),
        "equipos": equipos,
    }

def buscar_equipo_understat(
    equipos_understat: dict[str, dict[str, float]],
    candidatos_nombre: list[str],
) -> dict[str, float] | None:
    """Empareja un equipo de football-data con su entrada en Understat."""
    claves_u = list(equipos_understat.keys())
    for raw in candidatos_nombre:
        if not raw:
            continue
        norm = normalizar_nombre(raw)
        if not norm:
            continue
        if norm in equipos_understat:
            return equipos_understat[norm]

        # Coincidencia por inclusión exacta de frase normalizada
        for cu in claves_u:
            if len(norm) >= 4 and (norm in cu or cu in norm):
                return equipos_understat[cu]

        # Coincidencia aproximada estricta
        cercanos = difflib.get_close_matches(norm, claves_u, n=1, cutoff=0.76)
        if cercanos:
            return equipos_understat[cercanos[0]]

    return None


# ==============================================================================
# MODELO DE POISSON ESTABILIZADO (CASA/FUERA + GLOBAL + AMORTIGUACIÓN)
# ==============================================================================
def poisson_pmf(k: int, lam: float) -> float:
    """Probabilidad puntual de Poisson P(X = k) dado lambda."""
    if lam <= 0.0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam) * (lam**k) / math.factorial(k)


def calcular_estadisticas_liga(partidos_finalizados: list[dict[str, Any]]) -> dict[str, Any]:
    """Calcula medias de liga y estadísticas ofensivas/defensivas por equipo."""
    total_partidos = 0
    total_goles_local = 0
    total_goles_visitante = 0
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

        total_partidos += 1
        total_goles_local += int(goles_l)
        total_goles_visitante += int(goles_v)

        est_l = asegurar_equipo(clave_l)
        est_l["pj_local"] += 1.0
        est_l["gf_local"] += float(goles_l)
        est_l["gc_local"] += float(goles_v)

        est_v = asegurar_equipo(clave_v)
        est_v["pj_vis"] += 1.0
        est_v["gf_vis"] += float(goles_v)
        est_v["gc_vis"] += float(goles_l)

    if total_partidos == 0:
        media_local = 1.45
        media_visitante = 1.15
    else:
        media_local = max(total_goles_local / total_partidos, 0.4)
        media_visitante = max(total_goles_visitante / total_partidos, 0.4)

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
    prior: int = PRIOR_PARTIDOS,
) -> tuple[float, float]:
    """Combina casa/fuera (55%) + global (45%) con prior=6 y exponente amortiguador 0.80."""
    media_global = max((media_l + media_v) / 2.0, 0.4)

    # 1. Fuerzas específicas casa (local) y fuera (visitante)
    atq_l_esp = ((est_l["gf_local"] + prior * media_l) / (est_l["pj_local"] + prior)) / media_l
    def_l_esp = ((est_l["gc_local"] + prior * media_v) / (est_l["pj_local"] + prior)) / media_v

    atq_v_esp = ((est_v["gf_vis"] + prior * media_v) / (est_v["pj_vis"] + prior)) / media_v
    def_v_esp = ((est_v["gc_vis"] + prior * media_l) / (est_v["pj_vis"] + prior)) / media_l

    # 2. Fuerzas globales de toda la temporada (duplica muestra)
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

    # 4. Amortiguación del multiplicador para evitar extremos irreales
    lam_l = (fuerza_atq_l**EXPONENTE_AMORTIGUACION) * (fuerza_def_v**EXPONENTE_AMORTIGUACION) * media_l
    lam_v = (fuerza_atq_v**EXPONENTE_AMORTIGUACION) * (fuerza_def_l**EXPONENTE_AMORTIGUACION) * media_v

    return max(0.15, min(lam_l, 5.0)), max(0.15, min(lam_v, 5.0))


def estimar_lambdas(
    stats_liga: dict[str, Any],
    clave_local: str,
    clave_visitante: str,
    nombres_local: list[str],
    nombres_visitante: list[str],
    stats_understat: dict[str, Any] | None = None,
) -> tuple[float, float, str]:
    """Estima lambdas combinando goles estabilizados y xG real de Understat si está disponible."""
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

    lam_l_goles, lam_v_goles = calcular_lambdas_estabilizadas(
        stats_liga["media_local"],
        stats_liga["media_visitante"],
        est_l,
        est_v,
    )

    if stats_understat:
        u_l = buscar_equipo_understat(stats_understat["equipos"], nombres_local)
        u_v = buscar_equipo_understat(stats_understat["equipos"], nombres_visitante)
        if u_l and u_v:
            lam_l_xg, lam_v_xg = calcular_lambdas_estabilizadas(
                stats_understat["media_local"],
                stats_understat["media_visitante"],
                u_l,
                u_v,
            )
            lam_l = PESO_XG_UNDERSTAT * lam_l_xg + PESO_GOLES_REALES * lam_l_goles
            lam_v = PESO_XG_UNDERSTAT * lam_v_xg + PESO_GOLES_REALES * lam_v_goles
            return lam_l, lam_v, "understat_xg+goles"

    return lam_l_goles, lam_v_goles, "goles_estabilizados"


def calcular_mercados_over(
    lambda_local: float,
    lambda_visitante: float,
    max_goles: int = MAX_GOLES_POISSON,
) -> dict[str, dict[str, Any]]:
    """Suma marcadores exactos hasta max_goles para Over 1.5, 2.5 y 3.5."""
    probs_l = [poisson_pmf(i, lambda_local) for i in range(max_goles + 1)]
    probs_v = [poisson_pmf(j, lambda_visitante) for j in range(max_goles + 1)]

    prob_15 = 0.0
    prob_25 = 0.0
    prob_35 = 0.0

    for i, pl in enumerate(probs_l):
        for j, pv in enumerate(probs_v):
            p_marcador = pl * pv
            total = i + j
            if total >= 2:
                prob_15 += p_marcador
            if total >= 3:
                prob_25 += p_marcador
            if total >= 4:
                prob_35 += p_marcador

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

    if prob_25_pct >= 60.0 or (prob_25_pct >= 57.0 and xg_total >= 2.95):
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
    total_con_understat = 0
    for p in ordenados:
        nivel = p["nivel"]
        if nivel in conteo_niveles:
            conteo_niveles[nivel] += 1
        if p.get("fuente_modelo") == "understat_xg+goles":
            total_con_understat += 1

    return {
        "actualizado_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cuotas_minimas": CUOTAS_MINIMAS,
        "configuracion": {
            "dias_adelante": DIAS_ADELANTE,
            "prior_partidos": PRIOR_PARTIDOS,
            "peso_casa_fuera": PESO_CASA_FUERA,
            "peso_global": PESO_GLOBAL,
            "exponente_amortiguacion": EXPONENTE_AMORTIGUACION,
            "peso_xg_understat": PESO_XG_UNDERSTAT,
            "max_goles_poisson": MAX_GOLES_POISSON,
            "ev_minimo_pct": round((UMBRAL_EV_MINIMO - 1.0) * 100, 1),
            "cuotas_minimas": CUOTAS_MINIMAS,
            "factor_chiquicuota": FACTOR_CHIQUICUOTA,
            "ligas": LIGAS_VALIDAS,
        },
        "resumen": {
            "total_partidos": len(ordenados),
            "total_con_understat": total_con_understat,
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
    understat_por_liga: dict[str, dict[str, Any] | None] = {}

    for codigo_liga in ligas_activas:
        print(f"Esperando {PAUSA_ENTRE_LLAMADAS_SEG}s antes de pedir historial de {codigo_liga}...")
        time.sleep(PAUSA_ENTRE_LLAMADAS_SEG)
        hist = pedir_api(
            sesion,
            f"/competitions/{codigo_liga}/matches",
            params={"status": "FINISHED"},
        )
        partidos_fin = hist.get("matches", [])
        stats_por_liga[codigo_liga] = calcular_estadisticas_liga(partidos_fin)
        print(
            f"  -> {codigo_liga} ({LIGAS_VALIDAS[codigo_liga]}): "
            f"{stats_por_liga[codigo_liga]['total_partidos']} partidos finalizados."
        )

        if codigo_liga in UNDERSTAT_LIGAS:
            u_stats = obtener_stats_understat(codigo_liga)
            understat_por_liga[codigo_liga] = u_stats
            if u_stats:
                print(
                    f"  -> [Understat] {codigo_liga}: xG real cargado "
                    f"({len(u_stats['equipos'])} equipos)."
                )

    analizados: list[dict[str, Any]] = []
    con_xg = 0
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
            stats_understat=understat_por_liga.get(codigo_liga),
        )
        if fuente_modelo == "understat_xg+goles":
            con_xg += 1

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

    payload = construir_payload(analizados)
    guardar_json(payload)
    print(
        f"Análisis completado: {len(analizados)} partidos guardados "
        f"({con_xg} con xG real de Understat) en {OUTPUT_PATH}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

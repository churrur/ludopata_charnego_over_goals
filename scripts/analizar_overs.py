#!/usr/bin/env python3
"""Analizador de partidos Over usando distribución de Poisson y suavizado bayesiano."""

from __future__ import annotations

import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

# ==============================================================================
# CONFIGURACIÓN
# ==============================================================================
API_BASE_URL = "https://api.football-data.org/v4"
DIAS_ADELANTE = 7
PRIOR_PARTIDOS = 3
MAX_GOLES_POISSON = 12
UMBRAL_EV_MINIMO = 1.05  # +5% EV mínimo

# Regla anti-chiquicuotas: suelos mínimos obligatorios por mercado
CUOTAS_MINIMAS: dict[str, float] = {
    "over_1_5": 1.40,
    "over_2_5": 1.70,
    "over_3_5": 2.20,
}
# Si cuota_justa < cuota_minima * 0.88 se marca como chiquicuota (difícil que la casa pague el mínimo)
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
            "User-Agent": "ElChivatoDelOver/1.1",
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
# MODELO DE POISSON CON SUAVIZADO BAYESIANO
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
    equipos: dict[str, dict[str, int]] = {}

    def asegurar_equipo(clave: str) -> dict[str, int]:
        if clave not in equipos:
            equipos[clave] = {
                "pj_local": 0,
                "gf_local": 0,
                "gc_local": 0,
                "pj_vis": 0,
                "gf_vis": 0,
                "gc_vis": 0,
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
        est_l["pj_local"] += 1
        est_l["gf_local"] += int(goles_l)
        est_l["gc_local"] += int(goles_v)

        est_v = asegurar_equipo(clave_v)
        est_v["pj_vis"] += 1
        est_v["gf_vis"] += int(goles_v)
        est_v["gc_vis"] += int(goles_l)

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


def estimar_lambdas(
    stats_liga: dict[str, Any],
    clave_local: str,
    clave_visitante: str,
    prior: int = PRIOR_PARTIDOS,
) -> tuple[float, float]:
    """Estima lambda_local y lambda_visitante usando suavizado bayesiano simple."""
    media_l = stats_liga["media_local"]
    media_v = stats_liga["media_visitante"]
    equipos = stats_liga["equipos"]

    vacio = {
        "pj_local": 0,
        "gf_local": 0,
        "gc_local": 0,
        "pj_vis": 0,
        "gf_vis": 0,
        "gc_vis": 0,
    }
    est_l = equipos.get(clave_local, vacio)
    est_v = equipos.get(clave_visitante, vacio)

    # Fuerza ofensiva/defensiva con prior bayesiano hacia la media de la liga
    tasa_atq_l = (est_l["gf_local"] + prior * media_l) / (est_l["pj_local"] + prior)
    tasa_def_l = (est_l["gc_local"] + prior * media_v) / (est_l["pj_local"] + prior)

    tasa_atq_v = (est_v["gf_vis"] + prior * media_v) / (est_v["pj_vis"] + prior)
    tasa_def_v = (est_v["gc_vis"] + prior * media_l) / (est_v["pj_vis"] + prior)

    fuerza_atq_l = tasa_atq_l / media_l
    fuerza_def_l = tasa_def_l / media_v
    fuerza_atq_v = tasa_atq_v / media_v
    fuerza_def_v = tasa_def_v / media_l

    lambda_local = max(0.05, min(fuerza_atq_l * fuerza_def_v * media_l, 6.0))
    lambda_visitante = max(0.05, min(fuerza_atq_v * fuerza_def_l * media_v, 6.0))
    return lambda_local, lambda_visitante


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
    for p in ordenados:
        nivel = p["nivel"]
        if nivel in conteo_niveles:
            conteo_niveles[nivel] += 1

    return {
        "actualizado_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cuotas_minimas": CUOTAS_MINIMAS,
        "configuracion": {
            "dias_adelante": DIAS_ADELANTE,
            "prior_partidos": PRIOR_PARTIDOS,
            "max_goles_poisson": MAX_GOLES_POISSON,
            "ev_minimo_pct": round((UMBRAL_EV_MINIMO - 1.0) * 100, 1),
            "cuotas_minimas": CUOTAS_MINIMAS,
            "factor_chiquicuota": FACTOR_CHIQUICUOTA,
            "ligas": LIGAS_VALIDAS,
        },
        "resumen": {
            "total_partidos": len(ordenados),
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

    # Descargar el historial FINISHED de cada liga activa UNA SOLA VEZ
    ligas_activas = sorted(
        {
            partido["competition"]["code"]
            for partido in partidos_proximos
            if partido.get("competition", {}).get("code") in LIGAS_VALIDAS
        }
    )

    stats_por_liga: dict[str, dict[str, Any]] = {}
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

    analizados: list[dict[str, Any]] = []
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

        lam_l, lam_v = estimar_lambdas(stats_liga, clave_l, clave_v)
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
    print(f"Análisis completado: {len(analizados)} partidos guardados en {OUTPUT_PATH}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

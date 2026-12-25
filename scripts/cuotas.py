#!/usr/bin/env python3
"""Enriquece partidos_hoy.json con cuotas reales Over/Under de OddsPapi.

Diseño pensado para el plan gratuito (250 peticiones/mes):
- Sin ODDS_API_KEY no se hace ninguna llamada y el JSON queda intacto.
- Presupuesto duro por ejecución (CUOTAS_MAX_PETICIONES, 4 por defecto):
  a 2 ejecuciones/día son como máximo ~240 peticiones/mes.
- Solo se piden ligas con partidos en las próximas CUOTAS_VENTANA_HORAS (48).
- Una petición = una casa y hasta 5 ligas (3 si es exchange), según la API
  GET /v4/odds-by-tournaments de OddsPapi.
- Ese endpoint NO devuelve nombres de equipos (solo participant1Id/
  participant2Id; ningún verbosity los añade según la doc oficial, el
  nivel 2 solo suma externalProviders), así que se reserva 1 petición del
  presupuesto para GET /v4/participants?sportId=10, que mapea id -> nombre.
  Con el presupuesto de 4 quedan hasta 3 peticiones de cuotas: Pinnacle
  cubre todas las ligas activas (2 llamadas como mucho) y Betfair las
  ligas más cercanas; bet365.es solo entra si sobra presupuesto.

La clave va como secreto de GitHub Actions (ODDS_API_KEY); nunca en el repo
ni en el front. Ver docs/cuotas.md.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

API_BASE = "https://api.oddspapi.io/v4"

# Código de liga de la app -> tournamentId de OddsPapi (sportId 10, fútbol).
# Verificados en la documentación/páginas de cobertura de OddsPapi el
# 2026-12-20; conviene reconfirmarlos con GET /v4/tournaments?sportId=10
# la primera vez que se use una clave real.
LIGAS_TOURNAMENT_ID: dict[str, int] = {
    "PD": 8,      # LaLiga
    "PL": 17,     # Premier League
    "SA": 23,     # Serie A
    "BL1": 35,    # Bundesliga
    "FL1": 34,    # Ligue 1
    "DED": 37,    # Eredivisie
    "PPL": 238,   # Liga Portugal (Primeira)
    "ELC": 18,    # Championship
    "BSA": 325,   # Brasileirão Série A
}

# marketId de "Over Under Full Time" por línea (outcome Over = marketId,
# Under = marketId + 1), según la documentación de mercados de OddsPapi.
MERCADOS_TOTALS: dict[str, int] = {
    "over_1_5": 108,
    "over_2_5": 1010,
    "over_3_5": 1012,
}

# Mercados del detector de movimientos en papel (scripts/movimientos.py).
# Vienen en las mismas respuestas odds-by-tournaments ya descargadas:
# extraerlos no cuesta ninguna petición extra. 1X2 = marketId 101 con
# outcomes 101 (local), 102 (empate), 103 (visitante), según la doc de
# mercados de OddsPapi. Solo se registra la selección Over del 2.5.
MERCADOS_MOVIMIENTOS: dict[str, dict[str, Any]] = {
    "over_2_5": {"market_id": 1010, "outcomes": {"over": 1010, "under": 1011},
                 "selecciones": ["over"]},
    "1x2": {"market_id": 101, "outcomes": {"local": 101, "empate": 102,
                                           "visitante": 103},
            "selecciones": ["local", "empate", "visitante"]},
}
CASA_EXCHANGE_MOVIMIENTOS = "betfair-ex"

# Casas por orden de prioridad. pinnacle+30 es la referencia sharp (30 s de
# delay en el plan self-serve); betfair-ex es el exchange (comisión);
# bet365.es aporta una casa .es si queda presupuesto.
CASAS_DEFECTO = ["pinnacle+30", "betfair-ex", "bet365.es"]
CASAS_EXCHANGE = {"betfair-ex", "polymarket", "kalshi", "matchbook"}
CASA_SHARP = "pinnacle+30"
NOMBRES_CASA = {
    "pinnacle+30": "Pinnacle",
    "betfair-ex": "Betfair Exchange",
    "bet365.es": "bet365.es",
}

MAX_PETICIONES_DEFECTO = 4
VENTANA_HORAS_DEFECTO = 48
SPORT_ID_FUTBOL = 10
# Rate limit documentado de odds-by-tournaments: 0,5 s entre llamadas.
# Se pausa 1,1 s por margen (las llamadas rechazadas también gastan cuota).
PAUSA_SEG_DEFECTO = 1.1
COMISION_EXCHANGE_DEFECTO = 0.02  # 2% Betfair España (paquete básico)
# Encogimiento hacia el mercado (fase 3): prob_ajustada = a*modelo+(1-a)*mercado.
# Fase 2: log-loss Over2.5 a=1:0,6824 a=0,5:0,6724 a=0,25:0,6693 a=0:0,6675.
# a=0,25 conserva señal sin creerse el desacuerdo entero con el precio.
A_ENCOGIMIENTO_DEFECTO = 0.25
# Ligas donde el modelo rindió peor en fase 2 (ROI MaxC EV>=5%: BL1 -14,4%,
# FL1 -10,6%): aviso en tarjeta, no borrado. Decisión final de John.
LIGAS_AVISO = {"BL1", "FL1"}
# Umbral de señal en papel: EV ajustado (a=0,25) >= 2%.
UMBRAL_SENAL_EV_AJUSTADO = 2.0

# Alias mínimos para emparejar nombres cortos de la app con los del proveedor.
ALIAS_EQUIPOS: dict[str, str] = {
    "man city": "manchester city",
    "man united": "manchester united",
    "man utd": "manchester united",
    "spurs": "tottenham",
    "tottenham hotspur": "tottenham",
    "wolves": "wolverhampton wanderers",
    "brighton hove albion": "brighton",
    "nottm forest": "nottingham forest",
    "newcastle": "newcastle united",
    "west ham": "west ham united",
    "atletico": "atletico madrid",
    "athletic": "athletic club",
    "athletic bilbao": "athletic club",
    "barca": "barcelona",
    "real betis": "betis",
    "celta vigo": "celta",
    "celta de vigo": "celta",
    "deportivo alaves": "alaves",
    "espanyol": "espanol",
    "rayo vallecano": "vallecano",
    "internazionale": "inter",
    "ac milan": "milan",
    "bayern": "bayern munich",
    "bayern munchen": "bayern munich",
    "borussia dortmund": "dortmund",
    "rasenballsport leipzig": "rb leipzig",
    "bayer leverkusen": "leverkusen",
    "bayer 04 leverkusen": "leverkusen",
    "eintracht frankfurt": "frankfurt",
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "olympique marseille": "marseille",
    "olympique lyonnais": "lyon",
    "psv": "psv eindhoven",
    "az": "az alkmaar",
    "nec": "nec nijmegen",
    "pec zwolle": "zwolle",
    "sporting": "sporting cp",
    "sporting lisbon": "sporting cp",
    "braga": "sporting braga",
    "vitoria": "vitoria guimaraes",
    "vitoria sc": "vitoria guimaraes",
}

TOKENS_RUIDO = {
    "fc", "cf", "afc", "sc", "sv", "as", "rc", "rcd", "ud", "cd", "sd", "ca",
    "ogc", "osc", "aj", "ssc", "us", "ss", "tsg", "vfl", "vfb", "fsv", "bsc",
    "tsv", "fk", "sk", "de", "club", "calcio", "sad", "the",
}


def normalizar_nombre(nombre: str) -> str:
    texto = unicodedata.normalize("NFKD", nombre or "")
    texto = texto.encode("ascii", "ignore").decode("ascii").lower()
    texto = re.sub(r"[^a-z0-9\s]", " ", texto)
    palabras = [p for p in texto.split() if p not in TOKENS_RUIDO]
    limpio = " ".join(palabras).strip()
    return ALIAS_EQUIPOS.get(limpio, limpio)


def prob_sin_margen(cuota_over: float, cuota_under: float) -> float | None:
    """Probabilidad Over normalizando el par Over/Under de la misma casa."""
    if not (cuota_over > 1.0 and cuota_under > 1.0):
        return None
    implicita_over = 1.0 / cuota_over
    implicita_under = 1.0 / cuota_under
    total = implicita_over + implicita_under
    if total <= 0:
        return None
    return implicita_over / total


def cuota_efectiva(cuota: float, es_exchange: bool, comision: float) -> float:
    """Cuota neta tras comisión sobre ganancias (exchange)."""
    if es_exchange and comision > 0:
        return 1.0 + (cuota - 1.0) * (1.0 - comision)
    return cuota


def ev_pct(prob_modelo: float, cuota: float) -> float:
    return (prob_modelo * cuota - 1.0) * 100.0


def prob_ajustada(prob_modelo: float, prob_mercado: float | None,
                  a: float = A_ENCOGIMIENTO_DEFECTO) -> float | None:
    """Probabilidad encogida hacia el mercado sin margen; None sin mercado."""
    if prob_mercado is None:
        return None
    return a * prob_modelo + (1.0 - a) * prob_mercado


def _parse_fecha(texto: str | None) -> datetime | None:
    if not texto:
        return None
    try:
        return datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None


def ligas_necesarias(
    partidos: list[dict[str, Any]], ahora: datetime, ventana_horas: int
) -> list[str]:
    """Códigos de liga con partidos en la ventana, por hora del primero."""
    limite = ahora + timedelta(hours=ventana_horas)
    primera_hora: dict[str, datetime] = {}
    for p in partidos:
        codigo = (p.get("liga") or {}).get("codigo")
        fecha = _parse_fecha(p.get("fecha_utc"))
        if codigo not in LIGAS_TOURNAMENT_ID or fecha is None:
            continue
        if ahora <= fecha <= limite:
            if codigo not in primera_hora or fecha < primera_hora[codigo]:
                primera_hora[codigo] = fecha
    return sorted(primera_hora, key=lambda c: primera_hora[c])


def planificar_peticiones(
    codigos_liga: list[str], casas: list[str], max_peticiones: int
) -> list[tuple[str, list[int]]]:
    """Plan (casa, tournamentIds) respetando el presupuesto duro.

    Prioridad por casa en el orden dado; dentro de cada casa, ligas por
    cercanía del primer partido. Exchange: máximo 3 ligas por petición;
    resto de casas: máximo 5 (límites de odds-by-tournaments).
    """
    plan: list[tuple[str, list[int]]] = []
    ids = [LIGAS_TOURNAMENT_ID[c] for c in codigos_liga]
    for casa in casas:
        tamano = 3 if casa in CASAS_EXCHANGE else 5
        for i in range(0, len(ids), tamano):
            if len(plan) >= max_peticiones:
                return plan
            plan.append((casa, ids[i : i + tamano]))
    return plan


def _precio_outcome(
    bookmaker_odds: dict[str, Any], market_id: int, outcome_id: int
) -> dict[str, Any] | None:
    mercados = bookmaker_odds.get("markets") or {}
    mercado = mercados.get(str(market_id)) or {}
    if mercado.get("marketActive") is False:
        return None
    outcomes = mercado.get("outcomes") or {}
    outcome = outcomes.get(str(outcome_id)) or {}
    jugadores = outcome.get("players") or {}
    datos = jugadores.get("0") or outcome
    if datos.get("active") is False:
        return None
    precio = datos.get("price")
    if not isinstance(precio, (int, float)) or not math.isfinite(precio) or precio <= 1.0:
        return None
    resultado: dict[str, Any] = {
        "precio": float(precio),
        "cambiada_utc": datos.get("changedAt") or datos.get("bookmakerChangedAt"),
        "liquidez_eur": None,
        "precio_lay": None,
        "liquidez_lay_eur": None,
    }
    meta = datos.get("exchangeMeta") or {}
    # betfair-ex: availableToBack/availableToLay; polymarket/kalshi: back/lay.
    niveles_back = meta.get("availableToBack") or meta.get("back") or []
    if niveles_back:
        mejor = niveles_back[0]
        if isinstance(mejor.get("price"), (int, float)) and mejor["price"] > 1.0:
            resultado["precio"] = float(mejor["price"])
        if isinstance(mejor.get("size"), (int, float)):
            resultado["liquidez_eur"] = float(mejor["size"])
    niveles_lay = meta.get("availableToLay") or meta.get("lay") or []
    if niveles_lay:
        mejor_lay = niveles_lay[0]
        if isinstance(mejor_lay.get("price"), (int, float)) and mejor_lay["price"] > 1.0:
            resultado["precio_lay"] = float(mejor_lay["price"])
        if isinstance(mejor_lay.get("size"), (int, float)):
            resultado["liquidez_lay_eur"] = float(mejor_lay["size"])
    return resultado


def extraer_cuotas_evento(
    evento: dict[str, Any], casa: str
) -> dict[str, dict[str, Any]]:
    """Cuotas Over/Under por línea para una casa en un evento del proveedor."""
    bookmaker_odds = (evento.get("bookmakerOdds") or {}).get(casa) or {}
    if bookmaker_odds.get("suspended") or bookmaker_odds.get("bookmakerIsActive") is False:
        return {}
    salida: dict[str, dict[str, Any]] = {}
    for clave, market_id in MERCADOS_TOTALS.items():
        over = _precio_outcome(bookmaker_odds, market_id, market_id)
        if over is None:
            continue
        under = _precio_outcome(bookmaker_odds, market_id, market_id + 1)
        salida[clave] = {
            "cuota_over": over["precio"],
            "cuota_under": under["precio"] if under else None,
            "liquidez_eur": over["liquidez_eur"],
            "cambiada_utc": over["cambiada_utc"],
        }
    return salida


def _probs_sin_margen(precios: dict[str, float]) -> dict[str, float]:
    """Normaliza las probabilidades implícitas de todos los outcomes."""
    implicitas = {k: 1.0 / v for k, v in precios.items() if v > 1.0}
    total = sum(implicitas.values())
    if not implicitas or total <= 0:
        return {}
    return {k: v / total for k, v in implicitas.items()}


def _precios_mercado(
    evento: dict[str, Any] | None, casa: str, mercado: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Precio por outcome de un mercado; {} si falta algún outcome."""
    if evento is None:
        return {}
    bookmaker_odds = (evento.get("bookmakerOdds") or {}).get(casa) or {}
    if bookmaker_odds.get("suspended") or bookmaker_odds.get("bookmakerIsActive") is False:
        return {}
    precios = {}
    for nombre, outcome_id in mercado["outcomes"].items():
        datos = _precio_outcome(bookmaker_odds, mercado["market_id"], outcome_id)
        if datos is None:
            return {}
        precios[nombre] = datos
    return precios


def extraer_snapshots_movimientos(
    payload: dict[str, Any],
    eventos_por_casa: dict[str, list[dict[str, Any]]],
    ahora: datetime,
    ventana_horas: int = VENTANA_HORAS_DEFECTO,
) -> list[dict[str, Any]]:
    """Snapshots Betfair+Pinnacle para el detector en papel.

    Solo lee eventos ya descargados en esta ejecución: cero peticiones
    extra. Sin Betfair emparejado no hay snapshot (es el mercado de
    entrada/salida simulada); Pinnacle puede faltar y entonces la
    selección no podrá pasar el filtro sharp al confirmar.
    """
    capturada = ahora.strftime("%Y-%m-%dT%H:%M:%SZ")
    limite = ahora + timedelta(hours=ventana_horas)
    snapshots: list[dict[str, Any]] = []
    for partido in payload.get("partidos") or []:
        fecha = _parse_fecha(partido.get("fecha_utc"))
        if fecha is None or fecha < ahora or fecha > limite:
            continue
        evento_betfair = emparejar_evento(
            partido, eventos_por_casa.get(CASA_EXCHANGE_MOVIMIENTOS) or []
        )
        if evento_betfair is None:
            continue
        evento_sharp = emparejar_evento(
            partido, eventos_por_casa.get(CASA_SHARP) or []
        )
        fixture_id = evento_betfair.get("fixtureId") or (
            evento_sharp.get("fixtureId") if evento_sharp else None
        )
        if not fixture_id:
            continue
        for clave_mercado, mercado in MERCADOS_MOVIMIENTOS.items():
            precios_betfair = _precios_mercado(
                evento_betfair, CASA_EXCHANGE_MOVIMIENTOS, mercado
            )
            if not precios_betfair:
                continue
            probs_betfair = _probs_sin_margen(
                {k: v["precio"] for k, v in precios_betfair.items()}
            )
            precios_sharp = _precios_mercado(evento_sharp, CASA_SHARP, mercado)
            probs_sharp = _probs_sin_margen(
                {k: v["precio"] for k, v in precios_sharp.items()}
            ) if precios_sharp else {}
            for seleccion in mercado["selecciones"]:
                datos = precios_betfair[seleccion]
                snapshots.append({
                    "fixture_id": fixture_id,
                    "liga": (partido.get("liga") or {}).get("codigo"),
                    "local": partido.get("local"),
                    "visitante": partido.get("visitante"),
                    "kickoff": partido.get("fecha_utc"),
                    "mercado": clave_mercado,
                    "seleccion": seleccion,
                    "market_id": mercado["market_id"],
                    "outcome_id": mercado["outcomes"][seleccion],
                    "capturada_utc": capturada,
                    "betfair": {
                        "back": datos["precio"],
                        "back_size_eur": datos["liquidez_eur"],
                        "lay": datos["precio_lay"],
                        "lay_size_eur": datos["liquidez_lay_eur"],
                        "prob_sin_margen": probs_betfair.get(seleccion),
                    },
                    "pinnacle": {
                        "precio": precios_sharp[seleccion]["precio"]
                        if seleccion in precios_sharp else None,
                        "prob_sin_margen": probs_sharp.get(seleccion),
                    },
                })
    return snapshots


def _nombres_evento(evento: dict[str, Any]) -> tuple[str, str]:
    local = (
        evento.get("participant1Name")
        or evento.get("homeTeam")
        or evento.get("home_team")
        or ""
    )
    visitante = (
        evento.get("participant2Name")
        or evento.get("awayTeam")
        or evento.get("away_team")
        or ""
    )
    return str(local), str(visitante)


def _participantes_de_respuesta(datos: Any) -> dict[str, str]:
    """GET /v4/participants devuelve {participantId: nombre}."""
    participantes: dict[str, str] = {}
    if isinstance(datos, dict):
        for clave, valor in datos.items():
            if isinstance(valor, str) and valor:
                participantes[str(clave)] = valor
            elif isinstance(valor, dict):
                nombre = valor.get("participantName") or valor.get("name")
                if nombre:
                    participantes[str(clave)] = str(nombre)
    elif isinstance(datos, list):
        for item in datos:
            if not isinstance(item, dict):
                continue
            pid = item.get("participantId") or item.get("id")
            nombre = item.get("participantName") or item.get("name")
            if pid is not None and nombre:
                participantes[str(pid)] = str(nombre)
    return participantes


def resolver_nombres(
    eventos_por_casa: dict[str, list[dict[str, Any]]],
    participantes: dict[str, str],
) -> int:
    """Rellena participant1Name/2Name desde los IDs. Devuelve cuántos resolvió."""
    resueltos = 0
    for eventos in eventos_por_casa.values():
        for evento in eventos:
            for lado in ("1", "2"):
                if evento.get(f"participant{lado}Name"):
                    continue
                pid = evento.get(f"participant{lado}Id")
                nombre = participantes.get(str(pid)) if pid is not None else None
                if nombre:
                    evento[f"participant{lado}Name"] = nombre
                    resueltos += 1
    return resueltos


def _faltan_nombres(eventos_por_casa: dict[str, list[dict[str, Any]]]) -> bool:
    return any(
        not _nombres_evento(evento)[0] or not _nombres_evento(evento)[1]
        for eventos in eventos_por_casa.values()
        for evento in eventos
    )


def emparejar_evento(
    partido: dict[str, Any], eventos: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Emparejamiento conservador: nombres normalizados exactos y fecha cercana.

    Si hay más de un candidato, no empareja (mejor sin cuota que con la
    cuota de otro partido).
    """
    local = normalizar_nombre(partido.get("local") or "")
    visitante = normalizar_nombre(partido.get("visitante") or "")
    fecha = _parse_fecha(partido.get("fecha_utc"))
    if not local or not visitante or fecha is None:
        return None
    candidatos = []
    for evento in eventos:
        ev_local, ev_visitante = _nombres_evento(evento)
        if normalizar_nombre(ev_local) != local:
            continue
        if normalizar_nombre(ev_visitante) != visitante:
            continue
        ev_fecha = _parse_fecha(evento.get("startTime") or evento.get("commence_time"))
        if ev_fecha is None or abs((ev_fecha - fecha).total_seconds()) > 24 * 3600:
            continue
        candidatos.append(evento)
    return candidatos[0] if len(candidatos) == 1 else None


def enriquecer(
    payload: dict[str, Any],
    eventos_por_casa: dict[str, list[dict[str, Any]]],
    ahora: datetime,
    comision: float = COMISION_EXCHANGE_DEFECTO,
    ventana_horas: int = VENTANA_HORAS_DEFECTO,
) -> dict[str, int]:
    """Añade cuota_real a cada mercado cuando hay emparejamiento seguro."""
    capturada = ahora.strftime("%Y-%m-%dT%H:%M:%SZ")
    limite = ahora + timedelta(hours=ventana_horas)
    con_cuota = 0
    sin_emparejar = 0
    fuera_ventana = 0
    for partido in payload.get("partidos") or []:
        fecha = _parse_fecha(partido.get("fecha_utc"))
        if fecha is None or fecha < ahora or fecha > limite:
            # Ni se pidieron cuotas para él: no cuenta como fallo de match.
            fuera_ventana += 1
            continue
        # Cuotas por casa para este partido (solo casas que emparejan).
        por_casa: dict[str, dict[str, dict[str, Any]]] = {}
        fixture_por_casa: dict[str, Any] = {}
        for casa, eventos in eventos_por_casa.items():
            evento = emparejar_evento(partido, eventos)
            if evento is not None:
                cuotas = extraer_cuotas_evento(evento, casa)
                if cuotas:
                    por_casa[casa] = cuotas
                    fixture_por_casa[casa] = evento.get("fixtureId")
        if not por_casa:
            sin_emparejar += 1
            continue
        partido_con_cuota = False
        for clave in MERCADOS_TOTALS:
            mercado = (partido.get("mercados") or {}).get(clave)
            if not isinstance(mercado, dict):
                continue
            prob_modelo = mercado.get("prob")
            if not isinstance(prob_modelo, (int, float)):
                prob_modelo = (mercado.get("prob_pct") or 0) / 100.0
            opciones = []
            for casa, cuotas in por_casa.items():
                if clave not in cuotas:
                    continue
                datos = cuotas[clave]
                es_exchange = casa in CASAS_EXCHANGE
                efectiva = cuota_efectiva(datos["cuota_over"], es_exchange, comision)
                opciones.append((efectiva, casa, datos, es_exchange))
            if not opciones:
                continue
            efectiva, casa, datos, es_exchange = max(opciones, key=lambda o: o[0])
            prob_mercado = None
            if datos["cuota_under"]:
                prob_mercado = prob_sin_margen(datos["cuota_over"], datos["cuota_under"])
            referencia = None
            sharp = por_casa.get(CASA_SHARP, {}).get(clave)
            if sharp:
                prob_sharp = None
                if sharp["cuota_under"]:
                    prob_sharp = prob_sin_margen(sharp["cuota_over"], sharp["cuota_under"])
                referencia = {
                    "casa": NOMBRES_CASA.get(CASA_SHARP, CASA_SHARP),
                    "casa_slug": CASA_SHARP,
                    "cuota_over": round(sharp["cuota_over"], 3),
                    "cuota_under": round(sharp["cuota_under"], 3) if sharp["cuota_under"] else None,
                    "prob_mercado_sin_margen_pct": round(prob_sharp * 100, 1) if prob_sharp else None,
                }
                if prob_mercado is None:
                    prob_mercado = prob_sharp
            p_aj = prob_ajustada(prob_modelo, prob_mercado)
            mercado["cuota_real"] = {
                "casa": NOMBRES_CASA.get(casa, casa),
                "casa_slug": casa,
                "es_exchange": es_exchange,
                "cuota_over": round(datos["cuota_over"], 3),
                "cuota_under": round(datos["cuota_under"], 3) if datos["cuota_under"] else None,
                "cuota_efectiva_over": round(efectiva, 3),
                "comision_pct": round(comision * 100, 2) if es_exchange else 0,
                "liquidez_eur": datos["liquidez_eur"],
                "capturada_utc": capturada,
                "prob_mercado_sin_margen_pct": round(prob_mercado * 100, 1) if prob_mercado else None,
                "ev_pct": round(ev_pct(prob_modelo, datos["cuota_over"]), 1),
                "ev_neto_pct": round(ev_pct(prob_modelo, efectiva), 1),
                "prob_ajustada_pct": round(p_aj * 100, 1) if p_aj is not None else None,
                "ev_ajustado_pct": round(ev_pct(p_aj, efectiva), 1) if p_aj is not None else None,
                "factor_encogimiento_a": A_ENCOGIMIENTO_DEFECTO,
                "fixture_id": fixture_por_casa.get(casa),
                "aviso_liga": (partido.get("liga") or {}).get("codigo") in LIGAS_AVISO,
                "referencia_sharp": referencia,
            }
            partido_con_cuota = True
        if partido_con_cuota:
            con_cuota += 1
        else:
            sin_emparejar += 1
    return {
        "partidos_con_cuota": con_cuota,
        "sin_emparejar": sin_emparejar,
        "fuera_ventana": fuera_ventana,
    }


def _eventos_de_respuesta(datos: Any) -> list[dict[str, Any]]:
    if isinstance(datos, list):
        return [e for e in datos if isinstance(e, dict)]
    if isinstance(datos, dict):
        for clave in ("data", "events", "fixtures", "odds"):
            if isinstance(datos.get(clave), list):
                return [e for e in datos[clave] if isinstance(e, dict)]
        valores = [v for v in datos.values() if isinstance(v, dict)]
        if valores and all("bookmakerOdds" in v for v in valores):
            return valores
    return []


def descargar_oddspapi(api_key: str) -> Callable[[str, list[int]], list[dict[str, Any]]]:
    """Fetcher real. Nunca registra la URL (lleva la clave en la query)."""

    def fetcher(casa: str, tournament_ids: list[int]) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode(
            {
                "tournamentIds": ",".join(str(i) for i in tournament_ids),
                "bookmaker": casa,
                "apiKey": api_key,
            }
        )
        peticion = urllib.request.Request(
            f"{API_BASE}/odds-by-tournaments?{params}",
            headers={"Accept": "application/json", "User-Agent": "ElChivatoDelOver/1.5"},
        )
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            datos = json.loads(respuesta.read().decode("utf-8"))
        return _eventos_de_respuesta(datos)

    return fetcher


def descargar_participantes(api_key: str) -> Callable[[], dict[str, str]]:
    """Fetcher de /v4/participants (id -> nombre). Nunca registra la URL."""

    def fetcher() -> dict[str, str]:
        params = urllib.parse.urlencode(
            {"sportId": SPORT_ID_FUTBOL, "language": "en", "apiKey": api_key}
        )
        peticion = urllib.request.Request(
            f"{API_BASE}/participants?{params}",
            headers={"Accept": "application/json", "User-Agent": "ElChivatoDelOver/1.5"},
        )
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            datos = json.loads(respuesta.read().decode("utf-8"))
        return _participantes_de_respuesta(datos)

    return fetcher


def _muestra_diagnostico(eventos_por_casa: dict[str, list[dict[str, Any]]]) -> None:
    """Si no emparejó nada, muestra hasta 3 eventos para ver qué llegó."""
    vistos: set[str] = set()
    mostrados = 0
    for casa, eventos in eventos_por_casa.items():
        for evento in eventos:
            if mostrados >= 3:
                return
            clave = str(evento.get("fixtureId") or id(evento))
            if clave in vistos:
                continue
            vistos.add(clave)
            local, visitante = _nombres_evento(evento)
            print(
                "[CUOTAS] muestra {casa}: {local} vs {visitante} "
                "(ids {id1}/{id2}) startTime={start} tournamentId={tid} "
                "claves={claves}".format(
                    casa=casa,
                    local=local or "?",
                    visitante=visitante or "?",
                    id1=evento.get("participant1Id"),
                    id2=evento.get("participant2Id"),
                    start=evento.get("startTime"),
                    tid=evento.get("tournamentId"),
                    claves=",".join(sorted(evento)),
                )
            )
            mostrados += 1


def ejecutar(
    payload: dict[str, Any],
    api_key: str | None,
    fetcher: Callable[[str, list[int]], list[dict[str, Any]]] | None = None,
    fetcher_participantes: Callable[[], dict[str, str]] | None = None,
    max_peticiones: int = MAX_PETICIONES_DEFECTO,
    ventana_horas: int = VENTANA_HORAS_DEFECTO,
    comision: float = COMISION_EXCHANGE_DEFECTO,
    casas: list[str] | None = None,
    ahora: datetime | None = None,
    pausa_seg: float = PAUSA_SEG_DEFECTO,
) -> dict[str, Any]:
    """Punto de entrada testeable. Sin clave: cero llamadas, payload intacto.

    El presupuesto duro incluye la petición de /participants que resuelve
    los nombres (odds-by-tournaments solo trae IDs): se reserva 1 y el
    resto va a cuotas. Si los eventos ya trajeran nombres, esa petición
    se ahorra y el total queda por debajo del presupuesto.
    """
    ahora = ahora or datetime.now(timezone.utc)
    if not api_key:
        return {
            "peticiones": 0,
            "partidos_con_cuota": 0,
            "sin_emparejar": 0,
            "fuera_ventana": 0,
            "omitido": True,
        }
    fetcher = fetcher or descargar_oddspapi(api_key)
    casas = casas or CASAS_DEFECTO
    codigos = ligas_necesarias(payload.get("partidos") or [], ahora, ventana_horas)
    # Reserva de 1 petición para participants; mínimo útil: 2 en total.
    plan = planificar_peticiones(codigos, casas, max(0, max_peticiones - 1))
    eventos_por_casa: dict[str, list[dict[str, Any]]] = {}
    cache: dict[tuple[str, tuple[int, ...]], list[dict[str, Any]]] = {}
    peticiones = 0
    for casa, tournament_ids in plan:
        clave_cache = (casa, tuple(tournament_ids))
        if clave_cache in cache:
            eventos = cache[clave_cache]
        else:
            if peticiones and pausa_seg:
                time.sleep(pausa_seg)
            try:
                eventos = fetcher(casa, tournament_ids)
            except Exception as exc:  # sin clave en el mensaje: no hay URL
                print(f"[CUOTAS] {casa}: error {type(exc).__name__}, se sigue sin esa casa.")
                eventos = []
            peticiones += 1
            cache[clave_cache] = eventos
            print(
                f"[CUOTAS] {casa} ligas {tournament_ids}: {len(eventos)} eventos."
            )
        eventos_por_casa.setdefault(casa, []).extend(eventos)
    if eventos_por_casa and _faltan_nombres(eventos_por_casa):
        if peticiones >= max_peticiones:
            print("[CUOTAS] Sin presupuesto para /participants: eventos sin nombres.")
        else:
            if peticiones and pausa_seg:
                time.sleep(pausa_seg)
            fetcher_participantes = fetcher_participantes or descargar_participantes(api_key)
            try:
                participantes = fetcher_participantes()
            except Exception as exc:
                print(f"[CUOTAS] participants: error {type(exc).__name__}, sin nombres.")
                participantes = {}
            peticiones += 1
            resueltos = resolver_nombres(eventos_por_casa, participantes)
            print(
                f"[CUOTAS] participants: {len(participantes)} nombres, "
                f"{resueltos} lados resueltos."
            )
    resumen = enriquecer(payload, eventos_por_casa, ahora, comision, ventana_horas)
    # Snapshots para el detector de movimientos en papel: se extraen de
    # los eventos ya descargados, sin ninguna petición adicional. No se
    # guardan en el payload público; main() los pasa a movimientos.py.
    resumen["snapshot_movimientos"] = extraer_snapshots_movimientos(
        payload, eventos_por_casa, ahora, ventana_horas
    )
    if resumen["partidos_con_cuota"] == 0:
        _muestra_diagnostico(eventos_por_casa)
    payload["cuotas_reales"] = {
        "proveedor": "OddsPapi",
        "capturada_utc": ahora.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "peticiones": peticiones,
        "casas": casas,
        **{k: v for k, v in resumen.items() if k != "snapshot_movimientos"},
    }
    return {"peticiones": peticiones, "omitido": False, **resumen}

def registrar_senales(payload: dict[str, Any], ruta: Path,
                      umbral: float = UMBRAL_SENAL_EV_AJUSTADO) -> int:
    """Append-only: primera señal por fixture+mercado+casa con EV ajustado.

    Registro derivado mínimo (una cuota por señal) para evaluar CLV en
    papel; nunca payloads crudos. Ver docs/senales-clv.md.
    """
    existentes: set[str] = set()
    if ruta.exists():
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            try:
                existentes.add(json.loads(linea)["signal_id"])
            except Exception:
                continue
    nuevas = []
    for partido in payload.get("partidos") or []:
        for clave, mercado in (partido.get("mercados") or {}).items():
            cr = mercado.get("cuota_real") if isinstance(mercado, dict) else None
            if not cr or not cr.get("fixture_id"):
                continue
            if (cr.get("ev_ajustado_pct") or -999) < umbral:
                continue
            sid = f"{cr['fixture_id']}:{clave}:{cr['casa_slug']}"
            if sid in existentes:
                continue
            existentes.add(sid)
            nuevas.append({
                "signal_id": sid,
                "capturada_en": cr["capturada_utc"],
                "fixture_id": cr["fixture_id"],
                "liga": (partido.get("liga") or {}).get("codigo"),
                "local": partido.get("local"), "visitante": partido.get("visitante"),
                "kickoff": partido.get("fecha_utc"),
                "mercado": clave, "market_id": MERCADOS_TOTALS.get(clave),
                "bookmaker": cr["casa_slug"],
                "cuota_capturada": cr["cuota_over"],
                "cuota_efectiva": cr["cuota_efectiva_over"],
                "prob_modelo_pct": mercado.get("prob_pct"),
                "prob_mercado_sin_margen_pct": cr["prob_mercado_sin_margen_pct"],
                "prob_ajustada_pct": cr["prob_ajustada_pct"],
                "ev_bruto_pct": cr["ev_neto_pct"],
                "ev_ajustado_pct": cr["ev_ajustado_pct"],
                "umbral_ev_ajustado": umbral,
                "estado": "pendiente", "cierre": None,
            })
    if nuevas:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with ruta.open("a", encoding="utf-8") as f:
            for s in nuevas:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")
    return len(nuevas)


def _procesar_movimientos(snapshots: list[dict[str, Any]], ruta: Path,
                          comision: float) -> None:
    """Detector en papel: local, sin red. Nunca tumba el enriquecimiento."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import movimientos

        resumen = movimientos.procesar_en_disco(
            snapshots,
            ruta.parent / "movimientos_estado.json",
            ruta.parent / "movimientos.jsonl",
            datetime.now(timezone.utc),
            comision=comision,
        )
        print(
            "[MOVIMIENTOS] {snapshots} snapshots, {candidatos} candidatos, "
            "{entradas} entradas, {cierres} cierres, {descartes} descartes; "
            "{posiciones_abiertas} posiciones abiertas en papel.".format(**resumen)
        )
    except Exception as exc:
        print(f"[MOVIMIENTOS] error {type(exc).__name__}: se sigue sin registro.")


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    ruta = Path(argv[0]) if argv else Path("data/partidos_hoy.json")
    api_key = os.environ.get("ODDS_API_KEY", "").strip() or None
    if not api_key:
        print("[CUOTAS] Sin ODDS_API_KEY: se salta limpio, cero llamadas.")
        # Solo cierre local por tiempo de posiciones en papel vencidas,
        # con el último precio guardado. Cero llamadas de red.
        _procesar_movimientos([], ruta, COMISION_EXCHANGE_DEFECTO)
        return 0
    if not ruta.exists():
        print(f"[CUOTAS] No existe {ruta}; nada que enriquecer.")
        return 0
    payload = json.loads(ruta.read_text(encoding="utf-8"))
    casas = [c.strip() for c in os.environ.get("CUOTAS_BOOKMAKERS", "").split(",") if c.strip()]
    resumen = ejecutar(
        payload,
        api_key,
        max_peticiones=int(os.environ.get("CUOTAS_MAX_PETICIONES", MAX_PETICIONES_DEFECTO)),
        ventana_horas=int(os.environ.get("CUOTAS_VENTANA_HORAS", VENTANA_HORAS_DEFECTO)),
        comision=float(os.environ.get("CUOTAS_COMISION_EXCHANGE", COMISION_EXCHANGE_DEFECTO)),
        casas=casas or None,
    )
    ruta.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _procesar_movimientos(
        resumen.pop("snapshot_movimientos", []),
        ruta,
        float(os.environ.get("CUOTAS_COMISION_EXCHANGE", COMISION_EXCHANGE_DEFECTO)),
    )
    n_senales = registrar_senales(payload, ruta.parent / "senales.jsonl")
    if n_senales:
        print(f"[CUOTAS] {n_senales} señales en papel registradas.")
    print(
        "[CUOTAS] {peticiones} peticiones, {partidos_con_cuota} partidos con cuota, "
        "{sin_emparejar} sin emparejar, {fuera_ventana} fuera de ventana.".format(**resumen)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

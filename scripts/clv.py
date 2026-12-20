#!/usr/bin/env python3
"""Evalúa CLV de señales en papel contra cuota de cierre (OddsPapi histórico).

/v4/historical-odds no consume cuota mensual (doc oficial), pero se
rechaza si la cuota mensual está agotada: ante ese error se sale sin
tocar nada. Rate limit 3 s: pausa 3,5 s. Cierre = última fila active
con createdAt < kickoff programado (startTime), no trueStartTime.
Solo se guarda el cierre derivado, nunca el payload crudo.
Ver docs/senales-clv.md.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

API_BASE = "https://api.oddspapi.io/v4"
BENCHMARK_DEFECTO = "pinnacle+30"
CASAS_EXCHANGE = {"betfair-ex", "polymarket", "kalshi", "matchbook"}
PAUSA_SEG = 3.5
ESPERA_TRAS_KICKOFF_H = 6
MAX_SENALES_EJECUCION = 60


def _parse_fecha(texto: str | None) -> datetime | None:
    if not texto:
        return None
    try:
        return datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None


def cierre_de_historico(datos: Any, casa: str, market_id: int,
                        outcome_id: int, kickoff: datetime) -> float | None:
    try:
        filas = (datos["bookmakers"][casa]["markets"][str(market_id)]
                 ["outcomes"][str(outcome_id)]["players"]["0"])
    except (KeyError, TypeError):
        return None
    if not isinstance(filas, list):
        return None
    mejor = mejor_fecha = None
    for fila in filas:
        if not isinstance(fila, dict) or fila.get("active") is False:
            continue
        fecha = _parse_fecha(fila.get("createdAt"))
        precio = fila.get("price")
        if fecha is None or fecha >= kickoff:
            continue
        if not isinstance(precio, (int, float)) or precio <= 1.0:
            continue
        if mejor_fecha is None or fecha > mejor_fecha:
            mejor, mejor_fecha = float(precio), fecha
    return mejor


def evaluar_senal(senal: dict[str, Any],
                  fetcher: Callable[[str, list[str], int], Any],
                  benchmark: str = BENCHMARK_DEFECTO) -> dict[str, Any] | None:
    kickoff = _parse_fecha(senal.get("kickoff"))
    market_id = senal.get("market_id")
    if kickoff is None or not isinstance(market_id, int):
        return None
    casa = senal.get("bookmaker") or ""
    casas = [benchmark]
    if casa and casa != benchmark and casa not in CASAS_EXCHANGE:
        casas.append(casa)
    datos_over = fetcher(senal["fixture_id"], casas, market_id)
    datos_under = fetcher(senal["fixture_id"], casas, market_id + 1)
    over_bench = cierre_de_historico(datos_over, benchmark, market_id, market_id, kickoff)
    under_bench = cierre_de_historico(datos_under, benchmark, market_id, market_id + 1, kickoff)
    if not over_bench or not under_bench:
        return None
    p_cierre = (1 / over_bench) / (1 / over_bench + 1 / under_bench)
    cuota_cap = senal["cuota_capturada"]
    cierre_misma = None
    if casa in casas:
        cierre_misma = cierre_de_historico(datos_over, casa, market_id, market_id, kickoff)
    senal["cierre"] = {
        "benchmark": benchmark,
        "cuota_cierre_over_bench": round(over_bench, 3),
        "cuota_cierre_under_bench": round(under_bench, 3),
        "cuota_cierre_misma_casa": round(cierre_misma, 3) if cierre_misma else None,
        "p_cierre_sin_margen_pct": round(p_cierre * 100, 2),
        "clv_precio_pct": round((cuota_cap / over_bench - 1) * 100, 2),
        "ev_vs_cierre_pct": round((p_cierre * cuota_cap - 1) * 100, 2),
    }
    senal["estado"] = "evaluada"
    return senal


def descargar_historico(api_key: str) -> Callable[[str, list[str], int], Any]:
    def fetcher(fixture_id: str, casas: list[str], outcome_id: int) -> Any:
        params = urllib.parse.urlencode({
            "fixtureId": fixture_id, "bookmakers": ",".join(casas),
            "outcomeId": outcome_id, "apiKey": api_key,
        })
        peticion = urllib.request.Request(
            f"{API_BASE}/historical-odds?{params}",
            headers={"Accept": "application/json", "User-Agent": "ElChivatoDelOver/1.6"},
        )
        with urllib.request.urlopen(peticion, timeout=60) as respuesta:
            return json.loads(respuesta.read().decode("utf-8"))
    return fetcher


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    ruta = Path(argv[0]) if argv else Path("data/senales.jsonl")
    api_key = os.environ.get("ODDS_API_KEY", "").strip()
    if not api_key:
        print("[CLV] Sin ODDS_API_KEY: nada que evaluar.")
        return 0
    if not ruta.exists():
        print("[CLV] Sin señales registradas todavía.")
        return 0
    senales = [json.loads(l) for l in ruta.read_text(encoding="utf-8").splitlines() if l.strip()]
    ahora = datetime.now(timezone.utc)
    fetcher_real = descargar_historico(api_key)
    llamadas = 0

    def fetcher(fixture_id: str, casas: list[str], outcome_id: int) -> Any:
        nonlocal llamadas
        if llamadas:
            time.sleep(PAUSA_SEG)
        llamadas += 1
        return fetcher_real(fixture_id, casas, outcome_id)

    evaluadas = 0
    for senal in senales:
        if evaluadas >= MAX_SENALES_EJECUCION:
            break
        if senal.get("estado") != "pendiente":
            continue
        kickoff = _parse_fecha(senal.get("kickoff"))
        if kickoff is None or kickoff + timedelta(hours=ESPERA_TRAS_KICKOFF_H) > ahora:
            continue
        try:
            if evaluar_senal(senal, fetcher) is not None:
                evaluadas += 1
        except urllib.error.HTTPError as exc:
            print(f"[CLV] HTTP {exc.code}: se deja para otro día.")
            break
        except Exception as exc:
            print(f"[CLV] error {type(exc).__name__} en {senal.get('signal_id')}, se sigue.")
    if evaluadas:
        ruta.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in senales) + "\n",
                        encoding="utf-8")
    print(f"[CLV] {evaluadas} señales evaluadas, {llamadas} llamadas históricas (sin cuota).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

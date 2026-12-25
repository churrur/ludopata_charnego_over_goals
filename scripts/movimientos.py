#!/usr/bin/env python3
"""Detector en papel de movimientos de cuotas pre-partido (momentum).

Reutiliza los snapshots que scripts/cuotas.py ya descarga de OddsPapi
(2 ejecuciones/día, presupuesto duro de 4 peticiones por ejecución):
este módulo no hace ninguna llamada de red. Sin clave de OddsPapi no
llegan snapshots nuevos y solo se cierran por tiempo, con el último
precio guardado, las posiciones vencidas (operación local).

Estrategia en papel (aprobada por John el 2026-12-25):
- Ventana: detección entre 48 y 12 horas antes del inicio.
- Señal: la probabilidad implícita sin margen en Betfair Exchange sube
  >= umbral (variantes 2, 3 y 4 puntos porcentuales, registradas en
  paralelo para comparar sin cherry-picking) entre dos snapshots
  separados como máximo 12 horas.
- Confirmación: el siguiente snapshot conserva >= 70% de la subida.
  La entrada simulada es en ese snapshot de confirmación, al back
  disponible en Betfair. Si no confirma o no pasa los filtros, el
  candidato se descarta y queda registrado el motivo.
- Filtros de entrada: cuota back entre 1.50 y 3.50; liquidez back y
  lay >= 100 EUR en el mejor nivel; spread (lay/back - 1) <= 3%;
  Pinnacle se ha movido en la misma dirección >= 0,5 puntos entre el
  snapshot base y el de confirmación; el back de Betfair no está más
  de un 2% por debajo del precio justo de Pinnacle (1/prob sin margen).
- Salida simulada al lay disponible: objetivo si el beneficio igualado
  neto de comisión asegura >= +3% del stake; stop si la probabilidad
  sin margen devuelve >= 2 puntos desde la entrada; salida por tiempo
  1 hora antes del inicio si no toca objetivo ni stop.
- Stake simulado fijo de 20 EUR. Sin apuestas reales ni órdenes.
  Muestra objetivo: 100 señales cerradas por variante antes de sacar
  conclusiones sobre edge.

Persistencia (mismo mecanismo que data/senales.jsonl: archivos en el
repo que el workflow principal commitea):
- data/movimientos_estado.json: snapshots recientes, candidatos y
  posiciones abiertas.
- data/movimientos.jsonl: registro append-only de eventos (candidato,
  descarte, entrada y cierre con el detalle completo).

Limitación conocida: el cron actual (07:23 y 12:17 UTC) deja un hueco
nocturno de ~19 h, así que los pares de snapshots separados <= 12 h son
en la práctica el de la mañana->mediodía. La confirmación llega en el
siguiente snapshot disponible, aunque sea al día siguiente.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Umbrales aprobados. Las tres variantes corren en paralelo sobre los
# mismos snapshots; las posiciones de variantes distintas sobre la misma
# selección están correlacionadas y no deben sumarse como independientes.
UMBRALES_PP = (2.0, 3.0, 4.0)
VENTANA_MAX_HORAS = 48.0
VENTANA_MIN_HORAS = 12.0
SEPARACION_MAX_HORAS = 12.0
CONFIRMACION_MIN = 0.70
CUOTA_MIN = 1.50
CUOTA_MAX = 3.50
LIQUIDEZ_MIN_EUR = 100.0
SPREAD_MAX = 0.03
SHARP_MIN_PP = 0.5
DESVIO_MAX_JUSTO = 0.02  # back >= precio_justo_pinnacle * (1 - 0.02)
OBJETIVO_NETO_PCT = 3.0
STOP_PP = 2.0
SALIDA_ANTES_HORAS = 1.0
STAKE_SIMULADO_EUR = 20.0
COMISION_DEFECTO = 0.02
MUESTRA_OBJETIVO = 100


def _parse_fecha(texto: str | None) -> datetime | None:
    if not texto:
        return None
    try:
        fecha = datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None
    return fecha if fecha.tzinfo else fecha.replace(tzinfo=timezone.utc)


def _fmt(fecha: datetime) -> str:
    return fecha.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clave_seleccion(snap: dict[str, Any]) -> str:
    return f"{snap['fixture_id']}:{snap['mercado']}:{snap['seleccion']}"


def beneficio_igualado_neto(
    stake: float, cuota_back: float, cuota_lay: float, comision: float
) -> dict[str, float]:
    """Green book: lay que iguala el resultado en ambos desenlaces.

    La comisión de Betfair se aplica sobre el beneficio neto del
    mercado; si el igualado es negativo no hay comisión que descontar.
    """
    stake_lay = stake * cuota_back / cuota_lay
    bruto = stake_lay - stake
    neto = bruto * (1.0 - comision) if bruto > 0 else bruto
    return {
        "stake_lay_eur": round(stake_lay, 2),
        "beneficio_bruto_eur": round(bruto, 2),
        "beneficio_neto_eur": round(neto, 2),
        "beneficio_neto_pct": round(neto / stake * 100.0, 2) if stake else 0.0,
    }


def _prob_betfair(snap: dict[str, Any]) -> float | None:
    prob = (snap.get("betfair") or {}).get("prob_sin_margen")
    return float(prob) if isinstance(prob, (int, float)) else None


def _prob_pinnacle(snap: dict[str, Any]) -> float | None:
    prob = (snap.get("pinnacle") or {}).get("prob_sin_margen")
    return float(prob) if isinstance(prob, (int, float)) else None


def _horas_antes(snap: dict[str, Any]) -> float | None:
    kickoff = _parse_fecha(snap.get("kickoff"))
    captura = _parse_fecha(snap.get("capturada_utc"))
    if kickoff is None or captura is None:
        return None
    return (kickoff - captura).total_seconds() / 3600.0


def _filtros_entrada(
    base: dict[str, Any], confirmacion: dict[str, Any]
) -> str | None:
    """None si pasa; si no, el motivo de descarte."""
    betfair = confirmacion.get("betfair") or {}
    back = betfair.get("back")
    lay = betfair.get("lay")
    if not isinstance(back, (int, float)) or not (CUOTA_MIN <= back <= CUOTA_MAX):
        return "cuota_fuera_de_rango"
    if not isinstance(lay, (int, float)) or lay <= 1.0:
        return "sin_lay"
    if lay < back:
        return "libro_cruzado"
    if lay / back - 1.0 > SPREAD_MAX:
        return "spread_amplio"
    for campo in ("back_size_eur", "lay_size_eur"):
        liquidez = betfair.get(campo)
        if not isinstance(liquidez, (int, float)) or liquidez < LIQUIDEZ_MIN_EUR:
            return "liquidez_insuficiente"
    prob_sharp_base = _prob_pinnacle(base)
    prob_sharp_conf = _prob_pinnacle(confirmacion)
    if prob_sharp_base is None or prob_sharp_conf is None:
        return "sin_referencia_sharp"
    if (prob_sharp_conf - prob_sharp_base) * 100.0 < SHARP_MIN_PP:
        return "sharp_no_confirma"
    precio_justo = 1.0 / prob_sharp_conf if prob_sharp_conf > 0 else None
    if precio_justo is None or back < precio_justo * (1.0 - DESVIO_MAX_JUSTO):
        return "betfair_bajo_precio_justo"
    return None


def _resumen_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    betfair = snap.get("betfair") or {}
    prob = _prob_betfair(snap)
    prob_sharp = _prob_pinnacle(snap)
    return {
        "capturada_utc": snap.get("capturada_utc"),
        "back": betfair.get("back"),
        "lay": betfair.get("lay"),
        "prob_sin_margen_pct": round(prob * 100, 2) if prob is not None else None,
        "prob_pinnacle_pct": round(prob_sharp * 100, 2) if prob_sharp is not None else None,
    }


class RegistroMovimientos:
    """Estado en papel: snapshots, candidatos y posiciones abiertas."""

    def __init__(self, estado: dict[str, Any] | None = None,
                 comision: float = COMISION_DEFECTO):
        estado = estado or {}
        self.snapshots: list[dict[str, Any]] = estado.get("snapshots") or []
        self.candidatos: list[dict[str, Any]] = estado.get("candidatos") or []
        self.posiciones: list[dict[str, Any]] = estado.get("posiciones") or []
        self.comision = comision
        self.eventos: list[dict[str, Any]] = []

    def a_estado(self) -> dict[str, Any]:
        return {
            "snapshots": self.snapshots,
            "candidatos": self.candidatos,
            "posiciones": self.posiciones,
        }

    # -- detección ------------------------------------------------------
    def _ultimo_snapshot(self, clave: str, antes_de: datetime) -> dict | None:
        previos = [
            s for s in self.snapshots
            if clave_seleccion(s) == clave
            and (_parse_fecha(s.get("capturada_utc")) or antes_de) < antes_de
        ]
        if not previos:
            return None
        return max(previos, key=lambda s: s["capturada_utc"])

    def _ya_existe(self, clave: str, umbral: float) -> bool:
        return any(
            c["clave"] == clave and c["umbral_pp"] == umbral
            for c in self.candidatos
        ) or any(
            p["clave"] == clave and p["umbral_pp"] == umbral
            for p in self.posiciones
        )

    def _detectar(self, snap: dict[str, Any]) -> None:
        horas = _horas_antes(snap)
        if horas is None or not (VENTANA_MIN_HORAS <= horas <= VENTANA_MAX_HORAS):
            return
        prob = _prob_betfair(snap)
        captura = _parse_fecha(snap.get("capturada_utc"))
        if prob is None or captura is None:
            return
        clave = clave_seleccion(snap)
        previo = self._ultimo_snapshot(clave, captura)
        if previo is None:
            return
        prob_previa = _prob_betfair(previo)
        captura_previa = _parse_fecha(previo.get("capturada_utc"))
        if prob_previa is None or captura_previa is None:
            return
        separacion_h = (captura - captura_previa).total_seconds() / 3600.0
        if not (0 < separacion_h <= SEPARACION_MAX_HORAS):
            return
        subida_pp = (prob - prob_previa) * 100.0
        for umbral in UMBRALES_PP:
            if subida_pp < umbral or self._ya_existe(clave, umbral):
                continue
            candidato = {
                "clave": clave,
                "umbral_pp": umbral,
                "fixture_id": snap["fixture_id"],
                "liga": snap.get("liga"),
                "local": snap.get("local"),
                "visitante": snap.get("visitante"),
                "kickoff": snap.get("kickoff"),
                "mercado": snap["mercado"],
                "seleccion": snap["seleccion"],
                "snapshot_base": previo,
                "snapshot_senal": snap,
                "subida_pp": round(subida_pp, 2),
                "separacion_horas": round(separacion_h, 2),
            }
            self.candidatos.append(candidato)
            self.eventos.append({
                "tipo": "candidato",
                "clave": clave,
                "umbral_pp": umbral,
                "kickoff": snap.get("kickoff"),
                "mercado": snap["mercado"],
                "seleccion": snap["seleccion"],
                "subida_pp": round(subida_pp, 2),
                "base": _resumen_snapshot(previo),
                "senal": _resumen_snapshot(snap),
            })

    # -- confirmación / entrada -----------------------------------------
    def _confirmar(self, snap: dict[str, Any]) -> None:
        clave = clave_seleccion(snap)
        captura = _parse_fecha(snap.get("capturada_utc"))
        prob = _prob_betfair(snap)
        if captura is None or prob is None:
            return
        quedan = []
        for candidato in self.candidatos:
            senal = candidato["snapshot_senal"]
            if candidato["clave"] != clave or senal["capturada_utc"] >= snap["capturada_utc"]:
                quedan.append(candidato)
                continue
            base = candidato["snapshot_base"]
            prob_base = _prob_betfair(base)
            prob_senal = _prob_betfair(senal)
            subida = prob_senal - prob_base
            conservado = (prob - prob_base) / subida if subida > 0 else 0.0
            motivo = None
            if conservado < CONFIRMACION_MIN:
                motivo = "no_confirma"
            else:
                motivo = _filtros_entrada(base, snap)
            if motivo:
                self.eventos.append({
                    "tipo": "descarte",
                    "clave": clave,
                    "umbral_pp": candidato["umbral_pp"],
                    "motivo": motivo,
                    "conservado_pct": round(conservado * 100, 1),
                    "confirmacion": _resumen_snapshot(snap),
                })
                continue
            betfair = snap["betfair"]
            posicion = {
                "clave": clave,
                "umbral_pp": candidato["umbral_pp"],
                "fixture_id": snap["fixture_id"],
                "liga": snap.get("liga"),
                "local": snap.get("local"),
                "visitante": snap.get("visitante"),
                "kickoff": snap.get("kickoff"),
                "mercado": snap["mercado"],
                "seleccion": snap["seleccion"],
                "stake_simulado_eur": STAKE_SIMULADO_EUR,
                "comision": self.comision,
                "entrada_utc": snap["capturada_utc"],
                "cuota_back_entrada": betfair["back"],
                "prob_entrada": prob,
                "subida_pp": candidato["subida_pp"],
                "conservado_pct": round(conservado * 100, 1),
                "snapshots": [
                    _resumen_snapshot(base),
                    _resumen_snapshot(senal),
                    _resumen_snapshot(snap),
                ],
                "peor_beneficio_neto_pct": None,
                "max_caida_prob_pp": 0.0,
                "ultimo_snapshot": snap,
            }
            self.posiciones.append(posicion)
            self.eventos.append({
                "tipo": "entrada",
                "clave": clave,
                "umbral_pp": candidato["umbral_pp"],
                "kickoff": snap.get("kickoff"),
                "mercado": snap["mercado"],
                "seleccion": snap["seleccion"],
                "stake_simulado_eur": STAKE_SIMULADO_EUR,
                "cuota_back_entrada": betfair["back"],
                "prob_entrada_pct": round(prob * 100, 2),
                "subida_pp": candidato["subida_pp"],
                "conservado_pct": round(conservado * 100, 1),
            })
        self.candidatos = quedan

    # -- salida ----------------------------------------------------------
    def _cerrar(self, posicion: dict[str, Any], snap: dict[str, Any],
                motivo: str) -> dict[str, Any]:
        betfair = snap.get("betfair") or {}
        lay = betfair.get("lay")
        prob_cierre = _prob_betfair(snap)
        prob_sharp_cierre = _prob_pinnacle(snap)
        cierre: dict[str, Any] = {
            "tipo": "cierre",
            "clave": posicion["clave"],
            "umbral_pp": posicion["umbral_pp"],
            "fixture_id": posicion["fixture_id"],
            "liga": posicion.get("liga"),
            "local": posicion.get("local"),
            "visitante": posicion.get("visitante"),
            "kickoff": posicion.get("kickoff"),
            "mercado": posicion["mercado"],
            "seleccion": posicion["seleccion"],
            "stake_simulado_eur": posicion["stake_simulado_eur"],
            "entrada_utc": posicion["entrada_utc"],
            "cuota_back_entrada": posicion["cuota_back_entrada"],
            "prob_entrada_pct": round(posicion["prob_entrada"] * 100, 2),
            "subida_pp": posicion["subida_pp"],
            "salida_utc": snap.get("capturada_utc"),
            "cuota_lay_salida": lay,
            "motivo_cierre": motivo,
            "snapshots": posicion["snapshots"],
            "peor_beneficio_neto_pct": posicion["peor_beneficio_neto_pct"],
            "max_caida_prob_pp": round(posicion["max_caida_prob_pp"], 2),
        }
        if isinstance(lay, (int, float)) and lay > 1.0:
            cierre.update(beneficio_igualado_neto(
                posicion["stake_simulado_eur"],
                posicion["cuota_back_entrada"],
                lay,
                posicion["comision"],
            ))
        # CLV: probabilidad de cierre (Pinnacle si hay, si no Betfair)
        # menos probabilidad de entrada, en puntos. Positivo = entramos
        # antes de que el mercado terminara de ajustar.
        prob_ref = prob_sharp_cierre if prob_sharp_cierre is not None else prob_cierre
        cierre["prob_cierre_pct"] = (
            round(prob_ref * 100, 2) if prob_ref is not None else None
        )
        cierre["prob_cierre_fuente"] = (
            "pinnacle" if prob_sharp_cierre is not None else "betfair"
        )
        cierre["clv_pp"] = (
            round((prob_ref - posicion["prob_entrada"]) * 100, 2)
            if prob_ref is not None else None
        )
        self.eventos.append(cierre)
        return cierre

    def _revisar_posiciones(self, snap: dict[str, Any]) -> None:
        clave = clave_seleccion(snap)
        prob = _prob_betfair(snap)
        betfair = snap.get("betfair") or {}
        lay = betfair.get("lay")
        quedan = []
        for posicion in self.posiciones:
            if posicion["clave"] != clave or snap["capturada_utc"] <= posicion["entrada_utc"]:
                quedan.append(posicion)
                continue
            posicion["snapshots"].append(_resumen_snapshot(snap))
            posicion["ultimo_snapshot"] = snap
            if prob is not None:
                caida_pp = (posicion["prob_entrada"] - prob) * 100.0
                posicion["max_caida_prob_pp"] = max(
                    posicion["max_caida_prob_pp"], caida_pp
                )
            beneficio = None
            if isinstance(lay, (int, float)) and lay > 1.0:
                beneficio = beneficio_igualado_neto(
                    posicion["stake_simulado_eur"],
                    posicion["cuota_back_entrada"],
                    lay,
                    posicion["comision"],
                )
                peor = posicion["peor_beneficio_neto_pct"]
                posicion["peor_beneficio_neto_pct"] = (
                    beneficio["beneficio_neto_pct"] if peor is None
                    else min(peor, beneficio["beneficio_neto_pct"])
                )
            horas = _horas_antes(snap)
            lay_liquido = (
                isinstance(betfair.get("lay_size_eur"), (int, float))
                and beneficio is not None
                and betfair["lay_size_eur"] >= beneficio["stake_lay_eur"]
            )
            motivo = None
            if beneficio and lay_liquido and beneficio["beneficio_neto_pct"] >= OBJETIVO_NETO_PCT:
                motivo = "objetivo"
            elif prob is not None and (posicion["prob_entrada"] - prob) * 100.0 >= STOP_PP:
                motivo = "stop"
            elif horas is not None and horas <= SALIDA_ANTES_HORAS:
                motivo = "tiempo"
            if motivo:
                self._cerrar(posicion, snap, motivo)
            else:
                quedan.append(posicion)
        self.posiciones = quedan

    def cerrar_vencidas(self, ahora: datetime) -> int:
        """Cierra por tiempo con el último precio guardado (sin red).

        Cubre posiciones cuyo partido ya está a <1 h (o empezó) y no ha
        llegado snapshot nuevo: se cierra con el último lay conocido y
        queda marcado el motivo para no mezclarlo con cierres con precio
        fresco.
        """
        quedan = []
        cerradas = 0
        for posicion in self.posiciones:
            kickoff = _parse_fecha(posicion.get("kickoff"))
            if kickoff is not None and ahora >= kickoff - timedelta(hours=SALIDA_ANTES_HORAS):
                self._cerrar(posicion, posicion["ultimo_snapshot"],
                             "tiempo_sin_snapshot_fresco")
                cerradas += 1
            else:
                quedan.append(posicion)
        self.posiciones = quedan
        # Candidatos sin confirmar cuyo partido ya casi empieza: fuera.
        self.candidatos = [
            c for c in self.candidatos
            if (_parse_fecha(c.get("kickoff")) or ahora) > ahora
        ]
        return cerradas

    # -- entrada principal ----------------------------------------------
    def procesar_snapshots(
        self, snapshots: list[dict[str, Any]], ahora: datetime
    ) -> dict[str, int]:
        """Procesa una tanda de snapshots de una ejecución de cuotas.py."""
        eventos_antes = len(self.eventos)
        for snap in sorted(snapshots, key=lambda s: s["capturada_utc"]):
            # Orden: primero salidas/confirmaciones con el precio nuevo,
            # después detección (el snapshot nuevo no se confirma a sí
            # mismo ni cierra posiciones abiertas en esta misma tanda).
            self._revisar_posiciones(snap)
            self._confirmar(snap)
            self._detectar(snap)
            self.snapshots.append(snap)
        self.cerrar_vencidas(ahora)
        self._podar(ahora)
        nuevos = self.eventos[eventos_antes:]
        return {
            "snapshots": len(snapshots),
            "candidatos": sum(1 for e in nuevos if e["tipo"] == "candidato"),
            "entradas": sum(1 for e in nuevos if e["tipo"] == "entrada"),
            "cierres": sum(1 for e in nuevos if e["tipo"] == "cierre"),
            "descartes": sum(1 for e in nuevos if e["tipo"] == "descarte"),
            "posiciones_abiertas": len(self.posiciones),
            "candidatos_pendientes": len(self.candidatos),
        }

    def _podar(self, ahora: datetime) -> None:
        limite = ahora - timedelta(hours=VENTANA_MAX_HORAS + 24)
        self.snapshots = [
            s for s in self.snapshots
            if (_parse_fecha(s.get("capturada_utc")) or ahora) >= limite
            and (_parse_fecha(s.get("kickoff")) or ahora) > ahora - timedelta(hours=2)
        ]


def procesar_en_disco(
    snapshots: list[dict[str, Any]],
    ruta_estado: Path,
    ruta_registro: Path,
    ahora: datetime,
    comision: float = COMISION_DEFECTO,
) -> dict[str, int]:
    """Carga estado, procesa snapshots, guarda estado y append de eventos."""
    estado: dict[str, Any] = {}
    if ruta_estado.exists():
        try:
            estado = json.loads(ruta_estado.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            estado = {}
    registro = RegistroMovimientos(estado, comision=comision)
    if snapshots:
        resumen = registro.procesar_snapshots(snapshots, ahora)
    else:
        cerradas = registro.cerrar_vencidas(ahora)
        resumen = {
            "snapshots": 0, "candidatos": 0, "entradas": 0,
            "cierres": cerradas, "descartes": 0,
            "posiciones_abiertas": len(registro.posiciones),
            "candidatos_pendientes": len(registro.candidatos),
        }
    ruta_estado.parent.mkdir(parents=True, exist_ok=True)
    ruta_estado.write_text(
        json.dumps(registro.a_estado(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if registro.eventos:
        with ruta_registro.open("a", encoding="utf-8") as f:
            for evento in registro.eventos:
                f.write(json.dumps(evento, ensure_ascii=False) + "\n")
    elif not ruta_registro.exists():
        ruta_registro.touch()
    return resumen

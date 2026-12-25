"""Tests del detector de movimientos en papel (sin red, snapshots mock)."""

import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def cargar(nombre):
    spec = importlib.util.spec_from_file_location(
        nombre, RAIZ / "scripts" / f"{nombre}.py"
    )
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


movimientos = cargar("movimientos")
cuotas = cargar("cuotas")

KICKOFF = "2026-12-27T20:00:00Z"


def snap(hora, prob, back, lay, prob_sharp, liquidez=500.0,
         mercado="over_2_5", seleccion="over", kickoff=KICKOFF):
    return {
        "fixture_id": "id1",
        "liga": "PL",
        "local": "Arsenal",
        "visitante": "Man City",
        "kickoff": kickoff,
        "mercado": mercado,
        "seleccion": seleccion,
        "capturada_utc": hora,
        "betfair": {
            "back": back,
            "back_size_eur": liquidez,
            "lay": lay,
            "lay_size_eur": liquidez,
            "prob_sin_margen": prob,
        },
        "pinnacle": {"precio": 1 / prob_sharp if prob_sharp else None,
                     "prob_sin_margen": prob_sharp},
    }


def serie_que_entra():
    """+3,3 pp en 5 h y confirmación al día siguiente."""
    return [
        snap("2026-12-26T08:00:00Z", 0.455, 2.20, 2.24, 0.450),
        snap("2026-12-26T13:00:00Z", 0.488, 2.05, 2.08, 0.480),
        snap("2026-12-27T08:00:00Z", 0.495, 2.02, 2.05, 0.490),
    ]


AHORA = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)


class TestBeneficioIgualado(unittest.TestCase):
    def test_objetivo_con_comision(self):
        r = movimientos.beneficio_igualado_neto(20.0, 2.05, 1.95, 0.02)
        self.assertAlmostEqual(r["stake_lay_eur"], 21.03, places=2)
        self.assertGreater(r["beneficio_neto_pct"], 3.0)

    def test_perdida_sin_comision(self):
        r = movimientos.beneficio_igualado_neto(20.0, 2.05, 2.15, 0.02)
        self.assertLess(r["beneficio_neto_eur"], 0)
        self.assertAlmostEqual(
            r["beneficio_neto_eur"], r["beneficio_bruto_eur"], places=2
        )


class TestDeteccionYEntrada(unittest.TestCase):
    def test_variantes_2_y_3_entran_la_4_no(self):
        registro = movimientos.RegistroMovimientos()
        resumen = registro.procesar_snapshots(serie_que_entra(), AHORA)
        self.assertEqual(resumen["candidatos"], 2)
        self.assertEqual(resumen["entradas"], 2)
        self.assertEqual(
            sorted(p["umbral_pp"] for p in registro.posiciones), [2.0, 3.0]
        )

    def test_separacion_mayor_12h_no_detecta(self):
        registro = movimientos.RegistroMovimientos()
        registro.procesar_snapshots([
            snap("2026-12-25T20:00:00Z", 0.455, 2.20, 2.24, 0.450),
            snap("2026-12-26T13:00:00Z", 0.488, 2.05, 2.08, 0.480),
        ], AHORA)
        self.assertEqual(registro.candidatos, [])

    def test_fuera_de_ventana_no_detecta(self):
        # Detección a 7 h del inicio: fuera de la ventana 48-12 h.
        registro = movimientos.RegistroMovimientos()
        registro.procesar_snapshots([
            snap("2026-12-27T08:00:00Z", 0.455, 2.20, 2.24, 0.450),
            snap("2026-12-27T13:00:00Z", 0.488, 2.05, 2.08, 0.480),
        ], datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(registro.candidatos, [])

    def test_no_confirma_descarta(self):
        serie = serie_que_entra()
        serie[2] = snap("2026-12-27T08:00:00Z", 0.460, 2.17, 2.20, 0.455)
        registro = movimientos.RegistroMovimientos()
        resumen = registro.procesar_snapshots(serie, AHORA)
        self.assertEqual(resumen["entradas"], 0)
        self.assertEqual(resumen["descartes"], 2)
        motivos = {e["motivo"] for e in registro.eventos if e["tipo"] == "descarte"}
        self.assertEqual(motivos, {"no_confirma"})

    def test_liquidez_insuficiente_descarta(self):
        serie = serie_que_entra()
        serie[2] = snap("2026-12-27T08:00:00Z", 0.495, 2.02, 2.05, 0.490,
                        liquidez=50.0)
        registro = movimientos.RegistroMovimientos()
        registro.procesar_snapshots(serie, AHORA)
        motivos = {e["motivo"] for e in registro.eventos if e["tipo"] == "descarte"}
        self.assertEqual(motivos, {"liquidez_insuficiente"})
        self.assertEqual(registro.posiciones, [])

    def test_sharp_no_confirma_descarta(self):
        serie = serie_que_entra()
        serie[2] = snap("2026-12-27T08:00:00Z", 0.495, 2.02, 2.05, 0.452)
        registro = movimientos.RegistroMovimientos()
        registro.procesar_snapshots(serie, AHORA)
        motivos = {e["motivo"] for e in registro.eventos if e["tipo"] == "descarte"}
        # Pinnacle apenas se mueve y además el back queda bajo el justo:
        # el primer filtro que salta es el sharp.
        self.assertEqual(motivos, {"sharp_no_confirma"})


class TestSalidas(unittest.TestCase):
    def _registro_con_posicion(self):
        registro = movimientos.RegistroMovimientos()
        registro.procesar_snapshots(serie_que_entra(), AHORA)
        return registro

    def test_objetivo_cierra_con_clv(self):
        registro = self._registro_con_posicion()
        registro.procesar_snapshots(
            [snap("2026-12-27T13:00:00Z", 0.510, 1.96, 1.92, 0.505)],
            datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc),
        )
        cierres = [e for e in registro.eventos if e["tipo"] == "cierre"]
        self.assertEqual(len(cierres), 2)
        self.assertEqual({c["motivo_cierre"] for c in cierres}, {"objetivo"})
        self.assertGreater(cierres[0]["beneficio_neto_pct"], 3.0)
        self.assertAlmostEqual(cierres[0]["clv_pp"], 1.0, places=2)
        self.assertEqual(registro.posiciones, [])

    def test_stop_si_devuelve_2_puntos(self):
        registro = self._registro_con_posicion()
        registro.procesar_snapshots(
            [snap("2026-12-27T13:00:00Z", 0.470, 2.13, 2.16, 0.465)],
            datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc),
        )
        cierres = [e for e in registro.eventos if e["tipo"] == "cierre"]
        self.assertEqual({c["motivo_cierre"] for c in cierres}, {"stop"})
        self.assertLess(cierres[0]["beneficio_neto_eur"], 0)
        self.assertGreaterEqual(cierres[0]["max_caida_prob_pp"], 2.0)

    def test_salida_por_tiempo_1h_antes(self):
        registro = self._registro_con_posicion()
        registro.procesar_snapshots(
            [snap("2026-12-27T19:30:00Z", 0.496, 2.02, 2.04, 0.491)],
            datetime(2026, 12, 27, 19, 30, tzinfo=timezone.utc),
        )
        cierres = [e for e in registro.eventos if e["tipo"] == "cierre"]
        self.assertEqual({c["motivo_cierre"] for c in cierres}, {"tiempo"})

    def test_cierre_vencida_sin_snapshot_fresco(self):
        registro = self._registro_con_posicion()
        cerradas = registro.cerrar_vencidas(
            datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(cerradas, 2)
        cierres = [e for e in registro.eventos if e["tipo"] == "cierre"]
        self.assertEqual(
            {c["motivo_cierre"] for c in cierres},
            {"tiempo_sin_snapshot_fresco"},
        )


class TestPersistencia(unittest.TestCase):
    def test_estado_y_registro_en_disco(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta_estado = Path(tmp) / "movimientos_estado.json"
            ruta_registro = Path(tmp) / "movimientos.jsonl"
            resumen = movimientos.procesar_en_disco(
                serie_que_entra(), ruta_estado, ruta_registro, AHORA
            )
            self.assertEqual(resumen["entradas"], 2)
            estado = json.loads(ruta_estado.read_text(encoding="utf-8"))
            self.assertEqual(len(estado["posiciones"]), 2)
            eventos = [
                json.loads(linea)
                for linea in ruta_registro.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(
                [e["tipo"] for e in eventos],
                ["candidato", "candidato", "entrada", "entrada"],
            )


def evento_mock(casa, precios_1x2, precios_totals, con_lay=False):
    def outcome(precio):
        datos = {"active": True, "price": precio}
        if con_lay:
            datos["exchangeMeta"] = {
                "availableToBack": [{"price": precio, "size": 900.0}],
                "availableToLay": [{"price": round(precio + 0.03, 2),
                                    "size": 700.0}],
            }
        return {"players": {"0": datos}}

    return {
        "fixtureId": "id1",
        "participant1Name": "Arsenal",
        "participant2Name": "Man City",
        "startTime": KICKOFF,
        "tournamentId": 17,
        "bookmakerOdds": {casa: {"bookmakerIsActive": True, "markets": {
            "101": {"marketActive": True, "outcomes": {
                str(101 + i): outcome(p) for i, p in enumerate(precios_1x2)
            }},
            "1010": {"marketActive": True, "outcomes": {
                "1010": outcome(precios_totals[0]),
                "1011": outcome(precios_totals[1]),
            }},
        }}},
    }


class TestExtraccionSnapshots(unittest.TestCase):
    def payload(self):
        return {"partidos": [{
            "liga": {"codigo": "PL"},
            "local": "Arsenal",
            "visitante": "Man City",
            "fecha_utc": KICKOFF,
            "mercados": {"over_2_5": {"prob": 0.55, "prob_pct": 55.0}},
        }]}

    def eventos(self):
        return {
            "betfair-ex": [evento_mock(
                "betfair-ex", [2.10, 3.40, 3.60], [2.05, 1.85], con_lay=True
            )],
            "pinnacle+30": [evento_mock(
                "pinnacle+30", [2.05, 3.45, 3.65], [2.00, 1.90]
            )],
        }

    def test_extrae_1x2_y_over_sin_llamadas(self):
        ahora = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
        snapshots = cuotas.extraer_snapshots_movimientos(
            self.payload(), self.eventos(), ahora
        )
        self.assertEqual(
            sorted((s["mercado"], s["seleccion"]) for s in snapshots),
            [("1x2", "empate"), ("1x2", "local"), ("1x2", "visitante"),
             ("over_2_5", "over")],
        )
        over = next(s for s in snapshots if s["mercado"] == "over_2_5")
        self.assertEqual(over["betfair"]["back"], 2.05)
        self.assertEqual(over["betfair"]["lay"], 2.08)
        self.assertEqual(over["betfair"]["lay_size_eur"], 700.0)
        probs_1x2 = sum(
            s["betfair"]["prob_sin_margen"]
            for s in snapshots if s["mercado"] == "1x2"
        )
        self.assertAlmostEqual(probs_1x2, 1.0)
        self.assertIsNotNone(over["pinnacle"]["prob_sin_margen"])

    def test_ejecutar_no_gasta_peticiones_extra(self):
        llamadas = []

        def fetcher(casa, ids):
            llamadas.append(casa)
            return self.eventos().get(casa, [])

        payload = self.payload()
        resumen = cuotas.ejecutar(
            payload, "clave-de-prueba", fetcher=fetcher,
            ahora=datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc),
            pausa_seg=0,
        )
        # Las mismas 3 casas de siempre; el detector no añade llamadas.
        self.assertEqual(resumen["peticiones"], 3)
        self.assertEqual(len(resumen["snapshot_movimientos"]), 4)
        self.assertNotIn("snapshot_movimientos", payload["cuotas_reales"])


if __name__ == "__main__":
    unittest.main()

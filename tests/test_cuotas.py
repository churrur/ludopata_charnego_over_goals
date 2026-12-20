"""Tests aislados de scripts/cuotas.py con mock de OddsPapi (sin red)."""

import contextlib
import copy
import importlib.util
import inspect
import io
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cuotas", RAIZ / "scripts" / "cuotas.py")
cuotas = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cuotas)

FIXTURE = json.loads((RAIZ / "tests" / "fixture_oddspapi.json").read_text(encoding="utf-8"))
AHORA = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def payload_base():
    return {
        "partidos": [
            {
                "id": "p1",
                "liga": {"codigo": "PL", "nombre": "Premier League"},
                "local": "Arsenal",
                "visitante": "Man City",
                "fecha_utc": "2026-12-21T20:00:00Z",
                "mercados": {
                    "over_1_5": {"prob": 0.80, "prob_pct": 80.0},
                    "over_2_5": {"prob": 0.55, "prob_pct": 55.0},
                    "over_3_5": {"prob": 0.30, "prob_pct": 30.0},
                },
            },
            {
                "id": "p2",
                "liga": {"codigo": "PL", "nombre": "Premier League"},
                "local": "Chelsea",
                "visitante": "Liverpool",
                "fecha_utc": "2026-12-21T21:00:00Z",
                "mercados": {"over_2_5": {"prob": 0.50, "prob_pct": 50.0}},
            },
        ]
    }


class TestCalculos(unittest.TestCase):
    def test_prob_sin_margen(self):
        self.assertAlmostEqual(cuotas.prob_sin_margen(2.0, 2.0), 0.5)
        self.assertAlmostEqual(cuotas.prob_sin_margen(1.95, 1.95), 0.5)
        self.assertIsNone(cuotas.prob_sin_margen(1.0, 2.0))

    def test_prob_ajustada_encoge_hacia_mercado(self):
        self.assertAlmostEqual(cuotas.prob_ajustada(0.60, 0.50), 0.525)
        self.assertAlmostEqual(cuotas.prob_ajustada(0.60, 0.50, a=0.5), 0.55)
        self.assertIsNone(cuotas.prob_ajustada(0.60, None))
        self.assertEqual(cuotas.A_ENCOGIMIENTO_DEFECTO, 0.25)

    def test_ev_neto_con_comision(self):
        efectiva = cuotas.cuota_efectiva(2.0, True, 0.02)
        self.assertAlmostEqual(efectiva, 1.98)
        self.assertAlmostEqual(cuotas.ev_pct(0.55, efectiva), 8.9)
        self.assertAlmostEqual(cuotas.cuota_efectiva(2.0, False, 0.02), 2.0)


class TestEmparejamiento(unittest.TestCase):
    def test_alias_y_fecha(self):
        partido = payload_base()["partidos"][0]
        evento = cuotas.emparejar_evento(partido, FIXTURE["pinnacle+30"])
        self.assertIsNotNone(evento)

    def test_sin_match_no_empareja(self):
        partido = payload_base()["partidos"][1]
        self.assertIsNone(cuotas.emparejar_evento(partido, FIXTURE["betfair-ex"]))

    def test_ambiguo_no_empareja(self):
        partido = payload_base()["partidos"][0]
        duplicado = [FIXTURE["pinnacle+30"][0], FIXTURE["pinnacle+30"][0]]
        self.assertIsNone(cuotas.emparejar_evento(partido, duplicado))


class TestEnriquecimiento(unittest.TestCase):
    def test_mejor_cuota_y_sharp(self):
        payload = payload_base()
        resumen = cuotas.enriquecer(payload, FIXTURE, AHORA, comision=0.02)
        self.assertEqual(resumen["partidos_con_cuota"], 1)
        self.assertEqual(resumen["sin_emparejar"], 1)
        m = payload["partidos"][0]["mercados"]["over_2_5"]["cuota_real"]
        # Betfair 2.00 con comisión 2% = 1.98 efectiva > Pinnacle 1.95.
        self.assertEqual(m["casa"], "Betfair Exchange")
        self.assertEqual(m["cuota_over"], 2.0)
        self.assertEqual(m["cuota_efectiva_over"], 1.98)
        self.assertEqual(m["prob_mercado_sin_margen_pct"], 50.0)
        self.assertEqual(m["ev_pct"], 10.0)
        self.assertEqual(m["ev_neto_pct"], 8.9)
        self.assertEqual(m["liquidez_eur"], 1500.0)
        self.assertEqual(m["referencia_sharp"]["casa"], "Pinnacle")
        self.assertEqual(m["referencia_sharp"]["cuota_over"], 1.95)

    def test_solo_sharp_cuando_no_hay_exchange(self):
        payload = payload_base()
        cuotas.enriquecer(payload, {"pinnacle+30": FIXTURE["pinnacle+30"]}, AHORA)
        m = payload["partidos"][0]["mercados"]["over_1_5"]["cuota_real"]
        self.assertEqual(m["casa"], "Pinnacle")
        self.assertFalse(m["es_exchange"])
        self.assertEqual(m["ev_pct"], m["ev_neto_pct"])


class TestPresupuestoYSinClave(unittest.TestCase):
    def test_sin_clave_cero_llamadas(self):
        llamadas = []

        def fetcher(casa, ids):
            llamadas.append((casa, ids))
            return []

        payload = payload_base()
        resumen = cuotas.ejecutar(payload, None, fetcher=fetcher, ahora=AHORA, pausa_seg=0)
        self.assertEqual(llamadas, [])
        self.assertTrue(resumen["omitido"])
        self.assertNotIn("cuotas_reales", payload)

    def test_presupuesto_duro(self):
        # 9 ligas activas: sin presupuesto serían 2+3+2=7 peticiones.
        codigos = list(cuotas.LIGAS_TOURNAMENT_ID)
        plan = cuotas.planificar_peticiones(codigos, cuotas.CASAS_DEFECTO, 4)
        self.assertEqual(len(plan), 4)
        self.assertEqual(plan[0][0], "pinnacle+30")
        # Exchange trocea de 3 en 3.
        plan_ex = cuotas.planificar_peticiones(codigos, ["betfair-ex"], 10)
        self.assertEqual([len(ids) for _, ids in plan_ex], [3, 3, 3])

    def test_ejecutar_cuenta_peticiones(self):
        llamadas = []

        def fetcher(casa, ids):
            llamadas.append(casa)
            return FIXTURE.get(casa, [])

        payload = payload_base()
        resumen = cuotas.ejecutar(
            payload, "clave-de-prueba", fetcher=fetcher, ahora=AHORA, pausa_seg=0
        )
        # Una liga activa: 1 petición por casa (3 casas).
        self.assertEqual(resumen["peticiones"], 3)
        self.assertEqual(resumen["partidos_con_cuota"], 1)
        self.assertEqual(payload["cuotas_reales"]["proveedor"], "OddsPapi")


def fixture_sin_nombres():
    """Como el payload real: solo participant1Id/2Id, sin nombres."""
    datos = copy.deepcopy(FIXTURE)
    ids = {"Arsenal": 101, "Manchester City": 102, "Man City": 102}
    for eventos in datos.values():
        for evento in eventos:
            evento["participant1Id"] = ids.get(evento.pop("participant1Name"), 999)
            evento["participant2Id"] = ids.get(evento.pop("participant2Name"), 998)
    return datos


class TestResolucionNombres(unittest.TestCase):
    def test_ejecutar_resuelve_via_participants(self):
        sin_nombres = fixture_sin_nombres()
        llamadas_participants = []

        def fetcher(casa, ids):
            return copy.deepcopy(sin_nombres.get(casa, []))

        def fetcher_participantes():
            llamadas_participants.append(1)
            return {"101": "Arsenal", "102": "Manchester City"}

        payload = payload_base()
        resumen = cuotas.ejecutar(
            payload,
            "clave-de-prueba",
            fetcher=fetcher,
            fetcher_participantes=fetcher_participantes,
            ahora=AHORA,
            pausa_seg=0,
        )
        self.assertEqual(llamadas_participants, [1])
        self.assertEqual(resumen["partidos_con_cuota"], 1)
        # 3 casas (1 liga) + 1 participants = 4, dentro del presupuesto.
        self.assertEqual(resumen["peticiones"], 4)

    def test_presupuesto_total_con_nueve_ligas(self):
        payload = {"partidos": []}
        for i, codigo in enumerate(cuotas.LIGAS_TOURNAMENT_ID):
            payload["partidos"].append(
                {
                    "id": f"p{i}",
                    "liga": {"codigo": codigo},
                    "local": "Arsenal",
                    "visitante": "Man City",
                    "fecha_utc": "2026-12-21T20:00:00Z",
                    "mercados": {"over_2_5": {"prob": 0.55}},
                }
            )
        llamadas = []

        def fetcher(casa, ids):
            llamadas.append(casa)
            return copy.deepcopy(fixture_sin_nombres().get(casa, []))

        resumen = cuotas.ejecutar(
            payload,
            "clave-de-prueba",
            fetcher=fetcher,
            fetcher_participantes=lambda: {"101": "Arsenal", "102": "Manchester City"},
            ahora=AHORA,
            pausa_seg=0,
        )
        # Reserva de participants: 3 de cuotas + 1 = 4 en total.
        self.assertEqual(len(llamadas), 3)
        self.assertEqual(resumen["peticiones"], 4)

    def test_diagnostico_sin_match_no_filtra_clave(self):
        def fetcher(casa, ids):
            return copy.deepcopy(fixture_sin_nombres().get(casa, []))

        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            cuotas.ejecutar(
                payload_base(),
                "clave-secreta-de-prueba",
                fetcher=fetcher,
                fetcher_participantes=lambda: {},
                ahora=AHORA,
                pausa_seg=0,
            )
        log = salida.getvalue()
        self.assertIn("eventos.", log)
        self.assertIn("muestra", log)
        self.assertIn("participant1Id", log)
        self.assertNotIn("clave-secreta-de-prueba", log)


class TestExchangeMetaYVentana(unittest.TestCase):
    def test_back_lay_ademas_de_available_to_back(self):
        evento = {
            "bookmakerOdds": {
                "betfair-ex": {
                    "markets": {
                        "1010": {
                            "marketActive": True,
                            "outcomes": {
                                "1010": {
                                    "players": {
                                        "0": {
                                            "active": True,
                                            "price": 2.0,
                                            "exchangeMeta": {
                                                "back": [{"price": 2.1, "size": 800.0}],
                                                "lay": [{"price": 2.12, "size": 500.0}],
                                            },
                                        }
                                    }
                                },
                                "1011": {"players": {"0": {"active": True, "price": 1.9}}},
                            },
                        }
                    }
                }
            }
        }
        cuotas_evento = cuotas.extraer_cuotas_evento(evento, "betfair-ex")
        self.assertEqual(cuotas_evento["over_2_5"]["cuota_over"], 2.1)
        self.assertEqual(cuotas_evento["over_2_5"]["liquidez_eur"], 800.0)

    def test_fuera_de_ventana_no_es_sin_emparejar(self):
        payload = payload_base()
        payload["partidos"][1]["fecha_utc"] = "2026-12-31T21:00:00Z"
        resumen = cuotas.enriquecer(payload, FIXTURE, AHORA)
        self.assertEqual(resumen["partidos_con_cuota"], 1)
        self.assertEqual(resumen["sin_emparejar"], 0)
        self.assertEqual(resumen["fuera_ventana"], 1)

    def test_pausa_por_defecto_supera_rate_limit(self):
        pausa = inspect.signature(cuotas.ejecutar).parameters["pausa_seg"].default
        self.assertGreaterEqual(pausa, 1.1)


if __name__ == "__main__":
    unittest.main()


class TestFase3(unittest.TestCase):
    def test_ev_ajustado_y_fixture_id(self):
        payload = payload_base()
        cuotas.enriquecer(payload, FIXTURE, AHORA)
        cr = payload["partidos"][0]["mercados"]["over_2_5"]["cuota_real"]
        self.assertIn("ev_ajustado_pct", cr)
        self.assertIn("prob_ajustada_pct", cr)
        self.assertEqual(cr["factor_encogimiento_a"], 0.25)
        self.assertLessEqual(abs(cr["ev_ajustado_pct"]), abs(cr["ev_neto_pct"]) + 5)
        self.assertFalse(cr["aviso_liga"])

    def test_aviso_liga_bl1(self):
        payload = payload_base()
        payload["partidos"][0]["liga"] = {"codigo": "BL1", "nombre": "Bundesliga"}
        cuotas.enriquecer(payload, FIXTURE, AHORA)
        cr = payload["partidos"][0]["mercados"]["over_2_5"]["cuota_real"]
        self.assertTrue(cr["aviso_liga"])

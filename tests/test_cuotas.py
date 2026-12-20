"""Tests aislados de scripts/cuotas.py con mock de OddsPapi (sin red)."""

import importlib.util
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


if __name__ == "__main__":
    unittest.main()

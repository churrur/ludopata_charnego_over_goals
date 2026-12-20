"""Tests aislados de scripts/clv.py y registro de señales (sin red)."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def cargar(nombre, ruta):
    spec = importlib.util.spec_from_file_location(nombre, RAIZ / ruta)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


clv = cargar("clv", "scripts/clv.py")
cuotas = cargar("cuotas", "scripts/cuotas.py")


def historico(precio_antes, precio_despues=9.99):
    return {"bookmakers": {"pinnacle+30": {"markets": {"1010": {"outcomes": {
        "1010": {"players": {"0": [
            {"createdAt": "2026-12-21T19:00:00Z", "price": precio_antes, "active": True},
            {"createdAt": "2026-12-21T20:30:00Z", "price": precio_despues, "active": True},
        ]}},
        "1011": {"players": {"0": [
            {"createdAt": "2026-12-21T19:00:00Z", "price": 1.95, "active": True},
        ]}},
    }}}}}}


class TestCLV(unittest.TestCase):
    def senal(self):
        return {
            "signal_id": "id1:over_2_5:betfair-ex", "fixture_id": "id1",
            "kickoff": "2026-12-21T20:00:00Z", "mercado": "over_2_5",
            "market_id": 1010, "bookmaker": "betfair-ex",
            "cuota_capturada": 2.10, "estado": "pendiente", "cierre": None,
        }

    def test_cierre_antes_de_kickoff(self):
        llamadas = []

        def fetcher(fixture_id, casas, outcome_id):
            llamadas.append((fixture_id, casas, outcome_id))
            return historico(2.00)

        s = clv.evaluar_senal(self.senal(), fetcher)
        self.assertEqual(s["estado"], "evaluada")
        self.assertEqual(s["cierre"]["cuota_cierre_over_bench"], 2.00)
        self.assertAlmostEqual(s["cierre"]["clv_precio_pct"], 5.0)
        self.assertAlmostEqual(s["cierre"]["ev_vs_cierre_pct"], 3.67, places=1)
        self.assertEqual(len(llamadas), 2)

    def test_sin_datos_queda_pendiente(self):
        s = self.senal()
        self.assertIsNone(clv.evaluar_senal(s, lambda *a: {"bookmakers": {}}))
        self.assertEqual(s["estado"], "pendiente")


class TestRegistroSenales(unittest.TestCase):
    def payload(self, ev_ajustado):
        return {"partidos": [{
            "liga": {"codigo": "PL"}, "local": "Arsenal", "visitante": "Man City",
            "fecha_utc": "2026-12-21T20:00:00Z",
            "mercados": {"over_2_5": {"prob_pct": 55.0, "cuota_real": {
                "fixture_id": "id1", "casa_slug": "betfair-ex",
                "capturada_utc": "2026-12-21T12:00:00Z", "cuota_over": 2.0,
                "cuota_efectiva_over": 1.98, "prob_mercado_sin_margen_pct": 50.0,
                "prob_ajustada_pct": 51.3, "ev_neto_pct": 8.9,
                "ev_ajustado_pct": ev_ajustado,
            }}},
        }]}

    def test_registra_y_deduplica(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "senales.jsonl"
            self.assertEqual(cuotas.registrar_senales(self.payload(3.0), ruta), 1)
            self.assertEqual(cuotas.registrar_senales(self.payload(4.0), ruta), 0)
            linea = json.loads(ruta.read_text().splitlines()[0])
            self.assertEqual(linea["estado"], "pendiente")
            self.assertEqual(linea["market_id"], 1010)

    def test_bajo_umbral_no_registra(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "senales.jsonl"
            self.assertEqual(cuotas.registrar_senales(self.payload(1.0), ruta), 0)
            self.assertFalse(ruta.exists())


if __name__ == "__main__":
    unittest.main()

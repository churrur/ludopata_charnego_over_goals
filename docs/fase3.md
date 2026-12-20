# Fase 3 — mejora del modelo: xG, encogimiento y CLV

## Veredicto honesto

**El xG real mejora un poco la predicción, pero no crea edge demostrable,
y no hay hoy una fuente xG gratuita viable para producción.** Lo que sí
queda implementado es lo que los datos apoyan: encoger el EV hacia el
mercado, avisar de las ligas flojas y registrar señales en papel para
medir CLV antes de arriesgar un euro más.

## 1. xG real: experimento y fuentes

Experimento walk-forward (`scripts/backtest_xg.py`, xG Understat vía
archivo xGTables, validado contra Wayback en 4.525 partidos), mismos
**4.782 partidos** PL/PD/SA/BL1/FL1 2023/24–2025/26, Over 2.5:

| Variante | Log-loss | Brier | ROI EV≥5% suelo 1,70 MaxC | ROI AvgC |
|---|---:|---:|---:|---:|
| tiros 55% (actual) | 0,6823 | 0,2446 | −5,8% (n=1.410) | −7,6% (n=969) |
| xG 55% ×0,90 | 0,6813 | 0,2441 | −2,5% (n=1.172) | −5,1% (n=763) |
| xG 65% ×0,90 | 0,6806 | 0,2438 | −2,4% (n=1.146) | −5,5% (n=731) |
| mercado AvgC sin margen | 0,6661 | — | — | — |

Δ log-loss xG65 vs tiros = −0,0016, IC95% pareado [−0,0038, +0,0007]:
incluye cero. La mejora se concentra en Serie A; PL y FL1 empeoran.
Emparejamiento 99,94% (5.253/5.256).

Fuentes: Understat caído desde 2026-11-02, sin API ni licencia, solo
5/9 ligas → no producción. FBref perdió el xG (Opta, ene-2026).
StatsBomb open data no cubre temporadas actuales. FotMob/Sofascore:
scraping contra términos. Candidatos si John quiere seguir:
**PitchAPI gratuita** (15.000 req/día, términos permisivos; verificar
Primeira Liga y re-backtestear con su xG, calibración distinta por
liga) o **Football Charts de pago** (9/9 ligas; app pública →
probablemente plan Comercial 39 €/mes). Ninguna activada: cambiar de
proveedor xG exige validar su calibración antes, no trasplantar el 0,90.

Aviso colateral: football-data.co.uk pide máx. 2 descargas
automatizadas/semana; producción descarga CSV 2×/día. Revisar.

## 2. Encogimiento hacia el mercado (implementado)

`prob_ajustada = 0,25·prob_modelo + 0,75·prob_mercado_sin_margen`,
`ev_ajustado_pct` junto al EV bruto en JSON y tarjeta; la ordenación
por EV usa el ajustado. Justificación fase 2 (log-loss Over 2.5):
a=1 → 0,6824; a=0,5 → 0,6724; a=0,25 → 0,6693; a=0 → 0,6675. a=0,25
conserva algo de señal sin creerse el desacuerdo entero con el precio.
Ojo: en la app el mercado es pre-partido (hasta 12 h antes), no cierre;
el encogimiento sigue siendo prudente, no una garantía.

## 3. Señales en papel y CLV (implementado + snippet pendiente)

Ver `docs/senales-clv.md`. Registro append-only en
`data/senales.jsonl` cuando EV ajustado ≥ 2% (primera señal por
fixture+mercado+casa), evaluador `scripts/clv.py` contra histórico
OddsPapi (gratis, no consume cuota; 2 llamadas/señal, pausa 3,5 s).
Falta que John pegue el workflow CLV y añada `data/senales.jsonl` al
commit del workflow de cuotas (snippets en el doc; la integración no
tiene permiso de workflows).

## 4. Ligas flojas (implementado como aviso)

BL1 y FL1 llevan «⚠️ liga floja en backtest» en tarjeta (ROI fase 2
−14,4% y −10,6%). No se borra ninguna liga: decide John.

## Siguiente paso recomendado

Mergear, pegar snippets de workflow, y dejar correr el registro en
papel unas semanas: con n≥100 señales, el CLV dirá si hay algo. En
paralelo, si John quiere, probar PitchAPI en sombra (clave gratuita,
backtest con su xG) antes de tocar producción.

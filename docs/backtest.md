# Backtest walk-forward — fase 2

## Veredicto honesto (leer esto primero)

**Con los pesos actuales no hay edge demostrable contra el mercado.**
En 9.041 partidos predichos sin fuga de datos, apostar Over 2.5 con las
reglas de John (suelo 1,70, EV del modelo ≥ +5%, stake plano) a la **mejor
cuota de cierre** del mercado (MaxC, el escenario más favorable posible)
da ROI **−2,9%** (n=2.363, IC95% [−7,6%, +1,7%]). A cuota media de cierre
(AvgC, más parecido a lo que se consigue de verdad) el ROI es **−7,8%**
(n=1.550, IC95% [−13,1%, −2,3%]: significativamente negativo). Contra
Pinnacle al cierre, −6,9% (n=1.787). Ningún umbral de EV (0–15%) ni quitar
el suelo convierte esto en positivo con significación. El modelo está
razonablemente calibrado en agregado, pero es **peor que el mercado**
(log-loss Over 2.5: 0,6824 modelo vs 0,6675 mercado sin margen, mismos
7.991 partidos), y encogerlo hacia el mercado mejora monótonamente hasta
a=0: la información del modelo, tal cual, no añade sobre el precio.

Esto no significa «la app no sirve»: significa que hoy es un radar de
probabilidad decente, no una máquina de value. Para ganar dinero haría
falta que el modelo supiera algo que el mercado no sabe, y de momento no
es el caso. Nada de esto garantiza resultados futuros en ningún sentido.

## Hallazgos que importan

1. **No hay xG nativo.** Los CSV de football-data.co.uk de las 8 ligas
   europeas no traen columnas HxG/AxG en ninguna temporada revisada
   (2023/24–2025/26): en producción el modelo va siempre en modo tiros
   (`csv_tiros`, peso 55%), y los pesos de xG nativo (65%, factor 0,90)
   nunca se activan. El Brasileirão no tiene CSV de tiros ni cuotas Over
   (solo 1X2 de cierre en `new/BRA.csv`): va solo con goles.
2. **Calibración**: en agregado buena (Over 2.5: prob. media 0,513 vs
   frecuencia 0,525), pero sesgada por zonas: infraestima los partidos
   cerrados (bin 0,3–0,4: predice 0,37, ocurre 0,45) y las ligas de
   muchos goles (PL: 0,560 vs 0,593; PPL: 0,503 vs 0,532; SA: 0,461 vs
   0,481), y sobreestima la Bundesliga (0,625 vs 0,608). Ese sesgo es
   justo lo que castiga al apostar: el «EV» aparece donde el modelo se
   equivoca a favor.
3. **Suelos**: quitar el suelo 1,70 mejora ligeramente el ROI a MaxC
   (−2,5% vs −2,9% a EV≥5%) porque la banda 1,40–1,70 es la menos mala
   (+1,9%, n=211, IC95% [−9,0%, +12,7%]; a EV>10%, +14,1% con n=88, sin
   significación). Pero a cuota media sigue en −7,6%. Conclusión: el
   suelo no protege de nada medible; bajarlo no crea edge, solo volumen.
   Si se baja, que sea con EV mínimo más alto en cuotas bajas, sabiendo
   que la evidencia es débil (muestras pequeñas, IC anchos).
4. **Bandas**: la peor es 2,20–2,60 (−8,8% a EV>5%, n=787, IC95%
   [−16,4%, −1,0%]): ahí el modelo «ve value» donde el mercado sabe más.
   Ninguna banda es significativamente positiva.
5. **Pesos**: la sensibilidad uno-a-uno apenas mueve el log-loss
   (0,6803–0,6859 en train) y ningún variante gana en validación de forma
   robusta; el ROI por variante baila entre −5% y +3% según temporada,
   señal de ruido, no de ajuste fino aprovechable. **No se propone cambio
   de pesos**: tocarlos con esta evidencia sería overfitting.
   Dato útil: peso_tiros=0 (solo goles) empeora el log-loss en train y
   validación; la señal de tiros sí aporta probabilidad, aunque no edge.
6. **Stake con bank ~2.000 €**: con este volumen de apuestas (2.363 en
   3 temporadas) y ROI negativo, cualquier stake arruina: plano 20 €
   pierde el bank entero; ¼ Kelly con tope 2% deja el bank en ~270 €
   (drawdown ~2.323 € desde el pico). Kelly con probabilidades mal
   calibradas amplifica el error. Hasta que haya edge demostrado, stake
   simbólico o nada; y si algún día lo hay, plano pequeño antes que Kelly.

## Metodología

- **Datos**: CSV de football-data.co.uk, temporadas 2023/24, 2024/25 y
  2025/26 completas para PL, ELC, PD, SA, BL1, FL1, DED, PPL (resultados,
  tiros HS/AS/HST/AST y cuotas Over/Under 2.5 de apertura y cierre:
  B365, Pinnacle `P`, Max, Avg y, desde 2024/25, Betfair Exchange `BFE`;
  Pinnacle deja de aparecer en la segunda mitad de 2025/26). Brasileirão
  2023–2025 desde `new/BRA.csv` (solo resultados y 1X2: calibración sin
  ROI). Solo hay cuotas Over 2.5 en los CSV: calibración para 1.5/2.5/3.5,
  ROI solo 2.5.
- **Walk-forward**: por liga-temporada, la predicción de cada fecha usa
  solo partidos con fecha estrictamente anterior de esa misma temporada
  (como producción, que usa la temporada en curso), con mínimo 30
  partidos previos de liga. Réplica de la lógica de
  `scripts/analizar_overs.py`: peligro de tiros 0,30·a puerta +
  0,06·fuera, escala a goles de liga, mezcla 55% tiros / 45% goles,
  time-decay 0,0045/día, prior 4, mezcla casa-fuera/global 55/45,
  exponente 0,92, Poisson + Dixon-Coles rho −0,11.
- **Desviaciones**: escala de tiros solo con partidos previos (equivalente
  a producción); equipo sin previos entra con prior de liga (en producción,
  si no empareja en el CSV, cae a goles); no se predicen las primeras
  jornadas (<30 partidos de liga), donde producción predice con prior casi
  puro.
- **Cuotas de la simulación**: MaxC = mejor cuota de cierre entre casas
  (techo optimista, difícil de conseguir siempre); AvgC = media de cierre
  (realista); PC = Pinnacle cierre (sharp). Apostar al cierre es además
  generoso: la app decide con cuotas de hasta 12 h antes.
- **Intervalos**: IC95% del ROI por bootstrap sobre apuestas (2.000
  réplicas, semilla fija).

## Limitaciones

- Cuotas de cierre ≠ cuota conseguible al decidir; MaxC sobreestima.
- Sin cuotas 1.5/3.5 históricas: esos mercados no están validados en ROI.
- El modelo de producción puede diferir en emparejamiento de nombres
  (aquí los nombres son los del propio CSV).
- Tres temporadas y 9 ligas: los cortes por liga/banda tienen n pequeños
  e IC anchos; no perseguir el corte que salga verde.
- El mercado de 2023–2026 no garantiza el de mañana.

## Reproducir

```bash
python scripts/backtest.py            # descarga CSVs a .cache/backtest y genera el informe
python scripts/backtest.py --sin-sensibilidad
python -m pytest tests/test_backtest.py -q
```

Cero llamadas a football-data.org y a OddsPapi.

---

## Informe generado

Predicciones walk-forward: **9041** partidos (2023-05-06 → 2026-05-24), mínimo 30 partidos previos de liga-temporada.

## Calibración y precisión por mercado (todas las ligas)

| Mercado | n | Prob. media | Frecuencia real | Brier | Log-loss |
|---|---:|---:|---:|---:|---:|
| over_1_5 | 9041 | 0.764 | 0.765 | 0.1778 | 0.5393 |
| over_2_5 | 9041 | 0.513 | 0.525 | 0.2456 | 0.6843 |
| over_3_5 | 9041 | 0.299 | 0.298 | 0.2040 | 0.5975 |

Bins over_1_5: 0.5–0.6: pred 0.57 vs real 0.65 (n=139); 0.6–0.7: pred 0.67 vs real 0.72 (n=1450); 0.7–0.8: pred 0.75 vs real 0.75 (n=4512); 0.8–0.9: pred 0.84 vs real 0.82 (n=2835); 0.9–1.0: pred 0.91 vs real 0.88 (n=100)

Bins over_2_5: 0.2–0.3: pred 0.27 vs real 0.47 (n=98); 0.3–0.4: pred 0.37 vs real 0.45 (n=928); 0.4–0.5: pred 0.45 vs real 0.47 (n=3112); 0.5–0.6: pred 0.55 vs real 0.54 (n=3169); 0.6–0.7: pred 0.64 vs real 0.63 (n=1491); 0.7–0.8: pred 0.73 vs real 0.73 (n=238)

Bins over_3_5: 0.1–0.2: pred 0.17 vs real 0.22 (n=1072); 0.2–0.3: pred 0.25 vs real 0.25 (n=3827); 0.3–0.4: pred 0.34 vs real 0.33 (n=2889); 0.4–0.5: pred 0.44 vs real 0.43 (n=1057); 0.5–0.6: pred 0.53 vs real 0.52 (n=169)

## Por liga (Over 2.5)

| Liga | n | Prob. media | Real | Brier | Log-loss | Log-loss mercado cierre (AvgC sin margen) |
|---|---:|---:|---:|---:|---:|---:|
| BL1 | 818 | 0.625 | 0.608 | 0.2355 | 0.6639 | 0.6397 (n=818) |
| BSA | 1050 | 0.437 | 0.453 | 0.2522 | 0.6988 | sin cuotas |
| DED | 826 | 0.601 | 0.599 | 0.2382 | 0.6689 | 0.6527 (n=826) |
| ELC | 1550 | 0.478 | 0.488 | 0.2478 | 0.6887 | 0.6816 (n=1550) |
| FL1 | 827 | 0.529 | 0.537 | 0.2500 | 0.6933 | 0.6701 (n=827) |
| PD | 1045 | 0.487 | 0.486 | 0.2418 | 0.6766 | 0.6635 (n=1045) |
| PL | 1050 | 0.560 | 0.593 | 0.2423 | 0.6773 | 0.6673 (n=1050) |
| PPL | 825 | 0.503 | 0.532 | 0.2456 | 0.6844 | 0.6634 (n=825) |
| SA | 1050 | 0.461 | 0.481 | 0.2527 | 0.6989 | 0.6853 (n=1050) |

Over 2.5, mismos 7991 partidos: log-loss modelo **0.6824** vs mercado al cierre sin margen **0.6675** (menor = mejor).

Encoger el modelo hacia el mercado de cierre (p = a·modelo + (1−a)·mercado), log-loss Over 2.5:
- a=1.00: 0.6824
- a=0.75: 0.6767
- a=0.50: 0.6724
- a=0.25: 0.6693
- a=0.00: 0.6675

## Simulación de apuestas Over 2.5 (suelo 1,70, stake plano 1u)

| Cuota usada | EV mín. | n | Acierto | Cuota media | Beneficio (u) | ROI/yield | IC95% ROI | Drawdown máx. (u) |
|---|---:|---:|---:|---:|---:|---:|---|---:|
| Max apertura | 0% | 2786 | 45.8% | 2.12 | -133.4 | -4.8% | [-8.5%, -0.7%] | 172.4 |
| Max apertura | 5% | 1901 | 44.1% | 2.16 | -136.7 | -7.2% | [-11.8%, -2.5%] | 157.7 |
| Max apertura | 10% | 1179 | 43.9% | 2.20 | -74.3 | -6.3% | [-12.5%, -0.3%] | 84.3 |
| Max apertura | 15% | 661 | 44.5% | 2.23 | -26.6 | -4.0% | [-12.2%, +4.1%] | 41.9 |
| Max cierre | 0% | 3185 | 44.9% | 2.19 | -113.9 | -3.6% | [-7.2%, +0.2%] | 143.2 |
| Max cierre | 5% | 2363 | 44.5% | 2.23 | -68.9 | -2.9% | [-7.6%, +1.7%] | 109.7 |
| Max cierre | 10% | 1639 | 43.1% | 2.28 | -68.8 | -4.2% | [-9.6%, +0.8%] | 97.5 |
| Max cierre | 15% | 1072 | 42.4% | 2.33 | -39.0 | -3.6% | [-10.6%, +3.0%] | 53.2 |
| Avg cierre | 0% | 2281 | 44.1% | 2.14 | -176.6 | -7.7% | [-12.0%, -3.5%] | 199.8 |
| Avg cierre | 5% | 1550 | 43.5% | 2.17 | -120.6 | -7.8% | [-13.1%, -2.3%] | 138.9 |
| Avg cierre | 10% | 951 | 43.0% | 2.22 | -72.3 | -7.6% | [-14.7%, -0.9%] | 83.1 |
| Avg cierre | 15% | 564 | 39.5% | 2.26 | -75.5 | -13.4% | [-22.2%, -5.0%] | 84.2 |
| Pinnacle cierre | 0% | 2436 | 43.7% | 2.18 | -170.9 | -7.0% | [-11.4%, -2.7%] | 200.6 |
| Pinnacle cierre | 5% | 1787 | 43.0% | 2.22 | -122.5 | -6.9% | [-11.9%, -1.7%] | 147.9 |
| Pinnacle cierre | 10% | 1196 | 43.0% | 2.26 | -61.7 | -5.2% | [-11.3%, +1.0%] | 80.4 |
| Pinnacle cierre | 15% | 767 | 42.0% | 2.31 | -46.9 | -6.1% | [-13.9%, +1.4%] | 62.2 |

## Suelos sí/no × umbral de EV (Over 2.5, stake plano)

Los suelos de John (1,40/1,70/2,20) se pusieron «por poner»: esto mide si protegen o si solo recortan volumen.

| Cuota | Suelo 1,70 | EV mín. | n | ROI | IC95% |
|---|---|---:|---:|---:|---|
| Max cierre | sí | 0% | 3185 | -3.6% | [-7.2%, +0.2%] |
| Max cierre | sí | 3% | 2679 | -3.0% | [-7.1%, +1.2%] |
| Max cierre | sí | 5% | 2363 | -2.9% | [-7.6%, +1.7%] |
| Max cierre | sí | 8% | 1923 | -3.9% | [-8.6%, +1.1%] |
| Max cierre | sí | 10% | 1639 | -4.2% | [-9.6%, +0.8%] |
| Max cierre | no | 0% | 3632 | -2.8% | [-6.3%, +0.9%] |
| Max cierre | no | 3% | 2965 | -2.6% | [-6.3%, +1.5%] |
| Max cierre | no | 5% | 2576 | -2.5% | [-6.6%, +1.7%] |
| Max cierre | no | 8% | 2051 | -3.2% | [-7.7%, +1.3%] |
| Max cierre | no | 10% | 1727 | -3.3% | [-8.6%, +2.1%] |
| Avg cierre | sí | 0% | 2281 | -7.7% | [-12.0%, -3.5%] |
| Avg cierre | sí | 3% | 1815 | -8.0% | [-13.0%, -3.0%] |
| Avg cierre | sí | 5% | 1550 | -7.8% | [-13.1%, -2.3%] |
| Avg cierre | sí | 8% | 1184 | -6.6% | [-12.5%, -0.3%] |
| Avg cierre | sí | 10% | 951 | -7.6% | [-14.7%, -0.9%] |
| Avg cierre | no | 0% | 2708 | -7.5% | [-11.1%, -3.7%] |
| Avg cierre | no | 3% | 2087 | -8.0% | [-12.5%, -3.6%] |
| Avg cierre | no | 5% | 1739 | -7.6% | [-12.5%, -2.8%] |
| Avg cierre | no | 8% | 1291 | -6.4% | [-12.2%, -0.7%] |
| Avg cierre | no | 10% | 1028 | -7.4% | [-13.5%, -0.6%] |

## ROI por banda de cuota (Max cierre, sin suelo)

| Banda cuota | EV>0% n | ROI | EV>5% n | ROI | IC95% | EV>10% n | ROI |
|---|---:|---:|---:|---:|---|---:|---:|
| 1.01–1.4 | 20 | -5.7% | 2 | +35.5% | [—, —] | 0 | +0.0% |
| 1.40–1.7 | 427 | +3.4% | 211 | +1.9% | [-9.0%, +12.7%] | 88 | +14.1% |
| 1.70–2.0 | 1074 | -3.0% | 705 | -3.2% | [-10.5%, +3.3%] | 429 | -3.8% |
| 2.00–2.2 | 716 | -2.2% | 516 | +2.1% | [-6.7%, +11.1%] | 337 | -2.4% |
| 2.20–2.6 | 997 | -6.7% | 787 | -8.8% | [-16.4%, -1.0%] | 576 | -8.6% |
| 2.60–∞ | 398 | +0.4% | 355 | +3.4% | [-10.9%, +18.0%] | 297 | +1.7% |

## Stake con bank de 2.000 € (Max cierre, suelo 1,70)

Plano = 20 € fijos (1% del bank inicial). Kelly = ¼ Kelly sobre el bank corriente con tope del 2% del bank por apuesta.

| EV mín. | n | Plano: beneficio | Plano: drawdown | ¼ Kelly: bank final | ¼ Kelly: beneficio | ¼ Kelly: drawdown |
|---:|---:|---:|---:|---:|---:|---:|
| 0% | 3185 | -2000 € | 2211 € | 214 € | -1786 € | 2367 € |
| 5% | 2363 | -1378 € | 2193 € | 270 € | -1730 € | 2323 € |
| 10% | 1639 | -1376 € | 1950 € | 324 € | -1676 € | 2116 € |

## ROI por liga (Max cierre, EV ≥ 5%, suelo 1,70)

| Liga | n apuestas | Acierto | ROI | IC95% |
|---|---:|---:|---:|---|
| BL1 | 245 | 44.1% | -14.4% | [-26.6%, -1.9%] |
| BSA | 0 | — | — | — |
| DED | 222 | 50.0% | -2.8% | [-16.2%, +10.0%] |
| ELC | 387 | 46.0% | +0.8% | [-10.1%, +12.2%] |
| FL1 | 220 | 43.2% | -10.6% | [-23.9%, +3.3%] |
| PD | 419 | 39.6% | -2.5% | [-14.3%, +9.9%] |
| PL | 222 | 51.4% | +3.2% | [-10.0%, +17.5%] |
| PPL | 326 | 45.7% | +3.5% | [-9.2%, +15.8%] |
| SA | 322 | 40.4% | -4.7% | [-16.7%, +9.2%] |

## ROI por temporada (Max cierre, EV ≥ 5%)

- 2324: n=990, ROI -3.3% IC95% [-9.9%, +3.2%], beneficio -33.0u
- 2425: n=833, ROI -4.0% IC95% [-11.5%, +3.6%], beneficio -33.2u
- 2526: n=540, ROI -0.5% IC95% [-10.3%, +9.1%], beneficio -2.7u

## Sensibilidad de pesos (uno a uno)

Entrenamiento = temporadas 2324+2425 (+BRA 2023+2024); validación = 2526 (+BRA 2025). Log-loss Over 2.5 y ROI Max cierre EV≥5%.

| Variante | Log-loss train | Log-loss validación | ROI train (n) | ROI validación (n) |
|---|---:|---:|---:|---:|
| producción (base) | 0.6806 | 0.6918 | -3.6% (1823) | -0.5% (540) |
| peso_tiros=0.0 | 0.6859 | 0.6991 | -2.4% (1636) | -1.4% (570) |
| peso_tiros=0.35 | 0.6817 | 0.6937 | -5.1% (1736) | +0.2% (539) |
| peso_tiros=0.75 | 0.6804 | 0.6907 | -4.6% (1924) | -0.8% (568) |
| prior=2 | 0.6817 | 0.6945 | -4.1% (1700) | +2.7% (517) |
| prior=8 | 0.6807 | 0.6899 | -5.1% (1946) | -0.2% (570) |
| exponente=0.85 | 0.6806 | 0.6913 | -4.3% (1848) | -0.2% (548) |
| exponente=1.0 | 0.6807 | 0.6924 | -3.9% (1810) | +0.1% (545) |
| rho=0.0 | 0.6806 | 0.6918 | -3.6% (1823) | -0.5% (540) |
| rho=-0.06 | 0.6806 | 0.6918 | -3.6% (1823) | -0.5% (540) |
| rho=-0.16 | 0.6806 | 0.6918 | -3.6% (1823) | -0.5% (540) |
| decaimiento=0.0 | 0.6813 | 0.6922 | -2.8% (1817) | -1.8% (522) |
| decaimiento=0.009 | 0.6805 | 0.6919 | -4.8% (1857) | +0.3% (559) |
| peso_casa_fuera=0.4 | 0.6803 | 0.6916 | -5.2% (1791) | -0.6% (523) |
| peso_casa_fuera=0.7 | 0.6811 | 0.6922 | -3.3% (1863) | +0.2% (569) |


# Detector de movimientos pre-partido (en papel)

Experimento en papel aprobado por John el 2026-12-25: ¿seguir el
momentum de una cuota 1-2 días antes del partido deja beneficio al
tradear (back y luego lay), o llegamos tarde cuando el mercado ya
ajustó? Nadie garantiza que haya edge; esto lo mide antes de arriesgar
un euro. Stake simulado fijo de 20 €, sin apuestas reales ni órdenes.

## Coste de cuota: cero extra

Reutiliza los eventos que `scripts/cuotas.py` ya descarga de OddsPapi
en las 2 ejecuciones diarias (presupuesto duro de 4 peticiones por
ejecución, ~240/mes). El 1X2 (marketId 101, outcomes 101/102/103) y el
Over 2.5 (1010/1011) vienen en las mismas respuestas
`odds-by-tournaments`; extraerlos no cuesta ninguna petición. Sin
`ODDS_API_KEY` no hay snapshots nuevos ni llamadas: solo se cierran en
local, con el último precio guardado, las posiciones vencidas.

## Reglas (umbrales aprobados)

- **Ventana de detección:** entre 48 y 12 horas antes del inicio.
- **Señal:** la probabilidad implícita sin margen en Betfair Exchange
  (normalizando todos los outcomes del mercado) sube **≥ umbral**
  entre dos snapshots separados **≤ 12 h**. Se registran en paralelo
  tres variantes de umbral —**2, 3 y 4 puntos porcentuales**— sobre los
  mismos snapshots para comparar sin cherry-picking. Ojo: las
  posiciones de variantes distintas sobre la misma selección están
  correlacionadas; no se suman como independientes.
- **Confirmación:** el siguiente snapshot conserva **≥ 70%** de la
  subida. La entrada simulada es en ese snapshot, al back disponible.
  Si no confirma o no pasa los filtros, el candidato se descarta con
  el motivo registrado (no se reintenta luego a mejor precio).
- **Filtros de entrada:**
  - cuota back entre **1.50 y 3.50**;
  - liquidez en el mejor nivel back y lay **≥ 100 €** cada una
    (5× el stake simulado);
  - spread `lay/back − 1` **≤ 3%** y libro no cruzado;
  - **confirmación sharp:** la probabilidad sin margen de Pinnacle
    sube **≥ 0,5 puntos** entre el snapshot base y el de confirmación;
  - el back de Betfair no está más de un **2% por debajo** del precio
    justo de Pinnacle (`1/prob_sin_margen`).
- **Salida simulada al lay disponible** (exige liquidez lay suficiente
  para el stake de lay igualado):
  - **objetivo:** beneficio igualado neto de comisión (2%) **≥ +3%**
    del stake;
  - **stop:** la probabilidad sin margen devuelve **≥ 2 puntos** desde
    la entrada;
  - **tiempo:** 1 hora antes del inicio si no tocó objetivo ni stop.
    Si no llega snapshot fresco, se cierra con el último lay guardado
    y el motivo `tiempo_sin_snapshot_fresco`, para no mezclarlo con
    cierres a precio fresco.

## Qué se registra

- `data/movimientos_estado.json`: snapshots recientes (se podan),
  candidatos pendientes y posiciones abiertas.
- `data/movimientos.jsonl`: registro append-only de eventos
  (`candidato`, `descarte` con motivo, `entrada`, `cierre`). El cierre
  lleva entrada/salida, beneficio neto simulado tras spread y
  comisión, peor beneficio neto visto, máxima caída de probabilidad,
  CLV en puntos (probabilidad de cierre de Pinnacle —o de Betfair si
  falta— menos probabilidad de entrada) y la serie de snapshots de la
  posición.

Veredicto solo con **100 señales cerradas por variante**; antes, los
números son ruido. No toca los umbrales del Chivato ni el registro
actual de señales/CLV (`data/senales.jsonl`).

## Limitaciones conocidas

- El cron actual (07:23 y 12:17 UTC) deja un hueco nocturno de ~19 h:
  los pares de snapshots separados ≤ 12 h son en la práctica el de
  mañana→mediodía, y la confirmación puede llegar al día siguiente.
  Es el precio de no gastar más cuota de OddsPapi.
- Betfair solo se pide para las 3 ligas más cercanas (presupuesto de
  4 peticiones): fuera de esas ligas no hay snapshots ni señales.
- La probabilidad sin margen de Betfair se normaliza desde los precios
  back de todos los outcomes; es una aproximación (el spread infla el
  total), consistente entre snapshots, que es lo que mide el detector.
- El cierre por tiempo sin snapshot fresco usa un lay que puede tener
  horas; esos cierres van marcados y conviene mirarlos aparte.

## Workflow

El workflow principal ya ejecuta `scripts/cuotas.py`, que procesa los
snapshots y escribe los dos archivos de datos. Solo falta que el paso
de commit los incluya. Si la integración de GitHub no permite editar
`.github/workflows/actualizar_partidos.yml` (403 ya conocido), hay que
añadir a mano en el paso «Hacer commit y push…», tras el `git add` de
`data/senales.jsonl`:

```yaml
          for f in data/movimientos_estado.json data/movimientos.jsonl; do
            if [ -f "$f" ]; then git add "$f"; fi
          done
```

Sin ese paso el detector funciona dentro de la ejecución pero el
estado no persiste entre ejecuciones (cada run empezaría de cero y
nunca habría confirmación ni cierre).

Juego responsable: +18. Esto es un experimento de medición en papel,
no una máquina de ganar.

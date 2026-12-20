# Cuotas reales (OddsPapi) — prototipo

La app puede enriquecer cada mercado Over 1.5/2.5/3.5 con la **mejor cuota
real** entre Pinnacle, Betfair Exchange y bet365.es, la probabilidad de
mercado sin margen y el EV del modelo contra esa cuota (neto de comisión
si la mejor es el exchange). Sin clave, todo sigue como antes: la
calculadora manual continúa siendo el fallback.

## Proveedor elegido: OddsPapi

Comparativa verificada en fuentes oficiales el 2026-12-20:

| Proveedor | Plan gratis | Cobro | Casas clave | Histórico |
|---|---|---|---|---|
| **OddsPapi** | **250 peticiones/mes, sin tarjeta** | 1 petición por llamada, sin multiplicadores | Pinnacle (+30 s delay en self-serve), Betfair Exchange, bet365.es, codere.es | Gratis (desde ene-2026; sin precios de >~75 días antes del partido) |
| The Odds API | 500 créditos/mes | créditos = mercados × regiones **por liga**: 9 ligas × 1 mercado × 1 región = 9/actualización → 540/mes a 2/día, no cabe | betfair_ex_eu/uk, pinnacle (web pública, posible delay) | Solo planes de pago |
| odds-api.io | Claves gratis nuevas **pausadas** (solo antiguas: 100/h, 500/día) | — | — | — |

Fuentes: [OddsPapi pricing](https://oddspapi.io/us/pricing),
[odds-by-tournaments](https://oddspapi.io/docs/get-odds-by-tournaments),
[cuota y peticiones](https://oddspapi.io/docs/requests-and-quota),
[The Odds API v4](https://the-odds-api.com/liveapi/guides/v4/),
[odds-api.io docs](https://docs.odds-api.io/).

### Consumo en este caso

- `GET /v4/odds-by-tournaments`: una casa por llamada; hasta 5 ligas por
  llamada (3 si es exchange). Solo se piden ligas con partidos en 48 h.
- Peor caso (9 ligas activas, 3 casas): 2 (Pinnacle) + 3 (Betfair) + 2
  (bet365.es) = 7 peticiones/ejecución.
- **Presupuesto duro: 4 peticiones/ejecución** (`CUOTAS_MAX_PETICIONES`).
  A 2 ejecuciones/día: máximo ~240/mes, dentro de las 250 gratis.
  Prioridad: Pinnacle (referencia sharp) → Betfair → bet365.es, ligas por
  cercanía del primer partido.
- 4 actualizaciones/día serían ~480/mes: **no cabe en el plan gratis**.
  El cron se queda como está (2/día).

## Cómo activarlo (John)

1. Crear cuenta gratuita en https://oddspapi.io (sin tarjeta según su web).
2. Copiar la API key de tu panel. **No la pegues en el chat ni en el repo.**
3. En GitHub: repo → **Settings → Secrets and variables → Actions →
   New repository secret** → nombre `ODDS_API_KEY`, valor tu clave.
4. Lanzar el workflow a mano (Actions → Actualizar partidos Over →
   Run workflow) y comprobar en el log la línea `[CUOTAS] …`.
   La primera vez conviene verificar que los tournamentId de
   `scripts/cuotas.py` coinciden con `GET /v4/tournaments?sportId=10`
   y que los partidos emparejan (el resumen cuenta los no emparejados).

## Qué guarda cada mercado (`cuota_real`)

Mejor cuota Over y casa, cuota Under de la misma casa, hora de captura,
probabilidad de mercado sin margen (normalizando Over/Under de la misma
casa), EV del modelo y EV neto (comisión exchange configurable,
`CUOTAS_COMISION_EXCHANGE`, 2% por defecto = paquete básico Betfair
España), liquidez si es exchange y cuota de referencia sharp (Pinnacle)
separada de la mejor cuota. Emparejamiento conservador por nombres
normalizados + fecha: si hay duda o ambigüedad, no se empareja y se cuenta.

Configuración opcional por variables de entorno del workflow:
`CUOTAS_MAX_PETICIONES`, `CUOTAS_VENTANA_HORAS`, `CUOTAS_BOOKMAKERS`
(lista separada por comas), `CUOTAS_COMISION_EXCHANGE`.


## Paso de workflow (pendiente de pegar a mano)

La integración de GitHub usada para preparar esta rama no tiene permiso
para editar archivos de `.github/workflows/` (403), así que este paso hay
que añadirlo a mano en `.github/workflows/actualizar_partidos.yml`, justo
después del paso «Ejecutar análisis Poisson de partidos» y antes del de
commit:

```yaml
      - name: Enriquecer con cuotas reales (OddsPapi, opcional)
        env:
          ODDS_API_KEY: ${{ secrets.ODDS_API_KEY }}
        run: python scripts/cuotas.py
```

Sin el secreto, el paso se salta limpio y no hace ninguna llamada. No
cambia el cron (2/día) ni las llamadas a football-data.org.

## Límites y términos

- Pinnacle en self-serve va con 30 s de delay (`pinnacle+30`); para
  decisiones pre-partido con actualización 2 veces/día no es el cuello de
  botella: lo es la propia frecuencia de actualización.
- Los términos de OddsPapi prohíben revender/redistribuir los datos como
  producto independiente y exigen mantener la clave privada. Uso personal
  en esta web, sin vender ni ofrecer un feed crudo; si el proyecto creciera
  o se monetizara, habría que confirmarlo con OddsPapi antes.
- La cuota mostrada puede estar muerta cuando la veas (la tarjeta avisa si
  tiene más de 12 h). Comprueba siempre la cuota en la casa antes de nada.

## Qué falta para producción

- **Backtest/calibración del modelo** (fase 2, sigue pendiente): sin eso,
  un EV positivo contra cuota real puede ser error del modelo, no value.
  El histórico gratuito de OddsPapi puede alimentar ese backtest.
- Verificar con clave real: tournamentIds, nombres de equipos del
  proveedor y tasa de emparejamiento por liga.
- Decidir si 2 actualizaciones/día bastan o si merece la pena un plan de
  pago para refrescar más cerca del pitido inicial.

Juego responsable: +18. Esto es un radar de probabilidad, no una máquina
de ganar; el EV calculado depende de que el modelo acierte, y aún no está
validado.

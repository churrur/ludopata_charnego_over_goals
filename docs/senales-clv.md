# Señales en papel y CLV

## Qué hay implementado

- `scripts/cuotas.py::registrar_senales`: tras enriquecer, append-only
  en `data/senales.jsonl` la primera señal por fixture+mercado+casa
  con **EV ajustado ≥ 2%** (a=0,25). Registro derivado mínimo: una
  cuota capturada por señal, fixture_id, kickoff, probabilidades y EVs.
  Nunca payloads crudos.
- `scripts/clv.py`: evalúa pendientes con kickoff +6 h contra
  `/v4/historical-odds` de OddsPapi. Verificado en doc oficial: el
  histórico **no consume cuota mensual**, pero se rechaza si la cuota
  mensual está agotada (sale limpio y reintenta otro día). Solo
  partidos terminados, histórico desde ene-2026, rate limit 3 s
  (pausa 3,5 s), máx. 3 casas y 1 outcome por llamada: 2 llamadas por
  señal (Over y Under del benchmark `pinnacle+30`, + casa de la señal
  si no es exchange). Cierre = última fila `active` antes del kickoff
  programado. Métricas: `clv_precio_pct` y `ev_vs_cierre_pct`
  (prob. de cierre sin margen × cuota capturada − 1).
- Consumo: 0 peticiones de cuota; ~35 s/semana con 5 señales.

## Pendiente de pegar a mano (John, workflows)

1. En `.github/workflows/actualizar_partidos.yml`, paso de commit:
   añadir `data/senales.jsonl` al `git add` y a la comprobación de
   cambios, para que el registro persista entre ejecuciones.
2. Nuevo `.github/workflows/clv.yml`:

```yaml
name: CLV señales en papel
on:
  schedule:
    - cron: "30 5 * * *"
  workflow_dispatch:
permissions:
  contents: write
jobs:
  clv:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Evaluar CLV (histórico OddsPapi, no consume cuota)
        env:
          ODDS_API_KEY: ${{ secrets.ODDS_API_KEY }}
        run: python scripts/clv.py
      - name: Commit si hay cambios
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add data/senales.jsonl
          git diff --cached --quiet && exit 0
          git commit -m "CLV: evaluación automática de señales"
          git pull --rebase origin main
          git push
```

Sin estos snippets el registro nace y muere en cada ejecución de
Actions; la app sigue funcionando igual.

## Lectura de resultados

No sacar conclusiones con n < ~100 señales. CLV medio positivo y
sostenido contra Pinnacle al cierre sería la primera evidencia seria
de edge; CLV negativo confirma la fase 2. Términos OddsPapi no
verificados en texto oficial: registro derivado mínimo para análisis
personal; si se monetiza, preguntar antes a OddsPapi.

(() => {
  "use strict";

  const RUTA_DATOS = "./data/partidos_hoy.json";
  const FACTOR_CHIQUICUOTA_DEFAULT = 0.88;

  const CUOTAS_MINIMAS_DEFAULT = {
    over_1_5: 1.4,
    over_2_5: 1.7,
    over_3_5: 2.2,
  };

  const ETIQUETAS_MERCADO = {
    over_1_5: "Over 1.5",
    over_2_5: "Over 2.5",
    over_3_5: "Over 3.5",
  };

  const ETIQUETAS_NIVEL = {
    fuego: "🔥 Fuego",
    chicha: "⚡ Chicha",
    trampa: "💣 Trampa",
    cerrojo: "🧱 Cerrojo",
  };

  const ETIQUETAS_FUENTE_MODELO = {
    csv_xg_nativo: "Modelo: xG nativo + goles",
    csv_tiros: "Modelo: tiros + goles",
    goles_time_decay: "Modelo: solo goles",
  };

  const estado = {
    partidos: [],
    actualizadoUtc: null,
    errorCarga: false,
    mercado: "over_2_5",
    fecha: "todos",
    liga: "todas",
    orden: "prob",
    ocultarChiquicuotas: false,
    cuotasMinimas: { ...CUOTAS_MINIMAS_DEFAULT },
    cuotasUsuario: {},
    deferredPrompt: null,
  };

  const dom = {
    ultimaActualizacion: document.getElementById("ultima-actualizacion"),
    resumenTotal: document.getElementById("resumen-total"),
    resumenFuego: document.getElementById("resumen-fuego"),
    filtroLiga: document.getElementById("filtro-liga"),
    ordenPartidos: document.getElementById("orden-partidos"),
    toggleChiquicuotas: document.getElementById("toggle-chiquicuotas"),
    textoSueloMercado: document.getElementById("texto-suelo-mercado"),
    contadorVisibles: document.getElementById("contador-visibles"),
    grid: document.getElementById("partidos-grid"),
    estadoVacio: document.getElementById("estado-vacio"),
    vacioTitulo: document.getElementById("vacio-titulo"),
    vacioTexto: document.getElementById("vacio-texto"),
    btnResetFiltros: document.getElementById("btn-reset-filtros"),
    btnInstalar: document.getElementById("btn-instalar"),
  };

  function claveDiaLocal(fecha) {
    const anio = fecha.getFullYear();
    const mes = String(fecha.getMonth() + 1).padStart(2, "0");
    const dia = String(fecha.getDate()).padStart(2, "0");
    return `${anio}-${mes}-${dia}`;
  }

  function esHoyLocal(fechaUtcStr) {
    if (!fechaUtcStr) return false;
    const fechaPartido = new Date(fechaUtcStr);
    if (Number.isNaN(fechaPartido.getTime())) return false;
    return claveDiaLocal(fechaPartido) === claveDiaLocal(new Date());
  }

  function esPartidoFuturo(partido, ahoraMs = Date.now()) {
    const inicioMs = new Date(partido?.fecha_utc).getTime();
    return Number.isFinite(inicioMs) && inicioMs > ahoraMs;
  }

  function partidosFuturos() {
    const ahoraMs = Date.now();
    return estado.partidos.filter((p) => esPartidoFuturo(p, ahoraMs));
  }

  function claveCuotaUsuario(matchId) {
    return `${matchId}:${estado.mercado}`;
  }

  function etiquetaFuenteModelo(partido) {
    const fuente = String(partido?.fuente_modelo || "");
    for (const [clave, etiqueta] of Object.entries(ETIQUETAS_FUENTE_MODELO)) {
      if (fuente.startsWith(clave)) return etiqueta;
    }
    return "Modelo: fuente no indicada";
  }

  function formatearFechaLocal(fechaUtcStr) {
    if (!fechaUtcStr) return "Sin fecha";
    const dt = new Date(fechaUtcStr);
    if (Number.isNaN(dt.getTime())) return "Fecha chunga";
    return dt.toLocaleString("es-ES", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function formatearHoraTarjeta(fechaUtcStr) {
    if (!fechaUtcStr) return "Hora por ver";
    const dt = new Date(fechaUtcStr);
    if (Number.isNaN(dt.getTime())) return "Hora por ver";
    const prefijo = esHoyLocal(fechaUtcStr)
      ? "Hoy"
      : dt.toLocaleDateString("es-ES", { weekday: "short", day: "2-digit", month: "2-digit" });
    const hora = dt.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
    return `${prefijo} · ${hora}`;
  }

function escaparHtml(texto) {
    const mapa = {
      "&": "\u0026amp;",
      "<": "\u0026lt;",
      ">": "\u0026gt;",
      '"': "\u0026quot;",
      "'": "\u0026#39;",
    };
    return String(texto).replace(/[&<>"']/g, (c) => mapa[c]);
  }

  function obtenerSueloMercado(claveMercado = estado.mercado) {
    return (
      estado.cuotasMinimas[claveMercado] ??
      CUOTAS_MINIMAS_DEFAULT[claveMercado] ??
      1.7
    );
  }

  function calcularMensajeEV(prob, rawCuota, cuotaMinima, cuotaObjetivo) {
    const objetivo = Number.isFinite(cuotaObjetivo)
      ? Math.max(cuotaObjetivo, cuotaMinima)
      : cuotaMinima;

    if (!rawCuota || String(rawCuota).trim() === "") {
      return {
        clase: "ev-resultado--neutro",
        texto: `Mete la cuota de tu casa (objetivo ≥ ${objetivo.toFixed(2)}) pa ver si hay chollo o sablazo.`,
      };
    }

    const cuota = Number.parseFloat(String(rawCuota).replace(",", "."));
    if (!Number.isFinite(cuota) || cuota < 1.01) {
      return {
        clase: "ev-resultado--neutro",
        texto: "Cuota rara, tronco. Pon algo tipo 1.85 (mínimo 1.01).",
      };
    }

    const ev = (prob * cuota - 1) * 100;
    const signo = ev >= 0 ? "+" : "";
    const evFmt = `${signo}${ev.toFixed(1)}% EV`;

    // (a) Bajo el suelo: es una preferencia anti-chiquicuota, no un veredicto
    // matemático. El EV puede seguir siendo positivo según el modelo.
    if (cuota < cuotaMinima) {
      const matiz =
        ev >= 0
          ? " El EV sigue positivo según el modelo; pasar es tu preferencia, no que la cuota sea matemáticamente mala."
          : " Además el EV es negativo según el modelo.";
      return {
        clase: "ev-resultado--chiquicuota",
        texto: `${evFmt} · Bajo tu suelo anti-chiquicuota (${cuotaMinima.toFixed(2)}).${matiz} Objetivo +5% EV: ≥ ${objetivo.toFixed(2)}.`,
      };
    }

    // (b) Pasa el suelo pero no alcanza el objetivo de +5% EV.
    if (cuota < objetivo) {
      return {
        clase: ev >= 0 ? "ev-resultado--objetivo" : "ev-resultado--negativo",
        texto: `${evFmt} · Pasa el suelo, pero no alcanza tu objetivo +5% EV (≥ ${objetivo.toFixed(2)}). Colchón fino, tú decides.`,
      };
    }

    // (c) Objetivo alcanzado.
    return {
      clase: "ev-resultado--positivo",
      texto: `${evFmt} · ¡Objetivo alcanzado! Cuota ≥ ${objetivo.toFixed(2)} según el modelo. Sin vender certezas: es una estimación.`,
    };
  }

  function obtenerMercadoPartido(partido) {
    const clave = estado.mercado;
    const mercados = partido.mercados || {};
    const m = mercados[clave] || mercados.over_2_5;
    const cuotaMinimaBase = obtenerSueloMercado(clave);

    if (!m) {
      return {
        prob: 0.5,
        prob_pct: 50,
        cuota_justa: 2.0,
        cuota_value: 2.1,
        cuota_minima: cuotaMinimaBase,
        cuota_objetivo: Math.max(2.1, cuotaMinimaBase),
        capada_por_minimo: 2.1 < cuotaMinimaBase,
        es_chiquicuota: false,
      };
    }

    const prob = typeof m.prob === "number" ? m.prob : m.prob_pct / 100;
    const cuotaJusta = Number(m.cuota_justa ?? (1 / Math.max(prob, 0.0001)));
    const cuotaValue = Number(m.cuota_value ?? (1.05 / Math.max(prob, 0.0001)));
    const cuotaMinima = Number(m.cuota_minima ?? cuotaMinimaBase);
    const cuotaObjetivo = Number(m.cuota_objetivo ?? Math.max(cuotaValue, cuotaMinima));
    const capadaPorMinimo =
      typeof m.capada_por_minimo === "boolean"
        ? m.capada_por_minimo
        : cuotaValue < cuotaMinima;
    const esChiquicuota =
      typeof m.es_chiquicuota === "boolean"
        ? m.es_chiquicuota
        : cuotaJusta < Number((cuotaMinima * FACTOR_CHIQUICUOTA_DEFAULT).toFixed(2));

    return {
      ...m,
      prob,
      cuota_justa: cuotaJusta,
      cuota_value: cuotaValue,
      cuota_minima: cuotaMinima,
      cuota_objetivo: cuotaObjetivo,
      capada_por_minimo: capadaPorMinimo,
      es_chiquicuota: esChiquicuota,
    };
  }

  function actualizarTextoSuelo() {
    if (!dom.textoSueloMercado) return;
    const etiqueta = ETIQUETAS_MERCADO[estado.mercado] || "Over 2.5";
    const suelo = obtenerSueloMercado(estado.mercado);
    dom.textoSueloMercado.textContent = `Suelo ${etiqueta}: mínimo ${suelo.toFixed(2)}`;
  }

  function poblarSelectorLigas() {
    const seleccionPrevia = estado.liga;
    const mapaLigas = new Map();

    for (const p of estado.partidos) {
      if (p.liga && p.liga.codigo) {
        mapaLigas.set(p.liga.codigo, p.liga.nombre || p.liga.codigo);
      }
    }

    dom.filtroLiga.innerHTML = '<option value="todas">Todas las ligas</option>';
    for (const [codigo, nombre] of [...mapaLigas.entries()].sort((a, b) => a[1].localeCompare(b[1], "es"))) {
      const opt = document.createElement("option");
      opt.value = codigo;
      opt.textContent = `${nombre} (${codigo})`;
      dom.filtroLiga.appendChild(opt);
    }

    if ([...dom.filtroLiga.options].some((o) => o.value === seleccionPrevia)) {
      dom.filtroLiga.value = seleccionPrevia;
    } else {
      estado.liga = "todas";
      dom.filtroLiga.value = "todas";
    }
  }

  function actualizarCabeceraResumen() {
    if (estado.errorCarga) {
      dom.ultimaActualizacion.textContent = "Sin datos todavía";
      dom.resumenTotal.textContent = "0 partidos";
      dom.resumenFuego.textContent = "0 🔥";
      return;
    }

    dom.ultimaActualizacion.textContent = estado.actualizadoUtc
      ? formatearFechaLocal(estado.actualizadoUtc)
      : "Pendiente";

    const futuros = partidosFuturos();
    const total = futuros.length;
    const totalFuego = futuros.filter((p) => p.nivel === "fuego").length;
    dom.resumenTotal.textContent = `${total} ${total === 1 ? "partido" : "partidos"}`;
    dom.resumenFuego.textContent = `${totalFuego} 🔥`;
  }

  function obtenerPartidosFiltradosYOrdenados() {
    let ocultadosPorChiquicuota = 0;

    const ahoraMs = Date.now();
    const filtrados = estado.partidos.filter((p) => {
      if (!esPartidoFuturo(p, ahoraMs)) {
        return false;
      }
      if (estado.liga !== "todas" && p.liga?.codigo !== estado.liga) {
        return false;
      }
      if (estado.fecha === "hoy" && !esHoyLocal(p.fecha_utc)) {
        return false;
      }
      if (estado.fecha === "proximos" && esHoyLocal(p.fecha_utc)) {
        return false;
      }
      if (estado.ocultarChiquicuotas) {
        const m = obtenerMercadoPartido(p);
        if (m.es_chiquicuota) {
          ocultadosPorChiquicuota += 1;
          return false;
        }
      }
      return true;
    });

    filtrados.sort((a, b) => {
      if (estado.orden === "xg") {
        return (b.xg?.total || 0) - (a.xg?.total || 0);
      }
      if (estado.orden === "ev") {
        const eva = obtenerMercadoPartido(a).cuota_real?.ev_ajustado_pct ?? obtenerMercadoPartido(a).cuota_real?.ev_neto_pct;
        const evb = obtenerMercadoPartido(b).cuota_real?.ev_ajustado_pct ?? obtenerMercadoPartido(b).cuota_real?.ev_neto_pct;
        if (eva == null && evb == null) return 0;
        if (eva == null) return 1;
        if (evb == null) return -1;
        return evb - eva;
      }
      if (estado.orden === "hora") {
        return new Date(a.fecha_utc).getTime() - new Date(b.fecha_utc).getTime();
      }
      const ma = obtenerMercadoPartido(a);
      const mb = obtenerMercadoPartido(b);
      if (mb.prob_pct !== ma.prob_pct) {
        return mb.prob_pct - ma.prob_pct;
      }
      return (b.xg?.total || 0) - (a.xg?.total || 0);
    });

    return { lista: filtrados, ocultadosPorChiquicuota };
  }

  const HORAS_CUOTA_STALE = 12;

  function bloqueCuotaReal(m) {
    const cr = m.cuota_real;
    if (!cr || typeof cr.cuota_over !== "number") return "";
    const capturadaMs = new Date(cr.capturada_utc).getTime();
    const horas = Number.isFinite(capturadaMs) ? (Date.now() - capturadaMs) / 3600000 : null;
    const stale = horas !== null && horas > HORAS_CUOTA_STALE;
    const evBruto = typeof cr.ev_neto_pct === "number" ? cr.ev_neto_pct : cr.ev_pct;
    const ev = typeof cr.ev_ajustado_pct === "number" ? cr.ev_ajustado_pct : evBruto;
    const claseEv = ev >= 5 ? "cuota-real--objetivo" : ev >= 0 ? "cuota-real--positivo" : "cuota-real--negativo";
    const notaAjustado = typeof cr.ev_ajustado_pct === "number"
      ? ` ajustado al mercado (bruto ${evBruto >= 0 ? "+" : ""}${evBruto.toFixed(1)}%)` : "";
    const probMercado = typeof cr.prob_mercado_sin_margen_pct === "number"
      ? ` · mercado sin margen ${cr.prob_mercado_sin_margen_pct.toFixed(1)}%` : "";
    const notaComision = cr.es_exchange ? ` (neto, comisión ${cr.comision_pct}%)` : "";
    const sharp = cr.referencia_sharp && cr.referencia_sharp.casa_slug !== cr.casa_slug
      ? `<span class="cuota-real-sharp">Sharp ${escaparHtml(cr.referencia_sharp.casa)}: ${Number(cr.referencia_sharp.cuota_over).toFixed(2)}</span>` : "";
    const avisoStale = stale
      ? `<span class="cuota-real-stale">⚠️ cuota de hace ${Math.floor(horas)} h, puede estar muerta</span>` : "";
    return `<div class="cuota-real ${claseEv}${stale ? " cuota-real--stale" : ""}">
      <span class="cuota-real-principal">💶 ${escaparHtml(cr.casa)} <strong>${cr.cuota_over.toFixed(2)}</strong> · EV ${ev >= 0 ? "+" : ""}${ev.toFixed(1)}%${notaAjustado}${notaComision}${probMercado}</span>
      <span class="cuota-real-meta">capturada ${escaparHtml(formatearFechaLocal(cr.capturada_utc))}</span>
      ${sharp}${avisoStale}
    </div>`;
  }

  function renderizar() {
    actualizarTextoSuelo();
    actualizarCabeceraResumen();

    const { lista, ocultadosPorChiquicuota } = obtenerPartidosFiltradosYOrdenados();
    const etiquetaMercado = ETIQUETAS_MERCADO[estado.mercado] || "Over 2.5";

    if (estado.errorCarga) {
      dom.grid.innerHTML = "";
      dom.contadorVisibles.textContent = "No se ha podido leer el parte diario.";
      dom.vacioTitulo.textContent = "Todavía no ha pasao el Chivato";
      dom.vacioTexto.textContent =
        "No encuentro data/partidos_hoy.json o aún no se ha ejecutado la primera actualización en GitHub Actions.";
      dom.btnResetFiltros.hidden = true;
      dom.estadoVacio.hidden = false;
      return;
    }

    if (partidosFuturos().length === 0) {
      dom.grid.innerHTML = "";
      dom.contadorVisibles.textContent = "0 partidos en los próximos días.";
      dom.vacioTitulo.textContent = "Persiana echada por hoy";
      dom.vacioTexto.textContent =
        "Ni un mísero partido en las ligas buenas para los próximos días. Guarda la paga, mañana vuelve el lío.";
      dom.btnResetFiltros.hidden = true;
      dom.estadoVacio.hidden = false;
      return;
    }

    if (lista.length === 0) {
      dom.grid.innerHTML = "";
      dom.contadorVisibles.textContent = "0 partidos con estos filtros.";
      dom.vacioTitulo.textContent =
        ocultadosPorChiquicuota > 0
          ? "Todo era chiquicuota mierdera"
          : "Aquí no asoma ni el tato";
      dom.vacioTexto.textContent =
        ocultadosPorChiquicuota > 0
          ? `Se han limpiado ${ocultadosPorChiquicuota} partidos con cuota demasiado baja pa ${etiquetaMercado}. Cambia de mercado o desactiva el filtro si quieres chafardearlos.`
          : "Con esa mezcla de filtros no queda ni un partido vivo. Quita filtros y vuelve al meollo.";
      dom.btnResetFiltros.hidden = false;
      dom.estadoVacio.hidden = false;
      return;
    }

    dom.estadoVacio.hidden = true;
    const extraOcultos =
      ocultadosPorChiquicuota > 0
        ? ` · ${ocultadosPorChiquicuota} chiquicuotas limpiadas`
        : "";
    dom.contadorVisibles.textContent = `Mostrando ${lista.length} ${
      lista.length === 1 ? "partido" : "partidos"
    } · ${etiquetaMercado}${extraOcultos}`;

    const fragmentos = lista.map((p) => {
      const m = obtenerMercadoPartido(p);
      const nivel = p.nivel || "trampa";
      const nivelTexto = ETIQUETAS_NIVEL[nivel] || "💣 Trampa";
      const cuotaGuardada = estado.cuotasUsuario[claveCuotaUsuario(p.id)] ?? "";
      const evInfo = calcularMensajeEV(m.prob, cuotaGuardada, m.cuota_minima, m.cuota_objetivo);
      const etiquetaObjetivo = m.capada_por_minimo ? "Suelo mín." : "Mín. +5% EV";
      const badgeChiquicuota = m.es_chiquicuota
        ? '<span class="chiquicuota-tag" title="Cuota justa muy baja respecto a tu mínimo">🪙 Chiquicuota</span>'
        : "";

      return `
        <article class="match-card match-card--${escaparHtml(nivel)}" data-match-id="${escaparHtml(p.id)}">
          <div class="card-header">
            <div class="liga-hora">
              <span class="liga-chip">${escaparHtml(p.liga?.nombre || p.liga?.codigo || "Liga")}</span>
              ${["BL1", "FL1"].includes(p.liga?.codigo) ? '<span class="liga-aviso" title="En el backtest el modelo rindió peor en esta liga">⚠️ liga floja en backtest</span>' : ""}
              <span class="hora-local">${escaparHtml(formatearHoraTarjeta(p.fecha_utc))}</span>
            </div>
            <div class="badges-derecha">
              ${badgeChiquicuota}
              <span class="nivel-badge nivel-badge--${escaparHtml(nivel)}">${escaparHtml(nivelTexto)}</span>
            </div>
          </div>

          <div class="equipos-bloque">
            <div class="equipos-nombres">
              <div class="equipo-linea">
                <span class="equipo-rol">LOC</span>
                <span>${escaparHtml(p.local)}</span>
              </div>
              <div class="equipo-linea">
                <span class="equipo-rol">VIS</span>
                <span>${escaparHtml(p.visitante)}</span>
              </div>
            </div>
            <div class="xg-caja" title="Goles esperados (λ) según Poisson: es la lambda del modelo, no xG de ocasiones">
              <span class="xg-total">${Number(p.xg?.total || 0).toFixed(2)} λ</span>
              <span class="xg-detalle">goles esperados ${Number(p.xg?.local || 0).toFixed(2)} - ${Number(p.xg?.visitante || 0).toFixed(2)}</span>
            </div>
          </div>

          <div class="metricas-grid">
            <div class="metrica-box">
              <span class="metrica-label">Prob. ${escaparHtml(etiquetaMercado)}</span>
              <span class="metrica-valor metrica-valor--prob">${Number(m.prob_pct).toFixed(1)}%</span>
            </div>
            <div class="metrica-box">
              <span class="metrica-label">Cuota justa</span>
              <span class="metrica-valor">${Number(m.cuota_justa).toFixed(2)}</span>
            </div>
            <div class="metrica-box" title="Cuota mínima para entrar (respetando tu suelo anti-chiquicuotas)">
              <span class="metrica-label">${etiquetaObjetivo}</span>
              <span class="metrica-valor metrica-valor--value">≥ ${Number(m.cuota_objetivo).toFixed(2)}</span>
            </div>
          </div>

          <p class="fuente-modelo">${escaparHtml(etiquetaFuenteModelo(p))}</p>
          ${bloqueCuotaReal(m)}

          <p class="veredicto-texto">“${escaparHtml(p.veredicto || "Sin parte todavía.")}”</p>

          <div class="calc-value">
            <div class="calc-fila">
              <label class="calc-label" for="cuota-${escaparHtml(p.id)}">Cuota de tu casa</label>
              <input
                id="cuota-${escaparHtml(p.id)}"
                class="calc-input"
                type="number"
                step="0.01"
                min="1.01"
                inputmode="decimal"
                placeholder="${Number(m.cuota_objetivo).toFixed(2)}"
                value="${escaparHtml(cuotaGuardada)}"
                data-match-id="${escaparHtml(p.id)}"
                aria-label="Cuota de tu casa para ${escaparHtml(p.local)} contra ${escaparHtml(p.visitante)}"
              />
            </div>
            <div class="ev-resultado ${evInfo.clase}" data-ev-box="${escaparHtml(p.id)}">
              ${escaparHtml(evInfo.texto)}
            </div>
          </div>
        </article>
      `;
    });

    dom.grid.innerHTML = fragmentos.join("");
  }

  function enlazarEventos() {
    document.querySelectorAll("[data-mercado]").forEach((btn) => {
      btn.addEventListener("click", () => {
        estado.mercado = btn.dataset.mercado;
        document.querySelectorAll("[data-mercado]").forEach((b) => {
          const activo = b === btn;
          b.classList.toggle("is-active", activo);
          b.setAttribute("aria-pressed", String(activo));
        });
        renderizar();
      });
    });

    document.querySelectorAll("[data-fecha]").forEach((btn) => {
      btn.addEventListener("click", () => {
        estado.fecha = btn.dataset.fecha;
        document.querySelectorAll("[data-fecha]").forEach((b) => {
          const activo = b === btn;
          b.classList.toggle("is-active", activo);
          b.setAttribute("aria-pressed", String(activo));
        });
        renderizar();
      });
    });

    dom.filtroLiga.addEventListener("change", (e) => {
      estado.liga = e.target.value;
      renderizar();
    });

    dom.ordenPartidos.addEventListener("change", (e) => {
      estado.orden = e.target.value;
      renderizar();
    });

    if (dom.toggleChiquicuotas) {
      dom.toggleChiquicuotas.addEventListener("change", (e) => {
        estado.ocultarChiquicuotas = e.target.checked;
        renderizar();
      });
    }

    dom.btnResetFiltros.addEventListener("click", () => {
      estado.liga = "todas";
      estado.fecha = "todos";
      estado.ocultarChiquicuotas = false;
      dom.filtroLiga.value = "todas";
      if (dom.toggleChiquicuotas) {
        dom.toggleChiquicuotas.checked = false;
      }
      document.querySelectorAll("[data-fecha]").forEach((b) => {
        const activo = b.dataset.fecha === "todos";
        b.classList.toggle("is-active", activo);
        b.setAttribute("aria-pressed", String(activo));
      });
      renderizar();
    });

    // Delegación de eventos para la calculadora de value en vivo
    dom.grid.addEventListener("input", (e) => {
      const input = e.target.closest(".calc-input");
      if (!input) return;

      const matchId = input.dataset.matchId;
      estado.cuotasUsuario[claveCuotaUsuario(matchId)] = input.value;

      const partido = estado.partidos.find((p) => String(p.id) === String(matchId));
      if (!partido) return;

      const m = obtenerMercadoPartido(partido);
      const evInfo = calcularMensajeEV(m.prob, input.value, m.cuota_minima, m.cuota_objetivo);
      const box = dom.grid.querySelector(`[data-ev-box="${CSS.escape(matchId)}"]`);
      if (box) {
        box.className = `ev-resultado ${evInfo.clase}`;
        box.textContent = evInfo.texto;
      }
    });

    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      estado.deferredPrompt = e;
      dom.btnInstalar.hidden = false;
    });

    dom.btnInstalar.addEventListener("click", async () => {
      if (!estado.deferredPrompt) return;
      estado.deferredPrompt.prompt();
      await estado.deferredPrompt.userChoice;
      estado.deferredPrompt = null;
      dom.btnInstalar.hidden = true;
    });
  }

  async function cargarDatos() {
    try {
      const resp = await fetch(RUTA_DATOS, { cache: "no-store" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const data = await resp.json();
      estado.errorCarga = false;
      estado.actualizadoUtc = data.actualizado_utc || null;
      estado.partidos = (Array.isArray(data.partidos) ? data.partidos : []).filter(
        (p) => esPartidoFuturo(p)
      );

      const cuotasJson = data.cuotas_minimas || data.configuracion?.cuotas_minimas;
      if (cuotasJson && typeof cuotasJson === "object") {
        estado.cuotasMinimas = { ...CUOTAS_MINIMAS_DEFAULT, ...cuotasJson };
      }

      poblarSelectorLigas();
    } catch (err) {
      console.error("Error cargando partidos_hoy.json:", err);
      estado.errorCarga = true;
      estado.partidos = [];
    }

    actualizarCabeceraResumen();
    renderizar();
  }

  function registrarServiceWorker() {
    if ("serviceWorker" in navigator) {
      window.addEventListener("load", () => {
        navigator.serviceWorker.register("./sw.js").catch((err) => {
          console.warn("No se pudo registrar el Service Worker:", err);
        });
      });
    }
  }

  enlazarEventos();
  registrarServiceWorker();
  cargarDatos();

  // Cada minuto se re-renderiza para que los partidos caigan de la lista
  // en cuanto llega su hora de inicio, sin recargar la página.
  setInterval(renderizar, 60 * 1000);
})();

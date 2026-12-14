// Finanzas — PWA sin dependencias. Los datos se muestran SIEMPRE con textContent (nunca innerHTML).
// Sin conexión: se muestra lo último guardado en IndexedDB y las acciones esperan en una cola
// con UUID; el servidor ignora un UUID repetido, así que reenviar es seguro.

const VISTAS = ["entrar", "inicio", "bandeja", "cuadre", "cobrar", "movimientos", "cuenta"];
const VERSION_AVISO = "2026-11-09";
const TIPOS = {
  compra: "Compra",
  giro: "Giro",
  transferencia_enviada: "Transferencia enviada",
  transferencia_recibida: "Transferencia recibida",
  transferencia_propia: "Entre tus cuentas",
  pago_tarjeta: "Pago de tarjeta",
  pago_linea_credito: "Pago de línea de crédito",
  rechazada: "Rechazada (no registrar)",
  no_es_movimiento: "No es un movimiento",
};
const CLASES = { Necesidades: "Necesidades", Entretencion: "Entretención", Ahorro: "Ahorro", Terceros: "Terceros (me lo devuelven)" };
const TITULARIDADES = { Individual: "Solo mío", Compartido: "Compartido (mitad mía)", Familia: "Familia" };
function llenarClases() {
  const sel = $("a-clase");
  sel.append(Object.assign(el("option", "Sin clase / ingreso normal"), { value: "" }));
  for (const [k, v] of Object.entries(CLASES)) sel.append(Object.assign(el("option", v), { value: k }));
}
const DESTINO = { familiar: "Gasto", terceros: "Me lo devuelve", propia: "Es mi cuenta" };
const $ = (id) => document.getElementById(id);
const formato = new Intl.NumberFormat("es-CL", { style: "currency", currency: "CLP", maximumFractionDigits: 0 });
const ultimos4 = (c) => String(c).replace(/\D/g, "").slice(-4);
const pesos = (v) => (v == null ? "—" : (Number(v) < 0 ? "−" : "") + formato.format(Math.abs(Number(v))));
const nombreMes = (m) => {
  const [a, mm] = m.split("-").map(Number);
  const t = new Date(a, mm - 1, 1).toLocaleDateString("es-CL", { month: "long", year: "numeric" });
  return t.charAt(0).toUpperCase() + t.slice(1);
};
const mesActual = () => new Date().toISOString().slice(0, 7);
// "hoy", "ayer" o "6 dic": más fácil de leer que 2026-12-06 12:00
function fechaCorta(f) {
  if (!f) return "";
  const d = new Date(`${f.slice(0, 10)}T12:00`);
  const dias = Math.round((new Date().setHours(12, 0, 0, 0) - d) / 864e5);
  if (dias === 0) return "hoy";
  if (dias === 1) return "ayer";
  const t = d.toLocaleDateString("es-CL", { day: "numeric", month: "short" }).replace(".", "");
  return d.getFullYear() === new Date().getFullYear() ? t : `${t} ${d.getFullYear()}`;
}
function avatar(nombre) {
  const a = el("span", (nombre || "?").trim().charAt(0).toUpperCase(), "avatar");
  a.setAttribute("aria-hidden", "true");
  let h = 0;
  for (const c of nombre || "") h = (h * 31 + c.charCodeAt(0)) % 6;
  a.dataset.color = h;
  return a;
}
function moverMes(m, delta) {
  const [a, mm] = m.split("-").map(Number);
  const d = new Date(a, mm - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}
const estado = { mes: mesActual(), soloSinClase: false };

// ---------------------------------------------------------------- IndexedDB mínimo
function abrirDB() {
  return new Promise((ok, mal) => {
    const r = indexedDB.open("finanzas", 1);
    r.onupgradeneeded = () => {
      r.result.createObjectStore("cache");
      r.result.createObjectStore("cola", { keyPath: "uuid" });
    };
    r.onsuccess = () => ok(r.result);
    r.onerror = () => mal(r.error);
  });
}
async function idb(almacen, modo, fn) {
  try {
    const db = await abrirDB();
    return await new Promise((ok, mal) => {
      const tx = db.transaction(almacen, modo);
      const res = fn(tx.objectStore(almacen));
      tx.oncomplete = () => ok(res && res.result);
      tx.onerror = () => mal(tx.error);
    });
  } catch {
    return undefined;
  }
}
const guardar = (clave, valor) => idb("cache", "readwrite", (s) => s.put(valor, clave));
const leer = (clave) => idb("cache", "readonly", (s) => s.get(clave));
const quitarDeCola = (uuid) => idb("cola", "readwrite", (s) => s.delete(uuid));

// ---------------------------------------------------------------- API
async function api(ruta) {
  try {
    const r = await fetch(ruta, { credentials: "same-origin" });
    if (r.status === 401) throw Object.assign(new Error("sin sesión"), { sinSesion: true });
    if (!r.ok) throw new Error(`error ${r.status}`);
    const datos = await r.json();
    guardar(ruta, datos);
    return datos;
  } catch (e) {
    if (e.sinSesion) throw e;
    const guardado = await leer(ruta);
    if (guardado !== undefined) return guardado;
    throw e;
  }
}
async function enviar(ruta, cuerpo) {
  const uuid = crypto.randomUUID();
  await idb("cola", "readwrite", (s) => s.put({ uuid, ruta, cuerpo: { ...cuerpo, uuid } }));
  return vaciarCola();
}
async function vaciarCola() {
  const pendientes = (await idb("cola", "readonly", (s) => s.getAll())) || [];
  let ultima;
  for (const a of pendientes) {
    try {
      const r = await fetch(a.ruta, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Finanzas": "1" },
        body: JSON.stringify(a.cuerpo),
      });
      if (r.ok || (r.status >= 400 && r.status < 500)) await quitarDeCola(a.uuid);
      if (r.ok) ultima = await r.json();
    } catch {
      break; // sin conexión: se reintenta después
    }
  }
  return ultima;
}

// ---------------------------------------------------------------- utilidades de DOM (sin innerHTML)
function el(tag, texto, clase) {
  const e = document.createElement(tag);
  if (texto != null) e.textContent = texto;
  if (clase) e.className = clase;
  return e;
}
function li(...hijos) {
  const e = document.createElement("li");
  e.append(...hijos);
  return e;
}
function boton(texto, fn, pri = false, extra = "") {
  const b = el("button", texto, `boton${pri ? " pri" : ""}${extra ? ` ${extra}` : ""}`);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
}

// ---------------------------------------------------------------- vistas
const miles = (v) => {
  const n = Math.round(Number(v));
  return Math.abs(n) >= 10000 ? `${n < 0 ? "−" : ""}$${Math.round(Math.abs(n) / 1000)} mil` : pesos(n);
};

// Estado de una clase o del mes: verde si va bien, ámbar si queda poco, rojo si se pasó.
function estadoDe(asignado, gastado) {
  if (asignado <= 0) return gastado > 0 ? "malo" : "bien";
  if (gastado > asignado) return "malo";
  return gastado / asignado >= 0.75 ? "aviso" : "bien";
}

function diasQueQuedan(mes) {
  const hoy = new Date();
  if (mes !== mesActual()) return 0;
  const ultimo = new Date(hoy.getFullYear(), hoy.getMonth() + 1, 0).getDate();
  return ultimo - hoy.getDate() + 1;
}

async function verInicio() {
  const [yo, ini] = await Promise.all([api("/api/yo"), api("/api/inicio")]);
  $("conectar-gmail").hidden = yo.gmail_conectado;
  $("leyendo").hidden = !(yo.gmail_conectado && yo.movimientos === 0);
  const dias = diasQueQuedan(ini.mes);
  $("mes").textContent = dias ? `${nombreMes(ini.mes)} · quedan ${dias} días` : nombreMes(ini.mes);
  $("flujo-entra").textContent = `Entró ${miles(ini.ingresos)}`;
  $("flujo-sale").textContent = `Salió ${miles(ini.gastos)}`;
  verTablero(ini, dias);
  const ul = $("cuentas");
  ul.replaceChildren();
  for (const c of ini.cuentas.filter(Boolean)) {
    const f = el("div", null, "fila");
    f.append(el("span", `Cuenta …${ultimos4(c.cuenta)}`), el("span", pesos(c.estimado), "monto"));
    ul.append(li(f, el("span", `Revisado ${fechaCorta(c.fecha)}`, "chica")));
  }
  $("sin-cuentas").hidden = ini.cuentas.length > 0;
  $("ir-bandeja").hidden = ini.pendientes === 0;
  $("ir-bandeja").textContent = `${ini.pendientes} por confirmar ›`;
  verPresupuesto(ini.presupuesto);
  verTerceros(await api("/api/terceros"));
}

function verTablero(ini, dias) {
  const clases = ["Necesidades", "Entretencion"].map((k) => ini.presupuesto.clases[k]);
  const asignado = clases.reduce((t, c) => t + Number(c.asignado), 0);
  const gastado = clases.reduce((t, c) => t + Number(c.gastado), 0);
  const queda = asignado - gastado;

  // Frase de arriba
  const animo = $("animo");
  const estado = estadoDe(asignado, gastado);
  animo.dataset.estado = asignado > 0 ? estado : "aviso";
  if (asignado <= 0) {
    $("animo-titulo").textContent = "Aún no llega plata";
    $("animo-detalle").textContent = "";
  } else if (estado === "malo") {
    $("animo-titulo").textContent = "Te pasaste";
    $("animo-detalle").textContent = `${pesos(-queda)} de más`;
  } else {
    $("animo-titulo").textContent = estado === "bien" ? "Vas bien" : "Te queda poco";
    $("animo-detalle").textContent = dias
      ? `${pesos(Math.floor(queda / dias / 100) * 100)} al día`
      : `Sobraron ${pesos(queda)}`;
  }

  // Puedes gastar: anillo con lo que queda
  const circ = 2 * Math.PI * 44;
  const usado = asignado > 0 ? Math.min(gastado / asignado, 1) : 0;
  const arco = $("anillo-valor");
  arco.setAttribute("stroke-dasharray", `${(circ * usado).toFixed(1)} ${circ.toFixed(1)}`);
  arco.classList.toggle("malo", queda < 0);
  $("anillo-monto").textContent = miles(queda);
  $("anillo-titulo").textContent = `Quedan ${pesos(queda)}: gastaste ${Math.round(usado * 100)}% de lo que tenías`;
  $("gastar-detalle").textContent = `de ${miles(asignado)}`;

  // Te toca ahorrar: pendiente hasta que confirmes
  const ah = ini.ahorro;
  const hay = Number(ah.mes) > 0;
  $("ahorro-mes").textContent = pesos(ah.mes);
  const chip = $("ahorro-chip");
  chip.hidden = !hay;
  chip.textContent = ah.confirmado ? "✓ Confirmado" : "Pendiente";
  chip.className = `chip ${ah.confirmado ? "confirmado" : "pendiente"}`;
  $("ahorro-detalle").textContent = hay ? "" : "Aún no entra plata";
  $("aviso-ahorro").hidden = !hay || ah.confirmado || ini.mes !== mesActual();
  $("aviso-monto").textContent = pesos(ah.mes);
  const confirmar = $("confirmar-ahorro");
  confirmar.onclick = async () => {
    confirmar.disabled = true; // evita el doble toque
    try {
      await enviar("/api/ahorro/confirmar", { mes: ini.mes });
      await verInicio();
    } finally {
      confirmar.disabled = false;
    }
  };

  // Debes: la factura real (PDF del banco) o, si no hay, lo estimado con los avisos de compra
  $("debes").closest(".tablero").classList.toggle("con-factura", !!ini.factura);
  if (ini.factura) verFactura(ini.factura);
  else verDeudasEstimadas(ini.deudas);

  // Tienes ahorrado: total confirmado y su curva
  $("ahorrado").textContent = pesos(ah.total);
  const hist = ah.historial.map((h) => Number(h.total));
  const curva = $("curva");
  curva.toggleAttribute("hidden", hist.length < 2); // en un <svg> la propiedad .hidden no existe
  if (hist.length >= 2) {
    const lo = Math.min(...hist), hi = Math.max(...hist);
    const pts = hist.map((v, k) => `${((k / (hist.length - 1)) * 140).toFixed(1)},${(42 - ((v - lo) / (hi - lo || 1)) * 38).toFixed(1)}`);
    $("curva-linea").setAttribute("points", pts.join(" "));
    $("curva-area").setAttribute("points", `0,44 ${pts.join(" ")} 140,44`);
    $("curva-titulo").textContent = `Tu ahorro pasó de ${pesos(hist[0])} a ${pesos(hist.at(-1))}`;
  }
}

function verPresupuesto(p) {
  const ul = $("presupuesto");
  ul.replaceChildren();
  for (const clase of ["Necesidades", "Entretencion"]) {
    const c = p.clases[clase];
    const asignado = Number(c.asignado), gastado = Number(c.gastado), disponible = Number(c.disponible);
    const estado = estadoDe(asignado, gastado);
    const f = el("div", null, "fila");
    const queda = disponible < 0 ? `te pasaste ${miles(-disponible)}` : `quedan ${miles(disponible)}`;
    f.append(el("b", CLASES[clase]), el("span", queda, `estado-clase ${estado}`));
    const pista = el("div", null, "pista gruesa");
    const barra = el("span", null, estado);
    barra.style.width = `${asignado > 0 ? Math.min(Math.round((gastado / asignado) * 100), 100) : 0}%`;
    pista.title = `${pesos(gastado)} de ${pesos(asignado)}`;
    pista.append(barra);
    ul.append(li(f, pista));
  }
  $("balance").textContent = pesos(p.balance_discrecional);
  const sin = $("ir-sin-clase");
  sin.hidden = p.sin_clasificar.cantidad === 0;
  sin.textContent = `${p.sin_clasificar.cantidad} sin clase · clasificar ›`;
}

// ---------------------------------------------------------------- modo claro / oscuro
// Sin elección guardada se sigue al teléfono; el botón guarda la elección en este dispositivo.
const oscuroDelSistema = window.matchMedia("(prefers-color-scheme: dark)");
function aplicarTema() {
  const elegido = localStorage.getItem("tema");
  const raiz = document.documentElement;
  if (elegido) raiz.dataset.tema = elegido;
  else delete raiz.dataset.tema;
  const oscuro = elegido ? elegido === "oscuro" : oscuroDelSistema.matches;
  raiz.toggleAttribute("data-oscuro", oscuro);
  $("tema").setAttribute("aria-label", oscuro ? "Cambiar a modo claro" : "Cambiar a modo oscuro");
  document.querySelector('meta[name="theme-color"]').content = oscuro ? "#0F1614" : "#0E6B5E";
}
function prepararTema() {
  aplicarTema();
  oscuroDelSistema.addEventListener("change", aplicarTema);
  $("tema").addEventListener("click", () => {
    localStorage.setItem("tema", document.documentElement.hasAttribute("data-oscuro") ? "claro" : "oscuro");
    aplicarTema();
  });
}

function verTerceros(lista) {
  const total = lista.reduce((t, p) => t + Math.max(Number(p.debe), 0), 0);
  $("ir-cobrar").hidden = total === 0;
  $("me-deben").textContent = `${pesos(total)} ›`;
}

function estadoPersona(p) {
  const debe = Number(p.debe);
  if (debe < 0) return ["Le debes tú", "malo"];
  if (debe === 0) return ["Al día", "bien"];
  return ["Te debe", "aviso"];
}

// ---------------------------------------------------------------- Por cobrar
const TIPO_DETALLE = { compra: "Compra", prestamo: "Préstamo", trabajo: "Trabajo", otro: "Otro", abono: "Pagó" };
const TIPO_PLAN = { cobro: "Te paga", ingreso: "Ingreso fijo", pago: "Pago fijo" };
const soloDigitos = (v) => String(v).replace(/\D/g, "");

async function verCobrar() {
  const datos = await api(`/api/por-cobrar?mes=${mesActual()}`);
  const personas = datos.personas.filter((p) => Number(p.debe) !== 0 || Number(p.por_vencer) !== 0);
  $("cobrar-total").textContent = pesos(personas.reduce((s, p) => s + Math.max(Number(p.debe), 0), 0));
  $("personas-vacio").hidden = personas.length > 0;
  const nombres = $("nombres");
  nombres.replaceChildren(...datos.personas.map((p) => Object.assign(el("option"), { value: p.persona })));

  const ul = $("personas");
  ul.replaceChildren();
  for (const p of personas) {
    const debe = Number(p.debe);
    const [estadoTexto, estado] = estadoPersona(p);
    const cabeza = el("div", null, "persona");
    const nombre = el("div", null, "persona-nombre");
    nombre.append(el("b", p.persona), el("span", estadoTexto, `estado-clase ${estado}`));
    cabeza.append(avatar(p.persona), nombre, el("span", pesos(Math.abs(debe)), "monto cifra"));
    const item = li(cabeza);
    // barra: cuánto lleva pagado de lo que ya venció
    const total = Number(p.prestado) + Number(p.trabajo);
    if (total > 0) {
      const pista = el("div", null, "pista gruesa");
      const barra = el("span", null, "bien");
      barra.style.width = `${Math.min(Math.round((Number(p.devuelto) / total) * 100), 100)}%`;
      pista.title = `Pagó ${pesos(p.devuelto)} de ${pesos(total)}`;
      pista.append(barra);
      item.append(pista, el("span", `Pagó ${miles(p.devuelto)} de ${miles(total)}`, "chica"));
    }
    if (Number(p.por_vencer)) item.append(el("span", `Faltan cuotas por ${miles(p.por_vencer)}`, "chip"));
    const detalle = el("ul", null, "detalle");
    detalle.hidden = true;
    for (const d of p.detalle) {
      const fila = el("div", null, "fila");
      const izq = el("div", null, "pila");
      let sub = d.concepto;
      if (d.cuotas > 1) sub += ` · ${d.cuotas} cuotas${Number(d.tasa) ? ` al ${d.tasa}%` : ""}`;
      izq.append(el("span", `${fechaCorta(d.fecha)} · ${TIPO_DETALLE[d.tipo] || d.tipo}`), el("span", sub, "chica"));
      fila.append(izq, el("span", (d.tipo === "abono" ? "−" : "") + miles(d.monto), d.tipo === "abono" ? "monto positivo" : "monto"));
      const linea = li(fila);
      if (d.cargo_id) {
        linea.append(boton("Borrar", async () => {
          await enviar(`/api/cargos/${d.cargo_id}/borrar`, {});
          verCobrar();
        }, false, "chico"));
      }
      detalle.append(linea);
    }
    const abrir = boton("Ver detalle", () => {
      detalle.hidden = !detalle.hidden;
      abrir.textContent = detalle.hidden ? "Ver detalle" : "Ocultar";
    }, false, "texto");
    abrir.setAttribute("aria-expanded", "false");
    abrir.addEventListener("click", () => abrir.setAttribute("aria-expanded", String(!detalle.hidden)));
    item.append(abrir, detalle);
    ul.append(item);
  }

  const sug = $("sugerencias");
  sug.replaceChildren();
  $("sugerencias-bloque").hidden = datos.sugerencias.length === 0;
  for (const s of datos.sugerencias) {
    const f = el("div", null, "fila");
    const izq = el("div", null, "pila");
    izq.append(el("b", s.contraparte), el("span", fechaCorta(s.fecha), "chica"));
    f.append(izq, el("span", pesos(s.monto), "monto cifra positivo"));
    const item = li(f);
    const repartir = boton("Repartir…", () => {
      repartir.hidden = aplicar.hidden = true;
      item.append(editorReparto({ id: s.mov_id, monto: s.monto, abonos: [] }, verCobrar, s.persona, tipoSugerido(datos, s.persona)));
    });
    const aplicar = boton(`Es de ${s.persona}`, async () => {
      aplicar.disabled = true;
      await enviar(`/api/movimientos/${s.mov_id}/abonos`, { partes: [{ persona: s.persona, monto: s.monto, tipo: tipoSugerido(datos, s.persona) }] });
      verCobrar();
    }, true);
    item.append(el("div", null, "botones"));
    item.lastChild.append(aplicar, repartir);
    sug.append(item);
  }

  const planes = $("planes");
  planes.replaceChildren();
  for (const pl of datos.planes) {
    const f = el("div", null, "fila");
    const quien = pl.persona ? ` · ${pl.persona}` : "";
    const izq = el("div", null, "pila");
    izq.append(el("b", pl.persona || pl.concepto), el("span", `${TIPO_PLAN[pl.tipo]}${pl.persona ? ` · ${pl.concepto}` : ""}`, "chica"));
    f.append(izq, el("span", (pl.tipo === "pago" ? "−" : "") + pesos(pl.monto), pl.tipo === "pago" ? "monto negativo" : "monto positivo"));
    const cada = pl.frecuencia === "semanal" ? "Cada semana" : `Día ${pl.dia} de cada mes`;
    const hasta = pl.hasta ? ` · hasta ${nombreMes(pl.hasta).toLowerCase()}` : "";
    planes.append(li(f, el("span", cada + hasta, "chica"), boton("Borrar", async () => {
      await enviar(`/api/planes/${pl.id}/borrar`, {});
      verCobrar();
    }, false, "chico")));
  }
}

// Si lo único que debe esa persona son trabajos, el pago es un ingreso (se divide en tus %), no una devolución.
function tipoSugerido(datos, persona) {
  const p = datos.personas.find((x) => x.persona === persona);
  return p && Number(p.trabajo) > 0 && Number(p.prestado) === 0 ? "trabajo" : "devolucion";
}

function editorReparto(m, alTerminar, personaInicial = "", tipoInicial = "devolucion") {
  const caja = el("form", null, "editor");
  caja.append(el("legend", `¿Quién te pagó qué de estos ${pesos(m.monto)}?`));
  const filas = el("div", null, "formulario");
  const resto = el("p", null, "guia");
  const partes = [];
  const recalcular = () => {
    const usado = partes.reduce((s, x) => s + Number(soloDigitos(x.monto.value) || 0), 0);
    const r = Number(m.monto) - usado;
    resto.textContent = r < 0 ? `Te pasaste por ${pesos(-r)}` : `Sin repartir: ${pesos(r)}`;
    guardar.disabled = r < 0;
  };
  const agregar = (persona = "", monto = "", tipo = "devolucion") => {
    const fila = el("div", null, "parte");
    const p = Object.assign(el("input"), { value: persona, placeholder: "Persona", maxLength: 80 });
    p.setAttribute("list", "nombres");
    p.setAttribute("aria-label", "Persona");
    const mo = Object.assign(el("input"), { value: monto, placeholder: "Monto", inputMode: "numeric" });
    mo.setAttribute("aria-label", "Monto");
    const t = el("select");
    t.setAttribute("aria-label", "Qué es");
    t.append(Object.assign(el("option", "Me devolvió"), { value: "devolucion" }), Object.assign(el("option", "Me pagó un trabajo"), { value: "trabajo" }));
    t.value = tipo;
    mo.addEventListener("input", recalcular);
    fila.append(p, mo, t);
    filas.append(fila);
    partes.push({ persona: p, monto: mo, tipo: t });
    recalcular();
  };
  const guardar = el("button", "Guardar", "boton pri");
  guardar.type = "submit";
  caja.append(filas, boton("+ Otra persona", () => agregar()), resto, guardar);
  if (m.abonos.length) for (const a of m.abonos) agregar(a.persona, a.monto, a.tipo);
  else agregar(personaInicial, personaInicial ? m.monto : "", tipoInicial);
  caja.addEventListener("submit", async (e) => {
    e.preventDefault();
    guardar.disabled = true;
    const lista = partes
      .map((x) => ({ persona: x.persona.value.trim(), monto: soloDigitos(x.monto.value), tipo: x.tipo.value }))
      .filter((x) => x.persona && Number(x.monto) > 0);
    await enviar(`/api/movimientos/${m.id}/abonos`, { partes: lista });
    alTerminar();
  });
  return caja;
}

function prepararCobrar() {
  const form = $("form-cargo");
  const ajustar = () => {
    const tipo = $("g-tipo").value;
    $("g-clase-bloque").hidden = tipo !== "clase";
    $("g-prestamo-bloque").hidden = tipo !== "prestamo";
    if (tipo === "clase") {
      const horas = Number($("g-horas").value.replace(",", ".")) || 0;
      $("g-monto").value = Math.round(horas * Number(soloDigitos($("g-tarifa").value) || 0)) || "";
      $("g-concepto").value = `Clase ${String(horas).replace(".", ",")} h`;
    }
  };
  $("abrir-cargo").addEventListener("click", () => {
    form.hidden = !form.hidden;
    $("g-fecha").value = new Date().toLocaleDateString("sv-SE");
    ajustar();
  });
  for (const id of ["g-tipo", "g-horas", "g-tarifa"]) $(id).addEventListener("input", ajustar);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const tipo = $("g-tipo").value;
    const r = await enviar("/api/cargos", {
      persona: $("g-persona").value.trim(),
      tipo: tipo === "clase" ? "trabajo" : tipo,
      concepto: $("g-concepto").value.trim(),
      monto: soloDigitos($("g-monto").value),
      fecha: $("g-fecha").value,
      cuotas: tipo === "prestamo" ? Math.min(Math.max(parseInt($("g-cuotas").value, 10) || 1, 1), 48) : 1,
      tasa: tipo === "prestamo" ? $("g-tasa").value.replace(",", ".") || "0" : "0",
    });
    $("g-ok").hidden = false;
    $("g-ok").textContent = r ? "Anotado." : "Guardado sin conexión: se enviará cuando vuelva internet.";
    $("g-persona").value = "";
    verCobrar();
  });

  const plan = $("form-plan");
  $("abrir-plan").addEventListener("click", () => {
    plan.hidden = !plan.hidden;
    $("pl-desde").value = mesActual();
  });
  $("pl-frecuencia").addEventListener("change", () => {
    $("pl-dia-etiqueta").textContent = $("pl-frecuencia").value === "semanal" ? "Día (1 = lunes … 7 = domingo)" : "Día del mes";
  });
  plan.addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await enviar("/api/planes", {
      persona: $("pl-persona").value.trim(),
      concepto: $("pl-concepto").value.trim(),
      tipo: $("pl-tipo").value,
      monto: soloDigitos($("pl-monto").value),
      frecuencia: $("pl-frecuencia").value,
      dia: parseInt($("pl-dia").value, 10),
      desde: $("pl-desde").value,
      hasta: $("pl-hasta").value || null,
    });
    $("pl-ok").hidden = false;
    $("pl-ok").textContent = r ? "Guardado." : "No se pudo guardar (revisa las fechas) o quedó en espera sin conexión.";
    if (r) plan.reset();
    verCobrar();
  });
}

async function verBandeja() {
  const items = await api("/api/bandeja");
  const ul = $("items");
  ul.replaceChildren();
  $("bandeja-vacia").hidden = items.length > 0;
  for (const it of items) {
    const responder = (r) => async () => {
      await enviar(`/api/bandeja/${it.id}`, { respuesta: r });
      verBandeja();
    };
    if (it.clase === "tipo_formato") {
      const sel = el("select");
      sel.id = `tipo-${it.id}`;
      for (const [k, v] of Object.entries(TIPOS)) {
        const o = el("option", v);
        o.value = k;
        o.selected = k === it.datos.tipo_sugerido;
        sel.append(o);
      }
      const etiqueta = el("label", "¿Qué tipo de movimiento informa este correo?");
      etiqueta.htmlFor = sel.id;
      ul.append(
        li(
          el("b", "Formato nuevo de correo (administrador)"),
          el("span", it.datos.huella, "guia"),
          etiqueta,
          sel,
          boton("Confirmar", () => responder(sel.value)(), true),
        ),
      );
    } else if (it.clase === "destinatario") {
      const f = el("div", null, "botones");
      f.append(
        boton("Gasto (familia u otro)", responder("familiar"), true),
        boton("Me lo devuelve", responder("terceros")),
        boton("Es mi cuenta", responder("propia")),
      );
      ul.append(
        li(
          el("b", `Transferencia a ${it.datos.contraparte || "una cuenta"}`),
          el("span", `Cuenta …${ultimos4(it.datos.cuenta)}`, "guia"),
          f,
        ),
      );
    }
  }
}

async function verMovimientos() {
  $("mov-mes").textContent = nombreMes(estado.mes);
  $("mov-siguiente").disabled = estado.mes >= mesActual();
  $("solo-sin-clase").checked = estado.soloSinClase;
  const movs = await api(`/api/movimientos?mes=${estado.mes}`);
  const ul = $("movs");
  ul.replaceChildren();
  const visibles = movs.filter((m) => !estado.soloSinClase || (m.clasificable && !m.clase && m.tipo !== "transferencia_recibida"));
  $("movs-vacio").hidden = visibles.length > 0;
  for (const m of visibles) ul.append(itemMovimiento(m));
}

function etiquetaClase(m) {
  if (!m.clase) return m.clasificable && m.tipo !== "transferencia_recibida" ? "sin clase" : null;
  let t = CLASES[m.clase].replace(" (me lo devuelven)", "");
  if (m.clase === "Terceros" && m.persona) t += ` · ${m.persona}`;
  if (m.titularidad === "Compartido") t += " · compartido";
  return t;
}

function itemMovimiento(m) {
  const gasto = ["compra", "giro", "transferencia_enviada"].includes(m.tipo);
  const ingreso = m.tipo === "transferencia_recibida";
  const monto = m.moneda === "USD" ? `US$${m.monto}` : pesos(m.monto);
  const nombre = m.tipo === "transferencia_propia" ? TIPOS[m.tipo] : m.contraparte || TIPOS[m.tipo] || "Pendiente";
  // toda la fila es un botón: al tocarla aparecen las acciones (menos botones a la vista)
  const cabeza = el("button", null, "persona fila-toque");
  cabeza.type = "button";
  cabeza.setAttribute("aria-expanded", "false");
  const centro = el("div", null, "persona-nombre");
  centro.append(el("b", nombre));
  const tipoCorto = m.tipo && m.tipo.startsWith("transferencia_") && m.tipo !== "transferencia_propia" ? "Transferencia" : TIPOS[m.tipo];
  const pie = el("span", `${fechaCorta(m.fecha)} · ${tipoCorto || "Por confirmar"}`, "chica");
  centro.append(pie);
  const chip = etiquetaClase(m);
  if (chip) centro.append(el("span", chip, m.clase ? "chip" : "chip aviso-chip-chico"));
  cabeza.append(avatar(nombre), centro, el("span", (gasto ? "−" : ingreso ? "+" : "") + monto, gasto ? "monto cifra" : ingreso ? "monto cifra positivo" : "monto cifra"));
  const item = li(cabeza);
  const acciones = el("div", null, "acciones");
  acciones.hidden = true;
  if (m.cuotas > 1) acciones.append(el("span", `${m.cuotas} cuotas de ${pesos(Math.round(m.monto / m.cuotas))}`, "chica"));
  if (m.nota) acciones.append(el("span", m.nota, "chica"));
  if (m.abonos && m.abonos.length) {
    acciones.append(el("span", "Repartido: " + m.abonos.map((a) => `${a.persona} ${miles(a.monto)}`).join(" · "), "chica"));
  }
  const botones = el("div", null, "botones");
  if (m.clasificable) {
    botones.append(boton(m.clase ? "Cambiar clase" : "Clasificar", () => {
      botones.hidden = true;
      acciones.append(editorClase(m));
    }, !m.clase));
  }
  if (ingreso && m.moneda === "CLP" && m.monto) {
    botones.append(boton(m.abonos && m.abonos.length ? "Cambiar reparto" : "Repartir", () => {
      botones.hidden = true;
      acciones.append(editorReparto(m, verMovimientos));
    }));
  }
  if (m.manual) {
    botones.append(boton("Borrar", async () => {
      await enviar(`/api/movimientos/${m.id}/borrar`, {});
      verMovimientos();
    }));
  }
  acciones.append(botones);
  cabeza.addEventListener("click", () => {
    acciones.hidden = !acciones.hidden;
    cabeza.setAttribute("aria-expanded", String(!acciones.hidden));
  });
  item.append(acciones);
  return item;
}

function editorClase(m) {
  const caja = el("form", null, "editor");
  const ingreso = m.tipo === "transferencia_recibida";
  const opciones = ingreso ? { "": "Ingreso (se divide en tus %)", Terceros: "Me devolvieron plata (Terceros)" } : { ...CLASES, "": "Sin clase" };
  const grupo = el("fieldset", null, "botones");
  grupo.append(el("legend", ingreso ? "¿Qué es esta plata?" : "¿En qué clase va?"));
  let elegida = m.clase || "";
  const persona = el("input");
  persona.placeholder = "¿Quién te lo devuelve?";
  persona.maxLength = 80;
  persona.value = m.persona || "";
  const etPersona = el("label", "Persona");
  persona.id = `persona-${m.id}`;
  etPersona.htmlFor = persona.id;
  const mostrarPersona = () => { persona.hidden = etPersona.hidden = elegida !== "Terceros"; };
  for (const [k, v] of Object.entries(opciones)) {
    const b = boton(v, () => {
      elegida = k;
      for (const x of grupo.querySelectorAll("button")) x.classList.toggle("pri", x === b);
      // una compra para otra persona suele ser única: no se recuerda para el comercio entero salvo que lo pidas
      if (!ingreso) casilla.checked = k !== "Terceros";
      mostrarPersona();
    }, k === elegida);
    grupo.append(b);
  }
  const tit = el("select");
  tit.id = `tit-${m.id}`;
  for (const [k, v] of Object.entries(TITULARIDADES)) {
    const o = el("option", v);
    o.value = k;
    o.selected = k === (m.titularidad || "Individual");
    tit.append(o);
  }
  const etTit = el("label", "¿De quién es el gasto?");
  etTit.htmlFor = tit.id;
  const nota = el("input");
  nota.id = `nota-${m.id}`;
  nota.maxLength = 500;
  nota.value = m.nota || "";
  const etNota = el("label", "Nota");
  etNota.htmlFor = nota.id;
  const todos = el("label", null, "casilla");
  const casilla = el("input");
  casilla.type = "checkbox";
  casilla.checked = ingreso ? m.clase === "Terceros" : m.clase !== "Terceros";
  todos.append(casilla, el("span", `Recordar para ${m.contraparte || "este comercio"}`));
  const listo = el("p", null, "guia");
  listo.hidden = true;
  const guardar = el("button", "Guardar", "boton pri");
  guardar.type = "submit";
  const cuotas = el("input");
  cuotas.id = `cuotas-${m.id}`;
  cuotas.inputMode = "numeric";
  cuotas.pattern = "\\d{1,2}";
  cuotas.value = m.cuotas || 1;
  const etCuotas = el("label", "Cuotas (tarjeta de crédito)");
  etCuotas.htmlFor = cuotas.id;
  caja.append(grupo, etPersona, persona);
  if (!ingreso) caja.append(etTit, tit);
  if (m.credito) caja.append(etCuotas, cuotas);
  caja.append(etNota, nota, todos, guardar, listo);
  mostrarPersona();
  caja.addEventListener("submit", async (e) => {
    e.preventDefault();
    guardar.disabled = true;
    const r = await enviar(`/api/movimientos/${m.id}/clasificar`, {
      clase: elegida || null,
      titularidad: elegida && !ingreso ? tit.value : null,
      persona: elegida === "Terceros" ? persona.value.trim() || null : null,
      nota: nota.value.trim(),
      cuotas: m.credito ? Math.min(Math.max(parseInt(cuotas.value, 10) || 1, 1), 48) : null,
      aprender: casilla.checked,
    });
    listo.hidden = false;
    if (!r) { listo.textContent = "Guardado sin conexión: se enviará cuando vuelva internet."; return; }
    listo.textContent = r.otros ? `Listo. También se clasificaron ${r.otros} más de ${m.contraparte}.` : "Listo.";
    setTimeout(verMovimientos, r.otros ? 1500 : 400);
  });
  return caja;
}

function prepararAnotar() {
  const form = $("form-anotar");
  $("abrir-anotar").addEventListener("click", () => {
    form.hidden = !form.hidden;
    $("a-fecha").value = new Date().toLocaleDateString("sv-SE");
  });
  const ajustar = () => {
    const ingreso = $("a-tipo").value === "ingreso";
    for (const o of $("a-clase").options) o.hidden = ingreso && !["", "Terceros"].includes(o.value);
    if (ingreso && !["", "Terceros"].includes($("a-clase").value)) $("a-clase").value = "";
    $("a-persona-bloque").hidden = $("a-clase").value !== "Terceros";
  };
  $("a-tipo").addEventListener("change", ajustar);
  $("a-clase").addEventListener("change", ajustar);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const clase = $("a-clase").value || null;
    const r = await enviar("/api/movimientos", {
      tipo: $("a-tipo").value,
      monto: $("a-monto").value.replace(/\D/g, ""),
      descripcion: $("a-desc").value.trim(),
      fecha: $("a-fecha").value,
      clase,
      persona: clase === "Terceros" ? $("a-persona").value.trim() || null : null,
      nota: $("a-nota").value.trim(),
    });
    $("a-ok").hidden = false;
    $("a-ok").textContent = r ? "Anotado." : "Guardado sin conexión: se enviará cuando vuelva internet.";
    form.reset();
    ajustar();
    verInicio();
  });
  ajustar();
}

function prepararMovimientos() {
  $("mov-anterior").addEventListener("click", () => { estado.mes = moverMes(estado.mes, -1); verMovimientos(); });
  $("mov-siguiente").addEventListener("click", () => { estado.mes = moverMes(estado.mes, 1); verMovimientos(); });
  $("solo-sin-clase").addEventListener("change", (e) => { estado.soloSinClase = e.target.checked; verMovimientos(); });
  $("ir-sin-clase").addEventListener("click", () => { estado.soloSinClase = true; estado.mes = mesActual(); });
}

function prepararCuadre() {
  $("form-cuadre").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await enviar("/api/saldos", { cuenta: $("c-cuenta").value.trim(), monto: $("c-monto").value.trim() });
    const p = $("resultado-cuadre");
    p.hidden = false;
    if (!r) p.textContent = "Guardado sin conexión: se enviará cuando vuelva internet.";
    else if (r.diferencia == null) p.textContent = "Primer saldo de esta cuenta: desde ahora se puede comparar.";
    else if (Number(r.diferencia) === 0) p.textContent = "Cuadra perfecto.";
    else {
      const sentido = Number(r.diferencia) > 0 ? "más" : "menos";
      p.textContent = `Hay ${pesos(Math.abs(r.diferencia))} ${sentido} de lo que calculó la app. Revisa la bandeja o movimientos sin correo (efectivo, transferencias).`;
    }
  });
}

function verDeudasEstimadas(d) {
  $("debes").textContent = pesos(d.total);
  const filas = [
    ["Tarjeta", Number(d.tarjeta), miles(d.tarjeta)],
    ["Cuotas", Number(d.cuotas), miles(d.cuotas)],
  ];
  const usd = Number(d.usd);
  const ul = $("deudas");
  ul.replaceChildren();
  const max = Math.max(...filas.map((f) => f[1]), 1);
  for (const [nombre, v, texto] of filas) {
    const f = el("div", null, "fila");
    f.append(el("span", nombre), el("span", texto, "monto"));
    const pista = el("div", null, "pista");
    const barra = el("span");
    barra.style.width = `${Math.round((v / max) * 100)}%`;
    pista.append(barra);
    ul.append(li(f, pista));
  }
  if (usd > 0) ul.append(li(el("span", `+ US$${usd.toLocaleString("es-CL")}`, "chica")));
}

function verFactura(f) {
  $("debes").textContent = Number(f.falta) > 0 ? pesos(f.falta) : "Pagada";
  const ul = $("deudas");
  ul.replaceChildren();
  const fila = (izq, der, clase) => {
    const d = el("div", null, "fila");
    d.append(el("span", izq), el("span", der, clase || "monto"));
    return li(d);
  };
  if (Number(f.falta) > 0) ul.append(fila(`Pagar antes del ${fechaCorta(f.pagar_hasta)}`, `mínimo ${miles(f.minimo)}`, "chica"));
  if (Number(f.de_otros) > 0) ul.append(fila(`Tuyo ${miles(f.tuyo)}`, `de otros ${miles(f.de_otros)}`, "chica"));
  if (Number(f.usd) > 0) ul.append(fila(`+ US$${Number(f.usd).toLocaleString("es-CL")}`, f.usd_pagado ? "pagado" : "", "chica"));
  const total = Number(f.cupo_total) || 1;
  const usado = Number(f.cupo_usado);
  const pista = el("div", null, "pista gruesa");
  const barra = el("span", null, usado > total ? "malo" : usado > total * 0.8 ? "aviso" : "");
  barra.style.width = `${Math.min(100, Math.round((usado / total) * 100))}%`;
  pista.append(barra);
  const cupo = fila("Cupo usado", `${miles(f.cupo_usado)} de ${miles(f.cupo_total)}`, "chica");
  cupo.append(pista);
  if (Number(f.sobrecupo) > 0) cupo.append(el("span", `Pasaste el cupo por ${pesos(f.sobrecupo)}`, "negativo"));
  ul.append(cupo);
  if (f.vencimientos.length) {
    const prox = f.vencimientos.map(([mes, v]) => `${mes.slice(0, 3).toLowerCase()} ${miles(v)}`).join(" · ");
    ul.append(li(el("span", `Próximas: ${prox}`, "chica")));
  }
}

async function verCuenta() {
  const [yo, pref] = await Promise.all([api("/api/yo"), api("/api/yo/preferencias")]);
  $("yo-correo").textContent = `Sesión: ${yo.email}`;
  $("p-nec").value = pref.porcentajes.Necesidades;
  $("p-ent").value = pref.porcentajes.Entretencion;
  $("p-aho").value = pref.porcentajes.Ahorro;
  $("p-cierre").value = pref.dia_cierre;
  $("pdf-estado").textContent = yo.clave_pdf ? "Clave guardada. La factura se lee sola cada mes." : "";
  $("zona-borrar").hidden = yo.rol === "admin";
  $("admin").hidden = yo.rol !== "admin";
  await Promise.all([verCuentasPropias(), verDestinatarios()]);
  if (yo.rol !== "admin") return;
  const est = await api("/api/admin/estado");
  verFormatos(est.formatos);
  const pendientes = est.formatos.filter((f) => !f.tipo_confirmado).length;
  $("admin-resumen").textContent =
    `${est.formatos.length} formatos de correo (${pendientes} por confirmar) · ${est.cuarentena} correos en cuarentena`;
  const ul = $("admin-usuarios");
  ul.replaceChildren();
  for (const u of est.usuarios) {
    const fila = el("div", null, "fila");
    fila.append(el("span", u.email), el("span", u.estado === "activo" ? (u.gmail ? "Gmail conectado" : "sin Gmail") : u.estado, "chip"));
    const item = li(fila, el("span", `${u.movimientos} movimientos · última lectura ${u.ultima_lectura || "—"}`, "guia"));
    if (u.rol !== "admin" && u.estado === "activo") {
      item.append(boton("Suspender", async () => { await enviar(`/api/admin/usuarios/${u.id}/suspender`, {}); verCuenta(); }));
    }
    ul.append(item);
  }
}

async function verCuentasPropias() {
  const ul = $("mis-cuentas");
  ul.replaceChildren();
  for (const c of await api("/api/yo/cuentas")) {
    const f = el("div", null, "fila");
    f.append(el("span", `${c.etiqueta || "Cuenta"} …${c.ultimos}`), el("span", c.origen === "manual" ? "agregada a mano" : "detectada", "chip"));
    ul.append(li(f, boton("Quitar: no es mía", async () => { await enviar(`/api/yo/cuentas/${c.id}/quitar`, {}); verCuenta(); })));
  }
}

async function verDestinatarios() {
  const lista = await api("/api/yo/destinatarios");
  $("destinatarios-bloque").hidden = lista.length === 0;
  const ul = $("destinatarios");
  ul.replaceChildren();
  for (const d of lista) {
    const sel = el("select");
    sel.id = `dest-${d.id}`;
    for (const [k, v] of Object.entries(DESTINO)) {
      const o = el("option", v);
      o.value = k;
      o.selected = k === d.respuesta;
      sel.append(o);
    }
    const et = el("label", `${d.contraparte || "Cuenta"} …${d.ultimos}`);
    et.htmlFor = sel.id;
    const cambiar = boton("Cambiar", async () => {
      await enviar(`/api/yo/destinatarios/${d.id}`, { respuesta: sel.value });
      verCuenta();
    });
    cambiar.disabled = true;
    sel.addEventListener("change", () => { cambiar.disabled = sel.value === d.respuesta; });
    ul.append(li(et, sel, cambiar));
  }
}

function verFormatos(formatos) {
  const ul = $("formatos");
  ul.replaceChildren();
  for (const fm of formatos) {
    const sel = el("select");
    sel.id = `fmt-${fm.huella}`;
    for (const [k, v] of Object.entries(TIPOS)) {
      const o = el("option", v);
      o.value = k;
      o.selected = k === (fm.tipo_confirmado || fm.tipo_sugerido);
      sel.append(o);
    }
    const et = el("label", fm.huella);
    et.htmlFor = sel.id;
    const cambiar = boton("Cambiar", async () => {
      await enviar("/api/admin/formatos", { huella: fm.huella, tipo: sel.value });
      verCuenta();
    });
    cambiar.disabled = true;
    sel.addEventListener("change", () => { cambiar.disabled = sel.value === fm.tipo_confirmado; });
    const pie = fm.tipo_confirmado ? null : el("span", "Sin confirmar: respóndelo en la bandeja", "guia");
    ul.append(li(et, sel, ...(pie ? [pie] : []), cambiar));
  }
}

function prepararCuenta() {
  $("form-cuenta-propia").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await enviar("/api/yo/cuentas", { numero: $("cp-numero").value.trim(), etiqueta: $("cp-etiqueta").value.trim() });
    $("cp-ok").hidden = false;
    $("cp-ok").textContent = r ? "Agregada. Las transferencias desde o hacia ella ya cuentan como movimientos entre tus cuentas." : "Guardado sin conexión.";
    $("cp-numero").value = $("cp-etiqueta").value = "";
    verCuenta();
  });
  $("form-pdf").addEventListener("submit", async (e) => {
    e.preventDefault();
    // Directo, sin la cola sin conexión: la clave no se deja guardada en el teléfono
    const r = await fetch("/api/yo/clave-pdf", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Finanzas": "1" },
      body: JSON.stringify({ uuid: crypto.randomUUID(), clave: $("pdf-clave").value.trim() }),
    }).catch(() => null);
    $("pdf-clave").value = "";
    $("pdf-estado").textContent = r?.ok ? "Clave guardada. En menos de una hora aparece tu factura en Inicio." : "No se pudo guardar. Revisa tu conexión.";
  });
  $("acepto").addEventListener("change", () => { $("conectar").disabled = !$("acepto").checked; });
  $("conectar").addEventListener("click", async () => {
    await enviar("/api/yo/consentimiento", { version: VERSION_AVISO });
    location.href = "/auth/google/iniciar?proposito=gmail";
  });
  $("form-porcentajes").addEventListener("submit", async (e) => {
    e.preventDefault();
    const porcentajes = { Necesidades: +$("p-nec").value, Entretencion: +$("p-ent").value, Ahorro: +$("p-aho").value };
    const ok = $("porcentajes-ok");
    ok.hidden = false;
    if (porcentajes.Necesidades + porcentajes.Entretencion + porcentajes.Ahorro !== 100) {
      ok.textContent = "Los porcentajes deben sumar 100.";
      return;
    }
    const r = await fetch("/api/yo/preferencias", { method: "PUT", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Finanzas": "1" }, body: JSON.stringify({ porcentajes, dia_cierre: +$("p-cierre").value || 25 }) });
    ok.textContent = r.ok ? "Guardado." : "No se pudo guardar.";
  });
  $("borrar").addEventListener("click", async () => {
    if ($("confirmar-borrar").value !== "BORRAR") {
      $("confirmar-borrar").focus();
      return;
    }
    await enviar("/api/yo/borrar", { confirmacion: "BORRAR" });
    location.href = "/";
  });
  $("form-invitar").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await enviar("/api/admin/usuarios", { email: $("invitar-correo").value.trim() });
    $("invitar-ok").hidden = false;
    $("invitar-ok").textContent = r ? "Invitado. Mándale el link de la app." : "No se pudo invitar (¿ya estaba invitado?).";
    verCuenta();
  });
  $("salir").addEventListener("click", async () => { await enviar("/api/salir", {}); location.href = "/"; });
}

async function mostrar() {
  const vista = (location.hash || "#inicio").slice(1);
  const nombre = VISTAS.includes(vista) ? vista : "inicio";
  for (const v of VISTAS) $(`v-${v}`).hidden = v !== nombre;
  for (const a of document.querySelectorAll(".pestanas a")) {
    a.classList.toggle("activa", a.getAttribute("href") === `#${nombre}`);
  }
  try {
    if (nombre === "inicio") await verInicio();
    if (nombre === "bandeja") await verBandeja();
    if (nombre === "movimientos") await verMovimientos();
    if (nombre === "cobrar") await verCobrar();
    if (nombre === "cuenta") await verCuenta();
    $("pestanas").hidden = false;
  } catch (e) {
    if (e.sinSesion) {
      for (const v of VISTAS) $(`v-${v}`).hidden = v !== "entrar";
      $("pestanas").hidden = true;
    }
  }
}

function red() {
  $("estado-red").hidden = navigator.onLine;
  if (navigator.onLine) vaciarCola();
}

window.addEventListener("online", red);
window.addEventListener("offline", red);
window.addEventListener("hashchange", mostrar);
document.addEventListener("DOMContentLoaded", () => {
  prepararTema();
  prepararCuadre();
  prepararCuenta();
  prepararMovimientos();
  llenarClases();
  prepararAnotar();
  prepararCobrar();
  red();
  mostrar();
});
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");

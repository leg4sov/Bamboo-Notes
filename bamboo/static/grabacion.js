// Vista de una grabación: reproductor, pestañas, saltar en el audio y los silencios, seguir la transcripción, muestra de una
// voz y aviso de cambios mientras se procesa.
"use strict";

const $ = (id) => document.getElementById(id);
const audio = $("audio");
const PESTANAS = ["resumen", "transcripcion", "hablantes"];
const CADA_MS = 3000;

// --- Pestañas: la elegida va en la dirección (#hablantes), así sobrevive a recargar ----------

function mostrarPestana() {
  const ancla = location.hash.slice(1);
  const frase = /^s\d+$/.test(ancla) ? $(ancla) : null; // #s12: se vuelve a la frase recién editada
  const activa = frase ? "transcripcion" : PESTANAS.includes(ancla) ? ancla : "resumen";
  for (const nombre of PESTANAS) $("panel-" + nombre).hidden = nombre !== activa;
  for (const enlace of document.querySelectorAll("[data-pestana]")) {
    if (enlace.dataset.pestana === activa) enlace.setAttribute("aria-current", "true");
    else enlace.removeAttribute("aria-current");
  }
  if (frase) {
    const plegado = frase.closest("details");
    if (plegado) plegado.open = true;
    elegir(frase.querySelector("[data-t]"));
    audio.currentTime = elegida[0]; // el play sigue desde ella
    frase.scrollIntoView({ block: "center" });
  } else if (activa === "transcripcion" && actual && !audio.paused) {
    actual.scrollIntoView({ block: "center" }); // al volver a la pestaña, directo a lo que suena
  }
}

// --- Audio ------------------------------------------------------------------

const POR_MUESTRA = 3; // speakers.MUESTRA_N_FRAGMENTOS
let muestra = null; // la que está sonando: { boton, fragmentos: [[inicio, fin], ...], i }

function saltar(segundo) {
  audio.currentTime = segundo; // el navegador pide al servidor solo ese trozo (HTTP Range)
  audio.play().catch(() => {}); // si el formato falla, ya avisa el evento "error"
}

function olvidarMuestra() {
  if (muestra) muestra.boton.textContent = t("▶ Muestra");
  muestra = null;
}

// Reproduce una tanda de fragmentos de una voz, uno detrás de otro.
function reproducirMuestra(boton) {
  if (muestra && muestra.boton === boton) return audio.pause();
  olvidarMuestra();
  const desde = Number(boton.dataset.tanda ?? 0) * POR_MUESTRA;
  muestra = { boton, fragmentos: JSON.parse(boton.dataset.fragmentos).slice(desde, desde + POR_MUESTRA), i: 0 };
  boton.textContent = t("⏸ Parar");
  saltar(muestra.fragmentos[0][0]);
}

// "Otra muestra": pasa a la tanda siguiente (tras la última, la primera) y la reproduce. "▶ Muestra" repite esa.
function otraMuestra(boton) {
  const tandas = Math.ceil(JSON.parse(boton.dataset.fragmentos).length / POR_MUESTRA);
  boton.dataset.tanda = (Number(boton.dataset.tanda ?? 0) + 1) % tandas;
  olvidarMuestra(); // si ya estaba sonando, que no se tome como "parar"
  reproducirMuestra(boton);
}

audio.addEventListener("timeupdate", () => {
  if (!muestra || audio.seeking) return;
  const [inicio, fin] = muestra.fragmentos[muestra.i];
  // Si el punto de reproducción está lejos del fragmento, se ha movido a mano la barra: se deja la muestra.
  if (audio.currentTime < inicio - 1 || audio.currentTime > fin + 1) return olvidarMuestra();
  if (audio.currentTime < fin) return;
  muestra.i += 1;
  if (muestra.i < muestra.fragmentos.length) {
    audio.currentTime = muestra.fragmentos[muestra.i][0];
  } else {
    olvidarMuestra(); // ya: el aviso "pause" llega tarde y antes puede colarse otro "timeupdate"
    audio.pause();
  }
});
audio.addEventListener("pause", olvidarMuestra);

// --- Mandos del reproductor, con el estilo de la web --------------------------
// El <audio> sigue haciendo el trabajo; aquí solo se cambian sus botones. Si este script fallara, quedan los del
// navegador.

const posicion = $("posicion");
const tocar = $("tocar");
const ritmo = $("ritmo");
const VELOCIDADES = [1, 1.25, 1.5, 2];

function reloj(segundos) { // el mismo formato que speakers.mmss, para que cuadre con la transcripción
  const s = Math.floor(segundos);
  const dos = (n) => String(n).padStart(2, "0");
  return (s >= 3600 ? `${Math.floor(s / 3600)}:` : "") + `${dos(Math.floor(s / 60) % 60)}:${dos(s % 60)}`;
}

function pintarPosicion() {
  posicion.value = audio.currentTime;
  $("ahora").textContent = reloj(audio.currentTime);
  posicion.setAttribute("aria-valuetext", reloj(audio.currentTime));
  posicion.style.setProperty("--hecho", `${posicion.max > 0 ? (posicion.value / posicion.max) * 100 : 0}%`);
}

function pintarDuracion() { // hasta que el navegador la sabe, vale la que puso el servidor
  if (Number.isFinite(audio.duration)) {
    posicion.max = audio.duration;
    $("total").textContent = reloj(audio.duration);
  }
  pintarPosicion();
}

function pintarBoton() {
  tocar.classList.toggle("en-marcha", !audio.paused);
  tocar.setAttribute("aria-label", audio.paused ? t("Reproducir") : t("Pausar"));
}

function fallar() {
  $("fallo-audio").hidden = false;
  tocar.disabled = posicion.disabled = ritmo.disabled = true;
}

tocar.addEventListener("click", () => { if (audio.paused) audio.play().catch(() => {}); else audio.pause(); });
posicion.addEventListener("input", () => { audio.currentTime = Number(posicion.value); pintarPosicion(); });
ritmo.addEventListener("click", () => {
  audio.playbackRate = VELOCIDADES[(VELOCIDADES.indexOf(audio.playbackRate) + 1) % VELOCIDADES.length];
});
audio.addEventListener("ratechange", () => { ritmo.textContent = `${I18N.idioma === "es" ? String(audio.playbackRate).replace(".", ",") : audio.playbackRate}×`; });
// El botón mira el estado del audio, no el clic: también arranca al pulsar una frase o una muestra.
audio.addEventListener("play", pintarBoton);
audio.addEventListener("pause", pintarBoton);
audio.addEventListener("timeupdate", pintarPosicion);
audio.addEventListener("durationchange", pintarDuracion);
audio.addEventListener("error", fallar);
audio.controls = false;
$("barra").hidden = false;
pintarDuracion();
if (audio.error) fallar();

// --- Seguir la transcripción en vivo -----------------------------------------

const frases = [...document.querySelectorAll("[data-t]")]; // en orden de tiempo
const reproductor = document.querySelector(".reproductor"); // fijo arriba: tapa lo que pasa por debajo
const sinAnimacion = matchMedia("(prefers-reduced-motion: reduce)");
let actual = null; // la frase que está sonando
let abiertoAlSeguir = null; // intervención plegada que se ha abierto sola, para volver a cerrarla

// --- Saltar silencios ----------------------------------------------------------
// Un hueco es el rato sin frases entre una y la siguiente. Lo plegado como "Posible ruido" cuenta como hueco.
// Se calcula antes de "seguir" y escucha antes, para que este ya vea la posición nueva.

const HUECO_S = 1.5; // los más cortos son pausas normales al hablar
const ANTES_S = 0.2; // para no comerse el principio de la frase siguiente
const huecos = []; // [desde, adónde se salta]
let hablado = 0; // hasta dónde llega lo dicho (las frases pueden solaparse)
for (const f of frases) {
  if (f.closest(".ruido")) continue;
  const inicio = Number(f.dataset.t);
  if (inicio - hablado >= HUECO_S) huecos.push([hablado, inicio - ANTES_S]);
  hablado = Math.max(hablado, Number(f.dataset.fin));
}

let elegida = null; // [inicio, fin] de la frase pulsada a propósito: se oye entera aunque sea ruido
function elegir(frase) { elegida = [Number(frase.dataset.t), Number(frase.dataset.fin)]; }

const silencios = $("silencios");
let saltando = true; // activado por defecto; se recuerda en este navegador
try { saltando = localStorage.getItem("bamboo-silencios") !== "no"; } catch {}

function pintarSilencios() { silencios?.setAttribute("aria-pressed", String(saltando)); }
silencios?.addEventListener("click", () => {
  saltando = !saltando;
  try { localStorage.setItem("bamboo-silencios", saltando ? "si" : "no"); } catch {}
  pintarSilencios();
});
pintarSilencios();

audio.addEventListener("timeupdate", () => {
  if (!saltando || muestra || audio.paused || audio.seeking) return; // la muestra de una voz manda sobre esto
  const t = audio.currentTime;
  if (elegida && t >= elegida[0] - 0.05 && t < elegida[1]) return;
  const hueco = huecos.find(([desde, hasta]) => t >= desde && t < hasta - 0.1);
  if (hueco) audio.currentTime = hueco[1];
});

function seEntera(elemento) {
  const caja = elemento.getBoundingClientRect();
  return caja.height > 0 && caja.top >= reproductor.offsetHeight && caja.bottom <= innerHeight;
}

function seguir() {
  // La que suena es la última que ya ha empezado (0.05 s de margen por los redondeos al saltar).
  // El ruido que sigue plegado no cuenta: no se abre solo.
  const frase = frases.findLast((f) => Number(f.dataset.t) <= audio.currentTime + 0.05
    && !f.closest("details.ruido:not([open])")) ?? null;
  if (frase === actual) return;
  // Solo se arrastra la pantalla si estabas viendo la frase anterior: si te has ido a leer otra parte, se respeta.
  const siguiendo = !actual || seEntera(actual);
  actual?.classList.remove("sonando");
  actual = frase;
  const plegado = frase?.closest("details") ?? null;
  const corrigiendo = document.querySelector(".corregir[open]"); // escribiendo: ni se cierra ni se mueve nada
  if (abiertoAlSeguir && abiertoAlSeguir !== plegado) {
    if (!abiertoAlSeguir.querySelector(".corregir[open]")) abiertoAlSeguir.open = false;
    abiertoAlSeguir = null;
  }
  if (!frase) return;
  if (plegado && !plegado.open) {
    plegado.open = true;
    abiertoAlSeguir = plegado;
  }
  frase.classList.add("sonando");
  // offsetParent es null si la pestaña Transcripción está oculta.
  if (siguiendo && !corrigiendo && frase.offsetParent && !seEntera(frase)) {
    frase.scrollIntoView({ block: "center", behavior: sinAnimacion.matches ? "auto" : "smooth" });
  }
}
audio.addEventListener("timeupdate", seguir);

// --- Desplegar o plegar todas las intervenciones (útil en una reunión, sin profesor) ----------

const desplegar = $("desplegar");
if (desplegar) {
  const plegados = [...document.querySelectorAll("details.plegado")];
  const todosAbiertos = () => plegados.every((p) => p.open);
  const rotular = () => { desplegar.textContent = todosAbiertos() ? t("Plegar todo") : t("Desplegar todo"); };
  desplegar.addEventListener("click", () => {
    const abrir = !todosAbiertos();
    abiertoAlSeguir = null; // a partir de aquí mandas tú
    for (const plegado of plegados) plegado.open = abrir;
  });
  for (const plegado of plegados) plegado.addEventListener("toggle", rotular);
  rotular();
}

// Los menús (colores y hablantes) se cierran al pulsar fuera o con Escape: un <details> solo no lo hace.
function cerrarMenus(salvo) {
  for (const menu of document.querySelectorAll(".paleta[open], .desplegable[open]")) {
    if (!menu.contains(salvo)) menu.open = false;
  }
}
document.addEventListener("keydown", (evento) => { if (evento.key === "Escape") cerrarMenus(null); });

// Un solo "escuchador" para toda la página: mira en qué se ha pulsado.
document.addEventListener("click", (evento) => {
  cerrarMenus(evento.target);
  const frase = evento.target.closest("[data-t]");
  if (frase) {
    olvidarMuestra();
    elegir(frase);
    return saltar(Number(frase.dataset.t));
  }
  const cancelar = evento.target.closest("[data-cancelar]"); // al ser type="reset" ya recupera el texto
  if (cancelar) cancelar.closest("details").open = false;
  const boton = evento.target.closest("[data-fragmentos]");
  if (boton) reproducirMuestra(boton);
  const otra = evento.target.closest("[data-otra]");
  if (otra) otraMuestra(otra.parentElement.querySelector("[data-fragmentos]"));
});

// Al abrir el lápiz, el cursor va directo al texto. "toggle" no sube por la página: se escucha al bajar (true).
document.addEventListener("toggle", (evento) => {
  if (evento.target.matches(".corregir[open]")) evento.target.querySelector("textarea").focus();
}, true);

// --- Hablantes: un solo "Guardar cambios" para todas las voces ---------------------------------
// Los campos de cada tarjeta pertenecen al formulario #voces (atributo form), aunque no estén dentro de él.

const formVoces = $("voces");
if (formVoces) {
  const pendiente = $("pendiente");
  let guardando = false;
  const cambiado = (c) => (c.type === "radio" ? c.checked !== c.defaultChecked : c.value !== c.defaultValue);
  const revisar = () => { pendiente.hidden = ![...formVoces.elements].some((c) => c.matches("input") && cambiado(c)); };
  document.addEventListener("input", (evento) => { if (evento.target.form === formVoces) revisar(); });
  formVoces.addEventListener("reset", () => setTimeout(revisar)); // "reset" llega antes de devolver los valores
  formVoces.addEventListener("submit", () => { guardando = true; });
  // Si te vas (o recargas) con cambios sin guardar, el navegador pregunta antes.
  addEventListener("beforeunload", (evento) => { if (!pendiente.hidden && !guardando) evento.preventDefault(); });
}

// --- Mientras se procesa: preguntar cada pocos segundos y recargar si algo cambia -------------

const proceso = $("proceso");
if (proceso) {
  setInterval(async () => {
    try {
      const respuesta = await fetch(`/api/grabacion/${proceso.dataset.id}/estado`);
      if (respuesta.status === 401) return location.assign("/login");
      if (!respuesta.ok) return;
      const ahora = await respuesta.json();
      const cambio = ahora.estado !== proceso.dataset.estado || String(ahora.posicion ?? "") !== proceso.dataset.posicion;
      if (cambio) location.reload();
    } catch { /* sin conexión: se reintenta en la siguiente vuelta */ }
  }, CADA_MS);
}

addEventListener("hashchange", mostrarPestana);
mostrarPestana();

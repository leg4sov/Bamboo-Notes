// Página de subida: envía el audio con barra de progreso y refresca la lista de las últimas subidas.
"use strict";

const $ = (id) => document.getElementById(id);

const ESTADOS = {
  en_cola: "En cola",
  convirtiendo: "Convirtiendo",
  transcribiendo: "Transcribiendo",
  separando_voces: "Separando voces",
  resumiendo: "Resumiendo",
  listo: "Listo",
  error: "Error",
};
const CADA_MS = 5000;
const MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];

// En qué paso del dibujo va cada estado (el 0, "Audio recibido", ya está hecho si hay tarjeta).
const PASO_ACTUAL = { convirtiendo: 1, transcribiendo: 1, separando_voces: 1, resumiendo: 2 };
const DETALLE = {
  convirtiendo: "Preparando el audio…",
  transcribiendo: "Extrayendo el contenido del audio…",
  separando_voces: "Distinguiendo quién habla…",
  resumiendo: "Escribiendo los apuntes…",
};

// --- Formulario ----------------------------------------------------------

function mostrarArchivo() {
  const archivo = $("archivo").files[0];
  $("zona").hidden = Boolean(archivo);
  $("ficha").hidden = !archivo;
  if (archivo) {
    $("nombre-archivo").textContent = archivo.name;
    $("tamano-archivo").textContent = (archivo.size / 1024 / 1024).toLocaleString("es", { maximumFractionDigits: 1 }) + " MB";
  }
}

// Al elegir asignatura se propone su idioma por defecto; cambiarlo afecta solo a este audio.
// Los menús son radios con el estilo de la web (menus.js); el idioma de cada asignatura viene en data-idiomas.
const IDIOMAS = JSON.parse($("formulario").dataset.idiomas);
const elegido = (nombre) => $("formulario").querySelector(`input[name="${nombre}"]:checked`)?.value ?? "";

function alCambiarAsignatura() {
  const nombre = elegido("asignatura");
  const esNueva = nombre === "";
  $("nueva").hidden = !esNueva;
  if (!esNueva && IDIOMAS[nombre]) elegirOpcion($("menu-idioma"), IDIOMAS[nombre]);
  $("ayuda-idioma").textContent = esNueva
    ? "Quedará como idioma por defecto de la asignatura nueva."
    : "Viene el de la asignatura. Si lo cambias, vale solo para este audio.";
}

function avisar(texto, malo = false) {
  $("aviso").textContent = texto;
  $("aviso").classList.toggle("mal", malo);
  $("aviso").hidden = !texto;
}

// La asignatura recién creada pasa al desplegable sin recargar la página.
function recordarAsignaturaNueva() {
  const nombre = $("nueva").value.trim();
  if (elegido("asignatura") !== "" || !nombre) return;
  if (!(nombre in IDIOMAS)) {
    const nuevaOpcion = $("menu-asignatura").querySelector('input[value=""]').closest("label");
    const opcion = nuevaOpcion.cloneNode(true);
    opcion.querySelector("input").value = nombre;
    opcion.querySelector("span").textContent = nombre;
    nuevaOpcion.before(opcion);
    IDIOMAS[nombre] = elegido("idioma");
  }
  elegirOpcion($("menu-asignatura"), nombre);
  $("nueva").value = "";
  alCambiarAsignatura();
}

function subir(evento) {
  evento.preventDefault(); // el envío lo hacemos nosotros, para poder medir el progreso
  const archivo = $("archivo").files[0];
  if (!archivo) return avisar("Elige primero una grabación.", true);
  // Solo por comodidad: el servidor vuelve a comprobarlo todo.
  if (archivo.size > Number($("formulario").dataset.maxBytes)) return avisar("El archivo pasa de 500 MB.", true);
  if (elegido("asignatura") === "" && !$("nueva").value.trim()) return avisar("Escribe el nombre de la asignatura.", true);

  const datos = new URLSearchParams(new FormData($("formulario")));
  datos.set("ext", archivo.name.split(".").pop().toLowerCase());

  // XMLHttpRequest y no fetch: fetch no informa de cuánto se ha subido.
  const peticion = new XMLHttpRequest();
  peticion.open("POST", "/api/subir?" + datos);
  peticion.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    const tanto = Math.round((100 * e.loaded) / e.total);
    $("barra").value = tanto;
    $("porcentaje").textContent = tanto + " %";
  };
  peticion.onload = () => {
    if (peticion.status === 401) return location.assign("/login");
    let respuesta = {};
    try { respuesta = JSON.parse(peticion.responseText); } catch { /* no era JSON */ }
    if (peticion.status !== 200) return avisar(respuesta.error || `El servidor respondió ${peticion.status}.`, true);
    const recibido = respuesta.posicion ? `Recibido · en cola (posición ${respuesta.posicion})` : "Recibido";
    avisar(recibido + "\nPuedes cerrar esta página.");
    recordarAsignaturaNueva();
    $("archivo").value = "";
    $("titulo").value = "";
    mostrarArchivo();
    refrescar();
  };
  peticion.onerror = () => avisar("Se cortó la conexión durante la subida. Inténtalo otra vez.", true);
  peticion.onloadend = () => {
    $("enviar").disabled = false;
    $("progreso").hidden = true;
  };

  avisar("");
  $("barra").value = 0;
  $("porcentaje").textContent = "0 %";
  $("progreso").hidden = false;
  $("enviar").disabled = true;
  peticion.send(archivo); // el cuerpo son los bytes del archivo, tal cual
}

// --- Lista de últimas subidas --------------------------------------------

// Siempre textContent (nunca innerHTML): títulos y errores no pueden colar HTML.
function crear(etiqueta, clase, texto) {
  const elemento = document.createElement(etiqueta);
  elemento.className = clase;
  elemento.textContent = texto;
  return elemento;
}

function fechaCorta(iso) {
  const [anio, mes, dia] = iso.split("-").map(Number);
  return `${dia} ${MESES[mes - 1]} ${anio}`;
}

function pasos(estado) {
  const actual = PASO_ACTUAL[estado];
  const lista = crear("ol", "pasos", "");
  ["Audio recibido", "Transcribiendo", "Preparando el resumen"].forEach((nombre, i) => {
    const paso = crear("li", i < actual ? "paso hecho" : i === actual ? "paso ahora" : "paso", "");
    paso.append(crear("span", "", nombre));
    if (i === actual) paso.append(crear("small", "", DETALLE[estado]));
    lista.append(paso);
  });
  return lista;
}

function tarjeta(g) {
  const enMarcha = g.estado in PASO_ACTUAL;
  const li = crear("li", enMarcha ? "tarjeta activa" : "tarjeta", "");
  const datos = crear("div", "datos", "");
  datos.append(crear("strong", "", g.titulo || "Clase sin título todavía"));
  datos.append(crear("span", "meta", `${g.asignatura} • ${fechaCorta(g.fecha)} • ${g.idioma}`));
  const fila = crear("div", "fila", "");
  let estado = ESTADOS[g.estado] || g.estado;
  if (g.posicion) estado = `En cola (posición ${g.posicion})`;
  fila.append(crear("span", g.estado === "error" ? "chip mal" : "chip", estado));
  if (g.duracion_s) {
    const duracion = g.duracion_s < 60 ? `${Math.round(g.duracion_s)} s` : `${Math.round(g.duracion_s / 60)} min`;
    fila.append(crear("span", "duracion", duracion));
  }
  datos.append(fila);
  li.append(crear("span", "icono", ""), datos);
  if (enMarcha) li.append(pasos(g.estado));
  if (g.error) li.append(crear("span", "detalle-error", g.error));
  return li;
}

let pintado = ""; // lo último dibujado: si no cambia nada, no se repinta (y la animación no salta)

async function refrescar() {
  try {
    const respuesta = await fetch("/api/recientes");
    if (respuesta.status === 401) return location.assign("/login");
    if (!respuesta.ok) throw new Error(respuesta.status);
    const texto = await respuesta.text();
    const grabaciones = JSON.parse(texto);
    if (texto !== pintado) $("recientes").replaceChildren(...grabaciones.map(tarjeta));
    pintado = texto;
    $("estado-lista").textContent = "Todavía no has subido nada.";
    $("estado-lista").hidden = grabaciones.length > 0;
  } catch {
    $("estado-lista").textContent = "Sin conexión con el servidor. Reintentando…";
    $("estado-lista").hidden = false;
  }
}

$("archivo").addEventListener("change", mostrarArchivo);
$("quitar").addEventListener("click", () => { $("archivo").value = ""; mostrarArchivo(); });
$("menu-asignatura").addEventListener("change", alCambiarAsignatura);
$("formulario").addEventListener("submit", subir);

mostrarArchivo();
alCambiarAsignatura();
refrescar();
setInterval(refrescar, CADA_MS);

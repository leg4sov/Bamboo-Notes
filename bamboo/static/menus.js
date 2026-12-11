// Menús propios (en lugar de los <select> y el calendario del sistema). Los menús son radios y casillas por
// dentro: aquí solo se pone la etiqueta elegida, se cierran al elegir (o con clic fuera / Esc) y se filtran las
// notas al buscar. El calendario sustituye a <input type="date" data-calendario> (sin JavaScript queda el nativo).

// Todo dentro de una función: así sus nombres no chocan con los de subir.js o grabacion.js.
(() => {
"use strict";

// Idioma de la interfaz: la página manda en un JSON (#i18n) el idioma, el calendario y los textos ya traducidos.
// La función t con la clave en español devuelve el traducido (o él mismo) y rellena los {} con lo que se pase detrás.
const I18N = { idioma: "es", meses: [], dias: "LMXJVSD", textos: {},
  ...JSON.parse(document.getElementById("i18n")?.textContent ?? "{}") };
window.I18N = I18N;
window.t = (clave, ...datos) => datos.reduce((s, d) => s.replace("{}", () => d), I18N.textos[clave] ?? clave);

// Para otros scripts: marca una opción de un menú propio y pone su etiqueta (sin abrirlo ni cerrarlo).
window.elegirOpcion = (menu, valor) => {
  const radio = [...menu.querySelectorAll('input[type="radio"]')].find((r) => r.value === valor);
  if (!radio) return;
  radio.checked = true;
  menu.querySelector("[data-etiqueta]").textContent = radio.closest("label").textContent.trim();
};

// Lo que no se puede deshacer (unir voces, borrar) pide confirmación: el texto va en data-confirmar.
document.addEventListener("submit", (evento) => {
  // En el botón pulsado (la papelera de una frase comparte formulario con "Guardar") o en el formulario.
  const texto = evento.submitter?.dataset.confirmar ?? evento.target.dataset.confirmar;
  if (!texto) return;
  const destino = evento.submitter?.textContent.trim() ?? ""; // el botón de la voz elegida
  if (!confirm(texto.replace("{destino}", () => destino))) evento.preventDefault();
});

// Las peticiones largas a Gemini (PDF y prompt de un tema): mientras dura, los botones se apagan y sale el aviso de espera.
document.addEventListener("submit", (evento) => {
  const f = evento.target;
  if (!f.matches("form[data-generando]") || evento.defaultPrevented) return;
  setTimeout(() => { for (const b of f.querySelectorAll("button")) b.disabled = true; }, 0);
  f.querySelector("[data-espera]")?.removeAttribute("hidden");
});
// Si se vuelve atrás desde la caché, los botones no se quedan apagados.
addEventListener("pageshow", (evento) => {
  if (!evento.persisted) return;
  for (const b of document.querySelectorAll("form[data-generando] button")) b.disabled = false;
  for (const e of document.querySelectorAll("form[data-generando] [data-espera]")) e.hidden = true;
});

// «Copiar»: copia el texto del elemento al que apunta data-copiar. Sin permiso del portapapeles (una página sin https), copia seleccionándolo.
document.addEventListener("click", async (evento) => {
  const boton = evento.target.closest("[data-copiar]");
  if (!boton) return;
  const origen = document.querySelector(boton.dataset.copiar);
  try {
    await navigator.clipboard.writeText(origen.value ?? origen.textContent);
  } catch {
    origen.select();
    document.execCommand("copy");
  }
  const etiqueta = boton.querySelector("span");
  const antes = etiqueta.textContent;
  etiqueta.textContent = t("Copiado");
  setTimeout(() => { etiqueta.textContent = antes; }, 1800);
});

// Los formularios con data-auto (idioma de la interfaz) se envían al elegir.
document.addEventListener("change", (evento) => evento.target.closest("form[data-auto]")?.requestSubmit());

// Cambio de tema sin recargar: se pinta al momento con una transición suave y la cookie se guarda aparte.
document.addEventListener("submit", (evento) => {
  if (!evento.target.matches(".temas") || !evento.submitter) return;
  evento.preventDefault();
  const tema = evento.submitter.value;
  const raiz = document.documentElement;
  raiz.classList.add("cambiando-tema");
  raiz.dataset.tema = tema;
  for (const b of evento.target.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b === evento.submitter));
  setTimeout(() => raiz.classList.remove("cambiando-tema"), 450);
  fetch("/tema", { method: "POST", body: new URLSearchParams({ tema, volver: "/healthz" }) });
});

// --- Acceso desde la red: el interruptor de la barra y el de Ajustes cambian sin recargar. -------------
// El PC avisa cada 30 s de que sigue abierto (si no, el servidor cierra la red a los 2 min) y la respuesta
// pone al día todas las pestañas.
function pintarRed(red) {
  const [texto, accion] = red.abierta ? [t("Red abierta"), t("Pulsa para cerrarla")] : [t("Red cerrada"), t("Pulsa para abrirla")];
  for (const b of document.querySelectorAll(".red-boton")) {
    b.classList.toggle("abierta", red.abierta);
    b.value = red.abierta ? "cerrar" : "abrir";
    b.setAttribute("aria-pressed", String(red.abierta));
    b.setAttribute("aria-label", `${texto}. ${accion}`);
    b.title = `${texto}. ${accion}`;
    b.querySelector("span").textContent = texto;
  }
  for (const r of document.querySelectorAll('form[data-red] input[name="estado"]')) r.checked = (r.value === "abrir") === red.abierta;
  for (const a of document.querySelectorAll("[data-red-aviso]")) a.hidden = !red.abierta;
  for (const d of document.querySelectorAll("[data-red-direccion]")) {
    d.hidden = !red.direccion;
    d.querySelector("strong").textContent = red.direccion ?? "";
  }
}
const pedirRed = (ruta, cuerpo) => fetch(ruta, { method: "POST", body: cuerpo })
  .then((r) => (r.ok ? r.json() : Promise.reject())).then(pintarRed).catch(() => {});

document.addEventListener("submit", (evento) => {
  if (!evento.target.matches("form[data-red]")) return;
  evento.preventDefault();
  const datos = new FormData(evento.target, evento.submitter);
  datos.set("volver", "/api/red"); // el servidor contesta con el estado nuevo en JSON
  pedirRed("/red", new URLSearchParams(datos));
});
for (const b of document.querySelectorAll(".red-boton")) {
  b.setAttribute("aria-label", `${b.textContent.trim()}. ${b.classList.contains("abierta") ? t("Pulsa para cerrarla") : t("Pulsa para abrirla")}`);
  b.title = b.getAttribute("aria-label");
}
if (document.querySelector("form[data-red]")) setInterval(() => pedirRed("/api/latido"), 30000);

const ABIERTOS = "details[data-menu][open], details[data-notas][open]";
const crear = (clase, texto) => Object.assign(document.createElement("span"), { className: clase, textContent: texto });

function pintarElegidas(notas) {
  const nombres = [...notas.querySelectorAll("input:checked")].map((i) => i.closest("label").dataset.titulo);
  notas.parentElement.querySelector("[data-elegidas]").replaceChildren(
    ...(nombres.length ? nombres.map((n) => crear("chip", n)) : [crear("secundario", t("Ninguna todavía."))]));
}

document.addEventListener("change", (evento) => {
  const notas = evento.target.closest("[data-notas]");
  if (notas) return pintarElegidas(notas);
  const menu = evento.target.closest("[data-menu]");
  if (!menu || evento.target.type !== "radio") return;
  const etiqueta = menu.querySelector("[data-etiqueta]");
  if (etiqueta) etiqueta.textContent = evento.target.closest("label").textContent.trim();
  if (menu.matches("[data-colores]")) menu.className = menu.className.replace(/\bc-\S+/, `c-${evento.target.value}`);
  menu.open = false;
  menu.querySelector("summary").focus();
});

document.addEventListener("input", (evento) => {
  if (!evento.target.matches("[data-buscar]")) return;
  const busca = evento.target.value.trim().toLowerCase();
  const caja = evento.target.closest(".opciones");
  let alguna = false;
  for (const opcion of caja.querySelectorAll("label[data-nombre]")) {
    opcion.hidden = !opcion.dataset.nombre.includes(busca);
    alguna ||= !opcion.hidden;
  }
  for (const titulo of caja.querySelectorAll(".grupo-opciones")) titulo.hidden = Boolean(busca);
  caja.querySelector("[data-sin-resultados]").hidden = alguna;
});

document.addEventListener("keydown", (evento) => {
  if (evento.key === "Enter" && evento.target.matches("[data-buscar]")) evento.preventDefault(); // no enviar
  if (evento.key === "Escape") for (const d of document.querySelectorAll(ABIERTOS)) d.open = false;
});

document.addEventListener("click", (evento) => {
  for (const d of document.querySelectorAll(ABIERTOS)) if (!evento.composedPath().includes(d)) d.open = false;
});

// --- Calendario --------------------------------------------------------------------------------
const MESES = I18N.meses;
const aIso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const legible = (iso) => {
  const [a, m, d] = iso.split("-").map(Number);
  return `${d} ${MESES[m - 1].slice(0, 3)} ${a}`;
};

function boton(texto, datos, clase = "") {
  const b = Object.assign(document.createElement("button"), { type: "button", textContent: texto, className: clase });
  Object.assign(b.dataset, datos);
  return b;
}

function calendario(campo) {
  const caja = Object.assign(document.createElement("details"), { className: "menu calendario" });
  caja.dataset.menu = "";
  const resumen = document.createElement("summary");
  resumen.setAttribute("aria-label", campo.getAttribute("aria-label") || t("Fecha"));
  const etiqueta = document.createElement("span");
  resumen.append(etiqueta);
  const panel = Object.assign(document.createElement("div"), { className: "opciones" });
  const titulo = document.createElement("strong");
  const cabecera = Object.assign(document.createElement("div"), { className: "cabecera-mes" });
  cabecera.append(boton("‹", { mes: -1 }), titulo, boton("›", { mes: 1 }));
  cabecera.firstChild.setAttribute("aria-label", t("Mes anterior"));
  cabecera.lastChild.setAttribute("aria-label", t("Mes siguiente"));
  const dias = Object.assign(document.createElement("div"), { className: "dias" });
  const pie = Object.assign(document.createElement("div"), { className: "pie-calendario" });
  pie.append(boton(t("Hoy"), { dia: aIso(new Date()) }));
  if (!campo.required) pie.append(boton(t("Cualquier fecha"), { dia: "" }));
  panel.append(cabecera, dias, pie);
  caja.append(resumen, panel);

  const visto = campo.value ? new Date(`${campo.value}T00:00`) : new Date();
  visto.setDate(1);
  const pintar = () => {
    etiqueta.textContent = campo.value ? legible(campo.value) : t("Cualquier fecha");
    titulo.textContent = `${MESES[visto.getMonth()]} ${visto.getFullYear()}`;
    const hoy = aIso(new Date());
    const celdas = I18N.dias.split("").map((l) => Object.assign(document.createElement("span"), { textContent: l }));
    for (let i = 0; i < (visto.getDay() + 6) % 7; i++) celdas.push(document.createElement("span"));
    const dia = new Date(visto);
    while (dia.getMonth() === visto.getMonth()) {
      const iso = aIso(dia);
      const b = boton(String(dia.getDate()), { dia: iso }, [iso === campo.value && "elegido", iso === hoy && "hoy"].filter(Boolean).join(" "));
      b.setAttribute("aria-label", legible(iso));
      celdas.push(b);
      dia.setDate(dia.getDate() + 1);
    }
    dias.replaceChildren(...celdas);
  };

  panel.addEventListener("click", (evento) => {
    const b = evento.target.closest("button");
    if (!b) return;
    if (b.dataset.mes) {
      visto.setMonth(visto.getMonth() + Number(b.dataset.mes));
      return pintar();
    }
    campo.value = b.dataset.dia;
    if (campo.value) visto.setTime(new Date(`${campo.value}T00:00`).setDate(1));
    pintar();
    caja.open = false;
    resumen.focus();
    campo.dispatchEvent(new Event("change", { bubbles: true }));
  });
  campo.type = "hidden"; // el valor (AAAA-MM-DD) se sigue enviando con el formulario
  campo.after(caja);
  pintar();
}

for (const campo of document.querySelectorAll('input[type="date"][data-calendario]')) calendario(campo);

// Lo que se desplaza en horizontal (el calendario de actividad en el móvil) empieza por lo más reciente.
for (const caja of document.querySelectorAll("[data-al-final]")) caja.scrollLeft = caja.scrollWidth;

// --- Barra lateral plegable (en el PC). Plegada por defecto; se recuerda en este navegador. ----------
const plegar = document.getElementById("plegar");
function pintarPlegar() {
  const abierta = document.documentElement.classList.contains("lateral-abierta");
  plegar.setAttribute("aria-expanded", String(abierta));
  plegar.setAttribute("aria-label", abierta ? t("Plegar el menú") : t("Desplegar el menú"));
  plegar.title = plegar.getAttribute("aria-label");
}
if (plegar) {
  pintarPlegar();
  plegar.addEventListener("click", () => {
    const abierta = document.documentElement.classList.toggle("lateral-abierta");
    try { localStorage.setItem("bamboo-lateral", abierta ? "abierta" : "plegada"); } catch {}
    pintarPlegar();
  });
}

// --- Animación de entrada (Inicio, al abrir la web): crecen las cañas y se escribe el nombre. -------
const intro = document.getElementById("intro");
if (intro && document.documentElement.classList.contains("con-intro")) {
  const texto = "Bamboo Notes";
  const destino = document.getElementById("intro-texto");
  let acabada = false;
  const terminar = () => {
    if (acabada) return;
    acabada = true;
    intro.classList.add("intro-fuera");
    setTimeout(() => document.documentElement.classList.remove("con-intro"), 550);
  };
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
    destino.textContent = texto;
    setTimeout(terminar, 700);
  } else {
    let letras = 0;
    const escribir = () => {
      destino.textContent = texto.slice(0, ++letras);
      setTimeout(letras < texto.length ? escribir : terminar, letras < texto.length ? 80 : 800);
    };
    // Se escribe cuando acaba de crecer la última caña (o a los 2 s, por si la animación no llega a empezar).
    let empezada = false;
    const empezar = () => { if (!empezada) { empezada = true; escribir(); } };
    intro.querySelector(".c3").addEventListener("animationend", empezar);
    setTimeout(empezar, 2000);
  }
  intro.addEventListener("click", terminar); // un clic la salta
}
})();

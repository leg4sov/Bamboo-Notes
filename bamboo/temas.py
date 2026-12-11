"""Temas: el PDF explicativo y el prompt de tutor que escribe Gemini a partir de las clases de un tema.

Gemini devuelve HTML con diagramas SVG. Antes de convertirlo en PDF se limpia con una lista blanca (limpiar_html) y
WeasyPrint no puede pedir nada a internet (solo lee direcciones data:). Las rutas de los archivos del prompt de tutor las
pone la aplicación: Gemini solo redacta el texto y deja un hueco.
"""

import html
import os
import re
import subprocess
import threading
from contextlib import contextmanager
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

from bamboo import config, db, gemini, i18n, notes, speakers, summarize

MAX_ENTRADA = 400_000  # caracteres que se mandan a Gemini; las clases que no caben van solo con su resumen
HUECO_RUTAS = "{{RUTAS}}"  # donde Gemini deja la lista de archivos del prompt de tutor
PLANTILLA_PDF = Path(__file__).resolve().parent / "plantilla_pdf.html"
LOGO = Path(__file__).resolve().parent / "static" / "logo.svg"
ESQUEMA_PDF = {"type": "object", "required": ["descripcion", "html"],
               "properties": {"descripcion": {"type": "string"}, "html": {"type": "string"}}}
ESQUEMA_TUTOR = {"type": "object", "required": ["prompt"], "properties": {"prompt": {"type": "string"}}}


# --- Limpiar el HTML de Gemini ------------------------------------------------------------------------------
_HTML = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody", "tfoot",
         "tr", "th", "td", "caption", "strong", "em", "b", "i", "u", "code", "pre", "blockquote", "br", "hr", "span",
         "div", "section", "aside", "figure", "figcaption", "small", "sub", "sup", "mark", "a", "img", "svg"}
_SVG = {"g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "defs", "marker",
        "lineargradient", "radialgradient", "stop", "svg"}
_SIN_CIERRE = {"br", "hr", "img"}
# Estas se tiran con todo lo que llevan dentro; las desconocidas (<font>, <math>...) solo pierden la etiqueta.
_PROHIBIDAS = {"script", "style", "iframe", "object", "embed", "link", "meta", "base", "form", "input", "button",
               "textarea", "select", "noscript", "template", "foreignobject", "head", "title", "frame", "frameset",
               "applet", "audio", "video", "canvas", "use", "image", "animate", "set", "animatetransform"}
# De estas no hay contenido que tirar (<link> o <input> no se cierran): solo se quita la etiqueta, no lo que viene después.
_PROHIBIDAS_VACIAS = {"link", "meta", "base", "input", "embed", "frame", "image", "use", "animate", "set", "animatetransform"}
_ATRIBUTOS = {"class", "id", "title"}
_ATRIBUTOS_DE = {"a": {"href"}, "img": {"src", "alt", "width", "height"}, "td": {"colspan", "rowspan"},
                 "th": {"colspan", "rowspan", "scope"}, "ol": {"start"}}
_ATRIBUTOS_SVG = {
    "viewbox", "width", "height", "preserveaspectratio", "role", "aria-label", "aria-hidden", "d", "x", "y", "x1", "x2",
    "y1", "y2", "cx", "cy", "r", "rx", "ry", "dx", "dy", "points", "fill", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-opacity", "fill-opacity", "fill-rule", "opacity", "transform",
    "text-anchor", "dominant-baseline", "font-size", "font-weight", "font-family", "font-style", "letter-spacing",
    "marker-start", "marker-mid", "marker-end", "markerwidth", "markerheight", "markerunits", "refx", "refy", "orient",
    "offset", "stop-color", "stop-opacity", "gradientunits", "gradienttransform"}
_IMAGEN = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]{1,1500000}")
_URL_LOCAL = re.compile(r"url\(\s*#[\w-]+\s*\)", re.I)
_MAX_VALOR = 5000
MAX_HTML = 2_000_000


def _valor_valido(nombre: str, valor: str) -> bool:
    """Un valor de atributo solo vale si no puede llevar a otro sitio: sin 'url(' que no sea una referencia local,
    sin 'javascript:' ni caracteres de control."""
    if len(valor) > _MAX_VALOR or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", valor):
        return False
    bajo = re.sub(r"\s+", "", valor.lower())
    if "javascript:" in bajo or "vbscript:" in bajo or "expression(" in bajo:
        return False
    if "url(" in bajo and len(_URL_LOCAL.findall(valor)) != valor.lower().count("url("):
        return False
    if nombre == "id":
        return re.fullmatch(r"[A-Za-z][\w-]{0,60}", valor) is not None
    if nombre == "class":
        return re.fullmatch(r"[\w -]{0,100}", valor) is not None
    if nombre == "href":
        return re.fullmatch(r"#[\w-]{1,60}", valor) is not None  # solo anclas dentro del documento
    if nombre == "src":
        return _IMAGEN.fullmatch(valor) is not None  # solo imágenes incrustadas (data:)
    if nombre in ("colspan", "rowspan", "start"):
        return valor.isdecimal() and len(valor) <= 3
    return True


class _Limpiador(HTMLParser):
    """Reescribe el HTML dejando solo etiquetas y atributos de la lista blanca, con el texto escapado."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.salida: list[str] = []
        self.abiertas: list[str] = []
        self.saltando = ""   # etiqueta prohibida cuyo contenido se está tirando
        self.anidadas = 0    # y cuántas del mismo nombre hay dentro
        self.en_svg = 0

    def _atributos(self, etiqueta: str, atributos: list, en_svg: bool) -> str:
        validos = _ATRIBUTOS | _ATRIBUTOS_DE.get(etiqueta, set()) | (_ATRIBUTOS_SVG if en_svg else set())
        return "".join(f' {nombre}="{html.escape(valor or "", quote=True)}"' for nombre, valor in atributos
                       if nombre in validos and _valor_valido(nombre, valor or ""))

    def handle_starttag(self, etiqueta, atributos, cerrada=False):
        if self.saltando:
            if etiqueta == self.saltando and not cerrada:
                self.anidadas += 1
            return
        if etiqueta in _PROHIBIDAS:
            if not cerrada and etiqueta not in _PROHIBIDAS_VACIAS:
                self.saltando, self.anidadas = etiqueta, 0
            return
        if etiqueta not in (_SVG if self.en_svg else _HTML):  # dentro de un <svg> solo etiquetas SVG; fuera, solo HTML
            return
        puestos = self._atributos(etiqueta, atributos, bool(self.en_svg) or etiqueta == "svg")
        if etiqueta == "img" and " src=" not in puestos:
            return  # una imagen sin dirección válida no pinta nada
        self.salida.append(f"<{etiqueta}{puestos}>")
        if etiqueta in _SIN_CIERRE:
            return
        if cerrada:
            self.salida.append(f"</{etiqueta}>")
            return
        self.abiertas.append(etiqueta)
        if etiqueta == "svg":
            self.en_svg += 1

    def handle_startendtag(self, etiqueta, atributos):
        self.handle_starttag(etiqueta, atributos, cerrada=True)

    def handle_endtag(self, etiqueta):
        if self.saltando:
            if etiqueta == self.saltando:
                if self.anidadas:
                    self.anidadas -= 1
                else:
                    self.saltando = ""
            return
        if etiqueta in self.abiertas:
            while self.abiertas:
                ultima = self.abiertas.pop()
                self.salida.append(f"</{ultima}>")
                if ultima == "svg":
                    self.en_svg -= 1
                if ultima == etiqueta:
                    break

    def handle_data(self, texto):
        if not self.saltando:
            self.salida.append(html.escape(texto, quote=False))

    def terminar(self) -> str:
        self.saltando = ""  # algo prohibido sin cerrar: lo que había dentro ya se tiró
        while self.abiertas:
            self.handle_endtag(self.abiertas[-1])
        return "".join(self.salida)


def limpiar_html(texto: str) -> str:
    """El HTML de Gemini, reescrito solo con etiquetas y atributos de la lista blanca: sin scripts, estilos, formularios,
    iframes, atributos on*, enlaces que no sean anclas ni direcciones que puedan pedir algo a internet."""
    limpio = _Limpiador()
    limpio.feed(texto[:MAX_HTML])
    limpio.close()
    return limpio.terminar()


def _sin_red() -> object:
    """Para WeasyPrint: solo se leen direcciones data:. Nada sale a internet ni lee archivos del PC."""
    from weasyprint.urls import URLFetcher
    return URLFetcher(allowed_protocols=("data",))


def _fecha_larga(hoy: date) -> str:
    return f"{hoy.day} {i18n.mes(hoy.month)} {hoy.year}"


def construir_pdf(titulo: str, asignatura: str, cuerpo: str, idioma: str, hoy: date | None = None) -> bytes:
    """El PDF: portada con el tema, la asignatura y la fecha, y el cuerpo ya limpio. Sin tocar internet."""
    import weasyprint  # tarda en importarse y solo hace falta aquí
    hoy = hoy or date.today()
    with i18n.como(idioma):
        valores = {"lang": idioma, "titulo": html.escape(titulo), "asignatura": html.escape(asignatura),
                   "fecha": _fecha_larga(hoy), "cuerpo": cuerpo, "logo": LOGO.read_text(encoding="utf-8"),
                   "etiqueta": i18n.t("Tema"), "pie": html.escape(f"{asignatura} · {titulo}")}
    pagina = re.sub(r"\{\{(\w+)\}\}", lambda m: valores.get(m.group(1), m.group(0)),
                    PLANTILLA_PDF.read_text(encoding="utf-8"))
    return weasyprint.HTML(string=pagina, url_fetcher=_sin_red()).write_pdf()


# --- Carpeta de descargas -----------------------------------------------------------------------------------
def carpeta_por_defecto() -> Path:
    """La carpeta de descargas del usuario (xdg-user-dir DOWNLOAD); si no se sabe, ~/Downloads."""
    try:
        r = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=3)
        ruta = Path(r.stdout.strip())
        if r.returncode == 0 and r.stdout.strip() and ruta != Path.home():
            return ruta
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.home() / "Downloads"


def validar_carpeta(texto: str) -> Path:
    """Una carpeta que existe y donde se puede escribir. Llega de un formulario: se comprueba antes de guardarla."""
    texto = texto.strip()
    if not texto or "\x00" in texto:
        raise config.ErrorBamboo("Escribe la ruta de una carpeta.")
    ruta = Path(texto).expanduser()
    if not ruta.is_absolute():
        raise config.ErrorBamboo("La carpeta tiene que ser una ruta completa (empieza por / o por ~).")
    ruta = ruta.resolve()
    if not ruta.is_dir():
        raise config.ErrorBamboo("Esa carpeta no existe.")
    if not os.access(ruta, os.W_OK | os.X_OK):
        raise config.ErrorBamboo("No se puede escribir en esa carpeta.")
    return ruta


def carpeta_descargas(ajustes: dict) -> Path:
    """La carpeta elegida en Ajustes o, si no hay, la de descargas del sistema. Siempre una que existe y se puede escribir."""
    return validar_carpeta(ajustes.get("carpeta_descargas") or str(carpeta_por_defecto()))


def guardar_sin_pisar(carpeta: Path, nombre: str, datos: bytes) -> Path:
    """Escribe 'nombre.pdf' en la carpeta; si ya existe uno, 'nombre (2).pdf'... Nunca pisa nada."""
    base = notes.nombre_seguro(nombre)
    for n in range(1, 1000):
        ruta = carpeta / (f"{base}.pdf" if n == 1 else f"{base} ({n}).pdf")
        try:
            with open(ruta, "xb") as f:  # 'x': falla si existe, aunque se haya creado hace un instante
                f.write(datos)
            return ruta
        except FileExistsError:
            continue
    raise config.ErrorBamboo("No se pudo elegir un nombre libre para el PDF.")


# --- Lo que se manda a Gemini --------------------------------------------------------------------------------
_en_marcha: set[tuple[int, str]] = set()
_cerrojo = threading.Lock()


@contextmanager
def ocupado(tema_id: int, que: str):
    """Una sola petición a la vez por tema y tipo: un doble clic no gasta dos del cupo."""
    clave = (tema_id, que)
    with _cerrojo:
        if clave in _en_marcha:
            raise config.ErrorBamboo("Ya se está generando esto para este tema. Espera a que termine.")
        _en_marcha.add(clave)
    try:
        yield
    finally:
        with _cerrojo:
            _en_marcha.discard(clave)


def idioma_resumen(ajustes: dict) -> str:
    return ajustes.get("idioma_resumen") if ajustes.get("idioma_resumen") in i18n.IDIOMAS else "es"


def clases_listas(tema_id: int) -> list[dict]:
    """Las clases terminadas del tema con su resumen, de la más antigua a la más reciente."""
    todas = [db.grabacion(c["id"]) for c in db.listar(tema_id=tema_id)]
    return sorted((g for g in todas if g["estado"] == "listo" and g["resumen_md"]), key=lambda g: (g["fecha"], g["id"]))


def _transcripcion(g: dict, idioma: str) -> str:
    hablantes = {h["id"]: h for h in db.hablantes(g["id"])}
    turnos = speakers.agrupar_turnos(speakers.fiables(db.segmentos(g["id"])))
    return "\n".join(summarize.lineas_de_turnos(turnos, hablantes, idioma))


def texto_de_clases(clases: list[dict], idioma: str, con_transcripcion: bool) -> str:
    """Las clases en orden, cada una con su resumen y, si caben (MAX_ENTRADA), su transcripción fiable."""
    partes, usado = [], 0
    with i18n.como(idioma):
        for n, g in enumerate(clases, 1):
            cabecera = i18n.t("### Clase {}: {} ({})", n, g["titulo"] or i18n.t("Sin título"), g["fecha"])
            resumen = f"{i18n.t('Resumen')}:\n{g['resumen_md'].strip()}"
            parte = f"{cabecera}\n{resumen}"
            usado += len(parte)
            if con_transcripcion:
                transcripcion = _transcripcion(g, idioma)
                if transcripcion and usado + len(transcripcion) <= MAX_ENTRADA:
                    usado += len(transcripcion)
                    parte += f"\n{i18n.t('Transcripción')}:\n{transcripcion}"
            partes.append(parte)
    return "\n\n".join(partes)


def _requisitos(tema_id: int) -> tuple[dict, dict, str]:
    """El tema, los ajustes y el idioma, comprobando que Gemini está activado (los dos botones solo sirven con él)."""
    t = db.tema(tema_id)
    ajustes = db.ajustes()
    if not ajustes.get("gemini_activo"):
        raise config.ErrorBamboo("Activa Gemini en Ajustes para generar esto.")
    return t, ajustes, idioma_resumen(ajustes)


def generar_pdf(tema_id: int) -> Path:
    """Una petición a Gemini y el PDF en la carpeta de descargas. Devuelve su ruta."""
    t, ajustes, idioma = _requisitos(tema_id)
    carpeta = carpeta_descargas(ajustes)  # antes de gastar una petición
    clases = clases_listas(tema_id)
    if not clases:
        raise config.ErrorBamboo("Este tema aún no tiene clases terminadas.")
    with i18n.como(idioma):
        vocabulario = t["vocabulario"].strip() or i18n.t("(ninguno indicado)")
    prompt = summarize._prompt("pdf_tema", idioma, asignatura=t["asignatura"], tema=t["nombre"],
                               vocabulario=vocabulario, clases=texto_de_clases(clases, idioma, True))
    r = gemini.generar_json(prompt, ajustes, ESQUEMA_PDF, "Google no terminó el PDF ({})")
    if not isinstance(r.get("html"), str) or not isinstance(r.get("descripcion"), str):
        raise gemini.Fallo("Google devolvió una respuesta que no se entiende")
    cuerpo = limpiar_html(r["html"])
    if len(re.sub(r"<[^>]*>|\s", "", cuerpo)) < 200:
        raise config.ErrorBamboo("Google no devolvió contenido suficiente para el PDF.")
    pdf = construir_pdf(t["nombre"], t["asignatura"], cuerpo, idioma)
    ruta = guardar_sin_pisar(carpeta, f"{t['asignatura']} - {t['nombre']}", pdf)
    db.editar_tema(tema_id, pdf_path=str(ruta), pdf_fecha=date.today().isoformat(),
                   descripcion=" ".join(r["descripcion"].replace("[[", "").replace("]]", "").split())[:600])
    return ruta


def rutas_del_tema(t: dict, idioma: str) -> list[str]:
    """'Etiqueta: /ruta/absoluta' de cada archivo que existe: la nota del tema, el PDF y, de cada clase, su nota del vault y
    su .md de Bamboo. Las pone la aplicación, no Gemini."""
    from bamboo import vault
    lineas = []
    with i18n.como(idioma):
        raiz = vault.config.VAULT_DIR.resolve() if vault.activo() else None

        def poner(etiqueta: str, ruta: Path | None) -> None:
            if ruta and ruta.is_file():
                lineas.append(f"- {etiqueta}: {ruta}")

        poner(i18n.t("Nota del tema en Obsidian"), raiz / t["vault_path"] if raiz and t["vault_path"] else None)
        poner(i18n.t("PDF del tema"), Path(t["pdf_path"]) if t["pdf_path"] else None)
        for g in clases_listas(t["id"]):
            nombre = f"{g['fecha']} - {g['titulo'] or i18n.t('Sin título')}"
            poner(i18n.t("Clase {} (nota en Obsidian)", nombre), raiz / g["vault_path"] if raiz and g["vault_path"] else None)
            poner(i18n.t("Clase {} (apuntes y transcripción completa de Bamboo)", nombre),
                  config.DATA_DIR / g["nota_path"] if g["nota_path"] else None)
    return lineas


def poner_rutas(prompt: str, rutas: list[str], idioma: str) -> str:
    """Sustituye el hueco por la lista real de archivos; si Gemini no lo dejó, la lista va al final."""
    with i18n.como(idioma):
        lista = "\n".join(rutas) or i18n.t("(no hay archivos guardados todavía)")
        if HUECO_RUTAS in prompt:
            return prompt.replace(HUECO_RUTAS, lista).strip()
        return f"{prompt.strip()}\n\n{i18n.t('Archivos que tienes que leer:')}\n{lista}"


def generar_prompt_tutor(tema_id: int) -> str:
    """Una petición a Gemini; el prompt queda guardado en el tema con su fecha. Devuelve el prompt."""
    t, ajustes, idioma = _requisitos(tema_id)
    clases = clases_listas(tema_id)
    if not clases:
        raise config.ErrorBamboo("Este tema aún no tiene clases terminadas.")
    with i18n.como(idioma):
        vocabulario = t["vocabulario"].strip() or i18n.t("(ninguno indicado)")
    prompt = summarize._prompt("tutor", idioma, asignatura=t["asignatura"], tema=t["nombre"], vocabulario=vocabulario,
                               clases=texto_de_clases(clases, idioma, False))
    r = gemini.generar_json(prompt, ajustes, ESQUEMA_TUTOR, "Google no terminó el prompt ({})")
    if not isinstance(r.get("prompt"), str) or not r["prompt"].strip():
        raise gemini.Fallo("Google devolvió una respuesta que no se entiende")
    final = poner_rutas(r["prompt"], rutas_del_tema(t, idioma), idioma)
    db.editar_tema(tema_id, prompt_tutor=final, prompt_fecha=date.today().isoformat())
    return final

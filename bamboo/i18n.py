"""Interfaz en español (la de siempre) o en inglés. El idioma es un ajuste global (tabla 'ajustes', clave 'idioma').

Los textos están escritos en español en el propio código y las plantillas: _("Guardar"). En inglés se busca ese texto
en traducciones.EN; si falta, sale el español (nunca un error). Los textos con datos llevan {} y los datos aparte:
_("Ajustes de {}", nombre). Un mensaje ya compuesto (un error guardado en la base, un f-string) se reconoce igual
por su forma: «Falta {} en .env» traduce «Falta HF_TOKEN en .env».

El contenido (transcripciones, resúmenes, títulos, notas .md, prompts) no se traduce.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from markupsafe import Markup

from bamboo.traducciones import EN

IDIOMAS = {"es": "Español", "en": "English"}  # cada uno con su nombre: este selector no se traduce
MESES = {"es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
                "noviembre", "diciembre"],
         "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December"]}
DIAS = {"es": "LMXJVSD", "en": "MTWTFSS"}  # iniciales de lunes a domingo, para el calendario

_idioma: ContextVar[str] = ContextVar("idioma", default="es")


def fijar(codigo: str | None) -> None:
    _idioma.set(codigo if codigo in IDIOMAS else "es")


def actual() -> str:
    return _idioma.get()


@contextmanager
def como(codigo: str | None):
    """Dentro del bloque, t() y _() salen en este idioma (la nota de una clase va en el idioma de su resumen)."""
    token = _idioma.set(codigo if codigo in IDIOMAS else "es")
    try:
        yield
    finally:
        _idioma.reset(token)


def _patron(clave: str) -> re.Pattern:
    return re.compile("(.+?)".join(re.escape(p) for p in clave.split("{}")), re.S)


# Las traducciones con huecos, para reconocer mensajes ya compuestos. Primero las de más texto fijo («{} en {}» no
# debe ganar a «Falta {} en .env») y ninguna que sea casi solo huecos.
PATRONES = [(_patron(es), en) for es, en in sorted(EN.items(), key=lambda p: -len(p[0].replace("{}", "")))
            if "{}" in es and len(es.replace("{}", "").strip()) >= 6]


def traducir(texto: str) -> str:
    """El texto en el idioma actual, sin rellenar los huecos."""
    if actual() == "es":
        return texto
    if texto in EN:
        return EN[texto]
    for patron, en in PATRONES:
        m = patron.fullmatch(texto)
        if m:  # los huecos también pueden ser texto traducible ("clave {}: {}" con un mensaje dentro)
            return en.format(*(traducir(g) if len(g) > 2 else g for g in m.groups()))
    for separador in ("; ", "\n"):  # varios avisos seguidos
        if separador in texto:
            return separador.join(traducir(p) for p in texto.split(separador))
    return texto


def t(texto: str, *datos) -> str:
    resultado = traducir(texto)
    return resultado.format(*datos) if datos else resultado


def html(texto: str, *datos) -> Markup:
    """Para las plantillas: el texto puede llevar etiquetas (<code>) y los datos se escapan."""
    return Markup(traducir(texto)).format(*datos) if datos else Markup(traducir(texto))


def inicial_dia(numero: int) -> str:
    """Inicial del día de la semana (0 = lunes) para el calendario de actividad."""
    return DIAS[actual()][numero]


def mes(numero: int, corto: bool = False) -> str:
    nombre = MESES[actual()][numero - 1]
    return nombre[:3] if corto else nombre


def claves_js(carpeta: Path) -> list[str]:
    """Los textos t("...") de los .js de la carpeta: son los que hay que mandar al navegador."""
    claves = set()
    for js in carpeta.glob("*.js"):
        claves.update(re.findall(r'\bt\(\s*"((?:[^"\\]|\\.)*)"', js.read_text(encoding="utf-8")))
    return sorted(claves)


def textos_js(claves: list[str]) -> dict:
    """Lo que necesita el JavaScript de la página: idioma, calendario y sus textos traducidos."""
    return {"idioma": actual(), "meses": MESES[actual()], "dias": DIAS[actual()],
            "textos": {c: traducir(c) for c in claves if traducir(c) != c}}

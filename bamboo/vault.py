"""Copia de cada clase en el vault de Obsidian (VAULT_DIR), en la carpeta elegida en los ajustes de su asignatura.

Reglas, por las normas del vault de Oleg:
- Solo se crean notas nuevas. Una nota ya exportada se reescribe únicamente si sigue tal como la dejó Bamboo
  (misma huella sha256); si Oleg la editó, la movió o la borró, no se toca.
- Nunca se renombra ni se mueve una nota ya exportada: Obsidian solo arregla los enlaces si el cambio se hace en él.
- Los [[enlaces]] solo apuntan a notas que existen en el momento de escribir, y sin ambigüedad.
- Las carpetas solo se crean desde los ajustes de la asignatura (nunca al exportar). La única excepción es «Temas»,
  dentro de la carpeta de la asignatura, que se crea al guardar la primera nota de un tema.
"""

import hashlib
import json
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path

from bamboo import config, db, i18n, notes
from bamboo.speakers import agrupar_turnos, fiables, mmss

# Las clases solo se guardan en el conocimiento del vault, hasta 3 niveles (04-Knowledge/ASIR/Redes).
CARPETA_CLASES = "04-Knowledge"
MAX_NIVELES = 4  # 04-Knowledge/ASIR/Implantacion Web/Clases
NOTA_PROYECTO = "Bamboo Notes"  # cada clase enlaza la nota de este proyecto en el vault, si existe y es única
NO_CLASES = {"AI conversations"}  # chats guardados por el hook, no apuntes
# Notas que no se ofrecen para enlazar: sistema, diario personal y esos chats.
NO_ENLAZAR = {"00-Core", "06-Journal", *NO_CLASES}
PLANTILLA_VAULT = "00-Core/Templates/Clase Template.md"  # si Oleg la crea, manda sobre la de Bamboo
PLANTILLA_BAMBOO = {"es": Path(__file__).resolve().parent / "plantilla_clase.md",
                    "en": Path(__file__).resolve().parent / "plantilla_clase.en.md"}  # según el idioma del resumen
ROMPE_ENLACES = re.compile(r"[#^\[\]|]")  # en el nombre de una nota, estos caracteres rompen [[...]]
CARPETA_DE_CLASES = "Clases"  # dentro de la carpeta de cada asignatura: las notas de clase, aparte de sus temas
CARPETA_DE_TEMAS = "Temas"    # también dentro de la carpeta de la asignatura: una nota por tema de Bamboo
MAX_TEMAS = 5
MAX_CANDIDATAS = 150  # las que se ofrecen a Gemini: con tantas la lista ya no ayuda
# Palabras que no dicen de qué trata una nota: no bastan para enlazarla (ya sin tildes ni mayúsculas).
GENERICAS = {
    "practica", "practicas", "instalacion", "configuracion", "implantacion", "implementacion", "aplicacion",
    "aplicativo", "servidor", "server", "basica", "basico", "entorno", "web", "introduccion", "administracion",
    "conexion", "apuntes", "teoria", "tema", "ejercicio", "ejercicios", "clase", "clases", "resumen", "notas", "nota",
    "guia", "con", "para", "por", "del", "una", "los", "las", "the", "and", "for", "with", "from", "into"}


def activo() -> bool:
    return config.VAULT_DIR is not None and config.VAULT_DIR.is_dir()


def _raiz() -> Path:
    if not activo():
        raise config.ErrorBamboo("No hay vault configurado (VAULT_DIR en .env).")
    return config.VAULT_DIR.resolve()


def _permitida(rel: Path) -> bool:
    partes = rel.parts
    return (1 <= len(partes) <= MAX_NIVELES and partes[0] == CARPETA_CLASES and not NO_CLASES & set(partes)
            and not any(p.startswith(".") for p in partes))


def _permitidas() -> list[str]:
    raiz = _raiz()
    return sorted((str(p.relative_to(raiz)) for p in raiz.joinpath(CARPETA_CLASES).rglob("*")
                   if p.is_dir() and _permitida(p.relative_to(raiz))), key=str.lower)


def carpetas() -> list[str]:
    """Donde se puede guardar una asignatura (p. ej. 04-Knowledge/ASIR/Redes), para el menú de ajustes."""
    return [c for c in _permitidas() if c.count("/") >= 1]


def padres() -> list[str]:
    """Donde se puede crear una carpeta nueva sin pasar de MAX_NIVELES."""
    return [CARPETA_CLASES] + [c for c in _permitidas() if c.count("/") < MAX_NIVELES - 1]


def etiqueta_carpeta(rel: str) -> str:
    """'04-Knowledge/ASIR/Redes' → 'ASIR › Redes' (para leerlo en el menú)."""
    return " › ".join(Path(rel).parts[1:]) or "Knowledge"


def carpeta(rel: str) -> Path:
    """Ruta real de una carpeta del vault. Es una frontera de seguridad: llega del formulario."""
    raiz = _raiz()
    ruta = (raiz / rel).resolve()
    if not rel or not ruta.is_relative_to(raiz) or not _permitida(ruta.relative_to(raiz)):
        raise config.ErrorBamboo("Esa carpeta no se puede usar.")
    if not ruta.is_dir():
        raise config.ErrorBamboo(f"La carpeta «{rel}» ya no existe en el vault.")
    return ruta


def relativa(rel: str) -> str:
    """La misma carpeta escrita de forma única (sin '..' ni barras de más), para guardarla."""
    return str(carpeta(rel).relative_to(_raiz()))


def crear_carpeta(padre: str, nombre: str) -> str:
    """Crea una carpeta (un nivel) dentro de otra existente y devuelve su ruta relativa."""
    nombre = nombre_nota(nombre)
    nueva = carpeta(padre) / nombre
    nueva.mkdir(exist_ok=True)
    return str(nueva.relative_to(_raiz()))


def nombre_nota(texto: str) -> str:
    """nombre_seguro, sin los caracteres que rompen un [[enlace]]."""
    return notes.nombre_seguro(ROMPE_ENLACES.sub(" ", texto))


def _indice() -> dict[str, list[Path]]:
    """Nombre en minúsculas → notas con ese nombre, en todo el vault (así resuelve Obsidian los [[enlaces]])."""
    raiz, indice = _raiz(), {}
    for ruta in raiz.rglob("*.md"):
        if not any(p.startswith(".") for p in ruta.relative_to(raiz).parts):
            indice.setdefault(ruta.stem.lower(), []).append(ruta)
    return indice


def _es_indice(ruta: Path) -> bool:
    """Notas índice: las que se llaman como su carpeta (Networking/Networking.md), o con 'type: index' o la
    etiqueta 'indice' en la cabecera (como ASIR.md)."""
    if ruta.stem == ruta.parent.name:
        return True
    with open(ruta, encoding="utf-8", errors="replace") as f:
        cabecera = f.read(600)
    return re.search(r"^type:\s*index\b|^\s*-\s*(indice|índice|index)\s*$", cabecera, re.M) is not None


def notas_enlazables() -> list[dict]:
    """Notas que se ofrecen en "Enlazar con": las índice primero. 'valor' es lo que se guarda (nombre o ruta)."""
    raiz, indice, notas = _raiz(), _indice(), []
    for iguales in indice.values():
        for ruta in iguales:
            rel = ruta.relative_to(raiz)
            if NO_ENLAZAR & set(rel.parts[:-1]) or ROMPE_ENLACES.search(ruta.stem):
                continue
            notas.append({"ruta": ruta, "nombre": ruta.stem, "carpeta": " › ".join(rel.parts[:-1]),
                          "valor": ruta.stem if len(iguales) == 1 else str(rel.with_suffix("")),
                          "indice": _es_indice(ruta)})
    return sorted(notas, key=lambda n: (not n["indice"], n["nombre"].lower()))


def marcadas(texto: str) -> tuple[set[Path], list[str]]:
    """Las notas guardadas en un campo de enlaces y las líneas que ya no llevan a ninguna."""
    indice, rutas, perdidas = _indice(), set(), []
    for linea in (l for l in texto.splitlines() if l.strip()):
        try:
            rutas.add(resolver(linea, indice))
        except config.ErrorBamboo:
            perdidas.append(linea.strip())
    return rutas, perdidas


def resolver(texto: str, indice: dict | None = None) -> Path:
    """'ASIR', '[[ASIR]]' o '04-Knowledge/Networking/Networking' → la nota. Error si no existe o hay varias."""
    nombre = texto.strip().removeprefix("[[").removesuffix("]]").split("|")[0].strip().removesuffix(".md")
    raiz = _raiz()
    if "/" in nombre:
        ruta = (raiz / f"{nombre}.md").resolve()
        if ruta.is_relative_to(raiz) and ruta.is_file():
            return ruta
        raise config.ErrorBamboo(f"No existe la nota «{nombre}».")
    candidatas = (indice if indice is not None else _indice()).get(nombre.lower(), [])
    if not candidatas:
        raise config.ErrorBamboo(f"No existe la nota «{nombre}».")
    if len(candidatas) > 1:
        raise config.ErrorBamboo(f"Hay {len(candidatas)} notas «{nombre}»: escribe su ruta (carpeta/nombre).")
    return candidatas[0]


def validar_enlaces(texto: str) -> str:
    """Las líneas del campo 'enlaces' de los ajustes: todas deben ser notas que existen."""
    lineas = [l.strip() for l in texto.splitlines() if l.strip()]
    if lineas and not activo():
        raise config.ErrorBamboo("Para enlazar notas hace falta VAULT_DIR en .env.")
    indice = _indice() if lineas else {}
    problemas = []
    for linea in lineas:
        try:
            enlace(resolver(linea, indice), indice)
        except config.ErrorBamboo as e:
            problemas.append(str(e))
    if problemas:
        raise config.ErrorBamboo("\n".join(problemas))
    return "\n".join(lineas)


def enlace(ruta: Path, indice: dict) -> str:
    """[[nombre]] si solo hay una nota con ese nombre; si no, con la ruta para que no haya duda."""
    if ROMPE_ENLACES.search(ruta.stem):
        raise config.ErrorBamboo(f"El nombre de la nota «{ruta.stem}» no se puede enlazar.")
    if len(indice.get(ruta.stem.lower(), [])) == 1:
        return f"[[{ruta.stem}]]"
    return f"[[{ruta.relative_to(_raiz()).with_suffix('')}|{ruta.stem}]]"


def huella(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _etiqueta(texto: str) -> str:
    etiqueta = re.sub(r"[^\w/-]", "", "-".join(texto.lower().split()))
    return "" if etiqueta.isdigit() else etiqueta


def _sin_enlaces(texto: str) -> str:
    """El modelo o Whisper podrían escribir [[algo]]: sería un enlace a una nota que no existe."""
    return texto.replace("[[", r"\[\[")


def _campo(texto: str) -> str:
    """Para ir entre comillas dobles en el YAML de la cabecera."""
    return " ".join(str(texto).replace("\\", "/").replace('"', "'").split())


def _clave(texto: str) -> str:
    """Sin tildes, mayúsculas ni signos: «Implantación Web» y «implantacion-web» son lo mismo."""
    return " ".join(_palabras(texto))


def _palabras(texto: str) -> list[str]:
    sin_tildes = "".join(c for c in unicodedata.normalize("NFKD", texto.lower()) if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", sin_tildes)


def _sin_clases(rel: str) -> Path:
    """La carpeta de la asignatura: la de sus clases sin el «Clases» del final, si lo lleva."""
    partes = Path(rel).parts
    return Path(*partes[:-1]) if len(partes) > 1 and partes[-1] == CARPETA_DE_CLASES else Path(rel)


def sugerida(nombre: str) -> str | None:
    """La carpeta de clases que se llama como la asignatura (04-Knowledge/ASIR/Redes/Clases para «Redes»), si solo hay una."""
    if not activo():
        return None
    for ultima in (CARPETA_DE_CLASES, None):  # primero la carpeta «Clases» de la asignatura; si no, la carpeta misma
        coinciden = [c for c in carpetas() if Path(c).parts[-1] == ultima and len(Path(c).parts) >= 3
                     and _clave(Path(c).parts[-2]) == _clave(nombre)] if ultima else [
            c for c in carpetas() if _clave(Path(c).parts[-1]) == _clave(nombre)]
        if len(coinciden) == 1:
            return coinciden[0]
    return None


def candidatas(g: dict) -> list[Path] | None:
    """Las notas con las que puede enlazar una clase por su tema: las de la carpeta de su asignatura (menos las clases) y
    las notas índice de 04-Knowledge. None si la clase no va a ningún vault."""
    if not activo() or not g["carpeta_vault"]:
        return None
    try:
        base = carpeta(str(_sin_clases(g["carpeta_vault"])))
    except config.ErrorBamboo:
        return None
    raiz = _raiz()
    exportadas = {raiz / r for r in db.rutas_vault()}
    notas = {r for r in base.rglob("*.md") if not {CARPETA_DE_CLASES, CARPETA_DE_TEMAS} & set(r.relative_to(base).parts[:-1])
             and not any(p.startswith(".") for p in r.relative_to(raiz).parts) and r not in exportadas}
    notas |= {r for r in raiz.joinpath(CARPETA_CLASES).glob("*/*.md")
              if r.stem == r.parent.name and r.parent.name not in NO_ENLAZAR}
    notas = [r for r in notas if not ROMPE_ENLACES.search(r.stem)]
    return sorted(notas, key=lambda r: (r.stem.lower(), str(r)))[:MAX_CANDIDATAS]


def temas_locales(g: dict, notas: list[Path]) -> list[Path]:
    """Sin Gemini: una nota sale si alguna palabra propia de su título aparece entera en el título o el resumen de la
    clase. Las más acertadas primero (qué parte de sus palabras propias salen) y como mucho MAX_TEMAS."""
    del_texto = set(_palabras(f"{g['titulo'] or ''} {g['resumen_md'] or ''}"))
    de_la_asignatura = set(_palabras(g["asignatura"]))
    puntuadas = []
    for ruta in notas:
        propias = {p for p in _palabras(ruta.stem) if len(p) >= 3 and not p.isdigit() and p not in GENERICAS
                   and p not in de_la_asignatura and not re.fullmatch(r"ra\d+", p)}
        salen = propias & del_texto
        if salen:
            puntuadas.append((-len(salen) / len(propias), -len(salen), ruta.stem.lower(), ruta))
    return [p[-1] for p in sorted(puntuadas)[:MAX_TEMAS]]


def temas_de_gemini(notas: list[Path], numeros: list) -> list[Path]:
    """Los números que devuelve Gemini (desde 1), solo los que existen en la lista, sin repetir y con tope."""
    elegidas = []
    for n in numeros:
        if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(notas) and notas[n - 1] not in elegidas:
            elegidas.append(notas[n - 1])
    return elegidas[:MAX_TEMAS]


def guardar_temas(g: dict, notas: list[Path] | None, numeros: list | None) -> str | None:
    """Lo que se guarda en 'enlaces_auto': las rutas elegidas (JSON), o None si la clase no va a ningún vault.
    'numeros' son los de Gemini sobre 'notas'; sin ellos (no hubo Gemini) se aplica la regla local."""
    if notas is None:
        return None
    elegidas = temas_de_gemini(notas, numeros) if numeros is not None else temas_locales(g, notas)
    return json.dumps([str(r.relative_to(_raiz())) for r in elegidas], ensure_ascii=False)


def _de_arriba(g: dict, indice: dict) -> list[Path]:
    """La nota de cada carpeta por encima de las clases (ASIR, la asignatura), si existe y es única en el vault."""
    raiz = _raiz()
    por_nombre: dict[str, list[Path]] = {}
    for rutas in indice.values():
        for ruta in rutas:
            if not NO_ENLAZAR & set(ruta.relative_to(raiz).parts[:-1]):
                por_nombre.setdefault(_clave(ruta.stem), []).append(ruta)
    unicas = (por_nombre.get(_clave(n), []) for n in _sin_clases(g["carpeta_vault"]).parts[1:])
    return [u[0] for u in unicas if len(u) == 1]


def _temas(g: dict) -> list[Path]:
    """Los temas ya elegidos; si aún no (clase sin elegir), los de la regla local. Las notas que ya no existen se quitan."""
    raiz = _raiz()
    if g.get("enlaces_auto") is not None:
        rutas = [raiz / r for r in json.loads(g["enlaces_auto"])]
    else:
        rutas = temas_locales(g, candidatas(g) or [])
    return [r for r in rutas if r.is_file()]


def enlaces_de(g: dict, indice: dict) -> tuple[list[str], list[str]]:
    """Enlaces de la nota y los que ya no se pueden resolver. En este orden: los manuales (del grupo y de la asignatura),
    los automáticos (carpetas de arriba, la nota del proyecto Bamboo Notes y temas) y la clase anterior. Nunca se repite una nota ni se crea ninguna."""
    lineas, fallos, vistas = [], [], set()

    def añadir(ruta: Path, anterior: bool = False) -> None:
        if ruta not in vistas:
            vistas.add(ruta)
            lineas.append(i18n.t("- Clase anterior: {}", enlace(ruta, indice)) if anterior else f"- {enlace(ruta, indice)}")

    for texto in f"{g['enlaces_grupo'] or ''}\n{g['enlaces'] or ''}".splitlines():
        if not texto.strip():
            continue
        try:
            añadir(resolver(texto, indice))
        except config.ErrorBamboo as e:
            fallos.append(str(e))
    if g["carpeta_vault"]:
        try:
            proyecto = [resolver(NOTA_PROYECTO, indice)]
        except config.ErrorBamboo:
            proyecto = []  # no existe o hay varias: no se enlaza (nunca se crea)
        del_tema = [_raiz() / g["tema_vault_path"]] if g.get("tema_vault_path") else []  # su tema de Bamboo, si ya tiene nota
        for ruta in [*_de_arriba(g, indice), *proyecto, *[r for r in del_tema if r.is_file()], *_temas(g)]:
            try:
                añadir(ruta)
            except config.ErrorBamboo:
                pass  # una nota de nombre imposible de enlazar: se omite sin ruido, no la puso Oleg
    anterior = db.clase_anterior(g)
    if anterior and (_raiz() / anterior["vault_path"]).is_file():
        try:
            añadir(_raiz() / anterior["vault_path"], anterior=True)
        except config.ErrorBamboo as e:
            fallos.append(str(e))
    return lineas, fallos


def nombres_enlazados(lineas: list[str]) -> list[str]:
    """Los nombres de las notas de esas líneas, para decir a qué está enlazada la clase."""
    return [m for linea in lineas for m in re.findall(r"\[\[(?:[^\]|]*\|)?([^\]]+)\]\]", linea)]


def componer(g: dict, indice: dict) -> str:
    """La nota del vault: la plantilla de clase rellenada, con el texto fijo en el idioma del resumen de la clase."""
    with i18n.como(g["resumen_idioma"]):
        return _componer(g, indice)


def _componer(g: dict, indice: dict) -> str:
    plantilla_vault = _raiz() / PLANTILLA_VAULT
    plantilla = (plantilla_vault if plantilla_vault.is_file() else PLANTILLA_BAMBOO[i18n.actual()]).read_text(encoding="utf-8")
    hablantes = {h["id"]: h for h in db.hablantes(g["id"])}
    turnos = [f"> **{hablantes[t['hablante_id']]['nombre']}** [{mmss(t['inicio_s'])}] "
              + _sin_enlaces(" ".join(s["texto"] for s in t["segmentos"]))
              for t in agrupar_turnos(fiables(db.segmentos(g["id"])))]
    etiquetas = dict.fromkeys(e for e in ("clase", _etiqueta(g["grupo"] or ""), _etiqueta(g["asignatura"])) if e)
    enlaces, _ = enlaces_de(g, indice)
    valores = {
        "date": (g["creada_en"] or date.today().isoformat())[:10], "title": _campo(g["titulo"] or i18n.t("Sin título")), "fecha": g["fecha"],
        "asignatura": _campo(g["asignatura"]), "grupo": _campo(g["grupo"] or ""),
        "idioma": g["idioma"], "duracion": mmss(g["duracion_s"] or 0), "modelo": _campo((g["resumen_origen"] or "").partition(":")[2] or config.OLLAMA_MODEL),
        "etiquetas": "\n".join(f"  - {e}" for e in etiquetas),
        "resumen": _sin_enlaces(g["resumen_md"] or "").strip(),
        "enlaces": "\n".join(enlaces) or i18n.t("- (ninguna)"),
        "transcripcion": "\n>\n".join(turnos) or i18n.t("> (sin transcripción)"),
    }
    # Una sola pasada: lo que traiga un valor (p. ej. "{{title}}" dicho en clase) no se vuelve a sustituir.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: valores.get(m.group(1), m.group(0)), plantilla)


def estado(g: dict) -> tuple[str, str]:
    """(código, texto) para la vista de la grabación."""
    if not g["carpeta_vault"]:
        return "sin_carpeta", "Su asignatura no tiene carpeta del vault."
    if not activo():
        return "desactivado", "No se encuentra el vault (VAULT_DIR en .env)."
    if not g["vault_path"]:
        return "pendiente", "Aún no está en el vault."
    ruta = _raiz() / g["vault_path"]
    if not ruta.is_file():
        return "falta", f"La nota ya no está en {g['vault_path']} (¿la moviste o la borraste?). Bamboo no la vuelve a crear sola."
    if huella(ruta.read_text(encoding="utf-8")) != g["vault_hash"]:
        return "editada", "La editaste en Obsidian: Bamboo ya no la cambia."
    return "ok", g["vault_path"]


def _destino_a_pisar(n: dict) -> Path:
    """La ruta de una nota (de clase o de tema) que se va a sobrescribir. Si tenía cambios que no son de Bamboo, antes se
    copian a data/copias/ para no perderlos."""
    destino = (_raiz() / n["vault_path"]).resolve()
    if not destino.is_relative_to(_raiz()) or destino.suffix != ".md":
        raise config.ErrorBamboo("Esa nota no se puede sobrescribir.")
    if not destino.parent.is_dir():
        raise config.ErrorBamboo(f"La carpeta de la nota ya no existe: {Path(n['vault_path']).parent}")
    if destino.is_file():
        actual = destino.read_text(encoding="utf-8")
        if huella(actual) != n["vault_hash"]:  # cambios de Oleg (o de un plugin): copia antes de pisarlos
            copias = config.DATA_DIR / "copias"
            copias.mkdir(parents=True, exist_ok=True)
            (copias / f"{datetime.now():%Y%m%d-%H%M%S} - {destino.name}").write_text(actual, encoding="utf-8")
    return destino


def exportar(grabacion_id: int, nueva: bool = False, sobrescribir: bool = False) -> None:
    """Escribe o actualiza la nota del vault. nueva=True crea otra aunque ya exista una (botón de la web).
    sobrescribir=True reescribe la misma nota (mismo nombre y sitio) aunque Oleg la editara o la borrara (botón con
    aviso). Si tenía cambios que no son de Bamboo, antes se copia a data/copias/ para no perderlos."""
    g = db.grabacion(grabacion_id)
    if not g["carpeta_vault"] or not activo() or not g["resumen_md"]:
        return
    indice = _indice()
    if g["enlaces_auto"] is None:  # sin temas elegidos aún (clase anterior a esto): la regla local, y se guardan
        g = {**g, "enlaces_auto": guardar_temas(g, candidatas(g), None)}
    if g["vault_path"] and sobrescribir:
        destino = _destino_a_pisar(g)
    elif g["vault_path"] and not nueva:
        codigo, _ = estado(g)
        if codigo != "ok":
            return  # editada, movida o borrada por Oleg: no se toca
        destino = _raiz() / g["vault_path"]
    else:
        with i18n.como(g["resumen_idioma"]):
            base = nombre_nota(f"{g['fecha']} - {g['titulo'] or i18n.t('Sin título')}")
        nombre, n = base, 2
        while nombre.lower() in indice:  # único en todo el vault: así [[nombre]] nunca es ambiguo
            nombre, n = f"{base} ({n})", n + 1
        destino = carpeta(g["carpeta_vault"]) / f"{nombre}.md"
        indice[nombre.lower()] = [destino]
    texto = componer(g, indice)
    destino.write_text(texto, encoding="utf-8")
    db.actualizar_grabacion(grabacion_id, vault_path=str(destino.relative_to(_raiz())), vault_hash=huella(texto),
                            enlaces_auto=g["enlaces_auto"])


# --- Notas de tema: <asignatura>/Temas/<tema>.md, con las mismas reglas que las clases -----------------------------
def carpeta_de_temas(t: dict, crear: bool = False) -> Path:
    """La carpeta «Temas» de la asignatura (dentro de la suya, sin el «Clases» del final). Con crear=True se crea si falta."""
    destino = carpeta(str(_sin_clases(t["carpeta_vault"]))) / CARPETA_DE_TEMAS
    if crear:
        destino.mkdir(exist_ok=True)
    return destino


def idioma_resumen() -> str:
    """El idioma en que se escribe lo que genera Bamboo para el vault (el del resumen, en Ajustes)."""
    idioma = db.ajustes().get("idioma_resumen")
    return idioma if idioma in i18n.IDIOMAS else "es"


def enlaces_de_tema(t: dict, indice: dict) -> list[str]:
    """Como las clases: las notas manuales (grupo y asignatura), la de cada carpeta de arriba (ASIR, la asignatura) y la
    del proyecto. Solo notas que existen; nunca se crea ninguna."""
    candidatas, vistas, lineas = [], set(), []
    for texto in f"{t['enlaces_grupo'] or ''}\n{t['enlaces'] or ''}".splitlines():
        if texto.strip():
            try:
                candidatas.append(resolver(texto, indice))
            except config.ErrorBamboo:
                pass
    try:
        proyecto = [resolver(NOTA_PROYECTO, indice)]
    except config.ErrorBamboo:
        proyecto = []
    for ruta in [*candidatas, *_de_arriba(t, indice), *proyecto]:
        if ruta not in vistas:
            vistas.add(ruta)
            try:
                lineas.append(f"- {enlace(ruta, indice)}")
            except config.ErrorBamboo:
                pass
    return lineas


def componer_tema(t: dict, indice: dict, idioma: str) -> str:
    """La nota del tema: su descripción, las clases (enlazadas si tienen nota en el vault), las notas relacionadas y el PDF."""
    with i18n.como(idioma):
        clases = sorted((db.grabacion(c["id"]) for c in db.listar(tema_id=t["id"])), key=lambda g: (g["fecha"], g["id"]))
        lista = []
        for g in clases:
            ruta = _raiz() / g["vault_path"] if g["vault_path"] else None
            try:
                lista.append(f"- {enlace(ruta, indice)}" if ruta and ruta.is_file() else
                             f"- {g['fecha']} - {g['titulo'] or i18n.t('Sin título')}")
            except config.ErrorBamboo:
                lista.append(f"- {g['fecha']} - {g['titulo'] or i18n.t('Sin título')}")
        etiquetas = dict.fromkeys(e for e in ("tema", _etiqueta(t["grupo"] or ""), _etiqueta(t["asignatura"])) if e)
        pdf = i18n.t("Último PDF: {} ({})", f"`{t['pdf_path']}`", t["pdf_fecha"]) if t["pdf_path"] \
            else i18n.t("(Todavía no se ha generado.)")
        cabecera = "\n".join([
            "---", "type: knowledge", f'created: "{(t["creado_en"] or date.today().isoformat())[:10]}"', "source: bamboo-notes",
            f'subject: "{_campo(t["asignatura"])}"', f'group: "{_campo(t["grupo"] or "")}"', "review: pending", "tags:",
            *(f"  - {e}" for e in etiquetas), "---"])
        descripcion = _sin_enlaces(t["descripcion"]) or i18n.t("(Sin descripción todavía: aparece al generar el PDF del tema.)")
        secciones = [("Clases", "\n".join(lista) or i18n.t("- (ninguna)")),
                     ("Notas relacionadas", "\n".join(enlaces_de_tema(t, indice)) or i18n.t("- (ninguna)")), ("PDF", pdf)]
        return "\n\n".join([cabecera, f"# {_sin_enlaces(t['nombre'])}", descripcion,
                             *(f"## {i18n.t(titulo)}\n\n{cuerpo}" for titulo, cuerpo in secciones)]) + "\n"


def exportar_tema(tema_id: int, sobrescribir: bool = False) -> None:
    """Escribe o actualiza la nota del tema. Mismas reglas que exportar(): se reescribe solo si sigue como la dejó Bamboo;
    sobrescribir=True la pisa aunque se editara (con copia en data/copias). Crea la carpeta «Temas» con la primera nota.
    Al crearla o sobrescribirla, las clases del tema se vuelven a escribir para enlazarla (las que Oleg editó, no)."""
    t = db.tema(tema_id)
    if not t or not t["carpeta_vault"] or not activo():
        return
    indice = _indice()
    primera = not t["vault_path"]
    if t["vault_path"] and sobrescribir:
        destino = _destino_a_pisar(t)
    elif t["vault_path"]:
        if estado(t)[0] != "ok":
            return  # editada, movida o borrada por Oleg: no se toca
        destino = _raiz() / t["vault_path"]
    else:
        base = nombre_nota(t["nombre"])
        nombre, n = base, 2
        while nombre.lower() in indice:  # único en todo el vault: así [[nombre]] nunca es ambiguo
            nombre, n = f"{base} ({n})", n + 1
        destino = carpeta_de_temas(t, crear=True) / f"{nombre}.md"
        indice[nombre.lower()] = [destino]
    texto = componer_tema(t, indice, idioma_resumen())
    destino.write_text(texto, encoding="utf-8")
    db.editar_tema(tema_id, vault_path=str(destino.relative_to(_raiz())), vault_hash=huella(texto))
    if primera or sobrescribir:
        for c in db.listar(tema_id=tema_id):
            sincronizar(c["id"])


def sincronizar_tema(tema_id: int) -> None:
    """Como exportar_tema(), pero un fallo del vault nunca estropea lo que se estaba haciendo: se avisa en la web."""
    try:
        exportar_tema(tema_id)
    except (config.ErrorBamboo, OSError) as e:
        print(f"[tema {tema_id}] vault: {e}", flush=True)


def sincronizar(grabacion_id: int) -> None:
    """Como exportar(), pero un fallo del vault nunca estropea la grabación: se avisa en la web."""
    try:
        exportar(grabacion_id)
    except (config.ErrorBamboo, OSError) as e:
        print(f"[grabación {grabacion_id}] vault: {e}", flush=True)


if __name__ == "__main__":  # vista previa: uv run python -m bamboo.vault 5   (no escribe nada)
    import sys
    db.init()
    g = db.grabacion(int(sys.argv[1]))
    print(componer(g, _indice()))
    print(json.dumps(enlaces_de(g, _indice())[1], ensure_ascii=False))

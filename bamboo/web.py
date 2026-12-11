"""La web: acceso con contraseña, subida desde el móvil, panel de clases y vista de cada grabación.

uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001      (un solo worker y sin --reload; la red está cerrada hasta que se abre desde el PC)
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import re
import uuid
from contextlib import asynccontextmanager
from collections import Counter
from datetime import date, timedelta
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from starlette.requests import ClientDisconnect

from bamboo import config, db, gemini, i18n, notes, pipeline, red, speakers, temas, vault, worker

AQUI = Path(__file__).resolve().parent
COOKIE = "bamboo_sesion"
COOKIE_TEMA = "bamboo_tema"
TEMAS = {"claro": "Tema claro", "oscuro": "Tema oscuro"}
MAX_VOCABULARIO = 500  # Whisper solo usa unas 220 palabras de pista
DURACION_SESION_S = 365 * 24 * 3600
MAX_FORM_BYTES = 10_000
MAX_NOMBRE = 60
MAX_TEMA = 80
MAX_TEXTO = config.MAX_TEXTO  # cabe de sobra en MAX_FORM_BYTES
ROLES = {"profesor": "Profesor", "alumno": "Alumno", "otro": "Otro"}
# Colores que se pueden elegir para una voz. Cada uno es una variable de style.css, con su versión clara y oscura.
COLORES = {"bambu": "Verde bambú", "turquesa": "Turquesa", "pizarra": "Azul pizarra", "anil": "Añil",
           "ciruela": "Ciruela", "frambuesa": "Frambuesa", "terracota": "Terracota", "ocre": "Ocre",
           "gris": "Gris cálido"}
ESTADOS = {"en_cola": "En cola", "convirtiendo": "Convirtiendo", "transcribiendo": "Transcribiendo",
           "separando_voces": "Separando voces", "resumiendo": "Resumiendo", "listo": "Listo", "error": "Error"}
# Con la grabación en marcha, el hilo de la cola está escribiendo sus datos y su nota: no se edita.
EDITABLE = ("listo", "error")

# El resumen lo escribe un modelo: sin HTML crudo (y markdown-it ya descarta enlaces 'javascript:') y sin
# imágenes, que harían que el navegador pidiera cosas a internet.
_markdown = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")


def fecha_corta(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {i18n.mes(d.month, corto=True)} {d.year}"


def duracion(segundos: float) -> str:
    return f"{round(segundos)} s" if segundos < 60 else f"{round(segundos / 60)} min"


plantillas = Jinja2Templates(directory=AQUI / "templates")
# ?v=... en el CSS y el JavaScript: cambia con cada versión de esos archivos, así el navegador no usa los de la caché.
VERSION = str(int(max(f.stat().st_mtime for f in (AQUI / "static").iterdir())))
plantillas.env.filters.update(fecha=fecha_corta, duracion=duracion, mmss=speakers.mmss)
JS_CLAVES = i18n.claves_js(AQUI / "static")  # los textos que el JavaScript pide con t("...")


def clases(n: int) -> str:
    return i18n.t("{} clase", n) if n == 1 else i18n.t("{} clases", n)


def _idiomas() -> list[tuple[str, str]]:
    """Los idiomas de la transcripción con su nombre en el idioma de la interfaz."""
    return [(codigo, i18n.t(nombre)) for codigo, nombre in config.IDIOMAS.items()]


plantillas.env.globals.update(_=i18n.t, _h=i18n.html, IDIOMA=i18n.actual, clases=clases, inicial_dia=i18n.inicial_dia,
                              textos_js=lambda: i18n.textos_js(JS_CLAVES))
plantillas.env.globals.update(ESTADOS=ESTADOS, ROLES=ROLES, COLORES=COLORES, MAX_NOMBRE=MAX_NOMBRE,
                              MAX_TEXTO=MAX_TEXTO, VERDES=config.VERDES, TEMAS=TEMAS, COOKIE_TEMA=COOKIE_TEMA,
                              MAX_VOCABULARIO=MAX_VOCABULARIO, VERSION=VERSION)
_freno_login = asyncio.Lock()


def _firma() -> str:
    """Valor de la cookie: solo se puede calcular con BAMBOO_SECRET. Cambiarlo cierra todas las sesiones."""
    secreto = config.obligatorio("BAMBOO_SECRET").encode()
    return hmac.new(secreto, b"bamboo-sesion-v1", hashlib.sha256).hexdigest()


def _iguales(a: str, b: str) -> bool:
    """Comparación en tiempo constante: lo que tarda no da pistas de cuánto se ha acertado."""
    return hmac.compare_digest(a.encode(), b.encode())


@asynccontextmanager
async def vida(app: FastAPI):
    config.obligatorio("BAMBOO_PASSWORD")
    config.obligatorio("BAMBOO_SECRET")
    db.init()
    worker.arrancar()
    yield
    # Al salir no hay que parar nada a mano: el kernel mata al proceso de transcripción (transcribe.py).


app = FastAPI(lifespan=vida, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=AQUI / "static"), name="static")


@app.middleware("http")
async def exigir_sesion(request: Request, siguiente):
    """Todo pide sesión salvo lo de esta lista: una ruta nueva nace protegida."""
    ruta = request.url.path
    publica = ruta in ("/login", "/healthz", "/manifest.webmanifest") or ruta.startswith("/static/")
    if not ruta.startswith("/static/"):
        i18n.fijar(db.ajustes().get("idioma"))  # el idioma de la interfaz es un ajuste global
    if not publica and not _iguales(request.cookies.get(COOKIE, ""), _firma()):
        if ruta.startswith("/api/"):
            return JSONResponse({"error": i18n.t("Sesión caducada. Vuelve a entrar.")}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    return await siguiente(request)


@app.middleware("http")
async def cerrar_la_red(request: Request, siguiente):
    """El primero de todos (el último en declararse es el más externo): con el acceso desde la red cerrado, lo que no
    viene del propio PC recibe un 403 mínimo, sin sesión, sin login y sin que se sepa qué hay detrás."""
    if not red.abierta() and not _es_este_pc(request):
        en_espanol = request.headers.get("accept-language", "").lower().startswith("es")
        return PlainTextResponse("Acceso desde la red cerrado" if en_espanol else "Network access is closed",
                                 status_code=403)
    return await siguiente(request)


async def _leer_form(request: Request) -> dict[str, str]:
    cuerpo = b""
    async for trozo in request.stream():
        cuerpo += trozo
        if len(cuerpo) > MAX_FORM_BYTES:  # /login es público: nadie debe poder llenar la memoria
            raise HTTPException(413)
    # Una clave repetida (casillas con el mismo nombre, como las notas a enlazar) llega con sus valores por líneas.
    return {k: "\n".join(v) for k, v in parse_qs(cuerpo.decode(errors="replace"), keep_blank_values=True).items()}


@app.exception_handler(config.ErrorBamboo)
def error_bamboo(request: Request, e: config.ErrorBamboo):
    return PlainTextResponse(i18n.t(str(e)), status_code=400)


@app.exception_handler(HTTPException)
def error_http(request: Request, e: HTTPException):
    return JSONResponse({"detail": i18n.t(str(e.detail))}, status_code=e.status_code)


def _pagina(request: Request, plantilla: str, seccion: str, **datos):
    """Una página con sesión: además de sus datos lleva lo que pinta la barra lateral."""
    return plantillas.TemplateResponse(request, plantilla, {
        "con_sesion": True, "seccion": seccion, "asignaturas": db.asignaturas(), "es_pc": _es_este_pc(request),
        "red": _estado_red(request), **datos})


@app.get("/manifest.webmanifest")
def manifiesto():
    """Para instalarla como app con su propia ventana (GNOME Web: «Instalar como aplicación web»). Es pública: el navegador la pide sin cookies."""
    return JSONResponse({
        "name": "Bamboo Notes", "short_name": "Bamboo", "start_url": "/inicio", "scope": "/", "display": "standalone",
        "background_color": "#F6F8F3", "theme_color": "#F6F8F3",
        "icons": [{"src": f"/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"} for n in (192, 512)],
    }, media_type="application/manifest+json")


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


@app.get("/")
def raiz():
    return RedirectResponse("/inicio", status_code=303)


def actividad(fechas: list[str], ano: int) -> dict:
    """Calendario de actividad del año, como el de GitHub: una columna por semana (lunes a domingo) y cada día
    con 5 niveles de verde según sus clases (por la fecha de la clase; 4 o más, el máximo).
    No se puede ir antes del año de la primera clase ni pasar del actual; los días antes de la primera clase
    (el programa aún no existía) y los que no han llegado salen apagados."""
    hoy = date.today()
    primero = min([date.fromisoformat(f) for f in fechas] + [hoy])
    ano = max(primero.year, min(ano, hoy.year))
    bloque, ultimo = date(ano, 1, 1), date(ano, 12, 31)
    inicio, fin = max(bloque, primero.replace(day=1)), min(ultimo, hoy)
    por_dia = Counter(fechas)
    dia = bloque - timedelta(days=bloque.weekday())
    semanas, etiquetas = [], []
    while dia <= ultimo:
        semana, etiqueta = [], ""
        for _ in range(7):
            if dia.day == 1 and dia.year == ano:
                etiqueta = i18n.mes(dia.month, corto=True)
            dentro = inicio <= dia <= fin
            n = por_dia.get(dia.isoformat(), 0) if dentro else 0
            semana.append({"fecha": dia.isoformat(), "n": n, "nivel": min(n, 4), "dentro": dentro,
                           "del_ano": dia.year == ano})
            dia += timedelta(days=1)
        semanas.append(semana)
        etiquetas.append(etiqueta)
    return {"ano": ano, "semanas": semanas, "etiquetas": etiquetas, "total": sum(d["n"] for s in semanas for d in s),
            "anterior": ano - 1 if ano > primero.year else None, "siguiente": ano + 1 if ano < hoy.year else None}


@app.get("/inicio")
def inicio(request: Request, ano: str = ""):
    """La portada: cifras, actividad, últimas clases y accesos."""
    clases = db.listar()
    minutos = round(sum(g["duracion_s"] or 0 for g in clases) / 60)
    cifras = [("asignaturas", len(db.asignaturas()), "asignaturas", "/asignaturas"),
              ("clases", len(clases), "clases", "/panel"),
              ("tiempo", f"{minutos // 60} h {minutos % 60} min" if minutos >= 60 else f"{minutos} min", "de audio", "/panel"),
              ("cola", sum(g["estado"] not in EDITABLE for g in clases), "procesándose", "/subir")]
    return _pagina(request, "inicio.html", "inicio", cifras=cifras, ultimas=clases[:4],
                   actividad=actividad([g["fecha"] for g in clases],
                                       int(ano) if ano.isdecimal() and len(ano) == 4 else date.today().year))


@app.get("/login")
def login(request: Request):
    return plantillas.TemplateResponse(request, "login.html")


@app.post("/login")
async def entrar(request: Request):
    form = await _leer_form(request)
    # El cerrojo deja probar como mucho una contraseña errónea por segundo, aunque lleguen mil a la vez.
    async with _freno_login:
        if not _iguales(form.get("password", ""), config.obligatorio("BAMBOO_PASSWORD")):
            await asyncio.sleep(1)
            return plantillas.TemplateResponse(request, "login.html", {"error": i18n.t("Contraseña incorrecta.")},
                                               status_code=401)
    respuesta = RedirectResponse("/inicio", status_code=303)
    respuesta.set_cookie(COOKIE, _firma(), max_age=DURACION_SESION_S, httponly=True, samesite="lax")
    return respuesta


@app.post("/logout")
def salir():
    respuesta = RedirectResponse("/login", status_code=303)
    respuesta.delete_cookie(COOKIE)
    return respuesta


def _volver(ruta: str) -> str:
    """Solo rutas de esta web: '//otra.web' o 'http://...' llevarían fuera."""
    return ruta if ruta.startswith("/") and not ruta.startswith("//") and "\\" not in ruta else "/panel"


@app.post("/tema")
def elegir_tema(form: dict = Depends(_leer_form)):
    """Claro u oscuro quedan fijados en este navegador (cookie). Hasta elegir uno, se sigue al sistema."""
    respuesta = RedirectResponse(_volver(form.get("volver", "")), status_code=303)
    if form.get("tema") in ("claro", "oscuro"):
        respuesta.set_cookie(COOKIE_TEMA, form["tema"], max_age=DURACION_SESION_S, httponly=True, samesite="lax")
    else:
        respuesta.delete_cookie(COOKIE_TEMA)
    return respuesta


@app.get("/subir")
def subir(request: Request):
    return _pagina(request, "subir.html", "subir", idiomas=_idiomas(), hoy=date.today().isoformat(),
                   max_bytes=config.MAX_SUBIDA_BYTES,
                   idiomas_asignatura={a["nombre"]: a["idioma"] for a in db.asignaturas()})


def _fecha_o_vacio(texto: str) -> str:
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return ""


def _id_o_none(texto: str) -> int | None:
    return int(texto) if texto.isdecimal() and len(texto) < 10 else None


def _id(texto: str, mensaje: str) -> int:
    n = _id_o_none(texto)
    if n is None:
        raise config.ErrorBamboo(mensaje)
    return n


@app.get("/panel")
def panel(request: Request, asignatura: str = "", grupo: str = ""):
    """Las clases: todas, las de una asignatura o las de un grupo."""
    elegida, grupo_id = _id_o_none(asignatura), _id_o_none(grupo)
    return _pagina(request, "panel.html", "asignaturas" if elegida or grupo_id else "panel",
                   meses=_por_meses(db.listar(elegida, grupo_id=grupo_id)), elegida=elegida,
                   materia=db.asignatura_por_id(elegida) if elegida else None,
                   temas=db.temas(elegida) if elegida else [],
                   grupo_elegido=db.grupo(grupo_id) if grupo_id else None)


def _por_meses(clases: list[dict]) -> list:
    return [(f"{i18n.mes(int(mes[5:])).capitalize()} {mes[:4]}", list(del_mes))
            for mes, del_mes in groupby(clases, key=lambda g: g["fecha"][:7])]


@app.get("/buscar")
def buscar(request: Request, q: str = "", asignatura: str = "", desde: str = "", hasta: str = ""):
    """Busca en el título, el resumen y la transcripción, con filtros de asignatura y fechas."""
    q, elegida = " ".join(q.split())[:100], _id_o_none(asignatura)
    desde, hasta = _fecha_o_vacio(desde), _fecha_o_vacio(hasta)
    buscado = bool(q or elegida or desde or hasta)
    return _pagina(request, "buscar.html", "buscar", q=q, elegida=elegida, desde=desde, hasta=hasta, buscado=buscado,
                   meses=_por_meses(db.listar(elegida, desde, hasta, texto=q)) if buscado else [])


@app.get("/asignaturas")
def ver_asignaturas(request: Request):
    """Todas las asignaturas, por grupos, con su engranaje de ajustes."""
    return _pagina(request, "asignaturas.html", "asignaturas", grupos=db.grupos())


@app.post("/asignaturas")
def crear_asignatura(form: dict = Depends(_leer_form)):
    """Asignatura nueva sin subir audio; se va directo a sus ajustes (carpeta, grupo...)."""
    nombre = " ".join(form.get("nombre", "").split())[:80]
    if not nombre:
        raise config.ErrorBamboo("Escribe el nombre de la asignatura.")
    if any(a["nombre"] == nombre for a in db.asignaturas()):
        raise config.ErrorBamboo("Ya hay una asignatura con ese nombre.")
    return RedirectResponse(f"/asignatura/{db.asignatura(nombre)['id']}", status_code=303)


# --- Ajustes generales: corregir y resumir con Google Gemini ---------------------------------------------
SOLO_PC = ("Las claves solo se escriben desde el propio PC: abre http://localhost:8001/ajustes en él. Desde otro "
           "aparato viajarían sin cifrar por la red.")


def _es_este_pc(request: Request) -> bool:
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except (AttributeError, ValueError):
        return False


def _estado_red(request: Request) -> dict:
    """Lo que dice la barra y Ajustes. La dirección para el móvil solo se enseña en el PC y con el acceso abierto."""
    abierta = red.abierta()
    ip = red.direccion() if abierta and _es_este_pc(request) else None
    puerto = (request.scope.get("server") or (None, 8001))[1]
    return {"abierta": abierta, "direccion": f"http://{ip}:{puerto}" if ip else None}


@app.get("/api/red")
def estado_red(request: Request):
    return _estado_red(request)


@app.post("/api/latido")
def latido(request: Request):
    """Las páginas abiertas en el PC avisan cada 30 s de que siguen ahí; las de otros aparatos no cuentan."""
    if _es_este_pc(request):
        red.latido()
    return _estado_red(request)


@app.post("/red")
def cambiar_red(request: Request, form: dict = Depends(_leer_form)):
    """Abre o cierra el acceso desde la red. Solo se puede desde el propio PC: el móvil no se abre la puerta a sí mismo."""
    if not _es_este_pc(request):
        raise HTTPException(403, "Solo se puede cambiar desde el propio PC.")
    if form.get("estado") not in ("abrir", "cerrar"):
        raise config.ErrorBamboo("Estado no válido.")
    red.abrir() if form["estado"] == "abrir" else red.cerrar()
    return RedirectResponse(_volver(form.get("volver", "")), status_code=303)


@app.post("/ajustes/descargas")
def guardar_descargas(request: Request, form: dict = Depends(_leer_form)):
    """La carpeta donde se guardan los PDF de los temas. Es una ruta del PC: solo se cambia desde él. Vacía = la de descargas."""
    if not _es_este_pc(request):
        raise HTTPException(403, "Solo se puede cambiar desde el propio PC.")
    try:
        texto = form.get("carpeta", "").strip()
        db.guardar_ajustes({"carpeta_descargas": str(temas.validar_carpeta(texto)) if texto else ""})
    except config.ErrorBamboo as e:
        return _pagina_ajustes(request, error=str(e), codigo=400)
    return RedirectResponse("/ajustes?guardado=1", status_code=303)


@app.post("/ajustes/idioma")
def guardar_idioma(form: dict = Depends(_leer_form)):
    """El idioma de la interfaz. Vale para todos los aparatos, así que se puede cambiar desde cualquiera."""
    if form.get("idioma") not in i18n.IDIOMAS:
        raise config.ErrorBamboo("Idioma no válido.")
    db.guardar_ajustes({"idioma": form["idioma"]})
    return RedirectResponse("/ajustes?guardado=1", status_code=303)


@app.post("/ajustes/idioma-resumen")
def guardar_idioma_resumen(form: dict = Depends(_leer_form)):
    """El idioma en que se escriben los resúmenes nuevos o regenerados. Los que ya existen no cambian."""
    if form.get("idioma_resumen") not in i18n.IDIOMAS:
        raise config.ErrorBamboo("Idioma no válido.")
    db.guardar_ajustes({"idioma_resumen": form["idioma_resumen"]})
    return RedirectResponse("/ajustes?guardado=1", status_code=303)


def _pagina_ajustes(request: Request, mensaje: str = "", error: str = "", codigo: int = 200):
    """A la plantilla solo le llega si cada clave está guardada: la clave nunca vuelve al navegador."""
    a = db.ajustes()
    respuesta = _pagina(
        request, "ajustes.html", "ajustes", mensaje=mensaje, error=error, local=_es_este_pc(request),
        idioma=i18n.actual(), idiomas_interfaz=list(i18n.IDIOMAS.items()),
        idioma_resumen=a.get("idioma_resumen") if a.get("idioma_resumen") in i18n.IDIOMAS else "es",
        descargas=a.get("carpeta_descargas", ""), descargas_defecto=str(temas.carpeta_por_defecto()),
        activo=bool(a.get("gemini_activo")), modelo=a.get("gemini_modelo", ""),
        modelos=[(m, m) for m in json.loads(a.get("gemini_modelos", "[]"))],
        claves=[{"n": c[-1], "nombre": i18n.t(nombre), "guardada": c in a} for c, nombre in gemini.CLAVES.items()])
    respuesta.status_code = codigo
    return respuesta


@app.get("/ajustes")
def ajustes(request: Request, guardado: str = ""):
    return _pagina_ajustes(request, mensaje=i18n.t("Guardado.") if guardado else "")


def _probar_clave(cual: str) -> str:
    """Pide la lista de modelos con esa clave, la guarda para el menú y devuelve el mensaje. Fallo si no vale."""
    a = db.ajustes()
    nombres = gemini.modelos(a[cual])
    elegido = a.get("gemini_modelo")
    db.guardar_ajustes({"gemini_modelos": json.dumps(nombres),
                        "gemini_modelo": elegido if elegido in nombres else gemini.modelo_por_defecto(nombres)})
    return i18n.t("Clave {} válida (esto no asegura que le quede cupo).", i18n.t(gemini.CLAVES[cual]))


def _cual(form: dict) -> str:
    cual = f"gemini_clave_{form.get('cual', '')}"
    if cual not in gemini.CLAVES:
        raise config.ErrorBamboo("Esa clave no existe.")
    return cual


@app.post("/ajustes/gemini")
def guardar_gemini(request: Request, form: dict = Depends(_leer_form)):
    nuevas = {c: form.get(f"clave{c[-1]}", "").strip() for c in gemini.CLAVES}
    nuevas = {c: v for c, v in nuevas.items() if v}  # un campo vacío deja la que hubiera
    if nuevas and not _es_este_pc(request):
        return _pagina_ajustes(request, error=i18n.t(SOLO_PC), codigo=403)
    # Solo caracteres que caben en una cabecera; el formato de las claves cambia, no se comprueba.
    if any(not re.fullmatch(r"[!-~]{1,500}", v) for v in nuevas.values()):
        return _pagina_ajustes(request, error=i18n.t("La clave tiene espacios o caracteres raros: cópiala otra vez."),
                               codigo=400)
    cambios = {"gemini_activo": "1" if form.get("usar") == "si" else "", **nuevas}
    if form.get("modelo") in json.loads(db.ajustes().get("gemini_modelos", "[]")):
        cambios["gemini_modelo"] = form["modelo"]
    db.guardar_ajustes(cambios)
    if not nuevas:
        return RedirectResponse("/ajustes?guardado=1", status_code=303)
    mensajes, fallos = [], []
    for cual in nuevas:  # una clave recién escrita se prueba sola, y así aparece el menú de modelos
        try:
            mensajes.append(_probar_clave(cual))
        except gemini.Fallo as e:
            fallos.append(i18n.t("Clave {} guardada, pero no se ha podido comprobar: {}.", i18n.t(gemini.CLAVES[cual]),
                                 i18n.t(str(e))))
    return _pagina_ajustes(request, mensaje=" ".join([i18n.t("Guardado."), *mensajes]), error=" ".join(fallos))


@app.post("/ajustes/gemini/probar")
def probar_gemini(request: Request, form: dict = Depends(_leer_form)):
    cual = _cual(form)
    if cual not in db.ajustes():
        raise config.ErrorBamboo("No hay ninguna clave guardada ahí.")
    try:
        return _pagina_ajustes(request, mensaje=_probar_clave(cual))
    except gemini.Fallo as e:
        return _pagina_ajustes(request, error=i18n.t("La clave {} no ha funcionado: {}.", i18n.t(gemini.CLAVES[cual]),
                                                      i18n.t(str(e))))


@app.post("/ajustes/gemini/quitar")
def quitar_gemini(form: dict = Depends(_leer_form)):
    db.guardar_ajustes({_cual(form): ""})
    return RedirectResponse("/ajustes?guardado=1", status_code=303)


def _grabacion(id_: int) -> dict:
    g = db.grabacion(id_)
    if not g:
        raise HTTPException(404, "No existe esa grabación.")
    return g


@app.get("/grabacion/{id_}")
def ver_grabacion(request: Request, id_: int):
    g = _grabacion(id_)
    segmentos = db.segmentos(id_)
    tiempos = speakers.tiempo_por_hablante(segmentos)
    voces = {}
    for h in db.hablantes(id_):
        voces[h["id"]] = {
            **h, "tiempo": tiempos.get(h["id"], 0.0),
            "frases": sum(s["hablante_id"] == h["id"] for s in segmentos),
            "tono": speakers.tono(h),
            "muestra": [[s["inicio_s"], s["fin_s"]] for s in speakers.fragmentos_muestra(segmentos, h["id"])]}
    roles = {i: h["rol"] for i, h in voces.items()}
    speakers.anotar(segmentos, voces)
    turnos = speakers.agrupar_turnos(segmentos)
    profesores = [h for h in voces.values() if h["rol"] == "profesor"]
    # El aviso propone unir con el profesor que más habla; sin profesor no hay con quién.
    profesor = max(profesores, key=lambda h: h["tiempo"], default=None)
    fiables = [t for t in turnos if not t["dudosa"]]  # el ruido no hace a nadie sospechoso de ser el profesor
    descartadas = {i for i, h in voces.items() if h["aviso_descartado"]}
    avisos = [voces[i] for i in speakers.sugerir_union(fiables, roles, descartadas)] if profesor else []
    en_marcha = g["estado"] not in EDITABLE
    return _pagina(request, "grabacion.html", "panel", g=g, voces=voces,
                   turnos=speakers.marcar_plegado(turnos, roles), profesor=profesor, avisos=avisos,
                   ruido=_ruido(segmentos, voces) if g["estado"] == "listo" else None,
                   resumen=_markdown.render(g["resumen_md"]) if g["resumen_md"] else "",
                   idioma=i18n.t(config.IDIOMAS.get(g["idioma"], g["idioma"])), en_marcha=en_marcha,
                   posicion=worker.posicion(id_), vault=_estado_vault(g),
                   gemini_activo="gemini_activo" in db.ajustes(),
                   opciones_tema=[("", i18n.t("Sin tema")), *((str(t["id"]), t["nombre"]) for t in db.temas(g["asignatura_id"]))],
                   corregidas=sum(bool(s["marca"]) for s in segmentos))


def _ruido(segmentos: list[dict], voces: dict) -> dict | None:
    """Lo que haría ahora "Quitar ruido". None si no cambiaría nada (el botón no sale)."""
    filas = [{**s, "hablante": voces[s["hablante_id"]]["etiqueta"]} for s in segmentos]
    limpios = speakers.limpiar_transcripcion(filas)
    ya_dudosas = {s["id"] for s in segmentos if s["dudosa"]}
    quitar = len(filas) - len(limpios)
    marcar = sum(s["dudosa"] and s["id"] not in ya_dudosas for s in limpios)
    return {"quitar": quitar, "marcar": marcar} if quitar or marcar else None


def _estado_vault(g: dict) -> dict:
    codigo, texto = vault.estado(g)
    lineas, fallos = vault.enlaces_de(g, vault._indice()) if codigo in ("ok", "pendiente") else ([], [])
    abrir = ""
    if codigo == "ok":  # abre la nota en Obsidian (en el PC)
        abrir = "obsidian://open?" + urlencode({"vault": config.VAULT_DIR.name, "file": g["vault_path"]},
                                               quote_via=quote)
    return {"codigo": codigo, "texto": i18n.t(texto), "fallos": [i18n.t(f) for f in fallos], "abrir": abrir,
            "enlazadas": vault.nombres_enlazados(lineas)}


@app.get("/api/grabacion/{id_}/estado")
def api_estado(id_: int):
    g = _grabacion(id_)
    return {"estado": g["estado"], "error": i18n.t(g["error"]) if g["error"] else g["error"],
            "posicion": worker.posicion(id_)}


@app.get("/audio/{id_}")
def audio(id_: int):
    """El audio original. FileResponse entiende la cabecera Range: así se puede saltar sin bajarlo entero."""
    g = _grabacion(id_)
    ruta = config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}"  # nombre propio, sacado de la base de datos
    if not ruta.is_file():
        raise HTTPException(404, "Falta el archivo de audio.")
    # Fedora llama 'audio/mp4' al .m4a, pero no todos los sistemas: se fija para no depender de ello.
    return FileResponse(ruta, media_type="audio/mp4" if g["ext"] == "m4a" else None,
                        headers={"X-Content-Type-Options": "nosniff"})


def _editable(grabacion_id: int) -> dict:
    g = _grabacion(grabacion_id)
    if g["estado"] not in EDITABLE:
        raise HTTPException(409, "La grabación se está procesando. Espera a que termine.")
    return g


def _hablante(id_: int) -> dict:
    h = db.hablante(id_)
    if not h:
        raise HTTPException(404, "Ese hablante ya no existe. Recarga la página.")
    return h


def _tras_editar(g: dict, destino: str) -> RedirectResponse:
    """La nota .md se rehace con los cambios, y se vuelve a la página (POST → redirección → GET)."""
    if g["estado"] == "listo" or g["nota_path"]:
        notes.escribir(g["id"])
    return RedirectResponse(f"/grabacion/{g['id']}{destino}", status_code=303)


def _numero(texto: str) -> int:
    if not (texto.isdecimal() and len(texto) < 10):
        raise config.ErrorBamboo("Falta elegir el hablante.")
    return int(texto)


def _fallo(codigo: int, mensaje: str) -> JSONResponse:
    return JSONResponse({"error": i18n.t(mensaje)}, status_code=codigo)


@app.post("/api/subir")
async def api_subir(request: Request, ext: str = "", asignatura: str = "", nueva_asignatura: str = "",
                    fecha: str = "", titulo: str = "", personas: str = "", idioma: str = ""):
    """El cuerpo de la petición son los bytes del audio, sin más; los datos van en la URL.

    Así se escribe a disco según llega y se puede cortar en cuanto pasa del límite.
    """
    ext = ext.lower()
    if ext not in config.EXTENSIONES_AUDIO:  # antes de usarla en una ruta
        return _fallo(400, "Formato no admitido. Sube un archivo de audio.")
    materia = (asignatura or nueva_asignatura).strip()[:80]
    if not materia:
        return _fallo(400, "Elige una asignatura o escribe el nombre de la nueva.")
    try:
        n_personas = int(personas) if personas else None
    except ValueError:
        return _fallo(400, "El número de personas tiene que ser un número.")
    demasiado = _fallo(413, f"El archivo pasa de {config.MAX_SUBIDA_BYTES // 1024 // 1024} MB.")
    declarado = request.headers.get("content-length", "")
    if declarado.isdigit() and int(declarado) > config.MAX_SUBIDA_BYTES:
        return demasiado  # ni se lee

    # Nombre propio (nunca el del móvil). El prefijo permite reconocer restos de subidas cortadas.
    temporal = config.TMP_DIR / f"subida-{uuid.uuid4().hex}.{ext}"
    try:
        recibido = 0
        with open(temporal, "wb") as destino:
            async for trozo in request.stream():
                recibido += len(trozo)
                if recibido > config.MAX_SUBIDA_BYTES:  # Content-Length puede faltar o mentir
                    return demasiado
                destino.write(trozo)
        if not recibido:
            return _fallo(400, "El archivo está vacío.")
        # ffprobe y la base de datos bloquean: en otro hilo, para que la web siga respondiendo
        grabacion_id = await run_in_threadpool(
            pipeline.crear_grabacion, temporal, materia, fecha or date.today().isoformat(),
            titulo[:200], n_personas, True, idioma or None)
    except config.ErrorBamboo as e:
        return _fallo(400, str(e))
    except ClientDisconnect:
        return _fallo(400, "Subida interrumpida.")
    finally:
        temporal.unlink(missing_ok=True)  # si se aceptó, ya se ha movido a data/audio/
    turno = worker.posicion(grabacion_id)  # antes de encolar: después el hilo ya puede haberla cogido
    worker.encolar(grabacion_id)
    return {"id": grabacion_id, "posicion": turno}


@app.get("/api/recientes")
def api_recientes():
    return [{**g, "idioma": i18n.t(config.IDIOMAS.get(g["idioma"], g["idioma"])), "posicion": worker.posicion(g["id"]),
             "error": i18n.t(g["error"]) if g["error"] else g["error"]}
            for g in db.recientes(5)]


# Las rutas de edición son 'def' (FastAPI las lleva a otro hilo) y reciben el formulario ya leído.
@app.post("/grabacion/{id_}/hablantes")
def guardar_hablantes(id_: int, form: dict = Depends(_leer_form)):
    """Todas las voces de una vez: nombre, rol y el color pulsado en un puntito. Lo que no llega, no cambia."""
    g = _editable(id_)
    cambios = []
    for h in db.hablantes(id_):
        i = h["id"]
        nombre = " ".join(form.get(f"nombre_{i}", h["nombre"]).split())[:MAX_NOMBRE]
        rol = form.get(f"rol_{i}", h["rol"])
        color = form.get(f"color_{i}", "")
        if not nombre:
            raise config.ErrorBamboo("El nombre no puede estar vacío.")
        if rol not in ROLES:
            raise config.ErrorBamboo("Rol no válido.")
        if color and color not in COLORES:
            raise config.ErrorBamboo("Color no válido.")
        cambios.append((i, nombre, rol, color or h["color_elegido"]))
    for cambio in cambios:  # todo comprobado antes: un dato malo no deja la mitad guardada
        db.editar_hablante(*cambio)
    return _tras_editar(g, "#hablantes")


@app.post("/hablante/{id_}/unir")
def unir_hablante(id_: int, form: dict = Depends(_leer_form)):
    h = _hablante(id_)
    g = _editable(h["grabacion_id"])
    db.unir_hablantes(h, _numero(form.get("destino_id", "")))
    return _tras_editar(g, "#hablantes")


def _segmento(id_: int) -> dict:
    seg = db.segmento(id_)
    if not seg:
        raise HTTPException(404, "Ese fragmento no existe.")
    return seg


@app.post("/segmento/{id_}")
def editar_segmento(id_: int, form: dict = Depends(_leer_form)):
    """El lápiz: corrige lo que Whisper entendió mal y, si hace falta, quién dice esa frase (solo esa)."""
    seg = _segmento(id_)
    g = _editable(seg["grabacion_id"])
    texto = " ".join(form.get("texto", "").split())
    if not texto:
        raise config.ErrorBamboo("El texto no puede quedar vacío.")
    if len(texto) > MAX_TEXTO:  # se rechaza, no se recorta: perder texto en silencio sería peor
        raise config.ErrorBamboo(f"El texto pasa de {MAX_TEXTO} caracteres.")
    if "hablante_id" in form:  # primero: si el hablante no vale, no se guarda nada
        db.cambiar_hablante_segmento(seg, _numero(form["hablante_id"]))
    db.editar_texto(id_, texto)
    return _tras_editar(g, f"#s{id_}")


@app.post("/segmento/{id_}/original")
def volver_al_original(id_: int):
    """Deshace los cambios de texto y de voz de una frase, sean de Gemini o a mano."""
    seg = _segmento(id_)
    g = _editable(seg["grabacion_id"])
    if not db.volver_al_original(id_):
        raise config.ErrorBamboo("Esa frase está como la oyó Whisper.")
    return _tras_editar(g, f"#s{id_}")


@app.post("/segmento/{id_}/borrar")
def borrar_segmento(id_: int):
    """La papelera del lápiz. Se vuelve a la frase de al lado, para no perder el sitio."""
    seg = _segmento(id_)
    g = _editable(seg["grabacion_id"])
    orden = [s["id"] for s in db.segmentos(g["id"])]
    i = orden.index(id_)
    db.borrar_segmento(seg)  # no deja borrar la única: siempre queda una vecina
    return _tras_editar(g, f"#s{orden[i + 1] if i + 1 < len(orden) else orden[i - 1]}")


@app.post("/hablante/{id_}/descartar-aviso")
def descartar_aviso(id_: int):
    """"No es el profesor". La nota no cambia: no hay nada que rehacer."""
    h = _hablante(id_)
    g = _editable(h["grabacion_id"])
    db.descartar_aviso(id_)
    return RedirectResponse(f"/grabacion/{g['id']}#hablantes", status_code=303)


@app.post("/hablante/{id_}/borrar")
def borrar_hablante(id_: int):
    h = _hablante(id_)
    g = _editable(h["grabacion_id"])
    db.borrar_hablante(h)
    return _tras_editar(g, "#hablantes")


# --- Acciones sobre una grabación (Fase 4) ---------------------------------------------------------
@app.post("/grabacion/{id_}/reintentar")
def reintentar(id_: int):
    """Desde 'error'. Si ya estaba transcrita, solo se rehace el resumen."""
    return _reencolar(id_, ("error",), "Solo se reintenta una grabación con error.")


@app.post("/grabacion/{id_}/regenerar")
def regenerar(id_: int):
    """Desde 'listo': rehace el resumen (y el título, si no se puso a mano) con las voces y frases ya corregidas."""
    return _reencolar(id_, ("listo",), "Solo se regenera el resumen de una grabación terminada.")


@app.post("/grabacion/{id_}/limpiar")
def limpiar(id_: int):
    """El filtro de alucinaciones para lo ya procesado; después se rehacen el resumen y la nota."""
    return _reencolar(id_, ("listo",), "Solo se quita el ruido de una grabación terminada.", antes=db.quitar_ruido)


@app.post("/grabacion/{id_}/retranscribir")
def retranscribir(id_: int):
    """Desde el audio otra vez, con el transcriptor de ahora. Se pierde lo hecho a mano sobre la transcripción."""
    g = _grabacion(id_)
    if not (config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}").is_file():  # antes de borrar nada
        raise config.ErrorBamboo("Falta el archivo de audio: no se puede volver a transcribir.")
    return _reencolar(id_, EDITABLE, "La grabación ya se está procesando.", antes=db.borrar_transcripcion)


def _reencolar(id_: int, desde: tuple[str, ...], mensaje: str, antes=None) -> RedirectResponse:
    """'antes(con, id)' cambia los datos en la misma transacción: si falla, tampoco cambia el estado."""
    _grabacion(id_)
    with db.conectar() as con:  # comprobar y cambiar en una sola orden: dos clics no la encolan dos veces
        huecos = ", ".join("?" * len(desde))
        cambiadas = con.execute(f"UPDATE grabaciones SET estado = 'en_cola', error = NULL "
                                f"WHERE id = ? AND estado IN ({huecos})", (id_, *desde)).rowcount
        if cambiadas and antes:
            antes(con, id_)
    if not cambiadas:
        raise HTTPException(409, mensaje)
    worker.encolar(id_)
    return RedirectResponse(f"/grabacion/{id_}", status_code=303)


@app.post("/grabacion/{id_}/titulo")
def cambiar_titulo(id_: int, form: dict = Depends(_leer_form)):
    g = _editable(id_)
    titulo = " ".join(form.get("titulo", "").split())[:200]
    if not titulo:
        raise config.ErrorBamboo("El título no puede quedar vacío.")
    db.actualizar_grabacion(id_, titulo=titulo, titulo_auto=0)  # ya no lo cambia el resumen
    return _tras_editar(g, "")


@app.get("/grabacion/{id_}/nota.md")
def descargar_nota(id_: int):
    g = _grabacion(id_)
    ruta = config.DATA_DIR / g["nota_path"] if g["nota_path"] else None  # ruta de la base de datos, no del usuario
    if not ruta or not ruta.is_file():
        raise HTTPException(404, "Esta grabación aún no tiene nota.")
    return FileResponse(ruta, media_type="text/markdown; charset=utf-8", filename=ruta.name)


@app.post("/grabacion/{id_}/borrar")
def borrar_grabacion(id_: int):
    """Borra la grabación, su audio y su nota de data/. La nota del vault se queda: otras notas pueden enlazarla."""
    g = _editable(id_)
    _borrar(g)
    if g["tema_id"]:
        vault.sincronizar_tema(g["tema_id"])  # su lista de clases ya no la lleva
    return RedirectResponse(f"/panel?asignatura={g['asignatura_id']}", status_code=303)


def _borrar(g: dict) -> None:
    db.borrar_grabacion(g["id"])  # primero la fila: si algo falla después, solo queda un archivo suelto
    (config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}").unlink(missing_ok=True)
    if g["nota_path"]:
        (config.DATA_DIR / g["nota_path"]).unlink(missing_ok=True)


@app.post("/asignatura/{id_}/borrar")
def borrar_asignatura(id_: int):
    """La asignatura y todas sus clases (como borrarlas una a una). Las notas del vault se quedan."""
    a = _asignatura(id_)
    clases = [db.grabacion(c["id"]) for c in db.listar(id_)]
    if any(g["estado"] not in EDITABLE for g in clases):
        raise HTTPException(409, "Alguna clase de esta asignatura se está procesando. Espera a que termine.")
    for g in clases:
        _borrar(g)
    with db.conectar() as con:
        con.execute("DELETE FROM asignaturas WHERE id = ?", (id_,))
    carpeta = notes.ruta_nota(a["nombre"], "x", "x").parent
    if carpeta.is_dir() and not any(carpeta.iterdir()):
        carpeta.rmdir()
    return RedirectResponse("/asignaturas", status_code=303)


@app.post("/grabacion/{id_}/vault")
def guardar_en_vault(id_: int):
    """Botón de la web: crea una nota nueva en el vault (la primera vez, o si la anterior se editó o movió)."""
    g = _editable(id_)
    if g["estado"] != "listo":
        raise config.ErrorBamboo("Solo se guardan en el vault las grabaciones terminadas.")
    if not g["carpeta_vault"]:
        raise config.ErrorBamboo("Elige antes la carpeta del vault en los ajustes de la asignatura.")
    vault.exportar(id_, nueva=True)
    return RedirectResponse(f"/grabacion/{id_}", status_code=303)


@app.post("/grabacion/{id_}/vault/sobrescribir")
def sobrescribir_en_vault(id_: int):
    """Botón con aviso: vuelve a escribir la misma nota del vault con lo que hay ahora en Bamboo (voces, frases, resumen)."""
    g = _editable(id_)
    if g["estado"] != "listo" or not g["vault_path"]:
        raise config.ErrorBamboo("Esta clase aún no tiene nota en el vault.")
    vault.exportar(id_, sobrescribir=True)
    return RedirectResponse(f"/grabacion/{id_}", status_code=303)


# --- Temas: las clases de una asignatura ordenadas por tema, con su PDF y su prompt de tutor -------------------
def _tema(id_: int) -> dict:
    t = db.tema(id_)
    if not t:
        raise HTTPException(404, "No existe ese tema.")
    return t


def _nombre_tema(form: dict) -> str:
    nombre = " ".join(form.get("nombre", "").split())[:MAX_TEMA]
    if not nombre:
        raise config.ErrorBamboo("Escribe el nombre del tema.")
    return nombre


@app.post("/asignatura/{id_}/temas")
def crear_tema(id_: int, form: dict = Depends(_leer_form)):
    """Tema nuevo; si la asignatura tiene carpeta en el vault, se crea también su nota (y la carpeta «Temas», si falta)."""
    _asignatura(id_)
    tema_id = db.crear_tema(id_, _nombre_tema(form))
    vault.sincronizar_tema(tema_id)
    return RedirectResponse(f"/tema/{tema_id}", status_code=303)


def _pagina_tema(request: Request, t: dict, error: str = "", hecho: str = "", codigo: int = 200):
    clases_del_tema = db.listar(tema_id=t["id"])
    anadibles = [(str(g["id"]), f"{g['fecha']} · {g['titulo'] or i18n.t('Clase sin título todavía')}"
                  + (f" ({g['tema']})" if g["tema"] else "")) for g in db.listar(t["asignatura_id"])
                 if g["tema_id"] != t["id"]]
    ajustes = db.ajustes()
    codigo_vault, texto_vault = vault.estado(t)
    abrir = ""
    if codigo_vault == "ok":  # abre la nota en Obsidian (en el PC)
        abrir = "obsidian://open?" + urlencode({"vault": config.VAULT_DIR.name, "file": t["vault_path"]}, quote_via=quote)
    pdf_existe = bool(t["pdf_path"]) and Path(t["pdf_path"]).is_file()
    respuesta = _pagina(
        request, "tema.html", "asignaturas", t=t, elegida=t["asignatura_id"], error=error, hecho=hecho,
        meses=_por_meses(clases_del_tema), total=len(clases_del_tema),
        terminadas=len(temas.clases_listas(t["id"])), anadibles=anadibles,
        gemini_activo=bool(ajustes.get("gemini_activo")), pdf_existe=pdf_existe,
        vault={"codigo": codigo_vault, "texto": i18n.t(texto_vault), "abrir": abrir},
        carpeta_pdf=ajustes.get("carpeta_descargas") or str(temas.carpeta_por_defecto()))
    respuesta.status_code = codigo
    return respuesta


@app.get("/tema/{id_}")
def ver_tema(request: Request, id_: int, hecho: str = ""):
    return _pagina_tema(request, _tema(id_), hecho=hecho)


@app.post("/tema/{id_}")
def renombrar_tema(id_: int, form: dict = Depends(_leer_form)):
    _tema(id_)
    db.editar_tema(id_, nombre=_nombre_tema(form))
    vault.sincronizar_tema(id_)  # el título de la nota cambia; su nombre de archivo no (Obsidian no lo sabría arreglar)
    return RedirectResponse(f"/tema/{id_}", status_code=303)


@app.post("/tema/{id_}/borrar")
def borrar_tema(id_: int):
    """El tema se va y sus clases se quedan sin tema. Su nota del vault y su PDF se quedan."""
    t = _tema(id_)
    db.borrar_tema(id_)
    return RedirectResponse(f"/panel?asignatura={t['asignatura_id']}", status_code=303)


def _clase_a_tema(g: dict, tema_id: int | None) -> None:
    """Cambia el tema de una clase y deja al día las notas: la de la clase (su enlace) y las de los dos temas (su lista)."""
    db.poner_tema(g["id"], tema_id)
    if g["estado"] == "listo":
        vault.sincronizar(g["id"])
    for afectado in {g["tema_id"], tema_id} - {None}:
        vault.sincronizar_tema(afectado)


@app.post("/grabacion/{id_}/tema")
def cambiar_tema_de_clase(id_: int, form: dict = Depends(_leer_form)):
    g = _grabacion(id_)
    elegido = form.get("tema", "")
    tema_id = _id(elegido, "Ese tema no existe.") if elegido else None
    _clase_a_tema(g, tema_id)
    return RedirectResponse(f"/grabacion/{id_}", status_code=303)


@app.post("/tema/{id_}/clases")
def anadir_clase_a_tema(id_: int, form: dict = Depends(_leer_form)):
    _tema(id_)
    _clase_a_tema(_grabacion(_id(form.get("clase", ""), "Elige una clase.")), id_)
    return RedirectResponse(f"/tema/{id_}", status_code=303)


@app.post("/tema/{id_}/vault")
def guardar_tema_en_vault(id_: int):
    t = _tema(id_)
    if not t["carpeta_vault"]:
        raise config.ErrorBamboo("Elige antes la carpeta del vault en los ajustes de la asignatura.")
    vault.exportar_tema(id_)
    return RedirectResponse(f"/tema/{id_}", status_code=303)


@app.post("/tema/{id_}/vault/sobrescribir")
def sobrescribir_tema_en_vault(id_: int):
    t = _tema(id_)
    if not t["vault_path"]:
        raise config.ErrorBamboo("Este tema aún no tiene nota en el vault.")
    vault.exportar_tema(id_, sobrescribir=True)
    return RedirectResponse(f"/tema/{id_}", status_code=303)


def _generar(request: Request, id_: int, que: str, hacer, mensaje_error: str):
    """Los dos botones de Gemini: una petición larga (puede pasar de un minuto), sin repetirse y con el fallo en la página."""
    t = _tema(id_)
    try:
        with temas.ocupado(id_, que):
            hacer(id_)
    except config.ErrorBamboo as e:
        return _pagina_tema(request, t, error=i18n.t(mensaje_error, i18n.t(str(e))), codigo=400)
    vault.sincronizar_tema(id_)
    return RedirectResponse(f"/tema/{id_}?hecho={que}", status_code=303)


@app.post("/tema/{id_}/pdf")
def generar_pdf_del_tema(request: Request, id_: int):
    return _generar(request, id_, "pdf", temas.generar_pdf, "No se pudo generar el PDF: {}")


@app.post("/tema/{id_}/prompt")
def generar_prompt_del_tema(request: Request, id_: int):
    return _generar(request, id_, "prompt", temas.generar_prompt_tutor, "No se pudo generar el prompt: {}")


@app.get("/tema/{id_}/pdf")
def abrir_pdf_del_tema(id_: int):
    t = _tema(id_)
    ruta = Path(t["pdf_path"]) if t["pdf_path"] else None
    if not ruta or ruta.suffix != ".pdf" or not ruta.is_file():
        raise HTTPException(404, "El PDF ya no está en esa carpeta.")
    return FileResponse(ruta, media_type="application/pdf", content_disposition_type="inline", filename=ruta.name)


# --- Ajustes de asignatura y de grupo ------------------------------------------------------------
def _asignatura(id_: int) -> dict:
    a = db.asignatura_por_id(id_)
    if not a:
        raise HTTPException(404, "No existe esa asignatura.")
    return a


def _selector_notas(enlaces: str) -> dict | None:
    """Lo que pinta "Enlazar con": todas las notas que se pueden enlazar, con las guardadas ya marcadas."""
    if not vault.activo():
        return None
    rutas, perdidas = vault.marcadas(enlaces)
    notas = [{**n, "marcada": n["ruta"] in rutas} for n in vault.notas_enlazables()]
    return {"notas": notas, "perdidas": perdidas}


def _pagina_asignatura(request: Request, a: dict, error: str = "", guardado: bool = False, codigo: int = 200):
    """Las opciones de los menús son pares (valor, texto)."""
    opciones = {"grupo": [("", i18n.t("Sin grupo")), *((str(gr["id"]), gr["nombre"]) for gr in db.grupos()),
                          ("nuevo", i18n.t("+ Grupo nuevo…"))]}
    if vault.activo():
        carpetas, padres = vault.carpetas(), vault.padres()
        perdida = [(a["carpeta_vault"], i18n.t("{} (ya no está disponible)", a["carpeta_vault"]))] \
            if a["carpeta_vault"] and a["carpeta_vault"] not in carpetas else []
        sugerida = None if a["carpeta_vault"] else vault.sugerida(a["nombre"])  # solo se propone: se guarda al pulsar Guardar
        opciones["carpeta"] = [("", i18n.t("No guardar en Obsidian")), *perdida,
                               *((c, vault.etiqueta_carpeta(c)) for c in carpetas), ("nueva", i18n.t("+ Carpeta nueva…"))]
        opciones["carpeta_actual"] = sugerida or a["carpeta_vault"]
        opciones["sugerida"] = sugerida
        opciones["padre"] = [(c, vault.etiqueta_carpeta(c)) for c in padres]
        del_grupo = f"{vault.CARPETA_CLASES}/{a['grupo']}"  # la carpeta nueva va, si existe, en la de su grupo
        opciones["padre_defecto"] = del_grupo if del_grupo in padres else padres[0]
    respuesta = _pagina(request, "asignatura.html", "asignaturas", a=a, elegida=a["id"], opciones=opciones,
                        selector=_selector_notas(a["enlaces"]), idiomas=_idiomas(),
                        total=len(db.listar(a["id"])), error=error, guardado=guardado)
    respuesta.status_code = codigo
    return respuesta


@app.get("/asignatura/{id_}")
def ver_asignatura(request: Request, id_: int, guardado: str = ""):
    return _pagina_asignatura(request, _asignatura(id_), guardado=bool(guardado))


@app.post("/asignatura/{id_}")
def guardar_asignatura(request: Request, id_: int, form: dict = Depends(_leer_form)):
    """Todo se comprueba antes de crear nada (grupo o carpeta nuevos): un error no deja cosas a medias."""
    a = _asignatura(id_)
    try:
        nombre = " ".join(form.get("nombre", "").split())[:80]
        if not nombre:
            raise config.ErrorBamboo("El nombre no puede estar vacío.")
        if any(x["nombre"] == nombre and x["id"] != id_ for x in db.asignaturas()):
            raise config.ErrorBamboo("Ya hay otra asignatura con ese nombre.")
        color, idioma = form.get("color", ""), form.get("idioma", "")
        if color not in config.VERDES:
            raise config.ErrorBamboo("Color no válido.")
        if idioma not in config.IDIOMAS:
            raise config.ErrorBamboo("Idioma no válido.")
        vocabulario = " ".join(form.get("vocabulario", "").split())
        if len(vocabulario) > MAX_VOCABULARIO:
            raise config.ErrorBamboo(f"El vocabulario pasa de {MAX_VOCABULARIO} caracteres.")
        # Sin vault, la página no muestra carpeta ni enlaces: lo guardado se conserva tal cual.
        enlaces = vault.validar_enlaces(form["enlaces"]) if "enlaces" in form else a["enlaces"]

        grupo, nuevo_grupo = form.get("grupo", ""), " ".join(form.get("nuevo_grupo", "").split())[:60]
        if grupo == "nuevo" and not nuevo_grupo:
            raise config.ErrorBamboo("Escribe el nombre del grupo nuevo.")
        if grupo not in ("", "nuevo") and not db.grupo(_numero(grupo)):
            raise config.ErrorBamboo("Ese grupo ya no existe.")

        carpeta, padre = form.get("carpeta", a["carpeta_vault"]), form.get("padre", "")
        nueva_carpeta = " ".join(form.get("nueva_carpeta", "").split())
        if carpeta == "nueva":
            if not nueva_carpeta:
                raise config.ErrorBamboo("Escribe el nombre de la carpeta nueva.")
            vault.carpeta(padre)
        elif carpeta and carpeta != a["carpeta_vault"]:  # la que ya tenía se conserva aunque falte
            carpeta = vault.relativa(carpeta)
    except config.ErrorBamboo as e:
        valores = {k: form.get(k, a.get(k, "")) for k in ("nombre", "color", "idioma", "vocabulario", "enlaces")}
        return _pagina_asignatura(request, {**a, **valores}, error=str(e), codigo=400)

    if carpeta == "nueva":
        carpeta = vault.crear_carpeta(padre, nueva_carpeta)
    grupo_id = db.grupo_id(nuevo_grupo) if grupo == "nuevo" else (int(grupo) if grupo else None)
    db.editar_asignatura(id_, nombre=nombre, color=color, idioma=idioma, vocabulario=vocabulario,
                         enlaces=enlaces, carpeta_vault=carpeta, grupo_id=grupo_id)
    return RedirectResponse(f"/asignatura/{id_}?guardado=1", status_code=303)


def _grupo(id_: int) -> dict:
    gr = db.grupo(id_)
    if not gr:
        raise HTTPException(404, "No existe ese grupo.")
    return gr


@app.get("/grupo/{id_}")
def ver_grupo(request: Request, id_: int, guardado: str = ""):
    return _pagina_grupo(request, _grupo(id_), guardado=bool(guardado))


def _pagina_grupo(request: Request, gr: dict, error: str = "", guardado: bool = False, codigo: int = 200):
    respuesta = _pagina(request, "grupo.html", "asignaturas", gr=gr, guardado=guardado, error=error,
                        selector=_selector_notas(gr["enlaces"]),
                        suyas=[a for a in db.asignaturas() if a["grupo_id"] == gr["id"]])
    respuesta.status_code = codigo
    return respuesta


@app.post("/grupo/{id_}")
def guardar_grupo(request: Request, id_: int, form: dict = Depends(_leer_form)):
    gr = _grupo(id_)
    nombre = " ".join(form.get("nombre", "").split())[:60]
    try:
        if not nombre:
            raise config.ErrorBamboo("El nombre no puede estar vacío.")
        enlaces = vault.validar_enlaces(form["enlaces"]) if "enlaces" in form else gr["enlaces"]
        db.editar_grupo(id_, nombre, enlaces)
    except config.ErrorBamboo as e:
        return _pagina_grupo(request, {**gr, "nombre": nombre or gr["nombre"], "enlaces": form.get("enlaces", "")},
                             error=str(e), codigo=400)
    return RedirectResponse(f"/grupo/{id_}?guardado=1", status_code=303)


@app.post("/grupo/{id_}/borrar")
def borrar_grupo(id_: int):
    _grupo(id_)
    db.borrar_grupo(id_)  # sus asignaturas siguen, sin grupo
    return RedirectResponse("/panel", status_code=303)

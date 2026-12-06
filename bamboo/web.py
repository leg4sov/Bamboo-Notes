"""La web: acceso con contraseña, subida desde el móvil, panel de clases y vista de cada grabación.

uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001      (un solo worker y sin --reload)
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

from bamboo import config, db, gemini, notes, pipeline, speakers, vault, worker

AQUI = Path(__file__).resolve().parent
COOKIE = "bamboo_sesion"
COOKIE_TEMA = "bamboo_tema"
TEMAS = {"claro": "Tema claro", "oscuro": "Tema oscuro"}
MAX_VOCABULARIO = 500  # Whisper solo usa unas 220 palabras de pista
DURACION_SESION_S = 365 * 24 * 3600
MAX_FORM_BYTES = 10_000
MAX_NOMBRE = 60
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
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]

# El resumen lo escribe un modelo: sin HTML crudo (y markdown-it ya descarta enlaces 'javascript:') y sin
# imágenes, que harían que el navegador pidiera cosas a internet.
_markdown = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")


def fecha_corta(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {MESES[d.month - 1][:3]} {d.year}"


def duracion(segundos: float) -> str:
    return f"{round(segundos)} s" if segundos < 60 else f"{round(segundos / 60)} min"


plantillas = Jinja2Templates(directory=AQUI / "templates")
# ?v=... en el CSS y el JavaScript: cambia con cada versión de esos archivos, así el navegador no usa los de la caché.
VERSION = str(int(max(f.stat().st_mtime for f in (AQUI / "static").iterdir())))
plantillas.env.filters.update(fecha=fecha_corta, duracion=duracion, mmss=speakers.mmss)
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
    publica = ruta in ("/login", "/healthz") or ruta.startswith("/static/")
    if not publica and not _iguales(request.cookies.get(COOKIE, ""), _firma()):
        if ruta.startswith("/api/"):
            return JSONResponse({"error": "Sesión caducada. Vuelve a entrar."}, status_code=401)
        return RedirectResponse("/login", status_code=303)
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
    return PlainTextResponse(str(e), status_code=400)


def _pagina(request: Request, plantilla: str, seccion: str, **datos):
    """Una página con sesión: además de sus datos lleva lo que pinta la barra lateral."""
    return plantillas.TemplateResponse(request, plantilla, {
        "con_sesion": True, "seccion": seccion, "asignaturas": db.asignaturas(), **datos})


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
                etiqueta = MESES[dia.month - 1][:3]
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
            return plantillas.TemplateResponse(request, "login.html", {"error": "Contraseña incorrecta."},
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
    return _pagina(request, "subir.html", "subir", idiomas=config.IDIOMAS, hoy=date.today().isoformat(),
                   max_bytes=config.MAX_SUBIDA_BYTES,
                   idiomas_asignatura={a["nombre"]: a["idioma"] for a in db.asignaturas()})


def _fecha_o_vacio(texto: str) -> str:
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return ""


def _id_o_none(texto: str) -> int | None:
    return int(texto) if texto.isdecimal() and len(texto) < 10 else None


@app.get("/panel")
def panel(request: Request, asignatura: str = "", grupo: str = ""):
    """Las clases: todas, las de una asignatura o las de un grupo."""
    elegida, grupo_id = _id_o_none(asignatura), _id_o_none(grupo)
    return _pagina(request, "panel.html", "asignaturas" if elegida or grupo_id else "panel",
                   meses=_por_meses(db.listar(elegida, grupo_id=grupo_id)), elegida=elegida,
                   materia=db.asignatura_por_id(elegida) if elegida else None,
                   grupo_elegido=db.grupo(grupo_id) if grupo_id else None)


def _por_meses(clases: list[dict]) -> list:
    return [(f"{MESES[int(mes[5:]) - 1].capitalize()} {mes[:4]}", list(del_mes))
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


def _pagina_ajustes(request: Request, mensaje: str = "", error: str = "", codigo: int = 200):
    """A la plantilla solo le llega si cada clave está guardada: la clave nunca vuelve al navegador."""
    a = db.ajustes()
    respuesta = _pagina(
        request, "ajustes.html", "ajustes", mensaje=mensaje, error=error, local=_es_este_pc(request),
        activo=bool(a.get("gemini_activo")), modelo=a.get("gemini_modelo", ""),
        modelos=[(m, m) for m in json.loads(a.get("gemini_modelos", "[]"))],
        claves=[{"n": c[-1], "nombre": nombre, "guardada": c in a} for c, nombre in gemini.CLAVES.items()])
    respuesta.status_code = codigo
    return respuesta


@app.get("/ajustes")
def ajustes(request: Request, guardado: str = ""):
    return _pagina_ajustes(request, mensaje="Guardado." if guardado else "")


def _probar_clave(cual: str) -> str:
    """Pide la lista de modelos con esa clave, la guarda para el menú y devuelve el mensaje. Fallo si no vale."""
    a = db.ajustes()
    nombres = gemini.modelos(a[cual])
    elegido = a.get("gemini_modelo")
    db.guardar_ajustes({"gemini_modelos": json.dumps(nombres),
                        "gemini_modelo": elegido if elegido in nombres else gemini.modelo_por_defecto(nombres)})
    return f"Clave {gemini.CLAVES[cual]} válida (esto no asegura que le quede cupo)."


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
        return _pagina_ajustes(request, error=SOLO_PC, codigo=403)
    # Solo caracteres que caben en una cabecera; el formato de las claves cambia, no se comprueba.
    if any(not re.fullmatch(r"[!-~]{1,500}", v) for v in nuevas.values()):
        return _pagina_ajustes(request, error="La clave tiene espacios o caracteres raros: cópiala otra vez.",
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
            fallos.append(f"Clave {gemini.CLAVES[cual]} guardada, pero no se ha podido comprobar: {e}.")
    return _pagina_ajustes(request, mensaje=" ".join(["Guardado.", *mensajes]), error=" ".join(fallos))


@app.post("/ajustes/gemini/probar")
def probar_gemini(request: Request, form: dict = Depends(_leer_form)):
    cual = _cual(form)
    if cual not in db.ajustes():
        raise config.ErrorBamboo("No hay ninguna clave guardada ahí.")
    try:
        return _pagina_ajustes(request, mensaje=_probar_clave(cual))
    except gemini.Fallo as e:
        return _pagina_ajustes(request, error=f"La clave {gemini.CLAVES[cual]} no ha funcionado: {e}.")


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
                   idioma=config.IDIOMAS.get(g["idioma"], g["idioma"]), en_marcha=en_marcha,
                   posicion=worker.posicion(id_), vault=_estado_vault(g),
                   gemini_activo="gemini_activo" in db.ajustes(),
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
    fallos = vault.enlaces_de(g, vault._indice())[1] if codigo in ("ok", "pendiente") else []
    abrir = ""
    if codigo == "ok":  # abre la nota en Obsidian (en el PC)
        abrir = "obsidian://open?" + urlencode({"vault": config.VAULT_DIR.name, "file": g["vault_path"]},
                                               quote_via=quote)
    return {"codigo": codigo, "texto": texto, "fallos": fallos, "abrir": abrir}


@app.get("/api/grabacion/{id_}/estado")
def api_estado(id_: int):
    g = _grabacion(id_)
    return {"estado": g["estado"], "error": g["error"], "posicion": worker.posicion(id_)}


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
    return JSONResponse({"error": mensaje}, status_code=codigo)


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
    return [{**g, "idioma": config.IDIOMAS.get(g["idioma"], g["idioma"]), "posicion": worker.posicion(g["id"])}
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
    opciones = {"grupo": [("", "Sin grupo"), *((str(gr["id"]), gr["nombre"]) for gr in db.grupos()),
                          ("nuevo", "+ Grupo nuevo…")]}
    if vault.activo():
        carpetas, padres = vault.carpetas(), vault.padres()
        perdida = [(a["carpeta_vault"], f"{a['carpeta_vault']} (ya no está disponible)")] \
            if a["carpeta_vault"] and a["carpeta_vault"] not in carpetas else []
        opciones["carpeta"] = [("", "No guardar en Obsidian"), *perdida,
                               *((c, vault.etiqueta_carpeta(c)) for c in carpetas), ("nueva", "+ Carpeta nueva…")]
        opciones["padre"] = [(c, vault.etiqueta_carpeta(c)) for c in padres]
        del_grupo = f"{vault.CARPETA_CLASES}/{a['grupo']}"  # la carpeta nueva va, si existe, en la de su grupo
        opciones["padre_defecto"] = del_grupo if del_grupo in padres else padres[0]
    respuesta = _pagina(request, "asignatura.html", "asignaturas", a=a, elegida=a["id"], opciones=opciones,
                        selector=_selector_notas(a["enlaces"]), idiomas=config.IDIOMAS,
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

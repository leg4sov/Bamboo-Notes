"""La web: acceso con contraseña, subida desde el móvil, panel de clases y vista de cada grabación.

uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001      (un solo worker y sin --reload)
"""

import asyncio
import hashlib
import hmac
import uuid
from contextlib import asynccontextmanager
from datetime import date
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from starlette.requests import ClientDisconnect

from bamboo import config, db, notes, pipeline, speakers, worker

AQUI = Path(__file__).resolve().parent
COOKIE = "bamboo_sesion"
DURACION_SESION_S = 365 * 24 * 3600
MAX_FORM_BYTES = 10_000
MAX_NOMBRE = 60
MAX_TEXTO = 1500  # de una frase corregida a mano; cabe de sobra en MAX_FORM_BYTES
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
plantillas.env.filters.update(fecha=fecha_corta, duracion=duracion, mmss=speakers.mmss)
plantillas.env.globals.update(ESTADOS=ESTADOS, ROLES=ROLES, COLORES=COLORES, MAX_NOMBRE=MAX_NOMBRE,
                              MAX_TEXTO=MAX_TEXTO)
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
    return {k: v[0] for k, v in parse_qs(cuerpo.decode(errors="replace")).items()}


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
def inicio():
    return RedirectResponse("/panel", status_code=303)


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
    respuesta = RedirectResponse("/panel", status_code=303)
    respuesta.set_cookie(COOKIE, _firma(), max_age=DURACION_SESION_S, httponly=True, samesite="lax")
    return respuesta


@app.post("/logout")
def salir():
    respuesta = RedirectResponse("/login", status_code=303)
    respuesta.delete_cookie(COOKIE)
    return respuesta


@app.get("/subir")
def subir(request: Request):
    return _pagina(request, "subir.html", "subir", idiomas=config.IDIOMAS, hoy=date.today().isoformat(),
                   max_bytes=config.MAX_SUBIDA_BYTES)


def _fecha_o_vacio(texto: str) -> str:
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return ""


@app.get("/panel")
def panel(request: Request, asignatura: str = "", desde: str = "", hasta: str = ""):
    elegida = int(asignatura) if asignatura.isdecimal() and len(asignatura) < 10 else None
    desde, hasta = _fecha_o_vacio(desde), _fecha_o_vacio(hasta)
    meses = [(f"{MESES[int(mes[5:]) - 1].capitalize()} {mes[:4]}", list(grupo))
             for mes, grupo in groupby(db.listar(elegida, desde, hasta), key=lambda g: g["fecha"][:7])]
    return _pagina(request, "panel.html", "panel", meses=meses, elegida=elegida, desde=desde, hasta=hasta)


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
            "tono": speakers.tono(h),
            "muestra": [[s["inicio_s"], s["fin_s"]] for s in speakers.fragmentos_muestra(segmentos, h["id"])]}
    roles = {i: h["rol"] for i, h in voces.items()}
    turnos = speakers.agrupar_turnos(segmentos)
    profesores = [h for h in voces.values() if h["rol"] == "profesor"]
    # El aviso propone unir con el profesor que más habla; sin profesor no hay con quién.
    profesor = max(profesores, key=lambda h: h["tiempo"], default=None)
    avisos = [voces[i] for i in speakers.sugerir_union(turnos, roles)] if profesor else []
    en_marcha = g["estado"] not in EDITABLE
    return _pagina(request, "grabacion.html", "panel", g=g, voces=voces,
                   turnos=speakers.marcar_plegado(turnos, roles), profesor=profesor, avisos=avisos,
                   resumen=_markdown.render(g["resumen_md"]) if g["resumen_md"] else "",
                   idioma=config.IDIOMAS.get(g["idioma"], g["idioma"]), en_marcha=en_marcha,
                   posicion=worker.posicion(id_))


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

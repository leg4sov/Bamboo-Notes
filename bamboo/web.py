"""La web: acceso con contraseña, página de subida para el móvil y estado de las últimas grabaciones.

uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001      (un solo worker y sin --reload)
"""

import asyncio
import hashlib
import hmac
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import ClientDisconnect

from bamboo import config, db, pipeline, worker

AQUI = Path(__file__).resolve().parent
COOKIE = "bamboo_sesion"
DURACION_SESION_S = 365 * 24 * 3600
MAX_FORM_BYTES = 10_000

plantillas = Jinja2Templates(directory=AQUI / "templates")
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


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


@app.get("/")
def inicio():
    return RedirectResponse("/subir", status_code=303)  # pasará a /panel en la Fase 3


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
    respuesta = RedirectResponse("/subir", status_code=303)
    respuesta.set_cookie(COOKIE, _firma(), max_age=DURACION_SESION_S, httponly=True, samesite="lax")
    return respuesta


@app.post("/logout")
def salir():
    respuesta = RedirectResponse("/login", status_code=303)
    respuesta.delete_cookie(COOKIE)
    return respuesta


@app.get("/subir")
def subir(request: Request):
    return plantillas.TemplateResponse(request, "subir.html", {
        "asignaturas": db.asignaturas(), "idiomas": config.IDIOMAS, "hoy": date.today().isoformat(),
        "max_bytes": config.MAX_SUBIDA_BYTES, "con_sesion": True})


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

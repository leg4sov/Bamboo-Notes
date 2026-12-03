"""Pruebas de la web (acceso y subida) contra un servidor real en un puerto libre, con datos temporales.

uv run python tests/test_web.py        no usa la GPU: la cola está desactivada
"""

import http.client
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn  # noqa: E402

from bamboo import config, db, web, worker  # noqa: E402
from test_logica import datos_temporales, silencio  # noqa: E402

CLAVE = "prueba-ñ-" + secrets.token_hex(4)  # inventada para la prueba; con ñ a propósito
LIMITE = 100_000


def pedir(puerto, metodo, ruta, cuerpo=None, cabeceras={}, troceado=False):
    con = http.client.HTTPConnection("127.0.0.1", puerto, timeout=15)
    con.request(metodo, ruta, body=cuerpo, headers=cabeceras, encode_chunked=troceado)
    r = con.getresponse()
    respuesta = r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read().decode()
    con.close()
    return respuesta


def probar(puerto, raiz):
    assert pedir(puerto, "GET", "/healthz")[0::2] == (200, "ok")
    assert pedir(puerto, "GET", "/static/style.css")[0] == 200
    for ruta in ("/", "/subir", "/otra-cualquiera"):
        estado, cabeceras, _ = pedir(puerto, "GET", ruta)
        assert (estado, cabeceras["location"]) == (303, "/login"), ruta
    assert pedir(puerto, "GET", "/api/recientes")[0] == 401
    assert pedir(puerto, "POST", "/api/subir?ext=wav&asignatura=X", b"x")[0] == 401
    assert pedir(puerto, "GET", "/api/recientes", cabeceras={"Cookie": "bamboo_sesion=falsa"})[0] == 401

    formulario = {"Content-Type": "application/x-www-form-urlencoded"}
    inicio = time.monotonic()
    assert pedir(puerto, "POST", "/login", urlencode({"password": "mala"}), formulario)[0] == 401
    assert time.monotonic() - inicio >= 1
    assert pedir(puerto, "POST", "/login", b"password=" + b"a" * 20_000, formulario)[0] == 413
    estado, cabeceras, _ = pedir(puerto, "POST", "/login", urlencode({"password": CLAVE}), formulario)
    galleta = cabeceras["set-cookie"]
    assert estado == 303 and "HttpOnly" in galleta and "SameSite=lax" in galleta and CLAVE not in galleta
    sesion = {"Cookie": galleta.split(";")[0]}

    def subir(datos, cuerpo, **extra):
        estado, _, texto = pedir(puerto, "POST", "/api/subir?" + urlencode(datos), cuerpo,
                                 {**sesion, **extra.pop("cabeceras", {})}, **extra)
        return estado, json.loads(texto)

    audio = silencio(raiz / "voz.wav").read_bytes()
    nueva = "<script>alert(1)</script>"
    estado, r = subir({"ext": "wav", "nueva_asignatura": nueva, "idioma": "ca", "personas": "2"}, audio)
    assert (estado, r["posicion"]) == (200, 1), r
    html = pedir(puerto, "GET", "/subir", cabeceras=sesion)[2]
    assert "<script>alert" not in html and "&lt;script&gt;" in html  # Jinja escapa lo del usuario
    estado, r = subir({"ext": "wav", "asignatura": nueva, "idioma": "en"}, audio)
    assert (estado, r["posicion"]) == (200, 2), r
    lista = json.loads(pedir(puerto, "GET", "/api/recientes", cabeceras=sesion)[2])
    assert [(g["idioma"], g["posicion"]) for g in lista] == [("Inglés", 2), ("Catalán", 1)]
    assert db.asignaturas()[0]["idioma"] == "ca"

    # Rechazos: nada de esto debe dejar archivos ni filas
    base = {"ext": "m4a", "asignatura": "X"}
    estado, r = subir(base, b"esto es un .txt renombrado a .m4a\n" * 50)
    assert (estado, r["error"]) == (400, "El archivo no es un audio válido.")
    assert subir({**base, "ext": "../x"}, audio)[0] == 400
    assert subir({"ext": "wav"}, audio)[0] == 400
    assert subir({**base, "ext": "wav", "fecha": "ayer"}, audio)[0] == 400
    assert subir({**base, "ext": "wav", "personas": "muchas"}, audio)[0] == 400
    assert subir({**base, "ext": "wav", "idioma": "xx"}, audio)[0] == 400
    assert subir(base, b"")[0] == 400
    # demasiado grande, declarado en Content-Length: se rechaza sin leer el cuerpo (no se envía ninguno)
    assert subir(base, None, cabeceras={"Content-Length": str(LIMITE + 1)})[0] == 413
    # demasiado grande sin Content-Length: lo corta el contador al escribir
    assert subir(base, iter([b"0" * 40_000] * 4), troceado=True)[0] == 413
    assert list(config.TMP_DIR.iterdir()) == []
    assert len(list(config.AUDIO_DIR.iterdir())) == 2 and len(db.recientes(10)) == 2
    assert [a["nombre"] for a in db.asignaturas()] == [nueva]

    estado, cabeceras, _ = pedir(puerto, "POST", "/logout", cabeceras=sesion)
    assert estado == 303 and "Max-Age=0" in cabeceras["set-cookie"]


if __name__ == "__main__":
    os.environ["BAMBOO_PASSWORD"] = CLAVE
    os.environ["BAMBOO_SECRET"] = secrets.token_hex(32)
    config.MAX_SUBIDA_BYTES = LIMITE
    worker.arrancar = lambda: None
    worker.encolar = lambda grabacion_id: None
    with datos_temporales() as raiz:
        servidor = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=0, log_level="warning"))
        hilo = threading.Thread(target=servidor.run, daemon=True)
        hilo.start()
        while not servidor.started:
            assert hilo.is_alive(), "el servidor no arrancó"
            time.sleep(0.05)
        try:
            probar(servidor.servers[0].sockets[0].getsockname()[1], raiz)
        finally:
            servidor.should_exit = True
            hilo.join(timeout=10)
    assert "torch" not in sys.modules, "el servidor web no debe cargar torch"
    print("ok web")

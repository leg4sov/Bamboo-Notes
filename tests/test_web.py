"""Pruebas de la web (acceso, subida, panel, audio y hablantes) contra un servidor real en un puerto libre, con datos temporales.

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

from bamboo import config, db, speakers, web, worker  # noqa: E402
from test_logica import datos_temporales, silencio  # noqa: E402

CLAVE = "prueba-ñ-" + secrets.token_hex(4)  # inventada para la prueba; con ñ a propósito
LIMITE = 100_000


def pedir(puerto, metodo, ruta, cuerpo=None, cabeceras={}, troceado=False, codificacion="utf-8"):
    con = http.client.HTTPConnection("127.0.0.1", puerto, timeout=15)
    con.request(metodo, ruta, body=cuerpo, headers=cabeceras, encode_chunked=troceado)
    r = con.getresponse()
    respuesta = r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read().decode(codificacion)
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
    assert cabeceras["location"] == "/panel"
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

    probar_panel(puerto, sesion)

    estado, cabeceras, _ = pedir(puerto, "POST", "/logout", cabeceras=sesion)
    assert estado == 303 and "Max-Age=0" in cabeceras["set-cookie"]


def probar_panel(puerto, sesion):
    """Panel, vista de grabación, audio por trozos y edición de hablantes, sobre las dos grabaciones subidas."""
    formulario = {**sesion, "Content-Type": "application/x-www-form-urlencoded"}

    def ver(ruta, **extra):
        return pedir(puerto, "GET", ruta, cabeceras={**sesion, **extra.pop("cabeceras", {})}, **extra)

    def enviar(ruta, **datos):
        estado, cabeceras, texto = pedir(puerto, "POST", ruta, urlencode(datos), formulario)
        return estado, cabeceras.get("location", texto)

    def guardar(grabacion_id, segmentos):
        filas = [{"etiqueta": e, "nombre": n, "rol": r, "color": c} for e, n, r, c in
                 [("A", "Profesor", "profesor", "pizarra"), ("B", "<b>Eva</b>", "alumno", "ocre"),
                  ("C", "Hablante 3", "alumno", "terracota")]]
        db.guardar_transcripcion(grabacion_id, filas, [
            {"hablante": h, "inicio_s": i, "fin_s": f, "texto": x} for h, i, f, x in segmentos])
        return {h["etiqueta"]: h["id"] for h in db.hablantes(grabacion_id)}

    resumen = ("## Resumen\nTexto <script>alert(2)</script> [clic](javascript:alert(3)) "
               "![foto](http://example.com/x.png)")
    voz = guardar(1, [("A", 0, 40, "Hola <img src=x>"), ("B", 40, 45, "¿Entra?"), ("A", 45, 90, "Sí."),
                      ("C", 90, 120, "Sigo yo")])
    ajena = guardar(2, [("A", 0, 5, "Otra clase")])
    frases = [s["id"] for s in db.segmentos(1)]

    # En marcha (en cola): se ve, pero no se edita
    pagina = ver("/grabacion/1")[2]
    assert 'id="proceso"' in pagina and 'id="voces"' not in pagina
    assert enviar("/grabacion/1/hablantes", **{f"nombre_{voz['B']}": "Eva"})[0] == 409
    assert enviar(f"/hablante/{voz['B']}/unir", destino_id=voz["A"])[0] == 409
    assert enviar(f"/segmento/{frases[1]}", texto="x", hablante_id=voz["A"])[0] == 409
    assert json.loads(ver("/api/grabacion/1/estado")[2]) == {"estado": "en_cola", "error": None, "posicion": 1}
    for i in (1, 2):
        db.actualizar_grabacion(i, estado="listo", resumen_md=resumen, titulo=f"Clase <{i}>", fecha=f"2026-1{i}-05")

    assert ver("/")[1]["location"] == "/panel"
    pagina = ver("/panel")[2]
    assert "Clase &lt;1&gt;" in pagina and "Clase <1>" not in pagina
    assert pagina.index("Diciembre 2026") < pagina.index("Noviembre 2026")  # lo más reciente primero
    assert 'href="/grabacion/1"' not in ver("/panel?desde=2026-12-01")[2]
    assert 'href="/grabacion/2"' not in ver("/panel?hasta=2026-11-30")[2]
    assert "No hay clases con esos filtros" in ver("/panel?asignatura=999")[2]
    assert ver("/panel?asignatura=%C2%B2&desde=ayer&hasta=")[0] == 200  # filtros basura: se ignoran

    pagina = ver("/grabacion/1")[2]
    for prohibido in ("<script>alert", "<img src=x", 'src="http', "<b>Eva", 'href="javascript:'):
        assert prohibido not in pagina, prohibido
    assert "&lt;b&gt;Eva" in pagina and "<h2>Resumen</h2>" in pagina
    assert "Pregunta de alumno" in pagina                    # los 5 s de Eva salen plegados
    assert 'id="desplegar"' in pagina                        # y hay botón para abrirlo todo
    assert "¿Es también el profesor?" in pagina              # los 30 s seguidos de C disparan el aviso
    assert pagina.count('<details class="desplegable a-la-derecha">') == len(frases)  # un menú por frase, en su lápiz
    assert pagina.count('name="hablante_id" value=') == 3 * len(frases)  # con un botón por voz
    assert '<audio id="audio" controls' in pagina and 'id="tocar"' in pagina  # mandos propios; sin JS, los del navegador
    assert "?editar" not in pagina                                      # ya no hay modo de edición de todo
    assert ver("/grabacion/999")[0] == 404 and ver("/audio/999")[0] == 404
    assert ver("/api/grabacion/999/estado")[0] == 404

    # Audio por trozos (HTTP Range): sin esto no se puede saltar
    original = next(config.AUDIO_DIR.glob(db.grabacion(1)["uuid"] + ".*")).read_bytes().decode("latin-1")
    total = len(original)
    estado, c, cuerpo = ver("/audio/1", cabeceras={"Range": "bytes=0-99"}, codificacion="latin-1")
    assert (estado, c["content-range"], cuerpo) == (206, f"bytes 0-99/{total}", original[:100])
    estado, c, cuerpo = ver("/audio/1", cabeceras={"Range": "bytes=1000-"}, codificacion="latin-1")
    assert (estado, cuerpo) == (206, original[1000:])
    estado, c, cuerpo = ver("/audio/1", codificacion="latin-1")
    assert (estado, c["accept-ranges"], cuerpo) == (200, "bytes", original)
    assert ver("/audio/1", cabeceras={"Range": f"bytes={total}-"}, codificacion="latin-1")[0] == 416
    assert pedir(puerto, "GET", "/audio/1", cabeceras={"Range": "bytes=0-9"})[0] == 303  # sin sesión
    for ruta in ("/panel", "/grabacion/1"):
        assert pedir(puerto, "GET", ruta)[0] == 303
    assert pedir(puerto, "GET", "/api/grabacion/1/estado")[0] == 401
    assert pedir(puerto, "POST", f"/hablante/{voz['B']}/unir", urlencode({"destino_id": voz["A"]}))[0] == 303

    # Todas las voces con un solo "Guardar cambios"; la nota .md se rehace
    def guardar(**campos):  # guardar(nombre_A="Laura") → nombre_<id de A>
        return enviar("/grabacion/1/hablantes", **{k[:-1] + str(voz[k[-1]]): v for k, v in campos.items()})

    assert guardar(nombre_A="  Laura   Martín ", rol_A="profesor", nombre_B="Eva") == (303, "/grabacion/1#hablantes")
    assert db.hablante(voz["A"])["nombre"] == "Laura Martín" and db.hablante(voz["B"])["nombre"] == "Eva"
    nota = lambda: (config.DATA_DIR / db.grabacion(1)["nota_path"]).read_text(encoding="utf-8")
    assert "**Laura Martín** [00:00]" in nota()
    assert guardar(nombre_C="Pepe", nombre_A="   ")[0] == 400
    assert guardar(nombre_C="Pepe", rol_A="jefe")[0] == 400
    assert db.hablante(voz["C"])["nombre"] != "Pepe"                              # nada a medias
    assert enviar("/grabacion/999/hablantes", nombre_1="X")[0] == 404

    # Color de cada voz: automático hasta que se pulsa uno en su puntito
    def tono(letra):
        return speakers.tono(db.hablante(voz[letra]))

    pagina = ver("/grabacion/1")[2]
    assert pagina.count('<details class="paleta">') == 3                         # una por voz, en su puntito
    assert pagina.count('form="voces" name="color_') == 3 * (len(web.COLORES) - 1)  # todos menos el que ya tiene
    assert pagina.count('type="radio" form="voces" name="rol_') == 3 * len(web.ROLES)
    assert (tono("A"), tono("B")) == ("bambu", "ocre")
    assert guardar(rol_B="profesor")[0] == 303                                    # sin elegir: automático
    assert tono("B") == "bambu" and db.hablante(voz["B"])["color_elegido"] is None
    assert guardar(rol_B="alumno", color_B="frambuesa")[0] == 303
    assert tono("B") == "frambuesa" and 'class="turno plegado c-frambuesa"' in ver("/grabacion/1")[2]
    assert guardar(nombre_B="Eva")[0] == 303 and tono("B") == "frambuesa"        # guardar sin color lo conserva
    assert guardar(color_B="rojo; x")[0] == 400 and tono("B") == "frambuesa"
    assert guardar(color_A="anil")[0] == 303 and tono("A") == "anil"            # también el profesor

    # Cambiar quién dice una frase: solo esa
    antes = [s["hablante_id"] for s in db.segmentos(1)]
    frase = f"/segmento/{frases[1]}"
    original = db.segmento(frases[1])["texto"]
    assert enviar(frase, texto="Otra cosa", hablante_id=ajena["A"])[0] == 400  # de otra grabación
    assert db.segmento(frases[1])["texto"] == original                         # y no se guarda nada a medias
    assert enviar(frase, texto=original, hablante_id="x")[0] == 400
    assert enviar(frase, texto=original, hablante_id=voz["C"]) == (303, f"/grabacion/1#s{frases[1]}")
    assert [s["hablante_id"] for s in db.segmentos(1)] == [antes[0], voz["C"], *antes[2:]]
    assert enviar(frase, texto=original)[0] == 303                              # "Guardar" solo toca el texto
    assert db.segmento(frases[1])["hablante_id"] == voz["C"]

    # Corregir con el lápiz lo que se entendió mal
    ruta = f"/segmento/{frases[0]}"
    assert ver("/grabacion/1")[2].count('class="corregir"') == len(frases)
    assert enviar(ruta, texto="  Hola,  </textarea><script>alert(4)</script> ") == (303, f"/grabacion/1#s{frases[0]}")
    assert db.segmento(frases[0])["texto"] == "Hola, </textarea><script>alert(4)</script>"
    assert "<script>alert" not in ver("/grabacion/1")[2]  # ni dentro del editor
    assert enviar(ruta, texto="Adiós, Año")[0] == 303
    assert "Adiós, Año" in nota()
    assert enviar(ruta, texto="   ")[0] == 400
    assert enviar(ruta, texto="a" * (web.MAX_TEXTO + 1))[0] == 400
    assert db.segmento(frases[0])["texto"] == "Adiós, Año"
    assert enviar("/segmento/999", texto="x")[0] == 404
    assert pedir(puerto, "POST", ruta, urlencode({"texto": "sin sesión"}))[0] == 303
    db.actualizar_grabacion(1, estado="resumiendo")
    assert enviar(ruta, texto="x")[0] == 409
    assert 'class="corregir"' not in ver("/grabacion/1")[2]
    db.actualizar_grabacion(1, estado="listo")

    # Unir: el profesor se une a C, que hereda el rol; no se puede consigo mismo ni entre grabaciones
    assert enviar(f"/hablante/{voz['A']}/unir", destino_id=voz["A"])[0] == 400
    assert enviar(f"/hablante/{voz['A']}/unir", destino_id=ajena["A"])[0] == 400
    assert enviar(f"/hablante/{voz['A']}/unir", destino_id=voz["C"]) == (303, "/grabacion/1#hablantes")
    assert db.hablante(voz["A"]) is None and db.hablante(voz["C"])["rol"] == "profesor"
    assert [s["hablante_id"] for s in db.segmentos(1)] == [voz["C"]] * 4
    assert "Laura" not in nota() and "**Hablante 3** [00:00]" in nota()
    assert [s["hablante_id"] for s in db.segmentos(2)] == [ajena["A"]]  # la otra clase, intacta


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

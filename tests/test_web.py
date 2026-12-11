"""Pruebas de la web (acceso, subida, panel, audio y hablantes) contra un servidor real en un puerto libre, con datos temporales.

uv run python tests/test_web.py        no usa la GPU: la cola está desactivada
"""

import html
import http.client
from datetime import date
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn  # noqa: E402

from bamboo import config, db, gemini, i18n, notes, pipeline, red, speakers, web, worker  # noqa: E402
from bamboo.traducciones import EN, IGUALES  # noqa: E402
from test_logica import AJUSTES_GEMINI, _clase_lista, datos_temporales, error_http, google_falso, respuesta_json, silencio  # noqa: E402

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
    assert cabeceras["location"] == "/inicio"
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

    assert ver("/")[1]["location"] == "/inicio"
    inicio = ver("/inicio")[2]
    assert 'id="intro"' in inicio and 'class="bosque"' in inicio and 'href="/grabacion/1"' in inicio  # últimas clases
    assert 'id="plegar"' in inicio and 'href="/inicio"' in inicio
    assert 'id="actividad"' in inicio and 'class="calor"' in inicio and "calor-mes-vista" not in inicio  # solo el año
    for raro in ("/inicio?ano=2020", "/inicio?ano=basura", "/inicio?ano=2999", "/inicio?ano=99999"):
        assert ver(raro)[0] == 200, raro
    f = ["2026-03-02"] * 5 + ["2026-01-15"]
    a = web.actividad(f, 2026)
    dias = {d["fecha"]: d for s in a["semanas"] for d in s}
    assert dias["2026-03-02"]["nivel"] == 4 and a["total"] == 6 and all(len(s) == 7 for s in a["semanas"])
    assert dias["2026-01-01"]["dentro"]                                         # desde el mes de la primera clase
    assert dias["2026-12-31"]["dentro"] == (date.today() >= date(2026, 12, 31))  # los días futuros, apagados
    assert (a["anterior"], a["etiquetas"].count("mar")) == (None, 1)           # nada antes de la primera clase
    assert web.actividad(f, 2020)["ano"] == 2026 and web.actividad(f, 2999)["ano"] == date.today().year
    a = web.actividad(["2025-06-10"] + f, date.today().year)
    assert a["anterior"] == date.today().year - 1 and a["siguiente"] is None
    pagina = ver("/panel")[2]
    assert "Clase &lt;1&gt;" in pagina and "Clase <1>" not in pagina
    assert pagina.index("Diciembre 2026") < pagina.index("Noviembre 2026")  # lo más reciente primero
    # Buscar: texto (título, resumen y transcripción) y filtros; sin nada, no lista
    assert 'href="/grabacion/' not in ver("/buscar")[2] and "<select" not in ver("/buscar")[2]
    assert 'class="bambu' not in ver("/buscar")[2] and 'class="bambu' not in ver("/asignaturas")[2]
    assert 'href="/grabacion/1"' not in ver("/buscar?desde=2026-12-01")[2]
    assert 'href="/grabacion/1"' in ver("/buscar?hasta=2026-11-30")[2]       # la 1 es de noviembre
    assert 'href="/grabacion/2"' not in ver("/buscar?hasta=2026-11-30")[2]
    pagina = ver("/buscar?q=entra")[2]                                   # "¿Entra?" está en la transcripción de la 1
    assert 'href="/grabacion/1"' in pagina and 'href="/grabacion/2"' not in pagina
    assert 'href="/grabacion/2"' in ver("/buscar?q=otra+CLASE")[2]       # sin distinguir mayúsculas
    assert "No hay clases que coincidan" in ver("/buscar?q=%25")[2]      # % se busca literal, no como comodín
    assert "No hay clases que coincidan" in ver("/buscar?asignatura=999")[2]
    assert ver("/buscar?asignatura=%C2%B2&desde=ayer&hasta=&q=")[0] == 200  # filtros basura: se ignoran
    assert 'data-calendario' in ver("/buscar")[2] and 'data-calendario' in ver("/subir")[2]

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

    probar_fase41(ver, enviar)
    probar_aviso_y_retranscribir(ver, enviar)
    probar_red(puerto, sesion, ver)  # deja la red abierta: las pruebas de abajo hacen de «otro aparato»
    probar_gemini(puerto, sesion, ver, enviar)
    probar_fase4(puerto, sesion, ver, enviar)
    probar_ingles(puerto, sesion, ver, enviar)
    probar_temas(puerto, sesion, ver, enviar)


def probar_temas(puerto, sesion, ver, enviar):
    """Temas: crear, cambiar de tema una clase (desde ella y desde el tema), PDF y prompt (con Gemini simulado), carpeta
    de descargas (solo desde este PC) y borrar. Va la última: deja ajustes de Gemini puestos."""
    assert enviar("/ajustes/idioma", idioma="es")[0] == 303
    lejos = {**sesion, "Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": "192.168.1.50"}
    asig, otra = db.asignatura("Temas Web")["id"], db.asignatura("Otra de Temas")["id"]
    descargas = config.DATA_DIR / "descargas-web"
    descargas.mkdir()
    db.guardar_ajustes({**AJUSTES_GEMINI, "carpeta_descargas": ""})
    assert "Nuevo tema" in ver(f"/panel?asignatura={asig}")[2]

    # Crear: el nombre se limpia, no se repite (ni cambiando mayúsculas), y la asignatura tiene que existir
    estado, destino = enviar(f"/asignatura/{asig}/temas", nombre="  DHCP   <b>x</b> ")
    t = db.temas(asig)[0]
    assert (estado, destino) == (303, f"/tema/{t['id']}") and t["nombre"] == "DHCP <b>x</b>" and t["total"] == 0
    assert enviar(f"/asignatura/{asig}/temas", nombre="dhcp <B>x</B>")[0] == 400
    assert enviar(f"/asignatura/{asig}/temas", nombre="   ") == (400, "Escribe el nombre del tema.")
    assert enviar("/asignatura/999/temas", nombre="x")[0] == 404 and enviar("/asignatura/abc/temas", nombre="x")[0] == 422
    ajeno = db.crear_tema(otra, "De otra")
    tid = t["id"]
    panel = ver(f"/panel?asignatura={asig}")[2]
    assert f'href="/tema/{tid}"' in panel and "DHCP &lt;b&gt;x&lt;/b&gt;" in panel and "De otra" not in panel

    # La página del tema, vacía: escapa el nombre, no deja generar nada y no enseña un prompt
    estado, _, pagina = ver(f"/tema/{tid}")
    assert estado == 200 and "&lt;b&gt;x" in pagina and "<b>x</b>" not in pagina
    assert "Este tema aún no tiene clases" in pagina and 'id="prompt-tutor"' not in pagina and "data-copiar" not in pagina
    assert re.search(r'action="/tema/\d+/pdf" data-generando>\s*<button class="secundaria" disabled>', pagina)
    assert ver("/tema/999")[0] == 404 and enviar("/tema/999/pdf")[0] == 404 and enviar("/tema/999/borrar")[0] == 404

    # Cambiar el tema de una clase, desde la clase y desde el tema
    uno = _clase_lista(config.DATA_DIR, "Temas Web", "Primera", "2026-12-01", "Hablamos de las IP.")
    dos = _clase_lista(config.DATA_DIR, "Temas Web", "Segunda", "2026-12-03", "Hablamos del DHCP.")
    tres = _clase_lista(config.DATA_DIR, "Temas Web", "Tercera", "2026-12-05", "Hablamos de DNS.")
    fuera = _clase_lista(config.DATA_DIR, "Otra de Temas", "De otra", "2026-12-05", "Otra cosa.")
    assert enviar(f"/grabacion/{uno}/tema", tema=str(tid)) == (303, f"/grabacion/{uno}")
    assert db.grabacion(uno)["tema_id"] == tid
    assert enviar(f"/grabacion/{uno}/tema", tema=str(ajeno))[0] == 400 and db.grabacion(uno)["tema_id"] == tid
    assert enviar(f"/grabacion/{uno}/tema", tema="999")[0] == 400 and enviar(f"/grabacion/{uno}/tema", tema="x")[0] == 400
    assert enviar("/grabacion/999/tema", tema=str(tid))[0] == 404
    pagina = ver(f"/grabacion/{uno}")[2]
    assert 'action="/grabacion/%d/tema"' % uno in pagina and f'href="/tema/{tid}"' in pagina
    assert enviar(f"/tema/{tid}/clases", clase=str(dos)) == (303, f"/tema/{tid}") and db.grabacion(dos)["tema_id"] == tid
    assert enviar(f"/tema/{tid}/clases", clase=str(fuera))[0] == 400 and enviar(f"/tema/{tid}/clases", clase="999")[0] == 404
    assert enviar(f"/tema/{tid}/clases", clase="")[0] == 400
    pagina = ver(f"/tema/{tid}")[2]
    assert "Primera" in pagina and "Segunda" in pagina and "Tercera" in pagina  # las dos del tema y la que se puede añadir
    assert pagina.count('value="%d"' % tres) == 1 and pagina.count('value="%d"' % uno) == 0
    assert enviar(f"/grabacion/{dos}/tema", tema="") == (303, f"/grabacion/{dos}") and db.grabacion(dos)["tema_id"] is None
    enviar(f"/tema/{tid}/clases", clase=str(dos))
    assert [g["id"] for g in db.listar(tema_id=tid)] == [dos, uno]
    assert enviar(f"/tema/{tid}", nombre="DHCP y más") == (303, f"/tema/{tid}") and db.tema(tid)["nombre"] == "DHCP y más"
    assert enviar(f"/tema/{tid}", nombre="")[0] == 400 and ">DHCP y más<" in ver(f"/tema/{tid}")[2]

    # Carpeta de descargas: solo desde este PC y solo una carpeta que existe
    assert pedir(puerto, "POST", "/ajustes/descargas", urlencode({"carpeta": str(descargas)}), lejos)[0] == 403
    assert enviar("/ajustes/descargas", carpeta=str(descargas / "no-existe"))[0] == 400
    assert enviar("/ajustes/descargas", carpeta="relativa")[0] == 400 and not db.ajustes().get("carpeta_descargas")
    assert enviar("/ajustes/descargas", carpeta=str(descargas)) == (303, "/ajustes?guardado=1")
    assert db.ajustes()["carpeta_descargas"] == str(descargas.resolve()) and str(descargas.resolve()) in ver("/ajustes")[2]
    assert str(descargas.resolve()) in ver(f"/tema/{tid}")[2]

    # PDF: sin Gemini es un error en la página (no una excepción); con Gemini se guarda y se puede abrir
    db.guardar_ajustes({"gemini_activo": ""})
    estado, _, pagina = pedir(puerto, "POST", f"/tema/{tid}/pdf", cabeceras=lejos)
    assert estado == 400 and "No se pudo generar el PDF" in pagina and "Activa Gemini en Ajustes" in pagina
    db.guardar_ajustes({"gemini_activo": "1"})
    html_pdf = "<h2>Qué es</h2><p>" + "El DHCP reparte direcciones IP. " * 12 + "</p>"
    with google_falso(respuesta_json({"descripcion": "Resumen del tema.", "html": html_pdf})) as (pedidas, _):
        assert enviar(f"/tema/{tid}/pdf") == (303, f"/tema/{tid}?hecho=pdf") and len(pedidas) == 1
    pdf = Path(db.tema(tid)["pdf_path"])
    assert pdf.parent == descargas.resolve() and pdf.name == "Temas Web - DHCP y más.pdf" and pdf.read_bytes()[:4] == b"%PDF"
    pagina = ver(f"/tema/{tid}?hecho=pdf")[2]
    assert f"PDF guardado en {pdf}" in pagina and f'href="/tema/{tid}/pdf"' in pagina and "Resumen del tema." not in pagina
    estado, cabeceras, cuerpo = ver(f"/tema/{tid}/pdf", codificacion="latin-1")
    assert estado == 200 and cabeceras["content-type"] == "application/pdf" and cuerpo.startswith("%PDF")
    assert pedir(puerto, "GET", f"/tema/{tid}/pdf")[0] == 303  # sin sesión, al login
    with google_falso(respuesta_json({"descripcion": "x", "html": "<p>corto</p>"})):
        estado, _, pagina = pedir(puerto, "POST", f"/tema/{tid}/pdf", cabeceras=lejos)
    assert estado == 400 and "No se pudo generar el PDF" in pagina and db.tema(tid)["pdf_path"] == str(pdf)
    pdf.unlink()
    assert ver(f"/tema/{tid}/pdf")[0] == 404 and "ya no está en esa carpeta" in ver(f"/tema/{tid}")[2]
    db.editar_tema(tid, pdf_path="/etc/passwd")  # solo se sirven PDF
    assert ver(f"/tema/{tid}/pdf")[0] == 404

    # Prompt de tutor: se guarda en el tema, se copia con un botón y se reemplaza al volver a generarlo
    with google_falso(respuesta_json({"prompt": "Eres un tutor de DHCP.\n\n{{RUTAS}}\n\nEmpieza."})) as (pedidas, _):
        assert enviar(f"/tema/{tid}/prompt") == (303, f"/tema/{tid}?hecho=prompt") and len(pedidas) == 1
    guardado = db.tema(tid)["prompt_tutor"]
    assert guardado.startswith("Eres un tutor de DHCP.") and "{{RUTAS}}" not in guardado
    assert f": {config.DATA_DIR / db.grabacion(uno)['nota_path']}" in guardado
    pagina = ver(f"/tema/{tid}")[2]
    assert 'id="prompt-tutor"' in pagina and 'data-copiar="#prompt-tutor"' in pagina and "Volver a generar" in pagina
    assert html.escape(guardado, quote=False) in pagina.replace("&#39;", "'").replace("&#34;", '"')
    assert "Se reemplazará el prompt guardado" in pagina
    with google_falso(respuesta_json({"prompt": "Otro prompt."})):
        enviar(f"/tema/{tid}/prompt")
    assert db.tema(tid)["prompt_tutor"].startswith("Otro prompt.")
    with google_falso(respuesta_json({"otro": 1})):
        estado, _, pagina = pedir(puerto, "POST", f"/tema/{tid}/prompt", cabeceras=lejos)
    assert estado == 400 and "No se pudo generar el prompt" in pagina and db.tema(tid)["prompt_tutor"].startswith("Otro prompt.")

    # En inglés
    assert enviar("/ajustes/idioma", idioma="en")[0] == 303
    pagina = ver(f"/tema/{tid}")[2]
    assert "Generate PDF" in pagina and "Tutor prompt" in pagina and "Copy" in pagina and "Generar" not in pagina
    assert "Where the topic PDFs are saved" in ver("/ajustes")[2]
    malo = enviar("/ajustes/descargas", carpeta=str(descargas / "no-existe"))
    assert malo[0] == 400 and "That folder does not exist." in malo[1]
    assert enviar("/ajustes/idioma", idioma="es")[0] == 303

    # Borrar: las clases se quedan sin tema; el PDF y la nota no se tocan
    assert enviar(f"/tema/{tid}/borrar") == (303, f"/panel?asignatura={asig}") and db.tema(tid) is None
    assert db.grabacion(uno)["tema_id"] is None and db.grabacion(uno)["titulo"] == "Primera"
    assert ver(f"/tema/{tid}")[0] == 404
    assert db.tema(ajeno) is not None  # el de otra asignatura no se toca


def probar_fase41(ver, enviar):
    """Quitar ruido y borrar frases y voces, sobre una grabación propia que se borra al final."""
    id_ = pipeline.crear_grabacion(silencio(config.DATA_DIR / "c.wav"), "Ruido", "2026-12-05", "Bucles", None,
                                   mover=True)
    filas = [{"etiqueta": e, "nombre": n, "rol": r, "color": "pizarra"} for e, n, r in
             [("A", "Profesor", "profesor"), ("B", "Eva", "alumno"), ("DESCONOCIDO", "Desconocido", "otro")]]
    db.guardar_transcripcion(id_, filas, [
        {"hablante": h, "inicio_s": i * 10, "fin_s": i * 10 + 2, "texto": t} for i, (h, t) in enumerate([
            ("A", "Hoy vemos bucles."), ("DESCONOCIDO", "Gracias."), ("B", "No, no, no."),
            ("DESCONOCIDO", "Frase rara."), ("DESCONOCIDO", "Otra rara."), ("A", "Fin.")])])
    voz = {h["etiqueta"]: h["id"] for h in db.hablantes(id_)}
    ids = [s["id"] for s in db.segmentos(id_)]
    textos = lambda: [s["texto"] for s in db.segmentos(id_)]
    nota = lambda: (config.DATA_DIR / db.grabacion(id_)["nota_path"]).read_text(encoding="utf-8")

    # En marcha no se toca nada
    for ruta in (f"/grabacion/{id_}/limpiar", f"/segmento/{ids[0]}/borrar", f"/hablante/{voz['B']}/borrar"):
        assert enviar(ruta)[0] == 409, ruta
    assert len(textos()) == 6
    db.actualizar_grabacion(id_, estado="listo", resumen_md="## Resumen\nx")
    pagina = ver(f"/grabacion/{id_}")[2]
    assert f'action="/grabacion/{id_}/limpiar"' in pagina and "no se pueden recuperar): 1." in pagina
    assert pagina.count('formaction="/segmento/') == 6 and pagina.count("Borrar voz</button>") == 3
    assert "con todas sus frases (3)" in pagina and 'data-fin="2.0"' in pagina and 'id="silencios"' in pagina
    assert "Posible ruido ·" not in pagina

    # Quitar ruido: fuera "Gracias.", el resto sin voz queda dudoso y se regenera como siempre
    assert enviar(f"/grabacion/{id_}/limpiar") == (303, f"/grabacion/{id_}")
    assert db.grabacion(id_)["estado"] == "en_cola"
    assert textos() == ["Hoy vemos bucles.", "No, no, no.", "Frase rara.", "Otra rara.", "Fin."]
    assert [s["dudosa"] for s in db.segmentos(id_)] == [0, 0, 1, 1, 0]
    assert enviar(f"/grabacion/{id_}/limpiar")[0] == 409
    db.actualizar_grabacion(id_, estado="listo")
    pagina = ver(f"/grabacion/{id_}")[2]
    assert "Posible ruido ·" in pagina and 'class="turno plegado c-ocre ruido"' not in pagina
    assert 'class="turno plegado c-pizarra ruido"' in pagina and "/limpiar" not in pagina  # ya no queda nada

    # Corregir una dudosa la recupera; guardar sin cambiar nada, no
    assert enviar(f"/segmento/{ids[3]}", texto="Frase rara.")[0] == 303 and db.segmento(ids[3])["dudosa"] == 1
    assert enviar(f"/segmento/{ids[3]}", texto="Frase buena.")[0] == 303 and db.segmento(ids[3])["dudosa"] == 0
    assert "Frase buena." in nota() and "Otra rara." not in nota()
    assert enviar(f"/segmento/{ids[4]}", texto="Otra rara.", hablante_id=voz["A"])[0] == 303
    assert db.segmento(ids[4])["dudosa"] == 0 and "Otra rara." in nota()

    # Borrar una frase: se vuelve a la de al lado; si su voz queda vacía, desaparece
    assert enviar(f"/segmento/{ids[2]}/borrar") == (303, f"/grabacion/{id_}#s{ids[3]}")
    assert db.hablante(voz["B"]) is None and "No, no, no." not in nota()
    assert enviar(f"/segmento/{ids[2]}/borrar")[0] == 404
    assert enviar(f"/segmento/{ids[5]}/borrar") == (303, f"/grabacion/{id_}#s{ids[4]}")  # la última: la anterior

    # Borrar una voz entera con sus frases; nunca se queda la grabación sin frases
    assert enviar(f"/hablante/{voz['DESCONOCIDO']}/borrar") == (303, f"/grabacion/{id_}#hablantes")
    assert db.hablante(voz["DESCONOCIDO"]) is None and textos() == ["Hoy vemos bucles.", "Otra rara."]
    assert "Frase buena." not in nota()
    assert enviar(f"/hablante/{voz['A']}/borrar")[0] == 400 and len(textos()) == 2
    assert enviar(f"/segmento/{ids[0]}/borrar")[0] == 303
    assert enviar(f"/segmento/{ids[4]}/borrar")[0] == 400 and textos() == ["Otra rara."]

    # "Quitar ruido" que lo borraría todo: error y no cambia ni el estado
    db.editar_texto(ids[4], "y y y")
    assert enviar(f"/grabacion/{id_}/limpiar")[0] == 400
    assert db.grabacion(id_)["estado"] == "listo" and textos() == ["y y y"]
    materia = db.grabacion(id_)["asignatura_id"]
    assert enviar(f"/asignatura/{materia}/borrar")[0] == 303


def probar_aviso_y_retranscribir(ver, enviar):
    """Bucles en "Quitar ruido", "No es el profesor" y "Volver a transcribir", sobre una grabación propia."""
    id_ = pipeline.crear_grabacion(silencio(config.DATA_DIR / "d.wav"), "Bucles", "2026-12-05", "Verde", None,
                                   mover=True)
    pagina = ver(f"/grabacion/{id_}")[2]
    assert "/retranscribir" not in pagina
    filas = [{"etiqueta": e, "nombre": n, "rol": r, "color": "pizarra"} for e, n, r in
             [("A", "Profesor", "profesor"), ("B", "Eva", "alumno")]]
    db.guardar_transcripcion(id_, filas, [
        {"hablante": h, "inicio_s": i, "fin_s": f, "texto": t} for h, i, f, t in [
            ("A", 0, 60, "Hoy vemos bucles."), ("B", 60, 90, "Mi pregunta larga."), ("A", 90, 91, "¿Y el verde?"),
            ("B", 92, 93, "¿Y el verde?"), ("A", 94, 99, "¿Y el verde?")]])
    voz = {h["etiqueta"]: h["id"] for h in db.hablantes(id_)}
    descartar = f"/hablante/{voz['B']}/descartar-aviso"
    assert enviar(descartar)[0] == 409 and enviar(f"/grabacion/{id_}/retranscribir")[0] == 409   # en cola
    db.actualizar_grabacion(id_, estado="listo", resumen_md="## Resumen\nx")

    # El aviso se puede descartar y no vuelve
    pagina = ver(f"/grabacion/{id_}")[2]
    assert "¿Es también el profesor?" in pagina and f'action="{descartar}"' in pagina and 'class="contador"' in pagina
    assert enviar(descartar) == (303, f"/grabacion/{id_}#hablantes") and db.hablante(voz["B"])["aviso_descartado"] == 1
    pagina = ver(f"/grabacion/{id_}")[2]
    assert "¿Es también el profesor?" not in pagina and 'class="contador"' not in pagina
    assert enviar("/hablante/999999/descartar-aviso")[0] == 404

    # "Quitar ruido" también deshace los bucles: queda la primera, que dura hasta el final
    assert "no se pueden recuperar): 2." in pagina
    assert enviar(f"/grabacion/{id_}/limpiar")[0] == 303
    assert [(s["inicio_s"], s["fin_s"]) for s in db.segmentos(id_)] == [(0, 60), (60, 90), (90, 99)]
    db.actualizar_grabacion(id_, estado="listo")

    # Volver a transcribir: sin audio no se borra nada; con audio, fuera frases y voces y a la cola (una vez)
    ruta = f"/grabacion/{id_}/retranscribir"
    g = db.grabacion(id_)
    audio = config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}"
    audio.rename(audio.with_suffix(".no"))
    assert enviar(ruta)[0] == 400 and len(db.segmentos(id_)) == 3 and db.grabacion(id_)["estado"] == "listo"
    audio.with_suffix(".no").rename(audio)
    assert f'action="{ruta}"' in ver(f"/grabacion/{id_}")[2]
    db.actualizar_grabacion(id_, estado="error", error="fallo")                                # también desde error
    assert enviar(ruta) == (303, f"/grabacion/{id_}")
    assert (db.grabacion(id_)["estado"], db.grabacion(id_)["error"]) == ("en_cola", None)
    assert db.segmentos(id_) == [] and db.hablantes(id_) == [] and audio.is_file()
    assert enviar(ruta)[0] == 409 and enviar("/grabacion/999/retranscribir")[0] == 404
    db.actualizar_grabacion(id_, estado="listo")

    # "Otra muestra" solo sale cuando la voz tiene más de los 3 fragmentos que suenan de una vez
    for frases, botones in ((3, 0), (4, 1)):
        with db.conectar() as con:
            db.borrar_transcripcion(con, id_)
        db.guardar_transcripcion(id_, filas[:1], [{"hablante": "A", "inicio_s": i, "fin_s": i + 1, "texto": "Hola."}
                                                  for i in range(frases)])
        pagina = ver(f"/grabacion/{id_}")[2]
        assert pagina.count("data-otra") == botones and pagina.count("data-fragmentos") == 1
    assert enviar(f"/asignatura/{g['asignatura_id']}/borrar")[0] == 303


def probar_red(puerto, sesion, ver):
    """Acceso desde la red: cerrado de fábrica, solo se abre desde este PC y se cierra solo si el PC deja de avisar."""
    lejos = {**sesion, "Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": "192.168.1.50",
             "Accept-Language": "es"}
    aqui = {**sesion, "Content-Type": "application/x-www-form-urlencoded"}
    hora = [1000.0]
    red.reloj = lambda: hora[0]
    red.cerrar()
    try:
        # Cerrada: nada pasa desde fuera (ni con sesión válida, ni /static, ni /healthz), y el 403 no cuenta nada
        for ruta in ("/healthz", "/static/style.css", "/login", "/inicio", "/api/red", "/manifest.webmanifest"):
            estado, cabeceras, texto = pedir(puerto, "GET", ruta, cabeceras=lejos)
            assert (estado, texto) == (403, "Acceso desde la red cerrado"), ruta
            assert cabeceras["content-type"].startswith("text/plain") and "set-cookie" not in cabeceras
        assert pedir(puerto, "GET", "/healthz", cabeceras={"X-Forwarded-For": "192.168.1.50"})[2] == "Network access is closed"
        assert pedir(puerto, "POST", "/red", urlencode({"estado": "abrir"}), lejos)[0] == 403 and not red.abierta()
        assert pedir(puerto, "POST", "/api/latido", cabeceras=lejos)[0] == 403
        assert pedir(puerto, "GET", "/healthz", cabeceras=sesion)[2] == "ok"  # el PC sigue entrando

        # Abrir y cerrar solo desde el PC
        assert ver("/api/red")[2] == '{"abierta":false,"direccion":null}'
        assert pedir(puerto, "POST", "/red", urlencode({"estado": "raro"}), aqui)[0] == 400 and not red.abierta()
        estado, cabeceras, _ = pedir(puerto, "POST", "/red", urlencode({"estado": "abrir", "volver": "/api/red"}), aqui)
        assert (estado, cabeceras["location"]) == (303, "/api/red") and red.abierta()
        assert '"abierta":true' in ver("/api/red")[2]
        assert pedir(puerto, "GET", "/healthz", cabeceras=lejos)[2] == "ok"
        assert '"direccion":null' in pedir(puerto, "GET", "/api/red", cabeceras=lejos)[2]  # la dirección, solo en el PC
        r = pedir(puerto, "POST", "/red", urlencode({"estado": "cerrar"}), lejos)
        assert r[0] == 403 and "propio PC" in r[2] and red.abierta()  # el móvil no se cierra ni se abre la puerta

        # Se cierra sola a los 2 min sin latido del PC; el de otro aparato no cuenta
        hora[0] += red.TIEMPO_LATIDO_S - 20
        assert pedir(puerto, "POST", "/api/latido", cabeceras=lejos)[0] == 200
        hora[0] += 30
        assert not red.abierta() and pedir(puerto, "GET", "/healthz", cabeceras=lejos)[0] == 403
        red.abrir()
        hora[0] += red.TIEMPO_LATIDO_S - 20
        assert '"abierta":true' in pedir(puerto, "POST", "/api/latido", cabeceras=sesion)[2]
        hora[0] += 100
        assert red.abierta()  # el latido del PC la mantuvo
        assert pedir(puerto, "POST", "/red", urlencode({"estado": "cerrar"}), aqui)[0] == 303 and not red.abierta()
        assert pedir(puerto, "POST", "/api/latido", cabeceras=sesion)[2].startswith('{"abierta":false')
        assert not red.abierta()  # un latido no abre

        # La barra y Ajustes: el interruptor solo sale en el PC; el manifiesto es público (sin cookies) y apunta a iconos reales
        pagina = ver("/ajustes")[2]
        assert pagina.count("data-red>") == 2 and "Red cerrada" in pagina and 'name="estado" value="abrir"' in pagina
        assert "http://" not in re.sub(r"https?://(aistudio|localhost)\S*", "", pagina.split("Acceso desde la red", 1)[1].split("</form>")[0])
        red.abrir()
        pagina = ver("/ajustes")[2]
        assert "Red abierta" in pagina and re.search(r"<strong>http://[\d.]+:\d+</strong>", pagina)
        lejana = pedir(puerto, "GET", "/ajustes", cabeceras=lejos)[2]
        assert "data-red" not in lejana and "Solo se puede cambiar desde el propio PC." in lejana
        assert 'name="estado"' not in lejana and "<strong></strong>" not in lejana
        red.cerrar()
        r = pedir(puerto, "GET", "/manifest.webmanifest")
        assert r[0] == 200 and r[1]["content-type"].startswith("application/manifest+json")
        manifiesto = json.loads(r[2])
        assert manifiesto["start_url"] == "/inicio" and manifiesto["display"] == "standalone"
        for icono in manifiesto["icons"]:
            assert pedir(puerto, "GET", icono["src"], codificacion="latin-1")[0] == 200
        assert 'rel="manifest"' in ver("/ajustes")[2]
    finally:
        red.reloj = time.monotonic
        red.abrir()


def probar_gemini(puerto, sesion, ver, enviar):
    """Ajustes de Gemini: la clave solo se escribe desde este PC y no vuelve a salir; aviso y reintento en la clase."""
    clave = "clave-falsa-" + secrets.token_hex(8)
    # uvicorn toma la IP de X-Forwarded-For solo si quien conecta es 127.0.0.1: así se finge otro aparato
    lejos = {**sesion, "Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": "192.168.1.50"}
    lista = {"models": [{"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-9-pro", "supportedGenerationMethods": ["generateContent"]}]}
    for ip, local in (("127.0.0.1", True), ("::1", True), ("127.5.5.5", True), ("192.168.1.5", False),
                      ("100.64.0.1", False), ("no-es-ip", False)):
        assert web._es_este_pc(type("P", (), {"client": type("C", (), {"host": ip})})) is local, ip
    vistas = []

    def mirar(respuesta):
        vistas.append(respuesta[2] if len(respuesta) == 3 else respuesta[1])
        return respuesta

    assert 'type="password"' in mirar(ver("/ajustes"))[2]
    desde_fuera = pedir(puerto, "GET", "/ajustes", cabeceras=lejos)[2]
    assert 'type="password"' not in desde_fuera and "localhost:8001/ajustes" in desde_fuera
    r = mirar(pedir(puerto, "POST", "/ajustes/gemini", urlencode({"usar": "si", "clave1": clave}), lejos))
    assert r[0] == 403 and db.ajustes() == {}
    assert enviar("/ajustes/gemini", usar="si", clave1="con espacios")[0] == 400 and db.ajustes() == {}

    with google_falso(lista):
        r = mirar(pedir(puerto, "POST", "/ajustes/gemini", urlencode({"usar": "si", "clave1": f"  {clave} "}),
                        {**sesion, "Content-Type": "application/x-www-form-urlencoded"}))
    assert r[0] == 200 and "Clave principal válida" in r[2] and "gemini-9-pro" in r[2]
    a = db.ajustes()
    assert (a["gemini_activo"], a["gemini_clave_1"], a["gemini_modelo"]) == ("1", clave, "gemini-flash-latest")
    pagina = mirar(ver("/ajustes"))[2]
    assert "Guardada" in pagina and 'formaction="/ajustes/gemini/quitar"' in pagina

    # Sin escribir claves, lo demás se puede cambiar desde cualquier aparato; un modelo que no está en la lista, no
    assert pedir(puerto, "POST", "/ajustes/gemini", urlencode({"usar": "si", "modelo": "gemini-9-pro"}), lejos)[0] == 303
    assert enviar("/ajustes/gemini", usar="si", modelo="inventado")[0] == 303
    assert db.ajustes()["gemini_modelo"] == "gemini-9-pro" and db.ajustes()["gemini_clave_1"] == clave
    with google_falso(error_http(403, f"la clave {clave} no vale")):
        r = mirar(pedir(puerto, "POST", "/ajustes/gemini/probar", urlencode({"cual": "1"}), lejos))
    assert "no ha funcionado: error 403 de Google: la clave … no vale" in r[2]
    assert enviar("/ajustes/gemini/probar", cual="2")[0] == 400 and enviar("/ajustes/gemini/quitar", cual="9")[0] == 400

    # En la clase: el aviso, de dónde sale el resumen y el botón de reintentar (solo con Gemini activado)
    id_ = pipeline.crear_grabacion(silencio(config.DATA_DIR / "g.wav"), "Gemini", "2026-12-05", "Clase G", None,
                                   mover=True)
    db.actualizar_grabacion(id_, estado="listo", resumen_md="## Resumen\nx", resumen_origen="ollama:modelo-local",
                            resumen_aviso="clave principal: error 429 de Google: sin cupo")
    pagina = mirar(ver(f"/grabacion/{id_}"))[2]
    assert "No se pudo corregir ni resumir con Google (clave principal: error 429" in pagina
    assert "Reintentar con Google" in pagina and "corregirá además" in pagina
    assert "en este PC con Ollama (modelo-local)" in pagina
    assert enviar(f"/grabacion/{id_}/regenerar") == (303, f"/grabacion/{id_}")
    db.actualizar_grabacion(id_, estado="listo")
    assert enviar("/ajustes/gemini", usar="no")[0] == 303 and "gemini_activo" not in db.ajustes()
    pagina = ver(f"/grabacion/{id_}")[2]
    assert "No se pudo corregir" in pagina and "Reintentar con Google" not in pagina and "corregirá además" not in pagina

    # Una frase corregida por Gemini lleva marca y se puede devolver a lo que oyó Whisper
    db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Profe", "rol": "profesor", "color": "bambu"},
                                   {"etiqueta": "B", "nombre": "Ana", "rol": "alumno", "color": "cielo"},
                                   {"etiqueta": "C", "nombre": "Raro", "rol": "otro", "color": "cielo"}],
                             [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": "La tabla <virtual>."},
                              {"hablante": "A", "inicio_s": 5, "fin_s": 6, "texto": "Sí."},
                              {"hablante": "B", "inicio_s": 6, "fin_s": 10, "texto": "Una pregunta."},
                              {"hablante": "C", "inicio_s": 10, "fin_s": 11, "texto": "Eh."}])
    frase, voz_mal, pregunta, sola = (s["id"] for s in db.segmentos(id_))
    ana = db.segmento(pregunta)["hablante_id"]
    ruta = f"/segmento/{frase}/original"
    assert enviar(ruta)[0] == 400 and ruta not in ver(f"/grabacion/{id_}")[2]
    db.guardar_de_gemini(id_, {frase: "El aula virtual."}, {"resumen_origen": "gemini:gemini-9-flash", "resumen_aviso": None},
                         {voz_mal: ana, sola: ana})
    assert not [s for s in db.segmentos(id_) if s["hablante_id"] != ana and s["id"] == sola]  # la voz C se queda sin frases
    estado, _, pagina = ver(f"/grabacion/{id_}")
    assert estado == 200
    assert 'class="corregida" title="Corregida por Gemini. Original: La tabla &lt;virtual&gt;."' in pagina
    assert 'class="corregida" title="Voz cambiada por Gemini; antes: Profe"' in pagina
    assert "Voz original: Profe" in pagina and f'formaction="/segmento/{voz_mal}/original"' in pagina
    assert f'formaction="{ruta}"' in pagina and "Gemini cambió 3 frases (texto o voz)" in pagina
    assert pagina.count('class="corregida"') == 3 and f'formaction="/segmento/{pregunta}/original"' not in pagina
    db.actualizar_grabacion(id_, estado="en_cola")
    assert enviar(ruta)[0] == 409
    db.actualizar_grabacion(id_, estado="listo")
    assert enviar(ruta) == (303, f"/grabacion/{id_}#s{frase}")
    assert db.segmentos(id_)[0]["texto"] == "La tabla <virtual>." and db.segmentos(id_)[0]["corregida"] == "mano"
    assert "La tabla <virtual>." in (config.DATA_DIR / db.grabacion(id_)["nota_path"]).read_text(encoding="utf-8")
    pagina = ver(f"/grabacion/{id_}")[2]
    assert pagina.count('class="corregida"') == 2 and ruta not in pagina  # las de voz siguen
    assert enviar(f"/segmento/{voz_mal}/original") == (303, f"/grabacion/{id_}#s{voz_mal}")
    assert db.segmento(voz_mal)["hablante_id"] != ana
    assert enviar(f"/segmento/{sola}/original")[0] == 303 and db.segmento(sola)["hablante_id"] != ana
    pagina = ver(f"/grabacion/{id_}")[2]
    assert 'class="corregida"' not in pagina and "Voz original" not in pagina
    assert enviar(f"/segmento/{voz_mal}/original")[0] == 400
    assert enviar("/segmento/999999/original")[0] == 404

    assert enviar("/ajustes/gemini/quitar", cual="1") == (303, "/ajustes?guardado=1")
    assert "gemini_clave_1" not in db.ajustes()
    assert vistas and not any(clave in texto for texto in vistas)
    assert enviar(f"/asignatura/{db.grabacion(id_)['asignatura_id']}/borrar")[0] == 303


def _texto_visible(pagina: str, datos: list[str]) -> tuple[str, str]:
    """(la página sin scripts ni estilos, solo el texto) sin los datos del usuario, que no se traducen."""
    sin_scripts = re.sub(r"<(script|style)\b.*?</\1>", "", pagina, flags=re.S)
    for d in sorted(datos, key=len, reverse=True):
        sin_scripts = sin_scripts.replace(html.escape(d), "").replace(d, "")
    # Rutas, clases y nombres de campo son código, no interfaz: solo quedan los textos y title, aria-label, placeholder...
    sin_codigo = re.sub(r'\b(?:href|action|formaction|src|id|class|name|for|value|type|form|role|data-[a-z-]+)="[^"]*"', "",
                        sin_scripts)
    return sin_codigo, re.sub(r"<[^>]*>", " ", sin_scripts)


def probar_ingles(puerto, sesion, ver, enviar):
    """Interfaz en inglés: ningún texto de la interfaz queda en español, y al volver al español todo sigue igual."""
    assert enviar("/ajustes/idioma", idioma="fr")[0] == 400 and "idioma" not in db.ajustes()
    assert "Idioma de la interfaz" in ver("/ajustes")[2] and '<html lang="es"' in ver("/ajustes")[2]
    assert enviar("/ajustes/idioma", idioma="en") == (303, "/ajustes?guardado=1") and db.ajustes()["idioma"] == "en"
    assert enviar("/ajustes/idioma", idioma="fr") == (400, "Invalid language.")
    # El idioma del resumen es otro ajuste, independiente del de la interfaz
    assert enviar("/ajustes/idioma-resumen", idioma_resumen="fr")[0] == 400 and "idioma_resumen" not in db.ajustes()
    assert 'name="idioma_resumen" value="es" checked' in ver("/ajustes")[2]
    assert enviar("/ajustes/idioma-resumen", idioma_resumen="en") == (303, "/ajustes?guardado=1")
    assert db.ajustes()["idioma_resumen"] == "en" and db.ajustes()["idioma"] == "en"
    assert 'name="idioma_resumen" value="en" checked' in ver("/ajustes")[2] and "Summary language" in ver("/ajustes")[2]
    assert enviar("/ajustes/idioma-resumen", idioma_resumen="es") == (303, "/ajustes?guardado=1")

    id_ = pipeline.crear_grabacion(silencio(config.DATA_DIR / "en.wav"), "Networks", "2026-12-05", "DHCP basics", None,
                                   mover=True)
    db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Teacher", "rol": "profesor", "color": "bambu"},
                                   {"etiqueta": "B", "nombre": "Ana", "rol": "alumno", "color": "cielo"}],
                             [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": "Today we talk about DHCP."},
                              {"hablante": "B", "inicio_s": 5, "fin_s": 9, "texto": "Is it the same as DNS?"},
                              {"hablante": "A", "inicio_s": 20, "fin_s": 21, "texto": "hmm", "dudosa": 1}])
    db.actualizar_grabacion(id_, estado="listo", resumen_md="## Summary\nDHCP leases.", resumen_origen="ollama:m",
                            resumen_aviso="clave principal: error 429 de Google: quota; clave de respaldo: no hay conexión con Google")
    asignatura = db.grabacion(id_)["asignatura_id"]
    assert enviar(f"/asignatura/{asignatura}", nombre="Networks", color="musgo", idioma="en", vocabulario="",
                  grupo="nuevo", nuevo_grupo="Studies")[0] == 303
    grupo = db.asignatura_por_id(asignatura)["grupo_id"]
    # Lo que escribe el usuario no se traduce: se quita antes de buscar español
    datos = [a["nombre"] for a in db.asignaturas()] + [g["nombre"] for g in db.grupos()] \
        + [g["titulo"] for g in db.listar() if g["titulo"]] + [h["nombre"] for g in db.listar() for h in db.hablantes(g["id"])] \
        + [s["texto"] for g in db.listar() for s in db.segmentos(g["id"])]
    claves = [k for k, v in EN.items() if k != v and len(k) >= 5 and "{}" not in k and "<" not in k and k != "Español"]  # el selector de idioma lleva cada idioma con su nombre
    paginas = ["/inicio", "/asignaturas", "/panel", f"/panel?asignatura={asignatura}", f"/panel?grupo={grupo}",
               "/buscar", "/buscar?q=DHCP", "/buscar?q=zzz", "/subir", "/ajustes", f"/grabacion/{id_}",
               f"/asignatura/{asignatura}", f"/grupo/{grupo}"]
    for ruta in paginas:
        estado, _, pagina = ver(ruta)
        assert estado == 200 and '<html lang="en"' in pagina, ruta
        con_atributos, texto = _texto_visible(pagina, datos)
        for es in claves:
            assert es not in con_atributos and html.escape(es) not in con_atributos, (ruta, es)
        sin_selector = con_atributos.replace("Español", "")  # cada idioma, con su nombre
        assert not re.search(r"[áéíóúñ¿¡]", sin_selector), (ruta, re.search(r".{30}[áéíóúñ¿¡].{30}", sin_selector))
        assert not re.search(r"\b(para|una|los|las|del|sus|con|por|aún|todavía|clase|clases|asignatura)\b", texto), \
            (ruta, re.search(r".{30}\b(para|una|los|las|del|sus|con|por|aún|todavía|clase|clases|asignatura)\b.{30}", texto))
    login = pedir(puerto, "GET", "/login")[2]
    assert '<html lang="en"' in login and "Log in" in login and "Contraseña" not in login
    assert "Wrong password." in pedir(puerto, "POST", "/login", urlencode({"password": "mala"}),
                                      {"Content-Type": "application/x-www-form-urlencoded"})[2]

    # Cosas concretas
    pagina = ver(f"/grabacion/{id_}")[2]
    assert "Summary" in pagina and "Transcript" in pagina and "Speakers" in pagina and "Teacher" in pagina
    assert '<div lang="es">' in pagina  # el resumen lleva el idioma en que se escribió
    # Cabecera de la clase: lápiz junto al título y un solo menú «Rehacer» con las acciones que vuelven a generar
    assert 'aria-label="Change the title"' in pagina and 'title="Change the title"' in pagina
    assert "Redo" in pagina and "Regenerate summary" in pagina and "Transcribe again" in pagina
    assert ">Title</summary>" not in pagina and pagina.index("Redo") < pagina.index("Regenerate summary")
    assert "It could not be corrected or summarized with Google (primary key: Google error 429: quota; backup key: no " \
           "connection to Google); summary made locally." in pagina
    assert ">Dic<" not in ver("/inicio")[2] and ">Dec<" in ver("/inicio")[2] and "5 Dec 2026" in ver("/panel")[2]
    assert "December 2026" in ver("/panel")[2] and ">M</span>" in ver("/inicio")[2]
    textos = json.loads(re.search(r'<script id="i18n" type="application/json">(.*?)</script>', ver("/subir")[2]).group(1))
    assert textos["idioma"] == "en" and textos["meses"][11] == "December" and textos["dias"] == "MTWTFSS"
    assert textos["textos"]["Hoy"] == "Today" and "Loading…" in ver("/subir")[2]
    assert all(textos["textos"].get(c, c) != c or c in IGUALES for c in i18n.claves_js(config.RAIZ / "bamboo" / "static"))
    # Errores guardados en la base y mensajes del servidor
    db.actualizar_grabacion(id_, estado="error", error="No se ha detectado voz en el audio.")
    assert "No speech was detected in the audio." in ver(f"/grabacion/{id_}")[2]
    assert json.loads(ver(f"/api/grabacion/{id_}/estado")[2])["error"] == "No speech was detected in the audio."
    assert json.loads(ver("/api/recientes")[2])[0]["error"] == "No speech was detected in the audio."
    assert enviar(f"/grabacion/{id_}/titulo", titulo=" ") == (400, "The title cannot be empty.")
    assert ver("/grabacion/999999")[2] == '{"detail":"That recording does not exist."}'
    db.actualizar_grabacion(id_, estado="listo", error=None)

    # De vuelta al español: todo como antes (el resto de pruebas lo comprueba)
    assert enviar("/ajustes/idioma", idioma="es") == (303, "/ajustes?guardado=1")
    pagina = ver("/ajustes?guardado=1")[2]
    assert '<html lang="es"' in pagina and "Guardado." in pagina and "Idioma de la interfaz" in pagina
    assert "Resumen" in ver(f"/grabacion/{id_}")[2] and "Teacher" in ver(f"/grabacion/{id_}")[2]  # el contenido no cambia


def probar_fase4(puerto, sesion, ver, enviar):
    formulario = {**sesion, "Content-Type": "application/x-www-form-urlencoded"}
    """Tema, título, descarga, regenerar/reintentar, ajustes de asignatura y grupo, y borrar."""
    db.asignatura("Sin grupo B"), db.asignatura("Sin grupo C")  # varias sin grupo: la barra lateral las ordena
    # Tema: cookie en este navegador; 'volver' no puede llevar a otra web
    estado, cabeceras, _ = pedir(puerto, "POST", "/tema", urlencode({"tema": "oscuro", "volver": "/panel?x=1"}),
                                 {**sesion, "Content-Type": "application/x-www-form-urlencoded"})
    assert (estado, cabeceras["location"]) == (303, "/panel?x=1") and "bamboo_tema=oscuro" in cabeceras["set-cookie"]
    con_tema = {"Cookie": sesion["Cookie"] + "; bamboo_tema=oscuro"}
    assert '<html lang="es" data-tema="oscuro">' in pedir(puerto, "GET", "/panel", cabeceras=con_tema)[2]
    assert '<html lang="es">' in ver("/panel")[2] and 'value="auto"' not in ver("/panel")[2]  # sin "Auto"
    for malo in ("//otra.web", "https://otra.web", "/\\otra.web"):
        assert enviar("/tema", tema="claro", volver=malo) == (303, "/panel")
    assert '<html lang="es">' in pedir(puerto, "GET", "/panel", cabeceras={**sesion, "Cookie": sesion["Cookie"] + "; bamboo_tema=<x>"})[2]

    # Cabecera de la clase en español y el menú «Rehacer»: reintentar (en error) o regenerar (listo), y volver a transcribir
    pagina = ver("/grabacion/1")[2]
    assert 'aria-label="Cambiar el título"' in pagina and "Rehacer" in pagina
    assert pagina.count('action="/grabacion/1/regenerar"') == 1 and ">Título</summary>" not in pagina
    assert 'class="secundaria compacto"' in pagina and 'title="Descargar .md"' in pagina and 'aria-label="Descargar .md"' in pagina

    # La carpeta «Clases» de la asignatura se propone sola (sin guardarla) y los enlaces automáticos se explican
    vault_prueba = config.DATA_DIR / "vault-prueba"
    nombre_asig = "Redes de Prueba"
    asig = db.asignatura(nombre_asig)["id"]
    clases = f"04-Knowledge/ASIR/{nombre_asig}/Clases"
    for carpeta in (clases, "04-Knowledge/ASIR/Otra/Clases"):
        (vault_prueba / carpeta).mkdir(parents=True)
    config.VAULT_DIR = vault_prueba
    try:
        pagina = ver(f"/asignatura/{asig}")[2]
        assert f"ASIR › {nombre_asig} › Clases" in pagina and "Sugerida porque se llama como la asignatura" in pagina
        assert f'value="{clases}" checked' in pagina and db.asignatura_por_id(asig)["carpeta_vault"] == ""
        assert "Cada clase enlaza sola con la nota de cada carpeta de arriba" in pagina
        assert enviar(f"/asignatura/{asig}", nombre=nombre_asig, color="musgo", idioma="es", vocabulario="", grupo="",
                      carpeta=clases)[0] == 303
        assert db.asignatura_por_id(asig)["carpeta_vault"] == clases
        assert "Sugerida porque" not in ver(f"/asignatura/{asig}")[2]
    finally:
        enviar(f"/asignatura/{asig}/borrar")
        config.VAULT_DIR = None
        shutil.rmtree(vault_prueba)

    # Título a mano: ya no lo cambia el resumen
    assert enviar("/grabacion/1/titulo", titulo="  Tema  3: <redes> ") == (303, "/grabacion/1")
    g = db.grabacion(1)
    assert (g["titulo"], g["titulo_auto"]) == ("Tema 3: <redes>", 0) and "# Tema 3: <redes>" in \
        (config.DATA_DIR / g["nota_path"]).read_text(encoding="utf-8")
    assert enviar("/grabacion/1/titulo", titulo="  ")[0] == 400
    estado, cabeceras, cuerpo = ver("/grabacion/1/nota.md")
    assert estado == 200 and "attachment" in cabeceras["content-disposition"] and "# Tema 3" in cuerpo
    assert ver("/grabacion/999/nota.md")[0] == 404

    # Regenerar (desde listo) y reintentar (desde error); dos clics no la encolan dos veces
    pagina = ver("/grabacion/1")[2]
    assert "/grabacion/1/regenerar" in pagina and "/grabacion/1/reintentar" not in pagina
    assert enviar("/grabacion/1/reintentar")[0] == 409
    assert enviar("/grabacion/1/regenerar") == (303, "/grabacion/1") and db.grabacion(1)["estado"] == "en_cola"
    assert enviar("/grabacion/1/regenerar")[0] == 409
    assert enviar("/grabacion/1/borrar")[0] == 409                      # en cola: no se borra
    db.actualizar_grabacion(1, estado="error", error="fallo")
    assert "/grabacion/1/reintentar" in ver("/grabacion/1")[2]
    assert enviar("/grabacion/1/reintentar")[0] == 303
    assert (db.grabacion(1)["estado"], db.grabacion(1)["error"]) == ("en_cola", None)
    db.actualizar_grabacion(1, estado="listo")

    # Ajustes de la asignatura: color solo verde, grupo nuevo, sin vault no hay carpeta ni enlaces
    a = db.grabacion(1)["asignatura_id"]
    pagina = ver(f"/asignatura/{a}")[2]
    assert pagina.count('type="radio" name="color"') == len(config.VERDES) and "No se encuentra el vault" in pagina
    base = {"nombre": "Redes", "color": "musgo", "idioma": "ca", "vocabulario": " Oleg,  DHCP "}
    estado, texto = enviar(f"/asignatura/{a}", **{**base, "color": "frambuesa"})
    assert estado == 400 and "Color no válido" in texto and 'value="Redes"' in texto  # vuelve con lo escrito
    assert enviar(f"/asignatura/{a}", **{**base, "enlaces": "ASIR"})[0] == 400        # sin vault no se enlaza
    assert enviar(f"/asignatura/{a}", **{**base, "grupo": "nuevo"})[0] == 400
    assert enviar(f"/asignatura/{a}", **{**base, "grupo": "999"})[0] == 400
    assert enviar(f"/asignatura/{a}", **{**base, "grupo": "nuevo", "nuevo_grupo": " ASIR "}) == \
        (303, f"/asignatura/{a}?guardado=1")
    m = db.asignatura_por_id(a)
    assert (m["nombre"], m["color"], m["idioma"], m["vocabulario"], m["grupo"]) == ("Redes", "musgo", "ca", "Oleg, DHCP", "ASIR")
    assert "Guardado." in ver(f"/asignatura/{a}?guardado=1")[2]
    panel = ver("/panel")[2]
    asignaturas = ver("/asignaturas")[2]
    assert f'href="/grupo/{m["grupo_id"]}"' in asignaturas and f'href="/asignatura/{a}"' in asignaturas
    assert "c-musgo" in asignaturas and "Sin grupo" in asignaturas and 'class="menu-asignaturas' not in panel
    assert 'href="/grabacion/1"' in ver(f"/panel?grupo={m['grupo_id']}")[2]
    assert f'class="engranaje" href="/asignatura/{a}"' in ver(f"/panel?asignatura={a}")[2]
    assert f'class="engranaje" href="/grupo/{m["grupo_id"]}"' in ver(f"/panel?grupo={m['grupo_id']}")[2]
    subir = ver("/subir")[2]
    assert '<p class="grupo-opciones">ASIR</p>' in subir and "<select" not in subir             # menús propios
    assert '"Redes": "ca"' in subir                                                      # idioma de cada asignatura
    assert ver("/asignatura/999")[0] == 404

    # Crear una asignatura sin subir audio; borrar una con sus clases (no si alguna se procesa)
    assert enviar("/asignaturas", nombre="  ")[0] == 400 and enviar("/asignaturas", nombre="Redes")[0] == 400
    estado, destino = enviar("/asignaturas", nombre=" Sistemas  operativos ")
    nueva = next(x for x in db.asignaturas() if x["nombre"] == "Sistemas operativos")
    assert (estado, destino) == (303, f"/asignatura/{nueva['id']}")
    assert 'action="/asignaturas"' in ver("/asignaturas")[2] and "/borrar" not in ver("/asignaturas")[2]
    assert f'action="/asignatura/{nueva["id"]}/borrar"' in ver(f"/asignatura/{nueva['id']}")[2]  # en sus ajustes
    otra = pipeline.crear_grabacion(silencio(config.DATA_DIR / "b.wav"), "Sistemas operativos", "2026-12-01", None, None, mover=True)
    g = db.grabacion(otra)
    assert enviar(f"/asignatura/{nueva['id']}/borrar")[0] == 409                    # en cola: no se borra
    db.actualizar_grabacion(otra, estado="listo")
    notes.escribir(otra)
    nota = config.DATA_DIR / db.grabacion(otra)["nota_path"]
    assert enviar(f"/asignatura/{nueva['id']}/borrar") == (303, "/asignaturas")
    assert db.asignatura_por_id(nueva["id"]) is None and db.grabacion(otra) is None
    assert not (config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}").exists() and not nota.exists() and not nota.parent.exists()
    assert enviar(f"/asignatura/{nueva['id']}/borrar")[0] == 404

    # Ajustes generales (vacíos de momento) e iconos del pie
    pagina = ver("/ajustes")[2]
    assert "Resumen con Google Gemini" in pagina and 'href="/ajustes"' in pagina and 'aria-label="Salir"' in pagina
    assert "Procesamiento local" not in pagina

    # Grupo: renombrar, enlaces (sin vault, error) y quitar (las asignaturas se quedan)
    gr = m["grupo_id"]
    assert "Redes" in ver(f"/grupo/{gr}")[2]
    assert enviar(f"/grupo/{gr}", nombre="2º ASIR") == (303, f"/grupo/{gr}?guardado=1")
    assert enviar(f"/grupo/{gr}", nombre="X", enlaces="ASIR")[0] == 400 and db.grupo(gr)["nombre"] == "2º ASIR"
    assert enviar(f"/grupo/{gr}/borrar") == (303, "/panel")
    assert db.grupo(gr) is None and db.asignatura_por_id(a)["grupo_id"] is None

    # Con vault (uno de usar y tirar): carpeta nueva desde los ajustes y "Guardar en el vault"
    v = config.DATA_DIR / "vault"
    (v / "04-Knowledge").mkdir(parents=True)
    (v / "01-Inbox").mkdir()
    (v / "01-Inbox/ASIR.md").write_text("x", encoding="utf-8")
    config.VAULT_DIR = v
    try:
        pagina = ver(f"/asignatura/{a}")[2]
        assert 'name="padre" value="04-Knowledge"' in pagina and "<select" not in pagina  # menús propios
        assert 'type="checkbox" name="enlaces" value="ASIR"' in pagina                     # notas para enlazar
        for mala in ("../..", "00-Core", ".obsidian"):
            assert enviar(f"/asignatura/{a}", **base, carpeta=mala)[0] == 400
        assert enviar(f"/asignatura/{a}", **base, carpeta="nueva", padre="../..", nueva_carpeta="X")[0] == 400
        assert enviar(f"/asignatura/{a}", **base, carpeta="nueva", padre="04-Knowledge", nueva_carpeta="Redes",
                      enlaces="[[ASIR]]")[0] == 303
        m = db.asignatura_por_id(a)
        assert (m["carpeta_vault"], m["enlaces"]) == ("04-Knowledge/Redes", "[[ASIR]]") and (v / "04-Knowledge/Redes").is_dir()
        assert "Guardar en el vault" in ver("/grabacion/1")[2]
        assert enviar("/grabacion/1/vault") == (303, "/grabacion/1")
        g = db.grabacion(1)
        nota = (v / g["vault_path"]).read_text(encoding="utf-8")
        assert g["vault_path"].startswith("04-Knowledge/Redes/") and "- [[ASIR]]" in nota
        assert "obsidian://open?vault=vault&amp;file=04-Knowledge%2FRedes%2F" in ver("/grabacion/1")[2]
        # Sobrescribir: botón con aviso; reescribe la misma nota aunque se editara en Obsidian
        assert 'action="/grabacion/1/vault/sobrescribir" data-confirmar=' in ver("/grabacion/1")[2]
        (v / g["vault_path"]).write_text("editada a mano", encoding="utf-8")
        assert "Perderás lo que cambiaste en Obsidian" in ver("/grabacion/1")[2]
        assert enviar("/grabacion/1/vault/sobrescribir") == (303, "/grabacion/1")
        assert db.grabacion(1)["vault_path"] == g["vault_path"] and "- [[ASIR]]" in (v / g["vault_path"]).read_text(encoding="utf-8")
        assert enviar("/grabacion/2/vault/sobrescribir")[0] == 400               # sin nota en el vault
        assert 'value="ASIR" checked' in ver(f"/asignatura/{a}")[2]                      # [[ASIR]] guardado sale marcado
        # Las casillas llegan repetidas (enlaces=...&enlaces=...); el campo oculto vacío permite quitarlas todas
        cuerpo = urlencode([*base.items(), ("carpeta", "04-Knowledge/Redes"), ("enlaces", ""), ("enlaces", "ASIR")])
        assert pedir(puerto, "POST", f"/asignatura/{a}", cuerpo, formulario)[0] == 303
        assert db.asignatura_por_id(a)["enlaces"] == "ASIR"
        assert enviar(f"/asignatura/{a}", **base, carpeta="04-Knowledge/Redes", enlaces="")[0] == 303
        assert db.asignatura_por_id(a)["enlaces"] == ""
        assert enviar(f"/asignatura/{a}", **base, carpeta="")[0] == 303                 # "No guardar en Obsidian"
        assert db.asignatura_por_id(a)["carpeta_vault"] == ""
        assert enviar(f"/asignatura/{a}", **base, carpeta="04-Knowledge/Redes")[0] == 303
        assert enviar(f"/asignatura/{a}", **base)[0] == 303          # sin tocar el campo, se conserva
        assert db.asignatura_por_id(a)["carpeta_vault"] == "04-Knowledge/Redes"
    finally:
        config.VAULT_DIR = None

    # Borrar: fila, audio y nota de data/; la otra grabación sigue
    g = db.grabacion(1)
    audio, nota = config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}", config.DATA_DIR / g["nota_path"]
    assert enviar("/grabacion/1/borrar") == (303, f"/panel?asignatura={a}")
    assert db.grabacion(1) is None and not audio.exists() and not nota.exists() and db.segmentos(1) == []
    assert db.grabacion(2) is not None and enviar("/grabacion/1/borrar")[0] == 404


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

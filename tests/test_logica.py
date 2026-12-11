"""Pruebas de la lógica pura: uv run python tests/test_logica.py"""

import io
import json
import re
import sys
import tempfile
import urllib.error
import wave
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bamboo import config, db, gemini, i18n, notes, pipeline, speakers, summarize, temas, worker  # noqa: E402
from bamboo.traducciones import EN, IGUALES  # noqa: E402


def seg(hablante, inicio, fin, texto="x"):
    return {"hablante": hablante, "hablante_id": hablante, "inicio_s": inicio, "fin_s": fin, "texto": texto}


def test_construir_hablantes():
    h = speakers.construir_hablantes([seg("DESCONOCIDO", 0, 500), seg("B", 500, 510), seg("A", 510, 600),
                                      seg("C", 600, 605)])
    assert [(x["etiqueta"], x["nombre"], x["rol"]) for x in h] == [
        ("A", "Profesor", "profesor"), ("B", "Hablante 2", "alumno"), ("C", "Hablante 3", "alumno"),
        ("DESCONOCIDO", "Desconocido", "otro")]
    assert len({x["color"] for x in h}) == 4
    assert speakers.construir_hablantes([]) == []


def test_turnos_y_plegado():
    segs = [seg("A", 0, 5), seg("A", 6, 10), seg("B", 10, 29), seg("A", 29, 30), seg("B", 30, 50)]
    turnos = speakers.agrupar_turnos(segs)
    assert [(t["hablante_id"], t["duracion_s"]) for t in turnos] == [("A", 10), ("B", 19), ("A", 1), ("B", 20)]
    plegados = speakers.marcar_plegado(turnos, {"A": "profesor", "B": "alumno"})
    assert [t["plegado"] for t in plegados] == [False, True, False, False]


def test_sugerir_union():
    roles = {"A": "profesor", "B": "alumno", "C": "alumno", "D": "alumno"}
    turnos = [{"hablante_id": h, "duracion_s": d} for h, d in
              [("A", 900), ("B", 25), ("C", 8), ("C", 9), ("C", 8), ("D", 19), ("D", 19), ("D", 19), ("D", 13)]]
    assert speakers.sugerir_union(turnos, roles) == ["B", "D"]
    assert speakers.sugerir_union(turnos, roles, {"B"}) == ["D"]


def whisperx(*grupos, paso=1.0, dura=0.5, **extra):
    """Un segmento como los de whisperx: cada grupo es (voz, "palabras seguidas"); voz None = palabra sin voz."""
    palabras = []
    for voz, texto in grupos:
        for w in texto.split():
            i = len(palabras) * paso
            palabras.append({"word": w, "start": i, "end": i + dura, **({"speaker": voz} if voz else {})})
    return {"start": 0.0, "end": palabras[-1]["end"], "text": " ".join(p["word"] for p in palabras),
            "words": palabras, **extra}


def voces_y_textos(*segmentos):
    return [(f["hablante"], f["texto"]) for f in speakers.partir_por_voz(list(segmentos))]


def test_voz_por_palabra():
    # Casos reales de la clase 6: el corte de pyannote cae una palabra antes o después de donde toca
    s = whisperx(("A", "pero en 10 minutos da tiempo"), ("B", "más ¿Cuál es el enunciado?"), speaker="B")
    del s["words"][2]["start"], s["words"][2]["end"], s["words"][2]["speaker"]  # "10": whisperx no alinea cifras
    assert voces_y_textos(s) == [("A", "pero en 10 minutos da tiempo más"), ("B", "¿Cuál es el enunciado?")]
    s = whisperx(("A", "para que tú puedas subir el... ¿Pero"), ("B", "hay que entrar a esa tarea?"))
    assert voces_y_textos(s) == [("A", "para que tú puedas subir el..."), ("B", "¿Pero hay que entrar a esa tarea?")]
    frases = speakers.partir_por_voz([s])
    assert [(f["inicio"], f["fin"]) for f in frases] == [(0, 5.5), (6, 12.5)]

    # Sin puntuación cerca (o a más de 3 palabras), el corte se queda donde estaba
    s = whisperx(("A", "uno dos tres. cuatro cinco seis siete"), ("B", "ocho nueve"))
    assert voces_y_textos(s) == [("A", "uno dos tres. cuatro cinco seis siete"), ("B", "ocho nueve")]
    # Un corte nunca pasa por encima del vecino ni vacía un tramo
    s = whisperx(("A", "uno dos tres"), ("B", "cuatro cinco."), ("C", "seis siete"))
    assert voces_y_textos(s) == [("A", "uno dos tres"), ("B", "cuatro cinco."), ("C", "seis siete")]

    # Una palabra suelta y cortísima no es un cambio de voz; si dura, sí
    corta = whisperx(("A", "uno dos tres"), ("B", "eh"), ("A", "cuatro cinco"))
    assert voces_y_textos(corta) == [("A", "uno dos tres eh cuatro cinco")]
    assert voces_y_textos(whisperx(("B", "eh"), ("A", "uno dos tres"))) == [("A", "eh uno dos tres")]
    larga = whisperx(("A", "uno dos tres"), ("B", "no"), ("A", "cuatro cinco"), dura=0.8)
    assert [v for v, _ in voces_y_textos(larga)] == ["A", "B", "A"]

    # Palabras sin voz: la de la anterior (las primeras, la primera que haya); ninguna con voz: desconocido
    assert voces_y_textos(whisperx((None, "uno"), ("A", "dos tres"), (None, "cuatro"))) == [("A", "uno dos tres cuatro")]
    assert voces_y_textos(whisperx((None, "Gracias."), speaker="A")) == [("DESCONOCIDO", "Gracias.")]
    # Idioma sin alineado (no hay palabras): la frase entera, con su voz si la tiene; las vacías fuera
    suelto = {"start": 1, "end": 2, "text": " Hola. "}
    assert voces_y_textos(suelto, {**suelto, "speaker": "A"}, {**suelto, "text": "  "}) == [
        ("DESCONOCIDO", "Hola."), ("A", "Hola.")]
    # Ninguna palabra con tiempo: los de la frase
    s = {"start": 3, "end": 4, "text": "10 20", "words": [{"word": "10"}, {"word": "20"}]}
    assert speakers.partir_por_voz([s]) == [{"inicio": 3.0, "fin": 4.0, "texto": "10 20", "hablante": "DESCONOCIDO"}]


def test_bucles():
    def racha(*textos, cada=2):
        return [seg("A" if i % 2 else "B", i * cada, i * cada + 1, t) for i, t in enumerate(textos)]

    limpio = speakers.quitar_bucles(racha(*["¿Y el verde?"] * 5) + [seg("A", 30, 31, "Vale.")])
    assert [(s["hablante"], s["inicio_s"], s["fin_s"], s["texto"]) for s in limpio] == [
        ("B", 0, 9, "¿Y el verde?"), ("A", 30, 31, "Vale.")]               # aunque cambie la voz
    assert len(speakers.quitar_bucles(racha("¿Son nueve?", "Son nueve."))) == 2            # un diálogo
    assert len(speakers.quitar_bucles(racha("¿Son nueve?", "Son nueve.", "son nueve"))) == 1
    assert len(speakers.quitar_bucles(racha("¿De una?", "¿De una?", "Sí.", "¿De una?"))) == 4  # no seguidas
    assert len(speakers.quitar_bucles(racha(*["¿De una?"] * 3, cada=15.5))) == 1          # 14,5 s de pausa: bucle
    assert len(speakers.quitar_bucles(racha(*["¿De una?"] * 3, cada=16))) == 3            # 15 s: ya no
    assert len(speakers.quitar_bucles(racha(*["uno dos tres cuatro cinco seis siete"] * 3))) == 3
    assert len(speakers.quitar_bucles(racha(*["uno dos tres cuatro cinco seis"] * 3))) == 1
    # Caso real: un "Ah, no." en medio partía el bucle. Con 4 o más veces da igual lo que haya entre ellas
    verde = [seg("A", t, t + .5, x) for t, x in zip(
        (206.8, 207.4, 208.4, 208.7, 209.6, 210.5, 211.4, 212.3, 213.2, 214.1),
        ["¿Y el verde?"] * 2 + ["Ah, no."] + ["¿Y el verde?"] * 7)]
    assert [(s["inicio_s"], s["fin_s"], s["texto"]) for s in speakers.quitar_bucles(verde)] == [
        (206.8, 207.3, "¿Y el verde?"), (208.4, 208.9, "Ah, no.")]
    # Y este diálogo, también real, tiene 3 y se queda entero
    nueve = [seg("A", 1392, 1393, "son nueve"), seg("B", 1394, 1395, "¿Son todos los números?"),
             seg("B", 1396, 1397, "¿Son nueve?"), seg("A", 1397, 1398, "Son nueve.")]
    assert speakers.quitar_bucles(nueve) == nueve
    salteadas = [seg("A", i * 20, i * 20 + 1, "Vale.") for i in range(5)]                  # 19 s entre una y otra
    assert speakers.quitar_bucles(salteadas) == salteadas
    sin_voz = [seg("DESCONOCIDO", i, i + 1, "¿Y el verde?") for i in range(3)]            # primero el bucle,
    assert [s["dudosa"] for s in speakers.limpiar_transcripcion(sin_voz)] == [1]          # luego el ruido


def test_filtro_ruido():
    """Textos reales de la clase del 2026-12-05."""
    def clase(texto, etiqueta="DESCONOCIDO"):
        return speakers.clasificar_ruido(texto, etiqueta)

    for texto in ("... ... ... ...", "... ...", "", "Gracias.", "Gracias por ver el video.", "¡Gracias por ver el vídeo!",
                  "Subtítulos realizados por la comunidad de Amara.org", "¡Suscríbete!", "y y", "y y y y y y y y",
                  "y ahora y ahora"):
        assert clase(texto) == "quitar", texto
    for texto in ("... ...", ". . . .", "   ", "y y y y y", "eh eh", "Gracias por ver el video.",
                  "¡Gracias por ver el vídeo!"):  # sin palabras, solo conectores o nunca clase: fuera, sea quien sea
        assert clase(texto, "SPEAKER_00") == "quitar", texto
    for texto in ("No, no, no.", "No, no.", "Ya, ya, ya.", "Sí, sí.", "Gracias.", "¡Gracias!", "Gracias, profe.", "Y.",
                  "y ahora y ahora"):  # de una voz real, esto se queda
        assert clase(texto, "SPEAKER_00") is None, texto
    for texto in ("Gracias, mañana hay examen.", "Sí, sí, no.", "¿Cómo puedo yo iterar?", "Bueno.", "Sí."):
        assert clase(texto) == "dudosa", texto

    segs = [seg("A", 0, 1, "No, no, no."), seg("DESCONOCIDO", 1, 2, "Gracias."), seg("DESCONOCIDO", 2, 3, "Vale.")]
    assert [(s["texto"], s["dudosa"]) for s in speakers.filtrar_ruido(segs)] == [("No, no, no.", 0), ("Vale.", 1)]


def test_turnos_dudosos():
    segs = [seg("A", 0, 5), {**seg("A", 5, 30), "dudosa": 1}, seg("A", 30, 31)]
    turnos = speakers.agrupar_turnos(segs)
    assert [t["dudosa"] for t in turnos] == [False, True, False]
    assert [t["plegado"] for t in speakers.marcar_plegado(turnos, {"A": "profesor"})] == [False, True, False]
    assert len(speakers.agrupar_turnos(speakers.fiables(segs))) == 1


def test_pipeline_sin_ruido():
    """De la transcripción a la nota, sin GPU ni Ollama: lo inventado no se guarda y lo dudoso no sale."""
    crudos = [{"hablante": h, "inicio_s": i, "fin_s": i + 1, "texto": t} for i, (h, t) in enumerate([
        ("A", "Hoy vemos while."), ("DESCONOCIDO", "Gracias por ver el video."), ("DESCONOCIDO", "Frase rara."),
        ("A", "No, no, no."), ("B", "y y y"), ("A", "¿Y el verde?"), ("A", "¿Y el verde?"), ("A", "¿Y el verde?")])]
    pedido = {}

    def resumir(lineas, vocabulario="", idioma="es"):
        pedido.update(lineas=lineas, vocabulario=vocabulario)
        return "## Resumen\nBucles."

    cambios = [(pipeline, "_transcribir", lambda g, wav: crudos), (pipeline.audio, "a_wav", lambda *a: None),
               (summarize, "liberar_gpu", lambda: None), (summarize, "descargar_modelo", lambda: None),
               (summarize, "resumir", resumir), (summarize, "titulo", lambda resumen, idioma="es": "Bucles"),
               (config, "obligatorio", lambda nombre: "x")]
    antes = [(m, n, getattr(m, n)) for m, n, _ in cambios]
    with datos_temporales() as raiz:
        try:
            for modulo, nombre, nuevo in cambios:
                setattr(modulo, nombre, nuevo)
            id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Python", "2026-12-05", None, None, mover=True)
            db.editar_asignatura(db.grabacion(id_)["asignatura_id"], vocabulario="while, range")
            pipeline.run(id_)
            assert db.grabacion(id_)["estado"] == "listo", db.grabacion(id_)["error"]
            assert [(s["texto"], s["dudosa"]) for s in db.segmentos(id_)] == [
                ("Hoy vemos while.", 0), ("Frase rara.", 1), ("No, no, no.", 0), ("¿Y el verde?", 0)]
            assert [h["etiqueta"] for h in db.hablantes(id_)] == ["A", "DESCONOCIDO"]  # B no dijo nada
            assert pedido == {"lineas": ["[00:00] PROFESOR (Profesor): Hoy vemos while. No, no, no. ¿Y el verde?"],
                              "vocabulario": "while, range"}
            nota = (config.DATA_DIR / db.grabacion(id_)["nota_path"]).read_text(encoding="utf-8")
            assert "No, no, no." in nota and "Frase rara" not in nota and "Desconocido" not in nota

            # Todo dudoso: error legible, sin llamar al modelo
            crudos = [crudos[2]]
            otra = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Python", "2026-12-05", None, None, mover=True)
            pedido.clear()
            pipeline.run(otra)
            assert db.grabacion(otra)["estado"] == "error" and "ruido" in db.grabacion(otra)["error"] and not pedido
        finally:
            for modulo, nombre, viejo in antes:
                setattr(modulo, nombre, viejo)


CLAVE_1, CLAVE_2 = "clave-falsa-uno", "clave-falsa-dos"
AJUSTES_GEMINI = {"gemini_activo": "1", "gemini_clave_1": CLAVE_1, "gemini_clave_2": CLAVE_2,
                  "gemini_modelo": "gemini-flash-latest"}


def respuesta_gemini(titulo="Bucles en Python", resumen="## Resumen\nCon Google.", fin="STOP", correcciones=(),
                     cambios_voz=(), mover=(), temas=None):
    texto = json.dumps({"titulo": titulo, "resumen": resumen, "correcciones": list(correcciones),
                        "cambios_voz": list(cambios_voz), "mover": list(mover),
                        **({} if temas is None else {"temas": temas})})
    return {"modelVersion": "gemini-9-flash", "candidates": [{"finishReason": fin, "content": {"parts": [
        {"text": "pensando...", "thought": True}, {"text": texto}]}}]}


def error_http(codigo, mensaje="no"):
    return urllib.error.HTTPError("https://x", codigo, "", {}, io.BytesIO(json.dumps(
        {"error": {"message": mensaje}}).encode()))


@contextmanager
def google_falso(*guion):
    """Cada petición consume un paso: una respuesta o una excepción. Devuelve lo pedido y las esperas."""
    pasos, pedidas, esperas = list(guion), [], []
    antes = gemini._llamar_gemini, gemini.time.sleep

    def llamar(ruta, clave, cuerpo=None):
        pedidas.append((ruta, clave, cuerpo))
        paso = pasos.pop(0)
        if isinstance(paso, BaseException):
            raise paso
        return paso

    gemini._llamar_gemini, gemini.time.sleep = llamar, esperas.append
    try:
        yield pedidas, esperas
        assert not pasos, "sobran pasos del guion"
    finally:
        gemini._llamar_gemini, gemini.time.sleep = antes


def test_gemini_cadena():
    def fallar(*guion, **ajustes):
        with google_falso(*guion) as (pedidas, esperas):
            try:
                gemini.generar("texto", {**AJUSTES_GEMINI, **ajustes})
            except gemini.Fallo as e:
                assert CLAVE_1 not in str(e) and CLAVE_2 not in str(e), str(e)
                return str(e), [p[1] for p in pedidas], esperas
        raise AssertionError("no falló")

    with google_falso(respuesta_gemini()) as (pedidas, _):
        assert gemini.generar("texto", AJUSTES_GEMINI) == {
            "titulo": "Bucles en Python", "resumen": "## Resumen\nCon Google.", "correcciones": [], "cambios_voz": [],
            "mover": [], "temas": None, "modelo": "gemini-9-flash"}
        assert pedidas[0][:2] == ("models/gemini-flash-latest:generateContent", CLAVE_1)
    # Sin cupo o saturado: dos reintentos y a la de respaldo
    for codigo in (429, 500, 503):
        with google_falso(error_http(codigo), error_http(codigo), error_http(codigo), respuesta_gemini()) as (pedidas, esperas):
            gemini.generar("texto", AJUSTES_GEMINI)
            assert [p[1] for p in pedidas] == [CLAVE_1] * 3 + [CLAVE_2] and esperas == [10, 30]
    # Clave mala o sin red: a la siguiente sin esperar; si fallan las dos, el porqué de cada una (sin las claves)
    motivo, usadas, esperas = fallar(error_http(400, f"bad key {CLAVE_1}"), urllib.error.URLError("sin red"))
    assert usadas == [CLAVE_1, CLAVE_2] and not esperas
    assert "clave principal: error 400 de Google: bad key …" in motivo and "de respaldo: no hay conexión" in motivo
    for codigo in (401, 403):
        assert fallar(error_http(codigo), error_http(codigo))[1:] == ([CLAVE_1, CLAVE_2], [])
    assert "tardó demasiado" in fallar(TimeoutError(), TimeoutError())[0]
    # Lo que fallaría igual con otra clave va directo a Ollama
    assert fallar(error_http(404))[1] == [CLAVE_1] and "ya no existe" in fallar(error_http(404))[0]
    assert fallar({"promptFeedback": {"blockReason": "SAFETY"}})[1] == [CLAVE_1]
    assert fallar(respuesta_gemini(fin="PROHIBITED_CONTENT"))[1] == [CLAVE_1]
    # Respuesta cortada, vacía o rara: no se guarda
    for mala in (respuesta_gemini(fin="MAX_TOKENS"), respuesta_gemini(resumen=" "), {}, [],
                 {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "no es JSON"}]}}]}):
        assert fallar(mala, mala)[1] == [CLAVE_1, CLAVE_2], mala
    # Una excepción inesperada que llevara la clave en el texto no la deja escapar
    assert "ValueError" in fallar(ValueError(CLAVE_1), ValueError(CLAVE_2))[0]
    assert "ninguna clave" in fallar(gemini_clave_1="", gemini_clave_2="")[0]
    assert "no hay modelo" in fallar(gemini_modelo="")[0]
    with google_falso({"models": [
            {"name": f"models/{n}", "supportedGenerationMethods": m} for n, m in [
                ("gemini-9-flash-lite", ["generateContent"]), ("gemini-9-flash", ["generateContent"]),
                ("gemini-9-flash-tts", ["generateContent"]), ("embedding-9", ["embedContent"])]]}):
        nombres = gemini.modelos(CLAVE_1)
    assert nombres == ["gemini-9-flash-lite", "gemini-9-flash"] and gemini.modelo_por_defecto(nombres) == "gemini-9-flash"
    assert gemini.modelo_por_defecto(["gemini-9-flash", "gemini-flash-latest"]) == "gemini-flash-latest"


def test_correcciones_validas():
    frases = [{"id": 1, "texto": "El Wild Moon va aquí."}, {"id": 2, "texto": "Gua."},
              {"id": 3, "texto": "Puesto a mano.", "corregida": "mano"}, {"id": 4, "texto": "a" * 1000}]
    buenas = [{"id": "1", "texto": " El while  num va aquí. "}, {"id": 2, "texto": "While."}]
    assert speakers.correcciones_validas(frases, buenas) == {1: "El while num va aquí.", 2: "While."}
    for mala in ({"id": 9, "texto": "No existe."}, {"id": 1, "texto": "  "}, {"id": 1, "texto": "El Wild Moon va aquí."},
                 {"id": 1, "texto": "No."}, {"id": 1, "texto": "Mucho más largo que antes. " * 3},
                 {"id": 3, "texto": "Puesto por Gemini."}, {"id": 4, "texto": "a" * 1600}, {"id": 1},
                 {"id": "uno", "texto": "x"}, {"id": 1, "texto": 7}, "texto suelto", None):
        assert speakers.correcciones_validas(frases, [mala]) == {}, mala
    # El tamaño se mide contra lo que oyó Whisper: una frase ya alargada no sigue creciendo en cada pasada
    crecida = [{"id": 5, "texto": "una frase ya alargada", "texto_whisper": "una frase", "corregida": "gemini"}]
    assert speakers.correcciones_validas(crecida, [{"id": 5, "texto": "una frase ya alargada otra vez más"}]) == {}
    # De un id repetido vale la primera; y si no llega una lista, nada
    assert speakers.correcciones_validas(frases, [buenas[1], {"id": 2, "texto": "Wait."}]) == {2: "While."}
    assert speakers.correcciones_validas(frases, []) == {}


def test_clave_en_la_cabecera():
    """La petición de verdad: la clave nunca va en la dirección."""
    vistas = []
    antes = gemini.urllib.request.urlopen
    try:
        gemini.urllib.request.urlopen = lambda p, timeout: vistas.append(p) or io.BytesIO(b'{"models": []}')
        gemini.modelos(CLAVE_1)
    finally:
        gemini.urllib.request.urlopen = antes
    assert CLAVE_1 not in vistas[0].full_url and vistas[0].get_header("X-goog-api-key") == CLAVE_1


def test_pipeline_con_gemini():
    locales = []

    def ollama(lineas, vocabulario="", idioma="es"):
        locales.append(lineas)
        return "## Resumen\nEn local."

    cambios = [(summarize, "resumir", ollama), (summarize, "titulo", lambda resumen, idioma="es": "Título local"),
               (summarize, "descargar_modelo", lambda: None), (config, "obligatorio", lambda nombre: "x"),
               (config, "OLLAMA_MODEL", "modelo-local")]
    antes = [(m, n, getattr(m, n)) for m, n, _ in cambios]
    with datos_temporales() as raiz:
        try:
            for modulo, nombre, nuevo in cambios:
                setattr(modulo, nombre, nuevo)
            id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Python", "2026-12-05", None, None, mover=True)
            db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"}], [
                {"hablante": "A", "inicio_s": i, "fin_s": i + 5, "texto": t, "dudosa": d} for i, t, d in [
                    (0, "Hoy vemos bucles.", 0), (10, "Mirad la tabla virtual.", 0), (20, "Sí.", 0),
                    (30, "Ruido raro.", 1), (40, "El Wild Moon.", 0)]])
            frases = [s["id"] for s in db.segmentos(id_)]
            db.editar_texto(frases[4], "El while num de siempre.")  # a mano: Gemini no lo cambia
            db.guardar_ajustes(AJUSTES_GEMINI)
            assert config.DB_PATH.stat().st_mode & 0o777 == 0o600

            propuestas = [{"id": frases[1], "texto": "Mirad el  aula virtual."}, {"id": frases[2], "texto": "Si, claro."},
                          {"id": frases[3], "texto": "Ruido claro."}, {"id": frases[4], "texto": "Otra cosa distinta."},
                          {"id": 999999, "texto": "De otra clase."}]
            with google_falso(respuesta_gemini(correcciones=propuestas)) as (pedidas, _):
                pipeline.run(id_)  # una sola petición para corregir, titular y resumir
            assert [(s["texto"], s["texto_whisper"], s["corregida"]) for s in db.segmentos(id_)] == [
                ("Hoy vemos bucles.", None, None), ("Mirad el aula virtual.", "Mirad la tabla virtual.", "gemini"),
                ("Si, claro.", "Sí.", "gemini"), ("Ruido raro.", None, None),
                ("El while num de siempre.", "El Wild Moon.", "mano")]
            g = db.grabacion(id_)
            nota = (config.DATA_DIR / g["nota_path"]).read_text(encoding="utf-8")
            assert "aula virtual" in nota and "tabla virtual" not in nota
            assert (g["estado"], g["resumen_origen"], g["resumen_aviso"]) == ("listo", "gemini:gemini-9-flash", None)
            assert g["titulo"] == "Bucles en Python" and "Con Google." in g["resumen_md"] and not locales
            enviado = pedidas[0][2]["contents"][0]["parts"][0]["text"]
            assert f"#{frases[0]} [00:00] PROFESOR (Jesús): Hoy vemos bucles." in enviado
            assert "Ruido raro" not in enviado and "«Python»" in enviado and "{{" not in enviado

            # Una segunda corrección conserva lo que oyó Whisper; un resumen que no vale no deja aplicar nada
            with google_falso(respuesta_gemini(correcciones=[{"id": frases[1], "texto": "Mirad el Aula Virtual."}])):
                pipeline.run(id_)
            assert [(s["texto"], s["texto_whisper"]) for s in db.segmentos(id_)][1] == (
                "Mirad el Aula Virtual.", "Mirad la tabla virtual.")
            mala = respuesta_gemini(resumen=" ", correcciones=[{"id": frases[0], "texto": "No debe entrar."}])
            antes_de_fallar = [s["texto"] for s in db.segmentos(id_)]
            with google_falso(mala, mala):
                pipeline.run(id_)
            assert [s["texto"] for s in db.segmentos(id_)] == antes_de_fallar
            assert db.grabacion(id_)["resumen_origen"] == "ollama:modelo-local"
            db.volver_al_original(frases[1])  # volver al original es decisión a mano: Gemini ya no la toca
            with google_falso(respuesta_gemini(correcciones=propuestas[:1])):
                pipeline.run(id_)
            assert [(s["texto"], s["texto_whisper"], s["corregida"]) for s in db.segmentos(id_)][1] == (
                "Mirad la tabla virtual.", None, "mano")
            locales.clear()

            with google_falso(error_http(401), error_http(401, f"mala {CLAVE_2}")):
                pipeline.run(id_)
            g = db.grabacion(id_)
            assert (g["estado"], g["resumen_origen"]) == ("listo", "ollama:modelo-local")
            assert "error 401" in g["resumen_aviso"] and g["titulo"] == "Título local"
            assert "PROFESOR (Jesús)" in locales[0][0]  # en local, con nombres como siempre
            nota = (config.DATA_DIR / g["nota_path"]).read_text(encoding="utf-8")
            assert not any(c in nota + g["resumen_aviso"] for c in (CLAVE_1, CLAVE_2))

            def sin_ollama(lineas, vocabulario="", idioma="es"):
                raise config.ErrorBamboo("Ollama no está arrancado.")

            summarize.resumir = sin_ollama
            with google_falso(error_http(401), error_http(401)):
                pipeline.run(id_)
            g = db.grabacion(id_)
            assert g["estado"] == "error" and "error 401" in g["error"] and "Ollama no está" in g["error"]

            db.guardar_ajustes({"gemini_activo": ""})
            summarize.resumir = ollama
            with google_falso():  # apagado: ni una petición, y el aviso viejo se borra
                pipeline.run(id_)
            assert (db.grabacion(id_)["estado"], db.grabacion(id_)["resumen_aviso"]) == ("listo", None)
        finally:
            for modulo, nombre, viejo in antes:
                setattr(modulo, nombre, viejo)


def test_vocabulario_en_el_resumen():
    prompts = []
    antes = summarize._generar, config.OLLAMA_MODEL
    try:
        summarize._generar = lambda prompt, keep_alive: prompts.append(prompt) or "## Resumen\nx"
        summarize.resumir(["hola"], "while, range")
        summarize.resumir(["hola"])
    finally:
        summarize._generar, config.OLLAMA_MODEL = antes
    assert "mal escritos en la transcripción: while, range." in prompts[0] and prompts[0].endswith("hola\n")
    assert "(ninguno indicado)" in prompts[1] and "{{" not in prompts[1]


def test_rango_y_muestras():
    assert speakers.rango_hablantes(None) == (None, None)
    assert speakers.rango_hablantes(1) == (1, 2)
    assert speakers.rango_hablantes(5) == (4, 6)
    segs = [seg("A", 0, 1), seg("A", 10, 19), seg("A", 20, 25), seg("A", 30, 37), seg("B", 40, 90)]
    assert [s["inicio_s"] for s in speakers.fragmentos_muestra(segs, "A")] == [10, 20, 30, 0]  # dos tandas
    # Mandan las palabras distintas, no los segundos; el ruido no sale, salvo que la voz no tenga otra cosa
    segs = [seg("A", 0, 15, "Bueno,"), seg("A", 20, 22, "esto sí que se entiende"),
            seg("A", 30, 40, "de una, de una, de una"), seg("A", 50, 53, "el bucle while"),
            {**seg("A", 60, 90, "una frase dudosa con muchas palabras distintas"), "dudosa": 1},
            {**seg("B", 90, 91, "eh"), "dudosa": 1}]
    assert [s["inicio_s"] for s in speakers.fragmentos_muestra(segs, "A")] == [20, 30, 50, 0]
    assert [s["inicio_s"] for s in speakers.fragmentos_muestra(segs, "B")] == [90]
    assert len(speakers.fragmentos_muestra([seg("A", i, i + 1) for i in range(20)], "A")) == 12
    assert speakers.mmss(724) == "12:04" and speakers.mmss(3725) == "1:02:05"


def test_trocear():
    lineas = [f"linea {i:03d} " + "a" * 40 for i in range(20)]
    trozos = summarize.trocear(lineas, 50)  # 150 caracteres: caben dos líneas
    assert len(trozos) == 10 and all(len(t) <= 150 for t in trozos)
    assert "\n".join(trozos).split("\n") == lineas  # nada se pierde ni se parte
    larga = ("Una frase corta. " * 30).strip()
    partes = summarize.trocear([larga], 50)
    assert all(len(p) <= 150 for p in partes) and " ".join(partes) == larga
    assert all(len(p) <= 150 for p in summarize.trocear(["z" * 1000], 50))
    assert [len(g) for g in summarize.trocear_partes(["a" * 500] * 5, 50)] == [2, 2, 1]


def test_titulo():
    assert summarize.limpiar_titulo('\n"La replicación en MySQL."\nsobra') == "La replicación en MySQL"
    assert len(summarize.limpiar_titulo("uno dos tres cuatro cinco seis siete ocho nueve").split()) == 8


def test_secciones_vacias():
    md = ("## Resumen\nAlgo.\n\n## Ejemplos\n*(No se encontraron ejemplos en la transcripción)*\n\n"
          "## Dudas resueltas\n\n## Conceptos\n*(Sección vacía)*\n\n## Puntos\n*(No hay avisos en esta sección).*\n\n## Avisos del profesor\nNo se admiten entregas tarde.")
    assert summarize.quitar_secciones_vacias(md) == ("## Resumen\nAlgo.\n\n## Avisos del profesor\n"
                                                     "No se admiten entregas tarde.")
    assert summarize.limpiar_titulo("uno dos tres cuatro cinco seis siete para ocho") == \
        "uno dos tres cuatro cinco seis siete"


def test_prompts():
    for nombre, valor in [("resumen", "transcripcion"), ("unir", "resumenes"), ("titulo", "resumenes")]:
        texto = summarize._prompt(nombre, vocabulario="y", **{valor: "x"})
        assert "español" in texto and "{{" not in texto, nombre


def test_prompts_en_ingles():
    """Los del inglés dicen lo mismo que los del español: mismos huecos y mismas reglas (cada «- » y cada «## »)."""
    for nombre, valor in [("resumen", "transcripcion"), ("unir", "resumenes"), ("titulo", "resumenes"), ("gemini", "x")]:
        es = (config.PROMPTS_DIR / f"{nombre}.txt").read_text(encoding="utf-8")
        en = (config.PROMPTS_DIR / f"{nombre}.en.txt").read_text(encoding="utf-8")
        assert re.findall(r"\{\{(\w+)\}\}", es) == re.findall(r"\{\{(\w+)\}\}", en), nombre
        for marca in (r"(?m)^- ", r"(?m)^## ", r"(?m)^\d\. "):
            assert len(re.findall(marca, es)) == len(re.findall(marca, en)), (nombre, marca)
        assert "English" in en and not re.search(r"[áéíóúñ¿¡]", en.replace("«", "")), nombre
        assert "español" in es and "English" not in es, nombre
    texto = summarize._prompt("resumen", "en", vocabulario="y", transcripcion="x")
    assert "## Teacher's announcements" in texto and "[STUDENT QUESTION]" in texto and "{{" not in texto
    assert [l for l in summarize._prompt("unir", "en", resumenes="x").splitlines() if l.startswith("## ")] == [
        "## Summary", "## Key points", "## Concepts and definitions", "## Examples", "## Teacher's announcements",
        "## Questions answered"]
    # Las marcas de quién habla salen en el idioma del prompt
    hablantes = {1: {"rol": "profesor", "nombre": "Jesús"}, 2: {"rol": "alumno", "nombre": "Ana"}}
    turnos = [{"hablante_id": 1, "inicio_s": 0, "segmentos": [{"texto": "Hola."}]},
              {"hablante_id": 2, "inicio_s": 65, "segmentos": [{"texto": "¿Qué?"}]}]
    assert summarize.lineas_de_turnos(turnos, hablantes) == ["[00:00] PROFESOR (Jesús): Hola.",
                                                             "[01:05] [PREGUNTA DE ALUMNO] (Ana): ¿Qué?"]
    assert summarize.lineas_de_turnos(turnos, hablantes, "en") == ["[00:00] TEACHER (Jesús): Hola.",
                                                                   "[01:05] [STUDENT QUESTION] (Ana): ¿Qué?"]
    assert "(none given)" in summarize._prompt("resumen", "en", vocabulario=summarize._vocabulario(" ", "en")) \
        and "(ninguno indicado)" in summarize._prompt("resumen", vocabulario=summarize._vocabulario("", "es"))
    assert i18n.actual() == "es"  # los bloques «como» no dejan el idioma cambiado


def test_resumen_en_ingles():
    assert summarize.limpiar_titulo("Intro to the network and the", "en") == "Intro to the network"
    assert summarize.limpiar_titulo("uno dos tres cuatro cinco seis siete para ocho") == \
        "uno dos tres cuatro cinco seis siete"
    md = ("## Summary\nSomething.\n\n## Examples\n*(No examples were found in the transcript)*\n\n"
          "## Questions answered\n\n## Key points\nNothing was mentioned in the transcript.\n\n"
          "## Concepts and definitions\n*(Empty section)*\n\n## Teacher's announcements\nNo late submissions are accepted.")
    assert summarize.quitar_secciones_vacias(md) == ("## Summary\nSomething.\n\n## Teacher's announcements\n"
                                                     "No late submissions are accepted.")


def test_idioma_del_resumen():
    """Ajuste global: el prompt, las secciones, el título y el texto fijo de la nota salen en el idioma elegido, y cada
    clase se queda con el de su resumen aunque luego cambie el ajuste."""
    with datos_temporales() as raiz:
        id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Python", "2026-12-05", None, None, mover=True)
        db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"},
                                       {"etiqueta": "B", "nombre": "Ana", "rol": "alumno", "color": "cielo"}],
                                 [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": "Hoy vemos bucles."},
                                  {"hablante": "B", "inicio_s": 5, "fin_s": 9, "texto": "¿Es lo mismo que for?"}])
        db.guardar_ajustes(AJUSTES_GEMINI)

        def nota():
            return (config.DATA_DIR / db.grabacion(id_)["nota_path"]).read_text(encoding="utf-8")

        def pedido(**respuesta):
            with google_falso(respuesta_gemini(**respuesta)) as (pedidas, _):
                pipeline.run(id_)
            return pedidas[0][2]["contents"][0]["parts"][0]["text"]

        enviado = pedido()  # sin ajuste: español, como siempre
        g = db.grabacion(id_)
        assert g["resumen_idioma"] == "es" and "PROFESOR (Jesús)" in enviado and "Escribe siempre en español" in enviado
        assert "- Asignatura: Python" in nota() and "## Transcripción" in nota()

        db.guardar_ajustes({"idioma_resumen": "en"})
        enviado = pedido(titulo="Loops in Python", resumen="## Summary\nWith Google.\n\n## Examples\n"
                                                           "*(No examples were found in the transcript)*")
        g = db.grabacion(id_)
        assert "TEACHER (Jesús): Hoy vemos bucles." in enviado and "[STUDENT QUESTION] (Ana)" in enviado
        assert "Always write in English" in enviado and "Escribe" not in enviado and "{{" not in enviado
        assert (g["resumen_idioma"], g["titulo"], g["resumen_md"]) == ("en", "Loops in Python", "## Summary\nWith Google.")
        assert "- Subject: Python" in nota() and "- Date: 2026-12-05" in nota() and "## Transcript" in nota()
        assert "# Loops in Python" in nota() and "Transcripción" not in nota() and g["nota_path"].endswith("Loops in Python.md")

        # La clase se queda con el idioma de su resumen: volver al español no le cambia la nota
        db.guardar_ajustes({"idioma_resumen": "es"})
        notes.escribir(id_)
        assert "## Transcript" in nota() and "Transcripción" not in nota()
        assert "Escribe siempre en español" in pedido()  # regenerar sí usa el ajuste de ahora
        assert db.grabacion(id_)["resumen_idioma"] == "es" and "## Transcripción" in nota()
        db.guardar_ajustes({"idioma_resumen": "fr"})  # un valor raro vale como español
        assert "Escribe siempre en español" in pedido()

        # Con Ollama, el mismo ajuste
        prompts = []
        cambios = [(summarize, "_generar", lambda prompt, keep: prompts.append(prompt) or (
            "Local loops." if prompt.startswith("Write a title") else "## Summary\nLocal.")),
                   (summarize, "descargar_modelo", lambda: None), (config, "obligatorio", lambda n: "x")]
        antes = [(m, n, getattr(m, n)) for m, n, _ in cambios]
        try:
            for m, n, nuevo in cambios:
                setattr(m, n, nuevo)
            db.guardar_ajustes({"gemini_activo": "", "idioma_resumen": "en"})
            pipeline.run(id_)
        finally:
            for m, n, viejo in antes:
                setattr(m, n, viejo)
        g = db.grabacion(id_)
        assert prompts[0].startswith("You are an assistant") and "TEACHER (Jesús)" in prompts[0]
        assert prompts[1].startswith("Write a title for this class in English")
        assert (g["resumen_idioma"], g["titulo"], g["resumen_md"]) == ("en", "Local loops", "## Summary\nLocal.")


def _vault_de_clases(v: Path) -> None:
    """Un vault como el de Oleg, en pequeño: carpetas «Clases» por asignatura, temas sueltos y notas índice."""
    for nota in ("01-Inbox/ASIR.md", "06-Journal/Implantacion Web.md", "04-Knowledge/Programming/Programming.md",
                 "04-Knowledge/Networking/Networking.md", "04-Knowledge/AI conversations/AI conversations.md",
                 "04-Knowledge/ASIR/Implantacion Web/Práctica 4 Implantación de aplicación Python.md",
                 "04-Knowledge/ASIR/Implantacion Web/Instalación y configuración de Nginx.md",
                 "04-Knowledge/ASIR/Implantacion Web/Implantación de aplicativo web Flask PostgreSQL.md",
                 "04-Knowledge/ASIR/Implantacion Web/Clases/2026-11-01 Nginx y Python antiguo.md",
                 "04-Knowledge/ASIR/Redes/Protocolo DHCP.md", "04-Knowledge/ASIR/Redes/Clases/.vacio",
                 "04-Knowledge/ASIR/Seguridad/Clases/.vacio"):
        (v / nota).parent.mkdir(parents=True, exist_ok=True)
        (v / nota).write_text("x", encoding="utf-8")


def test_carpeta_sugerida():
    from bamboo import vault
    with datos_temporales() as raiz:
        assert vault.sugerida("Redes") is None  # sin vault
        v = raiz / "vault"
        _vault_de_clases(v)
        config.VAULT_DIR = v
        assert vault.sugerida("Implantación Web") == "04-Knowledge/ASIR/Implantacion Web/Clases"  # sin tildes ni mayúsculas
        assert vault.sugerida("redes") == "04-Knowledge/ASIR/Redes/Clases"
        assert vault.sugerida("SEGURIDAD") == "04-Knowledge/ASIR/Seguridad/Clases"
        assert vault.sugerida("Matemáticas") is None
        assert vault.sugerida("Networking") == "04-Knowledge/Networking"  # sin «Clases»: la carpeta que se llama igual
        assert "04-Knowledge/ASIR/Implantacion Web/Clases" in vault.carpetas()  # 4 niveles


def test_enlaces_automaticos():
    """Cada clase enlaza sola con las carpetas de arriba y con los temas que trata; solo notas que existen y sin repetir."""
    import re
    from bamboo import vault
    with datos_temporales() as raiz:
        v = raiz / "vault"
        _vault_de_clases(v)
        config.VAULT_DIR = v
        antes = sorted(p for p in v.rglob("*") if p.is_file())
        nombre = "Implantación Web"
        carpeta = "04-Knowledge/ASIR/Implantacion Web/Clases"

        def clase(titulo, resumen, fecha="2026-12-05"):
            id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), nombre, fecha, titulo, None, mover=True)
            db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"}],
                                     [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": "Hoy vemos cosas."}])
            db.actualizar_grabacion(id_, estado="listo", resumen_md=resumen)
            return id_

        a = db.asignatura(nombre)
        db.editar_asignatura(a["id"], carpeta_vault=carpeta)
        uno = clase("Python en el servidor", "## Resumen\nSe despliega una app con Python y Gunicorn.")
        g = db.grabacion(uno)

        # Candidatas: la carpeta de la asignatura (sin «Clases») y las notas índice; no el diario ni los chats
        nombres = [r.stem for r in vault.candidatas(g)]
        assert nombres == ["Implantación de aplicativo web Flask PostgreSQL", "Instalación y configuración de Nginx", "Networking",
                           "Programming", "Práctica 4 Implantación de aplicación Python"], nombres
        assert vault.candidatas({**g, "carpeta_vault": None}) is None
        # Sin Gemini: una palabra propia del título (no genérica, no de la asignatura) como palabra entera
        notas = vault.candidatas(g)
        assert [r.stem for r in vault.temas_locales(g, notas)] == ["Práctica 4 Implantación de aplicación Python"]
        mira = lambda resumen: [r.stem for r in vault.temas_locales({**g, "titulo": None, "resumen_md": resumen}, notas)]
        assert mira("Se instala NGINX y PostgreSQL") == ["Instalación y configuración de Nginx",   # 1 de 1 palabras propias
                                                           "Implantación de aplicativo web Flask PostgreSQL"]  # 1 de 2
        assert mira("Hablamos de la implantación de aplicaciones en el servidor web, práctica 4") == []  # solo genéricas
        assert mira("Pythonista y nginxeros") == []                                                   # palabra entera
        assert mira("Programming basics and networking") == ["Networking", "Programming"]
        assert len(vault.temas_locales({**g, "titulo": None, "resumen_md": "nginx python flask postgresql programming networking"}, notas)) == 5
        # Gemini: números válidos, sin repetir, con tope
        assert [r.stem for r in vault.temas_de_gemini(notas, [2, 99, "x", True, 2, 0, -1, 5])] == [
            "Instalación y configuración de Nginx", "Práctica 4 Implantación de aplicación Python"]
        assert vault.temas_de_gemini(notas, []) == [] and len(vault.temas_de_gemini(notas, [1, 2, 3, 4, 5, 1, 2])) == 5

        # La nota: carpeta de arriba que existe (ASIR; «Implantacion Web» no tiene nota y la del diario no cuenta), el tema, sin
        # repetir lo manual, y ninguna nota creada
        db.editar_asignatura(a["id"], enlaces="ASIR")
        db.actualizar_grabacion(uno, enlaces_auto=None)
        texto = vault.componer(db.grabacion(uno), vault._indice())
        enlaces = re.findall(r"^- (?:Clase anterior: )?\[\[([^\]]+)\]\]", texto, re.M)
        assert enlaces == ["ASIR", "Práctica 4 Implantación de aplicación Python"], enlaces
        assert sorted(p for p in v.rglob("*") if p.is_file()) == antes
        # Los temas guardados mandan sobre la regla (la nota se rehace igual) y las notas que ya no existen se omiten
        guardados = vault.guardar_temas(g, notas, [2])
        assert json.loads(guardados) == ["04-Knowledge/ASIR/Implantacion Web/Instalación y configuración de Nginx.md"]
        db.actualizar_grabacion(uno, enlaces_auto=guardados)
        assert "[[Instalación y configuración de Nginx]]" in vault.componer(db.grabacion(uno), vault._indice())
        assert "Práctica 4" not in vault.componer(db.grabacion(uno), vault._indice())
        (v / json.loads(guardados)[0]).unlink()
        assert "Nginx" not in vault.componer(db.grabacion(uno), vault._indice())
        assert vault.guardar_temas(g, None, None) is None and json.loads(vault.guardar_temas(g, [], None)) == []
        assert vault.nombres_enlazados(["- [[ASIR]]", "- [[a/b|Dup]]", "- Clase anterior: [[X]]"]) == ["ASIR", "Dup", "X"]

        # Nombre repetido: el enlace lleva la ruta. Dos notas «ASIR»: ya no es única y no se enlaza
        (v / "04-Knowledge/ASIR.md").write_text("x", encoding="utf-8")
        db.editar_asignatura(a["id"], enlaces="")
        assert "[[ASIR]]" not in vault.componer(db.grabacion(uno), vault._indice())
        (v / "04-Knowledge/ASIR.md").unlink()

        # La nota del proyecto («Bamboo Notes»), si existe y es única, va tras las carpetas de arriba
        (v / "02-Projects/Bamboo Notes").mkdir(parents=True)
        (v / "02-Projects/Bamboo Notes/Bamboo Notes.md").write_text("x", encoding="utf-8")
        texto = vault.componer(db.grabacion(uno), vault._indice())
        assert re.findall(r"^- \[\[([^\]]+)\]\]", texto, re.M)[:2] == ["ASIR", "Bamboo Notes"], texto
        (v / "01-Inbox/Bamboo Notes.md").write_text("x", encoding="utf-8")               # repetida: no se enlaza
        assert "Bamboo Notes]]" not in vault.componer(db.grabacion(uno), vault._indice())
        (v / "01-Inbox/Bamboo Notes.md").unlink()

        # Exportar elige los temas de una clase antigua (sin 'enlaces_auto') con la regla local y los guarda
        dos = clase("Nginx", "## Resumen\nSe configura Nginx.", "2026-12-06")
        db.actualizar_grabacion(dos, enlaces_auto=None)
        (v / "04-Knowledge/ASIR/Implantacion Web/Instalación y configuración de Nginx.md").write_text("x", encoding="utf-8")
        vault.exportar(dos)
        g2 = db.grabacion(dos)
        assert json.loads(g2["enlaces_auto"]) == ["04-Knowledge/ASIR/Implantacion Web/Instalación y configuración de Nginx.md"]
        nota = (v / g2["vault_path"]).read_text(encoding="utf-8")
        assert "[[ASIR]]" in nota and "[[Instalación y configuración de Nginx]]" in nota
        assert vault.estado(g2)[0] == "ok"


def test_temas_con_gemini():
    """Gemini elige los temas en la misma petición; sin Gemini, o si no contesta, vale la regla local."""
    from bamboo import vault
    with datos_temporales() as raiz:
        v = raiz / "vault"
        _vault_de_clases(v)
        config.VAULT_DIR = v
        a = db.asignatura("Implantación Web")
        db.editar_asignatura(a["id"], carpeta_vault="04-Knowledge/ASIR/Implantacion Web/Clases")
        id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Implantación Web", "2026-12-05", None, None, mover=True)
        db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"}],
                                 [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": "Hoy vemos Python."}])
        db.guardar_ajustes(AJUSTES_GEMINI)
        notas = [r.stem for r in vault.candidatas(db.grabacion(id_))]
        numero = lambda titulo: notas.index(titulo) + 1

        def hacer(**respuesta):
            with google_falso(respuesta_gemini(**respuesta)) as (pedidas, _):
                pipeline.run(id_)
            return pedidas[0][2]["contents"][0]["parts"][0]["text"], json.loads(db.grabacion(id_)["enlaces_auto"])

        python, nginx = "Práctica 4 Implantación de aplicación Python", "Instalación y configuración de Nginx"
        enviado, temas = hacer(resumen="## Resumen\nSolo Python.", temas=[numero(nginx), 99, numero(nginx)])
        assert "NOTAS DEL VAULT:\n1. Implantación de aplicativo web Flask PostgreSQL\n" in enviado
        assert f"{numero(python)}. {python}\n" in enviado and "{{" not in enviado
        assert [Path(t).stem for t in temas] == [nginx]           # manda Gemini, aunque el resumen diga Python
        assert hacer(resumen="## Resumen\nSolo Python.", temas=[])[1] == []   # [] vale: ningún tema
        assert [Path(t).stem for t in hacer(resumen="## Resumen\nSolo Python.")[1]] == [python]  # no contestó: regla local
        # En inglés, la lista y la instrucción también
        db.guardar_ajustes({"idioma_resumen": "en"})
        enviado = hacer(titulo="Servers", resumen="## Summary\nPython.", temas=[numero(python)])[0]
        assert "VAULT NOTES:\n1. Implantación de aplicativo" in enviado and "NOTAS DEL VAULT" not in enviado
        db.guardar_ajustes({"idioma_resumen": "es"})
        # Sin carpeta de vault: no se elige nada (se elegirá al exportar) y no se manda lista
        db.editar_asignatura(a["id"], carpeta_vault="")
        with google_falso(respuesta_gemini(temas=[1])) as (pedidas, _):
            pipeline.run(id_)
        assert db.grabacion(id_)["enlaces_auto"] is None
        assert "NOTAS DEL VAULT:\n(ninguna)" in pedidas[0][2]["contents"][0]["parts"][0]["text"]
        # Con Ollama (Gemini apagado): la regla local
        db.editar_asignatura(a["id"], carpeta_vault="04-Knowledge/ASIR/Implantacion Web/Clases")
        db.guardar_ajustes({"gemini_activo": ""})
        cambios = [(summarize, "resumir", lambda lineas, vocabulario="", idioma="es": "## Resumen\nSe instala Nginx."),
                   (summarize, "titulo", lambda resumen, idioma="es": "Nginx"),
                   (summarize, "descargar_modelo", lambda: None), (config, "obligatorio", lambda n: "x")]
        antes = [(m, n, getattr(m, n)) for m, n, _ in cambios]
        try:
            for m, n, nuevo in cambios:
                setattr(m, n, nuevo)
            pipeline.run(id_)
        finally:
            for m, n, viejo in antes:
                setattr(m, n, viejo)
        assert [Path(t).stem for t in json.loads(db.grabacion(id_)["enlaces_auto"])] == [nginx]


def test_nombre_seguro():
    assert notes.nombre_seguro("Redes: capa 2/3?") == "Redes capa 2 3"
    for malo in ["..", ".", "", "   ", "../..", "/etc/passwd", "..\\..", ". . .", ".oculto", "a\x00b\n"]:
        n = notes.nombre_seguro(malo)
        assert n and "/" not in n and "\\" not in n and not n.startswith("."), (malo, n)
        ruta = notes.ruta_nota(malo, "2026-12-02", malo).resolve()
        assert ruta.is_relative_to(config.NOTAS_DIR.resolve()) and ruta.parent != config.NOTAS_DIR.resolve()
    assert len(notes.nombre_seguro("a" * 300)) == 80


@contextmanager
def datos_temporales():
    """Base de datos y carpetas en un directorio de usar y tirar: nunca se toca data/."""
    nombres = ("DATA_DIR", "AUDIO_DIR", "TMP_DIR", "NOTAS_DIR", "DB_PATH", "VAULT_DIR")
    antes = {n: getattr(config, n) for n in nombres}
    with tempfile.TemporaryDirectory() as carpeta:
        raiz = Path(carpeta)
        config.DATA_DIR, config.DB_PATH = raiz, raiz / "app.db"
        config.AUDIO_DIR, config.TMP_DIR, config.NOTAS_DIR = raiz / "audio", raiz / "tmp", raiz / "notas"
        config.VAULT_DIR = None  # nunca el vault de verdad: la prueba del vault crea uno de usar y tirar
        try:
            db.init()
            yield raiz
        finally:
            for n, v in antes.items():
                setattr(config, n, v)


def silencio(ruta: Path) -> Path:
    with wave.open(str(ruta), "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(b"\0\0" * 16000)
    return ruta


def test_color_sin_repetir():
    with datos_temporales():
        colores = [db.asignatura(f"A{i}")["color"] for i in range(len(config.VERDES) + 1)]
        assert colores[:-1] == list(config.VERDES) and colores[-1] == "bambu"  # se repite solo al acabarse


def test_idioma_por_grabacion():
    with datos_temporales() as raiz:
        def subir(asignatura, idioma):
            id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), asignatura, "2026-12-02", None, None,
                                           mover=True, idioma=idioma)
            return db.grabacion(id_)["idioma"]

        assert subir("Redes", "ca") == "ca"      # asignatura nueva: su idioma por defecto pasa a ser ca
        assert subir("Redes", "en") == "en"      # cambio solo para este audio...
        assert subir("Redes", None) == "ca"      # ...el de la asignatura sigue igual
        assert subir("Inglés", None) == "es"
        assert [(a["nombre"], a["idioma"]) for a in db.asignaturas()] == [("Inglés", "es"), ("Redes", "ca")]
        assert [g["id"] for g in db.recientes(3)] == [4, 3, 2]


def test_cola_y_recuperacion():
    with datos_temporales() as raiz:
        ids = [pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Redes", "2026-12-02", None, None, mover=True)
               for _ in range(4)]
        db.actualizar_grabacion(ids[0], estado="listo")
        db.actualizar_grabacion(ids[1], estado="transcribiendo")
        db.actualizar_grabacion(ids[3], estado="error")
        assert [worker.posicion(i) for i in ids] == [None, None, 2, None]  # la que está en marcha cuenta
        assert worker.recuperar() == [ids[1], ids[2]]  # lo cortado vuelve a la cola; listo y error no
        assert [worker.posicion(i) for i in ids] == [None, 1, 2, None]


def test_vault():
    """Exportar a un vault de usar y tirar: enlaces que existen y sin ambigüedad, y nunca pisar lo editado."""
    import re
    from bamboo import vault
    with datos_temporales() as raiz:
        v = raiz / "vault"
        for nota in ("01-Inbox/ASIR.md", "04-Knowledge/Networking/Networking.md", "04-Knowledge/a/Dup.md",
                     "04-Knowledge/b/Dup.md", "00-Core/Templates/Otra.md", "06-Journal/d.md", ".obsidian/x.md"):
            (v / nota).parent.mkdir(parents=True, exist_ok=True)
            (v / nota).write_text("x", encoding="utf-8")
        (v / "04-Knowledge/ASIR/Redes").mkdir(parents=True)
        config.VAULT_DIR = v
        (v / "04-Knowledge/ASIR/Redes/muy/hondo").mkdir(parents=True)
        (v / "04-Knowledge/AI conversations").mkdir()
        assert vault.carpetas() == ["04-Knowledge/a", "04-Knowledge/ASIR", "04-Knowledge/ASIR/Redes",
                                    "04-Knowledge/ASIR/Redes/muy", "04-Knowledge/b",
                                    "04-Knowledge/Networking"]   # solo apuntes, hasta 4 niveles
        assert "04-Knowledge/ASIR/Redes/muy" not in vault.padres() and "04-Knowledge/ASIR/Redes" in vault.padres() \
            and vault.padres()[0] == "04-Knowledge"
        assert vault.etiqueta_carpeta("04-Knowledge/ASIR/Redes") == "ASIR › Redes"
        notas = {n["nombre"]: n for n in vault.notas_enlazables()}
        assert set(notas) == {"ASIR", "Networking", "Dup"} and notas["Networking"]["indice"]  # sin 00-Core ni diario
        assert not notas["ASIR"]["indice"]
        (v / "01-Inbox/ASIR.md").write_text("---\ntype: knowledge\ntags:\n  - asir\n  - indice\n---\n", encoding="utf-8")
        assert vault.notas_enlazables()[0]["nombre"] == "ASIR"                                 # índice por etiqueta
        assert sorted(n["valor"] for n in vault.notas_enlazables() if n["nombre"] == "Dup") == \
            ["04-Knowledge/a/Dup", "04-Knowledge/b/Dup"]                                   # repetida: con su ruta
        assert not [c for c in vault.carpetas() if c.startswith(("00-Core", "06-Journal", ".obsidian"))]
        for mala in ("../..", "/etc", "00-Core", "06-Journal", ".obsidian", "", "no-existe", "01-Inbox",
                     "04-Knowledge/AI conversations", "04-Knowledge/ASIR/Redes/muy/hondo"):
            try:
                vault.carpeta(mala)
                raise AssertionError(mala)
            except config.ErrorBamboo:
                pass
        assert vault.relativa("04-Knowledge/ASIR/../ASIR/Redes/") == "04-Knowledge/ASIR/Redes"
        assert vault.crear_carpeta("04-Knowledge/ASIR", "Sist#emas [1]") == "04-Knowledge/ASIR/Sist emas 1"
        assert vault.validar_enlaces(" ASIR \n\n[[Networking]]\n04-Knowledge/a/Dup") == \
            "ASIR\n[[Networking]]\n04-Knowledge/a/Dup"
        for mal in ("Nope", "Dup", "../fuera"):
            try:
                vault.validar_enlaces(mal)
                raise AssertionError(mal)
            except config.ErrorBamboo:
                pass

        def clase(titulo, fecha):
            id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Redes", fecha, titulo, None, mover=True)
            db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Profesor", "rol": "profesor", "color": "pizarra"}],
                                     [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": "Hola [[Falsa]] y {{title}}"},
                                      {"hablante": "A", "inicio_s": 5, "fin_s": 6, "texto": "Ruidillo", "dudosa": 1}])
            db.actualizar_grabacion(id_, estado="listo", resumen_md="## Resumen\nVer [[Inventada]].")
            return id_

        a = db.asignatura("Redes")
        db.editar_asignatura(a["id"], carpeta_vault="04-Knowledge/ASIR/Redes", enlaces="Networking\n04-Knowledge/a/Dup",
                             grupo_id=db.grupo_id("ASIR"))
        db.editar_grupo(db.grupo_id("ASIR"), "ASIR", "ASIR")
        uno, dos = clase("DHCP #1 [intro]", "2026-12-01"), clase("DNS", "2026-12-03")
        notes.escribir(uno)
        notes.escribir(dos)
        g1, g2 = db.grabacion(uno), db.grabacion(dos)
        assert g1["vault_path"] == "04-Knowledge/ASIR/Redes/2026-12-01 - DHCP 1 intro.md"
        texto = (v / g2["vault_path"]).read_text(encoding="utf-8")
        enlaces = re.findall(r"(?<!\\)\[\[([^\]|]+)", texto)
        assert enlaces == ["ASIR", "Networking", "04-Knowledge/a/Dup", "2026-12-01 - DHCP 1 intro"], enlaces
        indice = vault._indice()
        for e in enlaces:  # cada enlace lleva a una sola nota
            assert e.lower() in indice and len(indice[e.lower()]) == 1 or (v / f"{e}.md").is_file(), e
        assert "{{title}}" in texto and "subject: \"Redes\"" in texto and "  - asir\n  - redes" in texto
        assert "Ruidillo" not in texto                       # lo dudoso no llega al vault
        assert vault.estado(g2)[0] == "ok"

        # Retocar en Bamboo reescribe la nota si sigue intacta, sin cambiarle el nombre
        db.actualizar_grabacion(uno, titulo="Otro título")
        notes.escribir(uno)
        assert db.grabacion(uno)["vault_path"] == g1["vault_path"]
        assert "# Otro título" in (v / g1["vault_path"]).read_text(encoding="utf-8")
        assert f'created: "{g1["creada_en"][:10]}"' in (v / g1["vault_path"]).read_text(encoding="utf-8")
        # Editada en Obsidian: ya no se toca
        (v / g1["vault_path"]).write_text("mío", encoding="utf-8")
        notes.escribir(uno)
        assert (v / g1["vault_path"]).read_text(encoding="utf-8") == "mío"
        assert vault.estado(db.grabacion(uno))[0] == "editada"
        # "Sobrescribir en Obsidian": la misma nota con lo de Bamboo, y una copia de lo que había en data/copias
        vault.exportar(uno, sobrescribir=True)
        assert db.grabacion(uno)["vault_path"] == g1["vault_path"] and vault.estado(db.grabacion(uno))[0] == "ok"
        assert "# Otro título" in (v / g1["vault_path"]).read_text(encoding="utf-8")
        copias = list((config.DATA_DIR / "copias").glob("*.md"))
        assert len(copias) == 1 and copias[0].read_text(encoding="utf-8") == "mío"
        vault.exportar(uno, sobrescribir=True)                         # sin cambios de Oleg: no hace falta otra copia
        assert len(list((config.DATA_DIR / "copias").glob("*.md"))) == 1
        for malo in ("../fuera.md", "04-Knowledge/Redes/no-existe/x.md"):  # fuera del vault o carpeta borrada
            db.actualizar_grabacion(uno, vault_path=malo)
            try:
                vault.exportar(uno, sobrescribir=True)
                raise AssertionError(malo)
            except config.ErrorBamboo:
                pass
        db.actualizar_grabacion(uno, vault_path=g1["vault_path"])
        # Borrada o movida: no se vuelve a crear sola; el botón crea una nueva con otro nombre
        (v / g2["vault_path"]).unlink()
        notes.escribir(dos)
        assert not (v / g2["vault_path"]).exists() and vault.estado(db.grabacion(dos))[0] == "falta"
        vault.exportar(dos, sobrescribir=True)                             # sobrescribir la vuelve a crear en su sitio
        assert (v / g2["vault_path"]).is_file() and vault.estado(db.grabacion(dos))[0] == "ok"
        (v / g2["vault_path"]).unlink()
        vault.exportar(dos, nueva=True)
        assert db.grabacion(dos)["vault_path"] == g2["vault_path"]  # el nombre quedó libre
        vault.exportar(dos, nueva=True)
        assert db.grabacion(dos)["vault_path"].endswith("DNS (2).md")
        # Una clase con el resumen en inglés lleva la plantilla y el texto fijo en inglés; las otras, como siempre
        tres = clase("Routing basics", "2026-12-04")
        db.actualizar_grabacion(tres, resumen_md="## Summary\nWith routes.", resumen_idioma="en")
        notes.escribir(tres)
        ingles = (v / db.grabacion(tres)["vault_path"]).read_text(encoding="utf-8")
        assert "## Related notes" in ingles and "## Transcript" in ingles and "> Redes class on 2026-12-04" in ingles
        assert re.search(r"- Previous class: \[\[2026-12-03 - DNS", ingles) and "Clase de" not in ingles, ingles
        assert "Notas relacionadas" not in ingles and "## Transcripción" not in ingles and "# Routing basics" in ingles
        assert "- Subject: Redes" in (config.DATA_DIR / db.grabacion(tres)["nota_path"]).read_text(encoding="utf-8")
        assert "> Clase de Redes del 2026-12-03" in (v / db.grabacion(dos)["vault_path"]).read_text(encoding="utf-8")
        # Un vault que desaparece no rompe la grabación
        config.VAULT_DIR = raiz / "no-existe"
        notes.escribir(dos)
        assert vault.estado(db.grabacion(dos))[0] == "desactivado"


def frase(id_, hablante, inicio, fin, texto, **extra):
    return {"id": id_, "hablante_id": hablante, "inicio_s": inicio, "fin_s": fin, "texto": texto, **extra}


def test_voces_y_movimientos_validos():
    todos = [frase(1, 10, 0, 6, "Hoy vemos los bucles."), frase(2, 10, 6, 8, "Sí una pregunta."),
             frase(3, 20, 8, 12, "Cuándo se usa while pues cuando"), frase(4, 10, 12, 18, "no sabes cuántas veces."),
             frase(5, 10, 18, 19, "ruido", dudosa=1), frase(6, 20, 19, 20, "Gracias."),
             frase(7, 10, 30, 31, "Vale.")]
    # Cambio de voz: corta, pegada y al otro lado de un cambio de turno
    assert speakers.voces_validas(todos, [{"id": 2, "voz_de": 3}]) == {2: 20}
    assert speakers.voces_validas(todos, [{"id": "2", "voz_de": "3"}, {"id": 2, "voz_de": 1}]) == {2: 20}  # la primera gana
    mal = [{"id": 2, "voz_de": 1},      # la misma voz: no hay nada que cambiar
           {"id": 2, "voz_de": 4},      # no es la de justo al lado
           {"id": 6, "voz_de": 4},      # con una dudosa de por medio
           {"id": 7, "voz_de": 6},      # hueco de más de 3 s
           {"id": 99, "voz_de": 3}, {"id": 2, "voz_de": 99}, {"id": 2}, {"voz_de": 3}, {"id": "x", "voz_de": 3},
           None, "2", [2, 3], {"id": 3, "voz_de": 99}]
    assert speakers.voces_validas(todos, mal) == {}
    larga = [frase(1, 10, 0, 3, "a b c d e f g h i"), frase(2, 20, 3, 5, "otra")]
    assert speakers.voces_validas(larga, [{"id": 1, "voz_de": 2}]) == {}  # 9 palabras
    larga[0].update(texto="a b", fin_s=4)
    assert speakers.voces_validas(larga, [{"id": 1, "voz_de": 2}]) == {}  # 4 s o más
    for protegida in ({"corregida": "mano"}, {"voz_a_mano": 1}, {"hablante_whisper": 10}):
        assert speakers.voces_validas([{**todos[1], **protegida}, todos[2]], [{"id": 2, "voz_de": 3}]) == {}
    assert speakers.voces_validas(todos, [{"id": 2, "voz_de": 3}], excluir={2}) == {}
    # Dos frases no se intercambian la voz: quien la cede no cambia, y quien cambió no la cede
    pareja = [frase(1, 10, 0, 1, "Sí."), frase(2, 20, 1, 2, "No.")]
    assert speakers.voces_validas(pareja, [{"id": 1, "voz_de": 2}, {"id": 2, "voz_de": 1}]) == {1: 20}

    # Palabras: las últimas van al principio de la siguiente, las primeras al final de la anterior
    assert speakers.movimientos_validos(todos, [{"id": 3, "palabras": 2, "a": 4}]) == {
        3: ("Cuándo se usa while", 4), 4: ("pues cuando no sabes cuántas veces.", 3)}
    assert speakers.movimientos_validos(todos, [{"id": "4", "palabras": "1", "a": "3"}]) == {
        4: ("sabes cuántas veces.", 3), 3: ("Cuándo se usa while pues cuando no", 4)}
    mal = [{"id": 3, "palabras": 5, "a": 4}, {"id": 3, "palabras": 0, "a": 4}, {"id": 3, "palabras": -1, "a": 4},
           {"id": 3, "palabras": 1, "a": 1},   # no es de al lado
           {"id": 2, "palabras": 1, "a": 1},   # la misma voz
           {"id": 6, "palabras": 1, "a": 4},   # con una dudosa de por medio
           {"id": 4, "palabras": 4, "a": 3},   # se quedaría sin palabras
           {"id": 99, "palabras": 1, "a": 4}, {"id": 3, "palabras": 1}, {"id": 3, "palabras": "x", "a": 4}, None, "3"]
    assert speakers.movimientos_validos(todos, mal) == {}
    assert speakers.movimientos_validos(todos, [{"id": 3, "palabras": 1, "a": 4}], ocupadas={4}) == {}
    for protegida in ({"corregida": "mano"}, {"voz_a_mano": 1}, {"movida_con": 9}):
        assert speakers.movimientos_validos([todos[2], {**todos[3], **protegida}], [{"id": 3, "palabras": 1, "a": 4}]) == {}
    dos = [{"id": 3, "palabras": 1, "a": 4}, {"id": 4, "palabras": 1, "a": 3}, {"id": 3, "palabras": 2, "a": 4}]
    assert len(speakers.movimientos_validos(todos, dos)) == 2  # cada frase entra en un solo movimiento


def test_pipeline_cambios_de_voz():
    datos = [("A", 0, 6, "Hoy vemos los bucles.", 0), ("A", 6, 8, "Sí una pregunta.", 0),
             ("B", 8, 12, "Cuándo se usa while pues cuando", 0), ("A", 12, 18, "no sabes cuántas veces.", 0),
             ("A", 18, 19, "ruido", 1), ("B", 19, 20, "Gracias.", 0), ("A", 40, 50, "Hasta mañana a todos.", 0)]
    voces = [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"},
             {"etiqueta": "B", "nombre": "Ana", "rol": "alumno", "color": "cielo"}]

    def estado(id_):
        return [(s["texto"], s["hablante_id"], s["hablante_whisper"], s["corregida"], s["movida_con"])
                for s in db.segmentos(id_)]

    with datos_temporales() as raiz:
        id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Python", "2026-12-05", None, None, mover=True)
        db.guardar_transcripcion(id_, voces, [{"hablante": h, "inicio_s": i, "fin_s": f, "texto": x, "dudosa": d}
                                              for h, i, f, x, d in datos])
        db.guardar_ajustes(AJUSTES_GEMINI)
        f = [s["id"] for s in db.segmentos(id_)]
        a, b = (h["id"] for h in sorted(db.hablantes(id_), key=lambda h: h["etiqueta"]))
        respuesta = respuesta_gemini(
            cambios_voz=[{"id": f[1], "voz_de": f[2]},      # buena
                         {"id": f[5], "voz_de": f[3]},      # con una dudosa de por medio
                         {"id": f[0], "voz_de": 99999}, "basura"],
            mover=[{"id": f[2], "palabras": 2, "a": f[3]}, {"id": f[6], "palabras": 1, "a": f[5]}])
        with google_falso(respuesta) as (pedidas, _):
            pipeline.run(id_)
        assert estado(id_) == [
            ("Hoy vemos los bucles.", a, None, None, None), ("Sí una pregunta.", b, a, None, None),
            ("Cuándo se usa while", b, None, "gemini", f[3]),
            ("pues cuando no sabes cuántas veces.", a, None, "gemini", f[2]),
            ("ruido", a, None, None, None), ("Gracias.", b, None, None, None),
            ("Hasta mañana a todos.", a, None, None, None)]
        assert db.segmentos(id_)[2]["texto_whisper"] == "Cuándo se usa while pues cuando"
        assert db.segmentos(id_)[2]["inicio_s"] == 8 and db.segmentos(id_)[2]["fin_s"] == 12  # los tiempos no se tocan
        assert "ruido" not in pedidas[0][2]["contents"][0]["parts"][0]["text"]
        assert db.grabacion(id_)["estado"] == "listo"

        # Otra pasada con lo mismo (Reintentar, Regenerar): no se acumula nada ni se devuelve lo cambiado
        antes = estado(id_)
        with google_falso(respuesta):
            pipeline.run(id_)
        assert estado(id_) == antes
        # Una respuesta con las listas rotas no tira el resumen bueno
        rota = json.loads(respuesta_gemini()["candidates"][0]["content"]["parts"][1]["text"])
        rota.update(cambios_voz="mal", mover=[1, None, {"id": "x"}])
        with google_falso({"modelVersion": "g", "candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": json.dumps(rota)}]}}]}):
            pipeline.run(id_)
        assert db.grabacion(id_)["resumen_origen"] == "gemini:g" and estado(id_) == antes

        # Volver al original: la voz y, con el texto, las dos frases del movimiento
        assert db.volver_al_original(f[1]) and db.volver_al_original(f[2])
        assert estado(id_)[:4] == [
            ("Hoy vemos los bucles.", a, None, None, None), ("Sí una pregunta.", a, None, None, None),
            ("Cuándo se usa while pues cuando", b, None, "mano", None),
            ("no sabes cuántas veces.", a, None, "mano", None)]
        assert not db.volver_al_original(f[1])  # ya está como estaba
        with google_falso(respuesta):  # y Gemini ya no lo repite: es decisión tuya
            pipeline.run(id_)
        assert estado(id_)[:4] == [
            ("Hoy vemos los bucles.", a, None, None, None), ("Sí una pregunta.", a, None, None, None),
            ("Cuándo se usa while pues cuando", b, None, "mano", None),
            ("no sabes cuántas veces.", a, None, "mano", None)]

        # Un cambio de voz tuyo también se puede deshacer, y Gemini no lo cambia
        seg = db.segmentos(id_)[6]
        db.cambiar_hablante_segmento(seg, b)
        assert estado(id_)[6] == ("Hasta mañana a todos.", b, a, None, None) and db.segmentos(id_)[6]["voz_a_mano"] == 1
        with google_falso(respuesta_gemini(cambios_voz=[{"id": f[6], "voz_de": f[5]}])):
            pipeline.run(id_)
        assert estado(id_)[6][1:3] == (b, a)
        assert db.volver_al_original(f[6]) and estado(id_)[6][1:3] == (a, None)


def test_deshacer_con_la_otra_frase_editada_o_la_voz_unida():
    with datos_temporales() as raiz:
        id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), "Python", "2026-12-05", None, None, mover=True)
        db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"},
                                       {"etiqueta": "B", "nombre": "Ana", "rol": "alumno", "color": "cielo"}], [
            {"hablante": h, "inicio_s": i, "fin_s": i + 4, "texto": x, "dudosa": 0}
            for h, i, x in [("A", 0, "Dime pues cuando"), ("B", 4, "no sabes cuántas veces"), ("A", 8, "Vale.")]])
        a, b = (h["id"] for h in sorted(db.hablantes(id_), key=lambda h: h["etiqueta"]))
        f = [s["id"] for s in db.segmentos(id_)]
        db.guardar_de_gemini(id_, {}, {"resumen_md": "x"}, {f[2]: b}, speakers.movimientos_validos(
            db.segmentos(id_), [{"id": f[0], "palabras": 2, "a": f[1]}]))
        assert [s["texto"] for s in db.segmentos(id_)] == ["Dime", "pues cuando no sabes cuántas veces", "Vale."]
        db.editar_texto(f[1], "Pues cuando no sepas cuántas veces.")  # el otro lado, a mano
        marcas = {s["id"]: (s["texto_original"], s["voz_original"]) for s in _anotadas(id_)}
        assert marcas == {f[0]: (None, None), f[1]: ("no sabes cuántas veces", None),
                          f[2]: (None, "Jesús")}  # f[0] no puede volver solo: repetiría palabras de f[1]
        assert db.volver_al_original(f[0]) is False
        assert db.volver_al_original(f[2]) and [s["hablante_id"] for s in db.segmentos(id_)][2] == a
        assert db.volver_al_original(f[1])  # deshacer la editada devuelve las dos
        assert [s["texto"] for s in db.segmentos(id_)] == ["Dime pues cuando", "no sabes cuántas veces", "Vale."]
        # Una voz que ya no existe: no se restaura, pero tampoco se queda colgada
        db.guardar_de_gemini(id_, {}, {"resumen_md": "x"}, {f[0]: b})
        db.unir_hablantes(db.hablantes(id_)[0], b)  # A desaparece dentro de B
        assert db.volver_al_original(f[0]) is False
        assert db.segmentos(id_)[0]["hablante_whisper"] is None


def _anotadas(id_):
    segmentos = db.segmentos(id_)
    speakers.anotar(segmentos, {h["id"]: h for h in db.hablantes(id_)})
    return segmentos


def _en(funcion):
    """Ejecuta la prueba con la interfaz en inglés y vuelve siempre al español."""
    i18n.fijar("en")
    try:
        return funcion()
    finally:
        i18n.fijar("es")


def respuesta_json(datos: dict):
    """Lo que devuelve Google cuando se le pide un JSON libre (PDF y prompt de un tema)."""
    return {"modelVersion": "gemini-9-flash", "candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": json.dumps(datos)}]}}]}


def _clase_lista(raiz, asignatura, titulo, fecha, texto, tema_id=None):
    """Una clase terminada, con transcripción y resumen, y su nota de data/notas (y la del vault, si la asignatura la tiene)."""
    id_ = pipeline.crear_grabacion(silencio(raiz / "a.wav"), asignatura, fecha, titulo, None, mover=True)
    db.guardar_transcripcion(id_, [{"etiqueta": "A", "nombre": "Jesús", "rol": "profesor", "color": "bambu"}],
                             [{"hablante": "A", "inicio_s": 0, "fin_s": 5, "texto": texto}])
    db.actualizar_grabacion(id_, estado="listo", resumen_md=f"## Resumen\n{texto} Cae en el examen.", resumen_idioma="es")
    if tema_id:
        db.poner_tema(id_, tema_id)
    notes.escribir(id_)
    return id_


def test_temas_en_la_base():
    with datos_temporales():
        redes, python = db.asignatura("Redes"), db.asignatura("Python")
        dhcp = db.crear_tema(redes["id"], "DHCP")
        assert db.crear_tema(python["id"], "DHCP")  # el mismo nombre en otra asignatura vale
        for repetido in ("DHCP", "dhcp"):  # dentro de una asignatura no se repite, ni cambiando mayúsculas
            try:
                db.crear_tema(redes["id"], repetido)
                raise AssertionError(repetido)
            except config.ErrorBamboo:
                pass
        dns = db.crear_tema(redes["id"], "DNS")
        try:
            db.editar_tema(dns, nombre="dhcp")
            raise AssertionError("renombrar")
        except config.ErrorBamboo:
            pass
        db.editar_tema(dns, nombre="DNS y zonas")
        uno = pipeline.crear_grabacion(silencio(Path(tempfile.mkdtemp()) / "a.wav"), "Redes", "2026-12-01", "Uno", None, mover=True)
        otra = pipeline.crear_grabacion(silencio(Path(tempfile.mkdtemp()) / "a.wav"), "Python", "2026-12-01", "Otra", None, mover=True)
        db.poner_tema(uno, dhcp)
        assert db.grabacion(uno)["tema"] == "DHCP" and db.grabacion(uno)["tema_id"] == dhcp
        assert [(t["nombre"], t["total"]) for t in db.temas(redes["id"])] == [("DHCP", 1), ("DNS y zonas", 0)]
        assert [g["id"] for g in db.listar(tema_id=dhcp)] == [uno] and db.listar(tema_id=dhcp)[0]["tema"] == "DHCP"
        try:  # una clase solo puede estar en temas de su asignatura
            db.poner_tema(otra, dhcp)
            raise AssertionError("otra asignatura")
        except config.ErrorBamboo:
            pass
        db.poner_tema(uno, dns)  # un solo tema: cambiar mueve la clase
        assert [t["total"] for t in db.temas(redes["id"])] == [0, 1]
        db.borrar_tema(dns)  # la clase se queda, sin tema
        assert db.grabacion(uno)["tema_id"] is None and db.grabacion(uno)["tema"] is None
        db.poner_tema(uno, dhcp)
        db.poner_tema(uno, None)
        assert db.grabacion(uno)["tema_id"] is None


def test_migracion_de_temas():
    """Una base de la versión anterior (con clases) pasa a la nueva sin perder nada."""
    import sqlite3
    with datos_temporales() as raiz:
        config.DB_PATH.unlink()
        con = sqlite3.connect(config.DB_PATH)
        for sql in sorted(db.MIGRACIONES.glob("*.sql")):
            numero = int(sql.name.split("_")[0])
            if numero < 12:
                con.executescript(f"BEGIN;\n{sql.read_text()}\nPRAGMA user_version = {numero};\nCOMMIT;")
        con.execute("INSERT INTO asignaturas (nombre, color) VALUES ('Redes', 'bambu')")
        con.execute("INSERT INTO grabaciones (uuid, ext, asignatura_id, fecha) VALUES ('u', 'wav', 1, '2026-12-01')")
        con.commit()
        con.close()
        db.init()
        g = db.grabacion(1)
        assert g["tema_id"] is None and g["asignatura"] == "Redes"
        with db.conectar() as con:
            assert con.execute("PRAGMA user_version").fetchone()[0] >= 12
        t = db.crear_tema(1, "DHCP")
        db.poner_tema(1, t)
        with db.conectar() as con:
            con.execute("DELETE FROM grabaciones")
            con.execute("DELETE FROM asignaturas WHERE id = 1")  # sus temas se van con ella
        assert db.tema(t) is None


def test_limpiar_html():
    bueno = '<h2>Título</h2><p class="x">Hola <strong>mundo</strong> y &lt;script&gt;</p><table><tr><td colspan="2">a</td></tr></table>'
    assert temas.limpiar_html(bueno) == '<h2>Título</h2><p class="x">Hola <strong>mundo</strong> y &lt;script&gt;</p>' \
        '<table><tr><td colspan="2">a</td></tr></table>'
    peligroso = (
        '<script>alert(1)</script><p onclick="x()" style="color:red" ONMOUSEOVER=y>a'
        '<a href="http://malo.example/x">enlace</a><a href="javascript:alert(1)">js</a><a href="#ancla">ancla</a></p>'
        '<iframe src="http://x"></iframe><img src="http://127.0.0.1:9/x.png"><img src="data:image/png;base64,AAAA" alt="ok">'
        '<img src="data:image/svg+xml;base64,AAAA"><link rel="stylesheet" href="http://x"><style>p{background:url(http://x)}</style>'
        '<form action="http://x"><input name="a"></form><object data="x"></object>'
        '<SVG VIEWBOX="0 0 9 9" ONLOAD="x()" xmlns="http://www.w3.org/2000/svg"><rect x="1" fill="url(http://malo/x)" stroke="url(#a)"/>'
        '<image href="http://x/y.png"/><use href="http://x/y.svg#a"/><foreignObject><p>dentro</p></foreignObject>'
        '<a href="#x"><circle r="2" style="fill:url(http://x)"/></a><text x="1">Texto</text></SVG>fin<script>sin cerrar')
    limpio = temas.limpiar_html(peligroso)
    for malo in ("script", "alert", "onclick", "onload", "onmouseover", "style", "http", "javascript", "iframe", "<link",
                 "<form", "<input", "<object", "<image", "<use", "foreignobject", "dentro", "image/svg", "xmlns", "<img>"):
        assert malo not in limpio.lower(), (malo, limpio)
    assert '<a href="#ancla">ancla</a>' in limpio and '<img src="data:image/png;base64,AAAA" alt="ok">' in limpio
    assert '<svg viewbox="0 0 9 9"><rect x="1" stroke="url(#a)"></rect>' in limpio
    assert '<text x="1">Texto</text></svg>fin' in limpio
    assert temas.limpiar_html("<div><p>sin cerrar<b>negrita") == "<div><p>sin cerrar<b>negrita</b></p></div>"
    assert temas.limpiar_html("<script><script>x</script>y</script>z") == "yz"  # como el navegador: el script acaba en el primer </script>
    assert temas.limpiar_html("<p>a</p></div></svg>b") == "<p>a</p>b"


def test_carpeta_de_descargas():
    with datos_temporales() as raiz:
        buena = raiz / "descargas"
        buena.mkdir()
        assert temas.validar_carpeta(f"  {buena} ") == buena.resolve()
        assert temas.carpeta_descargas({"carpeta_descargas": str(buena)}) == buena.resolve()
        (raiz / "archivo.txt").write_text("x")
        solo_lectura = raiz / "lectura"
        solo_lectura.mkdir()
        solo_lectura.chmod(0o500)
        try:
            for mala in ("", "   ", "relativa/carpeta", str(raiz / "no-existe"), str(raiz / "archivo.txt"), "no\0cero",
                         *([str(solo_lectura)] if solo_lectura.stat().st_uid != 0 else [])):
                try:
                    temas.validar_carpeta(mala)
                    raise AssertionError(repr(mala))
                except config.ErrorBamboo:
                    pass
        finally:
            solo_lectura.chmod(0o700)
        assert temas.carpeta_por_defecto().is_absolute()
        # Nunca pisa un PDF que ya está (ni con un nombre con barras)
        uno = temas.guardar_sin_pisar(buena, "Redes - DHCP/../x", b"%PDF-uno")
        dos = temas.guardar_sin_pisar(buena, "Redes - DHCP/../x", b"%PDF-dos")
        assert uno.parent == dos.parent == buena and uno != dos and uno.read_bytes() == b"%PDF-uno"
        assert dos.name == uno.stem + " (2).pdf" and sorted(p.name for p in buena.iterdir()) == sorted([uno.name, dos.name])


def test_pdf_sin_red():
    """WeasyPrint no pide nada a internet aunque el HTML lo intente: solo lee direcciones data:."""
    import http.server
    import threading
    visitas = []

    class Cuenta(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            visitas.append(self.path)
            self.send_response(404)
            self.end_headers()

        log_message = lambda *a: None

    servidor = http.server.HTTPServer(("127.0.0.1", 0), Cuenta)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{servidor.server_port}"
        cuerpo = (f'<img src="{url}/a.png"><link rel="stylesheet" href="{url}/b.css"><style>@import "{url}/c.css";'
                  f'p {{ background: url({url}/d.png) }}</style><p>Texto</p><img src="file:///etc/hostname">')
        pdf = temas.construir_pdf("DHCP", "Redes", cuerpo, "es")
    finally:
        servidor.shutdown()
    assert pdf.startswith(b"%PDF") and not visitas, visitas


def test_pdf_del_tema():
    with datos_temporales() as raiz:
        descargas = raiz / "descargas"
        descargas.mkdir()
        redes = db.asignatura("Redes")
        db.editar_asignatura(redes["id"], vocabulario="DHCP, Netplan")
        tema = db.crear_tema(redes["id"], "DHCP y direccionamiento")
        sin_clases = temas.clases_listas(tema)
        assert sin_clases == []
        _clase_lista(raiz, "Redes", "Intro DHCP", "2026-12-03", "Segunda sobre DHCP.", tema)
        _clase_lista(raiz, "Redes", "Direcciones", "2026-12-01", "Primera sobre direcciones.", tema)
        _clase_lista(raiz, "Redes", "Sin tema", "2026-12-05", "Otro asunto.")
        assert [g["titulo"] for g in temas.clases_listas(tema)] == ["Direcciones", "Intro DHCP"]  # por fecha, solo las del tema
        html = ("<h2>Qué es</h2><p>" + "El DHCP reparte direcciones IP. " * 12 + "</p><script>alert(1)</script>"
                '<figure class="esquema"><svg viewBox="0 0 200 100" onload="x()"><rect width="100" height="50"/></svg></figure>')
        respuesta = respuesta_json({"descripcion": "Trata de [[DHCP]] y de las IP.", "html": html})

        def generar(**ajustes):
            db.guardar_ajustes({**AJUSTES_GEMINI, "carpeta_descargas": str(descargas), **ajustes})
            with google_falso(respuesta) as (pedidas, _):
                return temas.generar_pdf(tema), pedidas

        ruta, pedidas = generar()
        assert len(pedidas) == 1 and ruta.parent == descargas.resolve() and ruta.suffix == ".pdf"
        assert ruta.read_bytes().startswith(b"%PDF") and ruta.name == "Redes - DHCP y direccionamiento.pdf"
        enviado = pedidas[0][2]["contents"][0]["parts"][0]["text"]
        assert enviado.index("Primera sobre direcciones") < enviado.index("Segunda sobre DHCP")  # en orden
        assert "Otro asunto" not in enviado and "DHCP, Netplan" in enviado and "{{" not in enviado
        assert "[00:00] PROFESOR (Jesús): Primera sobre direcciones." in enviado and "«Redes»" in enviado
        assert str(raiz) not in enviado  # Gemini no ve rutas del PC
        t = db.tema(tema)
        assert t["pdf_path"] == str(ruta) and t["pdf_fecha"] and t["descripcion"] == "Trata de DHCP y de las IP."
        otra, _ = generar()  # otro PDF: no pisa el anterior
        assert otra.name == "Redes - DHCP y direccionamiento (2).pdf" and ruta.is_file() and db.tema(tema)["pdf_path"] == str(otra)

        # Los fallos no gastan una petición (o no dejan nada a medias)
        for ajustes, texto in (({"carpeta_descargas": str(raiz / "no-existe")}, "no existe"),
                               ({"gemini_activo": ""}, "Gemini")):
            db.guardar_ajustes({**AJUSTES_GEMINI, "carpeta_descargas": str(descargas), **ajustes})
            with google_falso() as (pedidas, _):
                try:
                    temas.generar_pdf(tema)
                    raise AssertionError(texto)
                except config.ErrorBamboo as e:
                    assert texto in str(e) and not pedidas
        db.guardar_ajustes({**AJUSTES_GEMINI, "carpeta_descargas": str(descargas)})
        for malo in (respuesta_json({"descripcion": "x", "html": "<p>corto</p>"}), respuesta_json({"descripcion": "x"}),
                     respuesta_json({"html": 7, "descripcion": "x"})):
            with google_falso(malo):
                try:
                    temas.generar_pdf(tema)
                    raise AssertionError("respuesta mala")
                except config.ErrorBamboo:
                    pass
        assert sorted(p.name for p in descargas.iterdir()) == sorted([ruta.name, otra.name])
        vacio = db.crear_tema(redes["id"], "Vacío")
        try:
            with google_falso():
                temas.generar_pdf(vacio)
            raise AssertionError("sin clases")
        except config.ErrorBamboo as e:
            assert "clases terminadas" in str(e)
        # Una sola petición a la vez por tema
        with temas.ocupado(tema, "pdf"):
            try:
                with temas.ocupado(tema, "pdf"):
                    raise AssertionError("doble")
            except config.ErrorBamboo:
                pass
            with temas.ocupado(tema, "prompt"):
                pass
        with temas.ocupado(tema, "pdf"):
            pass


def _vault_con_temas(raiz):
    v = raiz / "vault"
    for nota in ("04-Knowledge/ASIR/ASIR.md", "04-Knowledge/ASIR/Redes/Redes.md", "04-Knowledge/Bamboo Notes.md"):
        (v / nota).parent.mkdir(parents=True, exist_ok=True)
        (v / nota).write_text("x", encoding="utf-8")
    (v / "04-Knowledge/ASIR/Redes/Clases").mkdir(parents=True)
    config.VAULT_DIR = v
    a = db.asignatura("Redes")
    db.editar_asignatura(a["id"], carpeta_vault="04-Knowledge/ASIR/Redes/Clases", grupo_id=db.grupo_id("ASIR"))
    db.editar_grupo(db.grupo_id("ASIR"), "ASIR", "ASIR")
    return v, a


def test_temas_en_el_vault():
    from bamboo import vault
    with datos_temporales() as raiz:
        v, a = _vault_con_temas(raiz)
        uno = _clase_lista(raiz, "Redes", "Intro DHCP", "2026-12-01", "Hola.")
        dos = _clase_lista(raiz, "Redes", "Direcciones", "2026-12-03", "Adiós.")
        temas_dir = v / "04-Knowledge/ASIR/Redes/Temas"
        assert not temas_dir.exists()                      # la carpeta no aparece hasta que hay una nota de tema
        t = db.crear_tema(a["id"], "DHCP: [1]")
        vault.sincronizar_tema(t)
        tema = db.tema(t)
        assert tema["vault_path"] == "04-Knowledge/ASIR/Redes/Temas/DHCP 1.md" and temas_dir.is_dir()
        texto = (v / tema["vault_path"]).read_text(encoding="utf-8")
        assert texto.startswith("---\ntype: knowledge\n") and "# DHCP: [1]" in texto.replace("\\", "")
        assert all(f"- [[{n}]]" in texto for n in ("ASIR", "Redes", "Bamboo Notes")) and "## Clases\n\n- (ninguna)" in texto
        assert "(Todavía no se ha generado.)" in texto and vault.estado(tema)[0] == "ok"
        assert "DHCP 1" not in [c.stem for c in vault.candidatas(db.grabacion(uno))]  # las notas de tema no se ofrecen a Gemini

        # Las clases del tema: la nota del tema las enlaza y cada clase enlaza el tema
        notas = {i: db.grabacion(i)["vault_path"] for i in (uno, dos)}
        assert "[[DHCP 1]]" not in (v / notas[uno]).read_text(encoding="utf-8")
        for id_ in (uno, dos):
            db.poner_tema(id_, t)
            vault.sincronizar(id_)
        vault.sincronizar_tema(t)
        texto = (v / tema["vault_path"]).read_text(encoding="utf-8")
        assert f"- [[{Path(notas[uno]).stem}]]\n- [[{Path(notas[dos]).stem}]]" in texto
        assert "- [[DHCP 1]]" in (v / notas[uno]).read_text(encoding="utf-8")
        assert "[[DHCP 1]]" in (v / notas[dos]).read_text(encoding="utf-8")
        assert "DHCP 1" in " ".join(vault.nombres_enlazados(vault.enlaces_de(db.grabacion(uno), vault._indice())[0]))

        # La descripción y el PDF salen en la nota; la nota la actualiza Bamboo mientras nadie la toque
        db.editar_tema(t, descripcion="Trata de [[Falsa]] y DHCP.", pdf_path="/home/x/Redes - DHCP.pdf", pdf_fecha="2026-12-09")
        vault.sincronizar_tema(t)
        texto = (v / tema["vault_path"]).read_text(encoding="utf-8")
        assert r"Trata de \[\[Falsa]] y DHCP." in texto and "`/home/x/Redes - DHCP.pdf` (2026-12-09)" in texto
        # Si se borra una clase, la nota deja de listarla (sin enlace roto)
        db.poner_tema(dos, None)
        vault.sincronizar_tema(t)
        assert Path(notas[dos]).stem not in (v / tema["vault_path"]).read_text(encoding="utf-8")

        # Editada en Obsidian: no se toca. Sobrescribir sí, con copia de lo editado
        ruta = v / tema["vault_path"]
        ruta.write_text(ruta.read_text(encoding="utf-8") + "\nMi apunte.\n", encoding="utf-8")
        assert vault.estado(db.tema(t))[0] == "editada"
        db.editar_tema(t, descripcion="Otra descripción.")
        vault.sincronizar_tema(t)
        assert "Mi apunte." in ruta.read_text(encoding="utf-8") and "Otra descripción." not in ruta.read_text(encoding="utf-8")
        vault.exportar_tema(t, sobrescribir=True)
        assert "Mi apunte." not in ruta.read_text(encoding="utf-8") and "Otra descripción." in ruta.read_text(encoding="utf-8")
        copias = list((config.DATA_DIR / "copias").glob("* - DHCP 1.md"))
        assert len(copias) == 1 and "Mi apunte." in copias[0].read_text(encoding="utf-8")
        assert vault.estado(db.tema(t))[0] == "ok"
        # Movida o borrada: Bamboo no la vuelve a crear sola; sobrescribir sí, en el mismo sitio
        ruta.unlink()
        vault.sincronizar_tema(t)
        assert not ruta.exists() and vault.estado(db.tema(t))[0] == "falta"
        vault.exportar_tema(t, sobrescribir=True)
        assert ruta.is_file()
        # Un nombre que ya existe en el vault: se numera, nunca dos notas con el mismo nombre
        (v / "04-Knowledge/ASIR/Redes/Teoría.md").write_text("x", encoding="utf-8")
        otro = db.crear_tema(a["id"], "Teoría")
        vault.sincronizar_tema(otro)
        assert db.tema(otro)["vault_path"] == "04-Knowledge/ASIR/Redes/Temas/Teoría (2).md"
        # Sin carpeta de vault en la asignatura: no se crea nada
        db.editar_asignatura(a["id"], carpeta_vault="")
        sin = db.crear_tema(a["id"], "Sin carpeta")
        vault.sincronizar_tema(sin)
        assert db.tema(sin)["vault_path"] is None
        # En inglés, el texto fijo de la nota también
        db.editar_asignatura(a["id"], carpeta_vault="04-Knowledge/ASIR/Redes/Clases")
        db.guardar_ajustes({"idioma_resumen": "en"})
        ingles = db.crear_tema(a["id"], "English topic")
        vault.sincronizar_tema(ingles)
        nota = (v / db.tema(ingles)["vault_path"]).read_text(encoding="utf-8")
        assert "## Classes" in nota and "## Related notes" in nota and "(Not generated yet.)" in nota and "## Clases" not in nota


def test_prompt_de_tutor():
    with datos_temporales() as raiz:
        v, a = _vault_con_temas(raiz)
        db.editar_asignatura(a["id"], vocabulario="DHCP")
        t = db.crear_tema(a["id"], "DHCP")
        uno = _clase_lista(raiz, "Redes", "Intro DHCP", "2026-12-01", "Hola DHCP.", t)
        _clase_lista(raiz, "Redes", "Sin vault aún", "2026-12-02", "Segunda.", t)
        from bamboo import vault
        vault.sincronizar_tema(t)
        pdf = raiz / "Redes - DHCP.pdf"
        pdf.write_bytes(b"%PDF-x")
        db.editar_tema(t, pdf_path=str(pdf), pdf_fecha="2026-12-09")
        db.guardar_ajustes(AJUSTES_GEMINI)
        borrador = "Eres un tutor de DHCP.\n\n{{RUTAS}}\n\nEmpieza saludando."
        with google_falso(respuesta_json({"prompt": borrador})) as (pedidas, _):
            prompt = temas.generar_prompt_tutor(t)
        enviado = pedidas[0][2]["contents"][0]["parts"][0]["text"]
        assert "Hola DHCP." in enviado and "{{RUTAS}}" in enviado and str(raiz) not in enviado  # Gemini no ve rutas
        assert "Cae en el examen" in enviado and "[00:00] PROFESOR" not in enviado  # los resúmenes, no las transcripciones
        g, tema = db.grabacion(uno), db.tema(t)
        rutas = {v / tema["vault_path"], v / g["vault_path"], config.DATA_DIR / g["nota_path"], pdf}
        assert len(rutas) == 4 and all(f": {r}" in prompt for r in rutas) and "{{RUTAS}}" not in prompt
        assert prompt.startswith("Eres un tutor de DHCP.") and prompt.endswith("Empieza saludando.")
        assert db.tema(t)["prompt_tutor"] == prompt and db.tema(t)["prompt_fecha"]
        # Una ruta que no existe no se pone; si Gemini no deja el hueco, la lista va al final; y el texto sale en inglés
        pdf.unlink()
        db.guardar_ajustes({"idioma_resumen": "en"})
        with google_falso(respuesta_json({"prompt": "You are a tutor."})) as (pedidas, _):
            prompt = temas.generar_prompt_tutor(t)
        assert "You are a tutor.\n\nFiles you have to read:\n- Topic note in Obsidian: " in prompt and "pdf" not in prompt.lower()
        assert "Class 2026-12-01 - Intro DHCP (note in Obsidian): " in prompt
        assert "Rules" not in pedidas[0][2]["contents"][0]["parts"][0]["text"] and "You have to write a prompt" in \
            pedidas[0][2]["contents"][0]["parts"][0]["text"]
        for malo in (respuesta_json({"prompt": " "}), respuesta_json({"otro": "x"}), respuesta_json({"prompt": 3})):
            with google_falso(malo):
                try:
                    temas.generar_prompt_tutor(t)
                    raise AssertionError("respuesta mala")
                except config.ErrorBamboo:
                    pass
        assert db.tema(t)["prompt_tutor"] == prompt  # lo que falla no pisa el prompt guardado


def test_prompts_de_temas():
    for nombre in ("pdf_tema", "tutor"):
        es = (config.PROMPTS_DIR / f"{nombre}.txt").read_text(encoding="utf-8")
        en = (config.PROMPTS_DIR / f"{nombre}.en.txt").read_text(encoding="utf-8")
        assert re.findall(r"\{\{(\w+)\}\}", es) == re.findall(r"\{\{(\w+)\}\}", en), nombre
        for marca in (r"(?m)^- ", r"(?m)^\d\. "):
            assert len(re.findall(marca, es)) == len(re.findall(marca, en)), (nombre, marca)
        assert "English" in en and not re.search(r"[áéíóúñ¿¡]", en.replace("«", "").replace("»", "")), nombre
        assert "español" in es and "English" not in es, nombre
    assert temas.HUECO_RUTAS in (config.PROMPTS_DIR / "tutor.txt").read_text(encoding="utf-8")


def test_i18n():
    # En español nada cambia, tenga o no traducción
    assert i18n.t("Ajustes de {}", "Redes") == "Ajustes de Redes" and i18n.t("Texto nuevo") == "Texto nuevo"

    def en():
        assert i18n.t("Ajustes de {}", "Redes") == "Settings of Redes"
        assert i18n.t("Texto que no está") == "Texto que no está"          # sin traducción: el español, no un error
        assert i18n.t("{} clases", 3) == "3 classes" and i18n.t("{} en {}", "2 clases", 2026) == "2 clases in 2026"
        # Mensajes ya compuestos (errores guardados en la base): se reconocen por su forma, también por dentro
        assert i18n.t("Falta HF_TOKEN en .env") == "HF_TOKEN is missing in .env"
        assert i18n.t("El texto pasa de 1500 caracteres.") == "The text is over 1500 characters."
        assert i18n.t("clave principal: error 429 de Google: sin cupo; clave de respaldo: no hay conexión con Google") == \
            "primary key: Google error 429: sin cupo; backup key: no connection to Google"
        assert i18n.t("Hay 2 notas «ASIR»: escribe su ruta (carpeta/nombre).\nNo existe la nota «X».") == \
            "There are 2 notes «ASIR»: type its path (folder/name).\nThe note «X» does not exist."
        assert i18n.t("Profesor") == "Teacher" and i18n.mes(12) == "December" and i18n.mes(9, corto=True) == "Sep"
        # El HTML de las plantillas solo se fía de sus propios textos: los datos se escapan
        assert str(i18n.html("Hay <b>{}</b>", "<i>")) == "Hay <b>&lt;i&gt;</b>"
        assert [h["nombre"] for h in speakers.construir_hablantes([seg("A", 0, 9), seg("B", 9, 10), seg("D", 10, 11)])][:2] \
            == ["Teacher", "Speaker 2"]
        assert i18n.textos_js(["Hoy", "Texto que no está"])["textos"] == {"Hoy": "Today"}
        assert i18n.textos_js([])["meses"][0] == "January" and i18n.textos_js([])["dias"] == "MTWTFSS"

    _en(en)
    assert i18n.mes(12) == "diciembre" and i18n.textos_js(["Hoy"])["textos"] == {}
    i18n.fijar("xx")  # un idioma desconocido cae en español
    assert i18n.actual() == "es"


def test_i18n_todo_traducido():
    """Cada texto marcado con _() en plantillas, JavaScript y código tiene su traducción."""
    from bamboo import web
    raiz = Path(__file__).resolve().parent.parent / "bamboo"
    claves = {}
    for f in raiz.glob("templates/*.html"):  # _("...") y _h('...')
        for m in re.finditer(r"\b_h?\(\s*(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)')", f.read_text(encoding="utf-8")):
            claves[m.group(1) or m.group(2)] = f.name
    for c in i18n.claves_js(raiz / "static"):
        claves[c] = "js"
    py = re.compile(r"(?:(?:ErrorBamboo|Fallo|i18n\.t)\(|HTTPException\(\d+,|_fallo\(\d+,)\s*(f?)\"((?:[^\"\\]|\\.)*)\"")
    for f in raiz.glob("*.py"):
        if f.name not in ("i18n.py", "traducciones.py"):
            for m in py.finditer(f.read_text(encoding="utf-8")):
                claves[re.sub(r"\{[^{}]*\}", "{}", m.group(2)) if m.group(1) else m.group(2)] = f.name
    # Lo que se traduce por variable: constantes de la web, claves de Gemini y las cifras de Inicio
    for valor in [*web.ESTADOS.values(), *web.ROLES.values(), *web.COLORES.values(), *web.TEMAS.values(),
                  *config.VERDES.values(), *config.IDIOMAS.values(), *gemini.CLAVES.values(), "asignaturas", "clases",
                  "de audio", "procesándose", "Inicio", "Asignaturas", "Clases", "Buscar", "Subir audio",
                  *(m.group(1) for m in re.finditer(r'"(Sin grupo|Todas)"', "Sin grupo Todas"))]:
        claves[valor] = "constantes"
    # Las constantes con el texto en varias líneas (SOLO_PC, SIN_FRASES, vault.estado) también
    claves.update({web.SOLO_PC: "web.py", db.SIN_FRASES: "db.py"})
    claves = {k: o for k, o in claves.items() if k not in ("\\n", "; ") and not k.endswith(" ")}  # separadores y trozos
    claves["No se pudo cargar el modelo de alineado de este idioma (¿sin conexión para descargarlo?). Reintenta."] = "pipeline.py"
    sin = {k: o for k, o in claves.items() if k not in EN and k not in IGUALES}
    assert not sin, f"sin traducir: {sin}"
    for es, en in EN.items():  # los huecos del español y del inglés cuadran
        assert es.count("{}") == en.count("{}") or "{0}" in en, es
        assert "\"" not in en or "<" in en, en  # un " rompería los atributos title="..." de las plantillas


if __name__ == "__main__":
    for nombre, prueba in list(globals().items()):
        if nombre.startswith("test_"):
            prueba()
            print("ok", nombre)
    assert "torch" not in sys.modules, "la lógica pura no debe cargar torch"

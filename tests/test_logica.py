"""Pruebas de la lógica pura: uv run python tests/test_logica.py"""

import sys
import tempfile
import wave
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bamboo import config, db, notes, pipeline, speakers, summarize, worker  # noqa: E402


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

    def resumir(lineas, vocabulario=""):
        pedido.update(lineas=lineas, vocabulario=vocabulario)
        return "## Resumen\nBucles."

    cambios = [(pipeline, "_transcribir", lambda g, wav: crudos), (pipeline.audio, "a_wav", lambda *a: None),
               (summarize, "liberar_gpu", lambda: None), (summarize, "descargar_modelo", lambda: None),
               (summarize, "resumir", resumir), (summarize, "titulo", lambda resumen: "Bucles"),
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
                                    "04-Knowledge/b", "04-Knowledge/Networking"]   # solo apuntes, hasta 3 niveles
        assert "04-Knowledge/ASIR/Redes" not in vault.padres() and vault.padres()[0] == "04-Knowledge"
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
                     "04-Knowledge/AI conversations", "04-Knowledge/ASIR/Redes/muy"):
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
        # Borrada o movida: no se vuelve a crear sola; el botón crea una nueva con otro nombre
        (v / g2["vault_path"]).unlink()
        notes.escribir(dos)
        assert not (v / g2["vault_path"]).exists() and vault.estado(db.grabacion(dos))[0] == "falta"
        vault.exportar(dos, nueva=True)
        assert db.grabacion(dos)["vault_path"] == g2["vault_path"]  # el nombre quedó libre
        vault.exportar(dos, nueva=True)
        assert db.grabacion(dos)["vault_path"].endswith("DNS (2).md")
        # Un vault que desaparece no rompe la grabación
        config.VAULT_DIR = raiz / "no-existe"
        notes.escribir(dos)
        assert vault.estado(db.grabacion(dos))[0] == "desactivado"


if __name__ == "__main__":
    for nombre, prueba in list(globals().items()):
        if nombre.startswith("test_"):
            prueba()
            print("ok", nombre)
    assert "torch" not in sys.modules, "la lógica pura no debe cargar torch"

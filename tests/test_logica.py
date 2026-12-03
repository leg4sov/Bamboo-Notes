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


def test_rango_y_muestras():
    assert speakers.rango_hablantes(None) == (None, None)
    assert speakers.rango_hablantes(1) == (1, 2)
    assert speakers.rango_hablantes(5) == (4, 6)
    segs = [seg("A", 0, 1), seg("A", 10, 19), seg("A", 20, 25), seg("A", 30, 37), seg("B", 40, 90)]
    assert [s["inicio_s"] for s in speakers.fragmentos_muestra(segs, "A")] == [10, 20, 30]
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
        texto = summarize._prompt(nombre, **{valor: "x"})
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
    nombres = ("DATA_DIR", "AUDIO_DIR", "TMP_DIR", "NOTAS_DIR", "DB_PATH")
    antes = {n: getattr(config, n) for n in nombres}
    with tempfile.TemporaryDirectory() as carpeta:
        raiz = Path(carpeta)
        config.DATA_DIR, config.DB_PATH = raiz, raiz / "app.db"
        config.AUDIO_DIR, config.TMP_DIR, config.NOTAS_DIR = raiz / "audio", raiz / "tmp", raiz / "notas"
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


if __name__ == "__main__":
    for nombre, prueba in list(globals().items()):
        if nombre.startswith("test_"):
            prueba()
            print("ok", nombre)
    assert "torch" not in sys.modules, "la lógica pura no debe cargar torch"

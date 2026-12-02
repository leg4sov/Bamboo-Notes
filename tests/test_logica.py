"""Pruebas de la lógica pura: uv run python tests/test_logica.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bamboo import config, notes, speakers, summarize  # noqa: E402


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


if __name__ == "__main__":
    for nombre, prueba in list(globals().items()):
        if nombre.startswith("test_"):
            prueba()
            print("ok", nombre)
    assert "torch" not in sys.modules, "la lógica pura no debe cargar torch"

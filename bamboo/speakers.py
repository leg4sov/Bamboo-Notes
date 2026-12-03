"""Lógica de hablantes. Funciones puras: reciben listas y devuelven listas, sin base de datos ni GPU."""

from bamboo.config import PALETA

DESCONOCIDO = "DESCONOCIDO"
PLEGAR_SI_TURNO_MENOS_DE_S = 20
AVISO_TURNO_DESDE_S = 20
AVISO_TOTAL_MAS_DE_S = 60
MUESTRA_N_FRAGMENTOS = 3


def rango_hablantes(n_personas: int | None) -> tuple[int | None, int | None]:
    """Mínimo y máximo de voces para pyannote: el número del usuario es solo aproximado."""
    if n_personas is None:
        return None, None
    return max(1, n_personas - 1), n_personas + 1


def tiempo_por_hablante(segmentos: list[dict], clave: str = "hablante_id") -> dict:
    total: dict = {}
    for s in segmentos:
        total[s[clave]] = total.get(s[clave], 0.0) + s["fin_s"] - s["inicio_s"]
    return total


def construir_hablantes(segmentos: list[dict]) -> list[dict]:
    """El que más habla es el profesor; el resto, alumnos numerados por tiempo hablado."""
    tiempos = tiempo_por_hablante(segmentos, "hablante")
    etiquetas = sorted((e for e in tiempos if e != DESCONOCIDO), key=lambda e: -tiempos[e])
    hablantes = []
    for i, etiqueta in enumerate(etiquetas):
        nombre, rol = ("Profesor", "profesor") if i == 0 else (f"Hablante {i + 1}", "alumno")
        hablantes.append({"etiqueta": etiqueta, "nombre": nombre, "rol": rol})
    if DESCONOCIDO in tiempos:
        hablantes.append({"etiqueta": DESCONOCIDO, "nombre": "Desconocido", "rol": "otro"})
    for i, h in enumerate(hablantes):
        h["color"] = PALETA[i % len(PALETA)]
    return hablantes


def tono(hablante: dict) -> str:
    """Color con el que se pinta una voz: el elegido a mano; si no, bambú para el profesor y el suyo para el resto."""
    if hablante["color_elegido"]:
        return hablante["color_elegido"]
    return "bambu" if hablante["rol"] == "profesor" else hablante["color"]


def agrupar_turnos(segmentos: list[dict]) -> list[dict]:
    """Une los segmentos seguidos del mismo hablante en un turno."""
    turnos: list[dict] = []
    for s in segmentos:
        if not turnos or turnos[-1]["hablante_id"] != s["hablante_id"]:
            turnos.append({"hablante_id": s["hablante_id"], "inicio_s": s["inicio_s"], "segmentos": []})
        turno = turnos[-1]
        turno["segmentos"].append(s)
        turno["fin_s"] = s["fin_s"]
        turno["duracion_s"] = turno["fin_s"] - turno["inicio_s"]
    return turnos


def marcar_plegado(turnos: list[dict], roles: dict) -> list[dict]:
    """Las intervenciones cortas de quien no es el profesor salen plegadas."""
    return [{**t, "plegado": roles[t["hablante_id"]] != "profesor" and t["duracion_s"] < PLEGAR_SI_TURNO_MENOS_DE_S}
            for t in turnos]


def sugerir_union(turnos: list[dict], roles: dict) -> list:
    """Voces que hablan tanto que quizá sean el profesor partido en dos."""
    total: dict = {}
    largo = set()
    for t in turnos:
        h = t["hablante_id"]
        if roles[h] == "profesor":
            continue
        total[h] = total.get(h, 0.0) + t["duracion_s"]
        if t["duracion_s"] >= AVISO_TURNO_DESDE_S:
            largo.add(h)
    return [h for h in total if h in largo or total[h] > AVISO_TOTAL_MAS_DE_S]


def fragmentos_muestra(segmentos: list[dict], hablante_id) -> list[dict]:
    """Los fragmentos más largos de una voz, para escucharla y ponerle nombre."""
    suyos = [s for s in segmentos if s["hablante_id"] == hablante_id]
    largos = sorted(suyos, key=lambda s: s["inicio_s"] - s["fin_s"])[:MUESTRA_N_FRAGMENTOS]
    return sorted(largos, key=lambda s: s["inicio_s"])


def mmss(segundos: float) -> str:
    s = int(segundos)
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"

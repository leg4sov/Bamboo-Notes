"""SQLite con la librería estándar: una conexión por operación y migraciones con user_version."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from bamboo import config

MIGRACIONES = Path(__file__).resolve().parent / "migraciones"


@contextmanager
def conectar():
    con = sqlite3.connect(config.DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")  # es por conexión
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init() -> None:
    for carpeta in (config.DATA_DIR, config.AUDIO_DIR, config.TMP_DIR, config.NOTAS_DIR):
        carpeta.mkdir(parents=True, exist_ok=True)
    with conectar() as con:
        con.execute("PRAGMA journal_mode = WAL")
        version = con.execute("PRAGMA user_version").fetchone()[0]
        for sql in sorted(MIGRACIONES.glob("*.sql")):
            numero = int(sql.name.split("_")[0])
            if numero > version:
                # En una transacción: si la migración falla a medias, no queda nada aplicado.
                con.executescript(f"BEGIN;\n{sql.read_text()}\nPRAGMA user_version = {numero};\nCOMMIT;")


def asignatura(nombre: str, idioma: str | None = None) -> dict:
    """La asignatura con ese nombre, creándola si no existe. 'idioma' solo se usa al crearla:
    queda como su idioma por defecto y nunca cambia el de una que ya existe."""
    with conectar() as con:
        total = con.execute("SELECT COUNT(*) FROM asignaturas").fetchone()[0]
        con.execute("INSERT OR IGNORE INTO asignaturas (nombre, color, idioma) VALUES (?, ?, ?)",
                    (nombre, config.PALETA[total % len(config.PALETA)], idioma or "es"))
        return dict(con.execute("SELECT * FROM asignaturas WHERE nombre = ?", (nombre,)).fetchone())


def asignaturas() -> list[dict]:
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT a.*, COUNT(g.id) AS total FROM asignaturas a LEFT JOIN grabaciones g ON g.asignatura_id = a.id "
            "GROUP BY a.id ORDER BY a.nombre COLLATE NOCASE")]


def listar(asignatura_id: int | None = None, desde: str = "", hasta: str = "") -> list[dict]:
    """Las grabaciones del panel, la clase más reciente primero. Un filtro vacío no filtra."""
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT g.id, g.titulo, g.fecha, g.estado, g.duracion_s, a.nombre AS asignatura, a.color "
            "FROM grabaciones g JOIN asignaturas a ON a.id = g.asignatura_id "
            "WHERE (:asignatura IS NULL OR g.asignatura_id = :asignatura) "
            "AND (:desde = '' OR g.fecha >= :desde) AND (:hasta = '' OR g.fecha <= :hasta) "
            "ORDER BY g.fecha DESC, g.id DESC",
            {"asignatura": asignatura_id, "desde": desde, "hasta": hasta})]


def recientes(cuantas: int = 5) -> list[dict]:
    """Las últimas subidas, la más nueva primero."""
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT g.id, g.titulo, g.fecha, g.estado, g.error, g.idioma, g.duracion_s, a.nombre AS asignatura "
            "FROM grabaciones g JOIN asignaturas a ON a.id = g.asignatura_id ORDER BY g.id DESC LIMIT ?",
            (cuantas,))]


def insertar_grabacion(**campos) -> int:
    columnas = ", ".join(campos)  # nombres escritos en el código, nunca del usuario
    huecos = ", ".join("?" * len(campos))
    with conectar() as con:
        return con.execute(f"INSERT INTO grabaciones ({columnas}) VALUES ({huecos})",
                           tuple(campos.values())).lastrowid


def actualizar_grabacion(id_: int, **campos) -> None:
    asignaciones = ", ".join(f"{c} = ?" for c in campos)
    with conectar() as con:
        con.execute(f"UPDATE grabaciones SET {asignaciones} WHERE id = ?", (*campos.values(), id_))


def grabacion(id_: int) -> dict | None:
    with conectar() as con:
        fila = con.execute(
            "SELECT g.*, a.nombre AS asignatura, a.color, a.vocabulario "
            "FROM grabaciones g JOIN asignaturas a ON a.id = g.asignatura_id WHERE g.id = ?", (id_,)).fetchone()
    return dict(fila) if fila else None


def hablantes(grabacion_id: int) -> list[dict]:
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT * FROM hablantes WHERE grabacion_id = ? ORDER BY id", (grabacion_id,))]


def segmentos(grabacion_id: int) -> list[dict]:
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT * FROM segmentos WHERE grabacion_id = ? ORDER BY inicio_s, id", (grabacion_id,))]


def guardar_transcripcion(grabacion_id: int, nuevos_hablantes: list[dict], nuevos_segmentos: list[dict]) -> None:
    """Todo en una transacción: o quedan todos los segmentos o ninguno."""
    with conectar() as con:
        ids = {}
        for h in nuevos_hablantes:
            ids[h["etiqueta"]] = con.execute(
                "INSERT INTO hablantes (grabacion_id, etiqueta, nombre, rol, color) VALUES (?, ?, ?, ?, ?)",
                (grabacion_id, h["etiqueta"], h["nombre"], h["rol"], h["color"])).lastrowid
        con.executemany(
            "INSERT INTO segmentos (grabacion_id, hablante_id, inicio_s, fin_s, texto) VALUES (?, ?, ?, ?, ?)",
            [(grabacion_id, ids[s["hablante"]], s["inicio_s"], s["fin_s"], s["texto"]) for s in nuevos_segmentos])


def hablante(id_: int) -> dict | None:
    with conectar() as con:
        fila = con.execute("SELECT * FROM hablantes WHERE id = ?", (id_,)).fetchone()
    return dict(fila) if fila else None


def segmento(id_: int) -> dict | None:
    with conectar() as con:
        fila = con.execute("SELECT * FROM segmentos WHERE id = ?", (id_,)).fetchone()
    return dict(fila) if fila else None


def editar_hablante(id_: int, nombre: str, rol: str, color_elegido: str | None) -> None:
    with conectar() as con:
        con.execute("UPDATE hablantes SET nombre = ?, rol = ?, color_elegido = ? WHERE id = ?",
                    (nombre, rol, color_elegido, id_))


def _de_la_misma_grabacion(con, grabacion_id: int, hablante_id: int) -> dict:
    """Un formulario manipulado o caducado no puede mezclar voces de dos grabaciones."""
    fila = con.execute("SELECT * FROM hablantes WHERE id = ? AND grabacion_id = ?",
                       (hablante_id, grabacion_id)).fetchone()
    if not fila:
        raise config.ErrorBamboo("Ese hablante no es de esta grabación. Recarga la página.")
    return dict(fila)


def unir_hablantes(origen: dict, destino_id: int) -> None:
    """Todo lo de 'origen' pasa a 'destino' y 'origen' desaparece, en una sola transacción."""
    if destino_id == origen["id"]:
        raise config.ErrorBamboo("No se puede unir un hablante consigo mismo.")
    with conectar() as con:
        _de_la_misma_grabacion(con, origen["grabacion_id"], destino_id)
        con.execute("UPDATE segmentos SET hablante_id = ? WHERE hablante_id = ?", (destino_id, origen["id"]))
        if origen["rol"] == "profesor":
            con.execute("UPDATE hablantes SET rol = 'profesor' WHERE id = ?", (destino_id,))
        con.execute("DELETE FROM hablantes WHERE id = ?", (origen["id"],))


def cambiar_hablante_segmento(seg: dict, hablante_id: int) -> None:
    with conectar() as con:
        _de_la_misma_grabacion(con, seg["grabacion_id"], hablante_id)
        con.execute("UPDATE segmentos SET hablante_id = ? WHERE id = ?", (hablante_id, seg["id"]))


def editar_texto(segmento_id: int, texto: str) -> None:
    with conectar() as con:
        con.execute("UPDATE segmentos SET texto = ? WHERE id = ?", (texto, segmento_id))

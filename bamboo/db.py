"""SQLite con la librería estándar: una conexión por operación y migraciones con user_version."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from bamboo import config, speakers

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
    config.DB_PATH.chmod(0o600)  # guarda las claves de Gemini: solo tu usuario


def ajustes() -> dict[str, str]:
    """Los ajustes generales de la web. Lleva las claves de Gemini: no pasarlo entero a una plantilla ni a un log."""
    with conectar() as con:
        return {f["clave"]: f["valor"] for f in con.execute("SELECT clave, valor FROM ajustes")}


def guardar_ajustes(valores: dict[str, str]) -> None:
    """Un valor vacío borra el ajuste."""
    with conectar() as con:
        for clave, valor in valores.items():
            if valor:
                con.execute("INSERT OR REPLACE INTO ajustes (clave, valor) VALUES (?, ?)", (clave, valor))
            else:
                con.execute("DELETE FROM ajustes WHERE clave = ?", (clave,))


def asignatura(nombre: str, idioma: str | None = None) -> dict:
    """La asignatura con ese nombre, creándola si no existe. 'idioma' solo se usa al crearla:
    queda como su idioma por defecto y nunca cambia el de una que ya existe."""
    with conectar() as con:
        # Color por defecto: el verde menos usado (en orden), para que no se repitan mientras queden libres.
        usados = [f[0] for f in con.execute("SELECT color FROM asignaturas")]
        color = min(config.VERDES, key=usados.count)
        con.execute("INSERT OR IGNORE INTO asignaturas (nombre, color, idioma) VALUES (?, ?, ?)",
                    (nombre, color, idioma or "es"))
        return dict(con.execute("SELECT * FROM asignaturas WHERE nombre = ?", (nombre,)).fetchone())


def asignaturas() -> list[dict]:
    """Ordenadas por grupo (las sueltas al final) y luego por nombre, como se ven en la barra lateral."""
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT a.*, COALESCE(gr.nombre, '') AS grupo, COUNT(g.id) AS total FROM asignaturas a "
            "LEFT JOIN grupos gr ON gr.id = a.grupo_id LEFT JOIN grabaciones g ON g.asignatura_id = a.id "
            "GROUP BY a.id ORDER BY gr.nombre IS NULL, gr.nombre COLLATE NOCASE, a.nombre COLLATE NOCASE")]


def asignatura_por_id(id_: int) -> dict | None:
    with conectar() as con:
        fila = con.execute("SELECT a.*, gr.nombre AS grupo, gr.enlaces AS enlaces_grupo FROM asignaturas a "
                           "LEFT JOIN grupos gr ON gr.id = a.grupo_id WHERE a.id = ?", (id_,)).fetchone()
    return dict(fila) if fila else None


def editar_asignatura(id_: int, **campos) -> None:
    """Campos escritos en el código (web.py), nunca nombres que lleguen del usuario."""
    asignaciones = ", ".join(f"{c} = ?" for c in campos)
    try:
        with conectar() as con:
            con.execute(f"UPDATE asignaturas SET {asignaciones} WHERE id = ?", (*campos.values(), id_))
    except sqlite3.IntegrityError as e:
        raise config.ErrorBamboo("Ya hay otra asignatura con ese nombre.") from e


def grupos() -> list[dict]:
    with conectar() as con:
        return [dict(f) for f in con.execute("SELECT * FROM grupos ORDER BY nombre COLLATE NOCASE")]


def grupo(id_: int) -> dict | None:
    with conectar() as con:
        fila = con.execute("SELECT * FROM grupos WHERE id = ?", (id_,)).fetchone()
    return dict(fila) if fila else None


def grupo_id(nombre: str) -> int:
    """El grupo con ese nombre, creándolo si no existe."""
    with conectar() as con:
        con.execute("INSERT OR IGNORE INTO grupos (nombre) VALUES (?)", (nombre,))
        return con.execute("SELECT id FROM grupos WHERE nombre = ?", (nombre,)).fetchone()[0]


def editar_grupo(id_: int, nombre: str, enlaces: str) -> None:
    try:
        with conectar() as con:
            con.execute("UPDATE grupos SET nombre = ?, enlaces = ? WHERE id = ?", (nombre, enlaces, id_))
    except sqlite3.IntegrityError as e:
        raise config.ErrorBamboo("Ya hay otro grupo con ese nombre.") from e


def borrar_grupo(id_: int) -> None:
    """Sus asignaturas se quedan, sin grupo (ON DELETE SET NULL)."""
    with conectar() as con:
        con.execute("DELETE FROM grupos WHERE id = ?", (id_,))


def listar(asignatura_id: int | None = None, desde: str = "", hasta: str = "", grupo_id: int | None = None,
           texto: str = "", tema_id: int | None = None) -> list[dict]:
    """Las grabaciones, la clase más reciente primero. Un filtro vacío no filtra.
    'texto' se busca en el título, el resumen y la transcripción."""
    patron = "%" + texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT g.id, g.titulo, g.fecha, g.estado, g.duracion_s, g.tema_id, t.nombre AS tema, "
            "a.nombre AS asignatura, a.color FROM grabaciones g JOIN asignaturas a ON a.id = g.asignatura_id "
            "LEFT JOIN temas t ON t.id = g.tema_id "
            "WHERE (:asignatura IS NULL OR g.asignatura_id = :asignatura) "
            "AND (:grupo IS NULL OR a.grupo_id = :grupo) AND (:tema IS NULL OR g.tema_id = :tema) "
            "AND (:desde = '' OR g.fecha >= :desde) AND (:hasta = '' OR g.fecha <= :hasta) "
            "AND (:texto = '' OR g.titulo LIKE :patron ESCAPE '\\' OR g.resumen_md LIKE :patron ESCAPE '\\' "
            "     OR EXISTS (SELECT 1 FROM segmentos s WHERE s.grabacion_id = g.id AND s.texto LIKE :patron ESCAPE '\\')) "
            "ORDER BY g.fecha DESC, g.id DESC",
            {"asignatura": asignatura_id, "grupo": grupo_id, "tema": tema_id, "desde": desde, "hasta": hasta,
             "texto": texto, "patron": patron})]


# --- Temas -----------------------------------------------------------------------------------------------
def temas(asignatura_id: int) -> list[dict]:
    """Los temas de una asignatura, por nombre, con cuántas clases tiene cada uno."""
    with conectar() as con:
        return [dict(f) for f in con.execute(
            "SELECT t.*, COUNT(g.id) AS total FROM temas t LEFT JOIN grabaciones g ON g.tema_id = t.id "
            "WHERE t.asignatura_id = ? GROUP BY t.id ORDER BY t.nombre", (asignatura_id,))]


def tema(id_: int) -> dict | None:
    """El tema con lo de su asignatura que hace falta para su nota del vault y su prompt."""
    with conectar() as con:
        fila = con.execute(
            "SELECT t.*, a.nombre AS asignatura, a.color, a.vocabulario, a.carpeta_vault, a.enlaces, "
            "gr.nombre AS grupo, gr.enlaces AS enlaces_grupo FROM temas t JOIN asignaturas a ON a.id = t.asignatura_id "
            "LEFT JOIN grupos gr ON gr.id = a.grupo_id WHERE t.id = ?", (id_,)).fetchone()
    return dict(fila) if fila else None


def crear_tema(asignatura_id: int, nombre: str) -> int:
    try:
        with conectar() as con:
            return con.execute("INSERT INTO temas (asignatura_id, nombre) VALUES (?, ?)",
                               (asignatura_id, nombre)).lastrowid
    except sqlite3.IntegrityError as e:
        raise config.ErrorBamboo("Ya hay otro tema con ese nombre en esta asignatura.") from e


def editar_tema(id_: int, **campos) -> None:
    """Campos escritos en el código (web.py, temas.py), nunca nombres que lleguen del usuario."""
    asignaciones = ", ".join(f"{c} = ?" for c in campos)
    try:
        with conectar() as con:
            con.execute(f"UPDATE temas SET {asignaciones} WHERE id = ?", (*campos.values(), id_))
    except sqlite3.IntegrityError as e:
        raise config.ErrorBamboo("Ya hay otro tema con ese nombre en esta asignatura.") from e


def borrar_tema(id_: int) -> None:
    """Sus clases se quedan, sin tema (ON DELETE SET NULL)."""
    with conectar() as con:
        con.execute("DELETE FROM temas WHERE id = ?", (id_,))


def poner_tema(grabacion_id: int, tema_id: int | None) -> None:
    """La clase pasa a ese tema (o se queda sin tema). Solo vale un tema de su propia asignatura."""
    with conectar() as con:
        if tema_id is not None and not con.execute(
                "SELECT 1 FROM temas t JOIN grabaciones g ON g.asignatura_id = t.asignatura_id "
                "WHERE t.id = ? AND g.id = ?", (tema_id, grabacion_id)).fetchone():
            raise config.ErrorBamboo("Ese tema no es de la asignatura de esta clase.")
        con.execute("UPDATE grabaciones SET tema_id = ? WHERE id = ?", (tema_id, grabacion_id))


def clase_anterior(g: dict) -> dict | None:
    """La clase anterior de la misma asignatura que ya está en el vault (para enlazarla)."""
    with conectar() as con:
        fila = con.execute(
            "SELECT * FROM grabaciones WHERE asignatura_id = ? AND vault_path IS NOT NULL AND id != ? "
            "AND (fecha < ? OR (fecha = ? AND id < ?)) ORDER BY fecha DESC, id DESC LIMIT 1",
            (g["asignatura_id"], g["id"], g["fecha"], g["fecha"], g["id"])).fetchone()
    return dict(fila) if fila else None


def rutas_vault() -> list[str]:
    """Las notas de clase que Bamboo ya ha dejado en el vault."""
    with conectar() as con:
        return [f[0] for f in con.execute("SELECT vault_path FROM grabaciones WHERE vault_path IS NOT NULL")]


def borrar_grabacion(id_: int) -> None:
    """Sus hablantes y segmentos se van con ella (ON DELETE CASCADE)."""
    with conectar() as con:
        con.execute("DELETE FROM grabaciones WHERE id = ?", (id_,))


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


def _actualizar(con, id_: int, campos: dict) -> None:
    asignaciones = ", ".join(f"{c} = ?" for c in campos)
    con.execute(f"UPDATE grabaciones SET {asignaciones} WHERE id = ?", (*campos.values(), id_))


def actualizar_grabacion(id_: int, **campos) -> None:
    with conectar() as con:
        _actualizar(con, id_, campos)


def guardar_de_gemini(grabacion_id: int, correcciones: dict[int, str], campos: dict,
                      voces: dict[int, int] | None = None, movimientos: dict[int, tuple] | None = None) -> None:
    """Frases corregidas, voces cambiadas, palabras movidas y resumen, en una transacción. Lo de antes queda guardado
    la primera vez (texto_whisper, hablante_whisper) para poder volver. Una frase que ya no se puede tocar (la
    corregiste a mano mientras tanto) se salta; un movimiento solo vale si valen sus dos frases."""
    with conectar() as con:
        con.executemany(
            "UPDATE segmentos SET texto_whisper = COALESCE(texto_whisper, texto), texto = ?, corregida = 'gemini' "
            "WHERE id = ? AND grabacion_id = ? AND corregida IS NOT 'mano'",
            [(texto, id_, grabacion_id) for id_, texto in correcciones.items()])
        con.executemany(
            "UPDATE segmentos SET hablante_whisper = hablante_id, hablante_id = ? WHERE id = ? AND grabacion_id = ? "
            "AND corregida IS NOT 'mano' AND voz_a_mano = 0 AND hablante_whisper IS NULL",
            [(voz, id_, grabacion_id) for id_, voz in (voces or {}).items()])
        for id_, (_, otra) in (movimientos or {}).items():
            if id_ > otra:  # cada movimiento viene dos veces, una por frase
                continue
            libres = con.execute("SELECT COUNT(*) FROM segmentos WHERE id IN (?, ?) AND grabacion_id = ? "
                                 "AND corregida IS NOT 'mano' AND movida_con IS NULL", (id_, otra, grabacion_id))
            if libres.fetchone()[0] == 2:
                for frase in (id_, otra):
                    con.execute("UPDATE segmentos SET texto_whisper = COALESCE(texto_whisper, texto), texto = ?, "
                                "corregida = 'gemini', movida_con = ? WHERE id = ?",
                                (movimientos[frase][0], movimientos[frase][1], frase))
        _actualizar(con, grabacion_id, campos)


def grabacion(id_: int) -> dict | None:
    with conectar() as con:
        fila = con.execute(
            "SELECT g.*, a.nombre AS asignatura, a.color, a.vocabulario, a.carpeta_vault, a.enlaces, "
            "gr.nombre AS grupo, gr.enlaces AS enlaces_grupo, t.nombre AS tema, t.vault_path AS tema_vault_path "
            "FROM grabaciones g JOIN asignaturas a ON a.id = g.asignatura_id LEFT JOIN grupos gr ON gr.id = a.grupo_id "
            "LEFT JOIN temas t ON t.id = g.tema_id WHERE g.id = ?", (id_,)).fetchone()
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
            "INSERT INTO segmentos (grabacion_id, hablante_id, inicio_s, fin_s, texto, dudosa) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(grabacion_id, ids[s["hablante"]], s["inicio_s"], s["fin_s"], s["texto"], s.get("dudosa", 0))
             for s in nuevos_segmentos])


def borrar_transcripcion(con, grabacion_id: int) -> None:
    """Frases y voces fuera, para volver a transcribir. Va dentro de la transacción de quien llama."""
    con.execute("DELETE FROM segmentos WHERE grabacion_id = ?", (grabacion_id,))  # antes: apuntan a las voces
    con.execute("DELETE FROM hablantes WHERE grabacion_id = ?", (grabacion_id,))


def descartar_aviso(hablante_id: int) -> None:
    with conectar() as con:
        con.execute("UPDATE hablantes SET aviso_descartado = 1 WHERE id = ?", (hablante_id,))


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
        # Quien une dos voces responde de sus frases: dejan de ser dudosas.
        con.execute("UPDATE segmentos SET hablante_id = ?, dudosa = 0 WHERE hablante_id = ?", (destino_id, origen["id"]))
        if origen["rol"] == "profesor":
            con.execute("UPDATE hablantes SET rol = 'profesor' WHERE id = ?", (destino_id,))
        con.execute("DELETE FROM hablantes WHERE id = ?", (origen["id"],))


def cambiar_hablante_segmento(seg: dict, hablante_id: int) -> None:
    with conectar() as con:
        _de_la_misma_grabacion(con, seg["grabacion_id"], hablante_id)
        # Decisión tuya: queda la voz de antes por si quieres volver, y Gemini ya no la cambia.
        con.execute("UPDATE segmentos SET dudosa = 0, hablante_whisper = COALESCE(hablante_whisper, hablante_id), "
                    "voz_a_mano = 1 WHERE id = ? AND hablante_id != ?", (seg["id"], hablante_id))
        con.execute("UPDATE segmentos SET hablante_id = ? WHERE id = ?", (hablante_id, seg["id"]))


def editar_texto(segmento_id: int, texto: str) -> None:
    """Una frase corregida a mano deja de ser dudosa, y Gemini ya no la cambia."""
    with conectar() as con:
        con.execute("UPDATE segmentos SET texto_whisper = COALESCE(texto_whisper, texto), texto = ?, "
                    "corregida = 'mano', dudosa = 0 WHERE id = ? AND texto != ?", (texto, segmento_id, texto))


def volver_al_original(segmento_id: int) -> bool:
    """El texto que oyó Whisper y la voz que oyó pyannote. Cuenta como decisión tuya: Gemini no lo vuelve a cambiar.
    Si la frase formaba parte de un movimiento de palabras, la de al lado también vuelve (salvo que la hayas editado
    a mano: entonces el texto se queda como está, para no repetir palabras). True si algo cambió."""
    with conectar() as con:
        s = con.execute("SELECT * FROM segmentos WHERE id = ?", (segmento_id,)).fetchone()
        if not s:
            return False
        hecho = False
        par = con.execute("SELECT * FROM segmentos WHERE id = ? AND movida_con = ?",
                          (s["movida_con"], segmento_id)).fetchone() if s["movida_con"] else None
        if s["texto_whisper"] is not None and not (par and par["corregida"] == "mano"):
            sql = "UPDATE segmentos SET texto = texto_whisper, texto_whisper = NULL, corregida = 'mano', movida_con = NULL " \
                  "WHERE id = ? AND texto_whisper IS NOT NULL"
            con.execute(sql, (segmento_id,))
            if par:
                con.execute(sql, (par["id"],))
            hecho = True
        if s["hablante_whisper"] is not None:
            if s["hablante_whisper"] != s["hablante_id"] and con.execute(
                    "SELECT 1 FROM hablantes WHERE id = ? AND grabacion_id = ?",
                    (s["hablante_whisper"], s["grabacion_id"])).fetchone():
                con.execute("UPDATE segmentos SET hablante_id = ? WHERE id = ?", (s["hablante_whisper"], segmento_id))
                hecho = True
            con.execute("UPDATE segmentos SET hablante_whisper = NULL, voz_a_mano = 1 WHERE id = ?", (segmento_id,))
        return hecho


# Una grabación nunca se queda sin frases: el procesado la tomaría por no transcrita y volvería a usar la GPU.
SIN_FRASES = "La grabación se quedaría sin ninguna frase. Si no vale, bórrala entera."


def _quitar_voces_vacias(con, grabacion_id: int) -> None:
    con.execute("DELETE FROM hablantes WHERE grabacion_id = ? "
                "AND id NOT IN (SELECT hablante_id FROM segmentos WHERE grabacion_id = ?)", (grabacion_id, grabacion_id))


def _exigir_frases(con, grabacion_id: int) -> None:
    """Al final de un borrado: si no queda nada, el error deshace la transacción entera."""
    if not con.execute("SELECT 1 FROM segmentos WHERE grabacion_id = ? LIMIT 1", (grabacion_id,)).fetchone():
        raise config.ErrorBamboo(SIN_FRASES)


def borrar_segmento(seg: dict) -> None:
    """La frase y, si era la única de su voz, también la voz."""
    with conectar() as con:
        con.execute("DELETE FROM segmentos WHERE id = ?", (seg["id"],))
        _exigir_frases(con, seg["grabacion_id"])
        _quitar_voces_vacias(con, seg["grabacion_id"])


def borrar_hablante(h: dict) -> None:
    """La voz con todas sus frases."""
    with conectar() as con:
        con.execute("DELETE FROM segmentos WHERE hablante_id = ?", (h["id"],))
        _exigir_frases(con, h["grabacion_id"])
        con.execute("DELETE FROM hablantes WHERE id = ?", (h["id"],))


def quitar_ruido(con, grabacion_id: int) -> None:
    """El filtro automático sobre una grabación ya transcrita. Va dentro de la transacción de quien llama."""
    filas = [dict(f) for f in con.execute(
        "SELECT s.id, s.texto, s.inicio_s, s.fin_s, h.etiqueta AS hablante FROM segmentos s "
        "JOIN hablantes h ON h.id = s.hablante_id WHERE s.grabacion_id = ? ORDER BY s.inicio_s, s.id",
        (grabacion_id,))]
    quedan = {s["id"]: (s["dudosa"], s["fin_s"]) for s in speakers.limpiar_transcripcion(filas)}
    con.executemany("DELETE FROM segmentos WHERE id = ?", [(f["id"],) for f in filas if f["id"] not in quedan])
    con.executemany("UPDATE segmentos SET dudosa = ?, fin_s = ? WHERE id = ?",
                    [(dudosa, fin, i) for i, (dudosa, fin) in quedan.items()])
    _exigir_frases(con, grabacion_id)
    _quitar_voces_vacias(con, grabacion_id)

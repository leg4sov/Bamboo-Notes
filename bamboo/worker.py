"""La cola: un único hilo que procesa las grabaciones de una en una (la GPU es una)."""

import fcntl
import queue
import threading
import traceback

from bamboo import config, db, pipeline

EN_PROCESO = "('convirtiendo','transcribiendo','separando_voces','resumiendo')"

_cola: queue.Queue[int] = queue.Queue()
_cerrojo = None  # el archivo abierto mantiene el bloqueo mientras viva el proceso


def _bloquear() -> None:
    """Dos servidores a la vez se pisarían la GPU y los temporales."""
    global _cerrojo
    archivo = open(config.DATA_DIR / "servidor.lock", "w")
    try:
        fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        archivo.close()
        raise config.ErrorBamboo("Ya hay otro servidor de Bamboo Notes en marcha.") from None
    _cerrojo = archivo


def recuperar() -> list[int]:
    """Lo que quedó a medias vuelve a 'en_cola'. Devuelve todo lo pendiente, lo más antiguo primero."""
    with db.conectar() as con:
        con.execute(f"UPDATE grabaciones SET estado = 'en_cola' WHERE estado IN {EN_PROCESO}")
        return [f["id"] for f in con.execute("SELECT id FROM grabaciones WHERE estado = 'en_cola' ORDER BY id")]


def posicion(grabacion_id: int) -> int | None:
    """Turno en la cola (1 = la siguiente en procesarse, contando la que está en marcha). None si no espera.

    Se calcula desde la base de datos, no desde la Queue.
    """
    with db.conectar() as con:
        fila = con.execute(
            f"SELECT 1 + (SELECT COUNT(*) FROM grabaciones o WHERE o.estado IN {EN_PROCESO} "
            "             OR (o.estado = 'en_cola' AND o.id < g.id)) AS turno "
            "FROM grabaciones g WHERE g.id = ? AND g.estado = 'en_cola'", (grabacion_id,)).fetchone()
    return fila["turno"] if fila else None


def encolar(grabacion_id: int) -> None:
    _cola.put(grabacion_id)


def _bucle() -> None:
    while True:
        grabacion_id = _cola.get()
        try:
            pipeline.run(grabacion_id)  # los fallos normales ya los apunta él en la grabación
        except Exception:
            traceback.print_exc()  # algo raro (p. ej. la propia base de datos): la cola no debe morir


def arrancar() -> None:
    """Al arrancar el servidor: limpia restos, recupera lo pendiente y lanza el hilo."""
    _bloquear()
    for resto in config.TMP_DIR.iterdir():  # intermedios de un proceso interrumpido
        resto.unlink(missing_ok=True)
    for grabacion_id in recuperar():
        encolar(grabacion_id)
    # daemon: al apagar no se espera a que acabe; el estado queda a medias y recuperar() lo retoma.
    threading.Thread(target=_bucle, daemon=True, name="cola").start()

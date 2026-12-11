"""Acceso desde la red: cerrado cada vez que arranca el servidor y solo se abre desde el propio PC.

El estado vive en memoria (no en la base de datos): un reinicio, o dejar de abrir Bamboo Notes en el PC, lo cierra.
Mientras está abierto, las páginas abiertas en el PC mandan un latido (web.py); si pasan TIEMPO_LATIDO_S sin
ninguno, se cierra solo. El reloj es inyectable para probarlo sin esperar.
"""

import socket
import time

TIEMPO_LATIDO_S = 120  # los latidos van cada 30 s: aguanta que el navegador frene una pestaña en segundo plano
reloj = time.monotonic

_abierta = False
_ultimo_latido = 0.0


def abrir() -> None:
    global _abierta, _ultimo_latido
    _abierta, _ultimo_latido = True, reloj()


def cerrar() -> None:
    global _abierta
    _abierta = False


def latido() -> None:
    """Una página del PC sigue abierta. Solo alarga el acceso si ya estaba abierto (nunca lo abre)."""
    global _ultimo_latido
    if _abierta:
        _ultimo_latido = reloj()


def abierta() -> bool:
    if _abierta and reloj() - _ultimo_latido > TIEMPO_LATIDO_S:
        cerrar()
    return _abierta


def direccion() -> str | None:
    """La IP de este PC en la red (la de la ruta hacia fuera). Un socket UDP no envía nada al conectar."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None

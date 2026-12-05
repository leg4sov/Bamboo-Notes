"""La nota en Markdown: una copia legible de cada clase en data/notas/<asignatura>/."""

import re
from pathlib import Path

from bamboo import config, db
from bamboo.speakers import agrupar_turnos, fiables, mmss


def nombre_seguro(texto: str) -> str:
    """Convierte texto libre (asignatura del usuario, título del modelo) en un nombre de archivo.

    Es una frontera de seguridad: el resultado nunca puede salir de su carpeta.
    """
    texto = re.sub(r'[/\\:*?"<>|\x00-\x1f\x7f]', " ", texto)
    texto = " ".join(texto.split())[:80].strip(". ")  # sin '.', '..' ni archivos ocultos
    return texto or "sin título"


def ruta_nota(asignatura: str, fecha: str, titulo: str) -> Path:
    return config.NOTAS_DIR / nombre_seguro(asignatura) / f"{nombre_seguro(f'{fecha} - {titulo}')}.md"


def componer(g: dict, hablantes: dict, segmentos: list[dict]) -> str:
    titulo = g["titulo"] or "Sin título"
    lineas = [f"- Asignatura: {g['asignatura']}", f"- Fecha: {g['fecha']}"]
    if g["duracion_s"]:
        lineas.append(f"- Duración: {mmss(g['duracion_s'])}")
    cuerpo = [f"**{hablantes[t['hablante_id']]['nombre']}** [{mmss(t['inicio_s'])}] "
              + " ".join(s["texto"] for s in t["segmentos"])
              for t in agrupar_turnos(fiables(segmentos))]
    return "\n\n".join(["\n".join(lineas), f"# {titulo}", g["resumen_md"] or "", "## Transcripción", *cuerpo]) + "\n"


def escribir(grabacion_id: int) -> Path:
    g = db.grabacion(grabacion_id)
    hablantes = {h["id"]: h for h in db.hablantes(grabacion_id)}
    destino = ruta_nota(g["asignatura"], g["fecha"], g["titulo"] or "Sin título")
    anterior = config.DATA_DIR / g["nota_path"] if g["nota_path"] else None
    base, n = destino, 2
    while destino.exists() and destino != anterior:
        destino = base.with_name(f"{base.stem} ({n}).md")
        n += 1
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(componer(g, hablantes, db.segmentos(grabacion_id)), encoding="utf-8")
    if anterior and anterior != destino:
        anterior.unlink(missing_ok=True)
    db.actualizar_grabacion(grabacion_id, nota_path=str(destino.relative_to(config.DATA_DIR)))
    from bamboo import vault  # aquí: vault importa notes
    vault.sincronizar(grabacion_id)
    return destino


def borrar(grabacion_id: int) -> None:
    g = db.grabacion(grabacion_id)
    if g and g["nota_path"]:
        (config.DATA_DIR / g["nota_path"]).unlink(missing_ok=True)
        db.actualizar_grabacion(grabacion_id, nota_path=None)

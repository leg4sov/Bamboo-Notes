"""Los pasos de una grabación, de audio a nota, y la línea de comandos.

uv run python -m bamboo.pipeline clase.m4a [--asignatura Redes] [--idioma es|ca|en]
                                  [--fecha 2026-12-02] [--titulo T] [--personas 5] [--json salida.json]
uv run python -m bamboo.pipeline --id 3       reprocesa una grabación que ya existe
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import date
from pathlib import Path

from bamboo import audio, config, db, gemini, i18n, notes, speakers, summarize, vault


def crear_grabacion(ruta_origen: Path, asignatura: str, fecha: str, titulo: str | None,
                    n_personas: int | None, mover: bool, idioma: str | None = None) -> int:
    ruta_origen = Path(ruta_origen)
    ext = ruta_origen.suffix.lower().lstrip(".")
    if ext not in config.EXTENSIONES_AUDIO:
        raise config.ErrorBamboo(f"Formato no admitido: .{ext}")
    if not ruta_origen.is_file():
        raise config.ErrorBamboo(f"No existe el archivo {ruta_origen}")
    if ruta_origen.stat().st_size > config.MAX_SUBIDA_BYTES:
        raise config.ErrorBamboo("El archivo pasa de 500 MB.")
    try:
        fecha = date.fromisoformat(fecha).isoformat()
    except ValueError as e:
        raise config.ErrorBamboo(f"Fecha no válida: {fecha} (formato AAAA-MM-DD)") from e
    if n_personas is not None and not 1 <= n_personas <= 50:
        raise config.ErrorBamboo("El número de personas tiene que estar entre 1 y 50.")
    if idioma is not None and idioma not in config.IDIOMAS:
        raise config.ErrorBamboo(f"Idioma no admitido: {idioma} (admitidos: {', '.join(config.IDIOMAS)})")
    duracion = audio.probar(ruta_origen)

    identificador = uuid.uuid4().hex
    destino = config.AUDIO_DIR / f"{identificador}.{ext}"  # nunca el nombre original
    (shutil.move if mover else shutil.copyfile)(ruta_origen, destino)
    try:
        materia = db.asignatura(asignatura.strip() or "General", idioma)
        return db.insertar_grabacion(
            uuid=identificador, ext=ext, asignatura_id=materia["id"], idioma=idioma or materia["idioma"],
            titulo=(titulo or "").strip() or None, fecha=fecha, duracion_s=duracion, n_personas=n_personas)
    except Exception:
        destino.unlink(missing_ok=True)
        raise


def _estado(grabacion_id: int, estado: str) -> None:
    db.actualizar_grabacion(grabacion_id, estado=estado, error=None)
    print(f"[grabación {grabacion_id}] {estado}", flush=True)


def _error_hijo(log: Path) -> config.ErrorBamboo:
    cola = log.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
    texto = "\n".join(cola)
    print(texto, file=sys.stderr)  # el log se borra después: que quede en la terminal
    if "out of memory" in texto.lower():
        return config.ErrorBamboo("Sin memoria en la GPU. Baja WHISPER_BATCH en .env y reintenta.")
    if re.search(r"GatedRepoError|40[13] Client Error", texto):
        return config.ErrorBamboo("Token de Hugging Face inválido o no aceptaste las condiciones de pyannote.")
    if "align_model" in texto:
        return config.ErrorBamboo("No se pudo cargar el modelo de alineado de este idioma (¿sin conexión "
                                  "para descargarlo?). Reintenta.")
    ultima = next((l for l in reversed(cola) if l.strip()), "sin detalles")
    return config.ErrorBamboo(f"Falló la transcripción: {ultima[:400]}")


def _transcribir(g: dict, wav: Path) -> list[dict]:
    """Lanza bamboo.transcribe, sigue sus estados y devuelve los segmentos."""
    salida, log = wav.with_suffix(".json"), wav.with_suffix(".log")
    orden = [sys.executable, "-m", "bamboo.transcribe", f"--wav={wav}", f"--salida={salida}",
             f"--idioma={g['idioma']}", f"--vocabulario={g['vocabulario']}"]
    minimo, maximo = speakers.rango_hablantes(g["n_personas"])
    if minimo is not None:
        orden += [f"--min-hablantes={minimo}", f"--max-hablantes={maximo}"]
    limite = 3 * g["duracion_s"] + 600 if g["duracion_s"] else 6 * 3600
    caducado = threading.Event()

    # stderr a un archivo, nunca a una tubería: si nadie la vacía, el hijo se queda bloqueado.
    with open(log, "w") as errores:
        # Sesión propia: el Ctrl+C de la terminal no le llega al hijo. Si le llegara, moriría antes que el
        # servidor y la grabación quedaría en 'error' en vez de retomarse. De matarlo se encarga el padre
        # (o el kernel, si el padre desaparece: ver transcribe.py).
        proceso = subprocess.Popen(orden, cwd=config.RAIZ, stdout=subprocess.PIPE, stderr=errores, text=True,
                                   start_new_session=True)

        def cancelar():
            caducado.set()
            proceso.kill()

        reloj = threading.Timer(limite, cancelar)
        reloj.start()
        try:
            for linea in proceso.stdout:
                if linea.startswith("@estado "):
                    _estado(g["id"], linea.split()[1])
            proceso.wait()
        finally:
            reloj.cancel()
            if proceso.poll() is None:
                proceso.kill()
                proceso.wait()
    if caducado.is_set():
        raise config.ErrorBamboo("La transcripción tardó demasiado y se canceló.")
    if proceso.returncode != 0:
        raise _error_hijo(log)
    datos = json.loads(salida.read_text(encoding="utf-8"))
    return [{"inicio_s": s["inicio"], "fin_s": s["fin"], "texto": s["texto"], "hablante": s["hablante"]}
            for s in datos["segmentos"]]


def _resumir(grabacion_id: int) -> None:
    """Con Gemini, si está activado en Ajustes, que además corrige la transcripción; si no se puede (o está apagado),
    el resumen lo hace Ollama en este PC y las frases se quedan como estaban."""
    g = db.grabacion(grabacion_id)
    hablantes = {h["id"]: h for h in db.hablantes(grabacion_id)}
    todos = db.segmentos(grabacion_id)  # con las dudosas: separan frases que a Gemini le parecerían vecinas
    segmentos = speakers.fiables(todos)
    if not segmentos:
        raise config.ErrorBamboo("Todas las frases parecen ruido: no hay nada fiable que resumir.")
    titulo_libre = g["titulo"] is None or g["titulo_auto"]  # uno puesto a mano no se toca
    ajustes = db.ajustes()  # se leen cada vez: un cambio en la web vale sin reiniciar
    idioma = ajustes.get("idioma_resumen") if ajustes.get("idioma_resumen") in i18n.IDIOMAS else "es"
    aviso = None
    notas = vault.candidatas(g)  # las notas con las que puede enlazar por tema; None si no va a ningún vault
    if ajustes.get("gemini_activo"):
        try:
            r = summarize.con_gemini(segmentos, hablantes, g["asignatura"], g["vocabulario"], ajustes, idioma,
                                     [n.stem for n in notas or []])
        except gemini.Fallo as e:
            aviso = str(e)
        else:
            campos = {"resumen_md": r["resumen"], "resumen_origen": f"gemini:{r['modelo']}", "resumen_aviso": None,
                      "resumen_idioma": idioma,
                      "enlaces_auto": vault.guardar_temas({**g, "titulo": r["titulo"] or g["titulo"], "resumen_md": r["resumen"]},
                                                          notas, r["temas"] if notas else None)}
            if titulo_libre and r["titulo"]:
                campos.update(titulo=r["titulo"], titulo_auto=1)
            correcciones = speakers.correcciones_validas(segmentos, r["correcciones"])
            voces = speakers.voces_validas(todos, r["cambios_voz"], excluir=set(correcciones))
            movimientos = speakers.movimientos_validos(todos, r["mover"], ocupadas=set(correcciones) | set(voces))
            db.guardar_de_gemini(grabacion_id, correcciones, campos, voces, movimientos)
            print(f"[grabación {grabacion_id}] Gemini: {len(correcciones)} frases corregidas de "
                  f"{len(r['correcciones'])} propuestas, {len(voces)} cambios de voz de {len(r['cambios_voz'])}, "
                  f"{len(movimientos) // 2} movimientos de palabras de {len(r['mover'])}", flush=True)
            return
    try:
        config.obligatorio("OLLAMA_MODEL")
        try:
            lineas = summarize.lineas_de_turnos(speakers.agrupar_turnos(segmentos), hablantes, idioma)
            resumen = summarize.resumir(lineas, g["vocabulario"], idioma)
            db.actualizar_grabacion(grabacion_id, resumen_md=resumen, resumen_origen=f"ollama:{config.OLLAMA_MODEL}",
                                    resumen_aviso=aviso, resumen_idioma=idioma)
            titulo = g["titulo"]
            if titulo_libre:
                titulo = summarize.titulo(resumen, idioma) or None
                db.actualizar_grabacion(grabacion_id, titulo=titulo, titulo_auto=1)
            db.actualizar_grabacion(grabacion_id, enlaces_auto=vault.guardar_temas(
                {**g, "titulo": titulo, "resumen_md": resumen}, notas, None))
        finally:
            summarize.descargar_modelo()  # la GPU queda libre pase lo que pase
    except config.ErrorBamboo as e:
        if not aviso:
            raise
        raise config.ErrorBamboo(f"No se pudo hacer con Google ({aviso}). Tampoco en local: {e}") from e


def run(grabacion_id: int) -> None:
    """Ejecuta los pasos que falten. Si algo falla, la grabación queda en 'error' con el motivo."""
    g = db.grabacion(grabacion_id)
    if g is None:
        raise config.ErrorBamboo(f"No existe la grabación {grabacion_id}.")
    i18n.fijar(db.ajustes().get("idioma"))  # los nombres de voz por defecto salen en el idioma de la interfaz
    wav = config.TMP_DIR / f"{g['uuid']}.wav"
    try:
        if not db.segmentos(grabacion_id):  # si ya está transcrita, reintentar solo resume
            config.obligatorio("HF_TOKEN")
            _estado(grabacion_id, "convirtiendo")
            audio.a_wav(config.AUDIO_DIR / f"{g['uuid']}.{g['ext']}", wav)
            summarize.liberar_gpu()  # otros modelos de Ollama cargados dejarían sin VRAM a Whisper
            segmentos = speakers.limpiar_transcripcion(_transcribir(g, wav))  # fuera lo que Whisper inventa
            if not segmentos:
                raise config.ErrorBamboo("No se ha detectado voz en el audio.")
            db.guardar_transcripcion(grabacion_id, speakers.construir_hablantes(segmentos), segmentos)
        _estado(grabacion_id, "resumiendo")
        _resumir(grabacion_id)
        notes.escribir(grabacion_id)
        _estado(grabacion_id, "listo")
    except BaseException as e:  # incluye Ctrl+C: la grabación no debe quedarse a medias para siempre
        if isinstance(e, config.ErrorBamboo):
            mensaje = str(e)
        elif isinstance(e, KeyboardInterrupt):
            mensaje = "Proceso interrumpido."
        else:
            mensaje = f"{type(e).__name__}: {e}"[:500]
        db.actualizar_grabacion(grabacion_id, estado="error", error=mensaje)
        print(f"[grabación {grabacion_id}] error: {mensaje}", file=sys.stderr, flush=True)
        if not isinstance(e, Exception):
            raise
    finally:
        for temporal in config.TMP_DIR.glob(f"{g['uuid']}.*"):
            temporal.unlink(missing_ok=True)


def _volcar_json(grabacion_id: int, destino: Path) -> None:
    quien = {h["id"]: h for h in db.hablantes(grabacion_id)}
    datos = [{"inicio": s["inicio_s"], "fin": s["fin_s"], "texto": s["texto"],
              "hablante": quien[s["hablante_id"]]["nombre"], "rol": quien[s["hablante_id"]]["rol"],
              "etiqueta": quien[s["hablante_id"]]["etiqueta"]} for s in db.segmentos(grabacion_id)]
    destino.write_text(json.dumps({"segmentos": datos}, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m bamboo.pipeline", description="Audio de clase → nota.")
    p.add_argument("audio", type=Path, nargs="?", help="archivo de audio (se copia, no se toca)")
    p.add_argument("--id", type=int, help="reprocesar una grabación existente")
    p.add_argument("--asignatura", default="General")
    p.add_argument("--idioma", choices=config.IDIOMAS,
                   help="idioma de esta grabación (por defecto, el de la asignatura; una nueva se queda con él)")
    p.add_argument("--fecha", default=date.today().isoformat(), help="AAAA-MM-DD (por defecto, hoy)")
    p.add_argument("--titulo", help="si no se pone, lo genera Ollama")
    p.add_argument("--personas", type=int, help="número aproximado de personas")
    p.add_argument("--json", type=Path, help="volcar los segmentos a este archivo")
    args = p.parse_args()
    if (args.audio is None) == (args.id is None):
        p.error("indica un archivo de audio o --id N (una de las dos cosas)")

    try:
        db.init()
        grabacion_id = args.id if args.id is not None else crear_grabacion(
            args.audio, args.asignatura, args.fecha, args.titulo, args.personas, mover=False, idioma=args.idioma)
        run(grabacion_id)
        g = db.grabacion(grabacion_id)
        if args.json and db.segmentos(grabacion_id):
            _volcar_json(grabacion_id, args.json)
    except config.ErrorBamboo as e:
        sys.exit(f"Error: {e}")
    if g["estado"] != "listo":
        sys.exit(f"La grabación {grabacion_id} quedó con error. Reintentar: --id {grabacion_id}")
    print(f"Nota: {config.DATA_DIR / g['nota_path']}")


if __name__ == "__main__":
    main()

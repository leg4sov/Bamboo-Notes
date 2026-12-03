"""ffprobe para validar y ffmpeg para convertir. El archivo viene de fuera: no se confía en él."""

import json
import subprocess
from pathlib import Path

from bamboo import config

# Solo archivos locales y solo contenedores de audio: así un "audio" que en realidad sea una lista
# de reproducción no puede hacer que ffmpeg lea otros archivos o se conecte a la red.
ENTRADA_SEGURA = ["-protocol_whitelist", "file", "-format_whitelist", "mov,mp3,wav,ogg,flac,aac,matroska"]


def probar(ruta: Path) -> float | None:
    """Comprueba que hay una pista de audio. Devuelve la duración en segundos si se conoce."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", *ENTRADA_SEGURA, "-select_streams", "a",
         "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(Path(ruta).resolve())],
        capture_output=True, text=True, timeout=60)
    datos = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
    if not datos.get("streams"):
        raise config.ErrorBamboo("El archivo no es un audio válido.")
    try:
        return float(datos["format"]["duration"])
    except (KeyError, ValueError):
        return None


def a_wav(origen: Path, destino: Path) -> None:
    """WAV mono a 16 kHz, el formato con el que trabajan Whisper y pyannote."""
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *ENTRADA_SEGURA, "-i", str(Path(origen).resolve()),
         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(destino)],
        # sesión propia: un Ctrl+C al servidor no debe dejar la grabación en 'error' (se retoma al arrancar)
        capture_output=True, text=True, timeout=3600, start_new_session=True)
    if r.returncode != 0:
        raise config.ErrorBamboo(f"No se pudo convertir el audio: {r.stderr.strip()[-300:]}")

"""Fase 0: transcribe y separa voces de un audio, midiendo tiempo y VRAM máxima.

uv run python scripts/fase0_prueba.py data/prueba/clase.m4a [--idioma es] [--personas 5]

Sin HF_TOKEN en .env solo transcribe y alinea (sirve para probar la GPU).
La primera ejecución descarga los modelos, así que su tiempo no es representativo.
"""

import argparse
import gc
import os
import subprocess
import threading
import time
import warnings
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
# torchcodec no carga con FFmpeg 9; no se usa porque el audio se pasa ya decodificado.
warnings.filterwarnings("ignore", message=r"(?s).*torchcodec")


def leer_env() -> dict[str, str]:
    ruta = RAIZ / ".env"
    if not ruta.exists():
        return {}
    lineas = (l.strip() for l in ruta.read_text().splitlines())
    pares = (l.split("=", 1) for l in lineas if "=" in l and not l.startswith("#"))
    return {k.strip(): v.strip() for k, v in pares}


class MedidorVRAM:
    """Lee nvidia-smi cada 0,5 s: torch no ve la memoria que reserva CTranslate2."""

    def __init__(self):
        self.maximo = self.maximo_paso = self._leer()
        self.base = self.maximo
        self._fin = threading.Event()
        self._hilo = threading.Thread(target=self._bucle, daemon=True)
        self._hilo.start()

    def _leer(self) -> int:
        salida = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True,
        ).stdout
        return int(salida.splitlines()[0])

    def _bucle(self):
        while not self._fin.wait(0.5):
            usado = self._leer()
            self.maximo = max(self.maximo, usado)
            self.maximo_paso = max(self.maximo_paso, usado)

    def parar(self):
        self._fin.set()
        self._hilo.join()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("audio", type=Path)
    p.add_argument("--idioma", default="es")
    p.add_argument("--personas", type=int, help="número aproximado de personas")
    args = p.parse_args()
    if not args.audio.is_file():
        p.error(f"no existe el archivo {args.audio}")

    env = leer_env()
    modelo_whisper = env.get("WHISPER_MODEL") or "large-v3-turbo"
    compute = env.get("WHISPER_COMPUTE") or "int8_float16"
    batch = int(env.get("WHISPER_BATCH") or 8)
    token = env.get("HF_TOKEN")

    os.environ["PYANNOTE_METRICS_ENABLED"] = "0"  # pyannote trae la telemetría activada
    os.environ["DISABLE_SAFETENSORS_CONVERSION"] = "true"  # evita una segunda copia de 1,2 GB del modelo catalán

    import torch
    import whisperx

    if not torch.cuda.is_available():
        raise SystemExit("PyTorch no ve la GPU.")

    medidor = MedidorVRAM()
    tiempos = []

    def paso(nombre, funcion):
        medidor.maximo_paso = medidor._leer()
        inicio = time.perf_counter()
        resultado = funcion()  # los modelos viven solo dentro de la función
        gc.collect()
        torch.cuda.empty_cache()
        tiempos.append((nombre, time.perf_counter() - inicio, medidor.maximo_paso))
        print(f"  {nombre}: {tiempos[-1][1]:.1f} s, VRAM máx. {tiempos[-1][2]} MiB", flush=True)
        return resultado

    audio = whisperx.load_audio(str(args.audio))
    duracion = len(audio) / 16000
    print(f"Audio: {duracion / 60:.1f} min | {modelo_whisper} {compute} batch={batch} | "
          f"VRAM en reposo {medidor.base} MiB")

    def transcribir():
        modelo = whisperx.load_model(modelo_whisper, "cuda", compute_type=compute, language=args.idioma)
        return modelo.transcribe(audio, batch_size=batch, language=args.idioma)

    def alinear(res):
        modelo, meta = whisperx.load_align_model(language_code=args.idioma, device="cuda")
        return whisperx.align(res["segments"], modelo, meta, audio, "cuda")

    def separar(res):
        from whisperx.diarize import DiarizationPipeline

        n = args.personas
        diarizar = DiarizationPipeline(token=token, device="cuda")
        turnos = diarizar(audio, min_speakers=max(1, n - 1) if n else None,
                          max_speakers=n + 1 if n else None)
        return whisperx.assign_word_speakers(turnos, res)

    res = paso("transcribir", transcribir)
    res = paso("alinear", lambda: alinear(res))
    if token:
        res = paso("separar voces", lambda: separar(res))
    else:
        print("  separar voces: OMITIDO (falta HF_TOKEN en .env)")
    medidor.parar()

    segmentos = res["segments"]
    hablado: dict[str, float] = {}
    for s in segmentos:
        quien = s.get("speaker", "DESCONOCIDO")
        hablado[quien] = hablado.get(quien, 0) + s["end"] - s["start"]

    total = sum(t for _, t, _ in tiempos)
    print(f"\nTOTAL {total:.1f} s ({duracion / total:.1f}x tiempo real), VRAM máxima {medidor.maximo} MiB")
    print(f"{len(segmentos)} segmentos")
    if token:
        for quien, segundos in sorted(hablado.items(), key=lambda x: -x[1]):
            print(f"  {quien}: {segundos / 60:.1f} min")
    print("\nTranscripción:")
    for s in segmentos if duracion < 300 else segmentos[:5]:  # clips cortos: entero
        print(f"  [{s['start']:6.1f}] {s.get('speaker', '')} {s['text'].strip()}")


if __name__ == "__main__":
    main()

"""PROCESO HIJO: transcribe (WhisperX), alinea y separa voces (pyannote). Es el único módulo que usa torch.

Al ejecutarse aparte, cuando termina el sistema libera toda la VRAM y un fallo no tumba la app.
Contrato: por stdout solo salen líneas "@estado X"; el resultado va a un JSON.
"""

import argparse
import ctypes
import gc
import json
import os
import signal
import sys
import warnings
from pathlib import Path

from bamboo import config


def main() -> None:
    # PR_SET_PDEATHSIG (1): si el proceso padre desaparece, aunque sea con kill -9, el kernel mata a este
    # hijo. Así nunca queda uno huérfano ocupando la GPU. Solo Linux.
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)
    # stdout es el canal con el padre: se guarda aparte y todo lo que impriman las librerías va a stderr.
    canal = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)

    def estado(nombre: str) -> None:
        print(f"@estado {nombre}", file=canal, flush=True)

    p = argparse.ArgumentParser()
    p.add_argument("--wav", required=True)
    p.add_argument("--salida", type=Path, required=True)
    p.add_argument("--idioma", default="es")
    p.add_argument("--vocabulario", default="")
    p.add_argument("--min-hablantes", type=int)
    p.add_argument("--max-hablantes", type=int)
    args = p.parse_args()
    token = config.obligatorio("HF_TOKEN")  # nunca por la línea de comandos: se vería con `ps`

    # Nada de telemetría: pyannote la trae activada y enviaría datos de cada audio a sus servidores.
    os.environ["PYANNOTE_METRICS_ENABLED"] = "0"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    # transformers bajaba además una segunda copia (safetensors) de modelos como el catalán: 1,2 GB de más.
    os.environ["DISABLE_SAFETENSORS_CONVERSION"] = "true"
    # torchcodec no carga con FFmpeg 9; no se usa porque el audio se pasa ya decodificado.
    warnings.filterwarnings("ignore", message=r"(?s).*torchcodec")

    import torch
    import whisperx
    from whisperx.alignment import DEFAULT_ALIGN_MODELS_HF, DEFAULT_ALIGN_MODELS_TORCH
    from whisperx.diarize import DiarizationPipeline

    def liberar() -> None:
        gc.collect()
        torch.cuda.empty_cache()

    audio = whisperx.load_audio(args.wav)

    estado("transcribiendo")
    modelo = whisperx.load_model(config.WHISPER_MODEL, "cuda", compute_type=config.WHISPER_COMPUTE,
                                 language=args.idioma,
                                 asr_options={"initial_prompt": args.vocabulario or None})
    res = modelo.transcribe(audio, batch_size=config.WHISPER_BATCH, language=args.idioma)
    del modelo  # un modelo cada vez: en 8 GB no caben Whisper y pyannote juntos
    liberar()

    if res["segments"]:
        # Solo se salta el alineado si el idioma no tiene modelo. Si lo tiene y no carga (sin red),
        # que falle: una transcripción guardada ya no se repite, y quedaría peor para siempre.
        if args.idioma in {**DEFAULT_ALIGN_MODELS_TORCH, **DEFAULT_ALIGN_MODELS_HF}:
            alineador, meta = whisperx.load_align_model(language_code=args.idioma, device="cuda")
            res = whisperx.align(res["segments"], alineador, meta, audio, "cuda")
            del alineador
            liberar()

        estado("separando_voces")
        diarizar = DiarizationPipeline(token=token, device="cuda")
        voces = diarizar(audio, min_speakers=args.min_hablantes, max_speakers=args.max_hablantes)
        res = whisperx.assign_word_speakers(voces, res)

    segmentos = [{"inicio": round(float(s["start"]), 2), "fin": round(float(s["end"]), 2),
                  "texto": s["text"].strip(), "hablante": s.get("speaker", "DESCONOCIDO")}
                 for s in res["segments"] if s["text"].strip()]
    args.salida.write_text(json.dumps({"segmentos": segmentos}, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()

# Bamboo Notes

Grabaciones de clase → transcripción con hablantes → resumen. Todo local, sin coste.
Qué hace: [SPEC.md](SPEC.md) · Cómo está hecho: [PLAN.md](PLAN.md)

## Instalar

```bash
uv venv --python 3.11
uv sync
cp .env.example .env   # y rellenar
```

## Estado

Fase 0 (entorno) cerrada. Siguiente: Fase 1 (pipeline por línea de comandos).
Pendiente: probar con ~10 min de clase real.

Requisitos: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) y un token de lectura de Hugging Face
con las condiciones de `pyannote/speaker-diarization-community-1` aceptadas.

## Prueba de GPU (Fase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```

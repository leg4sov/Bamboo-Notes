# Bamboo Notes

Grabaciones de clase → transcripción con hablantes → resumen. Todo local, sin coste.
Qué hace: [SPEC.md](SPEC.md) · Cómo está hecho: [PLAN.md](PLAN.md)

## Instalar

```bash
uv venv --python 3.11
uv sync
cp .env.example .env   # y rellenar
```

## Usar (por ahora, desde la terminal)

```bash
uv run python -m bamboo.pipeline clase.m4a --asignatura Redes --personas 5
```

Opciones: `--idioma es|ca|en` (idioma de la clase; se guarda en la asignatura, por defecto `es`; el resumen siempre sale en español), `--fecha AAAA-MM-DD`, `--titulo T`, `--json salida.json`. La nota queda en
`data/notas/<asignatura>/`. Si algo falla, la grabación queda en `error` y se reintenta con
`uv run python -m bamboo.pipeline --id N` (si ya estaba transcrita, solo vuelve a resumir).

Pruebas de la lógica: `uv run python tests/test_logica.py`

## Estado

Fase 1 (pipeline por línea de comandos) cerrada. Siguiente: Fase 2 (web de subida).
Pendiente: probar con ~10 min de clase real y varias voces, y con catalán real.

Requisitos: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) y un token de lectura de Hugging Face
con las condiciones de `pyannote/speaker-diarization-community-1` aceptadas.
Modelo de resumen: `ollama pull huihui_ai/qwen3.5-abliterated:9b` (o el que pongas en `OLLAMA_MODEL`).

## Prueba de GPU (Fase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```

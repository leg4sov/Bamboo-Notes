# Bamboo Notes

Grabaciones de clase → transcripción con hablantes → resumen. Todo local, sin coste.
Qué hace: [SPEC.md](SPEC.md) · Cómo está hecho: [PLAN.md](PLAN.md)

## Instalar

```bash
uv venv --python 3.11
uv sync
cp .env.example .env   # y rellenar
```

## Usar desde el móvil

1. Rellena en `.env` `BAMBOO_PASSWORD` (tu contraseña) y `BAMBOO_SECRET` (`openssl rand -hex 32`).
2. Arranca el servidor (déjalo en esa terminal):

```bash
uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001
```

3. Mira la IP del PC:

```bash
ip -4 -brief addr
```

4. En el iPhone, en la misma Wi-Fi: `http://<IP-del-PC>:8001`. Desde Notas de voz: compartir → "Guardar en Archivos",
   y luego elegir ese archivo en la web.

Se para con `Ctrl+C`. Lo que estuviera a medias se retoma al volver a arrancar. Solo un `--workers` (el de por
defecto) y sin `--reload`: la GPU es una.

**Seguridad:** la web va por HTTP, sin cifrar, y el firewall de Fedora Workstation deja entrar al puerto 8001 desde
cualquier red a la que estés conectado. Arranca el servidor solo en redes de confianza, usa una contraseña que no
repitas en otro sitio y no abras puertos del router. Cambiar `BAMBOO_SECRET` cierra todas las sesiones.

## Usar desde la terminal

No mezcles terminal y servidor a la vez: compartirían la GPU y, si arrancas el servidor con un proceso de terminal
a medias, le borraría los temporales y volvería a procesar esa grabación.

```bash
uv run python -m bamboo.pipeline clase.m4a --asignatura Redes --personas 5
```

Opciones: `--idioma es|ca|en` (idioma de esa grabación; por defecto el de la asignatura, y una asignatura nueva se
queda con él; el resumen siempre sale en español), `--fecha AAAA-MM-DD`, `--titulo T`, `--json salida.json`.
La nota queda en `data/notas/<asignatura>/`. Si algo falla, la grabación queda en `error` y se reintenta con
`uv run python -m bamboo.pipeline --id N` (si ya estaba transcrita, solo vuelve a resumir).

## Pruebas (sin GPU)

```bash
uv run python tests/test_logica.py
```

```bash
uv run python tests/test_web.py
```

## Estado

Fase 2 (web de subida y cola) construida y probada desde el móvil. Siguiente: Fase 3 (panel).
Pendiente: probar con ~10 min de clase real y varias voces, y con catalán real.

Requisitos: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) y un token de lectura de Hugging Face
con las condiciones de `pyannote/speaker-diarization-community-1` aceptadas.
Modelo de resumen: `ollama pull huihui_ai/qwen3.5-abliterated:9b` (o el que pongas en `OLLAMA_MODEL`).

## Prueba de GPU (Fase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```

<div align="center">

<img src="bamboo/static/logo.svg" alt="" width="96">

# Bamboo Notes

**Graba tus clases, súbelas desde el móvil y recibe la transcripción con quién dijo qué, un resumen y una nota de Obsidian.**
Todo se procesa en tu propio ordenador.

by [leg4sov](https://github.com/leg4sov)

![Python](https://img.shields.io/badge/Python-3.11-4F7A30?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-web-4F7A30?logo=fastapi&logoColor=white)
![WhisperX](https://img.shields.io/badge/WhisperX-large--v3-4F7A30)
![pyannote](https://img.shields.io/badge/pyannote-voces-4F7A30)
![Ollama](https://img.shields.io/badge/Ollama-resumen_local-4F7A30)
![Gemini](https://img.shields.io/badge/Gemini-opcional-A5BF7F?logo=googlegemini&logoColor=white)

<img src="docs/capturas/inicio.png" alt="Pantalla de inicio de Bamboo Notes: cifras, calendario de actividad y últimas clases" width="900">

</div>

> Las capturas usan datos inventados para la demo.

## Qué hace

- **Subir desde el iPhone**: graba con Notas de voz y súbelo por la Wi-Fi de casa; el PC hace el resto.
- **Transcripción con voces**: Whisper `large-v3` en tu GPU y pyannote para separar quién habla. Cada frase con su
  minuto: pulsa una y se oye desde ahí.
- **Limpieza automática**: quita las frases que Whisper se inventa sobre el ruido ("Gracias por ver el video", bucles
  repetidos) y pliega lo que parece ruido. No hay que revisar nada.
- **Resumen en español** con secciones fijas: resumen, puntos clave, conceptos, ejemplos, **avisos del profesor**
  (exámenes, entregas, fechas) y dudas resueltas. En local con Ollama, o con Google Gemini si lo activas.
- **Gemini opcional** corrige palabras mal oídas por el contexto ("tabla virtual" → "aula virtual") y remienda los
  cambios de voz, guardando siempre el original.
- **Repaso rápido**: "Saltar silencios" se salta las pausas (en una clase real, unos 20 de 45 minutos).
- **Organización**: asignaturas en grupos (p. ej. ASIR), buscador de texto en todas tus clases y calendario de
  actividad del año.
- **Obsidian**: cada clase se guarda como nota en la carpeta de su asignatura, con enlaces solo a notas que existen y
  sin pisar nunca lo que hayas editado tú.
- **Castellano, catalán e inglés** (el resumen, siempre en castellano). Tema claro y oscuro. Funciona igual en el móvil.

## Capturas

| Resumen de una clase | Transcripción por voces |
|---|---|
| <img src="docs/capturas/clase-resumen.png" alt="Resumen de una clase con secciones" width="440"> | <img src="docs/capturas/clase-transcripcion.png" alt="Transcripción coloreada por hablante" width="440"> |
| **Hablantes** | **Subir audio** |
| <img src="docs/capturas/clase-hablantes.png" alt="Lista de voces con muestras y roles" width="440"> | <img src="docs/capturas/subir.png" alt="Formulario para subir una grabación" width="440"> |
| **Asignaturas** | **Buscar** |
| <img src="docs/capturas/asignaturas.png" alt="Asignaturas agrupadas" width="440"> | <img src="docs/capturas/buscar.png" alt="Buscador con filtros" width="440"> |
| **Tema oscuro** | **Ajustes (Gemini)** |
| <img src="docs/capturas/inicio-oscuro.png" alt="Inicio en tema oscuro" width="440"> | <img src="docs/capturas/ajustes.png" alt="Ajustes de Google Gemini" width="440"> |

<div align="center">
<img src="docs/capturas/movil.png" alt="Inicio, transcripción y resumen en el móvil" width="720">
</div>

## Cómo funciona

```mermaid
flowchart LR
    A[iPhone<br>Notas de voz] -- Wi-Fi --> B[Web FastAPI<br>en el PC]
    B --> C[ffmpeg<br>WAV 16 kHz]
    C --> D[WhisperX large-v3<br>texto + tiempos]
    D --> E[pyannote<br>¿quién habla?]
    E --> F[Filtro de ruido<br>y voces por palabra]
    F --> G{Gemini<br>activado?}
    G -- sí --> H[Gemini corrige<br>y resume]
    G -- no / falla --> I[Ollama<br>en local]
    H --> J[(SQLite)]
    I --> J
    J --> K[Panel web]
    J --> L[Nota .md<br>y Obsidian]
```

- La transcripción se hace en un proceso aparte: al terminar, la GPU queda libre y un fallo no tumba la web.
- Una cola procesa las grabaciones de una en una; si apagas el PC a medias, se retoma al volver a arrancar.
- Sin bases de datos externas ni servicios en la nube obligatorios: SQLite, ficheros y tu GPU.

## Requisitos

- Linux con una GPU NVIDIA de **8 GB** (probado en una RTX 5060 Laptop con Fedora). Una clase de 45 min tarda unos
  3-5 min.
- [`uv`](https://docs.astral.sh/uv/), `ffmpeg` y [Ollama](https://ollama.com) con un modelo de unos 9B
  (`ollama pull huihui_ai/qwen3.5-abliterated:9b`).
- Un token de lectura de Hugging Face con las condiciones de
  [`pyannote/speaker-diarization-community-1`](https://huggingface.co/pyannote/speaker-diarization-community-1) aceptadas.

## Instalación rápida

```bash
git clone https://github.com/leg4sov/Bamboo-Notes.git
cd Bamboo-Notes
uv venv --python 3.11
uv sync
cp .env.example .env   # pon tu contraseña, BAMBOO_SECRET (openssl rand -hex 32) y HF_TOKEN
uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001
```

Abre `http://localhost:8001` en el PC, o `http://<IP-del-PC>:8001` en el móvil (misma Wi-Fi).

**Seguridad:** la web va por HTTP sin cifrar y con una sola contraseña. Arráncala solo en redes de confianza y no
abras puertos del router.

## Documentación

- [Guía de uso](docs/GUIA.md): todas las pantallas, Gemini, Obsidian, la terminal y las pruebas.
- [SPEC.md](SPEC.md): qué hace la app y por qué.
- [PLAN.md](PLAN.md): cómo está construida, fase a fase, con cada decisión y lo que se midió.

## Estado

| Fase | Contenido | |
|---|---|---|
| 0-3 | Entorno, transcripción con voces, web de subida, panel y edición de hablantes | Hecho |
| 4 | Asignaturas, grupos, buscador, Obsidian, inicio y temas | Hecho |
| 4.1-4.3 | Filtro de ruido, voces por palabra, saltar silencios, Gemini | Hecho (Gemini sin probar con clave real) |
| 5 | Servicio de escritorio y acceso desde fuera de casa (Tailscale) | Pendiente |

## Pruebas

```bash
uv run python tests/test_logica.py
uv run python tests/test_web.py
```

No usan la GPU ni tocan tus datos: trabajan en carpetas temporales.

"""Ajustes: lee .env (las variables de entorno reales tienen prioridad) y define constantes."""

import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DATA_DIR = RAIZ / "data"
AUDIO_DIR = DATA_DIR / "audio"
TMP_DIR = DATA_DIR / "tmp"
NOTAS_DIR = DATA_DIR / "notas"
DB_PATH = DATA_DIR / "app.db"
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

MAX_SUBIDA_BYTES = 500 * 1024 * 1024
MAX_TEXTO = 1500  # de una frase corregida (a mano o por Gemini)
EXTENSIONES_AUDIO = {"m4a", "mp3", "wav", "ogg", "opus", "aac", "flac", "webm", "mp4"}
# Idiomas de clase admitidos (código ISO). Añadir uno = una entrada aquí. El resumen va siempre en español.
IDIOMAS = {"es": "Español", "ca": "Catalán", "en": "Inglés"}
PALETA = ["pizarra", "ocre", "terracota", "ciruela", "turquesa", "gris"]  # voces
# Asignaturas: solo verdes, a juego con la web. Cada uno es una variable de style.css (claro y oscuro).
VERDES = {"bambu": "Bambú", "musgo": "Musgo", "pino": "Pino", "salvia": "Salvia", "jade": "Jade", "oliva": "Oliva",
          "lima": "Lima", "menta": "Menta", "eucalipto": "Eucalipto", "esmeralda": "Esmeralda"}


class ErrorBamboo(Exception):
    """Error con un mensaje que ya se puede enseñar tal cual al usuario."""


def _leer_env(ruta: Path) -> dict[str, str]:
    if not ruta.exists():
        return {}
    lineas = (l.strip() for l in ruta.read_text(encoding="utf-8").splitlines())
    pares = (l.split("=", 1) for l in lineas if "=" in l and not l.startswith("#"))
    return {k.strip(): v.strip().strip("\"'") for k, v in pares}


_ENV = _leer_env(RAIZ / ".env")


def valor(nombre: str, defecto: str = "") -> str:
    return os.environ.get(nombre) or _ENV.get(nombre) or defecto


def obligatorio(nombre: str) -> str:
    """Solo lo llama quien necesita la variable, antes de empezar su trabajo."""
    v = valor(nombre)
    if not v:
        raise ErrorBamboo(f"Falta {nombre} en .env")
    return v


OLLAMA_URL = valor("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = valor("OLLAMA_MODEL")
OLLAMA_NUM_CTX = int(valor("OLLAMA_NUM_CTX", "16384"))
WHISPER_MODEL = valor("WHISPER_MODEL", "large-v3-turbo")
WHISPER_COMPUTE = valor("WHISPER_COMPUTE", "int8_float16")
WHISPER_BATCH = int(valor("WHISPER_BATCH", "8"))
# Vault de Obsidian donde se copian las notas de las asignaturas que tengan carpeta. Vacío = sin exportar.
VAULT_DIR = Path(valor("VAULT_DIR")).expanduser() if valor("VAULT_DIR") else None

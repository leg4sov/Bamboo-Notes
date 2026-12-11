# Bamboo Notes — Plan de implementación (v1)

> **Para el modelo que construye (Sonnet):** `SPEC.md` es la fuente de verdad de *qué* hay que hacer.
> Este documento dice *cómo* está organizado el código. Si algo aquí contradice a `SPEC.md`,
> para y pregunta, salvo las decisiones aprobadas de §12, que mandan sobre el SPEC. Implementa **solo la fase que se te pida** (§10) y pide OK antes de empezarla.
> Si durante la construcción cambias una decisión de este plan, apúntala en §12 (Registro de decisiones).

Leyenda: **[VERIFICAR]** = no es un hecho comprobado; hay que confirmarlo en la máquina antes de construir encima.

---

## 0. Principios de construcción

- **Pocos archivos, sin abstracciones**: nada de clases "por si acaso", ni capas repository/service, ni ORM.
  Funciones sueltas en módulos pequeños. Tope orientativo: **≤ 12 módulos Python** en `bamboo/`.
- **Dependencias Python**: `whisperx` (arrastra torch, faster-whisper, pyannote), `fastapi`, `uvicorn`,
  `jinja2`, `markdown-it-py` (D27). Nada más sin preguntar. Todo lo demás con la librería estándar
  (`sqlite3`, `subprocess`, `urllib.request`, `hmac`, `queue`, `threading`, `json`).
- **Nada del §12 del SPEC** (Obsidian, búsqueda, chat, etc.). Ni ganchos ni carpetas vacías para ello.
- **Importaciones pesadas perezosas**: `whisperx`/`torch` solo se importan dentro de `bamboo/transcribe.py`,
  que se ejecuta en un proceso aparte (§4). El servidor web y los tests **nunca** importan torch.
- **Lógica pura separada de E/S**: la detección del profesor, el plegado, los avisos de unión, los colores
  y el troceado del resumen son funciones puras (entran listas/dicts, salen listas/dicts) para poder
  testearlas sin GPU ni base de datos.
- **Rutas de archivos**: siempre construidas desde `config.DATA_DIR` + UUID. Nunca con texto del usuario.
- **Subprocesos**: siempre `subprocess.run([...lista...])`, nunca `shell=True`.

---

## 1. Árbol de archivos

```
bamboo_notes/
├── SPEC.md                    # qué (no tocar sin preguntar)
├── PLAN.md                    # cómo (este documento)
├── README.md                  # instalar, arrancar, usar (corto)
├── pyproject.toml             # proyecto uv: deps + índice de PyTorch cu128
├── .env.example               # plantilla de variables (sin secretos)
├── .env                       # secretos reales (gitignored)
├── .gitignore                 # .env, data/, .venv/, __pycache__/
├── bamboo/
│   ├── __init__.py            # vacío
│   ├── config.py              # lee .env + constantes globales (rutas, límites, paleta)
│   ├── db.py                  # conexión SQLite, migraciones, consultas
│   ├── migraciones/
│   │   ├── 001_inicial.sql    # esquema inicial (§2)
│   │   ├── 002_idioma_grabacion.sql  # idioma por grabación (D22)
│   │   └── 003_color_hablante.sql    # color elegido para una voz (D35)
│   ├── audio.py               # ffprobe (validar + duración) y ffmpeg (→ WAV 16 kHz mono)
│   ├── transcribe.py          # PROCESO HIJO: WhisperX + alineado + pyannote → JSON
│   ├── speakers.py            # lógica pura: turnos, profesor, colores, plegado, avisos, min/max hablantes
│   ├── summarize.py           # Ollama por HTTP: troceado, resumen, unión, título
│   ├── gemini.py              # resumen con Google Gemini (D90)
│   ├── notes.py               # escribe/renombra/borra el .md en data/notas/
│   ├── pipeline.py            # run(grabacion_id): orquesta los pasos y los estados + CLI (Fase 1)
│   ├── worker.py              # hilo único con queue.Queue + recuperación al arrancar
│   ├── web.py                 # FastAPI: auth, rutas, plantillas
│   ├── prompts/
│   │   ├── resumen.txt        # prompt principal (y de cada trozo)
│   │   ├── unir.txt           # prompt para unir resúmenes parciales
│   │   └── titulo.txt         # prompt del título corto
│   ├── templates/
│   │   ├── base.html          # <head>, variables CSS, logo, navegación
│   │   ├── login.html
│   │   ├── subir.html         # móvil
│   │   ├── panel.html         # barra lateral + lista
│   │   ├── grabacion.html     # vista de una grabación (pestañas)
│   │   └── asignatura.html    # ajustes de asignatura
│   └── static/
│       ├── style.css          # TODA la paleta como variables CSS, claro/oscuro
│       ├── subir.js           # XHR con progreso + sondeo de "últimas 5"
│       ├── grabacion.js       # pestañas, saltar en el audio, muestra ▶, sondeo de estado
│       ├── logo.svg           # hoja/caña de bambú (también favicon)
│       ├── icon-192.png, icon-512.png   # Fase 5 (instalación como web app)
│       └── manifest.webmanifest         # Fase 5
├── scripts/
│   └── fase0_prueba.py        # Fase 0: transcribe+separa un audio y mide tiempo y VRAM máx.
├── tests/
│   ├── test_logica.py         # lógica pura, y cola e idioma con una BD temporal (§11)
│   └── test_web.py            # acceso y subida contra un servidor temporal, sin GPU (§11)
├── packaging/                 # Fase 5
│   ├── bamboo.service         # unidad systemd --user
│   ├── bamboo-notes.sh        # arranca el servicio si hace falta y abre el panel
│   └── bamboo-notes.desktop   # lanzador de GNOME
└── data/                      # gitignored, se crea solo
    ├── app.db
    ├── audio/<uuid>.<ext>     # originales (nunca se borran salvo "borrar grabación")
    ├── tmp/                   # WAV y JSON intermedios (se borran al terminar)
    └── notas/<asignatura>/<AAAA-MM-DD> - <título>.md
```

---

## 2. Base de datos (SQLite)

### 2.1 Conexión (`db.py`)

- **Una conexión por operación** (SQLite y los hilos no se llevan bien compartiendo conexión):

```python
@contextmanager
def conectar():
    con = sqlite3.connect(config.DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")      # por conexión, no es persistente
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
```

- `init()` (al arrancar web y CLI): crea `data/`, activa `PRAGMA journal_mode = WAL` (lectores y el
  hilo de trabajo no se bloquean entre sí) y aplica migraciones.
- **Migraciones mínimas** (habrá cambios futuros y `app.db` tendrá datos reales que no se pueden perder):
  archivos `migraciones/NNN_nombre.sql`; `init()` lee `PRAGMA user_version`, ejecuta en orden los de número
  mayor con `executescript` y actualiza `user_version`. Sin librería de migraciones.

### 2.2 Esquema (`001_inicial.sql`)

Cambios respecto a la tabla orientativa del SPEC §10 (huecos que había que cerrar):
`uuid`/`ext` (dónde está el audio), `titulo_auto`, `resumen_md`, `nota_path`.

```sql
CREATE TABLE asignaturas (
    id           INTEGER PRIMARY KEY,
    nombre       TEXT NOT NULL UNIQUE,
    color        TEXT NOT NULL,              -- token de paleta: 'pizarra', 'ocre', ... (no hex)
    idioma       TEXT NOT NULL DEFAULT 'es', -- código ISO para Whisper y para el resumen
    vocabulario  TEXT NOT NULL DEFAULT ''    -- "OSI, TCP, VLAN, subred" → initial_prompt
);

CREATE TABLE grabaciones (
    id             INTEGER PRIMARY KEY,
    uuid           TEXT NOT NULL UNIQUE,     -- nombre del archivo en data/audio/
    ext            TEXT NOT NULL,            -- extensión validada contra lista blanca
    asignatura_id  INTEGER NOT NULL REFERENCES asignaturas(id),
    titulo         TEXT,                     -- NULL hasta que lo pongo yo o lo genera Ollama
    titulo_auto    INTEGER NOT NULL DEFAULT 0, -- 1 si lo generó Ollama (se puede regenerar)
    fecha          TEXT NOT NULL,            -- 'AAAA-MM-DD' (fecha de la clase)
    duracion_s     REAL,                     -- de ffprobe al subir
    n_personas     INTEGER,                  -- opcional, del formulario
    estado         TEXT NOT NULL DEFAULT 'en_cola'
                   CHECK (estado IN ('en_cola','convirtiendo','transcribiendo',
                                     'separando_voces','resumiendo','listo','error')),
    error          TEXT,                     -- mensaje legible (§4.4)
    resumen_md     TEXT,                     -- el resumen vive en la BD; el .md es una exportación
    nota_path      TEXT,                     -- ruta relativa a data/ del .md actual
    creada_en      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE hablantes (
    id            INTEGER PRIMARY KEY,
    grabacion_id  INTEGER NOT NULL REFERENCES grabaciones(id) ON DELETE CASCADE,
    etiqueta      TEXT NOT NULL,             -- 'SPEAKER_00' o 'DESCONOCIDO'
    nombre        TEXT NOT NULL,             -- editable; por defecto 'Profesor' / 'Hablante 2'...
    rol           TEXT NOT NULL CHECK (rol IN ('profesor','alumno','otro')),
    color         TEXT NOT NULL,             -- token de paleta (el profesor se pinta en verde por rol)
    UNIQUE (grabacion_id, etiqueta)
);

CREATE TABLE segmentos (
    id            INTEGER PRIMARY KEY,
    grabacion_id  INTEGER NOT NULL REFERENCES grabaciones(id) ON DELETE CASCADE,
    hablante_id   INTEGER NOT NULL REFERENCES hablantes(id),
    inicio_s      REAL NOT NULL,
    fin_s         REAL NOT NULL,
    texto         TEXT NOT NULL
);

CREATE INDEX idx_segmentos_grabacion ON segmentos (grabacion_id, inicio_s);
CREATE INDEX idx_grabaciones_fecha   ON grabaciones (fecha DESC);
```

Decisiones:
- **Color como token, no como hex**: el CSS define cada token para claro y oscuro. Así el modo oscuro
  funciona sin tocar la BD. El color mostrado del profesor sale de `rol='profesor'` (siempre verde bambú),
  el `color` guardado se usa si deja de ser profesor.
- **Varios profesores permitidos** (no hay restricción): si uno une o marca mal, se corrige en el panel.
- **Unir hablantes** = `UPDATE segmentos SET hablante_id = destino WHERE hablante_id = origen` +
  `DELETE` del origen, en una transacción. Si el origen era profesor, el destino pasa a profesor.

---

## 3. Configuración (`config.py`)

### 3.1 Variables de `.env` (parser de ~10 líneas, sin `python-dotenv`)

| Variable | Ejemplo / defecto | Para qué |
|---|---|---|
| `BAMBOO_PASSWORD` | (obligatoria) | contraseña única de acceso |
| `BAMBOO_SECRET` | (obligatoria, 32+ bytes aleatorios: `openssl rand -hex 32`) | firmar la cookie |
| `HF_TOKEN` | (obligatoria) | modelos de pyannote |
| `OLLAMA_URL` | `http://localhost:11434` | |
| `OLLAMA_MODEL` | (se decide en Fase 0) | |
| `OLLAMA_NUM_CTX` | `16384` | **se pasa siempre explícito** (ver §6) |
| `WHISPER_MODEL` | `large-v3-turbo` | |
| `WHISPER_COMPUTE` | `int8_float16` | bajar a `int8` si falta VRAM |
| `WHISPER_BATCH` | `8` | bajar a 4 o 2 si hay OOM |

"Obligatoria" significa obligatoria **para quien la usa**, no para importar `config`:
- la web comprueba `BAMBOO_PASSWORD` y `BAMBOO_SECRET` al arrancar;
- el paso de transcripción comprueba `HF_TOKEN` antes de lanzar el hijo;
- el paso de resumen comprueba `OLLAMA_MODEL`.

Así la CLI de Fase 1 y el proceso hijo funcionan sin la contraseña de la web. El error siempre es claro
("Falta HF_TOKEN en .env") y sale antes de empezar el trabajo, no a mitad.

### 3.2 Constantes (en código, al principio de cada módulo que las usa)

```python
# config.py
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MAX_SUBIDA_BYTES = 500 * 1024 * 1024
EXTENSIONES_AUDIO = {"m4a", "mp3", "wav", "ogg", "opus", "aac", "flac", "webm", "mp4"}
PALETA = ["pizarra", "ocre", "terracota", "ciruela", "turquesa", "gris"]  # 6 tokens, orden fijo

# speakers.py
PLEGAR_SI_TURNO_MENOS_DE_S = 20    # turnos de no-profesor < 20 s → plegados
AVISO_TURNO_DESDE_S = 20           # no-profesor con un turno >= 20 s → "¿es también el profesor?"
AVISO_TOTAL_MAS_DE_S = 60          # ... o con > 60 s en total
MUESTRA_N_FRAGMENTOS = 3           # ▶ reproduce 3 segmentos cada vez (ver D88–D89)
```

---

## 4. Procesado (pipeline + worker)

### 4.1 Máquina de estados

```
            subida / CLI
                 │
                 ▼
            ┌─en_cola─┐◄──────────── reintentar / regenerar resumen (desde listo o error)
            │         │◄──────────── arranque del servidor (si estaba a medias)
            ▼
  ¿hay segmentos en BD? ──sí──────────────────────────┐
            │ no                                      │
            ▼                                         │
      convirtiendo  (ffmpeg → data/tmp/<uuid>.wav)    │
            ▼                                         │
      transcribiendo  (WhisperX + alineado)           │   proceso hijo,
            ▼                                         │   ver 4.3
      separando_voces (pyannote + asignar hablantes)  │
            ▼                                         │
   [guardar hablantes+segmentos en 1 transacción]     │
            ▼                                         ▼
      resumiendo  (Ollama: resumen [+ título si no hay o es auto]) → escribir .md
            ▼
          listo

  Cualquier excepción → error (mensaje legible). El audio original nunca se borra.
```

**Regla clave que simplifica todo:** *si la grabación ya tiene segmentos en la BD, se salta la
transcripción y se va directo a `resumiendo`.* Con esto:
- **Reintentar** tras un fallo en el resumen no re-transcribe (ni pierde nombres de hablantes).
- **Regenerar resumen** = poner `en_cola` y encolar. Mismo camino, sin tipos de trabajo distintos.
- Los segmentos se insertan **en una sola transacción**: o están todos o no está ninguno.
- (Re-transcribir desde cero no está en el SPEC → no existe. Si hiciera falta: borrar segmentos y reintentar.)

**Título:** se genera si `titulo IS NULL` o `titulo_auto = 1`. Si lo escribí yo, nunca se pisa.

### 4.2 `pipeline.py`

```python
def run(grabacion_id: int) -> None
    """Ejecuta los pasos pendientes, actualizando 'estado' en la BD.
    Captura excepciones: estado='error', error=mensaje_legible(e). Borra data/tmp/<uuid>.* en finally."""

def crear_grabacion(ruta_origen: Path, asignatura: str, fecha: str,
                    titulo: str | None, n_personas: int | None, mover: bool) -> int
    """Valida con audio.probar(), copia/mueve a data/audio/<uuid>.<ext>, crea la asignatura si no existe,
    inserta la fila. La usan la CLI (copia) y la subida web (mueve el .part)."""

def main() -> None   # python -m bamboo.pipeline audio.m4a --asignatura Redes [--fecha AAAA-MM-DD]
                     #   [--titulo T] [--personas N] [--json salida.json]
                     # python -m bamboo.pipeline --id N      (reprocesa una grabación existente)
    """Fase 1: crear_grabacion + run() en primer plano, imprime estados y la ruta del .md.
    --json vuelca los segmentos con hablantes (el 'JSON' del SPEC Fase 1).
    --id N: run(N) sobre una grabación ya creada (para probar reintentos sin panel)."""
```

Pasos internos (funciones privadas en el mismo archivo, sin clases):
1. `_estado(id, estado)` → `UPDATE grabaciones SET estado=?, error=NULL`.
2. `audio.a_wav(origen, destino)`.
3. `_transcribir(id, wav, idioma, vocabulario, n_personas)` → lanza el proceso hijo (4.3), va
   actualizando el estado según lo que imprime, lee el JSON resultante.
4. `speakers.construir_hablantes(segmentos)` → filas de hablantes con rol/nombre/color; insertar todo.
5. `summarize.resumir(...)` / `summarize.titulo(...)` → guardar `resumen_md`, `titulo`.
6. `notes.escribir(id)`.

### 4.3 Transcripción en proceso hijo (`transcribe.py`) — **cambio respecto al SPEC §2, aprobado (D1)**

El SPEC pide liberar la GPU con `del` + `gc.collect()` + `torch.cuda.empty_cache()`. Eso libera los
modelos, pero **el contexto CUDA del proceso se queda reservado** (~300-500 MB) mientras viva el
servidor, y un fallo nativo (OOM de CTranslate2, segfault) tumbaría la web entera.
**Propuesta:** la parte de GPU se ejecuta como `python -m bamboo.transcribe` en un subproceso.
Al terminar el proceso, el sistema libera **toda** la VRAM; si revienta, solo falla ese trabajo.
Dentro del hijo se mantiene igualmente el "un modelo cada vez" con `del`/`gc`/`empty_cache`
(8 GB no dan para tener Whisper y pyannote cargados a la vez).

Contrato del hijo (sin acceso a la BD, solo archivos y stdout):

```
python -m bamboo.transcribe --wav data/tmp/<uuid>.wav --salida data/tmp/<uuid>.json
       --idioma es [--vocabulario "OSI, TCP"] [--min-hablantes N --max-hablantes M]

stdout: SOLO líneas "@estado transcribiendo" / "@estado separando_voces" (el padre las lee con Popen)
stderr: redirigido a un archivo data/tmp/<uuid>.log (NO a un PIPE)
salida JSON: {"segmentos": [{"inicio": 0.0, "fin": 4.2, "texto": "...", "hablante": "SPEAKER_00"}, ...]}
código de salida ≠ 0 → el padre lee las últimas ~20 líneas de <uuid>.log para el mensaje de error
```

**Ojo con el bloqueo de tuberías:** WhisperX y pyannote escriben muchísimo en stderr (avisos, barras tqdm).
Si stderr fuera un `PIPE` que nadie vacía, al llenarse (~64 KB) el hijo se queda bloqueado para siempre.
Por eso stderr va a un archivo y stdout solo lleva las líneas `@estado`.

**Timeout aparte:** el bucle `for linea in proc.stdout` no tiene timeout propio. Usar un
`threading.Timer(limite, proc.kill)` que se cancela al terminar el hijo.

Esqueleto (la API exacta es **[VERIFICAR]** con la versión instalada de WhisperX):

```python
def main():
    import gc, torch, whisperx           # importación perezosa: solo aquí
    audio = whisperx.load_audio(wav)

    print("@estado transcribiendo", flush=True)
    modelo = whisperx.load_model(WHISPER_MODEL, "cuda", compute_type=WHISPER_COMPUTE,
                                 language=idioma, asr_options={"initial_prompt": vocabulario or None})
    res = modelo.transcribe(audio, batch_size=WHISPER_BATCH, language=idioma)
    _liberar(modelo)

    try:   # el modelo de alineado puede no existir para algún idioma → seguir sin alinear
        m_al, meta = whisperx.load_align_model(language_code=idioma, device="cuda")
        res = whisperx.align(res["segments"], m_al, meta, audio, "cuda", return_char_alignments=False)
        _liberar(m_al)
    except ...: avisar por stderr y continuar

    print("@estado separando_voces", flush=True)
    diar = DiarizationPipeline(token=HF_TOKEN, device="cuda")   # ruta/argumento cambian entre versiones
    turnos = diar(audio, min_speakers=..., max_speakers=...)
    res = whisperx.assign_word_speakers(turnos, res)
    _liberar(diar)
    # segmentos sin 'speaker' → "DESCONOCIDO"
    escribir JSON
```

- Para no dejar un hijo huérfano usando la GPU, el hijo pide al kernel que lo mate si el padre desaparece
  (`PR_SET_PDEATHSIG`), y se lanza en sesión propia para que el `Ctrl+C` no le llegue antes que al padre (D23).
- Timeout generoso (p. ej. 3 × duración del audio + 10 min) para que un cuelgue no bloquee la cola.

### 4.4 Errores legibles

`pipeline.mensaje_legible(e)` traduce lo conocido y deja el resto tal cual (recortado a ~500 caracteres):

| Causa | Mensaje |
|---|---|
| ffprobe sin pista de audio | "El archivo no es un audio válido." |
| "CUDA out of memory" en stderr del hijo | "Sin memoria en la GPU. Baja WHISPER_BATCH en .env y reintenta." |
| 401/403 de Hugging Face | "Token de Hugging Face inválido o no aceptaste las condiciones de pyannote." |
| `ConnectionRefusedError` a Ollama | "Ollama no está arrancado (systemctl start ollama)." |
| modelo de Ollama no encontrado | "No está descargado el modelo X (ollama pull X)." |
| timeout del hijo | "La transcripción tardó demasiado y se canceló." |

### 4.5 `worker.py`

```python
_cola: queue.Queue[int]

def arrancar() -> None
    """Llamado en el lifespan de FastAPI:
    1) UPDATE grabaciones SET estado='en_cola' WHERE estado IN ('convirtiendo','transcribiendo',
       'separando_voces','resumiendo')   ← si el servidor se cayó a medias, no se quedan colgadas
    2) encolar todas las 'en_cola' por id ascendente
    3) lanzar un threading.Thread(daemon=True) que hace: while True: id = _cola.get(); pipeline.run(id)
    Antes: coge un bloqueo (data/servidor.lock) para que no haya dos servidores, y vacía data/tmp/ (D24)."""

def encolar(grabacion_id: int) -> None
def posicion(grabacion_id: int) -> int
    """Se calcula desde la BD: 1 + las 'en_cola' con id menor + la que esté en proceso. No desde la Queue."""
```

**Importante:** Uvicorn con **un solo worker** y **sin `--reload`** en uso normal. Con varios workers
habría varios hilos de cola peleando por la GPU; `--reload` reinicia a mitad de un trabajo.

---

## 5. Hablantes (`speakers.py`, lógica pura)

Concepto clave: **segmento** = lo que devuelve WhisperX (una frase). **Turno** = segmentos
consecutivos del mismo hablante. El plegado y los avisos del SPEC §5 se aplican a **turnos**,
no a segmentos sueltos (si no, una explicación larga del alumno partida en frases quedaría plegada).

```python
def rango_hablantes(n_personas: int | None) -> tuple[int | None, int | None]
    """None → (None, None). n → (max(1, n-1), n+1). El nº del formulario es aproximado."""

def construir_hablantes(segmentos: list[dict]) -> list[dict]
    """De las etiquetas del JSON a filas de 'hablantes':
    - el de más tiempo total (excluyendo 'DESCONOCIDO') → rol 'profesor', nombre 'Profesor'
    - resto → rol 'alumno', nombre 'Hablante N' (N por orden de tiempo total)
    - 'DESCONOCIDO' → rol 'otro'
    - color: PALETA[i % 6] por orden de tiempo total"""

def tiempo_por_hablante(segmentos) -> dict[int, float]
def agrupar_turnos(segmentos) -> list[dict]
    """[{hablante_id, inicio_s, fin_s, duracion_s, segmentos: [...]}] en orden temporal."""

def marcar_plegado(turnos, roles: dict[int, str]) -> list[dict]
    """Añade 'plegado': True a turnos de no-profesor con duracion_s < PLEGAR_SI_TURNO_MENOS_DE_S."""

def sugerir_union(turnos, roles) -> list[int]
    """IDs de hablantes no-profesor con algún turno >= AVISO_TURNO_DESDE_S
    o con total > AVISO_TOTAL_MAS_DE_S → aviso '¿Es también el profesor?'."""

def fragmentos_muestra(segmentos, hablante_id) -> list[tuple[float, float]]
    """Los MUESTRA_N_FRAGMENTOS segmentos más largos de ese hablante, ordenados por inicio."""  # cambiado: D88–D89
```

Las operaciones de BD sobre hablantes (renombrar, cambiar rol, unir, cambiar el hablante de un
segmento) van como funciones en `db.py`. Después de cualquiera de ellas: `notes.escribir(id)`
para que el `.md` refleje los nombres nuevos.

---

## 6. Resumen (`summarize.py`)

### 6.1 Llamada a Ollama (stdlib, sin dependencias)

```python
def _ollama(prompt: str, keep_alive) -> str
    """POST {OLLAMA_URL}/api/generate con urllib.request, stream=False, timeout=900.
    think = false (los modelos candidatos "razonan" por defecto: gasta tiempo y tokens de salida)
    options = {"num_ctx": OLLAMA_NUM_CTX, "temperature": 0.3}"""
```

- **`num_ctx` siempre explícito.** Si no se pasa, Ollama usa un contexto pequeño por defecto y
  **recorta en silencio** el principio del texto: el resumen saldría sin la primera media hora de clase.
- Llamadas intermedias con `keep_alive="2m"` (no recargar el modelo por cada trozo); la última con
  `keep_alive=0`. Orden: trozos → unión → **título al final** (si toca generarlo), para que la última
  llamada real sea la que libera. Además, en un `finally`, una petición de descarga (`{"model": X, "keep_alive": 0}`)
  para garantizar que la VRAM se libera aunque algo falle.

### 6.2 Formato de entrada

Se construye desde los **turnos** (más compacto que segmento a segmento), con los nombres actuales:

```
[12:04] PROFESOR (Profesor): La máscara /24 significa que...
[13:10] [PREGUNTA DE ALUMNO] (Hablante 2): ¿Y si es /25?
[13:15] PROFESOR (Profesor): Entonces tienes 126 hosts...
```

### 6.3 Troceado (map-reduce)

```python
CARACTERES_POR_TOKEN = 3       # estimación conservadora para español; sin tokenizador
RESERVA_SALIDA_TOKENS = 2048

def trocear(lineas: list[str], presupuesto_tokens: int) -> list[list[str]]
    """Parte en trozos que caben en el presupuesto, cortando SOLO entre líneas (turnos).
    Un turno más largo que el presupuesto se parte por frases."""

def resumir(lineas) -> str
    """presupuesto = OLLAMA_NUM_CTX - tokens(prompt) - RESERVA_SALIDA_TOKENS
    1 trozo → resumen.txt directo.
    N trozos → resumen.txt por trozo ("parte i de N") → unir.txt con todos los parciales."""

def titulo(resumen_md) -> str
    """titulo.txt → limpiar comillas/punto final, recortar a 8 palabras."""
```

### 6.4 Prompts (`bamboo/prompts/*.txt`)

- Marcadores `{{transcripcion}}`, `{{parte}}`, `{{resumenes}}`, sustituidos con
  `str.replace` (no `str.format`: el texto puede llevar llaves).
- `resumen.txt` debe decir explícitamente: las líneas `[PREGUNTA DE ALUMNO]` son **solo contexto**;
  secciones del SPEC §6 en ese orden; **omitir las vacías**; **no perder nunca avisos** de exámenes,
  entregas y fechas; no inventar nada que no esté en la transcripción; salida en Markdown **siempre en español** (D17).
- Se leen del disco en cada llamada: retocar el prompt no requiere reiniciar el servidor.

---

## 7. Notas Markdown (`notes.py`)

```python
def escribir(grabacion_id: int) -> Path
    """Genera data/notas/<asignatura>/<fecha> - <título>.md desde la BD.
    Si el nombre cambia (título renombrado), borra el .md anterior (nota_path) y guarda la nueva ruta."""

def borrar(grabacion_id: int) -> None
def nombre_seguro(texto: str) -> str
    """Quita / \\ : * ? " < > | y caracteres de control, colapsa espacios, máx. 80 caracteres."""
```

Contenido del `.md`: cabecera mínima (asignatura, fecha, duración), `# Título`, el resumen y
`## Transcripción` con `**Nombre** [mm:ss] texto` por turno (sin plegar: en el `.md` va todo).
Si el nombre ya existe para otra grabación → sufijo ` (2)`.

---

## 8. Web (`web.py`)

### 8.1 Autenticación

- Cookie `bamboo_sesion` = `hmac.new(BAMBOO_SECRET, b"bamboo-sesion-v1", sha256).hexdigest()`;
  `max_age` 1 año, `httponly`, `samesite="lax"` (esto además evita CSRF desde otras webs).
  Cambiar `BAMBOO_SECRET` cierra todas las sesiones.
- Contraseña y cookie se comparan con `hmac.compare_digest` (tiempo constante).
- Contraseña incorrecta → `time.sleep(1)` antes de responder (freno barato a fuerza bruta).
- Una dependencia/middleware: todo exige sesión salvo `/login`, `/static/*`, `/healthz`.
  Peticiones HTML sin sesión → redirect a `/login`; `/api/*` → 401.
- Formularios: todos `application/x-www-form-urlencoded`, leídos con un helper
  `async def leer_form(request) -> dict` (`urllib.parse.parse_qs` sobre `await request.body()`),
  así no hace falta `python-multipart`.

### 8.2 Rutas

| Método | Ruta | Qué hace | Respuesta |
|---|---|---|---|
| GET | `/healthz` | para el script lanzador (sin auth) | `ok` |
| GET/POST | `/login` | formulario / comprobar contraseña | HTML / redirect |
| POST | `/logout` | borra cookie | redirect `/login` |
| GET | `/` | | redirect `/panel` |
| GET | `/subir` | página móvil | HTML |
| POST | `/api/subir?ext=&asignatura=&nueva_asignatura=&idioma=&fecha=&titulo=&personas=` | **cuerpo = bytes del archivo** (ver 8.3) | JSON `{id, posicion}` |
| GET | `/api/recientes` | últimas 5 subidas con estado | JSON |
| GET | `/panel?asignatura=&desde=&hasta=` | barra lateral + lista agrupada por mes | HTML |
| GET | `/grabacion/{id}` | vista con pestañas | HTML |
| GET | `/api/grabacion/{id}/estado` | sondeo mientras procesa | JSON `{estado, error, posicion}` |
| GET | `/audio/{id}` | audio original, con soporte Range | `FileResponse` |
| GET | `/grabacion/{id}/nota.md` | descarga | `FileResponse` (attachment) |
| POST | `/grabacion/{id}/titulo` | renombrar (pone `titulo_auto=0`) | redirect |
| POST | `/grabacion/{id}/reintentar` | solo desde `error` | redirect |
| POST | `/grabacion/{id}/regenerar` | solo desde `listo` | redirect |
| POST | `/grabacion/{id}/borrar` | BD (cascade) + audio + `.md`; no si está procesándose (409) | redirect `/panel` |
| POST | `/grabacion/{id}/hablantes` | `nombre_<id>`, `rol_<id>`, `color_<id>` de todas las voces (D35, D39) | redirect `#hablantes` |
| POST | `/hablante/{id}/unir` | `destino_id` | redirect |
| POST | `/segmento/{id}` | `texto` y, opcional, `hablante_id` (el lápiz, D32 y D36) | redirect `#s{id}` |
| GET/POST | `/asignatura/{id}` | ajustes: nombre, color, idioma, vocabulario | HTML / redirect |

Patrón POST → redirect → GET para todo lo que edita: sin JavaScript para los formularios.
Rutas que solo tocan SQLite se declaran con `def` (FastAPI las ejecuta en un hilo aparte);
la de subida es `async def` porque lee el stream.

### 8.3 Subida en streaming (cuerpo crudo, no multipart)

Por qué: con `UploadFile`, Starlette guarda **todo** el archivo en un temporal *antes* de que tu código
lo vea, así que no puedes cortar a los 500 MB ni controlar dónde se escribe.

1. Cliente: `XMLHttpRequest` (no `fetch`: `fetch` no da progreso de subida) con `xhr.send(file)`,
   metadatos en la query string, `xhr.upload.onprogress` → barra real.
2. Servidor: validar `ext` contra `EXTENSIONES_AUDIO`; si hay `Content-Length` > límite → 413 sin leer.
3. `async for chunk in request.stream()` → escribir en `data/tmp/subida-<uuid>.<ext>` contando bytes;
   si se pasa de `MAX_SUBIDA_BYTES` → borrar el temporal y 413. **No fiarse de `Content-Length`.**
4. `pipeline.crear_grabacion(..., mover=True)` valida con ffprobe y mueve a `data/audio/` → `{id, posicion}`.
5. Pase lo que pase, el temporal se borra en `finally`.

### 8.4 Audio en el panel — **[VERIFICAR] en Fase 3**

- Saltar al segundo de un fragmento necesita **HTTP Range**. Comprobar con
  `curl -sI -H "Range: bytes=0-99" .../audio/1` que devuelve `206`. `FileResponse` de Starlette lo
  soporta en versiones recientes.
- Comprobar que el `.m4a` (AAC) se reproduce y permite saltar en **GNOME Web** (usa GStreamer; en
  Fedora el AAC depende de los plugins instalados) y en Chromium. Si GNOME Web falla: generar en el
  paso `convirtiendo` una copia `data/audio/<uuid>.web.mp3` y servir esa. No hacerlo si no hace falta.

---

## 9. Interfaz

### 9.1 CSS (`style.css`)
- Todas las variables de la paleta del SPEC §7 en `:root` y en `@media (prefers-color-scheme: dark)`.
- Tokens de hablante/asignatura, propuesta inicial (ajustar, contraste ≥ 4.5:1 sobre el fondo):

| Token | Claro | Oscuro |
|---|---|---|
| `bambu` (profesor) | `#4F7A30` | `#8DBF68` |
| `pizarra` | `#4A6A8A` | `#8FB0D0` |
| `ocre` | `#82621A` | `#D6B25E` |
| `terracota` | `#9C5136` | `#E0957A` |
| `ciruela` | `#7A4A72` | `#C192B8` |
| `turquesa` | `#276C68` | `#74C2BC` |
| `gris` | `#6B645A` | `#B8AFA3` |

- Clases `.c-<token>` que fijan `--color` y se usan en el punto, el borde del turno y el nombre.

### 9.2 Páginas
- **base.html**: logo SVG + "Bamboo Notes", `<meta viewport>`. Cabecera en el móvil; barra lateral desde 62rem
  (en la Fase 3 se le añaden Clases y asignaturas). Estilo de `referencias_visuales/` (D20).
- **subir.html**: botón grande `<input type="file" accept="audio/*,.m4a">`; `<select>` de asignatura
  con opción "+ Nueva…" que muestra un `<input>`; `<select>` de idioma (viene el de la asignatura, D22);
  `<input type="date">` con hoy por defecto;
  título y nº de personas opcionales; `<progress>`; mensaje "Recibido · en cola (posición N)";
  lista de las últimas 5 (sondeo cada 5 s a `/api/recientes`).
- **panel.html**: barra lateral (asignaturas con punto de color y nº, "Todas"); filtros de fechas con
  `<input type="date">` en un `<form method=get>`; lista agrupada por mes (nombres de meses en una
  lista constante en español, sin depender del `locale`).
- **grabacion.html**:
  - Cabecera: título editable (formulario en línea), asignatura, fecha, duración, botones.
  - Reproductor fijo arriba (`position: sticky`): `<audio>` con mandos propios (D37).
  - Pestañas Resumen · Transcripción · Hablantes (JS mínimo que alterna `hidden`; recuerda la pestaña con `#hash`).
  - **Resumen**: `markdown-it-py` en el servidor con `html: False` y sin imágenes (D27): el texto viene de un
    LLM y no debe poder inyectar HTML ni hacer peticiones fuera.
  - **Transcripción**: cada turno con borde del color del hablante; cada segmento es
    `<span data-t="inicio_s">` → clic = `audio.currentTime = t; audio.play()`. Turnos plegados con
    `<details><summary>Pregunta de alumno · 0:12</summary>…</details>` (nativo, sin JS).
    Cada segmento tiene un lápiz con su texto y "Cambiar hablante" (menú de voces solo para ese segmento, D36 y D38).
  - **Hablantes**: por hablante → punto de color, nombre (input), rol (select), tiempo total,
    botón ▶ muestra (`data-fragmentos='[[i,f],...]'`; JS reproduce cada uno y salta al siguiente en
    `timeupdate`), "Unir con…" (select + botón). Cajas de aviso "¿Es también el profesor?" con botón de unir.
  - Mientras el estado no sea `listo`/`error`: sondeo cada 3 s y recarga al cambiar a `listo`.
- **asignatura.html**: nombre, color (radios con los 6 tokens), idioma (select es/ca/en), vocabulario (textarea).

### 9.3 Iconos
SVG en línea (play, editar, papelera, descargar, reintentar). Sin librerías externas: funcionan sin internet.

---

## 10. Fases (briefs para Sonnet)

Cada fase es una sesión independiente. Al empezar: leer `SPEC.md` + este plan, **pedir OK**,
implementar, comprobar el "hecho cuando", enseñar el resultado y **un commit por fase**.

### Fase 0 — Entorno
- [ ] `git init`, `.gitignore`, `.env.example`, `pyproject.toml` con `requires-python = "==3.11.*"`.
- [ ] `README.md` corto (instalar, arrancar, usar); se actualiza al final de **cada** fase (SPEC §13).
- [ ] `uv venv --python 3.11` (ya hay `/usr/bin/python3.11` y `uv` instalados).
- [ ] **[VERIFICAR]** PyTorch con CUDA 12.8+ (sm_120, Blackwell): índice `https://download.pytorch.org/whl/cu128`
      configurado en `[tool.uv.index]`/`[tool.uv.sources]`. Prueba: `torch.cuda.is_available()` y
      `torch.cuda.get_device_capability()` → `(12, 0)`, y una operación real en GPU (no basta con `is_available`).
- [ ] Instalar `whisperx` **sin que reemplace el torch de CUDA** por uno de CPU. **[VERIFICAR]** conflictos de
      cuDNN entre CTranslate2 (faster-whisper) y torch.
- [ ] **[VERIFICAR]** Token de HF en `.env` y condiciones aceptadas en la web de los modelos de pyannote
      que use la versión instalada (son modelos con acceso restringido: lo hace Oleg en el navegador).
- [ ] **[VERIFICAR]** API de diarización de la versión instalada (`whisperx.diarize.DiarizationPipeline`,
      `use_auth_token` vs `token`) y nombre del modelo `large-v3-turbo` en faster-whisper.
- [ ] Ollama: `ollama list` sale vacío ahora mismo → comprobar `systemctl status ollama`. Proponer **2 modelos
      candidatos** (7-9B Q4, buen español, contexto ≥ 16k; mirar qué hay en la librería de Ollama en ese momento),
      medir con `num_ctx=16384` la **VRAM real** (`nvidia-smi`) y el tiempo de resumir un texto de ~1 h.
      Oleg elige; no decidir solo. Si no cabe, probar `OLLAMA_FLASH_ATTENTION=1` y `OLLAMA_KV_CACHE_TYPE=q8_0`.
- [ ] `scripts/fase0_prueba.py audio_10min.m4a`: transcribe + separa e imprime tiempo total y **VRAM máxima**.
      Ojo: `torch.cuda.max_memory_allocated()` **no ve la memoria de CTranslate2** → medir con un hilo que lee
      `nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits` cada 0,5 s y guarda el máximo.
- **Hecho cuando**: la RTX 5060 se ve en torch, el script transcribe+separa 10 min, y hay un informe con
  tiempo, VRAM máxima y la tabla de los 2 modelos de Ollama.

### Fase 1 — Pipeline por línea de comandos
- [ ] `config.py`, `db.py` + `001_inicial.sql`, `audio.py`, `transcribe.py`, `speakers.py`,
      `summarize.py` + prompts, `notes.py`, `pipeline.py` (con `main()`).
- [ ] `tests/test_logica.py` (§11) pasando.
- **Hecho cuando**: `python -m bamboo.pipeline clase.m4a --asignatura Redes` crea la fila, pasa por
  todos los estados, deja el `.md` completo en `data/notas/Redes/` y con `--json` vuelca los segmentos.
  Probar también: audio corrupto → `error` legible; Ollama parado → `error`, y al reintentar con
  `--id N` no re-transcribe.

### Fase 2 — Web de subida + cola + estados
- [x] `worker.py`, `web.py` (auth, `/login`, `/subir`, `/api/subir`, `/api/recientes`, `/healthz`),
      `base.html`, `login.html`, `subir.html`, `subir.js`, `style.css` (paleta completa ya), `logo.svg`.
- [x] Arranque: `uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001` (1 worker, sin `--reload`).
- [x] **[VERIFICAR] Firewall de Fedora**: mirar `firewall-cmd --get-active-zones` y `firewall-cmd --list-all`.
      La zona por defecto de Fedora Workstation (`FedoraWorkstation`) suele permitir entrada TCP/UDP en los
      puertos 1025-65535. Si es así, el puerto de la app **ya está abierto en cualquier red** a la que se conecte el portátil
      (Wi-Fi del instituto, viajes, cafeterías), protegido solo por la contraseña. Explicarle la consecuencia a
      Oleg y que **él decida** (p. ej. zona más restrictiva para redes públicas). No cambiar el firewall por tu cuenta.
- **Hecho cuando**: desde el iPhone por Wi-Fi subo un audio, veo la barra de progreso, "en cola (posición N)"
  y el estado avanza hasta "listo" en la lista de últimas 5. Probar: archivo > 500 MB rechazado, `.txt`
  renombrado a `.m4a` rechazado por ffprobe, reiniciar el servidor a mitad → la grabación se retoma.

### Fase 3 — Panel y hablantes
- [x] `panel.html`, `grabacion.html`, `grabacion.js`, rutas de panel/grabación/audio/hablantes/segmentos.
- [x] Verificaciones de §8.4: Range, motor Chromium y GNOME Web (ver notas de verificación).
- **Hecho cuando**: puedo poner nombre al profesor, ver la transcripción coloreada con los alumnos plegados,
  oír la muestra de un hablante, unir dos hablantes, cambiar el de un segmento y saltar en el audio con clic.

### Fase 4 — Pulido
- [x] Reintentar, regenerar resumen, borrar (con `confirm()` y 409 si está procesándose), descargar `.md`,
      `asignatura.html`, editar título.
- [x] Añadido por Oleg (2026-12-04): grupos de asignaturas, color de asignatura (solo verdes), tema Auto/Claro/Oscuro
      y copia de las notas en su vault de Obsidian (`vault.py`, D40-D47).
- **Hecho cuando**: todo el flujo funciona sin tocar la terminal.

### Fase 5 — Escritorio + acceso desde la red (sin Tailscale; ver el final del documento: D120-D125)
- [x] `packaging/bamboo.service` (systemd `--user`, `Restart=on-failure`, `KillMode=mixed` (D23)) y
      `scripts/servicio.sh` (`verificar`, `instalar`, `quitar`, `estado`).
- [x] Interruptor «Red» (barra lateral y Ajustes), cerrado de fábrica, solo desde el PC, con cierre automático.
- [x] `manifest.webmanifest` e iconos PNG 192/512 para «Instalar como aplicación web» de GNOME Web.
- [ ] **Pendiente de Oleg:** `scripts/servicio.sh instalar` (con el servidor de mano parado) y probar a abrir y cerrar
      la red desde el móvil. Sustituye al plan de Tailscale y del `.desktop`: sin firewall que tocar.

---

## 11. Tests (`tests/test_logica.py`)

Con `assert` y sin pytest. `tests/test_logica.py`: lógica pura, más cola, recuperación e idioma con una BD
temporal. `tests/test_web.py`: acceso, límites de subida, archivo falso, panel, audio por trozos y edición de
hablantes contra un servidor temporal, con la cola desactivada. Ninguno usa la GPU ni toca `data/`.
Con datos inventados de pocos segmentos:

- `construir_hablantes`: el de más tiempo es profesor; colores en orden; `DESCONOCIDO` es `otro`.
- `agrupar_turnos`: segmentos consecutivos del mismo hablante se juntan; uno de otro hablante corta.
- `marcar_plegado`: turno de alumno de 19 s plegado, de 20 s no; el profesor nunca.
- `sugerir_union`: alumno con un turno de 25 s → sugerido; con 3 turnos de 25 s en total (< 60) y ninguno
  ≥ 20 → no; con 70 s en total → sí.
- `rango_hablantes`: `None → (None, None)`, `1 → (1, 2)`, `5 → (4, 6)`.
- `trocear`: nunca corta una línea por la mitad si cabe; ningún trozo supera el presupuesto; no pierde líneas.
- `nombre_seguro`: `"a/b:c?"` no contiene separadores; longitud ≤ 80.

Lo que toca GPU, Ollama o red se comprueba a mano con el "hecho cuando" de cada fase.

---

## 12. Registro de decisiones

Decisiones de este plan que **cambian o concretan el SPEC**. **D1-D8 aprobadas por Oleg el 2026-12-02**:
donde difieran del SPEC, mandan estas (no hace falta volver a preguntar).

| # | Decisión | Motivo |
|---|---|---|
| D1 | La GPU se usa en un **proceso hijo** (`bamboo.transcribe`) en vez de liberar con `del`/`empty_cache` en el servidor | libera el 100 % de la VRAM y un fallo nativo no tumba la web |
| D2 | Columnas extra: `uuid`, `ext`, `titulo_auto`, `resumen_md`, `nota_path` | sin ellas no se encuentra el audio ni se sabe si el título se puede regenerar |
| D3 | "Si hay segmentos, no se re-transcribe" | reintentar y regenerar resumen sin perder nombres de hablantes, con un solo camino |
| D4 | Subida como cuerpo crudo + XHR, sin multipart | límite real de 500 MB, progreso real, sin `python-multipart` |
| D5 | Plegado y avisos por **turno**, no por segmento | un segmento de WhisperX es una frase; el SPEC habla de intervenciones |
| D6 | El resumen se guarda en la BD; el `.md` se regenera al editar | una sola fuente de verdad; el `.md` siempre refleja los nombres actuales |
| D7 | Dependencia `markdown` para mostrar el resumen | escribir un parser de Markdown a mano sería peor |
| D8 | Migraciones con `PRAGMA user_version` + archivos `.sql` | vendrán cambios y `app.db` tendrá datos reales |

(Añadir aquí las decisiones nuevas de cada fase, con fecha.)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D9 | 2026-12-02 | `torch~=2.8.0` (cu128), `torchvision~=0.23.0` y `whisperx>=3.8.6,<3.9` fijados en `pyproject.toml` | sin fijarlos, la resolución elegía torch 2.11 con un whisperx 3.7 antiguo; `torchvision` hay que declararlo para que salga del índice cu128 |
| D10 | 2026-12-02 | Telemetría de pyannote desactivada (`PYANNOTE_METRICS_ENABLED=0`) en el proceso de transcripción | viene activada y enviaría datos de cada audio (duración, número de voces) a `otel.pyannote.ai`; la app es 100 % local |
| D11 | 2026-12-02 | El hijo guarda su stdout para las líneas `@estado` y redirige el resto a stderr | WhisperX y torch escriben en stdout |
| D12 | 2026-12-02 | ffmpeg/ffprobe solo con protocolo `file` y contenedores de audio en lista blanca | un archivo subido que en realidad sea una lista de reproducción no puede hacer leer otros archivos |
| D13 | 2026-12-02 | Antes de transcribir se descargan de la GPU los modelos que Ollama tenga cargados | 8 GB no dan para ambos |
| D14 | 2026-12-02 | Las variables de entorno reales mandan sobre `.env` | permite probar fallos (`OLLAMA_URL=...`) sin tocar el archivo |
| D15 | 2026-12-02 | Se filtran las secciones del resumen que el modelo rellena con "(vacío)"; el título se limita a 8 palabras sin acabar en preposición | `qwen3.5:4b` no siempre obedece el prompt |
| D16 | 2026-12-02 | Idiomas de clase: **español (principal), catalán e inglés** (requisito de Oleg). Van por asignatura; añadir uno = una entrada en `config.IDIOMAS`. La interfaz se queda solo en español. El alineado solo se salta si el idioma no tiene modelo; si lo tiene y no carga, la grabación queda en `error` | más idiomas en el futuro; por D3 una transcripción sin alinear no se repetiría |
| D17 | 2026-12-02 | El resumen y el título van **siempre en español** (decisión de Oleg; cambia SPEC §6) | entiende mejor los apuntes |
| D18 | 2026-12-02 | Modelo de resumen: `huihui_ai/qwen3.5-abliterated:9b` (elegido por Oleg) | conserva mejor los avisos que `qwen3.5:4b` |
| D19 | 2026-12-02 | `DISABLE_SAFETENSORS_CONVERSION=true` en el proceso de transcripción | `transformers` bajaba una segunda copia del modelo catalán (1,26 GB de más) |

### Fase 0: verificado en la máquina (2026-12-02)

- RTX 5060: `capability (12, 0)`, `sm_120` en `get_arch_list()`, matmul y convolución (cuDNN 9.10) correctos con torch 2.8.0+cu128.
- CTranslate2 4.9.1 funciona en la RTX 5060 con `large-v3-turbo`, tanto en `int8_float16` como en `float16`.
- Transcripción + alineado con voz sintética (espeak-ng, 41 s): VRAM máxima 1,9 GB; 11,5 s en la segunda pasada
  (la carga de modelos domina en audios tan cortos: **no** sirve para estimar una clase). El VAD no pide token.
- Separación de voces con `community-1` (clip sintético de 2 voces, 30 s): 2 hablantes bien asignados, VRAM máxima 3,7 GB.
  `torchcodec` roto no afecta (confirmado). Falta medirlo con audio real.
- Ollama, medido con `num_ctx=16384`, `think: false`, entrada sintética de 9.600 tokens (40.000 caracteres):

  | Modelo | VRAM máx. | En GPU | Velocidad | Tiempo total | 5 hechos de control |
  |---|---|---|---|---|---|
  | `qwen3.5:4b` | 4,3 GB | 100 % | 60 tok/s | 23 s | todos |
  | `huihui_ai/qwen3.5-abliterated:9b` (misma talla y cuantización que el 9b oficial) | 6,8 GB | 100 % | 45 tok/s | 30 s | todos |

  Ninguno devolvió razonamiento. La entrada salió a unos 4,2 caracteres/token (la estimación de 3 del §6.3 es prudente).
- `qwen3.5:9b-q4_K_M` y `qwen3:8b`: aprobados, pero la descarga falló el 2026-12-02: no se llega a
  `*.r2.cloudflarestorage.com` (172.64.66.1 / 172.64.190.1) por IPv4 ni IPv6, y el resto de webs sí responden.
  Causa no confirmada (posible bloqueo de IPs de Cloudflare por el operador). Reintentar otro día.
- Voz real (micro del portátil, 1,5 min, 1 hablante, parte a ~3 m): 18,6 s en total, VRAM máxima 3,6 GB, un solo
  `SPEAKER_00`, texto correcto salvo nombres propios ("Bambú" por Bamboo, "Olek" por Oleg). Los avisos de Lightning,
  TF32 y `std()` no impiden el resultado.
- **Fase 0 cerrada por Oleg el 2026-12-02.** Modelo de resumen provisional: `qwen3.5:4b` (por debajo del rango
  7-9B del SPEC; cambiar a `qwen3.5:9b-q4_K_M` cuando se pueda descargar, solo `OLLAMA_MODEL` en `.env`).
- **Arrastrado a la Fase 1:** prueba con ~10 min de clase real y varias voces (tiempo y VRAM máxima).
- API de diarización (whisperx 3.8.6): `from whisperx.diarize import DiarizationPipeline`; `DiarizationPipeline(token=..., device="cuda")`.
  Modelo por defecto `pyannote/speaker-diarization-community-1` (acceso restringido: hay que aceptar condiciones).
- `torchcodec` no carga con el FFmpeg 9 de Fedora (soporta 4-7): sale un aviso al importar pyannote. WhisperX decodifica con el
  `ffmpeg` de consola y pasa el audio en memoria, así que no debería afectar. **Pendiente** confirmarlo separando voces.
- Descargas en la primera ejecución: Whisper (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`), alineado en español
  (`VOXPOPULI_ASR_BASE_10K_ES` de torchaudio) y `punkt_tab` de nltk.

### Fase 1: verificado en la máquina (2026-12-02)

- Voz real (1,5 min, `.m4a`): todos los estados hasta `listo` en 27 s. Voz sintética de 2 personas: profesor y alumno bien separados.
- Los 9 formatos admitidos pasan ffprobe y la conversión; un `.m4a` de bytes aleatorios y una lista de reproducción disfrazada se rechazan.
- Ollama caído o modelo inexistente: `error` legible; `--id N` reintenta sin re-transcribir y conserva los nombres de hablantes.
- Ctrl+C a mitad: `error`, sin procesos huérfanos. Tras cada ejecución: VRAM ~13 MiB, `ollama ps` vacío, `data/tmp/` vacío.
- **Calidad del resumen (incumple a veces el SPEC):** audio sintético de 31 s con un aviso de examen, 3 pasadas
  sobre 2 grabaciones. `qwen3.5:4b`: el aviso quedó en "Avisos del profesor" en 2 de 6 (en las otras solo aparece
  en el resumen o los puntos clave) y a veces entran allí cosas que no son avisos.
  `huihui_ai/qwen3.5-abliterated:9b`: 6 de 6. Muestra pequeña; repetir con clase real. Elegido el 9B (D18).
- `HF_TOKEN` inválido: con los modelos ya en caché la transcripción funciona igualmente (el token solo importa al descargar).
- Pendiente: ~10 min de clase real con varias voces (tiempo y VRAM máxima); catalán real (ver "Idiomas").
- Para la Fase 2: al apagar el servidor hay que terminar el proceso hijo (un SIGTERM al padre aún lo dejaría vivo).

- **Fase 1 cerrada por Oleg el 2026-12-02** (incluye idiomas, D16-D19).

### Idiomas: verificado (2026-12-02)

- Modelos de alineado descargados con OK de Oleg: catalán 1,26 GB, inglés 378 MB.
- Extremo a extremo con voz sintética (espeak-ng, 30 s, 2 voces) en catalán e inglés: 2 hablantes bien separados,
  resumen en español. VRAM máxima 3,7 GB (la separación de voces; el alineado catalán llega a 2,8 GB).
- Inglés: transcripción correcta. Catalán: **mala** con la voz robótica (el aula "204" salió ilegible y el resumen
  llegó a escribir "Aula 4"). Con voz sintética no se puede juzgar: hay que probar catalán real.
- El 9B copiaba al resumen el ejemplo "esto entra" del prompt como si lo hubiera dicho el profesor; quitado.
  Después, aviso de examen en su sección en 6 de 6, aunque aún añade a veces algún matiz que no se dijo.
- Una grabación procesada con el idioma equivocado no se arregla con `--id N` (D3). Una clase que mezcle
  castellano y catalán se transcribe forzando un solo idioma.

### Fase 2: decisiones aprobadas por Oleg (2026-12-02)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D20 | 2026-12-02 | `referencias_visuales/` es solo guía de estilo. Botón principal verde claro `#A5BF7F` (medido en las imágenes) con texto oscuro (cambia SPEC §7). Las páginas siguen su estilo: titulares casi negros, tarjetas con icono, paso a paso al procesar y, en el PC, barra lateral y dos columnas | decisión de Oleg; la búsqueda, la forma de onda, el % y la velocidad no se añaden |
| D21 | 2026-12-02 | Puerto **8001** (cambia SPEC §9) | el 8000 lo usa otro proyecto de Oleg |
| D22 | 2026-12-02 | Idioma por grabación (`grabaciones.idioma`). `asignaturas.idioma` es el de por defecto: se fija al crear la asignatura y cambiarlo al subir (web o `--idioma`) vale solo para ese audio. Sustituye lo de "van por asignatura" de D16 | requisito de Oleg |

### Fase 2: decisiones técnicas tomadas al construir (2026-12-02, aprobadas por Oleg el 2026-12-03)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D23 | 2026-12-02 | El proceso de transcripción usa `PR_SET_PDEATHSIG` y sesión propia (ffmpeg también sesión propia) en vez de `terminate()` en el lifespan | cubre SIGTERM, Ctrl+C y `kill -9` sin banderas de apagado, y la grabación queda a medias para retomarse |
| D24 | 2026-12-02 | Un solo servidor a la vez (`flock` sobre `data/servidor.lock`); al arrancar se vacía `data/tmp/` | un segundo servidor reiniciaba la grabación en curso del primero |
| D25 | 2026-12-02 | `/login` limita el cuerpo a 10 KB y deja probar como mucho una contraseña errónea por segundo en total | es la única parte pública; con solo `sleep(1)` se podían probar muchas en paralelo |
| D26 | 2026-12-02 | Tonos `ocre`, `terracota`, `turquesa` y `gris` algo más oscuros en claro (§9.1) | contraste de texto ≥ 4,5:1 sobre los tres fondos |

### Fase 2: verificado en la máquina (2026-12-02)

- Instalados `fastapi` 0.165.0 y `uvicorn` 0.55.0 (10 paquetes, 3,1 MB); torch y whisperx no cambiaron.
- Servidor temporal con GPU y voz sintética de 2 minutos: SIGTERM, Ctrl+C y `kill -9` durante la transcripción →
  0 procesos de transcripción vivos, VRAM de vuelta a 13 MiB, y al arrancar se retoma hasta `listo`.
  Ctrl+C y SIGTERM/`kill -9` a la CLI tampoco dejan huérfanos.
- 501 MB: con `Content-Length` se rechaza sin leer nada; troceado se corta al pasar el límite. Memoria del
  servidor: máximo 59 MB, sin temporales sobrantes. Un `.txt` renombrado a `.m4a` se rechaza.
- Migración 002 probada sobre una copia de la base de datos real (3 grabaciones, todas conservadas).
- Página en el navegador integrado a 375 px, claro y oscuro: subida, mensaje de posición, lista y error.
- Firewall: zona `FedoraWorkstation` activa en `wlp3s0`, con 1025-65535 TCP/UDP abiertos. **No se ha tocado.**
  La web va por HTTP sin cifrar: en redes compartidas se podría capturar la contraseña.
- Estilo según las referencias: comprobado a 375 px (claro y oscuro) y 1280 px con datos de muestra, sin
  desbordamiento horizontal ni errores de consola. La tarjeta muestra además la duración.
- Firewall: Oleg elige **no tocarlo** (opción A: arrancar el servidor solo en casa). Revisarlo en la Fase 5.
- Prueba desde el móvil por Wi-Fi (Oleg, 2026-12-02): subida de un `.m4a` de 40 s, la carga y el progreso se
  vieron bien según Oleg, y la nota quedó creada unos 45 s después.
- Calidad en esa prueba (dos voces, charla corta con solape a propósito; analizado sobre una copia):
  - La señal no parece la causa: margen voz/ruido ~30 dB, sin saturación.
  - Texto: se entiende, con fallos confirmados por Oleg: "Yo soy Oleg" salió "Yole" y "bueno, [compañero], di algo" salió
    "[compañero] Diego".
    - Con `initial_prompt="Oleg."` el nombre sale bien. Con `"Oleg, [compañero]."` también, pero cambia "una cosa" por "cosas".
    - "di algo" no se recuperó en ninguna variante probada (por lotes, en orden con beam 5, recortando la frase).
    - Con OK de Oleg se puso `vocabulario='Oleg.'` en las tres asignaturas existentes (las nuevas nacen sin pista).
      Aún no hay pantalla para editarlo (Fase 4). **Pendiente:** comprobarlo con una subida nueva por la web.
  - Voces: limitar a 2 da los mismos turnos que 1-3. Fallos probables en frases de menos de 1 s y en los 4,6 s de
    solape (la transcripción es una sola línea de texto).
  - Posible mejora (Fase 3/4): en el solape, la voz por palabra no coincide a veces con la de la frase, y
    `transcribe.py` solo guarda la de la frase. Partir la frase donde cambia la voz podría ayudar; con este audio no
    se puede saber cuál de las dos etiquetas es la correcta.
  - Resumen: inventa contenido (plataforma, avisos, dudas). Recibió 40 s sin materia, con una voz marcada
    `PROFESOR` (la que más habla) y la otra `[PREGUNTA DE ALUMNO]`, dentro de un prompt que da por hecho una clase.

### Fase 3: decisiones (2026-12-03)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D27 | 2026-12-03 | `markdown-it-py` en vez de `markdown` (cambia D7; **aprobado por Oleg**) | ya estaba instalado (lo trae `rich`): solo se declara en `pyproject.toml`; con `html: False` escapa el HTML y no crea enlaces `javascript:` |
| D28 | 2026-12-03 | Hablantes y segmentos solo se editan en `listo` o `error` (409 si está en cola o procesándose) | el hilo de la cola escribe esos datos y la nota |
| D29 | 2026-12-03 | Tras entrar se va a `/panel`; unir voces pide confirmación | `/` es el panel; unir no se puede deshacer |
| D30 | 2026-12-03 | La transcripción sigue al audio **por frases**: resalta la actual, abre sola su intervención plegada y desplaza la pantalla solo si se estaba viendo la anterior (pedido por Oleg) | por palabras no se puede: solo se guardan las frases |
| D31 | 2026-12-03 | Botón "Desplegar todo / Plegar todo" en la transcripción (pedido por Oleg) | en una reunión sin profesor casi todo saldría plegado; el plegado por defecto del SPEC §5 no cambia |
| D32 | 2026-12-03 | Lápiz para corregir el texto de cada frase (pedido por Oleg; no estaba en el SPEC). Sustituye al original, sin copia; rehace el `.md`, no el resumen. Máximo 1500 caracteres | Whisper se equivoca en nombres y frases cortas |
| D33 | 2026-12-03 | Los segundos van en gris y pequeños, sin subrayado; la frase que suena se marca con el color de su hablante; "Editar hablantes" es un botón con icono (pedido por Oleg) | lo importante es el texto, y el color dice quién habla |
| D34 | 2026-12-03 | "Editar hablantes" pasa de la barra de la transcripción al editor del lápiz (abajo a la derecha; Guardar y Cancelar a la izquierda); en modo edición la barra conserva "Terminar de editar". Si hay texto sin guardar, pide confirmación (pedido por Oleg) | todo lo de una frase en el mismo sitio |
| D35 | 2026-12-03 | Cada voz admite un color elegido entre 9, en un desplegable (se añaden añil y frambuesa), **también el profesor** (cambia SPEC §5, pedido por Oleg). Columna `hablantes.color_elegido`, NULL = automático (migración 003) | distinguir mejor quién habla; sin elegir nada todo sigue como antes |
| D36 | 2026-12-03 | El botón del lápiz pasa a "Cambiar hablante" y solo afecta a esa frase; desaparece el modo de edición de toda la transcripción (sustituye a esa parte de D34). El color se elige en un menú pequeño al pulsar el puntito de la voz, sin nombres a la vista, y se guarda al pulsarlo (sustituye al desplegable de D35). Pedido por Oleg | más directo y discreto |
| D37 | 2026-12-03 | Reproductor con mandos propios (play/pausa, posición, velocidad) en lugar de los del navegador. Se mantiene el elemento `<audio>`; sin JavaScript se ven los nativos. Sin control de volumen ni descarga del audio. Pedido por Oleg | el nativo no admite el estilo de la web |
| D38 | 2026-12-03 | "Cambiar hablante" despliega un menú propio con las voces (punto de color y ✓ en la actual) en lugar de un `<select>`; pulsar una voz guarda al momento. Pedido por Oleg | con el desplegable nativo, elegir no guardaba hasta pulsar "Guardar" y parecía que fallaba |
| D39 | 2026-12-03 | En Hablantes, un solo "Guardar cambios" (aparece junto al reproductor al tocar algo) para todas las voces; sustituye a `POST /hablante/{id}`. El rol pasa a tres botones y "Unir con" a un menú de voces como el de "Cambiar hablante". Pedido por Oleg | editar varias voces sin guardar una a una; los `<select>` nativos no seguían el estilo |

### Fase 3: verificado en la máquina (2026-12-03)

- `test_logica.py` y `test_web.py` pasan. `/audio/{id}` responde 206 con `Content-Range` correcto, 200 sin `Range`
  y 416 fuera de rango.
- Navegador integrado de la app (motor Chromium 156; no hay Chromium instalado), sobre una copia de `data/` en el
  puerto 8011: `.m4a` real del iPhone reproduce, `audio.seekable` llega al final, los saltos van al segundo pedido y
  la muestra recorre los 3 fragmentos y para. Renombrar, cambiar el hablante de una frase y unir funcionan.
  Sin desbordamiento horizontal a 375 px.
- Error encontrado y corregido: al acabar la muestra, un `timeupdate` rezagado lanzaba un `TypeError`.
- GStreamer (el motor de audio de GNOME Web) contra el mismo servidor: dos `.m4a` se reproducen y saltan adelante y
  atrás, con respuestas 206.
- GNOME Web: Oleg confirma que el `.m4a` se reproduce bien. No hace falta la copia `.web.mp3`.
- D36, en el navegador integrado: "Cambiar hablante" muestra el desplegable solo de esa frase y el menú del puntito
  guarda el color al pulsarlo; ambos caben a 375 px. Contraste de los dos tonos nuevos de D35 ≥ 5:1 sobre los tres
  fondos. Migración 003 aplicada sobre la copia de prueba; se aplicará a `data/app.db` la próxima vez que arranque
  el servidor. **No** probado en GNOME Web.
- D32 y D33, en el navegador integrado (claro, oscuro y 375 px): abrir el lápiz enfoca el texto, Cancelar lo
  deja como estaba y Guardar vuelve a la frase con el audio colocado en su segundo. **No** probados en GNOME Web.
- D30 y D31, en el navegador integrado: la frase resaltada va con el audio y queda a la vista; si se sube a leer
  arriba no se arrastra la pantalla; el botón abre y cierra todo. **No** probados aún en GNOME Web.
- `data/` sin cambios durante las pruebas (sumas MD5 iguales antes y después).
- Fuera de la fase (van en la Fase 4): reintentar, regenerar, borrar, ajustes de asignatura, editar título y
  descargar el `.md`.
- Posible mejora, sin hacer: partir una frase donde cambia la voz (ver las notas de la Fase 2).

### Fase 4: decisiones (2026-12-04, pedidas o aprobadas por Oleg)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D40 | 2026-12-04 | Grupos de asignaturas (tabla `grupos`, un solo nivel). Filtro `/panel?grupo=`, barra lateral y `<optgroup>` al subir | pedido por Oleg ("una UO llamada ASIR") |
| D41 | 2026-12-04 | Las asignaturas solo eligen entre 6 verdes (`bambu`, `musgo`, `pino`, `salvia`, `jade`, `oliva`); las voces conservan sus 9 colores. La migración 004 pasa las existentes a verde | pedido por Oleg: a juego con la web. Contraste ≥ 4,1:1 en claro y ≥ 6:1 en oscuro sobre los tres fondos |
| D42 | 2026-12-04 | Tema Auto/Claro/Oscuro en la barra lateral (solo en el PC), guardado en una cookie por navegador; el servidor pone `data-tema` en `<html>`. La paleta oscura va dos veces en el CSS | la web ya seguía al sistema; Oleg quería poder fijarlo. Sin JavaScript ni parpadeo |
| D43 | 2026-12-04 | Copia de cada clase en el vault (`VAULT_DIR`), en la carpeta elegida en los ajustes de su asignatura. Sin carpeta, no se exporta | pedido por Oleg |
| D44 | 2026-12-04 | Una nota del vault solo se reescribe si sigue como la dejó Bamboo (huella sha256); si Oleg la edita, mueve o borra, no se toca y la web lo avisa. Nunca se renombra ni se mueve, ni se borra al borrar la grabación | normas del vault y enlaces estables (Obsidian solo arregla enlaces de renombrados hechos en él) |
| D45 | 2026-12-04 | Enlaces: notas del grupo + de la asignatura (validadas al guardar los ajustes) + la clase anterior. Solo a notas que existen al escribir; `[[ruta\|nombre]]` si el nombre se repite. Los `[[` del resumen o la transcripción se escapan | "MUCHO OJO con que se enlace todo correctamente" |
| D46 | 2026-12-04 | Las carpetas solo se crean desde los ajustes (nunca al exportar). Prohibidas `00-Core`, `06-Journal` y las ocultas | normas del vault: nada de subcarpetas automáticas |
| D47 | 2026-12-04 | Plantilla `bamboo/plantilla_clase.md`; si existe `00-Core/Templates/Clase Template.md` en el vault, manda esa | que las notas sigan las plantillas de Oleg y pueda cambiarlas desde Obsidian |

### Fase 4: cambios pedidos por Oleg tras probarla (2026-12-04)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D48 | 2026-12-04 | 10 verdes (se añaden `lima`, `menta`, `eucalipto`, `esmeralda`; sustituye a los 6 de D41). Una asignatura nueva coge el menos usado. El color se elige en un menú de puntitos sin nombres, como el de las voces | más colores y sin repetir; con más verdes, algunos ya no se distinguen (ΔE mínima 11) |
| D49 | 2026-12-04 | Ajustes en dos tarjetas (Asignatura y Obsidian) y menús propios con radios y casillas en lugar de `<select>` (`_controles.html`, `ajustes.js`) | los desplegables del sistema no seguían el estilo de la web |
| D50 | 2026-12-04 | Las clases solo se guardan en `04-Knowledge`, hasta 3 niveles, sin `AI conversations` (cambia D46). El menú muestra "ASIR › Redes" | no tenía sentido ofrecer Inbox, Archive, Attachments... |
| D51 | 2026-12-04 | "Enlazar con" es un selector con buscador de las notas del vault (las índice primero: mismo nombre que su carpeta, `type: index` o etiqueta `indice`). Sin `00-Core`, diario ni chats | antes había que escribirlas a mano y no se veía qué existía |
| D52 | 2026-12-04 | `_leer_form` conserva los campos vacíos y junta por líneas los repetidos | sin esto, "No guardar en Obsidian" y quitar todos los enlaces no se guardaban |

| D53 | 2026-12-04 | Tema solo claro u oscuro, con sol y luna (sin "Auto"). Sin elegir, se sigue al sistema y se marca el icono que toca | pedido por Oleg |
| D54 | 2026-12-04 | Navegación: Asignaturas, Clases, Buscar y Subir audio (en el móvil, icono con texto pequeño). Las asignaturas salen de la barra lateral a `/asignaturas` (tarjetas por grupo con engranaje); en la vista de una asignatura o grupo, un engranaje lleva a sus ajustes | pedido por Oleg |
| D55 | 2026-12-04 | Los filtros pasan del panel a `/buscar`, que además busca texto en título, resumen y transcripción (`LIKE`, con `%` y `_` escapados). Calendario propio (`menus.js`) en Buscar y en Subir; sin JavaScript queda el nativo | pedido por Oleg: mismo estilo que el resto |

| D56 | 2026-12-04 | Crear asignatura sin subir audio y borrarla desde Asignaturas. Borrar una asignatura borra sus clases (audio, transcripción y nota de `data/`), con confirmación y 409 si alguna se procesa; las notas del vault se quedan | pedido por Oleg |
| D57 | 2026-12-04 | El tema cambia sin recargar (`menus.js` pone `data-tema` y guarda la cookie con `fetch`), con una transición de 0,4 s en los colores; sin JavaScript sigue funcionando con recarga | pedido por Oleg: que no sea brusco |
| D58 | 2026-12-04 | Pie de la barra lateral: sol/luna, y los iconos de Ajustes generales (`/ajustes`, vacía de momento) y Salir. Se quita "Procesamiento local" | pedido por Oleg |

| D59 | 2026-12-04 | Borrar asignatura pasa a sus ajustes (sale de las tarjetas de Asignaturas) | pedido por Oleg |
| D60 | 2026-12-04 | Página `/inicio` (a donde llevan `/` y el login): saludo, decoración de bambú con hojas que se mecen, cifras, últimas clases y asignaturas | pedido por Oleg: la web se veía vacía |
| D61 | 2026-12-04 | Animación de entrada en Inicio, una vez por sesión del navegador: crecen las tres cañas del logo y se escribe "Bamboo Notes"; un clic la salta y se respeta "reducir movimiento" | pedido por Oleg |
| D62 | 2026-12-04 | Barra lateral del PC plegada por defecto (solo iconos) con botón para desplegarla; se recuerda en el navegador (`localStorage`) | pedido por Oleg |
| D63 | 2026-12-04 | Subir audio en el PC: archivo a la izquierda y datos de la clase en una tarjeta a la derecha (dos columnas de campos); últimas subidas debajo | en el PC parecía la versión del móvil |

| D64 | 2026-12-04 | Inicio: título "Bamboo Notes", firma discreta "by leg4sov" con enlace a su GitHub; hojas quietas. La animación de entrada sale al abrir la web (sin `referrer` de la propia web, tras el login o al recargar), ya no una vez por sesión | pedido por Oleg |
| D65 | 2026-12-04 | Con la barra plegada no se ve el sol/luna; el botón de plegar es una flecha simple. Subir audio usa los menús propios (también con títulos de grupo) | pedido por Oleg |
| D66 | 2026-12-04 | `menus.js` va dentro de una función (sus nombres chocaban con los de `subir.js` y lo rompían) y el CSS/JS se piden con `?v=<versión>` | evitar que el navegador use archivos viejos de la caché tras actualizar |

| D67 | 2026-12-04 | Barra plegada: abajo solo Salir, sin línea; el botón de plegar es un asa redonda sobre el borde de la barra, a la altura del logo | pedido por Oleg |
| D68 | 2026-12-04 | Calendario de actividad en Inicio, como el de GitHub: 12 meses en columnas de semanas, 5 niveles de verde según las clases de cada día (por la fecha de la clase), flechas que mueven 1 mes (`/inicio?mes=AAAA-MM`). Se calcula en el servidor, sin JavaScript | pedido por Oleg |
| D69 | 2026-12-04 | Ilustraciones estáticas (SVG con los colores de la web) en los huecos de Buscar (cuaderno, lupa y hoja) y Asignaturas (estantería con libros y un brote de bambú) | pedido por Oleg: zonas vacías |

| D70 | 2026-12-04 | Actividad: vista Mes por defecto (calendario normal con el número de cada día) y vista Año (como GitHub); flechas de mes en mes o de año en año. No se puede ir antes del mes de la primera clase ni pasar del actual (sustituye a la ventana de 12 meses de D68) | pedido por Oleg: el programa empezó en diciembre de 2026 |
| D71 | 2026-12-04 | Las ilustraciones de D69 se cambian por bambú generado (`web.bambu`, `_bambu.html`): en Buscar a los dos lados (fijo, solo en pantallas anchas) y un bosque abajo que baja con los resultados; en Asignaturas, abajo a la derecha | pedido por Oleg |

| D72 | 2026-12-04 | Actividad solo con la vista Año (como GitHub), flechas de año en año, sin pasar del año de la primera clase ni del actual (`/inicio?ano=AAAA`); se quita la vista Mes (sustituye a D70). Se quita también el bambú de Buscar y Asignaturas (D71) | pedido por Oleg |

### Fase 4: verificado (2026-12-04)

- `test_logica.py` (incluye `test_vault` sobre un vault de usar y tirar) y `test_web.py` pasan. Las pruebas nunca
  apuntan al vault real (`VAULT_DIR = None` en `datos_temporales`).
- Migración 004 sobre una copia de `data/app.db`: 5 grabaciones conservadas, colores pasados a verde,
  `foreign_key_check` vacío e `integrity_check` ok. `data/` sin cambios (MD5 igual).
- Navegador integrado, sobre una copia de `data/` y un vault falso: grupo nuevo y carpeta nueva desde los ajustes,
  "Guardar en el vault" crea la nota con `[[ASIR]]` y `[[Networking]]`, tema claro y oscuro forzados, 375 px sin
  desbordamiento.
- Errores encontrados y corregidos: la barra lateral fallaba con varias asignaturas sin grupo (no lo cubría el test,
  ya sí); la clase CSS `pendiente` chocaba con la de la Fase 3.
- **No** probado: GNOME Web y el iPhone, y el vault real (pendiente del OK de Oleg).


---

## Fase 4.1 — Calidad de la transcripción y repaso (plan del 2026-12-05)

### Análisis de la clase real (grabación 6, "Python - bucles", 45,6 min, 23 MB, AAC 64 kbps)

Medido sin GPU sobre una copia (numpy + la base de datos en solo lectura):

- **Procesado:** unos 3 min de subida a nota (deducido de las fechas de los archivos, no cronometrado).
- **Señal:** sin saturar (pico −0,7 dBFS). Suelo de ruido −41,5 dBFS y voz −22 dBFS: margen de ~19,5 dB
  (la prueba en casa tenía ~30 dB). El ruido tiene el 22 % de su energía por debajo de 100 Hz (golpes en la
  mesa, ventilación) y el resto en la banda de la voz (murmullo de clase). La voz casi no tiene agudos
  (6,6 % por encima de 1 kHz): señal de micro lejos del profesor. Ningún zumbido eléctrico importante.
- **Transcripción:** 369 frases, 21,2 min con texto. Los 24,2 min sin texto son en su mayoría silencio de
  verdad (17,5 min); solo hay ~6 s de sonido fuerte seguido sin transcribir. **Whisper no pierde voz.**
- **Lo que falla:**
  1. **Alucinaciones sobre el ruido**: "Gracias." ×10, "Gracias por ver el video.", "y y y y y", "... ...".
     Casi todas caen en la voz `DESCONOCIDO` (frases donde pyannote no oyó a nadie): es el "hablante ruido".
     Un filtro por reglas quitaría 15 frases seguras y dejaría 13 marcadas para revisar.
  2. **Términos de programación mal entendidos** (hipótesis, sin escuchar el audio): "Guaynum se distinto
     de uno" (¿"while num sea distinto de uno"?), "Compensión entera de input" (¿"conversión a entero"?).
     La asignatura Implantación Web no tiene vocabulario.
  3. 81 frases de menos de 0,8 s y 18 "demasiado rápidas" (>5 palabras/s): zonas a revisar.
- **Huecos:** entre frases hay 77 pausas de ≥ 2 s que suman 22,5 min: saltarlas reduce el repaso a la mitad.

### Limpiar el ruido con IA antes de transcribir: no por defecto

Estudios recientes con Whisper sin reentrenar ven que el audio "limpiado" **sube** los errores (los
artefactos del limpiador confunden al modelo, más cuanto más grande es). Ver arXiv 2603.04710 y
2512.17562. Además aquí Whisper no pierde voz: el problema son alucinaciones y vocabulario. Por eso:
limpieza solo como **experimento medido** en la Fase 4.2, y como mucho para una copia "para escuchar".

### Prioridad (Oleg, 2026-12-05): automático antes que perfecto

Hasta 6 h de clase al día: no puede haber revisión a mano. Lo importante es el **resumen y el `.md`**
(se usarán más adelante para generar PDF u otros formatos); la transcripción se consulta pocas veces.
La GPU se puede usar (en casa).

### Tareas de la Fase 4.1 (sin dependencias nuevas)

1. **Filtro automático de alucinaciones** (función pura en `speakers.py`, tests con los textos reales):
   - Se quitan solas: texto vacío o solo puntuación ("... ..."); conectores repetidos ("y y y", "eh eh");
     frases típicas de Whisper ("gracias", "gracias por ver el video", "subtítulos realizados por la
     comunidad de amara.org", "suscríbete") cuando la voz es `DESCONOCIDO`.
   - El resto de frases de `DESCONOCIDO` (pyannote no oyó a nadie) se marcan `segmentos.dudosa`
     (migración 005): **no van al resumen ni al `.md`**, y en la transcripción salen plegadas como
     "Posible ruido". Nadie tiene que revisarlas. "No, no, no." de una voz real no se toca.
   - En `pipeline.run` antes de guardar. Para lo ya procesado: botón "Quitar ruido" (`POST
     /grabacion/{id}/limpiar`), que aplica lo mismo y rehace resumen y nota.
2. **Eliminar una frase** (pedido): papelera en el editor del lápiz, con `confirm()`.
   `POST /segmento/{id}/borrar` (solo `listo`/`error`, 409 si no). Si su voz se queda sin frases, se borra.
   Rehace el `.md` (y el vault, reglas de D44).
3. **Eliminar una voz entera** con sus frases (`POST /hablante/{id}/borrar`, `confirm()` con el número).
4. **Saltar silencios** (pedido), **activado por defecto**: interruptor en el reproductor (recordado en
   `localStorage`). Si entre una frase y la siguiente hay ≥ 1,5 s, salta a 0,2 s antes de la siguiente (las
   frases plegadas como "Posible ruido" también se saltan). Añadir `data-fin` a las frases.
5. **Resumen**: el prompt recibe solo frases no dudosas y una línea con el vocabulario de la asignatura
   ("términos que pueden salir mal escritos: …") para que corrija "Guaynum" → "while num" al resumir.
6. Todo con el estilo actual; tests en `test_logica.py`/`test_web.py`.

### Fase 4.2 — Pruebas con GPU (descargas con OK de Oleg)

Medir en tramos de esta clase, de forma automática: alucinaciones, términos técnicos reconocidos (while,
for, input, range…) y, si Oleg corrige un tramo de ~3 min (opcional, una vez), la tasa de error (WER):
- `large-v3-turbo` (actual) vs `large-v3` (cabe en 8 GB; algo más lento).
- `BSC-LT/whisper-large-v3-LoS` (large-v3 ajustado con ~8.100 h de castellano, catalán, gallego y euskera;
  hay que convertirlo a CTranslate2). Sobre todo por el catalán.
- Con y sin vocabulario; vocabulario automático sacado de las notas del vault de la asignatura (idea).
- Filtro de graves a 80 Hz (ffmpeg) y DeepFilterNet3 (MIT/Apache; instalarlo en un entorno aparte).
Se queda lo que gane con datos.

### Sin código, desde ya

- Rellenar el vocabulario de Implantación Web: `Python, while, for, input, int, print, range, factorial,
  bucle, iterar` (y los nombres de los compañeros).
- Grabar con el móvil cerca del profesor y no apoyado en la mesa donde se teclea.
- iPhone, Notas de voz: calidad de audio "Sin pérdida" (ahora se graba comprimido a 64 kbps).

### Fase 4.1: decisiones (2026-12-05)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D73 | 2026-12-05 | Reglas del filtro (`speakers.clasificar_ruido`, texto en minúsculas, sin acentos ni signos). Se quita **de cualquier voz**: sin palabras; "Gracias por ver el vídeo"; una o dos palabras repetidas si todas son conectores (`y e o eh em mm mmm`). **Solo en `DESCONOCIDO`**: cualquier otra repetición y las frases típicas de Whisper ("Gracias.", subtítulos de Amara, "Suscríbete"), siempre la frase entera. El resto de `DESCONOCIDO` queda `dudosa` | amplía "conectores repetidos" para cubrir "y ahora y ahora". "Gracias por ver el vídeo" nunca es clase: sale igual en los 5 modelos y configuraciones probados con GPU sobre 19 min de la grabación 6 (dato de la sesión de la Fase 4.2). De una voz real, "No, no, no." o "Gracias." se quedan |
| D74 | 2026-12-05 | Una frase dudosa deja de serlo si se corrige su texto, se cambia su hablante o se une su voz con otra. "Guardar" sin cambios no hace nada | lo que Oleg toca a mano no debe quedar fuera del resumen. Límite conocido: si la frase corregida sigue en `DESCONOCIDO`, "Quitar ruido" reaparece y la volvería a plegar (haría falta marcarla como revisada) |
| D75 | 2026-12-05 | Borrar frase, borrar voz y "Quitar ruido" se rechazan (400) si la grabación se quedaría sin frases; no cambia nada | sin frases, `pipeline.run` la daría por no transcrita y volvería a usar la GPU |
| D76 | 2026-12-05 | "Quitar ruido" solo desde `listo`, solo sale si cambiaría algo y la confirmación dice cuántas frases se quitan y cuántas se pliegan. El cambio de datos y el de estado van en una transacción | lo quitado no se recupera |
| D77 | 2026-12-05 | Las dudosas no van al resumen, al `.md` ni al vault, ni cuentan para "¿Es también el profesor?". Siguen en la transcripción, en la búsqueda y en el tiempo hablado de su voz | |
| D78 | 2026-12-05 | "Saltar silencios": los huecos se calculan con las frases que no son ruido (incluye el silencio inicial); una frase pulsada se oye entera aunque sea ruido; no actúa en "▶ Muestra"; el ruido plegado no se abre solo. En el móvil el botón es solo icono y se oculta la duración total del reproductor | que la barra siga siendo usable a 375 px |
| D79 | 2026-12-05 | El vocabulario entra en `prompts/resumen.txt` (`{{vocabulario}}`; vacío = "ninguno indicado"). `unir.txt` no lo lleva | une resúmenes que ya vienen corregidos |
| D80 | 2026-12-05 | Al eliminar una frase se vuelve a la de al lado. La confirmación va en el botón (`data-confirmar`), porque comparte formulario con "Guardar" | no perder el sitio en una clase de 45 min |

### Fase 4.1: verificado (2026-12-05)

- `test_logica.py` (filtro con los textos reales; pipeline completo con transcripción y Ollama simulados) y
  `test_web.py` pasan.
- Migración 005 sobre una copia de `data/app.db`: mismas filas, `integrity_check` ok, `foreign_key_check` vacío.
  `data/app.db` sin cambios (MD5 igual).
- Grabación 6 (copia), "Quitar ruido": 369 → 354 frases (**15 quitadas**) y **10** plegadas como "Posible ruido"
  (el análisis estimaba 13). Las líneas que recibiría el modelo no las incluyen; la `.md` tampoco. Quedan 2
  "Gracias." en la voz de un compañero (quizá ruido): de una voz real no se quitan.
- Navegador integrado, sobre la copia: saltar silencios (de 01:07 a 03:26; 81 huecos, unos 23 min de 45), pulsar
  una frase de ruido la reproduce, apagado se recuerda al recargar, eliminar frase (también cancelando), borrar
  voz, 375 px sin desbordamiento.
- **No** probado: resumen real con Ollama (ni si el vocabulario corrige "Guaynum"), una transcripción nueva con GPU,
  el iPhone ni el vault real.

### Fase 4.2: resultados (2026-12-05, GPU de Oleg, 19 min de la grabación 6 en 3 tramos)

| Configuración | Transcribir 19 min | Términos técnicos | Frases inventadas |
|---|---|---|---|
| `large-v3-turbo` (antes) | 11,7 s | 24 | 5 |
| turbo + vocabulario | 11,4 s | 24 | 6 |
| `large-v3` | 16,5 s | 25 | 8 |
| **`large-v3` + vocabulario** | **16,8 s** | **38** | 9 |
| `large-v3` + vocabulario + filtro de graves 80 Hz | 16,8 s | 38 | 9 |

- `large-v3` con vocabulario acierta lo que turbo destrozaba: "¿Cómo haríamos esto con un for? Vamos a sustituir
  el while por un for" (turbo: "...por lo mejor? Por favor. Vamos a suscribir el guayo"), "Conversión entera de
  input, int", "while num mayor que 1". El filtro de graves no aporta. Las frases inventadas son las mismas en
  todas: las quita el filtro de la Fase 4.1.
- **D81 (aprobado por Oleg):** `WHISPER_MODEL=large-v3` en `.env` y `.env.example` (3,09 GB descargados).
- Sin probar: `BSC-LT/whisper-large-v3-LoS-punctuated` (catalán; 6,18 GB, falta audio real en catalán) y
  DeepFilterNet3 (no ataca el problema real: Whisper no pierde voz).

### Fase 4.1, ampliación: voces por palabra, bucles y aviso (2026-12-05)

Pedido por Oleg: "siguen habiendo frases que no tienen sentido como lo de ¿y el verde? que se repite muchas veces
... en la parte de hablantes añade una opción de quitar ese aviso ... el programa se lía en el momento que se cambia
de hablante y asigna una frase a quien no es". Medido por la sesión de la Fase 4.2 (large-v3, clase 6 entera): el
13 % de las frases tenían palabras de 2 o más voces y el 5,8 % de las palabras acababan en la voz equivocada.

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D82 | 2026-12-05 | **Voz por palabra** (`speakers.partir_por_voz`): cada frase de whisperx se parte donde cambia la voz de sus palabras. Palabra sin voz: la de la anterior; ninguna con voz: `DESCONOCIDO`; sin lista de palabras (idioma sin alineado): la frase entera. Un tramo de 1 palabra y menos de 0,6 s se pega al vecino. El corte se mueve a la puntuación más cercana (≤ 3 palabras) sin alcanzar el corte vecino | whisperx pone una sola voz por frase; los tiempos de las palabras no son exactos |
| D83 | 2026-12-05 | La diarización usa `exclusive_speaker_diarization` (sin solapes), llamando al modelo directamente (`transcribe.tabla_voces`) | es la salida que pyannote 4 recomienda para casar con texto; ganancia pequeña (5,8 → 5,5 %) |
| D84 | 2026-12-05 | **Bucles** (`speakers.quitar_bucles`, antes del filtro de ruido): 3 o más frases **seguidas** iguales, de ≤ 6 palabras y con menos de 15 s de pausa, quedan en la primera (con el `fin` de la última), sea cual sea la voz. "Quitar ruido" lo aplica también | 2 seguidas pueden ser diálogo. En clases ya procesadas se arregla sin GPU |
| D85 | 2026-12-05 | "No es el profesor" en el aviso: `hablantes.aviso_descartado` (migración 006). No hay botón para recuperar el aviso | no había forma de quitarlo |
| D86 | 2026-12-05 | "Volver a transcribir" (`POST /grabacion/{id}/retranscribir`), desde `listo` o `error` si ya hay transcripción: borra frases y voces y encola, en una transacción; 400 sin tocar nada si falta el audio. El resumen viejo sigue hasta que sale el nuevo | aplicar las mejoras sin volver a subir; se pierde lo hecho a mano y la confirmación lo dice |

**Verificado:** `test_logica.py` (con los dos cortes reales en el formato de whisperx) y `test_web.py` pasan.
Sin GPU: `tabla_voces` contra el `assign_word_speakers` real, y el modelo de pyannote en CPU con voz sintética
(`espeak-ng`) devuelve la salida sin solapes con dos voces. Migración 006 sobre una copia de la base real (versión 5,
mismas filas, `integrity_check` ok). Grabación 6 (copia, 373 frases), "Quitar ruido": 365; fuera 3 "¿Y el verde?" y
5 "¿De una?". Quedan 2 "¿Y el verde?" porque entre ellos hay un "Ah, no.". (Superado por D87: queda uno.) En el navegador integrado: descartar un
aviso, "Volver a transcribir" (cancelando y aceptando; queda en cola) y 375 px sin desbordamiento.

**No probado:** `transcribe.py` entero con GPU sobre audio real, así que el efecto de D82 y D83 en la clase 6 se verá
al volver a transcribirla.

### Fase 4.1: bucles con frases en medio (2026-12-05)

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D87 | 2026-12-05 | Además de D84: la misma frase corta **4 o más veces**, cada una a menos de 15 s de la anterior **aunque haya otras en medio**, queda solo en la primera; las de en medio no se tocan y la primera no alarga su `fin` por esta regla | en la salida `large-v3` de la clase 6, un "Ah, no." partía 9 "¿Y el verde?" y quedaban 3. Con 4 se salva "son nueve", que se repite 3 veces de verdad. Límite: una muletilla real y corta ("Vale.", "Sí.") dicha 4 veces tan seguidas también se quedaría en una; en las grabaciones actuales no pasa |

**Verificado** (sin GPU, salida real de whisperx `large-v3` con diarización exclusiva, guardada por la sesión de la
Fase 4.2): `partir_por_voz` 403 → 446 frases; con todo el filtro, 420: fuera 9 "Gracias.", 8 "¿Y el verde?",
7 "¿De una?", 1 "Gracias por ver el vídeo" y 1 de solo signos; 14 dudosas. Una segunda pasada no quita nada.
Sobre la base real en solo lectura (grabación 6, 373 frases), "Quitar ruido" dejaría 364.

### Fase 4.1: "Otra muestra" (2026-12-05)

Pedido por Oleg: "en la parte de las muestras pon que puedas escuchar otra muestra porque hay veces que escuchas la
muestra y es ruido o no se entiende bien cuál es la voz".

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D88 | 2026-12-05 | Hasta 12 fragmentos por voz, en tandas de 3. "▶ Muestra" pone la tanda actual; "Otra muestra" pasa a la siguiente (tras la última, la primera) y la reproduce. El botón solo sale con más de 3 fragmentos | lo pedido, sin rutas nuevas ni cambios en la base |
| D89 | 2026-12-05 | Los fragmentos se ordenan por **palabras distintas** (a igualdad, por duración), ya no solo por duración; las frases dudosas solo salen si la voz no tiene otras | en la clase 6, entre los más largos había "bucle." (8,9 s), "¿Está en campo entonces, profe?" (15 s) y un "De una, de una..."; con la duración sonaba silencio o un bucle |

**Verificado:** `test_logica.py` y `test_web.py` pasan. En el navegador integrado, sobre una copia de `data/`: en la
clase 6 cada voz tiene 4 tandas, "Otra muestra" las recorre y vuelve a la primera, una tanda suena entera y para,
"⏸ Parar" funciona, a 375 px no hay desbordamiento y no hay errores de consola. No se ha escuchado el sonido: se ha
comprobado la posición del reproductor.

**Límite conocido:** en voces con pocas frases largas, las últimas tandas traen fragmentos demasiado cortos para
reconocer a nadie (en la clase 6, uno de 0,3 s de "Hablante 5").

## Fase 4.3 — Resumen con Google Gemini (2026-12-05)

Pedido por Oleg: "en ajustes tú pones tu clave API (con la opción de poner una en backup por si a la primera le pasa
algo)". Sus respuestas: solo el resumen; Google Gemini; si fallan las dos claves, "usar ollama en local, pero indicar
que no se pudo hacer con google y que haya un botón de reintentar"; privacidad, "Sí, para el resumen vale".

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D90 | 2026-12-05 | El resumen y el título pueden hacerse con Gemini. **Cambia el "todo local" del SPEC** (§2): opcional, apagado por defecto, y solo sale texto | lo pide Oleg |
| D91 | 2026-12-05 | Cadena clave principal → respaldo → Ollama (`bamboo/gemini.py`, sin dependencias). 429/500/502/503/504: 2 reintentos (10 s y 30 s) y siguiente clave. Otros errores, sin red o respuesta cortada o rara: siguiente clave. Modelo inexistente (404) o texto bloqueado: directo a Ollama | un resumen a medias no se guarda; con otra clave el 404 y el bloqueo se repetirían |
| D92 | 2026-12-05 | Una sola petición por clase, sin trocear, que devuelve JSON `{titulo, resumen}`; las reglas son las de `prompts/resumen.txt`. Las voces van como PROFESOR / [PREGUNTA DE ALUMNO], **sin nombres** | gastar una petición del cupo; que no salgan datos que no hacen falta |
| D93 | 2026-12-05 | Claves en `data/app.db` (tabla `ajustes`, migración 007; archivo 600). Solo se escriben desde el propio PC (dirección de bucle local; si no, 403). Nunca vuelven al navegador, van en la cabecera `x-goog-api-key` y se borran de cualquier mensaje de error | la web es HTTP; una clave en la dirección acabaría en errores y registros |
| D94 | 2026-12-05 | "Probar" (y guardar una clave) pide la lista de modelos, que se guarda para el menú; por defecto `gemini-flash-latest` y, si no está, el primer Flash que no sea Lite. Si la clave se probó mal, se guarda igual con el motivo | abrir Ajustes no sale a internet; el alias sigue valiendo cuando retiran un modelo |
| D95 | 2026-12-05 | `grabaciones.resumen_origen` y `resumen_aviso`. Si se pidió Google y se hizo en local, la clase avisa y ofrece "Reintentar con Google" (la ruta de "Regenerar resumen"). La nota del vault dice en `generated_by` el modelo real | lo pedido, sin rutas nuevas |
| D96 | 2026-12-05 | Documentación: para usuarios del EEE las condiciones aplican al nivel gratuito las reglas de datos de pago (sin entrenar con el texto). Queda anotada la duda de que exigen servicios de pago al ofrecer clientes de la API en el EEE y excluyen el uso "de consumo" | corrige la idea inicial de que en el plan gratis Google podía usar el texto; la decisión de activarlo es de Oleg |

**Verificado** (sin GPU y sin salir a internet, con `_llamar_gemini` sustituida): `test_logica.py` y `test_web.py`
pasan (cadena completa, reintentos, claves ausentes de páginas, errores y notas, 403 desde otra IP). Migración 007
sobre una copia de la base real (6 → 7, mismas filas, resúmenes iguales, `integrity_check` ok). En el navegador
integrado, sobre la copia: Ajustes, "Probar", elegir modelo y guardar, el aviso en la clase, "Reintentar con Google"
(queda en cola) y 375 px sin desbordamiento.

**Petición real (después, hecha por Oleg):** la base real muestra la grabación 6 resumida con
`gemini:gemini-3.8-flash` y sin aviso, así que la cabecera, `generateContent` y el esquema JSON funcionan.

### Fase 4.3, ampliación: Gemini corrige la transcripción (2026-12-05)

Pedido por Oleg: "todo ese texto tipo la hora en que se dijo, el nombre del hablante y la propia frase, todo eso se
tiene que pasar a Gemini. Gemini tiene que ver las palabras que no tienen sentido y las tiene que cambiar por las que
sí tienen sentido ... si ves tabla virtual, pues entiende que es aula virtual".

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D97 | 2026-12-05 | Sustituye a D92: la misma petición única corrige, titula y resume. Va **frase a frase** (`#id [mm:ss] ROL (nombre): texto`, sin las dudosas), con la asignatura y su vocabulario; **ahora con los nombres de las voces**. Reglas en `prompts/gemini.txt` y, para el resumen, las de `resumen.txt`. Vuelven solo las frases que cambian | lo pide Oleg; una petición por clase |
| D98 | 2026-12-05 | Filtro `speakers.correcciones_validas`: solo ids enviados (la primera si se repite), texto no vacío ni de más de 1500, y longitud entre la mitad y el doble de lo que oyó Whisper (± 4 caracteres). Si el resumen no vale, no se aplica ninguna. Correcciones y resumen, en una transacción | un modelo puede inventar; un cambio grande no es arreglar una palabra |
| D99 | 2026-12-05 | Migración 008: `segmentos.texto_whisper` (el original, se guarda la primera vez) y `corregida` (`gemini` / `mano`). Lo corregido a mano, o devuelto con **Volver al original**, Gemini no lo cambia. El lápiz ahora conserva el original | "Regenerar" no debe pisar a Oleg. Límite: lo corregido a mano **antes** de la 008 no está marcado |
| D100 | 2026-12-05 | Marca discreta (punto verde con el original al pasar el ratón), original y botón en el lápiz, y cuántas corrigió junto al resumen | transparencia sin obligar a revisar |
| D101 | 2026-12-05 | Si Google falla, nada se corrige, resume Ollama y el aviso dice "No se pudo corregir ni resumir con Google". Tiempo máximo: 10 min la corrección y el resumen, 30 s "Probar" | lo pedido |

**Verificado** (sin GPU ni Google): `test_logica.py` y `test_web.py` pasan. Migración 008 sobre una copia de la base
real (7 → 8, mismas filas y textos, `integrity_check` ok). Con Gemini simulado sobre la grabación 6 de la copia: 388
frases en una petición de unas 34.000 letras. En el navegador integrado: marcas, original en el lápiz, "Volver al
original" y 375 px sin desbordamiento.

**No probado:** la corrección con Gemini de verdad, es decir, cuánto acierta y cuánto tarda con una clase entera. Si
Google no contestara nunca, la cola esperaría unos 20 minutos (10 por clave) antes de pasar a Ollama.


### Fase 4.3, ampliación 2: Gemini remienda los cambios de voz (2026-12-06)

Pedido por Oleg: que, cuando una frase cae en la voz que no es en un cambio de turno, Gemini lo vea y lo cambie.
Elegida la opción de pedirlo **en la misma petición** (sin gastar otra del cupo).

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D102 | 2026-12-06 | La respuesta lleva dos listas más: `cambios_voz` (`{id, voz_de}`: la frase toma la voz de la de justo antes o después) y `mover` (`{id, palabras, a}`: las primeras N palabras van al final de la frase de antes; las últimas, al principio de la de después). Se leen sueltas: una lista mal formada se ignora y **no** tira un buen resumen. `prompts/gemini.txt`: solo casos claros, si dudas no hagas nada, una frase no combina texto y voz | misma petición; que un fallo de las voces no cueste el resumen |
| D103 | 2026-12-06 | Límites en funciones puras (`speakers.voces_validas`, `movimientos_validos`), con pruebas; lo demás se ignora. **Cambio de voz:** hasta 8 palabras y menos de 4 s, la vecina de justo al lado **en toda la grabación** (una frase dudosa de por medio las separa: Gemini no la vio) con hueco de 3 s como mucho y de otra voz; nunca se crean voces. **Movimiento:** 1 a 4 palabras, vecinas de otra voz, la de origen conserva alguna palabra, tope de 1500 letras. Nada toca frases dudosas, corregidas a mano o con voz decidida a mano. Una frase no entra en dos cambios ni cede su voz y cambia a la vez; si ya tiene corrección de texto, no se le cambia la voz ni se mueve | un modelo puede inventar; solo remiendos, nunca reorganizar la clase |
| D104 | 2026-12-06 | Migración 009: `segmentos.hablante_whisper` (la voz antes del primer cambio, sin clave foránea porque las voces se pueden unir o borrar), `voz_a_mano` (1 = decidido por ti) y `movida_con` (la otra frase del movimiento). Todo en la misma transacción que las correcciones y el resumen; un movimiento solo se aplica si valen sus dos frases | poder deshacer; que Regenerar no acumule |
| D105 | 2026-12-06 | **Los tiempos no se tocan** al mover palabras (no se guardan tiempos por palabra). **Se aparta de lo pedido** ("ajusta los tiempos razonablemente"): así deshacer es exacto y el audio de las palabras movidas sigue dentro del tramo de la frase original, que es lo que usan el reproductor y "Saltar silencios". La alternativa barata (mover el límite entre las dos frases según la fracción de palabras, guardando los tiempos originales) se puede hacer si Oleg lo prefiere | más simple y sin riesgo de desajustar el audio. **Decisión de Oleg: se puede cambiar** |
| D106 | 2026-12-06 | Repetir (Regenerar, Reintentar con Google) no acumula: una frase con `hablante_whisper` no vuelve a cambiar de voz y las de un movimiento (`movida_con`) no se mueven otra vez. **Volver al original** devuelve la voz (si esa voz sigue existiendo; si se unió o borró, solo se limpia) y el texto, y en un movimiento también la otra frase; si esa otra se editó a mano, el texto no se deshace (repetiría palabras) y solo se devuelve la voz. Tras volver, Gemini no lo repite (`voz_a_mano`, `corregida='mano'`). Cambiar la voz con el lápiz también guarda la anterior y cuenta como decisión tuya | idempotencia y que lo tuyo mande |
| D107 | 2026-12-06 | Marca y contador: "Corregida por Gemini. Original: …" y/o "Voz cambiada por Gemini; antes: …"; "Gemini cambió N frases (texto o voz)" cuenta todas las marcadas | transparencia sin revisión obligatoria |

**Verificado** (sin GPU ni Google): `test_logica.py` y `test_web.py` pasan, con casos buenos y rechazados (vecina lejana,
frase larga, id ajeno, misma voz, dudosa de por medio, hueco grande, 5 palabras, origen vacío, protegidas), una segunda
pasada sin cambios, listas rotas que no tiran el resumen, "Volver al original" de voz y de movimiento, la otra frase
editada y una voz unida. Migración 009 sobre una copia de la base real (8 → 9, mismas filas, `integrity_check` ok, sin
valores en las columnas nuevas). En el navegador integrado, sobre la copia y con Gemini simulado con datos reales de la
grabación 6 (3 cambios de voz y 2 movimientos): marcas, contador, original y voz original en el lápiz, y deshacer.

**No probado:** cuánto acierta Gemini de verdad al decidir estos casos (solo se probó que los límites aguantan lo que
invente) ni su efecto en una clase entera. Conviene probarlo primero con una clase sin revisar.


### Alineado más grande: medido y descartado (2026-12-06)

Medido en la clase 6 entera (large-v3, misma transcripción y misma diarización exclusiva):
`jonatasgrosman/wav2vec2-large-xlsr-53-spanish` frente al actual `VOXPOPULI_ASR_BASE_10K_ES`.

| Medida | Actual | Grande |
|---|---|---|
| Palabras sobre silencio | 2,2 % | 2,3 % |
| Palabras estiradas (> 1,2 s) | 83 | 101 |
| Frases con 2+ voces | 52 | 49 |
| Cambios de voz en puntuación | 6 % | 8 % |
| Alinear | 14 s | 29 s |
| VRAM | 2,7 GB | 4,5 GB |

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D108 | 2026-12-06 | Se queda el modelo de alineado actual (`VOXPOPULI_ASR_BASE_10K_ES`); no se cambia al grande | el grande no mejora (más palabras estiradas, más cambios de voz en puntuación) y tarda el doble y gasta casi 2 GB más de VRAM. Medido por la sesión de planificación, no por esta |


### Interfaz en español e inglés (2026-12-06)

Ajustes → «Idioma de la interfaz» (Español / English). Es un ajuste global (tabla `ajustes`, clave `idioma`); sin
valor, español. Solo cambia la interfaz: transcripciones, resúmenes, títulos, notas `.md` y prompts no se traducen
(el resumen sigue saliendo en español).

- `bamboo/i18n.py`: `_("Texto en español")` en las plantillas y `i18n.t(...)` en Python; `_h(...)` solo para textos
  fijos con etiquetas (`<code>`, `<a>`). `bamboo/traducciones.py` guarda el diccionario es → en (`EN`). Si falta un
  texto, sale en español, nunca un error. Los huecos son `{}` y los datos van aparte: `_("Ajustes de {}", nombre)`.
- El idioma de cada petición se fija en el middleware (y en `pipeline.run` para el hilo del worker) con un `ContextVar`.
- Mensajes ya compuestos o guardados en la base (errores de una clase, avisos de Gemini) se traducen al mostrarlos,
  por su forma (`«Falta {} en .env»` reconoce `Falta HF_TOKEN en .env`); también las respuestas de error de la API.
- JavaScript: la página lleva un JSON con el idioma, los meses, las iniciales de los días y los textos de los
  `t("...")` de `static/*.js` (se recogen solos al arrancar); `window.t()` los usa. No hay diccionario duplicado.
- Los nombres de voz por defecto («Profesor», «Hablante N») se crean en el idioma del momento del procesado; los ya
  guardados no cambian.
- Pruebas: `test_i18n_todo_traducido` falla si un texto marcado en plantillas, JS o código no tiene traducción;
  `probar_ingles` (test_web) recorre las páginas principales en inglés y exige que no quede español de interfaz.

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D109 | 2026-12-06 | Idioma de la interfaz como ajuste global, con los textos en español como clave y diccionario es → en | sin dependencias ni archivos de catálogo; lo no traducido sale en español; el uso diario sigue igual |
| D110 | 2026-12-06 | Los mensajes guardados o ya compuestos se traducen al mostrarlos, por patrón | así las clases con error o aviso antiguos también salen en inglés, sin migrar la base |
| D111 | 2026-12-06 | El contenido (transcripción, resumen, notas, prompts) no se traduce | es lo que dijo la clase; el resumen en español sigue siendo lo que lee Oleg |
| D112 | 2026-12-06 | Las claves de Gemini salen como «API key (primary)» y las frases las citan con «The {} key» | «{} key» daba «primary key» en minúscula al principio de frase |

**Límites:** la redacción en inglés es mía y conviene que la revises; algunos detalles técnicos de errores (lo que
devuelve Ollama o el sistema) pueden salir en su idioma original; los nombres de voz ya guardados no se traducen.


### Idioma del resumen (2026-12-06)

Ajustes → «Idioma del resumen» (Español / English), independiente del idioma de la interfaz; ajuste global `idioma_resumen`
(sin valor o con uno raro, español). Decide en qué idioma escriben Gemini y Ollama el título y el resumen de las clases
**nuevas o regeneradas**; las que ya existen no se tocan.

- Prompts: `resumen.txt`, `unir.txt`, `titulo.txt` y `gemini.txt` tienen su versión `*.en.txt` con las mismas reglas
  (también «no inventes avisos»). Las secciones en inglés son Summary, Key points, Concepts and definitions, Examples,
  Teacher's announcements y Questions answered. Las marcas de quién habla pasan a `TEACHER` y `[STUDENT QUESTION]`.
- `quitar_secciones_vacias` reconoce los rellenos de las dos lenguas («No se encontró… transcripción», «Nothing … transcript»);
  `limpiar_titulo` quita los conectores finales de cada idioma (la lista depende del idioma del resumen).
- Migración 010: `grabaciones.resumen_idioma` (por defecto `es`). Cada clase recuerda el idioma de su resumen, y con él
  se escribe su nota `.md` y la del vault (plantilla `plantilla_clase.en.md`, «Subject», «Transcript», «Previous class»…).
  Así, cambiar el ajuste después no cambia las cabeceras de las notas viejas al retocarlas. La plantilla propia de Oleg en
  el vault (`00-Core/Templates/Clase Template.md`), si existe, sigue mandando sobre las de Bamboo.
- En la web, el resumen va en un `<div lang="…">` con el idioma en que se escribió.
- Pruebas: prompts en inglés con los mismos huecos y reglas que los españoles, título y secciones vacías en inglés, pipeline
  con Gemini y con Ollama en los dos idiomas (prompt enviado, título, resumen, nota), nota del vault en inglés, y el ajuste
  en la web.

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D113 | 2026-12-06 | El idioma del resumen es un ajuste aparte del de la interfaz, con español por defecto | la demo en inglés sale entera y real, y el uso diario no cambia |
| D114 | 2026-12-06 | Cada clase guarda el idioma de su resumen (`resumen_idioma`) y su nota usa ese | los resúmenes viejos no se tocan y la nota no cambia de idioma al retocar la clase |
| D115 | 2026-12-06 | Prompts en inglés como archivos `*.en.txt` junto a los españoles | editables sin reiniciar, como los actuales; el código solo elige el archivo |

**No probado con un modelo real:** que Gemini o Ollama sigan tan bien las reglas del prompt en inglés (sobre todo «no inventes
avisos») con una clase entera. Conviene regenerar una clase con el ajuste en inglés y revisarla antes de la demo.


### Enlaces automáticos en el vault y cabecera de la clase (2026-12-06)

**Carpetas.** `MAX_NIVELES = 4` (cabe `04-Knowledge/ASIR/Implantacion Web/Clases`). En los ajustes de una asignatura sin
carpeta se **propone** (preseleccionada, sin guardar hasta «Guardar cambios») la carpeta `…/<asignatura>/Clases` cuyo nombre
coincida sin tildes ni mayúsculas, si hay una sola; si no, la carpeta que se llama igual. No se asigna sola al crear la
asignatura: «Nueva asignatura» ya lleva a sus ajustes, donde sale propuesta. No se ha tocado la carpeta de ninguna asignatura
de la base real.

**Enlaces automáticos** (`vault.py`; ninguno crea notas, todos pasan por `enlace()`, que usa `[[ruta|nombre]]` si el nombre se repite):
- *Carpetas de arriba:* por cada carpeta entre `04-Knowledge` y `Clases` (ASIR, la asignatura) se enlaza la nota que se llame
  igual (sin tildes ni mayúsculas) si existe y es única en el vault; no cuentan `00-Core`, `06-Journal` ni los chats.
- *Temas:* candidatas = notas de la carpeta de la asignatura y sus subcarpetas (sin `Clases` ni las notas que Bamboo ya exportó)
  más las notas índice de `04-Knowledge` (`Programming/Programming.md`…), hasta 150.
  - Con Gemini: la lista numerada va en la misma petición (campo nuevo `temas`, como máximo 5, vacío vale); los números se
    validan. Si Gemini no contesta ese campo, vale la regla local.
  - Sin Gemini: se enlaza una candidata si alguna palabra propia de su título (≥3 letras, no número, no genérica, no del
    nombre de la asignatura) aparece como palabra entera en el título o el resumen. Se ordenan por la parte de palabras propias que
    salen y como mucho 5. La lista de genéricas está en `vault.GENERICAS`.
- Se conservan los manuales («Enlazar con», grupo) y la clase anterior; sin duplicados. Orden: manuales, carpetas de arriba, temas, clase anterior.
- Migración 011: `grabaciones.enlaces_auto` (JSON con las rutas elegidas). Se rellena al hacer el resumen; si está vacío
  (clase anterior a esto, o sin carpeta entonces) se elige con la regla local al exportar y se guarda. Así la nota se rehace igual.
  Una nota elegida que luego desaparece se omite.
- La vista de clase dice «Enlazada con: …» en el bloque de Obsidian; los ajustes de la asignatura explican qué se enlaza solo y
  «Enlazar con» queda como «(extra)».

**Cabecera de la clase.** Lápiz pequeño junto al título (abre el cuadro de edición, que cuelga del conjunto para no salirse en
el móvil); un solo menú «Rehacer ▾» con «Regenerar resumen» (o «Reintentar» si no está lista) y «Volver a transcribir»;
«Descargar .md» solo con el icono, más pequeño y con `title` y `aria-label`. «Quitar ruido» y «Borrar» siguen como estaban.

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D116 | 2026-12-06 | La carpeta `Clases` se propone en los ajustes pero no se asigna sola | Oleg decide qué se guarda en su vault; así se ve antes de crear nada |
| D117 | 2026-12-06 | Enlaces automáticos solo a notas que existen y únicas; nunca se crea una nota | para no llenar el vault de conexiones vacías |
| D118 | 2026-12-06 | Temas elegidos por Gemini en la misma petición, con regla local de respaldo, y guardados por clase | sin peticiones extra, y la nota se rehace igual aunque cambie el vault |
| D119 | 2026-12-06 | La regla local puntúa por la parte de palabras propias que salen, con tope de 5 | evita que «Windows» o «Linux» enlacen medio vault |

**No probado con un vault real ni con Gemini de verdad:** cuántos enlaces buenos y cuántos sobrantes salen. Conviene exportar
una clase y mirar su bloque «Notas relacionadas»; si sobran, se afina `GENERICAS` o el tope.

## Fase 5 — Escritorio y acceso desde la red, sin Tailscale (2026-12-09)

Oleg eligió: ventana propia con GNOME Web («Instalar como aplicación web»), servicio al iniciar sesión, y un
interruptor en la propia app para abrir la red.

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D120 | 2026-12-09 | Sin Tailscale ni cambios de firewall: el servidor escucha en `0.0.0.0` y un filtro previo a la sesión y a todo lo demás responde 403 de texto plano a lo que no venga de este PC mientras la red esté cerrada | el acceso lo decide la app, no la red; con el filtro delante no se sirve ni el login, ni `/static`, ni `/healthz` |
| D121 | 2026-12-09 | El estado «abierta/cerrada» vive en memoria (`bamboo/red.py`) y empieza cerrado en cada arranque; solo se cambia desde el PC (`127.0.0.1`/`::1`) | un reinicio o un fallo nunca la deja abierta en una red ajena, y el móvil no se abre la puerta a sí mismo |
| D122 | 2026-12-09 | Las páginas abiertas en el PC mandan un latido cada 30 s (`POST /api/latido`); sin latido durante 2 min la red se cierra sola. Los latidos de otros aparatos no cuentan | «al cerrar la app se cierra» sin un proceso que vigile la ventana; un latido nunca abre |
| D123 | 2026-12-09 | Servicio `systemd --user` con `uv run --no-sync`, `KillMode=mixed`, `Restart=on-failure`, `WantedBy=default.target`, y `scripts/servicio.sh` que rellena la plantilla y avisa si hay un servidor a mano (`flock` sobre `data/servidor.lock`) | sin `sudo`; sin red al iniciar sesión no hay que sincronizar nada; un segundo servidor no arrancaría (D24) |
| D124 | 2026-12-09 | La ventana propia es la de GNOME Web con `manifest.webmanifest` (público, `start_url: /inicio`, `standalone`) en vez de un `.desktop` con script | no hay nada propio que mantener; el navegador pide el manifiesto sin cookies |
| D125 | 2026-12-09 | Iconos 192/512 generados con ImageMagick sobre el fondo de la web (no había `rsvg-convert`) | sin instalar nada; el PNG tiene fondo para que valga como icono «maskable» |

La puerta usa la IP que ve uvicorn: solo hace caso a `X-Forwarded-For` si quien conecta es `127.0.0.1`, así que un aparato de la red
no puede hacerse pasar por el PC. **Límite conocido:** si algún día se pone un proxy inverso en el propio PC, todas las peticiones parecerían
locales y la puerta no serviría.

**Verificado (2026-12-09):** pruebas de la web (cerrada: 403 también con sesión válida, en `/static`, `/healthz` y el manifiesto;
abrir y cerrar solo desde el PC; caducidad por latidos con reloj inyectado; el 403 no cuenta nada) y de lógica (todas las cadenas nuevas
traducidas). En el navegador integrado, sobre una copia de los datos: barra y Ajustes en claro, oscuro, español, inglés, plegada y móvil,
sin saltos al cambiar. `systemd-analyze --user verify` da la unidad por correcta. **No probado:** la instalación real del servicio, GNOME Web
«Instalar como aplicación web», ni el acceso desde un móvil de verdad.

## Fase 6 — Temas con PDF y prompt de tutor (2026-12-09)

Oleg eligió: nota de tema en una carpeta `Temas`, PDF con WeasyPrint, una clase en un solo tema, y el prompt de tutor
guardado en el tema con botón Copiar.

| # | Fecha | Decisión | Motivo |
|---|---|---|---|
| D126 | 2026-12-09 | Tabla `temas` (migración 012) por asignatura, nombre único sin distinguir mayúsculas, y `grabaciones.tema_id` (nulo, `ON DELETE SET NULL`); borrar un tema deja las clases | una clase en un solo tema; borrar no pierde clases |
| D127 | 2026-12-09 | La nota del tema va en `<carpeta de la asignatura sin «Clases»>/Temas/`, que se crea con la primera nota; mismas reglas que las clases (hash, «Sobrescribir en Obsidian» con copia en `data/copias`, nombre con `(2)` si choca, nunca renombra ni mueve) | no sorprender con carpetas en vaults sin asignaturas con tema |
| D128 | 2026-12-09 | Cada clase con tema enlaza su nota en «Notas relacionadas»; `candidatas()` excluye la carpeta `Temas` para no ofrecerla a Gemini como tema de la clase | enlaces solo a notas que existen, sin duplicar |
| D129 | 2026-12-09 | PDF con WeasyPrint (`uv add weasyprint`, ≈37 MB con sus dependencias, casi todo fontTools), una petición a Gemini con JSON `{descripcion, html}`; el HTML pasa una lista blanca (`temas.limpiar_html`: sin scripts, estilos, formularios, `on*`, enlaces que no sean anclas, imágenes que no sean `data:`; SVG en línea permitido) y WeasyPrint solo lee `data:` | lo que escribe Gemini nunca puede pedir nada a internet ni ejecutar nada |
| D130 | 2026-12-09 | Etiquetas prohibidas sin cierre (`<link>`, `<input>`…) solo se quitan a sí mismas; las que llevan contenido (`<script>`, `<style>`…) se tiran con él | un `<link>` suelto no puede comerse el resto del documento |
| D131 | 2026-12-09 | El PDF va a la carpeta de descargas del sistema (`xdg-user-dir DOWNLOAD`) o a la de Ajustes (solo desde el PC, tiene que existir y poder escribirse); nombre «{asignatura} - {tema}.pdf», nunca pisa uno existente | es una ruta del PC: no se cambia desde el móvil |
| D132 | 2026-12-09 | Prompt de tutor: Gemini escribe el texto con el hueco `{{RUTAS}}` y la app pone las rutas reales (nota del tema, notas de clase del vault, `data/notas`, último PDF; solo las que existen); si Gemini no deja el hueco, la lista va al final. Se guarda en el tema | Gemini no ve rutas del PC y no puede inventarlas |
| D133 | 2026-12-09 | Un solo PDF o prompt a la vez por tema (`temas.ocupado`); el fallo sale en la página del tema con código 400 y no pisa lo guardado | no gastar dos peticiones por un doble clic |
| D134 | 2026-12-09 | Elegir el tema al subir el audio **no** se hizo: se elige después en la clase | no era imprescindible y el formulario de subida se comparte con el móvil |

**Verificado (2026-12-09):** pruebas de lógica (temas en la base, migración de una base v11 con clases, limpiador de HTML con
entradas hostiles, PDF con Gemini simulado —empieza por `%PDF`, no pisa, no pide nada a la red con un servidor local que cuenta visitas—,
carpeta de descargas inválida, prompt con rutas reales, notas del vault, prompts ES/EN con los mismos huecos y viñetas) y de la web
(crear/renombrar/borrar, asignar desde la clase y desde el tema, PDF y prompt, 403 desde otro aparato, español e inglés). La migración 012
se aplicó sobre una copia de la base real (11 → 12, clases intactas). En el navegador integrado, sobre una copia: panel, página del tema,
menú «Tema» de la clase, Ajustes, botón Copiar, error de Gemini sin clave, claro/oscuro y escritorio/móvil, en español e inglés.
**No probado:** Gemini con una clave de verdad (PDF y prompt solo con respuestas simuladas), el aspecto del PDF con contenido real de Gemini
(solo con HTML de prueba, que sí se vio bien), abrir la nota del tema en Obsidian de verdad.

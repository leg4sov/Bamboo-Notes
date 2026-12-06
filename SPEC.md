# Bamboo Notes — Especificación (v1)

**Nombre**: Bamboo Notes · **Carpeta del proyecto**: `~/Documents/Projects/bamboo_notes`
(todo el código, la documentación y los datos viven aquí) · **Paquete Python**: `bamboo`

## 1. Qué es

Una app que corre en mi portátil y convierte grabaciones de clase en notas ordenadas:
grabo con el móvil (Notas de voz del iPhone) → subo el audio desde una web servida por mi PC →
el PC transcribe, separa quién habla, detecta al profesor y resume → lo consulto en un panel
ordenado por asignaturas y fechas.

Lo más importante es **lo que dice el profesor**. Las intervenciones de alumnos se guardan
pero se muestran plegadas.

## 2. Restricciones (no negociables)

- **Coste cero**: nada de APIs de pago ni servicios en la nube. Todo local.
  Excepción opcional aprobada por Oleg el 2026-12-05: la **corrección, algún arreglo de cambios de voz y el resumen** pueden hacerse con la API de
  Google Gemini (apagada por defecto; ver PLAN.md, D90 y D102).
- **Hardware**: ASUS V16, Fedora (GNOME), Intel Core 7 240H, 16 GB RAM,
  **NVIDIA RTX 5060 Laptop con 8 GB de VRAM** (arquitectura Blackwell), CUDA ya instalado.
- **8 GB de VRAM van justos**: los modelos se cargan **de uno en uno** y se liberan al terminar
  cada paso (`del model`, `gc.collect()`, `torch.cuda.empty_cache()`; en Ollama `keep_alive: 0`).
- **Un solo programa**: un backend en Python que sirve la web de subida, el panel y procesa la cola.
  No quiero dos apps distintas. La "app de escritorio" es el mismo panel instalado como web app
  (ver §8).
- **Simplicidad**: pocas dependencias, sin frameworks de frontend (nada de React/Vue/build steps).
  HTML + CSS + JS sencillo con plantillas Jinja2.

## 3. Stack

| Pieza | Elección |
|---|---|
| Python | 3.11 en un venv creado con `uv` (Fedora trae una versión más nueva que puede romper WhisperX) |
| Web | FastAPI + Uvicorn + Jinja2 |
| Base de datos | SQLite con `sqlite3` de la librería estándar, sin ORM |
| Cola | Un único hilo de trabajo con `queue.Queue`: procesa **un audio a la vez** (la GPU es una) |
| Conversión de audio | `ffmpeg` → WAV mono 16 kHz |
| Transcripción + hablantes | WhisperX (faster-whisper `large-v3-turbo` + pyannote). Token de Hugging Face en `.env` |
| Resumen | Ollama local (API en `localhost:11434`); opcional, Google Gemini (PLAN.md, D90) |

Puntos a verificar en la Fase 0:
- PyTorch debe ser una build con CUDA 12.8+ que soporte la RTX 50 (Blackwell, sm_120).
- WhisperX con `compute_type="int8_float16"` (o `int8`) y `batch_size` pequeño si falta VRAM.
- Elegir el modelo de Ollama: 7-9B cuantizado (Q4), buen español, contexto ≥ 16k,
  que quepa en 8 GB. Proponme 2 opciones con su consumo real antes de decidir.

## 4. Flujo de procesado

Estados visibles: `en cola → convirtiendo → transcribiendo → separando voces → resumiendo → listo` (o `error` con mensaje legible).

1. **Recibir** el archivo, guardarlo con nombre UUID (nunca con el nombre original).
2. **Convertir** con ffmpeg a WAV mono 16 kHz.
3. **Transcribir** con WhisperX. Idioma: el de la grabación. Cada asignatura tiene un idioma por defecto
   (español si no se dice otro); al subir un audio se puede cambiar solo para esa grabación.
   Usar el **vocabulario de la asignatura** como `initial_prompt` (ej.: "OSI, TCP, VLAN, subred").
4. **Alinear y separar hablantes** (pyannote). Si al subir indiqué el nº aproximado de personas,
   pasarlo como `min_speakers`/`max_speakers`.
5. **Liberar la GPU.**
6. **Detectar al profesor**: el hablante con más tiempo total de habla se marca como `profesor`
   (lo confirmo o lo cambio en el panel).
7. **Resumir** con Ollama (ver §6). Liberar el modelo al terminar.
8. **Generar título** corto (5-8 palabras) si no lo puse yo.
9. **Guardar** la nota en Markdown en `data/notas/<asignatura>/<AAAA-MM-DD> - <título>.md`.

Si algo falla, el audio original **nunca se borra** y se puede reintentar desde el panel.

## 5. Hablantes (la parte más importante de la interfaz)

- Cada hablante tiene: etiqueta original (`SPEAKER_00`), nombre editable, rol (`profesor` / `alumno` / `otro`) y color.
- **Renombrar**: cambio el nombre una vez y se aplica a todos sus fragmentos.
- **Colores**: el profesor siempre con el color principal; el resto con una paleta de 6 colores
  bien distinguibles y legibles en modo claro y oscuro.
- **Escuchar una muestra**: botón ▶ por hablante que reproduce sus 3 fragmentos más largos.
  Clic en cualquier fragmento de la transcripción → el reproductor salta a ese segundo.
- **Unir hablantes**: "el Hablante 3 también es el profesor" → se fusionan.
- **Cambiar el hablante de un fragmento** concreto a mano.
- **Plegado de alumnos**:
  - Las intervenciones de no-profesores **de menos de 20 s** se muestran plegadas
    (una línea gris tipo "Pregunta de alumno · 0:12 — desplegar").
  - Si un hablante no-profesor tiene **un fragmento ≥ 20 s o más de 60 s en total**, mostrar un aviso:
    "¿Es también el profesor?" con botón para unirlo. (Suele ser el profesor partido en dos.)
  - Umbrales como constantes al principio del código, fáciles de cambiar.

## 6. Resumen

- Entrada: transcripción con cada fragmento etiquetado. Las intervenciones de alumnos van marcadas
  como `[PREGUNTA DE ALUMNO]` y el prompt dice que son **solo contexto** para entender las respuestas.
- Si la transcripción no cabe en el contexto del modelo: resumir por trozos y luego unir los resúmenes.
- Idiomas de clase: **español (principal), catalán e inglés**; se podrán añadir más.
- Salida **siempre en español** (la transcripción queda en el idioma de la clase), en Markdown, con estas
  secciones (omitir las vacías):
  - **Resumen** (un párrafo)
  - **Puntos clave**
  - **Conceptos y definiciones**
  - **Ejemplos** que puso el profesor
  - **Avisos del profesor**: exámenes, entregas, fechas, "esto entra" (muy importante, no perderlos)
  - **Dudas resueltas**: pregunta de alumno + respuesta del profesor, resumidas
- El prompt del resumen vive en un archivo de texto aparte para poder retocarlo sin tocar código.

## 7. Interfaz

### Diseño
Limpio, profesional y visual, con identidad **bambú**: verdes claros y frescos, blanco y grises
suaves. Sensación tranquila y natural, nada recargado. Fuente del sistema, mucho espacio en blanco,
bordes finos, esquinas suaves, modo claro y oscuro automático (`prefers-color-scheme`).
Logo/favicon: una hoja o caña de bambú sencilla (SVG) junto al nombre "Bamboo Notes".

Paleta base (definir como variables CSS en un solo sitio; ajustable):

| Uso | Claro | Oscuro |
|---|---|---|
| Fondo de página | `#F6F8F3` (blanco verdoso) | `#141814` |
| Superficies / tarjetas | `#FFFFFF` | `#1C211C` |
| Verde claro (selección, fondos suaves, chips) | `#E2EDD6` | `#26331F` |
| Verde bambú (acento: botones, enlaces activos) | `#4F7A30` | `#8DBF68` |
| Verde bambú hover | `#3F6526` | `#A3D17F` |
| Texto principal | `#2E332D` | `#E6EBE3` |
| Texto secundario | `#6B7369` | `#A3AC9F` |
| Bordes | `#DDE3D7` | `#2F382D` |

- Botón principal: verde claro (`#A5BF7F` en claro, `#8DBF68` en oscuro) con texto oscuro. El `#4F7A30`
  queda para enlaces y foco; iconos, pasos y barra de progreso usan un verde más oscuro (`#3A5A24`).
- El texto blanco solo va sobre el verde oscuro `#4F7A30` (contraste suficiente), nunca sobre los verdes claros.
- La interfaz sigue el estilo visual de `referencias_visuales/` (tarjetas, iconos, barra lateral en el PC,
  paso a paso al procesar). Son guía de estilo: no añaden funciones.
- Colores de hablantes: el **profesor usa el verde bambú**; el resto, una paleta de 6 tonos apagados
  que combinen con el verde (azul pizarra, ocre, terracota, ciruela, turquesa, gris cálido),
  legibles en claro y oscuro.
- Cada asignatura tiene su color (punto o etiqueta) elegido de esa misma familia de tonos.
- Iconos sencillos de línea (SVG en línea o una librería ligera por CDN).
- Lo retocaremos más adelante: ahora prima que se vea ordenado y coherente.

### Web de subida (`/subir`, pensada para el móvil)
- Botón grande para elegir el archivo (`accept="audio/*,.m4a"`).
- Asignatura (desplegable + crear nueva), idioma de la clase (viene el de la asignatura; cambiarlo vale
  solo para ese audio), fecha (por defecto hoy, editable), título (opcional), nº aproximado de personas (opcional).
- Barra de progreso de subida real.
- Al terminar: "Recibido · en cola (posición N)".
- Debajo, las últimas 5 subidas con su estado.

### Panel (`/panel`, pensado para el PC)
- **Barra lateral**: asignaturas con su color y nº de grabaciones; "Todas".
- **Lista principal**: grabaciones ordenadas por fecha (más reciente primero), agrupadas por
  semana o mes, con título, asignatura, duración y estado. Filtro por asignatura y rango de fechas.
- **Vista de una grabación**:
  - Cabecera: título (editable), asignatura, fecha, duración.
  - Reproductor de audio fijo arriba.
  - Pestañas: **Resumen** · **Transcripción** · **Hablantes**.
  - Botones: reintentar, regenerar resumen, borrar (con confirmación), descargar `.md`.
- **Ajustes de asignatura**: nombre, color, idioma por defecto y vocabulario.

## 8. "App de escritorio"

No hay app nativa aparte. El panel se instala como web app (GNOME Web → "Instalar sitio como
aplicación web", o Chromium → "Instalar") y queda con su icono y ventana propia.
Añadir un lanzador `.desktop` + script que arranca el servidor si no está corriendo y abre el panel.

## 9. Seguridad

- Contraseña única (en `.env`), sesión con cookie de larga duración. Protege `/subir` y `/panel`.
- El servidor escucha en `0.0.0.0:8001` (accesible desde la red local y desde Tailscale).
- Límite de tamaño de subida (500 MB) y comprobación de que el archivo es audio
  (extensión + `ffprobe`), no solo el tipo MIME.
- Nunca usar el nombre del archivo subido en rutas. Nada de ejecutar nada que venga del usuario.
- `.env` y `data/` en `.gitignore`.
- **No abrir puertos del router.** El acceso desde fuera de casa será con Tailscale (Fase 5).

## 10. Estructura de datos (orientativa)

- `asignaturas(id, nombre, color, idioma, vocabulario)`
- `grabaciones(id, asignatura_id, titulo, fecha, idioma, duracion_s, n_personas, estado, error, creada_en)`
- `hablantes(id, grabacion_id, etiqueta, nombre, rol, color)`
- `segmentos(id, grabacion_id, hablante_id, inicio_s, fin_s, texto)`
- Archivos: `data/audio/<uuid>.<ext>`, `data/notas/...md`, `data/app.db`

## 11. Fases

**Pide mi OK antes de empezar cada fase y enséñame el resultado al acabarla.**

| Fase | Qué | Hecho cuando… |
|---|---|---|
| 0 | Entorno: `uv`, Python 3.11, PyTorch con CUDA, WhisperX, token HF, Ollama | `torch.cuda.is_available()` ve la RTX 5060 y un script transcribe+separa un audio de prueba de 10 min. Me dices tiempo y VRAM máxima usada |
| 1 | Pipeline por línea de comandos: audio → JSON con hablantes → `.md` con resumen | `python -m bamboo.pipeline audio.m4a` genera la nota completa |
| 2 | Web de subida + cola + estados | Subo un audio desde el iPhone por Wi-Fi y veo cómo avanza hasta "listo" |
| 3 | Panel: asignaturas, fechas, vista de grabación, hablantes (renombrar, unir, plegar, muestra, saltar en el audio) | Puedo nombrar al profesor y ver la transcripción coloreada con los alumnos plegados |
| 4 | Pulido: regenerar resumen, reintentar, borrar, descargar, ajustes de asignatura | Todo el flujo funciona sin tocar la terminal |
| 5 | Lanzador de escritorio + guía de Tailscale en el README | Abro el panel desde el menú de GNOME y subo un audio desde fuera de casa |

## 12. Fuera de alcance (para más adelante)

Exportar a Obsidian · reconocer la voz del profesor entre clases · Atajo de iOS para enviar
desde Notas de voz · versión Windows · búsqueda · chatear con las notas.
No los prepares "por si acaso".

## 13. Cómo trabajar conmigo

- Háblame en **español**. Explica las decisiones técnicas en 1-2 frases con los tecnicismos
  necesarios, sin rollo: me interesa aprender.
- Si algo de este documento es mala idea o no funciona en mi hardware, **dímelo claro** y propón alternativa.
- Antes de instalar algo grande o cambiar una decisión de este documento, pregúntame.
- Git: un commit por fase como mínimo, con mensajes claros.
- Mantén un `README.md` corto: cómo instalar, arrancar y usar.

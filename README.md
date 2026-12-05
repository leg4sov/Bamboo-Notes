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

Al entrar verás el panel; para subir, el botón "Subir audio".

Se para con `Ctrl+C`. Lo que estuviera a medias se retoma al volver a arrancar. Solo un `--workers` (el de por
defecto) y sin `--reload`: la GPU es una.

**Seguridad:** la web va por HTTP, sin cifrar, y el firewall de Fedora Workstation deja entrar al puerto 8001 desde
cualquier red a la que estés conectado. Arranca el servidor solo en redes de confianza, usa una contraseña que no
repitas en otro sitio y no abras puertos del router. Cambiar `BAMBOO_SECRET` cierra todas las sesiones.

## El panel (en el PC)

`http://localhost:8001` con el servidor arrancado.

- **Inicio:** cifras, calendario de actividad del año (como el de GitHub), últimas clases y asignaturas.
- **Asignaturas:** por grupos; crear una nueva; el engranaje abre sus ajustes.
- **Clases:** todas las grabaciones por meses. **Buscar:** texto en título, resumen y transcripción, con filtros
  de asignatura y fechas.
- La barra lateral del PC va plegada (solo iconos); el asa de su borde la despliega.
- **Reproductor** fijo arriba: play/pausa, barra para moverte, velocidad (1×, 1,25×, 1,5×, 2×) y **Saltar
  silencios** (activado de serie; en el móvil, el botón ⏭): se salta los ratos de 1,5 s o más sin frases, incluido lo
  marcado como ruido. Si pulsas una frase, se oye entera. El volumen es el del sistema.
- **Transcripción:** cada voz de un color. Pulsa una frase para oírla desde ese segundo. Mientras suena, la frase
  actual se resalta y la pantalla la sigue (si te vas a leer otra parte, no te arrastra). Las intervenciones cortas
  (menos de 20 s) de quien no es el profesor salen plegadas; "Desplegar todo" las abre de golpe (p. ej. en una
  reunión).
- **Ruido:** lo que Whisper se inventa sobre el ruido ("Gracias por ver el video", "y y y", la misma frase corta
  repetida 3 veces seguidas, o 4 aunque haya otras en medio) se quita solo al transcribir (un "Gracias." suelto de
  una voz reconocida se respeta). Lo que no se sabe quién dijo sale plegado como **Posible ruido** y no va al resumen
  ni a las notas; si lo corriges o le pones hablante, vuelve. En clases ya procesadas está el botón **Quitar ruido**
  (rehace el resumen; lo quitado no se recupera).
- **El lápiz** junto a cada frase: corrige el texto (sustituye al original, no se guarda copia), la **elimina**
  (papelera) y lleva el botón
  "Cambiar hablante", un menú para decir quién habla **en esa frase** (solo en esa): al pulsar un nombre se guarda
  al momento, junto con el texto si lo has tocado.
- **Hablantes:** "▶ Muestra" reproduce 3 fragmentos de una voz (los que más palabras distintas tienen); si son ruido o
  no se reconoce, **Otra muestra** pone otros 3 (hasta 12, y vuelve a empezar). Ponle nombre y rol, o únela con otra
  ("Unir con") o bórrala con todas sus frases ("Borrar voz"); ninguna de las dos se puede deshacer. Al cambiar algo
  aparece arriba "Guardar cambios", que guarda todas las voces a la vez (si sales sin guardar, el navegador avisa). Pulsando el puntito de color de una voz sale un menú pequeño para cambiarlo (9 colores);
  si no se elige ninguno, el profesor va en verde.
  Si una voz que no es el profesor habla mucho, sale el aviso "¿Es también el profesor?"; con **No es el profesor**
  no vuelve a salir para esa voz.
- Cada cambio de voces o de texto rehace la nota `.md`. El resumen no cambia hasta que pulses **Regenerar resumen**.
- Botones de cada clase: **Título**, **Descargar .md**, **Regenerar resumen** (o **Reintentar** si dio error) y
  **Borrar** (pide confirmación; la nota del vault no se borra). **Volver a transcribir** rehace todo desde el audio
  (usa la GPU) y pierde los nombres de voces y las correcciones; sirve para aplicar mejoras a clases ya subidas.
- **Ajustes de una asignatura** (engranaje en Asignaturas o junto a su nombre): nombre, grupo (p. ej. ASIR),
  color (verdes), idioma por defecto, vocabulario (para Whisper y para que el resumen corrija esos términos) y, para Obsidian, la carpeta del vault y las notas a
  enlazar. El grupo tiene su propia página con la nota índice (p. ej. `ASIR`).
- **Tema:** sol o luna, abajo en la barra lateral (hasta elegir, sigue al sistema). Ajustes generales: el engranaje
  de abajo (de momento vacío).
- Mientras una grabación se procesa se puede ver, pero no editar.

## Obsidian

Pon `VAULT_DIR=~/Documents/MiVault` en `.env` y reinicia el servidor. Las clases de una asignatura con carpeta
elegida se guardan allí como nota nueva, siguiendo `bamboo/plantilla_clase.md` (o `00-Core/Templates/Clase
Template.md` si existe en el vault). Enlazan a las notas del grupo y de la asignatura y a la clase anterior, solo si
existen. Si editas, mueves o borras la nota en Obsidian, Bamboo ya no la toca.

Vista previa sin escribir nada: `uv run python -m bamboo.vault <id>`.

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

Fase 4.1 (filtro de ruido, borrar frases y voces, saltar silencios) construida. Siguiente: Fase 4.2 (comparar
modelos con la GPU) y Fase 5 (escritorio y acceso remoto). Pendiente: probar con catalán real.

Requisitos: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) y un token de lectura de Hugging Face
con las condiciones de `pyannote/speaker-diarization-community-1` aceptadas.
Modelo de resumen: `ollama pull huihui_ai/qwen3.5-abliterated:9b` (o el que pongas en `OLLAMA_MODEL`).

## Prueba de GPU (Fase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```

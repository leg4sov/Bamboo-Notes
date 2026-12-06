# Guía de uso de Bamboo Notes

Grabaciones de clase → transcripción con hablantes → resumen. Todo local y sin coste (si lo activas,
[Google Gemini](#google-gemini-corregir-y-resumir-opcional) corrige la transcripción y hace el resumen).
Qué hace: [SPEC.md](../SPEC.md) · Cómo está hecho: [PLAN.md](../PLAN.md) · [Volver al README](../README.md)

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
- **El lápiz** junto a cada frase: corrige el texto (**Volver al original** recupera lo que oyó Whisper), la **elimina**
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

## Google Gemini: corregir y resumir (opcional)

Apagado por defecto. La transcripción siempre se hace en tu PC. Con Gemini activado, Google **corrige las palabras mal
transcritas** usando el contexto ("tabla virtual" → "aula virtual") y hace el título y el resumen, todo en una
petición por clase.

1. Crea una clave en [Google AI Studio](https://aistudio.google.com/apikey). Si es una clave antigua sin
   restricciones, Google la rechaza: restríngela a "Gemini API" o crea una nueva.
2. **En el PC**, abre `http://localhost:8001/ajustes` (desde el móvil o por la IP de la red no deja escribir claves:
   viajarían sin cifrar). Pega la clave, pon "Sí" y guarda. Se comprueba sola y aparece el menú de modelos.
3. La clave de respaldo es opcional. Créala en **otro proyecto** de Google: el cupo se cuenta por proyecto, no por
   clave. Tus límites reales están en [AI Studio](https://aistudio.google.com/rate-limit).
4. En una clase ya procesada, **Regenerar resumen** la corrige y la resume.

Gemini también remienda **cambios de voz**: la separación de voces falla justo cuando cambia quien habla (una pregunta
pegada a la respuesta, el final de una frase en la voz de al lado). Solo toca casos claros y con límites fijos: pasar una
frase corta (hasta 8 palabras y 4 s) a la voz de la de al lado, o mover de 1 a 4 palabras entre dos frases vecinas. Nunca
crea voces ni toca las frases que parecen ruido. **Los tiempos de las frases no se tocan**: las palabras movidas se oyen
dentro del tramo de la frase original. Si una voz se queda sin ninguna frase, sigue en la lista de hablantes (con 0
frases) hasta que la unas con otra o la borres.

Las frases que cambia Gemini llevan un punto verde (con "Voz cambiada por Gemini; antes: …" si fue la voz); en el lápiz
se ve el original y está **Volver al original**, que devuelve texto y voz (y, si fue un movimiento de palabras, las dos
frases). Lo que cambies a mano, incluida la voz de una frase, o devuelvas al original, Gemini ya no lo toca. No hace falta
revisar nada, pero puede equivocarse.

Se prueba la clave principal, luego la de respaldo y, si ninguna puede, la transcripción se queda sin corregir y el
resumen lo hace Ollama: la clase avisa con el motivo y tiene el botón **Reintentar con Google**. "Probar" confirma que
la clave vale, no que le quede cupo.

**Privacidad y condiciones** (según las [condiciones de la API](https://aistudio.google.com/docs/terms) leídas el
2026-12-05; pueden cambiar):

- Sale de tu PC la transcripción: cada frase con su minuto y **el nombre de quien habla** (también compañeros y
  profesor, y todo lo que se diga en clase), el nombre de la asignatura y su vocabulario. El audio no.
- Para usuarios del Espacio Económico Europeo, también en el nivel gratuito se aplican las condiciones de datos de
  pago: Google no usa el texto para mejorar sus productos, pero lo registra un tiempo limitado para detectar abusos.
- Las mismas condiciones dicen que en el EEE solo se pueden usar los servicios de pago al "ofrecer clientes de la
  API a usuarios", y que la API es para uso profesional, no de consumo. Para una app personal no está claro: léelo
  antes de activarlo. El nivel gratuito no cobra mientras no actives la facturación en el proyecto.
- Las claves se guardan sin cifrar en `data/app.db` (solo tu usuario puede leerla). No compartas ese archivo;
  "Quitar" borra la clave de los ajustes.

## Obsidian

Pon `VAULT_DIR=~/Documents/MiVault` (la ruta de tu vault) en `.env` y reinicia el servidor. Las clases de una asignatura con carpeta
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

Fases 0 a 4.3 construidas (la 4.3, Gemini, aún sin probar con una clave real). Siguiente: Fase 5 (escritorio y
acceso remoto). Pendiente: probar con catalán real.

Requisitos: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) y un token de lectura de Hugging Face
con las condiciones de `pyannote/speaker-diarization-community-1` aceptadas.
Modelo de resumen: `ollama pull huihui_ai/qwen3.5-abliterated:9b` (o el que pongas en `OLLAMA_MODEL`).

## Prueba de GPU (Fase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```

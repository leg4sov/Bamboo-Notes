"""El resumen: con Ollama (trocea la transcripción para que quepa en el contexto, resume y une) o con Gemini,
que además corrige las palabras mal transcritas."""

import json
import re
import urllib.error
import urllib.request

from bamboo import config, gemini, i18n
from bamboo.speakers import mmss

CARACTERES_POR_TOKEN = 3  # a la baja (medido: ~4,2) para no pasarse nunca del contexto
RESERVA_SALIDA_TOKENS = 2048
CONECTORES = {"es": {"a", "con", "de", "del", "e", "el", "en", "la", "las", "los", "o", "para", "por", "un", "una", "y"},
              "en": {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with"}}


def _quien(h: dict, idioma: str) -> str:
    """Quién habla, en el idioma del prompt (que explica esas marcas)."""
    with i18n.como(idioma):
        rol = i18n.t("PROFESOR") if h["rol"] == "profesor" else i18n.t("[PREGUNTA DE ALUMNO]")
    return f"{rol} ({h['nombre']})"


def lineas_de_turnos(turnos: list[dict], hablantes: dict, idioma: str = "es") -> list[str]:
    lineas = []
    for t in turnos:
        texto = " ".join(s["texto"] for s in t["segmentos"])
        lineas.append(f"[{mmss(t['inicio_s'])}] {_quien(hablantes[t['hablante_id']], idioma)}: {texto}")
    return lineas


def _partir(linea: str, maximo: int) -> list[str]:
    """Una línea demasiado larga se parte por frases (y a lo bruto si una frase no cabe)."""
    trozos = [""]
    for frase in re.split(r"(?<=[.!?…])\s+", linea):
        if len(frase) > maximo:
            trozos += [frase[i:i + maximo] for i in range(0, len(frase), maximo)]
        elif len(trozos[-1]) + len(frase) + 1 > maximo:
            trozos.append(frase)
        else:
            trozos[-1] = f"{trozos[-1]} {frase}".strip()
    return [t for t in trozos if t]


def trocear(lineas: list[str], presupuesto_tokens: int) -> list[str]:
    """Agrupa líneas en trozos que caben en el presupuesto, cortando entre líneas."""
    maximo = presupuesto_tokens * CARACTERES_POR_TOKEN
    trozos: list[str] = []
    actual = ""
    for linea in lineas:
        for parte in (_partir(linea, maximo) if len(linea) > maximo else [linea]):
            if actual and len(actual) + len(parte) + 1 > maximo:
                trozos.append(actual)
                actual = ""
            actual = f"{actual}\n{parte}" if actual else parte
    if actual:
        trozos.append(actual)
    return trozos


def _llamar(cuerpo: dict) -> dict:
    peticion = urllib.request.Request(f"{config.OLLAMA_URL}/api/generate", data=json.dumps(cuerpo).encode(),
                                      headers={"Content-Type": "application/json"})
    modelo = cuerpo["model"]
    try:
        with urllib.request.urlopen(peticion, timeout=900) as respuesta:
            return json.load(respuesta)
    except urllib.error.HTTPError as e:
        detalle = e.read().decode(errors="replace")
        if e.code == 404:
            raise config.ErrorBamboo(f"No está descargado el modelo {modelo} (ollama pull {modelo}).") from e
        raise config.ErrorBamboo(f"Ollama devolvió un error {e.code}: {detalle[:200]}") from e
    except TimeoutError as e:
        raise config.ErrorBamboo("Ollama tardó demasiado en responder.") from e
    except urllib.error.URLError as e:
        raise config.ErrorBamboo("Ollama no está arrancado (systemctl start ollama).") from e


def _generar(prompt: str, keep_alive) -> str:
    r = _llamar({"model": config.obligatorio("OLLAMA_MODEL"), "prompt": prompt, "stream": False, "think": False,
                 "keep_alive": keep_alive,
                 "options": {"num_ctx": config.OLLAMA_NUM_CTX, "temperature": 0.3}})
    texto = re.sub(r"<think>.*?</think>", "", r.get("response", ""), flags=re.S).strip()
    if not texto:
        raise config.ErrorBamboo("Ollama devolvió una respuesta vacía.")
    return texto


def _prompt(nombre: str, idioma: str = "es", **valores) -> str:
    """Se lee del disco cada vez, para poder editar los prompts sin reiniciar nada. El del español es 'nombre.txt'
    y el del inglés 'nombre.en.txt': mismas reglas, escritas en el idioma en que se pide el resumen."""
    sufijo = "" if idioma == "es" else f".{idioma}"
    texto = (config.PROMPTS_DIR / f"{nombre}{sufijo}.txt").read_text(encoding="utf-8")
    for clave, v in valores.items():
        texto = texto.replace("{{" + clave + "}}", v)
    return texto


def descargar_modelo() -> None:
    """Saca el modelo de la GPU. Si Ollama no responde no hay nada que liberar."""
    try:
        _llamar({"model": config.OLLAMA_MODEL, "keep_alive": 0})
    except config.ErrorBamboo:
        pass


def liberar_gpu() -> None:
    """Descarga cualquier modelo que Ollama tenga cargado, para dejar la VRAM a la transcripción."""
    try:
        with urllib.request.urlopen(f"{config.OLLAMA_URL}/api/ps", timeout=10) as r:
            cargados = json.load(r).get("models", [])
        for m in cargados:
            _llamar({"model": m["name"], "keep_alive": 0})
    except (OSError, config.ErrorBamboo):
        pass  # sin Ollama no hay nada cargado


def quitar_secciones_vacias(md: str) -> str:
    """Los modelos pequeños rellenan a veces las secciones vacías pese al prompt."""
    secciones = re.split(r"(?m)^(?=## )", md)
    def vacia(seccion: str) -> bool:
        cuerpo = seccion.partition("\n")[2].strip(" \n*_()-.")
        # estricto a propósito: nunca debe comerse un aviso real que empiece por "No..."
        entre_parentesis = re.fullmatch(r"[*_]*\([^\n]*\)[*_.]*", seccion.partition("\n")[2].strip(" \n-"))
        return seccion.startswith("## ") and bool(
            not cuerpo or entre_parentesis
            or re.fullmatch(r"(?i)(no|nothing) [^\n]*\b(transcripción|transcript|transcription)\b[^\n]*", cuerpo))
    return "".join(s for s in secciones if not vacia(s)).strip()


def _vocabulario(vocabulario: str, idioma: str) -> str:
    with i18n.como(idioma):
        return vocabulario.strip() or i18n.t("(ninguno indicado)")


def _lista_de_temas(temas: list[str], idioma: str) -> str:
    """Las notas candidatas, una por línea y numeradas desde 1 (Gemini contesta con esos números)."""
    with i18n.como(idioma):
        return "\n".join(f"{n}. {t}" for n, t in enumerate(temas, 1)) or i18n.t("(ninguna)")


def con_gemini(segmentos: list[dict], hablantes: dict, asignatura: str, vocabulario: str, ajustes: dict,
               idioma: str = "es", temas: list[str] | None = None) -> dict:
    """Corrección, título y resumen en una sola petición (gasta una del cupo). Frase a frase, con su id, para poder
    devolver cada corrección a su sitio. Las reglas del resumen son las mismas de prompts/resumen.txt."""
    lineas = (f"#{s['id']} [{mmss(s['inicio_s'])}] {_quien(hablantes[s['hablante_id']], idioma)}: {s['texto']}"
              for s in segmentos)
    prompt = _prompt("gemini", idioma, asignatura=asignatura, temas=_lista_de_temas(temas or [], idioma)) + "\n" + _prompt(
        "resumen", idioma, vocabulario=_vocabulario(vocabulario, idioma), transcripcion="\n".join(lineas))
    r = gemini.generar(prompt, ajustes)
    return {**r, "resumen": quitar_secciones_vacias(r["resumen"]), "titulo": limpiar_titulo(r["titulo"], idioma)}


def resumir(lineas: list[str], vocabulario: str = "", idioma: str = "es") -> str:
    """'vocabulario': términos de la asignatura, para que el modelo reconozca los que Whisper escribió mal."""
    vocabulario = _vocabulario(vocabulario, idioma)
    fijo = len(_prompt("resumen", idioma, vocabulario=vocabulario)) // CARACTERES_POR_TOKEN
    presupuesto = config.OLLAMA_NUM_CTX - RESERVA_SALIDA_TOKENS - fijo
    partes = [_generar(_prompt("resumen", idioma, vocabulario=vocabulario, transcripcion=trozo), "2m")
              for trozo in trocear(lineas, presupuesto)]
    while len(partes) > 1:
        grupos = trocear_partes(partes, presupuesto)
        partes = [_generar(_prompt("unir", idioma, resumenes="\n\n---\n\n".join(g)), "2m") if len(g) > 1
                  else g[0] for g in grupos]
    return quitar_secciones_vacias(partes[0])


def trocear_partes(partes: list[str], presupuesto_tokens: int) -> list[list[str]]:
    """Agrupa resúmenes parciales; cada grupo lleva al menos dos para que la unión siempre avance."""
    maximo = presupuesto_tokens * CARACTERES_POR_TOKEN
    grupos: list[list[str]] = [[]]
    for parte in partes:
        if len(grupos[-1]) >= 2 and sum(map(len, grupos[-1])) + len(parte) > maximo:
            grupos.append([])
        grupos[-1].append(parte)
    return grupos


def limpiar_titulo(texto: str, idioma: str = "es") -> str:
    primera = next((l for l in texto.splitlines() if l.strip()), "")
    palabras = primera.strip().lstrip("# ").strip("\"'«»“”*. ").split()
    palabras = palabras[:8]
    while len(palabras) > 1 and palabras[-1].lower() in CONECTORES[idioma]:  # que el recorte no deje "... para"
        palabras.pop()
    return " ".join(palabras).rstrip(".,;:")


def titulo(resumen_md: str, idioma: str = "es") -> str:
    return limpiar_titulo(_generar(_prompt("titulo", idioma, resumenes=resumen_md), 0), idioma)

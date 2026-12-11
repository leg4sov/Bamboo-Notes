"""Corrección y resumen con la API de Google Gemini, opcional: clave principal, de respaldo y, si no, Ollama (pipeline.py).

La clave viaja siempre en una cabecera, nunca en la dirección, y ningún mensaje de error la puede llevar.
"""

import http.client
import json
import time
import urllib.error
import urllib.request

from bamboo import config

BASE = "https://generativelanguage.googleapis.com/v1beta"
CLAVES = {"gemini_clave_1": "principal", "gemini_clave_2": "de respaldo"}  # en el orden en que se prueban
REINTENTAR = (429, 500, 502, 503, 504)  # sin cupo o Google saturado: a veces se pasa solo
ESPERAS_S = (10, 30)
TIEMPO_MAXIMO_S = 600  # corrige y resume una clase entera de una vez
TIEMPO_LISTA_S = 30    # "Probar": la web está esperando
BLOQUEOS = ("SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII")
_CORRECCION = {"type": "object", "required": ["id", "texto"],
               "properties": {"id": {"type": "integer"}, "texto": {"type": "string"}}}


def _enteros(*campos: str) -> dict:
    return {"type": "object", "required": list(campos), "properties": {c: {"type": "integer"} for c in campos}}


ESQUEMA = {"type": "object", "required": ["correcciones", "cambios_voz", "mover", "titulo", "resumen", "temas"],
           "properties": {"correcciones": {"type": "array", "items": _CORRECCION},
                          "cambios_voz": {"type": "array", "items": _enteros("id", "voz_de")},
                          "mover": {"type": "array", "items": _enteros("id", "palabras", "a")},
                          "titulo": {"type": "string"}, "resumen": {"type": "string"},
                          "temas": {"type": "array", "items": {"type": "integer"}}}}


class Fallo(config.ErrorBamboo):
    """'otra_clave' dice si merece la pena probar con la siguiente."""

    def __init__(self, mensaje: str, otra_clave: bool = True):
        super().__init__(mensaje)
        self.otra_clave = otra_clave


def _llamar_gemini(ruta: str, clave: str, cuerpo: dict | None = None) -> dict:
    """La única función que habla con internet (las pruebas la sustituyen)."""
    peticion = urllib.request.Request(f"{BASE}/{ruta}", data=json.dumps(cuerpo).encode() if cuerpo else None,
                                      headers={"x-goog-api-key": clave, "Content-Type": "application/json"})
    with urllib.request.urlopen(peticion, timeout=TIEMPO_MAXIMO_S if cuerpo else TIEMPO_LISTA_S) as respuesta:
        return json.load(respuesta)


def _detalle(error: urllib.error.HTTPError, clave: str) -> str:
    """Lo que explica Google ("API key not valid"...), recortado y sin la clave aunque la repitiera."""
    try:
        texto = json.load(error)["error"]["message"]
        return " ".join(str(texto).replace(clave, "…").split())[:200]
    except Exception:
        return "sin detalles"


def _pedir(ruta: str, clave: str, cuerpo: dict | None = None, esperas: tuple = ()) -> dict:
    """Una petición, con reintentos si Google está saturado. Cualquier fallo sale como Fallo."""
    for espera in (*esperas, None):
        try:
            return _llamar_gemini(ruta, clave, cuerpo)
        except urllib.error.HTTPError as e:
            if e.code in REINTENTAR and espera:
                time.sleep(espera)
                continue
            if e.code == 404 and cuerpo:  # el modelo ya no existe: con otra clave pasaría lo mismo
                raise Fallo("el modelo elegido ya no existe: pulsa Probar en Ajustes y elige otro", otra_clave=False) from None
            raise Fallo(f"error {e.code} de Google: {_detalle(e, clave)}") from None
        except TimeoutError:
            raise Fallo("Google tardó demasiado en responder") from None
        except (OSError, http.client.HTTPException):
            raise Fallo("no hay conexión con Google") from None
        except Exception as e:  # solo el tipo: el texto de la excepción podría llevar la clave
            raise Fallo(f"fallo inesperado ({type(e).__name__})") from None


def modelos(clave: str) -> list[str]:
    """Los modelos con los que esa clave puede generar texto. Pedirlos prueba la clave sin gastar cupo de resúmenes."""
    r = _pedir("models?pageSize=1000", clave)
    try:
        nombres = [m["name"].removeprefix("models/") for m in r["models"]
                   if "generateContent" in m.get("supportedGenerationMethods", [])]
    except (KeyError, TypeError, AttributeError):
        raise Fallo("Google devolvió una lista de modelos que no se entiende") from None
    return [n for n in nombres if "tts" not in n and "image" not in n]


def modelo_por_defecto(nombres: list[str]) -> str:
    """El alias del último Flash (no caduca); si no está, el primer Flash que no sea Lite."""
    if "gemini-flash-latest" in nombres:
        return "gemini-flash-latest"
    return next((n for n in nombres if "flash" in n and "lite" not in n), nombres[0] if nombres else "")


def _lista(datos: dict, clave: str) -> list:
    valor = datos.get(clave)
    return [x for x in valor if isinstance(x, dict)] if isinstance(valor, list) else []


def _json(prompt: str, clave: str, modelo: str, esquema: dict, cortada: str) -> tuple[dict, str]:
    """Una petición con respuesta en JSON según 'esquema'. Devuelve los datos y el modelo que contestó. 'cortada' es el
    mensaje (con un {} para el motivo) si Google no termina: una respuesta cortada a medias no se acepta."""
    r = _pedir(f"models/{modelo}:generateContent", clave, {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": esquema}}, ESPERAS_S)
    try:
        bloqueo = r.get("promptFeedback", {}).get("blockReason")
        if bloqueo:
            raise Fallo(f"Google bloqueó el texto ({bloqueo})", otra_clave=False)
        candidato = r["candidates"][0]
        fin = candidato.get("finishReason")
        if fin != "STOP":
            raise Fallo(cortada.format(fin), otra_clave=fin not in BLOQUEOS)
        datos = json.loads("".join(p.get("text", "") for p in candidato["content"]["parts"] if not p.get("thought")))
        if not isinstance(datos, dict):
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise Fallo("Google devolvió una respuesta que no se entiende") from None
    return datos, str(r.get("modelVersion") or modelo)[:80]


def _generar(prompt: str, clave: str, modelo: str) -> dict:
    datos, usado = _json(prompt, clave, modelo, ESQUEMA, "Google no terminó el resumen ({})")
    try:
        titulo, resumen, correcciones = datos["titulo"].strip(), datos["resumen"].strip(), datos["correcciones"]
        if not resumen or not isinstance(correcciones, list):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Fallo("Google devolvió una respuesta que no se entiende") from None
    # Las listas de voces se leen sueltas: una mal formada no tira un buen resumen (speakers las valida entrada a entrada).
    return {"titulo": titulo, "resumen": resumen, "correcciones": correcciones,
            "cambios_voz": _lista(datos, "cambios_voz"), "mover": _lista(datos, "mover"),
            "temas": datos["temas"] if isinstance(datos.get("temas"), list) else None,  # None: Gemini no contestó
            "modelo": usado}


def _probar_claves(ajustes: dict, pedir) -> dict:
    """'pedir(clave, modelo)' con cada clave guardada, en orden, hasta que una pueda. Si ninguna, Fallo con cada porqué."""
    claves = [(nombre, ajustes[c]) for c, nombre in CLAVES.items() if ajustes.get(c)]
    if not claves:
        raise Fallo("no hay ninguna clave guardada en Ajustes")
    if not ajustes.get("gemini_modelo"):
        raise Fallo("no hay modelo elegido: pulsa Probar en Ajustes")
    motivos = []
    for nombre, clave in claves:
        try:
            return pedir(clave, ajustes["gemini_modelo"])
        except Fallo as e:
            motivos.append(f"clave {nombre}: {e}")
            print(f"Gemini, {motivos[-1]}", flush=True)
            if not e.otra_clave:
                break
    raise Fallo("; ".join(motivos))


def generar(prompt: str, ajustes: dict) -> dict:
    """{titulo, resumen, correcciones, cambios_voz, mover, temas, modelo}, probando las claves en orden. Si ninguna puede, Fallo con cada porqué."""
    return _probar_claves(ajustes, lambda clave, modelo: _generar(prompt, clave, modelo))


def generar_json(prompt: str, ajustes: dict, esquema: dict, cortada: str) -> dict:
    """Una respuesta libre en JSON según 'esquema' (el PDF de un tema, su prompt de tutor), con las mismas claves y reintentos.
    Lleva además "modelo". Quien llama comprueba que los campos que pidió vengan y sean del tipo que espera."""
    def pedir(clave, modelo):
        datos, usado = _json(prompt, clave, modelo, esquema, cortada)
        return {**datos, "modelo": usado}
    return _probar_claves(ajustes, pedir)

"""Lógica de hablantes. Funciones puras: reciben listas y devuelven listas, sin base de datos ni GPU."""

import re
import unicodedata
from itertools import groupby

from bamboo.config import MAX_TEXTO, PALETA
from bamboo import i18n

DESCONOCIDO = "DESCONOCIDO"
PLEGAR_SI_TURNO_MENOS_DE_S = 20
AVISO_TURNO_DESDE_S = 20
AVISO_TOTAL_MAS_DE_S = 60
MUESTRA_N_FRAGMENTOS = 3  # los que suenan cada vez (el mismo número está en grabacion.js y grabacion.html)
MUESTRA_MAX_FRAGMENTOS = 12
HOLGURA_CORRECCION = 4  # caracteres
# Voz por palabra: un tramo de una sola palabra tan corto no es un cambio de voz, y el corte se lleva a la
# puntuación que haya a esta distancia (los tiempos de las palabras no son exactos).
TRAMO_CORTO_PALABRAS = 2
TRAMO_CORTO_S = 0.6
AJUSTE_CORTE_PALABRAS = 3
# Bucles de Whisper: la misma frase corta tantas veces, con poca pausa entre una vez y la siguiente.
BUCLE_SEGUIDAS_DESDE = 3
BUCLE_SALTEADAS_DESDE = 4  # con otras frases en medio hace falta una más, que un diálogo real repite hasta 3
BUCLE_MAX_PALABRAS = 6
BUCLE_PAUSA_S = 15


def _voz_de_cada(palabras: list[dict]) -> list[str]:
    """La voz de cada palabra. La que no tiene hereda la anterior (las primeras, la primera que se sepa)."""
    actual = next((p["speaker"] for p in palabras if p.get("speaker")), DESCONOCIDO)
    voces = []
    for p in palabras:
        actual = p.get("speaker") or actual
        voces.append(actual)
    return voces


def _cortes(voces: list[str]) -> list[int]:
    """Posiciones en las que cambia la voz."""
    return [i for i in range(1, len(voces)) if voces[i] != voces[i - 1]]


def _con_tiempo(palabras: list[dict]) -> list[dict]:
    return [p for p in palabras if "start" in p and "end" in p]  # whisperx deja sin alinear p. ej. las cifras


def _sin_tramos_cortos(palabras: list[dict], voces: list[str]) -> list[str]:
    """Un tramo cortísimo pasa a la voz anterior (si es el primero, a la siguiente)."""
    while True:
        limites = [0, *_cortes(voces), len(voces)]
        for i, j in zip(limites, limites[1:]):
            tiempos = _con_tiempo(palabras[i:j])
            dura = tiempos[-1]["end"] - tiempos[0]["start"] if tiempos else 0
            if len(limites) > 2 and j - i < TRAMO_CORTO_PALABRAS and dura < TRAMO_CORTO_S:
                voces = voces[:i] + [voces[i - 1] if i else voces[j]] * (j - i) + voces[j:]
                break  # han cambiado los tramos: se miran otra vez
        else:
            return voces


def _frontera(palabras: list[dict], i: int) -> bool:
    """¿Entre la palabra i-1 y la i acaba o empieza una frase?"""
    return (palabras[i - 1]["word"].strip().rstrip("\"'»”)").endswith((".", "?", "!", "…"))
            or palabras[i]["word"].strip().lstrip("\"'«“(").startswith(("¿", "¡")))


def _ajustar_cortes(palabras: list[dict], cortes: list[int]) -> list[int]:
    """Cada corte, a la frontera de puntuación más cercana, sin llegar a los cortes vecinos."""
    ajustados: list[int] = []
    for n, corte in enumerate(cortes):
        desde = max(ajustados[-1] + 1 if ajustados else 1, corte - AJUSTE_CORTE_PALABRAS)
        hasta = min(cortes[n + 1] - 1 if n + 1 < len(cortes) else len(palabras) - 1, corte + AJUSTE_CORTE_PALABRAS)
        cerca = [i for i in range(desde, hasta + 1) if _frontera(palabras, i)]
        ajustados.append(min(cerca, key=lambda i: abs(i - corte), default=corte))
    return ajustados


def _frase(inicio: float, fin: float, texto: str, hablante: str) -> dict:
    return {"inicio": round(float(inicio), 2), "fin": round(float(fin), 2), "texto": texto, "hablante": hablante}


def partir_por_voz(segmentos: list[dict]) -> list[dict]:
    """De los segmentos de whisperx a frases de una sola voz.

    whisperx da una voz a cada frase aunque dentro hablen dos; sus palabras sí llevan cada una la suya.
    """
    frases = []
    for s in segmentos:
        texto = s["text"].strip()
        if not texto:
            continue
        palabras = [p for p in s.get("words", []) if p.get("word", "").strip()]
        if not palabras:  # idioma sin modelo de alineado: la frase entera
            frases.append(_frase(s["start"], s["end"], texto, s.get("speaker", DESCONOCIDO)))
            continue
        voces = _sin_tramos_cortos(palabras, _voz_de_cada(palabras))
        cortes = _cortes(voces)
        voz_de_tramo = [voces[i] for i in (0, *cortes)]
        limites = [0, *_ajustar_cortes(palabras, cortes), len(palabras)]
        for voz, i, j in zip(voz_de_tramo, limites, limites[1:]):
            tiempos = _con_tiempo(palabras[i:j])
            frases.append(_frase(tiempos[0]["start"] if tiempos else s["start"],
                                 tiempos[-1]["end"] if tiempos else s["end"],
                                 " ".join(p["word"].strip() for p in palabras[i:j]) if cortes else texto, voz))
    return frases


def _palabras(texto: str) -> list[str]:
    """Solo las palabras, en minúsculas y sin acentos: "¡Gracias por ver el vídeo!" → gracias por ver el video."""
    sin_acentos = "".join(c for c in unicodedata.normalize("NFKD", texto.lower()) if not unicodedata.combining(c))
    return re.findall(r"\w+", sin_acentos)


def _frases(*textos: str) -> set[str]:
    return {" ".join(_palabras(t)) for t in textos}


# Lo que Whisper "oye" en el ruido. Frase entera, nunca un trozo: "Gracias, mañana hay examen" no es ruido.
NUNCA_SON_CLASE = _frases("Gracias por ver el video.")  # se quitan diga quien diga pyannote que es
RUIDO_SI_NO_HAY_VOZ = _frases("Gracias.", "Subtítulos realizados por la comunidad de Amara.org", "Suscríbete.")
CONECTORES_SUELTOS = {"y", "e", "o", "eh", "em", "mm", "mmm"}


def _es_repeticion(palabras: list[str]) -> bool:
    """Una o dos palabras repetidas y nada más: "y y y", "y ahora y ahora"."""
    return any(len(palabras) >= 2 * n and len(palabras) % n == 0 and palabras == palabras[:n] * (len(palabras) // n)
               for n in (1, 2))


def clasificar_ruido(texto: str, etiqueta: str) -> str | None:
    """'quitar' (alucinación segura), 'dudosa' (pyannote no oyó a nadie) o None (frase normal).

    De una voz real solo se quita lo que seguro que no es clase: "No, no, no." o "Gracias." se quedan.
    """
    palabras = _palabras(texto)
    sin_voz = etiqueta == DESCONOCIDO
    frase = " ".join(palabras)
    if not palabras or frase in NUNCA_SON_CLASE or (
            _es_repeticion(palabras) and (sin_voz or set(palabras) <= CONECTORES_SUELTOS)):
        return "quitar"
    if sin_voz:
        return "quitar" if frase in RUIDO_SI_NO_HAY_VOZ else "dudosa"
    return None


def filtrar_ruido(segmentos: list[dict]) -> list[dict]:
    """Sin las alucinaciones seguras y con 'dudosa' puesta en el resto. 'hablante' es la etiqueta de la voz."""
    clases = ((s, clasificar_ruido(s["texto"], s["hablante"])) for s in segmentos)
    return [{**s, "dudosa": int(c == "dudosa")} for s, c in clases if c != "quitar"]


def quitar_bucles(segmentos: list[dict]) -> list[dict]:
    """Whisper a veces repite en bucle una frase corta ("¿Y el verde?" nueve veces), incluso cambiando de voz.

    Queda solo la primera de: 3 o más seguidas (y dura hasta el final de la racha; dos pueden ser un diálogo real),
    o 4 o más aunque haya otras frases en medio, que no se tocan.
    """
    cadenas: list[list[int]] = []  # posiciones de una misma frase, cada una poco después de la anterior
    abiertas: dict[str, list[int]] = {}
    for i, s in enumerate(segmentos):
        palabras = _palabras(s["texto"])
        if not 0 < len(palabras) <= BUCLE_MAX_PALABRAS:
            continue
        frase = " ".join(palabras)
        cadena = abiertas.get(frase)
        if cadena and s["inicio_s"] - segmentos[cadena[-1]]["fin_s"] < BUCLE_PAUSA_S:
            cadena.append(i)
        else:
            abiertas[frase] = cadena = [i]
            cadenas.append(cadena)
    fuera: set[int] = set()
    fines: dict[int, float] = {}
    for cadena in cadenas:
        if len(cadena) >= BUCLE_SALTEADAS_DESDE:
            fuera.update(cadena[1:])
        for _, grupo in groupby(enumerate(cadena), key=lambda par: par[1] - par[0]):  # posiciones consecutivas
            racha = [i for _, i in grupo]
            if len(racha) >= BUCLE_SEGUIDAS_DESDE:
                fuera.update(racha[1:])
                fines[racha[0]] = max(segmentos[i]["fin_s"] for i in racha)
    return [{**s, "fin_s": fines[i]} if i in fines else s for i, s in enumerate(segmentos) if i not in fuera]


def limpiar_transcripcion(segmentos: list[dict]) -> list[dict]:
    """Todo el filtro automático: primero los bucles y luego el ruido."""
    return filtrar_ruido(quitar_bucles(segmentos))


def fiables(segmentos: list[dict]) -> list[dict]:
    """Las frases que van al resumen y a las notas."""
    return [s for s in segmentos if not s.get("dudosa")]


def rango_hablantes(n_personas: int | None) -> tuple[int | None, int | None]:
    """Mínimo y máximo de voces para pyannote: el número del usuario es solo aproximado."""
    if n_personas is None:
        return None, None
    return max(1, n_personas - 1), n_personas + 1


def tiempo_por_hablante(segmentos: list[dict], clave: str = "hablante_id") -> dict:
    total: dict = {}
    for s in segmentos:
        total[s[clave]] = total.get(s[clave], 0.0) + s["fin_s"] - s["inicio_s"]
    return total


def construir_hablantes(segmentos: list[dict]) -> list[dict]:
    """El que más habla es el profesor; el resto, alumnos numerados por tiempo hablado."""
    tiempos = tiempo_por_hablante(segmentos, "hablante")
    etiquetas = sorted((e for e in tiempos if e != DESCONOCIDO), key=lambda e: -tiempos[e])
    hablantes = []
    for i, etiqueta in enumerate(etiquetas):
        nombre, rol = (i18n.t("Profesor"), "profesor") if i == 0 else (i18n.t("Hablante {}", i + 1), "alumno")
        hablantes.append({"etiqueta": etiqueta, "nombre": nombre, "rol": rol})
    if DESCONOCIDO in tiempos:
        hablantes.append({"etiqueta": DESCONOCIDO, "nombre": i18n.t("Desconocido"), "rol": "otro"})
    for i, h in enumerate(hablantes):
        h["color"] = PALETA[i % len(PALETA)]
    return hablantes


def tono(hablante: dict) -> str:
    """Color con el que se pinta una voz: el elegido a mano; si no, bambú para el profesor y el suyo para el resto."""
    if hablante["color_elegido"]:
        return hablante["color_elegido"]
    return "bambu" if hablante["rol"] == "profesor" else hablante["color"]


def agrupar_turnos(segmentos: list[dict]) -> list[dict]:
    """Une los segmentos seguidos del mismo hablante en un turno. Las frases dudosas van en turnos aparte."""
    turnos: list[dict] = []
    for s in segmentos:
        dudosa = bool(s.get("dudosa"))
        if not turnos or (turnos[-1]["hablante_id"], turnos[-1]["dudosa"]) != (s["hablante_id"], dudosa):
            turnos.append({"hablante_id": s["hablante_id"], "dudosa": dudosa, "inicio_s": s["inicio_s"],
                           "segmentos": []})
        turno = turnos[-1]
        turno["segmentos"].append(s)
        turno["fin_s"] = s["fin_s"]
        turno["duracion_s"] = turno["fin_s"] - turno["inicio_s"]
    return turnos


def marcar_plegado(turnos: list[dict], roles: dict) -> list[dict]:
    """Las intervenciones cortas de quien no es el profesor salen plegadas; lo que puede ser ruido, siempre."""
    return [{**t, "plegado": t.get("dudosa", False) or (
                roles[t["hablante_id"]] != "profesor" and t["duracion_s"] < PLEGAR_SI_TURNO_MENOS_DE_S)}
            for t in turnos]


def sugerir_union(turnos: list[dict], roles: dict, descartadas: set = frozenset()) -> list:
    """Voces que hablan tanto que quizá sean el profesor partido en dos. 'descartadas': ya se dijo que no."""
    total: dict = {}
    largo = set()
    for t in turnos:
        h = t["hablante_id"]
        if roles[h] == "profesor" or h in descartadas:
            continue
        total[h] = total.get(h, 0.0) + t["duracion_s"]
        if t["duracion_s"] >= AVISO_TURNO_DESDE_S:
            largo.add(h)
    return [h for h in total if h in largo or total[h] > AVISO_TOTAL_MAS_DE_S]


def fragmentos_muestra(segmentos: list[dict], hablante_id) -> list[dict]:
    """Fragmentos para escuchar una voz, en tandas de MUESTRA_N_FRAGMENTOS: "▶ Muestra" pone una y "Otra muestra" la
    siguiente.

    Primero los de más palabras distintas: lo que más segundos dura suele ser silencio o un bucle. Las frases dudosas
    solo salen si la voz no tiene otras. Dentro de cada tanda, en el orden de la clase.
    """
    suyos = [s for s in segmentos if s["hablante_id"] == hablante_id]
    suyos = [s for s in suyos if not s.get("dudosa")] or suyos
    mejores = sorted(suyos, key=lambda s: (len(set(_palabras(s["texto"]))), s["fin_s"] - s["inicio_s"]),
                     reverse=True)[:MUESTRA_MAX_FRAGMENTOS]
    n = MUESTRA_N_FRAGMENTOS
    return [s for i in range(0, len(mejores), n) for s in sorted(mejores[i:i + n], key=lambda s: s["inicio_s"])]


def correcciones_validas(segmentos: list[dict], propuestas: list) -> dict[int, str]:
    """De lo que propone Gemini, {id: texto nuevo} que se puede aplicar.

    Solo frases que se le enviaron y no se hayan corregido a mano, y solo cambios que parezcan arreglar palabras: si
    la longitud se va a menos de la mitad o a más del doble (con un margen para las muy cortas), no se acepta.
    """
    enviadas = {s["id"]: s for s in segmentos}
    buenas: dict[int, str] = {}
    for p in propuestas:
        try:
            id_, texto = int(p["id"]), " ".join(p["texto"].split())
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        original = enviadas.get(id_)
        if id_ in buenas or not original or original.get("corregida") == "mano":
            continue
        antes = original.get("texto_whisper") or original["texto"]  # que no se aleje un poco más en cada pasada
        if texto and texto != original["texto"] and len(texto) <= MAX_TEXTO and \
                len(antes) / 2 - HOLGURA_CORRECCION <= len(texto) <= len(antes) * 2 + HOLGURA_CORRECCION:
            buenas[id_] = texto
    return buenas


# Límites de lo que Gemini puede cambiar de voz: solo remiendos en el cambio de turno, nunca reorganizar la clase.
MAX_PALABRAS_VOZ, MAX_DURACION_VOZ_S = 8, 4.0
MAX_PALABRAS_MOVER, MAX_HUECO_S = 4, 3.0


def _al_lado(todos: list[dict], pos: dict, id_: int, otro: int) -> str | None:
    """'antes' o 'despues' si 'otro' es la frase de justo al lado de 'id_' en toda la grabación (una dudosa de por medio
    las separa: Gemini no la vio) y casi sin hueco entre las dos. Si no, None."""
    if id_ not in pos or otro not in pos:
        return None
    a, b = todos[pos[id_]], todos[pos[otro]]
    if a.get("dudosa") or b.get("dudosa"):
        return None
    if pos[otro] == pos[id_] - 1 and a["inicio_s"] - b["fin_s"] <= MAX_HUECO_S:
        return "antes"
    if pos[otro] == pos[id_] + 1 and b["inicio_s"] - a["fin_s"] <= MAX_HUECO_S:
        return "despues"
    return None


def _enteros(p: dict, *campos: str) -> list[int] | None:
    try:
        return [int(p[c]) for c in campos]
    except (KeyError, TypeError, ValueError):
        return None


def voces_validas(todos: list[dict], propuestas: list, excluir: set = frozenset()) -> dict[int, int]:
    """{id de frase: voz nueva} que se puede aplicar. 'todos': todas las frases de la grabación, en orden.

    Solo frases cortas, pegadas a la de al lado y que tomen su voz (nunca se crean voces). No se tocan las que ya
    cambió alguien (tú o Gemini en otra pasada) ni las corregidas a mano. Y una frase que cede su voz no cambia a la vez."""
    pos = {s["id"]: i for i, s in enumerate(todos)}
    nuevas: dict[int, int] = {}
    donantes: set = set()
    for p in propuestas:
        ids = _enteros(p, "id", "voz_de") if isinstance(p, dict) else None
        if not ids or ids[0] not in pos or ids[0] in nuevas or ids[0] in donantes or ids[1] in nuevas \
                or ids[0] in excluir:
            continue
        s = todos[pos[ids[0]]]
        if s.get("corregida") == "mano" or s.get("voz_a_mano") or s.get("hablante_whisper") is not None:
            continue
        if len(s["texto"].split()) > MAX_PALABRAS_VOZ or s["fin_s"] - s["inicio_s"] >= MAX_DURACION_VOZ_S:
            continue
        if not _al_lado(todos, pos, ids[0], ids[1]) or todos[pos[ids[1]]]["hablante_id"] == s["hablante_id"]:
            continue
        nuevas[ids[0]] = todos[pos[ids[1]]]["hablante_id"]
        donantes.add(ids[1])
    return nuevas


def movimientos_validos(todos: list[dict], propuestas: list, ocupadas: set = frozenset()) -> dict[int, tuple]:
    """{id de frase: (texto nuevo, id de la otra frase)}, con las dos frases de cada movimiento.

    De 1 a 4 palabras entre frases vecinas de distinta voz; la de origen se queda con alguna palabra. Las primeras
    palabras van al final de la frase de antes y las últimas al principio de la de después. No se tocan los tiempos."""
    pos = {s["id"]: i for i, s in enumerate(todos)}
    hechos: dict[int, tuple] = {}
    for p in propuestas:
        ids = _enteros(p, "id", "palabras", "a") if isinstance(p, dict) else None
        if not ids:
            continue
        id_, n, a = ids
        if id_ not in pos or a not in pos or {id_, a} & (hechos.keys() | ocupadas):
            continue
        origen, destino = todos[pos[id_]], todos[pos[a]]
        if any(x.get("corregida") == "mano" or x.get("voz_a_mano") or x.get("movida_con") is not None
               for x in (origen, destino)):
            continue
        lado, palabras = _al_lado(todos, pos, id_, a), origen["texto"].split()
        if not lado or origen["hablante_id"] == destino["hablante_id"] or not 1 <= n <= MAX_PALABRAS_MOVER \
                or n >= len(palabras):
            continue
        if lado == "antes":
            resto, texto = palabras[n:], destino["texto"].split() + palabras[:n]
        else:
            resto, texto = palabras[:-n], palabras[-n:] + destino["texto"].split()
        if len(" ".join(texto)) <= MAX_TEXTO:
            hechos[id_], hechos[a] = (" ".join(resto), a), (" ".join(texto), id_)
    return hechos


def anotar(segmentos: list[dict], voces: dict) -> None:
    """Añade a cada frase lo que se puede deshacer ('texto_original', 'voz_original') y la 'marca' de lo que cambió
    Gemini. Frase, texto y voz de antes, si todavía existen."""
    por_id = {s["id"]: s for s in segmentos}
    for s in segmentos:
        par = por_id.get(s.get("movida_con"))
        original, voz = s.get("texto_whisper"), s.get("hablante_whisper")
        cambiado = original is not None and original != s["texto"]
        # Si el otro lado de un movimiento se editó a mano, deshacer este texto repetiría palabras.
        s["texto_original"] = original if cambiado and not (par and par.get("corregida") == "mano") else None
        s["voz_original"] = voces[voz]["nombre"] if voz in voces and voz != s["hablante_id"] else None
        s["marca"] = " · ".join(filter(None, [
            cambiado and s.get("corregida") == "gemini" and f"Corregida por Gemini. Original: {original}",
            s["voz_original"] and not s.get("voz_a_mano") and f"Voz cambiada por Gemini; antes: {s['voz_original']}"]))


def mmss(segundos: float) -> str:
    s = int(segundos)
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"

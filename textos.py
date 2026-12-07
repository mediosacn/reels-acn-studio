# -*- coding: utf-8 -*-
"""
textos.py — Genera título, descripción y hashtags para cada reel
a partir de la transcripción del propio corte. Sin servicios externos:
plantillas en español + palabras clave extraídas del texto.
"""
import re
import unicodedata
from collections import Counter

# Palabras que no sirven como palabra clave (español)
STOPWORDS = set("""
el la los las un una unos unas de del al a en con por para que es se su sus
lo le les me te nos mi tu este esta estos estas esto eso esa ese como mas
pero y o e ni si no ya muy hay fue son ser han has he cuando donde quien
tambien porque sobre entre hasta desde durante sin sobre tras ante bajo
esto esta estan estaba estamos tienen tiene tener puede pueden hace hacer
dijo dice dicen dia hoy ano anos senor senora entonces bueno pues nada
todo toda todos todas otro otra otros otras mismo misma vez veces cosa
cosas parte lugar momento forma caso casos vida gente personas persona
quiero quieres quiere queremos quieren va van voy vas vamos ir hace
mucho mucha muchos muchas poco poca bien mal mejor peor gran grande
primero primera segundo luego despues antes ahora siempre nunca jamas
aqui alli ahi alla cada cual cuales quien quienes cuyo cuya
""".split())

HASHTAGS_GENERALES = ["#Reels", "#Viral", "#ParaTi", "#RepublicaDominicana", "#FYP"]


def _limpiar(texto):
    return re.sub(r"\s+", " ", (texto or "")).strip()


def _sin_acentos(s):
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if unicodedata.category(c) != "Mn")


def palabras_clave(texto, maximo=8):
    """Extrae las palabras clave más repetidas y significativas del texto."""
    palabras = re.findall(r"[a-záéíóúñü]{4,}", (texto or "").lower())
    limpias = [p for p in palabras if _sin_acentos(p) not in STOPWORDS]
    frecuentes = Counter(limpias)
    # Prioriza frecuencia; en empate, la que apareció primero
    orden_primera = {}
    for i, p in enumerate(limpias):
        orden_primera.setdefault(p, i)
    ordenadas = sorted(frecuentes.items(),
                       key=lambda kv: (-kv[1], orden_primera[kv[0]]))
    return [p for p, _ in ordenadas[:maximo]]


def _frases(texto):
    """Divide la transcripción en frases."""
    texto = _limpiar(texto)
    if not texto:
        return []
    partes = re.split(r"(?<=[.!?…])\s+", texto)
    return [p.strip() for p in partes if len(p.strip()) > 3]


def _titulo_desde_frase(frase):
    frase = _limpiar(frase).strip(" .")
    if len(frase) > 80:
        frase = frase[:77].rsplit(" ", 1)[0] + "…"
    if frase:
        frase = frase[0].upper() + frase[1:]
    return frase


def generar_textos(texto_clip, nombre_proyecto="", indice=1, medio=None):
    """
    Devuelve dict con titulo, descripcion y hashtags (lista) para un reel.
    texto_clip: transcripción del corte. nombre_proyecto: respaldo si no hay texto.
    medio: si el proyecto lleva marca de un medio, la descripción lo
    nombra y su hashtag propio cierra la lista como QUINTO hashtag
    (regla de José: 5 hashtags, el quinto es el del propio medio).
    """
    frases = _frases(texto_clip)
    claves = palabras_clave(texto_clip)

    # --- Título: la frase más «fuerte» (con !, ? o palabra clave repetida) ---
    frase_titulo = ""
    if frases:
        def fuerza(f):
            s = 0
            if "!" in f or "¡" in f:
                s += 3
            if "?" in f or "¿" in f:
                s += 2
            low = f.lower()
            s += sum(1 for c in claves[:4] if c in low)
            if 25 <= len(f) <= 90:
                s += 1
            return s
        frase_titulo = max(frases, key=fuerza)
    titulo = _titulo_desde_frase(frase_titulo)
    if not titulo:
        base = (nombre_proyecto or "Momento destacado").replace("-", " ").strip()
        titulo = f"{base} — Parte {indice}"

    # --- Descripción: primeras frases + llamada a la acción ---
    cuerpo = " ".join(frases[:2]) if frases else ""
    if len(cuerpo) > 280:
        cuerpo = cuerpo[:277].rsplit(" ", 1)[0] + "…"
    if not cuerpo:
        cuerpo = f"Momento destacado de: {nombre_proyecto or 'el video'}."
    descripcion = (
        f"{cuerpo}\n\n"
        "👉 Mira el video completo en el enlace original.\n"
        "Síguenos para más contenido como este. 🔔"
    )

    # --- Hashtags: palabras clave + generales de alcance ---
    tags_clave = []
    for p in claves:
        tag = "#" + "".join(w.capitalize() for w in _sin_acentos(p).split())
        tag = re.sub(r"[^#A-Za-z0-9]", "", tag)
        if len(tag) > 2 and tag not in tags_clave:
            tags_clave.append(tag)
        if len(tags_clave) >= 5:
            break

    # --- Marca del medio: nombre en la descripción y su hashtag como
    #     QUINTO hashtag (exactamente 5 en total) ---
    hashtag_medio = None
    if medio and medio != "Sin marca":
        import marcas as marcas_mod
        hashtag_medio = marcas_mod.hashtag_medio(medio)
        descripcion += f"\n\n📰 {medio}"
    if hashtag_medio:
        base = [t for t in (tags_clave +
                            [h for h in HASHTAGS_GENERALES
                             if h not in tags_clave])
                if t != hashtag_medio]
        hashtags = base[:4] + [hashtag_medio]
    else:
        hashtags = tags_clave + [h for h in HASHTAGS_GENERALES
                                  if h not in tags_clave]

    return {
        "titulo": titulo,
        "descripcion": descripcion,
        "hashtags": hashtags,
        "palabras_clave": claves,
        "medio": medio if hashtag_medio else None,
    }


def bloque_texto(numero, datos):
    """Bloque legible para textos.txt de un reel."""
    bloque = (
        f"===== REEL {numero:02d} =====\n"
        f"TÍTULO:\n{datos['titulo']}\n\n"
        f"DESCRIPCIÓN:\n{datos['descripcion']}\n\n"
        f"HASHTAGS:\n{' '.join(datos['hashtags'])}\n"
    )
    if datos.get("portada"):
        bloque += f"\nPORTADA:\n{datos['portada']}\n"
    return bloque

# -*- coding: utf-8 -*-
"""
clips.py — Detección de los mejores momentos y corte de reels verticales.

- Analiza SIEMPRE el video completo (sin tramo desde/hasta).
- Puntúa ventanas usando la transcripción con marcas de tiempo:
  densidad de palabras + frases fuertes (preguntas, exclamaciones,
  palabras de impacto, cifras). Sin solapes entre clips elegidos.
- Corte A PANTALLA COMPLETA 9:16 (v1.3): el reel LLENA el vertical
  como si se hubiera grabado en 9:16. Nada de «video dentro de un
  reel» con fondo difuminado (eliminado por petición de José).
- ENCUADRE FIJO (v2.2 — corrección de José): NADA de seguir la
  cabeza con paneo poco a poco. Por cada clip se calcula UNA SOLA
  posición de encuadre: el centro de la persona, tomado como la
  MEDIANA de los centros de cara detectados en muestras del clip
  (OpenCV Haar; respaldo: cuerpo, movimiento, y por último el
  centro del cuadro). La ventana vertical 9:16 queda FIJA durante
  todo el reel, sin movimiento. La ventana conserva la ALTURA
  COMPLETA del video original, así que NUNCA se cortan caras ni
  cabezas por arriba o por abajo. Si OpenCV no está disponible,
  se usa la ventana central (sigue siendo pantalla completa).
  (En v2.8 este encuadre fijo queda como RESPALDO: se usa cuando
  no se detecta una cara de forma fiable; ver lo siguiente.)
- v2.8 (tres cambios de José, 2026-12-07):
  1) SEGUIMIENTO SUAVE: si hay UNA cara fiable durante la
     ventana, la ventana 9:16 la sigue DESLIZÁNDOSE (trayectoria
     muestreada cada 0.4 s, mediana + promedio móvil + velocidad
     máxima limitada: nunca salta), para que la persona quede
     siempre encuadrada aunque se mueva mucho. La ventana sigue
     usando todo el alto: no se cortan cabezas.
  2) DOS PERSONAS: si hay DOS caras persistentes, el reel se
     divide en dos mitades (1080x960): ARRIBA quien HABLA
     (medido por el movimiento de su boca; si no es concluyente,
     la cara más grande) y abajo la otra, cada una con su
     propio seguimiento suave. La decisión es por ventana de
     reel: la composición no parpadea entre modos.
  3) LOGO QUE SE MUEVE + WEB: en los medios CON logo, el logo
     lleva debajo, pegada, la dirección de su página web en
     texto pequeño, y el conjunto cambia de posición cada 3 s
     en ciclo (centro → abajo-derecha → abajo-izquierda →
     medio-derecha → medio-izquierda), NUNCA en la zona de
     arriba. Las marcas sin logo (su @ en texto) quedan como
     hoy: texto centrado fijo.
- Multimarca (v2.2; reels DISTINTOS por marca en v2.5): cada
  marca corta SU máster limpio de SUS momentos (pipeline.py hace
  el reparto) y aplicar_marca() le pone su logo/nombre encima,
  sin repetir el análisis.
- TARJETA DE VIDEO (v2.5 — pedido de José: lo más rápido
  posible): TODOS los encodes salen de la función común
  args_codec()/ejecutar_encode(): h264_nvenc (preset p4) si la
  codificación de prueba de hay_nvenc() funciona, con respaldo
  automático a libx264 por reel si NVENC falla en runtime.
- Subtítulos quemados desde la transcripción del clip.
- v2.7 (cinco cambios de José): la marca sin logo es el @ del
  medio en texto; subtítulos en cues cortas de máximo 2 líneas
  × 3-4 palabras con los tiempos por palabra, teñidos con el
  COLOR de acento de cada marca; las ventanas de los reels se
  eligen por RANGOS de duración (45-60 / 60-90) y cierran
  siempre al final de una frase completa (ver
  detectar_momentos).
- Salida: yuv420p, rango TV, +faststart (verificado con ffprobe).
"""
import os
import re
import subprocess

ANCHO, ALTO = 1080, 1920

PALABRAS_FUERTE = [
    "importante", "atención", "atencion", "escucha", "nunca", "jamás", "jamas",
    "siempre", "verdad", "mentira", "error", "problema", "solución", "solucion",
    "secreto", "gratis", "dinero", "millones", "increíble", "increible",
    "urgente", "alerta", "cuidado", "mira", "fíjate", "fijate", "atento",
    "primero", "último", "ultimo", "mejor", "peor", "ganar", "perder",
    "dios", "fe", "milagro", "poder", "gloria", "amén", "amen",
]


class Cancelado(Exception):
    pass


def ejecutar(cmd, cancel_event=None, log=None):
    """Ejecuta un comando; si se pide cancelar, lo detiene."""
    if log:
        log("  $ " + " ".join(str(c) for c in cmd[:3]) + " …")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    salida = []
    while True:
        linea = proc.stdout.readline()
        if linea:
            salida.append(linea)
        if proc.poll() is not None:
            resto = proc.stdout.read()
            if resto:
                salida.append(resto)
            break
        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise Cancelado("Proceso cancelado por el usuario.")
    if proc.returncode != 0:
        raise RuntimeError("Comando falló (%s):\n%s" %
                           (proc.returncode, "".join(salida)[-2000:]))
    return "".join(salida)


def duracion_video(ruta):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", ruta],
        capture_output=True, text=True)
    return float(out.stdout.strip())


_NVENC = None


def hay_nvenc():
    """
    Comprueba NVENC con una codificación de prueba real (que ffmpeg
    liste el encoder no basta: sin driver CUDA falla al abrirlo).
    """
    global _NVENC
    if _NVENC is not None:
        return _NVENC
    try:
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
             "color=black:s=256x256:d=0.1", "-c:v", "h264_nvenc",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=30)
        _NVENC = (r.returncode == 0)
    except Exception:
        _NVENC = False
    return _NVENC


_GPU_NOMBRE = None


def nombre_gpu():
    """Nombre de la GPU NVIDIA según nvidia-smi, o None si no hay."""
    global _GPU_NOMBRE
    if _GPU_NOMBRE is None:
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=name",
                 "--format=csv,noheader"],
                capture_output=True, text=True, timeout=15)
            lineas = (r.stdout or "").strip().splitlines()
            _GPU_NOMBRE = (lineas[0].strip()
                           if r.returncode == 0 and lineas else "")
        except Exception:
            _GPU_NOMBRE = ""
    return _GPU_NOMBRE or None


def anunciar_modo_gpu(log=None):
    """
    Anuncia en el registro el modo de trabajo del proyecto (v2.5 —
    pedido de José: usar la tarjeta de video lo más posible).
    Devuelve True si los renders irán por NVENC.
    """
    nvenc = hay_nvenc()
    if log:
        if nvenc:
            log(f"🎮 Tarjeta de video detectada: "
                f"{nombre_gpu() or 'NVIDIA'} — los renders van con "
                "NVENC (rápido) y la transcripción intentará la "
                "tarjeta (CUDA).")
        else:
            log("⚠️ No se detectó tarjeta de video usable (NVENC): "
                "todo va con el procesador (CPU), más lento.")
    return nvenc


def args_codec(usar_nvenc):
    """
    Función COMÚN de selección de códec de video (v2.5): TODOS los
    encodes de la app (cortar_reel y aplicar_marca) salen de aquí,
    para que ningún camino quede en CPU habiendo tarjeta. NVENC con
    preset rápido p4; si no hay tarjeta, libx264.
    """
    if usar_nvenc:
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]


def ejecutar_encode(construir_cmd, usar_nvenc, cancel_event=None,
                    log=None, que="el reel"):
    """
    Ejecuta un encode que construir_cmd(args_codec) arma. Si NVENC
    falla EN RUNTIME, reintenta ESE encode con CPU (libx264) sin
    matar el proyecto: el respaldo es por reel (v2.5).
    La decodificación se deja en CPU a propósito: los filtros de
    la app (crop, subtítulos, overlay) son de CPU, así que bajar
    los frames desde la GPU (-hwaccel cuda) no ahorra trabajo y
    sí añade un punto de fallo; lo que va por la tarjeta es el
    encode, que es lo pesado.
    """
    try:
        ejecutar(construir_cmd(args_codec(usar_nvenc)),
                 cancel_event=cancel_event, log=log)
        return usar_nvenc
    except Cancelado:
        raise
    except RuntimeError:
        if not usar_nvenc:
            raise
        if log:
            log(f"  NVENC falló en {que}; reintentando con el "
                "procesador (CPU) solo para este reel…")
        ejecutar(construir_cmd(args_codec(False)),
                 cancel_event=cancel_event, log=log)
        return False


# ---------------------------------------------------------------- momentos
def _puntuar(texto, duracion):
    t = (texto or "").lower()
    palabras = len(t.split())
    densidad = palabras / max(duracion, 1.0)
    puntos = densidad * 2.0
    for p in PALABRAS_FUERTE:
        if p in t:
            puntos += 1.5
    puntos += t.count("!") * 2.0 + t.count("¡") * 1.0
    puntos += t.count("?") * 1.5 + t.count("¿") * 0.75
    puntos += len(re.findall(r"\d+", t)) * 0.8
    return puntos


_FIN_FRASE = re.compile(r"[.!?…]\s*$")


def frases_con_tiempos(segmentos):
    """
    Frases COMPLETAS con sus tiempos (v2.7): parte la transcripción
    en frases usando los tiempos POR PALABRA de Whisper cuando
    están (cada frase termina donde la palabra cierra con
    . ! ? … o donde termina el segmento); sin palabras, reparte
    el tiempo del segmento entre sus frases por longitud de texto.
    Devuelve [{start, end, text}] en orden.
    """
    frases = []
    for seg in segmentos or []:
        palabras = seg.get("words") or []
        if palabras:
            actual = []
            for w in palabras:
                actual.append(w)
                if _FIN_FRASE.search(w["word"] or ""):
                    frases.append({
                        "start": actual[0]["start"],
                        "end": actual[-1]["end"],
                        "text": " ".join(x["word"] for x in actual)})
                    actual = []
            if actual:  # el segmento cierra la frase aunque no haya punto
                frases.append({
                    "start": actual[0]["start"],
                    "end": actual[-1]["end"],
                    "text": " ".join(x["word"] for x in actual)})
        else:
            texto = (seg.get("text") or "").strip()
            if not texto:
                continue
            partes = [p.strip() for p in
                      re.split(r"(?<=[.!?…])\s+", texto) if p.strip()]
            if not partes:
                partes = [texto]
            dur_seg = max(0.1, seg["end"] - seg["start"])
            total = sum(len(p) for p in partes) or 1
            t = seg["start"]
            for p in partes:
                d = dur_seg * len(p) / total
                frases.append({"start": t, "end": min(seg["end"], t + d),
                               "text": p})
                t += d
    return [f for f in frases if f["end"] > f["start"]]


def detectar_momentos(segmentos, duracion_total, n_clips, dur_min,
                      dur_max=None, log=None):
    """
    segmentos: lista de dicts {start, end, text, words} de TODO el
    video. Devuelve hasta n_clips ventanas {start, end, texto,
    puntos}, ordenadas de mejor a peor puntuación, sin solaparse.

    DURACIÓN POR RANGOS CON SENTIDO COMPLETO (v2.7 — pedido de
    José): la ventana EMPIEZA al inicio de una frase y TERMINA al
    final de una frase/idea completa que caiga dentro del rango
    [dur_min, dur_max]: si la idea se completa antes del mínimo,
    se extiende con la siguiente idea completa hasta entrar en
    rango sin pasar el máximo; si una frase cruzaría el máximo,
    se termina en la frase completa anterior si queda ≥ mínimo
    (o muy cerca, ≥ 85 % del mínimo); si ni eso es posible, la
    ventana se ajusta lo más cercano posible al rango y queda
    anotado en el registro. Nunca se corta a media frase salvo
    ese último recurso.
    """
    if dur_max is None:
        dur_max = dur_min
    dur_min = float(dur_min)
    dur_max = max(float(dur_max), dur_min)
    if duracion_total <= 0:
        return []
    if duracion_total <= dur_max + 2:
        texto = " ".join(s["text"] for s in segmentos)
        return [{"start": 0.0, "end": duracion_total, "texto": texto,
                 "puntos": 1.0}]

    frases = frases_con_tiempos(segmentos)
    candidatas = []
    ajustes = 0
    if frases:
        for i, frase in enumerate(frases):
            inicio = frase["start"]
            fin = frase["end"]
            textos = [frase["text"]]
            j = i
            # Extender idea a idea hasta entrar en el rango
            while fin - inicio < dur_min and j + 1 < len(frases):
                j += 1
                fin = frases[j]["end"]
                textos.append(frases[j]["text"])
            if fin - inicio > dur_max:
                if j > i:
                    fin_prev = frases[j - 1]["end"]
                    if fin_prev - inicio >= dur_min:
                        fin, textos = fin_prev, textos[:-1]
                    elif fin_prev - inicio >= dur_min * 0.85:
                        fin, textos = fin_prev, textos[:-1]
                        ajustes += 1
                        if log:
                            log(f"  Momento en {inicio:.0f}s: cierra "
                                f"con la idea completa en "
                                f"{fin - inicio:.0f}s (justo bajo el "
                                f"mínimo de {dur_min:.0f}s) para no "
                                "cortar la frase siguiente.")
                    else:
                        fin = inicio + dur_max
                        ajustes += 1
                        if log:
                            log(f"  Momento en {inicio:.0f}s: una "
                                "frase cruza todo el rango; se "
                                f"ajusta a {dur_max:.0f}s (lo más "
                                "cercano posible).")
                else:
                    # Una sola frase más larga que el máximo entero
                    fin = inicio + dur_max
                    ajustes += 1
                    if log:
                        log(f"  Momento en {inicio:.0f}s: la frase "
                            f"dura más que el máximo; se ajusta a "
                            f"{dur_max:.0f}s.")
            if fin > duracion_total:
                fin = duracion_total
            if fin - inicio < dur_min * 0.85:
                # No alcanza el rango (p. ej. empieza tan cerca
                # del final que no caben las frases): no es un
                # reel válido.
                continue
            texto = " ".join(textos)
            candidatas.append({
                "start": round(inicio, 2), "end": round(fin, 2),
                "texto": texto,
                "puntos": _puntuar(texto, fin - inicio),
            })
    if not candidatas:
        # Sin transcripción útil: ventanas repartidas por todo el video
        objetivo = min(dur_max, max(dur_min, (dur_min + dur_max) / 2.0))
        paso = duracion_total / max(n_clips, 1)
        for k in range(n_clips):
            ini = k * paso
            candidatas.append({"start": round(ini, 2),
                               "end": round(min(ini + objetivo,
                                                duracion_total), 2),
                               "texto": "", "puntos": 0.0})

    candidatas.sort(key=lambda c: -c["puntos"])
    elegidas = []
    for c in candidatas:
        solapa = any(not (c["end"] <= e["start"] - 1.0 or
                          c["start"] >= e["end"] + 1.0) for e in elegidas)
        if not solapa:
            elegidas.append(c)
        if len(elegidas) >= n_clips:
            break
    return elegidas


# -------------------------------------------------------------- subtítulos
def _ass_tiempo(seg):
    h = int(seg // 3600); m = int((seg % 3600) // 60)
    s = seg % 60
    return "%d:%02d:%05.2f" % (h, m, s)


def _ass_escape(texto):
    return (texto or "").replace("\\", "").replace("{", "").replace("}", "") \
        .replace("\n", " ").strip()


def _ass_color(hex_web):
    """«#RRGGBB» → color ASS «&H00BBGGRR». None si no es válido."""
    if not hex_web:
        return None
    h = str(hex_web).strip().lstrip("#")
    if len(h) != 6:
        return None
    try:
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None
    return "&H00%02X%02X%02X" % (b, g, r)


# Subtítulos v2.7 (pedido de José): cada cue en pantalla tiene
# como máximo 2 LÍNEAS y cada línea 3-4 PALABRAS (según el
# tamaño): cues cortas de 6-8 palabras armadas con los tiempos
# POR PALABRA de Whisper, respetando los tiempos reales de la
# voz. Y cada marca tiñe los subtítulos con SU color de acento.
PALABRAS_POR_CUE_MIN = 6
PALABRAS_POR_CUE_MAX = 8


def _dividir_lineas(palabras):
    """
    Reparte las palabras de una cue en 1 o 2 líneas de 3-4
    palabras (la última línea de la última cue puede quedar
    más corta: es el resto final de la voz). Equilibra por
    longitud de texto cuando hay dos opciones válidas.
    """
    n = len(palabras)
    if n <= 4:
        return [" ".join(palabras)]
    cortes = [k for k in (3, 4) if 2 <= n - k <= 4]
    if not cortes:
        cortes = [n // 2]

    def _peso(k):
        a = len(" ".join(palabras[:k]))
        b = len(" ".join(palabras[k:]))
        return abs(a - b)

    k = min(cortes, key=_peso)
    return [" ".join(palabras[:k]), " ".join(palabras[k:])]


def _cues_del_clip(segmentos, inicio_clip, fin_clip):
    """
    Cues de subtítulo del clip [{start, end, lineas}] con
    tiempos RELATIVOS al inicio del clip. Usa los tiempos por
    palabra; sin palabras, reparte el texto de cada segmento en
    trozos de 6-8 palabras con tiempos proporcionales.
    """
    palabras = []
    for s in segmentos or []:
        for w in (s.get("words") or []):
            if w["end"] > inicio_clip and w["start"] < fin_clip:
                palabras.append(w)
    if not palabras:
        # Respaldo sin tiempos por palabra: trozos proporcionales
        for s in segmentos or []:
            texto = (s.get("text") or "").split()
            if not texto:
                continue
            ini = max(inicio_clip, s["start"])
            fin = min(fin_clip, s["end"])
            if fin <= ini:
                continue
            dur = fin - ini
            for k in range(0, len(texto), PALABRAS_POR_CUE_MAX):
                trozo = texto[k:k + PALABRAS_POR_CUE_MAX]
                t0 = ini + dur * k / len(texto)
                t1 = ini + dur * (k + len(trozo)) / len(texto)
                palabras.append({"start": t0, "end": t1,
                                 "word": " ".join(trozo),
                                 "_grupo": True})
        # Los «grupos» ya vienen de 8 palabras: se tratan como
        # palabras sueltas falsas para reusar el mismo armado.
        expandidas = []
        for g in palabras:
            sueltas = g["word"].split()
            d = (g["end"] - g["start"]) / max(1, len(sueltas))
            for i, p in enumerate(sueltas):
                expandidas.append({"start": g["start"] + i * d,
                                   "end": g["start"] + (i + 1) * d,
                                   "word": p})
        palabras = expandidas
    palabras.sort(key=lambda w: w["start"])

    cues = []
    actual = []
    for i, w in enumerate(palabras):
        actual.append(w)
        n = len(actual)
        siguiente = palabras[i + 1] if i + 1 < len(palabras) else None
        cerrar = n >= PALABRAS_POR_CUE_MAX
        if not cerrar and n >= PALABRAS_POR_CUE_MIN:
            if _FIN_FRASE.search(w["word"] or ""):
                cerrar = True
            elif siguiente is not None and \
                    siguiente["start"] - w["end"] > 1.0:
                cerrar = True  # pausa larga de la voz
            elif siguiente is not None and \
                    siguiente["start"] - actual[0]["start"] > 4.5:
                cerrar = True  # la cue ya dura demasiado
        if cerrar:
            cues.append(actual)
            actual = []
    if actual:
        cues.append(actual)

    salida = []
    for grupo in cues:
        ini = max(0.0, grupo[0]["start"] - inicio_clip)
        fin = max(ini + 0.8, grupo[-1]["end"] - inicio_clip + 0.12)
        textos = [g["word"] for g in grupo]
        salida.append({"start": ini, "end": fin,
                       "lineas": _dividir_lineas(textos)})
    return salida


def crear_ass(segmentos, inicio_clip, ruta_ass, medio=None, fin_clip=None):
    """
    ASS con los subtítulos del clip (tiempos relativos al inicio
    del clip). Formato v2.7: cues cortas de máximo 2 líneas ×
    3-4 palabras, con los tiempos reales de la voz. Si `medio`
    tiene color de acento (marcas.py), el texto del subtítulo
    va en ESE color (contorno negro fuerte para que se lea):
    cada marca se ve diferente. Sin color definido: blanco.
    """
    if fin_clip is None:
        fin_clip = max((s["end"] for s in segmentos), default=inicio_clip)
    color = None
    if medio:
        import marcas as marcas_mod
        color = _ass_color(marcas_mod.color_medio(medio))
    primario = color or "&H00FFFFFF"
    lineas = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: ACN,Arial,60,%s,%s,&H00000000,&H96000000,"
        "-1,0,0,0,100,100,0,0,1,5,2,2,60,60,260,1" % (primario, primario),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text",
    ]
    for cue in _cues_del_clip(segmentos, inicio_clip, fin_clip):
        texto_ass = "\\N".join(_ass_escape(l) for l in cue["lineas"])
        if not texto_ass.strip():
            continue
        lineas.append("Dialogue: 0,%s,%s,ACN,,0,0,0,,%s" %
                      (_ass_tiempo(cue["start"]), _ass_tiempo(cue["end"]),
                       texto_ass))
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))
    return ruta_ass


def _ruta_para_filtro(ruta):
    """Escapa la ruta para el filtro subtitles de ffmpeg."""
    r = os.path.abspath(ruta).replace("\\", "/")
    r = r.replace(":", "\\:").replace("'", "\\'")
    return r


# ---------------------------------------------------------------- portada
def _fuentes_titulo():
    """Rutas candidatas de una fuente TrueType en negrita (Windows
    y Linux) para dibujar el título de la portada con PIL."""
    return [
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]


def _color_rgb(hex_web):
    """«#RRGGBB» → (R, G, B). Negro si no es válido."""
    if hex_web:
        h = str(hex_web).strip().lstrip("#")
        if len(h) == 6:
            try:
                return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
            except ValueError:
                pass
    return (230, 57, 70)


def _dibujar_titulo(img_bgr, titulo, medio):
    """
    Dibuja sobre el fotograma (BGR de OpenCV, 1080x1920) la banda
    inferior de la portada: franja del color de acento de la
    marca, su @ y el TÍTULO del reel en blanco grande y legible.
    La banda va ABAJO para no tapar la cara (que suele estar en
    el centro/arriba). Con PIL (respeta las tildes); si PIL no
    está, respaldo con Hershey sin tildes. Devuelve la imagen.
    """
    import numpy as np
    alto, ancho = img_bgr.shape[:2]
    acento_hex = None
    usuario = None
    if medio:
        import marcas as marcas_mod
        acento_hex = marcas_mod.color_medio(medio)
        usuario = marcas_mod.usuario_medio(medio)
    acento = _color_rgb(acento_hex)
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return _dibujar_titulo_cv2(img_bgr, titulo, usuario, acento)
    img = Image.fromarray(img_bgr[:, :, ::-1].copy())
    d = ImageDraw.Draw(img, "RGBA")
    margen = 64
    ancho_texto = ancho - margen * 2

    def _fuente(tam):
        for ruta in _fuentes_titulo():
            if os.path.isfile(ruta):
                try:
                    return ImageFont.truetype(ruta, tam)
                except Exception:
                    continue
        return ImageFont.load_default()

    def _envolver(texto, fuente):
        lineas, actual = [], ""
        for palabra in texto.split():
            prueba = (actual + " " + palabra).strip()
            if d.textlength(prueba, font=fuente) <= ancho_texto or \
                    not actual:
                actual = prueba
            else:
                lineas.append(actual)
                actual = palabra
        if actual:
            lineas.append(actual)
        return lineas

    tam = 96
    while tam >= 56:
        fuente = _fuente(tam)
        lineas = _envolver(titulo or "", fuente)
        if len(lineas) <= 4:
            break
        tam -= 8
    fuente = _fuente(tam)
    lineas = _envolver(titulo or "", fuente)[:4]
    paso = int(tam * 1.18)
    alto_lineas = paso * len(lineas)
    alto_usuario = 58 if usuario else 0
    alto_banda = 44 + alto_usuario + alto_lineas + 48
    y0 = alto - alto_banda
    # Banda inferior opaca (tapa el subtítulo quemado del
    # propio fotograma) + franja de acento arriba
    d.rectangle([0, y0, ancho, alto], fill=(0, 0, 0, 255))
    d.rectangle([0, y0, ancho, y0 + 16],
                fill=acento + (255,))
    y = y0 + 40
    if usuario:
        f_u = _fuente(46)
        d.text((margen, y), usuario, font=f_u, fill=acento + (255,))
        y += alto_usuario
    for linea in lineas:
        d.text((margen, y), linea, font=fuente,
               fill=(255, 255, 255, 255))
        y += paso
    return np.ascontiguousarray(
        np.array(img)[:, :, ::-1], dtype=np.uint8)


def _dibujar_titulo_cv2(img_bgr, titulo, usuario, acento):
    """Respaldo sin PIL: banda + título con Hershey (sin tildes)."""
    import unicodedata

    def _sin_tildes(s):
        return "".join(c for c in unicodedata.normalize("NFD", s or "")
                       if unicodedata.category(c) != "Mn")

    import cv2
    alto, ancho = img_bgr.shape[:2]
    acento_bgr = (acento[2], acento[1], acento[0])
    palabras = _sin_tildes(titulo).split()
    lineas, actual = [], ""
    for p in palabras:
        if len(actual) + len(p) + 1 > 24 and actual:
            lineas.append(actual)
            actual = p
        else:
            actual = (actual + " " + p).strip()
    if actual:
        lineas.append(actual)
    lineas = lineas[:4]
    alto_banda = 150 + 92 * len(lineas) + (70 if usuario else 0)
    y0 = alto - alto_banda
    img = img_bgr.copy()
    cv2.rectangle(img, (0, y0), (ancho, alto), (0, 0, 0), -1)
    cv2.rectangle(img, (0, y0), (ancho, y0 + 16), acento_bgr, -1)
    y = y0 + 78
    if usuario:
        cv2.putText(img, _sin_tildes(usuario), (64, y),
                    cv2.FONT_HERSHEY_DUPLEX, 1.5, acento_bgr, 3,
                    cv2.LINE_AA)
        y += 70
    for linea in lineas:
        cv2.putText(img, linea, (64, y + 62),
                    cv2.FONT_HERSHEY_DUPLEX, 2.1, (255, 255, 255), 5,
                    cv2.LINE_AA)
        y += 92
    return img


def crear_portada(ruta_reel, titulo, medio, ruta_salida, log=None):
    """
    PORTADA DEL REEL (v2.7 — CAMBIO 6 de José): crea el JPG
    1080x1920 que va JUNTO al reel (reel-01.mp4 →
    reel-01-portada.jpg). El fotograma se elige entre 5
    candidatos repartidos por el reel: gana el más NÍTIDO
    (varianza del Laplaciano con OpenCV), con premio si se
    detecta la cara de la persona; así se evitan fotogramas
    borrosos o de transición. Encima va el TÍTULO del reel en
    el estilo de la marca (su color de acento y su @), en una
    banda inferior que no tapa la cara.
    NUNCA lanza: si algo falla, lo anota y devuelve None (el
    reel ya está hecho; la portada es un extra).
    """
    try:
        import cv2
        cap = cv2.VideoCapture(ruta_reel)
        if not cap.isOpened():
            raise RuntimeError("no se pudo abrir el reel")
        n = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        dur = (n / fps) if n else 0.0
        if dur <= 0:
            dur = duracion_video(ruta_reel)
        cascada = None
        try:
            c = cv2.CascadeClassifier(os.path.join(
                cv2.data.haarcascades,
                "haarcascade_frontalface_default.xml"))
            if not c.empty():
                cascada = c
        except Exception:
            cascada = None
        mejor = None  # (puntaje, frame)
        for frac in (0.18, 0.35, 0.5, 0.65, 0.82):
            cap.set(cv2.CAP_PROP_POS_MSEC, dur * frac * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            gris = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            nitidez = float(cv2.Laplacian(gris, cv2.CV_64F).var())
            puntaje = nitidez
            if cascada is not None:
                caras = cascada.detectMultiScale(
                    gris, scaleFactor=1.1, minNeighbors=5,
                    minSize=(80, 80))
                if len(caras):
                    puntaje *= 1.6  # premio: la persona se ve
            if mejor is None or puntaje > mejor[0]:
                mejor = (puntaje, frame)
        cap.release()
        if mejor is None:
            raise RuntimeError("sin fotogramas aprovechables")
        frame = mejor[1]
        if frame.shape[1] != ANCHO or frame.shape[0] != ALTO:
            frame = cv2.resize(frame, (ANCHO, ALTO),
                               interpolation=cv2.INTER_LANCZOS4)
        frame = _dibujar_titulo(frame, titulo, medio)
        if not cv2.imwrite(ruta_salida, frame,
                           [cv2.IMWRITE_JPEG_QUALITY, 88]):
            raise RuntimeError("no se pudo guardar el JPG")
        if log:
            log(f"  Portada creada: {os.path.basename(ruta_salida)} "
                f"(fotograma nítido, nitidez {mejor[0]:.0f})")
        return ruta_salida
    except Exception as e:  # la portada nunca mata el proyecto
        if log:
            log(f"  ⚠️ No se pudo crear la portada de "
                f"{os.path.basename(ruta_reel)}: {e}")
        return None


# ------------------------------------------------- recorte inteligente
def _dimensiones(video):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", video],
        capture_output=True, text=True).stdout
    # Algunos contenedores (TS de live) devuelven los valores en
    # líneas separadas: se toman los dos primeros enteros del texto.
    numeros = re.findall(r"\d+", out)
    if len(numeros) < 2:
        raise RuntimeError("ffprobe no devolvió las dimensiones del "
                           "video: " + out[:200])
    return int(numeros[0]), int(numeros[1])


def _tiene_audio(video):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index", "-of", "csv=p=0", video],
        capture_output=True, text=True).stdout.strip()
    return bool(out)


def _detectar_sujeto(cv2, cascadas, cuerpo_cascada, frame, prev_gray):
    """
    Devuelve (cx, cy, fuente) del sujeto principal en coordenadas del
    frame de análisis, o (None, None, None) si no se detecta nada.
    Prioridad: cara más grande → parte superior del cuerpo → movimiento.
    """
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.equalizeHist(gray)
    alto, ancho = gray.shape
    min_cara = max(24, int(min(ancho, alto) * 0.08))
    for cascada in cascadas:
        caras = cascada.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5,
            minSize=(min_cara, min_cara))
        if len(caras):
            x, y, w, h = max(caras, key=lambda c: c[2] * c[3])
            return x + w / 2.0, y + h / 2.0, "cara"
    if cuerpo_cascada is not None:
        cuerpos = cuerpo_cascada.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=4,
            minSize=(min_cara * 2, min_cara * 2))
        if len(cuerpos):
            x, y, w, h = max(cuerpos, key=lambda c: c[2] * c[3])
            return x + w / 2.0, y + h * 0.30, "cuerpo"
    if prev_gray is not None:
        dif = cv2.absdiff(gray, prev_gray)
        _, dif = cv2.threshold(dif, 25, 255, cv2.THRESH_BINARY)
        momentos = cv2.moments(dif)
        if momentos["m00"] > 5000:
            return (momentos["m10"] / momentos["m00"],
                    momentos["m01"] / momentos["m00"], "movimiento")
    return None, None, None


def _mediana(valores):
    ordenados = sorted(valores)
    n = len(ordenados)
    mitad = n // 2
    if n % 2:
        return ordenados[mitad]
    return (ordenados[mitad - 1] + ordenados[mitad]) / 2.0


def calcular_trayectoria(video, inicio, dur, log=None, cancel_event=None,
                         paso=0.5):
    """
    ENCUADRE FIJO (v2.2): calcula UNA SOLA ventana vertical 9:16 para
    todo el clip — el centro de la persona, como la MEDIANA de los
    centros de cara detectados en muestras repartidas por el clip —
    y la ventana NO se mueve durante el reel (sin paneo que siga la
    cabeza; casi todos los sujetos de José van centrados).

    Devuelve (segmentos, cw, ch, fuente) donde segmentos es UNA sola
    tupla (0, dur, x, y) con la esquina superior izquierda de la
    ventana en píxeles del original. La ventana conserva la altura
    completa del video (ch == alto) en videos horizontales: las
    cabezas nunca se cortan verticalmente.
    """
    w, h = _dimensiones(video)
    cw = int(h * 9 / 16)
    ch = h
    if cw >= w:                      # la fuente ya es vertical o cuadrada
        cw = w
        ch = int(w * 16 / 9)
        if ch >= h:
            return [(0.0, dur, 0, 0)], w, h, "ya-es-9:16"
    x_centro = max(0, (w - cw) // 2)
    y_centro = max(0, (h - ch) // 2)
    try:
        import cv2
    except Exception:
        if log:
            log("  OpenCV no está disponible: recorte central a "
                "pantalla completa (sin seguimiento).")
        return [(0.0, dur, x_centro, y_centro)], cw, ch, "centro"
    try:
        base = cv2.data.haarcascades
        cascadas = []
        for nombre in ("haarcascade_frontalface_default.xml",
                       "haarcascade_frontalface_alt2.xml"):
            c = cv2.CascadeClassifier(os.path.join(base, nombre))
            if not c.empty():
                cascadas.append(c)
        cuerpo = cv2.CascadeClassifier(
            os.path.join(base, "haarcascade_upperbody.xml"))
        if cuerpo.empty():
            cuerpo = None
        if not cascadas:
            raise RuntimeError("sin cascadas de caras")
    except Exception:
        if log:
            log("  No se pudieron cargar las cascadas de OpenCV: "
                "recorte central a pantalla completa.")
        return [(0.0, dur, x_centro, y_centro)], cw, ch, "centro"

    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        return [(0.0, dur, x_centro, y_centro)], cw, ch, "centro"
    escala = 640.0 / w if w > 640 else 1.0
    muestras = []          # (t, cx, cy, fuente) en coords. del original
    prev_gray = None
    t = 0.0
    while t < dur:
        if cancel_event is not None and cancel_event.is_set():
            cap.release()
            raise Cancelado("Cancelado durante el análisis de encuadre.")
        cap.set(cv2.CAP_PROP_POS_MSEC, (inicio + t) * 1000.0)
        ok, frame = cap.read()
        if not ok:
            break
        if escala < 1.0:
            frame_a = cv2.resize(frame, (640, int(h * escala)))
        else:
            frame_a = frame
        cx, cy, fuente = _detectar_sujeto(cv2, cascadas, cuerpo,
                                          frame_a, prev_gray)
        prev_gray = cv2.cvtColor(frame_a, cv2.COLOR_BGR2GRAY)
        if cx is not None:
            muestras.append((t, cx / escala, cy / escala, fuente))
        t += paso
    cap.release()
    if not muestras:
        if log:
            log("  Sin sujeto detectable: ventana central FIJA a "
                "pantalla completa.")
        return [(0.0, dur, x_centro, y_centro)], cw, ch, "centro"

    # UNA SOLA posición para todo el clip: la MEDIANA de los centros
    # detectados (robusta frente a detecciones sueltas). Sin suavizado
    # ni paneo: la ventana queda FIJA de principio a fin del reel.
    cx_med = _mediana([m[1] for m in muestras])
    cy_med = _mediana([m[2] for m in muestras])
    fuente = muestras[0][3]
    x = int(min(max(cx_med - cw / 2.0, 0), w - cw))
    if ch < h:
        # La cara queda al 35% desde arriba: margen sobre la cabeza
        y = int(min(max(cy_med - ch * 0.35, 0), h - ch))
    else:
        y = 0
    if log:
        log(f"  Encuadre 9:16 FIJO a pantalla completa: centro de la "
            f"persona por {fuente} (mediana de {len(muestras)} "
            f"muestra(s)), ventana {cw}x{ch} en x={x}, y={y}, "
            f"sin movimiento durante el reel.")
    return [(0.0, dur, x, y)], cw, ch, fuente


# ------------------------------------- v2.8: seguimiento y dos personas
PASO_MUESTREO_V28 = 0.4     # segundos entre muestras de caras
VEL_MAX_FRAC_V28 = 0.16     # velocidad máx. de la ventana: fracción
                            # del ancho de la ventana por segundo
FRACCION_PERSISTENTE_V28 = 0.5   # una cara «es persona» si aparece
                                 # en al menos la mitad de las muestras


def _cargar_cascadas_caras(cv2):
    base = cv2.data.haarcascades
    cascadas = []
    for nombre in ("haarcascade_frontalface_default.xml",
                   "haarcascade_frontalface_alt2.xml"):
        c = cv2.CascadeClassifier(os.path.join(base, nombre))
        if not c.empty():
            cascadas.append(c)
    return cascadas


def _iou_caras(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x0, y0 = max(ax, bx), max(ay, by)
    x1, y1 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _fusionar_caras(caras):
    """Quita detecciones duplicadas de la misma cara (IoU > 0.35):
    se queda con la caja mayor."""
    ordenadas = sorted(caras, key=lambda c: -(c[2] * c[3]))
    salida = []
    for c in ordenadas:
        if all(_iou_caras(c, o) <= 0.35 for o in salida):
            salida.append(c)
    return salida


def _recorte_boca(cv2, gris, cara):
    """
    Recorte gris normalizado (48x24) de la zona de la BOCA de una
    cara (x, y, w, h) del frame de análisis. Comparando estos
    recortes entre muestras se mide cuánto «habla» cada persona.
    """
    x, y, w, h = cara
    alto, ancho = gris.shape
    x0 = int(min(max(x + 0.28 * w, 0), ancho - 2))
    y0 = int(min(max(y + 0.58 * h, 0), alto - 2))
    x1 = int(min(max(x + 0.72 * w, x0 + 2), ancho))
    y1 = int(min(max(y + 0.94 * h, y0 + 2), alto))
    rec = gris[y0:y1, x0:x1]
    if rec.size == 0:
        return None
    return cv2.resize(rec, (48, 24))


def _detectar_caras_frame(cv2, cascadas, frame_a):
    """
    Devuelve (gris, caras) del frame de análisis: TODAS las caras
    como (x, y, w, h) en coordenadas del frame de análisis, sin
    duplicados. Usa la primera cascada que encuentre algo.
    """
    gris = cv2.cvtColor(frame_a, cv2.COLOR_BGR2GRAY)
    gris_eq = cv2.equalizeHist(gris)
    alto, ancho = gris.shape
    min_cara = max(24, int(min(ancho, alto) * 0.08))
    for cascada in cascadas:
        caras = cascada.detectMultiScale(
            gris_eq, scaleFactor=1.1, minNeighbors=5,
            minSize=(min_cara, min_cara))
        if len(caras):
            return gris, _fusionar_caras(
                [(float(x), float(y), float(w), float(h))
                 for (x, y, w, h) in caras])
    return gris, []


def _construir_tracks(muestras):
    """
    muestras: [(t, [cara, ...])] con cara = dict(cx, cy, w, h,
    boca) en coordenadas del video ORIGINAL. Empareja cada cara
    con el track (persona) más cercano de las muestras recientes
    y devuelve los tracks: [{puntos: [(t, cara), ...], ...}].
    """
    tracks = []
    for t, caras in muestras:
        pares = []
        for ti, tr in enumerate(tracks):
            if t - tr["ultimo_t"] > PASO_MUESTREO_V28 * 4 + 0.01:
                continue
            for ci, c in enumerate(caras):
                d = ((c["cx"] - tr["cx"]) ** 2 +
                     (c["cy"] - tr["cy"]) ** 2) ** 0.5
                if d <= max(90.0, 1.1 * max(c["w"], tr["w"])):
                    pares.append((d, ti, ci))
        pares.sort(key=lambda p: p[0])
        usados_t, usados_c = set(), set()
        for _d, ti, ci in pares:
            if ti in usados_t or ci in usados_c:
                continue
            usados_t.add(ti)
            usados_c.add(ci)
            c = caras[ci]
            tr = tracks[ti]
            tr["puntos"].append((t, c))
            tr["ultimo_t"] = t
            tr["cx"], tr["cy"], tr["w"] = c["cx"], c["cy"], c["w"]
        for ci, c in enumerate(caras):
            if ci not in usados_c:
                tracks.append({"puntos": [(t, c)], "ultimo_t": t,
                               "cx": c["cx"], "cy": c["cy"],
                               "w": c["w"]})
    return tracks


def _suavizar_serie(puntos, dur, paso, vel_max_seg):
    """
    Serie SUAVE (v2.8) a partir de puntos [(t, valor)] dispersos:
    rejilla regular de `paso` segundos sobre [0, dur] con
    interpolación lineal (los huecos sin detección se rellenan),
    filtro de MEDIANA de 3, PROMEDIO MÓVIL de 5 y VELOCIDAD
    MÁXIMA limitada a `vel_max_seg` por segundo. La ventana se
    DESLIZA detrás de la persona: nunca salta.
    """
    n = max(2, int(round(dur / paso)) + 1)
    tiempos = [min(i * paso, dur) for i in range(n)]
    if not puntos:
        return tiempos, [0.0] * n
    pts = sorted(puntos)
    vals = []
    j = 0
    for gt in tiempos:
        if gt <= pts[0][0]:
            vals.append(pts[0][1])
            continue
        if gt >= pts[-1][0]:
            vals.append(pts[-1][1])
            continue
        while j + 1 < len(pts) and pts[j + 1][0] < gt:
            j += 1
        (t0, v0), (t1, v1) = pts[j], pts[j + 1]
        f = 0.0 if t1 <= t0 else (gt - t0) / (t1 - t0)
        vals.append(v0 + (v1 - v0) * f)
    vals = [_mediana([vals[max(0, i - 1)], vals[i],
                      vals[min(n - 1, i + 1)]]) for i in range(n)]
    suaves = []
    for i in range(n):
        trozo = vals[max(0, i - 2):i + 3]
        suaves.append(sum(trozo) / len(trozo))
    tope = vel_max_seg * paso
    for i in range(1, n):
        d = suaves[i] - suaves[i - 1]
        if d > tope:
            suaves[i] = suaves[i - 1] + tope
        elif d < -tope:
            suaves[i] = suaves[i - 1] - tope
    return tiempos, suaves


def _trayectoria_track(track, dur, cw, ch, w, h):
    """
    Segmentos de recorte (t0, t1, x, y) que siguen a UNA persona
    (su track) con el movimiento suave de _suavizar_serie. La
    esquina (x, y) queda siempre LIMITADA para que la ventana
    cw×ch no se salga del video: la persona queda dentro del
    cuadro con margen (la cara va cerca del centro de la
    ventana). Los tramos seguidos con la misma esquina se
    fusionan en un solo segmento.
    """
    pts = track["puntos"]
    tiempos, xs = _suavizar_serie(
        [(t, c["cx"]) for t, c in pts], dur, PASO_MUESTREO_V28,
        VEL_MAX_FRAC_V28 * cw)
    if ch < h:
        _t, ys = _suavizar_serie(
            [(t, c["cy"]) for t, c in pts], dur, PASO_MUESTREO_V28,
            VEL_MAX_FRAC_V28 * ch)
    else:
        ys = None
    segmentos = []
    for i in range(len(tiempos) - 1):
        x = int(min(max(round(xs[i] - cw / 2.0), 0), w - cw))
        if ys is None:
            y = 0
        else:
            y = int(min(max(round(ys[i] - ch * 0.35), 0), h - ch))
        t0, t1 = tiempos[i], tiempos[i + 1]
        if segmentos and segmentos[-1][2] == x and \
                segmentos[-1][3] == y:
            segmentos[-1] = (segmentos[-1][0], t1, x, y)
        else:
            segmentos.append((t0, t1, x, y))
    if not segmentos:
        x = int(min(max(round(xs[0] - cw / 2.0), 0), w - cw))
        segmentos = [(0.0, dur, x, 0)]
    return segmentos


def _actividad_boca(track):
    """
    Cuánto «habla» una persona en la ventana: promedio de la
    diferencia entre los recortes de su BOCA en muestras
    consecutivas. Quien más mueve la boca, más actividad.
    """
    import cv2
    import numpy as np
    vals = []
    pts = track["puntos"]
    for (t0, c0), (t1, c1) in zip(pts, pts[1:]):
        if t1 - t0 > PASO_MUESTREO_V28 * 3 + 0.01:
            continue
        b0, b1 = c0.get("boca"), c1.get("boca")
        if b0 is None or b1 is None:
            continue
        vals.append(float(np.mean(cv2.absdiff(b0, b1))))
    return sum(vals) / len(vals) if vals else 0.0


def analizar_encuadre(video, inicio, dur, log=None, cancel_event=None):
    """
    ENCUADRE v2.8 — decide cómo se encuadra la ventana del reel:

    - {"modo": "uno", "segmentos", "cw", "ch", "fuente"}: UNA
      persona con SEGUIMIENTO SUAVE (la ventana se desliza tras
      ella, sin saltos), o el respaldo FIJO de
      calcular_trayectoria() cuando no hay una cara fiable
      (comportamiento de la v2.2, sin cambios).
    - {"modo": "dos", "cw2", "ch2", "mitades": [segmentos del
      de ARRIBA, segmentos del de ABAJO], "fuente"}: DOS
      personas persistentes → pantalla dividida en dos mitades
      de 1080x960; ARRIBA va quien HABLA (actividad de la boca;
      si no es concluyente, la cara más grande). La decisión se
      toma UNA vez por ventana: sin parpadeos entre modos.

    Aplica igual a los cortes normales y a los tramos de live,
    porque todo pasa por cortar_reel().
    """
    w, h = _dimensiones(video)
    cw = int(h * 9 / 16)
    ch = h
    if cw >= w:                      # la fuente ya es vertical
        cw = w
        ch = int(w * 16 / 9)
        if ch >= h:
            return {"modo": "uno", "segmentos": [(0.0, dur, 0, 0)],
                    "cw": w, "ch": h, "fuente": "ya-es-9:16"}
    cw2 = int(h * 9 / 8)
    ch2 = h
    if cw2 >= w:
        cw2 = w
        ch2 = int(w * 8 / 9)
        if ch2 > h:
            ch2 = h

    def _respaldo_fijo():
        tray, cw_f, ch_f, fuente = calcular_trayectoria(
            video, inicio, dur, log=log, cancel_event=cancel_event)
        return {"modo": "uno", "segmentos": tray, "cw": cw_f,
                "ch": ch_f, "fuente": fuente}

    try:
        import cv2
        cascadas = _cargar_cascadas_caras(cv2)
        if not cascadas:
            raise RuntimeError("sin cascadas de caras")
    except Exception:
        return _respaldo_fijo()
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        return _respaldo_fijo()
    escala = 640.0 / w if w > 640 else 1.0
    muestras = []          # (t, [cara,...]) en coords. del original
    t = 0.0
    while t < dur:
        if cancel_event is not None and cancel_event.is_set():
            cap.release()
            raise Cancelado("Cancelado durante el análisis de "
                            "encuadre.")
        cap.set(cv2.CAP_PROP_POS_MSEC, (inicio + t) * 1000.0)
        ok, frame = cap.read()
        if not ok:
            break
        if escala < 1.0:
            frame_a = cv2.resize(frame, (640, int(h * escala)))
        else:
            frame_a = frame
        gris, caras_a = _detectar_caras_frame(cv2, cascadas, frame_a)
        caras = []
        for (x, y, fw, fh) in caras_a:
            caras.append({
                "cx": (x + fw / 2.0) / escala,
                "cy": (y + fh / 2.0) / escala,
                "w": fw / escala, "h": fh / escala,
                "boca": _recorte_boca(cv2, gris, (x, y, fw, fh)),
            })
        muestras.append((t, caras))
        t += PASO_MUESTREO_V28
    cap.release()
    total = len(muestras)
    if total == 0:
        return _respaldo_fijo()
    tracks = _construir_tracks(muestras)
    min_puntos = max(5, int(round(total * FRACCION_PERSISTENTE_V28)))
    persistentes = [tr for tr in tracks
                    if len(tr["puntos"]) >= min_puntos]
    # Dos tracks pegados siempre el uno al otro son la MISMA
    # persona detectada dos veces: se descarta el más débil.
    persistentes.sort(key=lambda tr: -len(tr["puntos"]))
    limpios = []
    for tr in persistentes:
        cx_tr = sum(c["cx"] for _t, c in tr["puntos"]) / len(tr["puntos"])
        cy_tr = sum(c["cy"] for _t, c in tr["puntos"]) / len(tr["puntos"])
        duplicado = False
        for o in limpios:
            cx_o = sum(c["cx"] for _t, c in o["puntos"]) / len(o["puntos"])
            cy_o = sum(c["cy"] for _t, c in o["puntos"]) / len(o["puntos"])
            dist = ((cx_tr - cx_o) ** 2 + (cy_tr - cy_o) ** 2) ** 0.5
            if dist < 0.6 * max(tr["w"], o["w"]):
                duplicado = True
                break
        if not duplicado:
            limpios.append(tr)
    persistentes = limpios

    if len(persistentes) >= 2:
        dos = persistentes[:2]
        acts = [_actividad_boca(tr) for tr in dos]
        areas = [sum(c["w"] * c["h"] for _t, c in tr["puntos"])
                 / len(tr["puntos"]) for tr in dos]
        if acts[0] > 2.0 and acts[0] > 1.35 * max(acts[1], 0.01):
            arriba, abajo, motivo = dos[0], dos[1], "es quien habla"
        elif acts[1] > 2.0 and acts[1] > 1.35 * max(acts[0], 0.01):
            arriba, abajo, motivo = dos[1], dos[0], "es quien habla"
        elif areas[0] >= areas[1]:
            arriba, abajo, motivo = (dos[0], dos[1],
                                     "tiene la cara más grande "
                                     "(la boca no fue concluyente)")
        else:
            arriba, abajo, motivo = (dos[1], dos[0],
                                     "tiene la cara más grande "
                                     "(la boca no fue concluyente)")
        if log:
            log(f"  Dos personas (v2.8): pantalla dividida en dos "
                f"mitades de {ANCHO}x{ALTO // 2}; arriba va quien "
                f"{motivo} (actividad de boca {acts[0]:.1f} frente "
                f"a {acts[1]:.1f}). Cada mitad sigue a su persona "
                "con movimiento suave.")
        return {"modo": "dos", "cw2": cw2, "ch2": ch2,
                "mitades": [
                    _trayectoria_track(arriba, dur, cw2, ch2, w, h),
                    _trayectoria_track(abajo, dur, cw2, ch2, w, h)],
                "fuente": "dos-personas"}
    if len(persistentes) == 1:
        segs = _trayectoria_track(persistentes[0], dur, cw, ch, w, h)
        if log:
            log(f"  Seguimiento SUAVE (v2.8): la ventana {cw}x{ch} "
                f"sigue a la persona deslizándose (muestras cada "
                f"{PASO_MUESTREO_V28:.1f}s, velocidad limitada, "
                f"sin saltos) en {len(segs)} tramo(s) de encuadre.")
        return {"modo": "uno", "segmentos": segs, "cw": cw,
                "ch": ch, "fuente": "cara-suave"}
    if log:
        log("  Sin una cara fiable en la ventana: se usa el "
            "encuadre fijo de siempre.")
    return _respaldo_fijo()


# ------------------------------------------------------------------ marca
def _png_marca_texto(nombre, ruta_png):
    """
    Genera un PNG transparente con un texto limpio (franja oscura
    semitransparente + letras blancas), con OpenCV (sin
    dependencias nuevas). Se usa cuando el medio no tiene logo:
    el texto es su USUARIO con @ (v2.7, ej.: «@feypolitica»).
    """
    import cv2
    import numpy as np
    fuente = cv2.FONT_HERSHEY_SIMPLEX
    escala, grosor = 1.15, 3
    (tw, th), _base = cv2.getTextSize(nombre, fuente, escala, grosor)
    pad_x, pad_y = 26, 18
    ancho, alto = tw + pad_x * 2, th + pad_y * 2
    img = np.zeros((alto, ancho, 4), dtype=np.uint8)
    cv2.rectangle(img, (0, 0), (ancho - 1, alto - 1), (0, 0, 0, 150), -1)
    cv2.putText(img, nombre, (pad_x, pad_y + th), fuente, escala,
                (255, 255, 255, 255), grosor, cv2.LINE_AA)
    cv2.imwrite(ruta_png, img)
    return ruta_png


def _preparar_marca(medio, ruta_tmp_dir, log=None):
    """
    Devuelve la ruta PNG de la marca del medio (logo real si existe en
    la carpeta «marcas»; si no, su USUARIO con @ en texto — v2.7,
    pedido de José: «si una marca no tiene logo, que su logo sea
    ejemplo @feypolitica»), o None si el proyecto va «Sin marca».
    """
    if not medio or medio == "Sin marca":
        return None
    import marcas as marcas_mod
    logo = marcas_mod.buscar_logo(medio)
    if logo:
        if log:
            log(f"  Marca: logo de {medio} ({os.path.basename(logo)})")
        return logo
    texto = marcas_mod.usuario_medio(medio) or medio
    ruta = os.path.join(ruta_tmp_dir, "marca-texto.png")
    _png_marca_texto(texto, ruta)
    if log:
        log(f"  Marca: {texto} en texto (ese medio no tiene logo "
            "en la carpeta marcas; su «logo» es su @)")
    return ruta


# --------------------------------------- v2.8: logo que se mueve + web
MARGEN_MARCA_V28 = 40        # px de margen en las posiciones de borde
PERIODO_MARCA_V28 = 15       # 5 posiciones × 3 segundos


def _dibujar_conjunto_marca(ruta_logo, web, ruta_tmp_dir):
    """
    Dibuja los DOS conjuntos logo+web (PIL): el «central» con el
    logo al 38 % del ancho del reel (como siempre) y el
    «lateral» al 70 % de ese tamaño (las posiciones de borde se
    ven mejor un poco más pequeñas). En cada conjunto la WEB va
    en texto blanco con contorno oscuro, DEBAJO del logo y
    pegada a él — nunca encima —, y la opacidad de marca de
    agua (~0.75) va horneada en el canal alfa. Devuelve
    (ruta_central, ruta_lateral).
    """
    from PIL import Image, ImageDraw, ImageFont
    logo = Image.open(ruta_logo).convert("RGBA")

    def _fuente(tam):
        for ruta in _fuentes_titulo():
            if os.path.isfile(ruta):
                try:
                    return ImageFont.truetype(ruta, tam)
                except Exception:
                    continue
        return ImageFont.load_default()

    def _hacer(ancho_logo, tam_fuente, nombre):
        escala = ancho_logo / float(logo.width)
        alto_logo = max(1, int(round(logo.height * escala)))
        lg = logo.resize((ancho_logo, alto_logo), Image.LANCZOS)
        if web:
            fuente = _fuente(tam_fuente)
            medidor = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
            caja = medidor.textbbox((0, 0), web, font=fuente,
                                    stroke_width=3)
            tw, th = caja[2] - caja[0], caja[3] - caja[1]
            gap = 8
            ancho = max(ancho_logo, tw)
            alto = alto_logo + gap + th
        else:
            ancho, alto, tw, th, gap, caja = (ancho_logo, alto_logo,
                                              0, 0, 0, (0, 0, 0, 0))
        img = Image.new("RGBA", (ancho, alto), (0, 0, 0, 0))
        img.alpha_composite(lg, ((ancho - ancho_logo) // 2, 0))
        if web:
            d = ImageDraw.Draw(img)
            d.text(((ancho - tw) / 2.0 - caja[0],
                    alto_logo + gap - caja[1]), web, font=fuente,
                   fill=(255, 255, 255, 255), stroke_width=3,
                   stroke_fill=(0, 0, 0, 255))
        alfa = img.getchannel("A").point(lambda a: int(a * 0.75))
        img.putalpha(alfa)
        ruta = os.path.join(ruta_tmp_dir, nombre)
        img.save(ruta)
        return ruta

    ancho_central = int(ANCHO * 0.38)
    central = _hacer(ancho_central, 46, "marca-conjunto-central.png")
    lateral = _hacer(int(ancho_central * 0.7), 34,
                     "marca-conjunto-lateral.png")
    return central, lateral


def _preparar_conjunto_marca(medio, ruta_tmp_dir, log=None):
    """
    CONJUNTO LOGO + WEB (v2.8 — pedido de José): para los medios
    CON logo, prepara los conjuntos que se mueven (ver
    _dibujar_conjunto_marca y _filtro_marca_movil). Devuelve
    (ruta_central, ruta_lateral) o None si el medio no tiene
    logo o algo falla: el llamador cae entonces a la marca fija
    de siempre (el @ en texto, centrado y quieto).
    """
    if not medio or medio == "Sin marca":
        return None
    import marcas as marcas_mod
    logo = marcas_mod.buscar_logo(medio)
    if not logo:
        return None
    web = marcas_mod.web_medio(medio)
    try:
        rutas = _dibujar_conjunto_marca(logo, web, ruta_tmp_dir)
    except Exception as e:
        if log:
            log(f"  Marca: no se pudo preparar el conjunto "
                f"logo+web ({e}); se usa la marca fija de siempre.")
        return None
    if log:
        if web:
            log(f"  Marca: logo de {medio} con su web «{web}» "
                "debajo; el conjunto cambia de posición cada 3 s "
                "(centro y zonas media/baja, nunca arriba).")
        else:
            log(f"  Marca: logo de {medio} (sin web conocida); "
                "el logo cambia de posición cada 3 s (nunca "
                "arriba).")
    return rutas


def _filtro_marca_movil(etiqueta_base, idx_central, idx_lateral,
                        etiqueta_out):
    """
    Cadena de overlays del conjunto logo+web (v2.8): cada 3 s el
    conjunto salta (limpio, sin animación) a la siguiente
    posición del ciclo de 15 s: CENTRO (conjunto grande) →
    ABAJO-DERECHA → ABAJO-IZQUIERDA → MEDIO-DERECHA →
    MEDIO-IZQUIERDA (conjunto al 70 %) → vuelve al centro.
    Ninguna posición toca el tercio de ARRIBA de la pantalla.
    """
    m = MARGEN_MARCA_V28
    return [
        "[%d:v]format=rgba[mc]" % idx_central,
        "[%d:v]format=rgba,split=4[ml1][ml2][ml3][ml4]" % idx_lateral,
        "[%s][mc]overlay=(W-w)/2:(H-h)/2:"
        "enable='lt(mod(t,15),3)'[mp1]" % etiqueta_base,
        "[mp1][ml1]overlay=W-w-%d:H-h-%d:"
        "enable='between(mod(t,15),3,6)'[mp2]" % (m, m),
        "[mp2][ml2]overlay=%d:H-h-%d:"
        "enable='between(mod(t,15),6,9)'[mp3]" % (m, m),
        "[mp3][ml3]overlay=W-w-%d:(H-h)/2:"
        "enable='between(mod(t,15),9,12)'[mp4]" % m,
        "[mp4][ml4]overlay=%d:(H-h)/2:"
        "enable='between(mod(t,15),12,15)'[%s]" % (m, etiqueta_out),
    ]


# ------------------------------------------------------------------- corte
def cortar_reel(video, ventana, segmentos, ruta_salida, ruta_ass,
                usar_nvenc=False, cancel_event=None, log=None, medio=None,
                medio_subtitulos=None):
    """
    Corta un reel vertical 1080x1920 A PANTALLA COMPLETA con el
    encuadre de analizar_encuadre() (v2.8: seguimiento SUAVE de la
    persona, pantalla dividida si hay dos, o el encuadre fijo de
    respaldo; sin fondo difuminado y sin cortar cabezas: la
    ventana conserva la altura completa) y subtítulos quemados.
    Si `medio` trae marca, la pone encima: el conjunto logo+web
    que se mueve cada 3 s si el medio tiene logo, o su @ en texto
    fijo en el centro si no tiene; en el flujo multimarca se
    llama con medio=None para el
    máster limpio y la marca se aplica después con aplicar_marca().
    `medio_subtitulos` (v2.7) tiñe SOLO los subtítulos con el
    color de acento de ese medio, sin poner su logo: así cada
    marca tiene sus subtítulos de su color aunque el máster se
    corte sin marca. Verifica el resultado con ffprobe.
    """
    inicio = ventana["start"]
    dur = ventana["end"] - ventana["start"]
    crear_ass(segmentos, inicio, ruta_ass,
              medio=medio_subtitulos or medio, fin_clip=ventana["end"])

    enc = analizar_encuadre(video, inicio, dur, log=log,
                            cancel_event=cancel_event)
    con_audio = _tiene_audio(video)
    partes = []
    if enc["modo"] == "dos":
        # DOS PERSONAS (v2.8): cada mitad (1080x960) recorta y
        # sigue a SU persona; se apilan con vstack. El audio va
        # entero, sin segmentar (las mitades cubren [0, dur]).
        cw2, ch2 = enc["cw2"], enc["ch2"]
        alto_mitad = ALTO // 2
        for j, segs_mitad in enumerate(enc["mitades"]):
            segs_mitad = [(t0, t1, x, y) for (t0, t1, x, y)
                          in segs_mitad if t1 - t0 >= 0.05]
            if not segs_mitad:
                segs_mitad = [(0.0, dur, 0, 0)]
            for i, (t0, t1, x, y) in enumerate(segs_mitad):
                partes.append(
                    "[0:v]trim=start=%.3f:end=%.3f,"
                    "setpts=PTS-STARTPTS,crop=%d:%d:%d:%d,"
                    "scale=%d:%d:flags=lanczos[v%d_%d]"
                    % (t0, t1, cw2, ch2, x, y, ANCHO, alto_mitad,
                       j, i))
            etiquetas = "".join("[v%d_%d]" % (j, i)
                                for i in range(len(segs_mitad)))
            partes.append("%sconcat=n=%d:v=1:a=0[vmitad%d]"
                          % (etiquetas, len(segs_mitad), j))
        partes.append("[vmitad0][vmitad1]vstack=inputs=2[vcat]")
        if con_audio:
            partes.append(
                "[0:a]atrim=start=0:end=%.3f,asetpts=PTS-STARTPTS"
                "[acat]" % dur)
    else:
        tray = [(t0, t1, x, y) for (t0, t1, x, y)
                in enc["segmentos"] if t1 - t0 >= 0.05]
        if not tray:
            tray = [(0.0, dur, 0, 0)]
        cw, ch = enc["cw"], enc["ch"]
        for i, (t0, t1, x, y) in enumerate(tray):
            partes.append(
                "[0:v]trim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS,"
                "crop=%d:%d:%d:%d,scale=%d:%d:flags=lanczos[v%d]"
                % (t0, t1, cw, ch, x, y, ANCHO, ALTO, i))
            if con_audio:
                partes.append(
                    "[0:a]atrim=start=%.3f:end=%.3f,"
                    "asetpts=PTS-STARTPTS[a%d]" % (t0, t1, i))
        n = len(tray)
        if con_audio:
            # concat con audio exige las etiquetas INTERCALADAS:
            # v0 a0 v1 a1…
            etiquetas = "".join("[v%d][a%d]" % (i, i) for i in range(n))
            partes.append("%sconcat=n=%d:v=1:a=1[vcat][acat]"
                          % (etiquetas, n))
        else:
            etiquetas_v = "".join("[v%d]" % i for i in range(n))
            partes.append("%sconcat=n=%d:v=1:a=0[vcat]"
                          % (etiquetas_v, n))
    partes.append(
        "[vcat]subtitles='%s',format=yuv420p,"
        "setparams=range=limited:colorspace=bt709:color_primaries=bt709:"
        "color_trc=bt709[vpre]" % _ruta_para_filtro(ruta_ass))
    # Marca del medio ENCIMA del video ya compuesto (sin tocar el
    # encuadre). v2.8: si el medio tiene LOGO, va el conjunto
    # logo+web QUE SE MUEVE cada 3 s (nunca arriba); si no tiene
    # logo, su @ en texto queda fijo en el centro, como en v2.4.
    dir_marca = os.path.dirname(os.path.abspath(ruta_ass))
    conjunto = _preparar_conjunto_marca(medio, dir_marca, log=log)
    ruta_marca = None
    if conjunto:
        partes += _filtro_marca_movil("vpre", 1, 2, "v")
    else:
        ruta_marca = _preparar_marca(medio, dir_marca, log=log)
        if ruta_marca:
            ancho_logo = int(ANCHO * 0.38)
            partes.append(
                "[1:v]scale=%d:-1,format=rgba,"
                "colorchannelmixer=aa=0.75[marca]" % ancho_logo)
            partes.append("[vpre][marca]overlay=(W-w)/2:(H-h)/2[v]")
        else:
            partes.append("[vpre]null[v]")
    filtro = ";".join(partes)

    def _cmd(codec):
        cmd = ["ffmpeg", "-y", "-ss", "%.2f" % inicio, "-i", video]
        if conjunto:
            cmd += ["-i", conjunto[0], "-i", conjunto[1]]
        elif ruta_marca:
            cmd += ["-i", ruta_marca]
        cmd += ["-filter_complex", filtro, "-map", "[v]"] + codec
        if con_audio:
            cmd += ["-map", "[acat]", "-c:a", "aac", "-b:a", "128k"]
        cmd += ["-r", "30", "-color_range", "tv",
                "-movflags", "+faststart", ruta_salida]
        return cmd

    ejecutar_encode(_cmd, usar_nvenc, cancel_event=cancel_event,
                    log=log, que="el corte del reel")
    return _verificar_reel(ruta_salida)


def _verificar_reel(ruta_salida):
    """Verificación con ffprobe (lección aprendida: pix_fmt y rango)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,pix_fmt,color_range",
         "-of", "csv=p=0", ruta_salida],
        capture_output=True, text=True).stdout.strip()
    partes = [p.strip() for p in out.split(",")]
    info = {"ffprobe": out}
    if len(partes) >= 4:
        info.update({"ancho": int(partes[0]), "alto": int(partes[1]),
                     "pix_fmt": partes[2], "color_range": partes[3]})
        if info["ancho"] != ANCHO or info["alto"] != ALTO:
            raise RuntimeError("El reel no salió en 1080x1920: " + out)
        if info["pix_fmt"] != "yuv420p":
            raise RuntimeError("pix_fmt incorrecto (se esperaba yuv420p): " + out)
        if info["color_range"] != "tv":
            raise RuntimeError("color_range incorrecto (se esperaba tv): "
                               + out)
    return info


def aplicar_marca(video_master, ruta_salida, medio, usar_nvenc=False,
                  cancel_event=None, log=None):
    """
    MULTIMARCA (v2.2): produce la versión de UN medio a partir del
    reel MÁSTER limpio (ya cortado, con subtítulos y encuadre),
    poniendo encima su marca. Es un re-encode rápido: no se
    repite descarga, transcripción ni detección de momentos.
    v2.4: la marca iba fija en el CENTRO, ~38 % del ancho y
    opacidad ~0.75. v2.8 (pedido de José): si el medio tiene
    LOGO, va el conjunto logo+web (su página en texto pequeño
    DEBAJO del logo) QUE SE MUEVE cada 3 s entre el centro y las
    zonas media/baja — nunca arriba —; si el medio NO tiene
    logo, su @ en texto sigue fijo en el centro, como siempre.
    Si el medio es «Sin marca», la versión es una copia directa del
    máster (sin re-encode). Verifica el resultado con ffprobe.
    """
    import shutil
    import tempfile
    if not medio or medio == "Sin marca":
        shutil.copy2(video_master, ruta_salida)
        return _verificar_reel(ruta_salida)
    carpeta_tmp = tempfile.mkdtemp(prefix="reels-acn-marca-")
    try:
        conjunto = _preparar_conjunto_marca(medio, carpeta_tmp,
                                            log=log)
        if conjunto:
            partes = _filtro_marca_movil("0:v", 1, 2, "mpv")
            partes.append(
                "[mpv]format=yuv420p,"
                "setparams=range=limited:colorspace=bt709:"
                "color_primaries=bt709:color_trc=bt709[v]")
            filtro = ";".join(partes)

            def _cmd_movil(codec):
                return (["ffmpeg", "-y", "-i", video_master,
                         "-i", conjunto[0], "-i", conjunto[1],
                         "-filter_complex", filtro,
                         "-map", "[v]", "-map", "0:a?"] + codec +
                        ["-c:a", "copy", "-color_range", "tv",
                         "-movflags", "+faststart", ruta_salida])

            ejecutar_encode(_cmd_movil, usar_nvenc,
                            cancel_event=cancel_event, log=log,
                            que="la puesta de la marca")
            return _verificar_reel(ruta_salida)
        ruta_marca = _preparar_marca(medio, carpeta_tmp, log=log)
        if not ruta_marca:
            shutil.copy2(video_master, ruta_salida)
            return _verificar_reel(ruta_salida)
        ancho_logo = int(ANCHO * 0.38)
        filtro = (
            "[1:v]scale=%d:-1,format=rgba,"
            "colorchannelmixer=aa=0.75[marca];"
            "[0:v][marca]overlay=(W-w)/2:(H-h)/2,format=yuv420p,"
            "setparams=range=limited:colorspace=bt709:"
            "color_primaries=bt709:color_trc=bt709[v]" % ancho_logo)

        def _cmd(codec):
            return (["ffmpeg", "-y", "-i", video_master,
                     "-i", ruta_marca, "-filter_complex", filtro,
                     "-map", "[v]", "-map", "0:a?"] + codec +
                    ["-c:a", "copy", "-color_range", "tv",
                     "-movflags", "+faststart", ruta_salida])

        ejecutar_encode(_cmd, usar_nvenc, cancel_event=cancel_event,
                        log=log, que="la puesta de la marca")
        return _verificar_reel(ruta_salida)
    finally:
        shutil.rmtree(carpeta_tmp, ignore_errors=True)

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
  (Ese encuadre fijo de la v2.2 sigue siendo el RESPALDO: se usa
  cuando el análisis por tomas no puede correr; ver lo siguiente.)
- v2.9 (correcciones de José, 2026-12-08, sobre la v2.8 — el
  seguimiento suave y el logo móvil de la v2.8 NO le gustaron y
  quedan ELIMINADOS):
  1) ENCUADRE FIJO POR TOMAS, CON REENCUADRE AL CAMBIAR LA
     CÁMARA: nada de seguir a la persona. Dentro de la ventana
     se detectan los CAMBIOS DE CÁMARA (cortes de escena) y cada
     toma se encuadra UNA SOLA VEZ y queda FIJA durante toda la
     toma, aunque la persona mueva la cabeza. Así, cuando el
     video cambia de cámara, la persona NUEVA queda centrada en
     su tramo (con un solo encuadre para todo el reel quedaba
     fuera del cuadro). Si en una toma hay DOS personas
     persistentes, esa toma va en pantalla dividida FIJA
     (1080x960 por mitad; ARRIBA quien HABLA, por el movimiento
     de su boca; si no es concluyente, la cara más grande).
  2) LOGO FIJO, DOMINIO FIJO EN SU PROPIO LUGAR (v2.11 —
     corrección de José sobre el dominio móvil de la v2.9):
     el logo queda FIJO todo el reel, un poco MÁS ABAJO del
     centro (centro vertical al 58 % del alto), como siempre
     en tamaño y transparencia. El DOMINIO del medio
     (mediosacn.com y demás, solo medios CON logo y web)
     también va FIJO todo el reel, en UNA posición de los
     BORDES asignada a ESE medio (cada medio tiene la suya,
     distinta de la de los demás: ver posicion_dominio() en
     marcas.py), NUNCA sobre el logo ni sobre los
     subtítulos. Las marcas sin logo (su @ en texto) quedan
     fijas en la misma posición que el logo, sin dominio.
- Multimarca (v2.2; reels DISTINTOS por marca en v2.5): cada
  marca corta SU máster de SUS momentos (pipeline.py hace
  el reparto) — desde la v2.10 ya con su marca quemada en la
  misma pasada (aplicar_marca() queda como respaldo de
  compatibilidad), sin repetir el análisis.
- v2.10 (rapidez y anti-atasco): SIN portada por reel; el
  análisis de encuadre lee la ventana EN SECUENCIA (nada de
  búsquedas aleatorias por muestra, cuyo coste explotaba
  según el contenedor) con presupuesto de 90 s y caché por
  ventana; tope de 12 tomas por reel; timeout finito en cada
  encode; y CORTE DE SILENCIOS en los reels por momentos
  (v2.11 — suavizado a pedido de José: SOLO se recortan
  los silencios MAYORES de 3 s y se reducen a 1 s entero,
  con los subtítulos re-mapeados; nunca en la ruta de
  video corto).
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
import time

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


class TiempoAgotado(RuntimeError):
    """Un paso externo tardó más que su límite: se corta en vez
    de dejar el proyecto colgado para siempre (v2.10)."""


def ejecutar(cmd, cancel_event=None, log=None, timeout=None):
    """
    Ejecuta un comando; si se pide cancelar, lo detiene.
    `timeout` (v2.10 — caza del atasco real): segundos máximos
    del paso; si se agota, el proceso se MATA y se levanta
    TiempoAgotado. Antes ningún paso tenía límite: un ffmpeg
    atascado dejaba un reel «procesando» durante horas sin que
    el registro dijera nada. La salida se lee en un hilo para
    poder vigilar el reloj y la cancelación a la vez.
    """
    import threading
    if log:
        log("  $ " + " ".join(str(c) for c in cmd[:3]) + " …")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    salida = []

    def _lector():
        try:
            for linea in proc.stdout:
                salida.append(linea)
        except Exception:
            pass

    hilo = threading.Thread(target=_lector, daemon=True)
    hilo.start()
    t0 = time.monotonic()
    while True:
        if proc.poll() is not None:
            break
        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise Cancelado("Proceso cancelado por el usuario.")
        if timeout is not None and \
                time.monotonic() - t0 > timeout:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise TiempoAgotado(
                f"El paso tardó más de {timeout:.0f} s y se cortó "
                "para no dejar el proyecto colgado.")
        time.sleep(0.2)
    hilo.join(timeout=2)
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
                    log=None, que="el reel", timeout=None):
    """
    Ejecuta un encode que construir_cmd(args_codec) arma. Si NVENC
    falla EN RUNTIME, reintenta ESE encode con CPU (libx264) sin
    matar el proyecto: el respaldo es por reel (v2.5).
    `timeout` (v2.10): límite de segundos POR INTENTO; si NVENC
    se atasca y agota el tiempo, se corta y se reintenta con CPU
    al momento (sin esperas largas ni bucles: un solo reintento);
    si la CPU también lo agota, el error sube y ESE reel falla
    con el motivo en el registro, sin colgar el proyecto.
    La decodificación se deja en CPU a propósito: los filtros de
    la app (crop, subtítulos, overlay) son de CPU, así que bajar
    los frames desde la GPU (-hwaccel cuda) no ahorra trabajo y
    sí añade un punto de fallo; lo que va por la tarjeta es el
    encode, que es lo pesado.
    """
    try:
        ejecutar(construir_cmd(args_codec(usar_nvenc)),
                 cancel_event=cancel_event, log=log, timeout=timeout)
        return usar_nvenc
    except Cancelado:
        raise
    except RuntimeError as e:
        if not usar_nvenc:
            raise
        if log:
            if isinstance(e, TiempoAgotado):
                log(f"  NVENC tardó demasiado en {que} y se cortó; "
                    "reintentando con el procesador (CPU) solo "
                    "para este reel…")
            else:
                log(f"  NVENC falló en {que}; reintentando con el "
                    "procesador (CPU) solo para este reel…")
        ejecutar(construir_cmd(args_codec(False)),
                 cancel_event=cancel_event, log=log, timeout=timeout)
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


def crear_ass(segmentos, inicio_clip, ruta_ass, medio=None, fin_clip=None,
              mapa_tiempos=None):
    """
    ASS con los subtítulos del clip (tiempos relativos al inicio
    del clip). Formato v2.7: cues cortas de máximo 2 líneas ×
    3-4 palabras, con los tiempos reales de la voz. Si `medio`
    tiene color de acento (marcas.py), el texto del subtítulo
    va en ESE color (contorno negro fuerte para que se lea):
    cada marca se ve diferente. Sin color definido: blanco.
    `mapa_tiempos` (v2.10 — corte de silencios): función que
    convierte un tiempo relativo al clip ORIGINAL en el tiempo
    que le corresponde en el reel ya sin silencios; se aplica
    a cada cue para que los subtítulos queden sincronizados
    con la voz tras el recorte (las cues que caen enteras en
    un silencio eliminado se descartan).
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
        ini_c, fin_c = cue["start"], cue["end"]
        if mapa_tiempos is not None:
            ini_c = mapa_tiempos(ini_c)
            fin_c = mapa_tiempos(fin_c)
            if fin_c - ini_c < 0.3:
                continue  # la cue cayó en un silencio eliminado
        lineas.append("Dialogue: 0,%s,%s,ACN,,0,0,0,,%s" %
                      (_ass_tiempo(ini_c), _ass_tiempo(fin_c),
                       texto_ass))
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))
    return ruta_ass


def _ruta_para_filtro(ruta):
    """Escapa la ruta para el filtro subtitles de ffmpeg."""
    r = os.path.abspath(ruta).replace("\\", "/")
    r = r.replace(":", "\\:").replace("'", "\\'")
    return r


# ------------------------------------------------------- fuentes PIL
# (La portada por reel se ELIMINÓ en la v2.10 — pedido de José
# para ganar rapidez; estas fuentes quedan porque el texto del
# DOMINIO de la marca también se dibuja con PIL.)
def _fuentes_titulo():
    """Rutas candidatas de una fuente TrueType en negrita (Windows
    y Linux) para dibujar textos con PIL (dominio de la marca)."""
    return [
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]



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
    t0_analisis = time.monotonic()
    for t, frame in _iter_muestras(cv2, cap, inicio, dur, paso):
        if cancel_event is not None and cancel_event.is_set():
            cap.release()
            raise Cancelado("Cancelado durante el análisis de encuadre.")
        if time.monotonic() - t0_analisis > PRESUPUESTO_ANALISIS_S:
            if log:
                log("  ⚠️ El análisis tardó demasiado en este "
                    "archivo y se cortó con las muestras ya "
                    "recogidas (el reel sigue).")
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


# ------------------------------------- v2.9: encuadre fijo por tomas
PASO_MUESTREO_V29 = 0.4     # segundos entre muestras de análisis
FRACCION_PERSISTENTE_V29 = 0.5   # una cara «es persona» de la toma
                                 # si aparece en al menos la mitad
                                 # de las muestras de esa toma
# Corte de cámara entre dos muestras seguidas: diferencia media
# de imagen Y distancia de histograma por encima de AMBOS
# umbrales. Calibrado el 2026-12-08 con los videos de la prueba
# v2.9: el corte real dio dif=20.2 y bhatt=0.189; el vaivén de
# cabeza más fuerte dio dif≤8.1 y bhatt≤0.05. Hay margen de
# sobra a ambos lados: ni el movimiento normal de una persona
# ni un zoom suave disparan un corte falso.
UMBRAL_CORTE_DIF_V29 = 13.0
UMBRAL_CORTE_BHATT_V29 = 0.10
MIN_TOMA_V29 = 1.0          # ninguna toma dura menos de 1 s: los
                            # tramos más cortos se fusionan con la
                            # toma vecina
# v2.10 — topes anti-atasco (caza del atasco real en la PC de
# José: un reel se quedó «procesando» casi una hora):
MAX_TOMAS_REEL = 12         # tope de tomas por reel: con más
                            # cortes que eso (videos con muchos
                            # gráficos/transiciones), las tomas
                            # vecinas más cortas se fusionan
                            # hasta quedar en el tope; el grafo
                            # de filtros del render no explota.
PRESUPUESTO_ANALISIS_S = 90.0   # segundos de reloj máximos del
                            # muestreo de encuadre por ventana:
                            # si se agota, se sigue con las
                            # muestras ya recogidas (o el
                            # respaldo) y queda dicho en el
                            # registro. Ningún análisis puede
                            # ya colgar un reel.


def _iter_muestras(cv2, cap, inicio, dur, paso):
    """
    Itera (t, frame) de las muestras de una ventana LEYENDO EN
    SECUENCIA (v2.10): un solo posicionamiento inicial y luego
    lectura corrida, quedándose con el primer frame de cada
    instante de muestra. Reemplaza al muestreo por BÚSQUEDAS
    aleatorias (cap.set + read por cada muestra, ~125 por
    ventana): medido el 2026-12-08, una ventana de 50 s costaba
    27 s en un MP4 amable, 36-38 s en un MP4 con keyframes a
    10 s y 136 s en un .TS de live (cada búsqueda decodifica
    desde el keyframe anterior y en TS el posicionamiento es
    errático, con tormenta de errores del decodificador); en
    archivos peores el coste por búsqueda crece sin tope y el
    reel parecía colgado. En secuencia, el análisis cuesta
    como mucho decodificar la ventana UNA vez, esté donde esté
    dentro del video y venga en el contenedor que venga.
    """
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not fps or fps <= 0 or fps > 240:
        fps = 30.0
    cap.set(cv2.CAP_PROP_POS_MSEC, float(inicio) * 1000.0)
    objetivo = 0.0
    indice = 0
    while objetivo < dur:
        ok, frame = cap.read()
        if not ok or frame is None:
            return
        t_frame = indice / fps
        indice += 1
        if t_frame >= objetivo - 1e-6:
            yield objetivo, frame
            objetivo += paso


def _fusionar_tomas_exceso(limites, maximo):
    """
    Si los límites dejan más de `maximo` tomas, fusiona una y
    otra vez el par adyacente de duración combinada MENOR
    (quita el corte que menos se nota) hasta quedar en el tope.
    """
    limites = list(limites)
    while len(limites) - 1 > maximo and len(limites) > 2:
        mejor_i, mejor_d = None, None
        for i in range(len(limites) - 2):
            d = limites[i + 2] - limites[i]
            if mejor_d is None or d < mejor_d:
                mejor_i, mejor_d = i, d
        del limites[mejor_i + 1]
    return limites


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
            if t - tr["ultimo_t"] > PASO_MUESTREO_V29 * 4 + 0.01:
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
        if t1 - t0 > PASO_MUESTREO_V29 * 3 + 0.01:
            continue
        b0, b1 = c0.get("boca"), c1.get("boca")
        if b0 is None or b1 is None:
            continue
        vals.append(float(np.mean(cv2.absdiff(b0, b1))))
    return sum(vals) / len(vals) if vals else 0.0


def _histograma_mini(cv2, mini):
    """Histograma de grises normalizado de un frame reducido:
    junto con la diferencia media entre frames detecta los
    cambios de cámara."""
    hist = cv2.calcHist([mini], [0], None, [64], [0, 256])
    cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
    return hist


def _limites_de_tomas(cortes, dur):
    """
    Convierte los instantes de corte en los límites
    [0, ..., dur] de las tomas, fusionando las tomas más cortas
    que MIN_TOMA_V29 con su vecina (la primera, con la
    siguiente; las demás, con la anterior): un parpadeo de la
    detección no crea micro-tomas.
    """
    limites = [0.0] + sorted(set(cortes)) + [float(dur)]
    cambiado = True
    while cambiado and len(limites) > 2:
        cambiado = False
        for i in range(len(limites) - 1):
            if limites[i + 1] - limites[i] < MIN_TOMA_V29 - 1e-9:
                if i == 0:
                    del limites[1]
                else:
                    del limites[i]
                cambiado = True
                break
    return limites


def _tracks_persistentes(muestras_toma):
    """
    Personas de UNA toma: los tracks que aparecen en al menos
    la mitad de las muestras de la toma (FRACCION_PERSISTENTE),
    sin duplicados (dos tracks siempre pegados son la MISMA
    persona detectada dos veces: se descarta el más débil).
    muestras_toma: [(t, [cara, ...]), ...].
    """
    tracks = _construir_tracks(muestras_toma)
    total = len(muestras_toma)
    min_puntos = max(2, int(round(total * FRACCION_PERSISTENTE_V29)))
    persistentes = [tr for tr in tracks
                    if len(tr["puntos"]) >= min_puntos]
    persistentes.sort(key=lambda tr: -len(tr["puntos"]))
    limpios = []
    for tr in persistentes:
        cx_tr = sum(c["cx"] for _t, c in tr["puntos"]) \
            / len(tr["puntos"])
        cy_tr = sum(c["cy"] for _t, c in tr["puntos"]) \
            / len(tr["puntos"])
        duplicado = False
        for o in limpios:
            cx_o = sum(c["cx"] for _t, c in o["puntos"]) \
                / len(o["puntos"])
            cy_o = sum(c["cy"] for _t, c in o["puntos"]) \
                / len(o["puntos"])
            dist = ((cx_tr - cx_o) ** 2
                    + (cy_tr - cy_o) ** 2) ** 0.5
            if dist < 0.6 * max(tr["w"], o["w"]):
                duplicado = True
                break
        if not duplicado:
            limpios.append(tr)
    return limpios


def _ventana_desde_centro(cx, cy, cw, ch, w, h):
    """
    Esquina (x, y) FIJA de la ventana cw×ch centrada en la
    persona (cx, cy), limitada para que la ventana nunca se
    salga del video. Si la ventana no usa todo el alto, la cara
    queda al 35 % desde arriba (margen sobre la cabeza), como
    en la v2.2.
    """
    x = int(min(max(round(cx - cw / 2.0), 0), w - cw))
    if ch < h:
        y = int(min(max(round(cy - ch * 0.35), 0), h - ch))
    else:
        y = 0
    return x, y


def _encuadre_de_toma(muestras_toma, cw, ch, cw2, ch2, w, h):
    """
    Encuadre FIJO de UNA toma (v2.9): se decide UNA sola vez
    con la posición MEDIANA de las caras de la toma y NO se
    mueve durante la toma, aunque la persona mueva la cabeza.
    Devuelve un dict {"modo": "uno", "x", "y", ...} o
    {"modo": "dos", "arriba": (x, y), "abajo": (x, y), ...}
    (pantalla dividida FIJA: arriba quien HABLA, por la
    actividad de su boca dentro de la toma; si no es
    concluyente, la cara más grande). Sin caras: ventana al
    centro.
    """
    personas = _tracks_persistentes(muestras_toma)
    if len(personas) >= 2:
        dos = personas[:2]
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

        def _ventana_mitad(tr):
            cx = _mediana([c["cx"] for _t, c in tr["puntos"]])
            cy = _mediana([c["cy"] for _t, c in tr["puntos"]])
            return _ventana_desde_centro(cx, cy, cw2, ch2, w, h)

        return {"modo": "dos", "arriba": _ventana_mitad(arriba),
                "abajo": _ventana_mitad(abajo), "motivo": motivo,
                "acts": acts, "caras": 2}
    if len(personas) == 1:
        tr = personas[0]
        cx = _mediana([c["cx"] for _t, c in tr["puntos"]])
        cy = _mediana([c["cy"] for _t, c in tr["puntos"]])
        x, y = _ventana_desde_centro(cx, cy, cw, ch, w, h)
        return {"modo": "uno", "x": x, "y": y,
                "motivo": "una persona", "caras": 1}
    x, y = _ventana_desde_centro(w / 2.0, h / 2.0, cw, ch, w, h)
    return {"modo": "uno", "x": x, "y": y,
            "motivo": "sin caras: ventana central", "caras": 0}


def _analizar_encuadre(video, inicio, dur, log=None, cancel_event=None):
    """
    ENCUADRE v2.9 (corrección de José, 2026-12-08) — FIJO POR
    TOMAS, sin seguimiento (el seguimiento suave de la v2.8 se
    eliminó porque a José no le gustó cómo se veía):

    - Dentro de la ventana del reel se detectan los CAMBIOS DE
      CÁMARA (corte de escena entre muestras: diferencia fuerte
      de imagen + de histograma; umbrales calibrados para no
      dispararse con el vaivén normal de una cabeza ni con
      zooms suaves).
    - Cada toma se encuadra UNA SOLA VEZ y queda FIJA durante
      toda la toma: 1 persona → ventana 9:16 centrada en su
      posición mediana; 2 personas persistentes → pantalla
      dividida FIJA (arriba quien habla); 0 caras → centro.
      Cuando la cámara cambia, la persona NUEVA queda centrada
      en su tramo: ese era el fallo que vio José (con un solo
      encuadre para todo el reel, la persona de la segunda
      cámara quedaba fuera del cuadro).
    - Si el análisis no puede correr (sin OpenCV, sin muestras)
      o la única toma no tiene caras fiables, manda el respaldo
      FIJO de la v2.2 (calcular_trayectoria): un solo encuadre
      para todo el reel.

    Devuelve {"modo": "tomas", "cw", "ch", "cw2", "ch2",
    "tomas": [{"t0", "t1", "modo", "x", "y"} o {"t0", "t1",
    "modo": "dos", "arriba", "abajo"}], "fuente"}. Aplica igual
    a los cortes normales y a los tramos de live, porque todo
    pasa por cortar_reel().
    """
    w, h = _dimensiones(video)
    cw = int(h * 9 / 16)
    ch = h
    if cw >= w:                      # la fuente ya es vertical
        cw = w
        ch = int(w * 16 / 9)
        if ch >= h:
            return {"modo": "tomas", "cw": w, "ch": h,
                    "cw2": w, "ch2": h,
                    "tomas": [{"t0": 0.0, "t1": dur, "modo": "uno",
                               "x": 0, "y": 0}],
                    "fuente": "ya-es-9:16"}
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
        return {"modo": "tomas", "cw": cw_f, "ch": ch_f,
                "cw2": cw2, "ch2": ch2,
                "tomas": [{"t0": t0, "t1": t1, "modo": "uno",
                           "x": x, "y": y}
                          for (t0, t1, x, y) in tray],
                "fuente": fuente}

    try:
        import cv2
        import numpy as np
        cascadas = _cargar_cascadas_caras(cv2)
        if not cascadas:
            raise RuntimeError("sin cascadas de caras")
    except Exception:
        return _respaldo_fijo()
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        return _respaldo_fijo()
    escala = 640.0 / w if w > 640 else 1.0
    muestras = []          # {"t", "caras", "bhatt", "dif"}
    prev_hist = prev_mini = None
    t0_analisis = time.monotonic()
    presupuesto_agotado = False
    for t, frame in _iter_muestras(cv2, cap, inicio, dur,
                                   PASO_MUESTREO_V29):
        if cancel_event is not None and cancel_event.is_set():
            cap.release()
            raise Cancelado("Cancelado durante el análisis de "
                            "encuadre.")
        if time.monotonic() - t0_analisis > PRESUPUESTO_ANALISIS_S:
            presupuesto_agotado = True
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
        mini = cv2.resize(gris, (160, 90))
        hist = _histograma_mini(cv2, mini)
        if prev_hist is not None:
            bhatt = float(cv2.compareHist(
                prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA))
            dif = float(np.mean(cv2.absdiff(prev_mini, mini)))
        else:
            bhatt, dif = 0.0, 0.0
        muestras.append({"t": t, "caras": caras,
                         "bhatt": bhatt, "dif": dif})
        prev_hist, prev_mini = hist, mini
    cap.release()
    if presupuesto_agotado:
        if log:
            log("  ⚠️ El análisis de encuadre tardó demasiado "
                "en este archivo y se cortó con las muestras "
                f"ya recogidas ({len(muestras)}); el reel sigue "
                "con ese encuadre, sin colgarse.")
        if len(muestras) < 3:
            return _respaldo_fijo()
    if not muestras:
        return _respaldo_fijo()
    cortes = [m["t"] for m in muestras
              if m["bhatt"] >= UMBRAL_CORTE_BHATT_V29
              and m["dif"] >= UMBRAL_CORTE_DIF_V29]
    limites = _limites_de_tomas(cortes, dur)
    if len(limites) - 1 > MAX_TOMAS_REEL:
        # Video con muchísimos cambios (gráficos, transiciones,
        # flashes): sin tope, el render armaría decenas de
        # segmentos y se haría eterno. Se fusionan las tomas
        # vecinas más cortas hasta el tope (v2.10).
        limites = _fusionar_tomas_exceso(limites, MAX_TOMAS_REEL)
        if log:
            log(f"  ⚠️ Este tramo tenía más de {MAX_TOMAS_REEL} "
                "cambios de cámara/gráficos: se agruparon las "
                f"tomas en {len(limites) - 1} para que el render "
                "no se dispare.")
    tomas = []
    for i in range(len(limites) - 1):
        t0, t1 = limites[i], limites[i + 1]
        mt = [(m["t"], m["caras"]) for m in muestras
              if t0 - 1e-9 <= m["t"] < t1 - 1e-9]
        if not mt:
            mt = [(m["t"], m["caras"]) for m in muestras
                  if abs(m["t"] - t0) < PASO_MUESTREO_V29]
        enc_t = _encuadre_de_toma(mt, cw, ch, cw2, ch2, w, h)
        enc_t["t0"], enc_t["t1"] = t0, t1
        tomas.append(enc_t)
        if log:
            if enc_t["modo"] == "dos":
                log(f"  Toma {i + 1} ({t0:.1f}-{t1:.1f}s): DOS "
                    f"personas, pantalla dividida FIJA; arriba "
                    f"quien {enc_t['motivo']} (actividad de boca "
                    f"{enc_t['acts'][0]:.1f} frente a "
                    f"{enc_t['acts'][1]:.1f}).")
            else:
                log(f"  Toma {i + 1} ({t0:.1f}-{t1:.1f}s): "
                    f"encuadre FIJO en x={enc_t['x']}, "
                    f"y={enc_t['y']} ({enc_t['motivo']}); la "
                    "ventana NO se mueve dentro de la toma.")
    if len(tomas) == 1 and tomas[0]["modo"] == "uno" \
            and tomas[0].get("caras", 0) == 0:
        # Sin cortes y sin caras fiables: manda el respaldo de
        # la v2.2 (que también prueba cuerpo y movimiento).
        return _respaldo_fijo()
    if log and len(tomas) > 1:
        log(f"  Encuadre por tomas (v2.9): {len(tomas)} tomas, "
            f"{len(tomas) - 1} cambio(s) de cámara; cada toma "
            "con su propio encuadre fijo.")
    return {"modo": "tomas", "cw": cw, "ch": ch,
            "cw2": cw2, "ch2": ch2, "tomas": tomas,
            "fuente": "por-tomas"}


_CACHE_ENCUADRE = {}


def analizar_encuadre(video, inicio, dur, log=None, cancel_event=None):
    """
    analizar_encuadre con CACHÉ exacta (v2.10): si la misma
    ventana del mismo archivo (misma ruta, tamaño y fecha) ya
    se analizó en este proceso — pasa cuando un mismo momento
    se reutiliza para otra marca en el relleno multimarca — se
    devuelve el resultado guardado sin repetir el análisis.
    El análisis es determinista: mismos datos, mismo encuadre.
    """
    clave = None
    try:
        st = os.stat(video)
        clave = (os.path.abspath(video), st.st_size,
                 int(st.st_mtime), round(float(inicio), 2),
                 round(float(dur), 2))
    except OSError:
        clave = None
    if clave is not None and clave in _CACHE_ENCUADRE:
        if log:
            log("  Encuadre de esta ventana ya calculado: se "
                "reutiliza, sin repetir el análisis.")
        return _CACHE_ENCUADRE[clave]
    res = _analizar_encuadre(video, inicio, dur, log=log,
                             cancel_event=cancel_event)
    if clave is not None:
        if len(_CACHE_ENCUADRE) >= 16:
            _CACHE_ENCUADRE.pop(next(iter(_CACHE_ENCUADRE)))
        _CACHE_ENCUADRE[clave] = res
    return res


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


# --------------------------- v2.11: logo fijo + dominio FIJO por marca
MARGEN_DOMINIO_V29 = 40      # px de margen del dominio en los bordes
BANDA_SUB_V29 = 470          # las posiciones de ABAJO del dominio
                             # quedan este tanto más arriba de lo
                             # que tocaría: la banda de subtítulos
                             # ocupa desde ~y=1480 en el reel de
                             # 1920 y el dominio va POR ENCIMA de
                             # ella, sin taparla
Y_MARCA_V29 = "H*58/100-h/2"  # el logo (o el @) va FIJO con su
                              # centro vertical al 58 % del alto:
                              # un poco MÁS ABAJO del centro


def _dibujar_dominio(web, ruta_tmp_dir):
    """
    PNG transparente SOLO con el texto del dominio: blanco
    con contorno oscuro, pequeño y legible. Desde la v2.11 va
    FIJO en la posición propia del medio (antes, en la v2.9,
    se movía por los bordes cada 3 s; José pidió quitar ese
    movimiento). El logo tampoco se mueve: queda fijo.
    """
    from PIL import Image, ImageDraw, ImageFont
    fuente = None
    for ruta in _fuentes_titulo():
        if os.path.isfile(ruta):
            try:
                fuente = ImageFont.truetype(ruta, 40)
                break
            except Exception:
                continue
    if fuente is None:
        fuente = ImageFont.load_default()
    medidor = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    caja = medidor.textbbox((0, 0), web, font=fuente,
                            stroke_width=3)
    tw, th = caja[2] - caja[0], caja[3] - caja[1]
    img = Image.new("RGBA", (tw + 8, th + 8), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.text((4 - caja[0], 4 - caja[1]), web, font=fuente,
           fill=(255, 255, 255, 255), stroke_width=3,
           stroke_fill=(0, 0, 0, 255))
    ruta = os.path.join(ruta_tmp_dir, "marca-dominio.png")
    img.save(ruta)
    return ruta


def _preparar_dominio(medio, ruta_tmp_dir, log=None):
    """
    DOMINIO FIJO POR MARCA (v2.11 — corrección de José):
    devuelve la ruta del PNG con el dominio del medio, o
    None. SOLO los medios CON logo y con web muestran
    dominio; los medios sin logo (su marca es el @ en texto)
    NO muestran dominio, como pidió José. El dominio va FIJO
    en la posición propia del medio (posicion_dominio() en
    marcas.py): cada medio tiene la suya, distinta de la de
    los demás.
    """
    if not medio or medio == "Sin marca":
        return None
    import marcas as marcas_mod
    if not marcas_mod.buscar_logo(medio):
        return None
    web = marcas_mod.web_medio(medio)
    if not web:
        return None
    try:
        ruta = _dibujar_dominio(web, ruta_tmp_dir)
    except Exception as e:
        if log:
            log(f"  Marca: no se pudo dibujar el dominio "
                f"«{web}» ({e}); el reel sale sin dominio.")
        return None
    if log:
        log(f"  Marca: logo FIJO un poco bajo el centro; el "
            f"dominio «{web}» va FIJO en su lugar propio "
            f"({marcas_mod.posicion_dominio(medio)}), sin "
            "moverse (nunca sobre el logo ni sobre los "
            "subtítulos).")
    return ruta


def _xy_dominio(posicion):
    """
    Coordenadas (x, y) de ffmpeg para una posición de dominio
    (v2.11): las mismas 6 posiciones de borde de siempre.
    Ninguna cae en la zona central (donde está el logo fijo:
    x 335-745, y ~909-1319 con el logo más alto) y las de
    abajo quedan por encima de la banda de subtítulos. Las
    posiciones «medio» van al 34 % del alto, por encima del
    logo, para no rozarlo ni con los dominios más largos.
    """
    m = MARGEN_DOMINIO_V29
    y_medio = "H*34/100-h/2"
    y_abajo = "H-h-%d" % (m + BANDA_SUB_V29)
    coords = {
        "arriba-izquierda": ("%d" % m, "%d" % m),
        "arriba-derecha": ("W-w-%d" % m, "%d" % m),
        "medio-izquierda": ("%d" % m, y_medio),
        "medio-derecha": ("W-w-%d" % m, y_medio),
        "abajo-izquierda": ("%d" % m, y_abajo),
        "abajo-derecha": ("W-w-%d" % m, y_abajo),
    }
    return coords.get(posicion, coords["arriba-izquierda"])


def _filtro_dominio_fijo(etiqueta_base, idx, etiqueta_out,
                         posicion):
    """
    UN solo overlay del DOMINIO, FIJO en la posición propia
    del medio durante TODO el reel (v2.11: fuera el ciclo de
    posiciones cada 3 s de la v2.9 — José pidió el dominio
    quieto, en un lugar distinto para cada marca).
    """
    x, y = _xy_dominio(posicion)
    return ["[%d:v]format=rgba[dom]" % idx,
            "[%s][dom]overlay=%s:%s[%s]"
            % (etiqueta_base, x, y, etiqueta_out)]


def _partes_marca(etiqueta_base, idx_marca, idx_dominio,
                  etiqueta_out, medio=None):
    """
    MARCA completa sobre el video ya compuesto (v2.11):
    primero el logo (o el @ en texto) FIJO — centrado en
    horizontal y un poco MÁS ABAJO del centro (centro
    vertical al 58 % del alto), al 38 % del ancho y opacidad
    0.75 — SIN moverse en todo el reel; después, si el medio
    tiene dominio (idx_dominio no es None), el dominio
    también FIJO, en la posición propia de ESE medio
    (posicion_dominio() en marcas.py: cada medio tiene la
    suya, distinta de la de los demás). Devuelve las partes
    del filtro que dejan el resultado en [etiqueta_out].
    """
    partes = [
        "[%d:v]scale=%d:-1,format=rgba,"
        "colorchannelmixer=aa=0.75[marca]"
        % (idx_marca, int(ANCHO * 0.38)),
        "[%s][marca]overlay=(W-w)/2:%s[vmf]"
        % (etiqueta_base, Y_MARCA_V29),
    ]
    if idx_dominio is None:
        partes.append("[vmf]null[%s]" % etiqueta_out)
    else:
        import marcas as marcas_mod
        posicion = (marcas_mod.posicion_dominio(medio)
                    or "arriba-izquierda")
        partes += _filtro_dominio_fijo("vmf", idx_dominio,
                                       etiqueta_out, posicion)
    return partes


# ------------------------------------------- v2.10: cortar silencios
# Pedido de José: los reels por momentos (y los tramos de live)
# deben salir MÁS ÁGILES: fuera las pausas largas. Se detectan
# los silencios del audio con el silencedetect de ffmpeg y se
# recorta de cada pausa lo que pase de lo conservado, SIN
# tocar la voz: los subtítulos se re-mapean a los tiempos
# nuevos con _mapa_tiempos_silencios para que sigan
# sincronizados.
# v2.11 (corrección de José: «se corta mucho»): el criterio
# es ahora MUCHO más suave — SOLO se recortan los silencios
# MAYORES de 3 s y se reducen a 1 s entero (en la v2.10 se
# cortaba toda pausa >0,5 s dejándola en 0,15 s).
# NO se aplica a la ruta de video corto (≤90 s): ese va
# COMPLETO y original por regla expresa de José (pipeline pasa
# cortar_silencios=False).
SILENCIO_UMBRAL_DB = "-38dB"
SILENCIO_MIN_S = 3.0        # v2.11: SOLO entran al recorte
                            # los silencios MAYORES de 3 s
SILENCIO_DETECT_S = 2.9     # la detección pide 2,9 s (un
                            # poco por debajo del mínimo)
                            # para no perder silencios de
                            # 3-4 s por el redondeo de
                            # silencedetect; el filtro final
                            # aplica el >3,0 s exacto
SILENCIO_RESPIRO_S = 1.0    # v2.11: de cada silencio
                            # recortado se CONSERVA 1,0 s
                            # entero de silencio
SILENCIO_MAX_FRACCION = 0.6  # si el «silencio» pasa del 60 %
                            # de la ventana (¿música?), no se
                            # corta nada: mejor no destrozar
                            # el reel por una mala detección.

# Tiempos del último corte, para la línea «⏱️ Reel N: …» del
# registro (v2.10: que ningún atasco sea invisible).
TIEMPOS_ULTIMO_CORTE = {"analisis": 0.0, "silencios": 0.0,
                        "render": 0.0}


def detectar_silencios(video, inicio, dur, log=None,
                       cancel_event=None):
    """
    Silencios [(s, e)] RELATIVOS al inicio de la ventana, con
    el silencedetect de ffmpeg sobre el audio del tramo. Sin
    audio o si la detección falla: lista vacía (el reel va sin
    recorte de pausas; nunca se rompe por esto).
    """
    if not _tiene_audio(video):
        return []
    cmd = ["ffmpeg", "-hide_banner", "-ss", "%.3f" % inicio,
           "-t", "%.3f" % dur, "-i", video, "-vn", "-af",
           "silencedetect=noise=%s:d=%.2f" % (SILENCIO_UMBRAL_DB,
                                              SILENCIO_DETECT_S),
           "-f", "null", "-"]
    try:
        salida = ejecutar(cmd, cancel_event=cancel_event,
                          log=None, timeout=120)
    except Exception as e:
        if log:
            log(f"  (No se pudieron detectar los silencios: "
                f"{e}; el reel va sin recorte de pausas.)")
        return []
    silencios = []
    abierto = None
    for linea in salida.splitlines():
        m = re.search(r"silence_start:\s*([\d.]+)", linea)
        if m:
            abierto = float(m.group(1))
            continue
        m = re.search(r"silence_end:\s*([\d.]+)", linea)
        if m and abierto is not None:
            silencios.append((abierto, float(m.group(1))))
            abierto = None
    if abierto is not None:
        silencios.append((abierto, float(dur)))
    return [(max(0.0, s), min(float(dur), e))
            for (s, e) in silencios
            if e - s > SILENCIO_MIN_S]


def _segmentos_conservados(dur, silencios):
    """
    Tramos que SE QUEDAN [(a, b)] relativos a la ventana tras
    recortar de cada silencio lo que pase de lo conservado
    (de una pausa [s, e] se conserva [s, s+1,0 s] — el
    segundo entero de la v2.11 — y se elimina el resto hasta
    e; si la pausa llega al final, el reel termina en ese
    segundo conservado).
    """
    conservados = []
    cursor = 0.0
    for (s, e) in sorted(silencios):
        corte = s + SILENCIO_RESPIRO_S
        if corte > cursor:
            conservados.append((cursor, corte))
        cursor = max(cursor, e)
    if cursor < dur:
        conservados.append((cursor, float(dur)))
    return [(a, b) for (a, b) in conservados if b - a >= 0.05]


def _mapa_tiempos_silencios(conservados):
    """
    Devuelve (mapa, duración_nueva): mapa(t) convierte un
    tiempo de la ventana ORIGINAL en su tiempo en el reel ya
    sin silencios (un instante dentro de una pausa eliminada
    cae en el punto del corte). Lo usan los subtítulos para
    seguir sincronizados tras el recorte.
    """
    def mapa(t):
        nuevo = 0.0
        for (a, b) in conservados:
            if t <= a:
                break
            if t < b:
                return nuevo + (t - a)
            nuevo += b - a
        return nuevo

    total = sum(b - a for a, b in conservados)
    return mapa, total


# ------------------------------------------------------------------- corte
def cortar_reel(video, ventana, segmentos, ruta_salida, ruta_ass,
                usar_nvenc=False, cancel_event=None, log=None, medio=None,
                medio_subtitulos=None, cortar_silencios=True):
    """
    Corta un reel vertical 1080x1920 A PANTALLA COMPLETA con el
    encuadre por tomas de analizar_encuadre() (v2.9: encuadre
    FIJO dentro de cada toma y REENCUADRE al cambiar la cámara;
    pantalla dividida fija si en una toma hay dos personas; el
    render sale por segmentos de toma concatenados y el cambio
    de encuadre coincide con el corte real del video, así que
    no se nota costura; sin fondo difuminado y sin cortar
    cabezas: la ventana conserva la altura completa) y
    subtítulos quemados. Si `medio` trae marca, la pone encima:
    el logo FIJO un poco bajo el centro — con su dominio
    también FIJO en la posición propia del medio si tiene
    logo y web (v2.11) — o su @ en texto fijo en esa misma
    posición si no
    tiene logo. Desde la v2.10 el flujo multimarca corta el
    máster YA con la marca de su medio quemada (los másters
    son por marca desde la v2.7: la clave de caché incluye el
    medio y los subtítulos van teñidos por marca), así que el
    máster ES el reel final y se ahorra el segundo encode
    completo que hacía aplicar_marca(). `medio_subtitulos`
    (v2.7) tiñe SOLO los subtítulos con el color de acento de
    ese medio, sin poner su logo. Verifica el resultado con
    ffprobe.
    `cortar_silencios` (v2.10): si es True, se recortan las
    pausas silenciosas largas de la ventana (ver la sección
    de silencios); pipeline lo pasa en False SOLO en la ruta
    de video corto (≤90 s: completo y original, regla de
    José). Los tiempos de cada paso quedan en
    TIEMPOS_ULTIMO_CORTE para la línea «⏱️ Reel N» del
    registro.
    """
    inicio = ventana["start"]
    dur = ventana["end"] - ventana["start"]
    TIEMPOS_ULTIMO_CORTE.update(
        {"analisis": 0.0, "silencios": 0.0, "render": 0.0})

    # --- v2.10: silencios de la ventana (antes del ASS, porque
    # los subtítulos se re-mapean a los tiempos nuevos) ---
    conservados = None
    mapa = None
    if cortar_silencios:
        t0_s = time.monotonic()
        silencios = detectar_silencios(
            video, inicio, dur, log=log, cancel_event=cancel_event)
        TIEMPOS_ULTIMO_CORTE["silencios"] = \
            time.monotonic() - t0_s
        if silencios:
            total_sil = sum(e - s for s, e in silencios)
            if total_sil <= SILENCIO_MAX_FRACCION * dur:
                cand = _segmentos_conservados(dur, silencios)
                mapa_c, dur_nueva = \
                    _mapa_tiempos_silencios(cand)
                if cand and dur_nueva >= 3.0 and \
                        dur - dur_nueva > 0.05:
                    conservados, mapa = cand, mapa_c
                    if log:
                        log(f"  ✂️ Silencios cortados: "
                            f"{len(silencios)} pausa(s) larga(s); "
                            f"el reel pasa de {dur:.0f} s a "
                            f"{dur_nueva:.0f} s (más ágil, la "
                            "voz queda intacta).")
                else:
                    mapa = None
            elif log:
                log("  (Casi todo este tramo es silencio o "
                    "música: no se cortan pausas en este reel.)")

    crear_ass(segmentos, inicio, ruta_ass,
              medio=medio_subtitulos or medio,
              fin_clip=ventana["end"], mapa_tiempos=mapa)

    t0_a = time.monotonic()
    enc = analizar_encuadre(video, inicio, dur, log=log,
                            cancel_event=cancel_event)
    TIEMPOS_ULTIMO_CORTE["analisis"] = time.monotonic() - t0_a
    con_audio = _tiene_audio(video)
    cw, ch = enc["cw"], enc["ch"]
    cw2, ch2 = enc["cw2"], enc["ch2"]
    # Piezas de video: las tomas del encuadre; si hay corte de
    # silencios, cada toma se intersecta con los tramos que se
    # conservan (la unión sigue cubriendo la voz en orden).
    if conservados:
        tramos_video = []
        for toma in enc["tomas"]:
            for (a, b) in conservados:
                p0 = max(toma["t0"], a)
                p1 = min(toma["t1"], b)
                if p1 - p0 >= 0.05:
                    tramos_video.append((p0, p1, toma))
    else:
        tramos_video = [(t["t0"], t["t1"], t)
                        for t in enc["tomas"]]
    partes = []
    piezas = []
    for i, (t0, t1, toma) in enumerate(tramos_video):
        if t1 - t0 < 0.05:
            continue
        if toma["modo"] == "dos":
            # DOS PERSONAS en esta toma: dos mitades de 1080x960,
            # cada una con su encuadre FIJO de la toma, apiladas
            # con vstack (arriba quien habla).
            for j, clave in enumerate(("arriba", "abajo")):
                x, y = toma[clave]
                partes.append(
                    "[0:v]trim=start=%.3f:end=%.3f,"
                    "setpts=PTS-STARTPTS,crop=%d:%d:%d:%d,"
                    "scale=%d:%d:flags=lanczos,setsar=1[vh%d_%d]"
                    % (t0, t1, cw2, ch2, x, y, ANCHO, ALTO // 2,
                       i, j))
            partes.append("[vh%d_0][vh%d_1]vstack=inputs=2[vp%d]"
                          % (i, i, i))
        else:
            partes.append(
                "[0:v]trim=start=%.3f:end=%.3f,"
                "setpts=PTS-STARTPTS,crop=%d:%d:%d:%d,"
                # setsar=1 (v2.10): concat exige el MISMO SAR en
                # todas las piezas; al variar el ancho del crop
                # por toma, scale dejaba SAR distintos (404:405
                # contra 1:1) y ffmpeg abortaba con error 234.
                # Forzar SAR 1:1 por pieza no cambia la imagen
                # (el tamaño final ya es 1080x1920).
                "scale=%d:%d:flags=lanczos,setsar=1[vp%d]"
                % (t0, t1, cw, ch, toma["x"], toma["y"],
                   ANCHO, ALTO, i))
        piezas.append("[vp%d]" % i)
    if not piezas:
        partes.append(
            "[0:v]trim=start=0:end=%.3f,setpts=PTS-STARTPTS,"
            "crop=%d:%d:0:0,scale=%d:%d:flags=lanczos,setsar=1[vp0]"
            % (dur, cw, ch, ANCHO, ALTO))
        piezas = ["[vp0]"]
    partes.append("%sconcat=n=%d:v=1:a=0[vcat]"
                  % ("".join(piezas), len(piezas)))
    if con_audio:
        if conservados:
            # El audio se corta EXACTAMENTE igual que el video
            # (mismos tramos conservados, en orden): la voz y
            # la imagen no se desincronizan.
            etiquetas_a = []
            for k, (a, b) in enumerate(conservados):
                partes.append(
                    "[0:a]atrim=start=%.3f:end=%.3f,"
                    "asetpts=PTS-STARTPTS[ac%d]" % (a, b, k))
                etiquetas_a.append("[ac%d]" % k)
            partes.append(
                "%sconcat=n=%d:v=0:a=1[acat]"
                % ("".join(etiquetas_a), len(etiquetas_a)))
        else:
            # El audio va entero, sin segmentar (las piezas de
            # video cubren [0, dur] completas y en orden).
            partes.append(
                "[0:a]atrim=start=0:end=%.3f,asetpts=PTS-STARTPTS"
                "[acat]" % dur)
    partes.append(
        "[vcat]subtitles='%s',format=yuv420p,"
        "setparams=range=limited:colorspace=bt709:color_primaries=bt709:"
        "color_trc=bt709[vpre]" % _ruta_para_filtro(ruta_ass))
    # Marca del medio ENCIMA del video ya compuesto (sin tocar el
    # encuadre). Logo/@ FIJO un poco bajo el centro; el DOMINIO
    # (solo medios con logo y web) también FIJO, en la posición
    # propia de ese medio (v2.11).
    dir_marca = os.path.dirname(os.path.abspath(ruta_ass))
    ruta_marca = _preparar_marca(medio, dir_marca, log=log)
    ruta_dominio = _preparar_dominio(medio, dir_marca, log=log)
    if ruta_marca:
        idx_dominio = 2 if ruta_dominio else None
        partes += _partes_marca("vpre", 1, idx_dominio, "v",
                                medio=medio)
    else:
        partes.append("[vpre]null[v]")
    filtro = ";".join(partes)

    def _cmd(codec):
        cmd = ["ffmpeg", "-y", "-ss", "%.2f" % inicio, "-i", video]
        if ruta_marca:
            cmd += ["-i", ruta_marca]
        if ruta_dominio:
            cmd += ["-i", ruta_dominio]
        cmd += ["-filter_complex", filtro, "-map", "[v]"] + codec
        if con_audio:
            cmd += ["-map", "[acat]", "-c:a", "aac", "-b:a", "128k"]
        cmd += ["-r", "30", "-color_range", "tv",
                "-movflags", "+faststart", ruta_salida]
        return cmd

    # Timeout del encode (v2.10): generoso (12× la duración
    # del reel, mínimo 300 s) pero FINITO: un encode atascado
    # se corta y cae al respaldo de CPU, y si también se
    # atasca, el reel falla con el motivo en el registro en
    # vez de quedarse «procesando» para siempre.
    t0_r = time.monotonic()
    ejecutar_encode(_cmd, usar_nvenc, cancel_event=cancel_event,
                    log=log, que="el corte del reel",
                    timeout=max(300.0, 12.0 * dur))
    TIEMPOS_ULTIMO_CORTE["render"] = time.monotonic() - t0_r
    info = _verificar_reel(ruta_salida)
    try:
        info["duracion_real"] = round(duracion_video(ruta_salida), 2)
    except Exception:
        pass
    return info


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
    (v2.10: pipeline ya NO la usa en el flujo normal — el
    máster se corta con la marca quemada en una sola pasada y
    eso ahorra un encode completo por reel; esta función
    queda como vía de compatibilidad/respaldo.)
    v2.9 (corrección de José): el LOGO va FIJO, centrado en
    horizontal y un poco MÁS ABAJO del centro (centro vertical
    al 58 % del alto), ~38 % del ancho y opacidad ~0.75, SIN
    moverse en todo el reel; el DOMINIO del medio (texto
    pequeño) también va FIJO (v2.11), en la posición propia
    de ese medio — nunca sobre el logo ni sobre los
    subtítulos — y solo en los medios CON logo y web. Si el medio NO tiene logo, su
    @ en texto queda fijo en la misma posición que el logo,
    sin dominio. Si el medio es «Sin marca», la versión es una
    copia directa del máster (sin re-encode). Verifica el
    resultado con ffprobe.
    """
    import shutil
    import tempfile
    if not medio or medio == "Sin marca":
        shutil.copy2(video_master, ruta_salida)
        return _verificar_reel(ruta_salida)
    carpeta_tmp = tempfile.mkdtemp(prefix="reels-acn-marca-")
    try:
        ruta_marca = _preparar_marca(medio, carpeta_tmp, log=log)
        if not ruta_marca:
            shutil.copy2(video_master, ruta_salida)
            return _verificar_reel(ruta_salida)
        ruta_dominio = _preparar_dominio(medio, carpeta_tmp,
                                          log=log)
        idx_dominio = 2 if ruta_dominio else None
        partes = _partes_marca("0:v", 1, idx_dominio, "mpv",
                               medio=medio)
        partes.append(
            "[mpv]format=yuv420p,"
            "setparams=range=limited:colorspace=bt709:"
            "color_primaries=bt709:color_trc=bt709[v]")
        filtro = ";".join(partes)

        def _cmd(codec):
            cmd = ["ffmpeg", "-y", "-i", video_master,
                   "-i", ruta_marca]
            if ruta_dominio:
                cmd += ["-i", ruta_dominio]
            cmd += ["-filter_complex", filtro,
                    "-map", "[v]", "-map", "0:a?"] + codec + \
                   ["-c:a", "copy", "-color_range", "tv",
                    "-movflags", "+faststart", ruta_salida]
            return cmd

        ejecutar_encode(_cmd, usar_nvenc, cancel_event=cancel_event,
                        log=log, que="la puesta de la marca",
                        timeout=300.0)
        return _verificar_reel(ruta_salida)
    finally:
        shutil.rmtree(carpeta_tmp, ignore_errors=True)

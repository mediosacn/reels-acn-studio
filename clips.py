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


def detectar_momentos(segmentos, duracion_total, n_clips, dur_clip):
    """
    segmentos: lista de dicts {start, end, text} de TODO el video.
    Devuelve hasta n_clips ventanas {start, end, texto, puntos},
    ordenadas de mejor a peor puntuación, sin solaparse.
    """
    if duracion_total <= 0:
        return []
    if duracion_total <= dur_clip + 2:
        texto = " ".join(s["text"] for s in segmentos)
        return [{"start": 0.0, "end": duracion_total, "texto": texto,
                 "puntos": 1.0}]

    candidatas = []
    if segmentos:
        for i, seg in enumerate(segmentos):
            inicio = seg["start"]
            fin = inicio
            textos = []
            for seg2 in segmentos[i:]:
                fin = seg2["end"]
                textos.append(seg2["text"])
                if fin - inicio >= dur_clip:
                    break
            if fin - inicio > dur_clip * 1.3:      # ventana demasiado larga
                fin = inicio + dur_clip
            if fin > duracion_total:
                fin = duracion_total
            if fin - inicio < min(10, dur_clip * 0.4):  # demasiado corta
                continue
            texto = " ".join(textos)
            candidatas.append({
                "start": round(inicio, 2), "end": round(fin, 2),
                "texto": texto,
                "puntos": _puntuar(texto, fin - inicio),
            })
    if not candidatas:
        # Sin transcripción útil: ventanas repartidas por todo el video
        paso = duracion_total / max(n_clips, 1)
        for k in range(n_clips):
            ini = k * paso
            candidatas.append({"start": round(ini, 2),
                               "end": round(min(ini + dur_clip, duracion_total), 2),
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


def crear_ass(segmentos, inicio_clip, ruta_ass):
    """ASS con los subtítulos del clip (tiempos relativos al inicio del clip)."""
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
        "Style: ACN,Arial,64,&H00FFFFFF,&H0000FFFF,&H00000000,&H96000000,"
        "-1,0,0,0,100,100,0,0,1,4,1,2,60,60,260,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text",
    ]
    for s in segmentos:
        ini = max(0.0, s["start"] - inicio_clip)
        fin = max(ini + 0.3, s["end"] - inicio_clip)
        texto = _ass_escape(s["text"])
        if not texto:
            continue
        # Partir líneas largas en bloques de ~32 caracteres
        palabras = texto.split()
        bloques, actual = [], ""
        for p in palabras:
            if len(actual) + len(p) + 1 > 32 and actual:
                bloques.append(actual)
                actual = p
            else:
                actual = (actual + " " + p).strip()
        if actual:
            bloques.append(actual)
        texto_ass = "\\N".join(bloques[:3])
        lineas.append("Dialogue: 0,%s,%s,ACN,,0,0,0,,%s" %
                      (_ass_tiempo(ini), _ass_tiempo(fin), texto_ass))
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))
    return ruta_ass


def _ruta_para_filtro(ruta):
    """Escapa la ruta para el filtro subtitles de ffmpeg."""
    r = os.path.abspath(ruta).replace("\\", "/")
    r = r.replace(":", "\\:").replace("'", "\\'")
    return r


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


# ------------------------------------------------------------------ marca
def _png_marca_texto(nombre, ruta_png):
    """
    Genera un PNG transparente con el NOMBRE del medio en texto limpio
    (franja oscura semitransparente + letras blancas), con OpenCV
    (sin dependencias nuevas). Se usa cuando el medio no tiene logo.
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
    la carpeta «marcas»; si no, el nombre en texto), o None si el
    proyecto va «Sin marca».
    """
    if not medio or medio == "Sin marca":
        return None
    import marcas as marcas_mod
    logo = marcas_mod.buscar_logo(medio)
    if logo:
        if log:
            log(f"  Marca: logo de {medio} ({os.path.basename(logo)})")
        return logo
    ruta = os.path.join(ruta_tmp_dir, "marca-texto.png")
    _png_marca_texto(medio, ruta)
    if log:
        log(f"  Marca: nombre de {medio} en texto (sin logo en la "
            "carpeta marcas)")
    return ruta


# ------------------------------------------------------------------- corte
def cortar_reel(video, ventana, segmentos, ruta_salida, ruta_ass,
                usar_nvenc=False, cancel_event=None, log=None, medio=None):
    """
    Corta un reel vertical 1080x1920 A PANTALLA COMPLETA: encuadre
    9:16 FIJO centrado en la persona (sin fondo difuminado, sin paneo
    y sin cortar cabezas: la ventana conserva la altura completa) y
    subtítulos quemados. Si `medio` trae marca, la pone como marca
    de agua en el CENTRO (logo de la carpeta marcas o el nombre en
    texto); en el flujo multimarca se llama con medio=None para el
    máster limpio y la marca se aplica después con aplicar_marca().
    Verifica el resultado con ffprobe.
    """
    inicio = ventana["start"]
    dur = ventana["end"] - ventana["start"]
    crear_ass(segmentos, inicio, ruta_ass)

    tray, cw, ch, _fuente = calcular_trayectoria(
        video, inicio, dur, log=log, cancel_event=cancel_event)
    con_audio = _tiene_audio(video)

    tray = [(t0, t1, x, y) for (t0, t1, x, y) in tray if t1 - t0 >= 0.05]
    if not tray:
        tray = [(0.0, dur, 0, 0)]
    partes = []
    for i, (t0, t1, x, y) in enumerate(tray):
        partes.append(
            "[0:v]trim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS,"
            "crop=%d:%d:%d:%d,scale=%d:%d:flags=lanczos[v%d]"
            % (t0, t1, cw, ch, x, y, ANCHO, ALTO, i))
        if con_audio:
            partes.append(
                "[0:a]atrim=start=%.3f:end=%.3f,asetpts=PTS-STARTPTS[a%d]"
                % (t0, t1, i))
    n = len(tray)
    if con_audio:
        # concat con audio exige las etiquetas INTERCALADAS: v0 a0 v1 a1…
        etiquetas = "".join("[v%d][a%d]" % (i, i) for i in range(n))
        partes.append("%sconcat=n=%d:v=1:a=1[vcat][acat]"
                      % (etiquetas, n))
    else:
        etiquetas_v = "".join("[v%d]" % i for i in range(n))
        partes.append("%sconcat=n=%d:v=1:a=0[vcat]" % (etiquetas_v, n))
    partes.append(
        "[vcat]subtitles='%s',format=yuv420p,"
        "setparams=range=limited:colorspace=bt709:color_primaries=bt709:"
        "color_trc=bt709[vpre]" % _ruta_para_filtro(ruta_ass))
    # Marca del medio como marca de agua EN EL CENTRO (v2.4, pedido
    # de José; sin tocar el encuadre: va ENCIMA del video ya
    # compuesto, ~38 % del ancho y opacidad ~0.75).
    ruta_marca = _preparar_marca(
        medio, os.path.dirname(os.path.abspath(ruta_ass)), log=log)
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
        if ruta_marca:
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
    reel MÁSTER limpio (ya cortado, con subtítulos y encuadre fijo),
    poniendo encima su logo (carpeta «marcas») o su nombre en texto.
    v2.4 (pedido de José): la marca va como MARCA DE AGUA EN EL
    CENTRO de la pantalla (centrada horizontal y verticalmente),
    ~38 % del ancho y opacidad ~0.75, para que se vea la marca sin
    tapar a la persona. Es un re-encode rápido: no se repite
    descarga, transcripción ni detección de momentos.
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

# -*- coding: utf-8 -*-
"""
pipeline.py — Orquesta el proceso completo de un proyecto (sin GUI):

VIDEO NORMAL (o live ya terminado):
  1. Obtener el video COMPLETO con yt-dlp.
  2. Transcribir todo el video (faster-whisper, español).
  3. Detectar los N mejores momentos de todo el video.
  4. Cortar los reels verticales 1080x1920 A PANTALLA COMPLETA 9:16
     (encuadre FIJO centrado en la persona; ver clips.py) con
     subtítulos quemados: UNA vez como máster limpio por clip.
  5. MULTIMARCA (v2.2; REELS DISTINTOS en v2.5): cada medio elegido
     recibe sus propios reels de MOMENTOS DIFERENTES del video
     (pool de C×B momentos repartidos en round-robin por ranking;
     ya NO es el mismo reel repetido con otro logo). Cada marca
     corta su máster de sus momentos, con su logo/nombre encima,
     en su carpeta SalidaReels/<MEDIO>/<proyecto-fecha-hora>/ y
     con sus textos.txt / textos.json generados desde SUS momentos
     (quinto hashtag = el de esa marca). Si el video no tiene
     suficientes momentos distintos, se completa reutilizando los
     mejores y queda avisado en el registro.
  6. Borrar el video original y los temporales.

NUNCA SOBRESCRIBIR (v2.2 — bug corregido): cada corrida crea su
propia carpeta de proyecto con fecha Y HORA (irrepetible), y si un
archivo reel-XX.mp4 ya existiera en la carpeta destino, la
numeración continúa desde el siguiente número libre en vez de
pisarlo (antes la carpeta era solo por día y título y la
numeración volvía a reel-01 en cada corrida: la segunda corrida
borraba los reels de la primera).

AUTORREPARACIÓN Y GRABACIÓN (v2.6 — pedido de José: «si una cosa
genera un error, que busque una solución»):
  * La cadena de estrategias de descarga crece: impersonación de
    Chrome (si está el paquete curl-cffi), más clientes de YouTube
    (mweb, web_safari) y combos con impersonación; y si TODO falla
    con el bloqueo de robot, se ESPERA 60 s y se recorre la cadena
    una segunda vez (los bloqueos suelen ser por ráfaga).
  * Si ni así se puede DESCARGAR, se GRABA: se obtiene la
    dirección directa del flujo (con las mismas estrategias) y
    ffmpeg lo captura a disco a velocidad de red; esa grabación
    pasa a ser la fuente del proyecto. Solo si también la
    grabación es imposible termina el proyecto, con el error
    explicado en español.
  * El LIVE ya grababa por tramos, pero la dirección directa del
    stream se pedía SIN estrategias: ahora se obtiene con la
    cadena de desbloqueo completa, y el respaldo de captura
    completa del live también usa la cadena.
  * Las carpetas temporales de cada proyecto viven ahora en la
    carpeta de trabajo «Trabajo» (junto a la app/.exe), para que
    el botón «Borrar archivos descargados» de la web pueda borrar
    de una vez LAS CARPETAS COMPLETAS de descargas/grabaciones
    que queden (la salida de reels NUNCA se toca).

LIVE EN CURSO (v1.3 — corrección de José: NO esperar a que termine):
  1. Se GRABA la transmisión en TRAMOS de N minutos (defecto 5,
     configurable: «minutos por tramo de live») — nunca se
     «descarga» un live en curso. Mecanismo: se pide a yt-dlp la
     dirección directa del stream CON la cadena de estrategias de
     desbloqueo y ffmpeg la graba con copia de flujo segmentada
     (`-f segment -segment_time …`) en archivos tramo-XXX.ts (TS
     resiste cortes: el último tramo parcial también se
     aprovecha). Si no se puede obtener la dirección directa,
     respaldo: yt-dlp captura el live completo (también con la
     cadena) y al final se segmenta el archivo local (los reels
     salen por tramos, pero al terminar la captura; queda avisado
     en el log).
  2. En cuanto un tramo se COMPLETA (aparece el siguiente o ffmpeg
     termina), ese tramo se procesa (transcribir → mejores momentos
     → reels) MIENTRAS ffmpeg sigue grabando el siguiente tramo.
     Los reels van apareciendo en la carpeta del proyecto durante
     la transmisión. Cantidad en live (CORREGIDO en v2.10): la
     cantidad de clips que eligió José es el TOTAL del live POR
     MARCA, no «por tramo»: se sigue grabando y generando tramo
     a tramo hasta completar los pedidos o hasta que el live
     termine, y lo que un tramo no pudo dar (pocos momentos
     completos) lo compensan los tramos siguientes. Por tramo
     manda solo el tope físico de lo que cabe en el tramo según
     el rango de duración. Si el live termina antes de completar,
     el registro lo dice con claridad (cuántos salieron de
     cuántos se pidieron, por marca).
  3. Al terminar el live (o al pulsar Detener), se procesa el último
     tramo parcial y se cierra el proyecto con textos.txt acumulado.

Uso por línea de comandos (para pruebas):
  python pipeline.py --url https://... --clips 5 --dur-min 45 --dur-max 60
  python pipeline.py --archivo video.mp4 --clips 3 --dur-min 60 --dur-max 90
  python pipeline.py --archivo video.mp4 --live-simulado \
      --minutos-tramo 0.25 --clips 2 --dur-min 45 --dur-max 60

La duración de cada clip es un RANGO (v2.7): defecto de 45 a
60 segundos; la ventana cierra al final de una frase completa
dentro del rango.

NOVEDADES v2.7 (cinco cambios de José; la IA de cortes sigue
aparcada):
  * Sin logo, la marca del medio es su @ en texto (marcas.py).
  * Subtítulos por marca: cues de máximo 2 líneas × 3-4
    palabras con tiempos por palabra, en el color de acento
    de cada medio.
  * Duración por RANGOS (45-60 / 60-90 / personalizado) con
    cierre en frase completa (normal y live).
  * Video de 90 s o menos: se usa COMPLETO y original en
    cada marca (un reel por marca, sin buscar momentos).
  * Manifiesto «manifiesto-reels.json» en la carpeta de
    salida (y copia en la carpeta de cada corrida): todos
    los reels listos con medio, ruta, título, descripción,
    hashtags, duración, link, fecha y estado, para que una
    IA externa los elija y los programe por marca.
"""
import argparse
import datetime
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import clips as clips_mod
import textos as textos_mod
from clips import Cancelado

DURACIONES_SUGERIDAS = [15, 30, 45, 59, 60, 90]
DURACION_DEFECTO = 59
DURACION_MIN, DURACION_MAX = 5, 90
MINUTOS_TRAMO_DEFECTO = 5

# DURACIÓN POR RANGOS (v2.7 — pedido de José): la duración de
# cada reel ya no es un número fijo, sino un RANGO «de A a B
# segundos»: la ventana se ajusta a la transcripción y cierra
# al final de una frase completa dentro del rango (ver
# clips.detectar_momentos). Rangos de la página: 45-60 (defecto)
# y 60-90, más rango personalizado mín–máx.
RANGOS_DURACION = {"45-60": (45, 60), "60-90": (60, 90)}
RANGO_DEFECTO = RANGOS_DURACION["45-60"]
RANGO_MIN_SEG, RANGO_MAX_SEG = 10, 120


def validar_duracion(segundos):
    try:
        d = int(round(float(segundos)))
    except (TypeError, ValueError):
        raise ValueError("La duración debe ser un número de segundos.")
    if d < DURACION_MIN or d > DURACION_MAX:
        raise ValueError(
            f"La duración de cada clip debe estar entre {DURACION_MIN} y "
            f"{DURACION_MAX} segundos (recibido: {d}).")
    return d


def validar_rango(dur_min, dur_max=None):
    """
    Valida un rango de duración (v2.7) y lo devuelve como
    tupla (mín, máx) de enteros. Acepta también la forma texto
    «45-60» y, si dur_max es None, un número fijo (mín == máx,
    compatibilidad con la duración fija de versiones previas).
    """
    if isinstance(dur_min, str) and "-" in dur_min and dur_max is None:
        partes = dur_min.split("-", 1)
        dur_min, dur_max = partes[0], partes[1]
    try:
        dmin = int(round(float(dur_min)))
        dmax = int(round(float(dur_max))) if dur_max is not None else dmin
    except (TypeError, ValueError):
        raise ValueError("El rango de duración debe ser dos números "
                         "de segundos (mínimo y máximo).")
    if dmin < RANGO_MIN_SEG or dmax > RANGO_MAX_SEG or dmin > dmax:
        raise ValueError(
            f"El rango de cada reel debe ir de {RANGO_MIN_SEG} a "
            f"{RANGO_MAX_SEG} segundos y el mínimo no puede pasar "
            f"al máximo (recibido: {dmin}–{dmax}).")
    return (dmin, dmax)


def _texto_rango(rango):
    """«45 a 60» para textos y registros, desde tupla o número."""
    if isinstance(rango, (tuple, list)):
        return f"{rango[0]} a {rango[1]}"
    return str(rango)


def _nombre_seguro(texto, maximo=60):
    texto = re.sub(r"[^\w\sáéíóúñüÁÉÍÓÚÑÜ-]", "", texto or "", flags=re.UNICODE)
    texto = re.sub(r"\s+", "-", texto.strip())
    return (texto[:maximo].strip("-") or "proyecto")


def _yt_dlp_base():
    if getattr(sys, "frozen", False):
        # Dentro del .exe, sys.executable es el propio .exe: se invoca
        # con la bandera interna que server.py despacha a yt_dlp.main().
        return [sys.executable, "--hijo-ytdlp", "--no-playlist",
                "--no-warnings", "--retries", "3"]
    return [sys.executable, "-m", "yt_dlp", "--no-playlist",
            "--no-warnings", "--retries", "3"]


# ------------------------------------- descarga: cadena de estrategias
# v2.4 (error real en la PC de José): YouTube a veces responde
# «Sign in to confirm you're not a bot» y la descarga normal muere.
# Se prueba una CADENA de estrategias en orden hasta que una sirva,
# registrando en el log cuál funcionó; el detalle técnico queda en
# el registro y el usuario solo ve un mensaje claro en español.
# v2.6: la cadena crece (impersonación de Chrome vía curl-cffi,
# clientes mweb y web_safari, combos con impersonación) y, si todo
# falla CON EL BLOQUEO DE ROBOT, se espera 60 s y se recorre la
# cadena UNA vez más (esos bloqueos suelen ser por ráfaga).

ESPERA_REINTENTO_SEG = 60

_IMPERSONATE = None


def _impersonate_disponible():
    """
    True si está el paquete curl-cffi (habilita --impersonate de
    yt-dlp: las peticiones se disfrazan de Chrome de verdad). Si el
    paquete no está en runtime, las estrategias de impersonación
    se saltan sin morir.
    """
    global _IMPERSONATE
    if _IMPERSONATE is None:
        try:
            import curl_cffi  # noqa: F401
            _IMPERSONATE = True
        except Exception:
            _IMPERSONATE = False
    return _IMPERSONATE


def _es_youtube(url):
    u = (url or "").lower()
    return "youtube.com" in u or "youtu.be" in u


# ------------------------------------------------ carpeta de trabajo
def carpeta_trabajo():
    """
    Carpeta de TRABAJO/descargas de la app (v2.6): aquí viven las
    carpetas temporales de cada proyecto (videos descargados o
    grabados, tramos de live y restos). Por defecto es «Trabajo»
    junto al programa (en el .exe, junto al .exe); el servidor web
    la fija con la variable de entorno REELS_DIR_TRABAJO. El botón
    «Borrar archivos descargados» de la página borra las carpetas
    completas que queden aquí dentro (nunca la carpeta de salida).
    """
    base = os.environ.get("REELS_DIR_TRABAJO")
    if not base:
        if getattr(sys, "frozen", False):
            raiz = os.path.dirname(os.path.abspath(sys.executable))
        else:
            raiz = os.path.dirname(os.path.abspath(__file__))
        base = os.path.join(raiz, "Trabajo")
    os.makedirs(base, exist_ok=True)
    return base


def _ruta_cookies_txt():
    """cookies.txt junto al programa (.exe) o junto a pipeline.py."""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    ruta = os.path.join(base, "cookies.txt")
    return ruta if os.path.isfile(ruta) else None


def _estrategias_descarga(url):
    """
    Estrategias para leer/descargar con yt-dlp, en orden:
    1) normal; 2) impersonación de Chrome (si hay curl-cffi);
    3) clientes alternativos de YouTube (solo YouTube: android_vr,
    tv, ios, mweb, web_safari); 4) impersonación + cliente mweb
    (solo YouTube); 5) cookies del navegador del usuario (chrome,
    edge, firefox, brave); 6) impersonación + cookies de Chrome;
    7) cookies.txt junto al programa, si existe.
    Devuelve [(nombre legible, argumentos extra), …].
    """
    estrategias = [("descarga normal", [])]
    imp = _impersonate_disponible()
    if imp:
        estrategias.append((
            "impersonación de Chrome (disfraz de navegador)",
            ["--impersonate", "chrome"]))
    if _es_youtube(url):
        for cliente in ("android_vr", "tv", "ios", "mweb",
                        "web_safari"):
            estrategias.append((
                f"cliente alternativo de YouTube ({cliente})",
                ["--extractor-args",
                 f"youtube:player_client={cliente}"]))
        if imp:
            estrategias.append((
                "impersonación de Chrome + cliente mweb",
                ["--impersonate", "chrome", "--extractor-args",
                 "youtube:player_client=mweb"]))
    for navegador in ("chrome", "edge", "firefox", "brave"):
        estrategias.append((
            f"cookies del navegador ({navegador})",
            ["--cookies-from-browser", navegador]))
    if imp:
        estrategias.append((
            "impersonación de Chrome + cookies de Chrome",
            ["--impersonate", "chrome",
             "--cookies-from-browser", "chrome"]))
    ruta_cookies = _ruta_cookies_txt()
    if ruta_cookies:
        estrategias.append((
            "archivo cookies.txt junto al programa",
            ["--cookies", ruta_cookies]))
    return estrategias


def _ejecutar_con_estrategias(url, funcion, log=None, que="descargar",
                              cancel_event=None, reintentar=True):
    """
    Corre funcion(argumentos_extra) probando la cadena de estrategias
    hasta que una funcione; el log dice cuál sirvió. Si TODAS fallan
    y fue el bloqueo «Sign in to confirm…», se espera
    ESPERA_REINTENTO_SEG segundos y se recorre la cadena UNA vez más
    (v2.6: los bloqueos por ráfaga suelen ceder). Si aun así fallan,
    lanza un mensaje claro en español (el detalle técnico solo va
    al registro).
    """
    estrategias = _estrategias_descarga(url)
    ultimo_detalle = ""
    hubo_bloqueo_bot = False
    vueltas = 2 if reintentar else 1
    for vuelta in range(1, vueltas + 1):
        if vuelta > 1:
            if log:
                log(f"  ⏳ YouTube está bloqueando por ráfaga: se "
                    f"esperan {ESPERA_REINTENTO_SEG} s y se recorre "
                    "toda la cadena una vez más…")
            for _ in range(ESPERA_REINTENTO_SEG):
                if cancel_event is not None and cancel_event.is_set():
                    raise Cancelado("Cancelado por el usuario.")
                time.sleep(1)
        for nombre, extra in estrategias:
            if log:
                log(f"  Probando estrategia: {nombre}…")
            try:
                resultado = funcion(extra)
            except clips_mod.Cancelado:
                raise
            except Exception as e:  # noqa: BLE001 - sigue la siguiente
                ultimo_detalle = str(e)
                if ("Sign in to confirm" in ultimo_detalle
                        or "not a bot" in ultimo_detalle):
                    hubo_bloqueo_bot = True
                if log:
                    log(f"  La estrategia «{nombre}» no funcionó: "
                        + ultimo_detalle[-400:].replace("\n", " "))
                continue
            if log:
                log(f"  Estrategia que funcionó: {nombre}.")
            return resultado
        if not hubo_bloqueo_bot:
            break  # sin bloqueo de robot, la 2ª vuelta no aporta
    if hubo_bloqueo_bot:
        if log:
            log("  Detalle técnico del bloqueo de YouTube: "
                + ultimo_detalle[-800:])
        raise RuntimeError(
            "YouTube bloqueó la descarga de este video incluso usando "
            "tu sesión del navegador y esperando un minuto para "
            "reintentarlo. Abre el video en tu navegador para "
            "confirmar que se ve; si sigue fallando, deja un "
            "archivo cookies.txt junto al programa (ver el LEEME) y "
            "vuelve a intentarlo.")
    raise RuntimeError(
        f"No se pudo {que} con ninguna estrategia. "
        "Detalle: " + ultimo_detalle[-400:])


def info_remota(url, log=None):
    """Metadatos del link (título, si es live, duración)."""
    def _intento(extra):
        cmd = _yt_dlp_base() + extra + ["--dump-single-json", url]
        out = subprocess.run(cmd, capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             timeout=180)
        if out.returncode != 0:
            raise RuntimeError((out.stderr or out.stdout)[-1500:])
        return json.loads(out.stdout)
    return _ejecutar_con_estrategias(url, _intento, log=log,
                                      que="leer el link")


def es_live(info):
    return bool(info.get("is_live")) or info.get("live_status") in (
        "is_live", "is_upcoming")


def _titulo_desde_url(url):
    """Título de respaldo cuando ni los metadatos se pudieron leer."""
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/)([\w-]{6,})",
                  url or "")
    return f"video-{m.group(1)}" if m else "video-grabado"


def descargar(url, carpeta_tmp, info=None, cancel_event=None, log=None):
    """
    Descarga el video COMPLETO (video normal o live ya terminado).
    Devuelve (ruta_video, info). Para lives EN CURSO no se usa esta
    función: ver procesar_proyecto_live().

    AUTORREPARACIÓN (v2.6): si la descarga falla por TODAS las
    estrategias (incluida la segunda vuelta tras esperar un
    minuto), NO se rinde: intenta GRABAR el video desde su flujo
    directo con ffmpeg (ver _grabar_vod) y usa esa grabación como
    fuente del proyecto.
    """
    log = log or (lambda m: print(m))
    if info is None:
        try:
            info = info_remota(url, log=log)
        except Exception as e:  # noqa: BLE001 - se sigue sin metadatos
            log(f"  No se pudo leer la información del link ({e}); "
                "se intentará obtener el video igualmente.")
            info = {}
    plantilla = os.path.join(carpeta_tmp, "original.%(ext)s")

    def _intento(extra):
        # Limpia restos de un intento anterior (archivos .part, etc.)
        for nombre in os.listdir(carpeta_tmp):
            if nombre.startswith("original."):
                try:
                    os.remove(os.path.join(carpeta_tmp, nombre))
                except OSError:
                    pass
        cmd = _yt_dlp_base() + extra + [
            "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
            "--merge-output-format", "mp4",
            "-o", plantilla, url,
        ]
        clips_mod.ejecutar(cmd, cancel_event=cancel_event, log=log)
        video = _buscar_video(carpeta_tmp)
        if not video:
            raise RuntimeError(
                "La descarga terminó pero no se encontró el video.")
        return video

    try:
        video = _ejecutar_con_estrategias(
            url, _intento, log=log, que="descargar el video",
            cancel_event=cancel_event)
    except clips_mod.Cancelado:
        raise
    except RuntimeError as e:
        log(f"⚠️ Descargar no se pudo por ninguna vía ({e}). "
            "Buscando otra solución: se intentará GRABAR el video "
            "desde su flujo…")
        video = _grabar_vod(url, carpeta_tmp,
                            cancel_event=cancel_event, log=log)
        log("🎥 No se pudo descargar, pero el video quedó GRABADO "
            "desde su flujo: el proyecto sigue con esa grabación.")
    if not info.get("title"):
        info["title"] = _titulo_desde_url(url)
    return video, info


def _buscar_video(carpeta_tmp):
    for nombre in sorted(os.listdir(carpeta_tmp)):
        if (nombre.startswith("original.")
                or nombre.startswith("original-")) \
                and not nombre.endswith(".part"):
            return os.path.join(carpeta_tmp, nombre)
    return None


# ------------------------------------- respaldo: GRABAR el flujo
_UA_NAVEGADOR = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/131.0.0.0 Safari/537.36")


def _url_directa_con_estrategias(url, log=None,
                                 formato="b[height<=1080]/b"):
    """
    Direcciones directas del flujo (yt-dlp -g) probando la cadena
    de estrategias (UNA sola vuelta: si esto falla, el llamador
    tiene su propio respaldo). Devuelve la lista de URLs (1 si el
    flujo es combinado; 2 si video y audio van por separado) o
    None si ninguna estrategia lo consiguió.
    """
    def _intento(extra):
        cmd = _yt_dlp_base() + extra + ["-f", formato, "-g", url]
        out = subprocess.run(cmd, capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             timeout=180)
        lineas = [l.strip() for l in (out.stdout or "").splitlines()
                  if l.strip().startswith("http")]
        if out.returncode != 0 or not lineas:
            raise RuntimeError(
                (out.stderr or out.stdout or "sin salida")[-1200:])
        return lineas

    try:
        return _ejecutar_con_estrategias(
            url, _intento, log=log, que="obtener el flujo del video",
            reintentar=False)
    except Exception as e:  # noqa: BLE001 - el llamador decide
        if log:
            log(f"  No se pudo obtener la dirección del flujo: {e}")
        return None


def _grabar_vod(url, carpeta_tmp, cancel_event=None, log=None):
    """
    RESPALDO DE GRABACIÓN (v2.6): cuando descargar es imposible,
    se obtiene la dirección directa del flujo y ffmpeg lo CAPTURA
    a disco. No es tiempo real: si el flujo es progresivo o HLS,
    ffmpeg lo guarda a velocidad de red (minutos, no la duración
    del video). Devuelve la ruta de la grabación. Si tampoco se
    puede grabar, lanza un error claro en español.
    """
    log = log or (lambda m: print(m))
    urls = _url_directa_con_estrategias(
        url, log=log, formato="bv*[height<=1080]+ba/b[height<=1080]/b")
    if not urls:
        raise RuntimeError(
            "No se pudo descargar ni GRABAR este video: YouTube "
            "bloqueó también la grabación (no dejó obtener el "
            "flujo). Prueba más tarde o deja un cookies.txt junto "
            "al programa (ver el LEEME).")
    destino = os.path.join(carpeta_tmp, "original-grabado.mp4")
    cmd = ["ffmpeg", "-y"]
    for u in urls[:2]:
        cmd += ["-user_agent", _UA_NAVEGADOR,
                "-reconnect", "1", "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5", "-i", u]
    if len(urls) >= 2:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    # El video se copia tal cual; el audio se NORMALIZA a AAC:
    # si el flujo viene en HLS (segmentos TS con AAC-ADTS) o en
    # WebM/Opus, copiar el audio sin más dejaría un «mp4» con el
    # audio inválido para el resto del proceso.
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "160k", destino]
    log("  Grabando el flujo con ffmpeg (captura a velocidad de "
        "red, no en tiempo real)…")
    clips_mod.ejecutar(cmd, cancel_event=cancel_event, log=log)
    if not os.path.isfile(destino) \
            or os.path.getsize(destino) < 100_000:
        raise RuntimeError(
            "La grabación del flujo no produjo un video válido: "
            "YouTube bloqueó también la grabación de este video.")
    try:
        dur_grab = clips_mod.duracion_video(destino)
    except Exception:
        dur_grab = 0
    if dur_grab <= 0:
        raise RuntimeError(
            "La grabación del flujo no produjo un video válido: "
            "YouTube bloqueó también la grabación de este video.")
    return destino


# ------------------------------------------------------------ textos
def _escribir_textos(carpeta_proyecto, titulo, url, resultados,
                     duracion_clip, nota="", medio=None):
    with open(os.path.join(carpeta_proyecto, "textos.txt"), "w",
              encoding="utf-8") as f:
        f.write(f"PROYECTO: {titulo}\n")
        if medio and medio != "Sin marca":
            f.write(f"MEDIO: {medio}\n")
        if url:
            f.write(f"LINK: {url}\n")
        f.write(f"CLIPS: {len(resultados)} de "
                f"{_texto_rango(duracion_clip)} s\n")
        if nota:
            f.write(nota + "\n")
        f.write("\n")
        for r in resultados:
            f.write(textos_mod.bloque_texto(r["numero"], r))
            f.write("\n")
    with open(os.path.join(carpeta_proyecto, "textos.json"), "w",
              encoding="utf-8") as f:
        json.dump({"proyecto": titulo, "link": url,
                   "rango_duracion_s": (_texto_rango(duracion_clip)
                                        if isinstance(
                                            duracion_clip,
                                            (tuple, list))
                                        else duracion_clip),
                   "reels": resultados}, f, ensure_ascii=False, indent=2)


# ------------------------------------------------------------ marcas
def _normalizar_medios(medios, medio=None):
    """
    Devuelve la lista de medios de la corrida (multimarca v2.2):
    sin duplicados, validada contra marcas.MEDIOS y con «Sin marca»
    como valor por defecto. Acepta la lista `medios` o el `medio`
    único de las versiones anteriores.
    """
    import marcas as marcas_mod
    if medios:
        lista = list(medios)
    elif medio:
        lista = [medio]
    else:
        lista = ["Sin marca"]
    salida = []
    for m in lista:
        m = (str(m).strip() if m is not None else "") or "Sin marca"
        if m not in marcas_mod.MEDIOS:
            m = "Sin marca"
        if m not in salida:
            salida.append(m)
    return salida or ["Sin marca"]


def _nombre_carpeta_medio(medio):
    """Nombre de la carpeta de un medio: legible (@MediosACN,
    Diario Libertad…) y válido como carpeta en Windows y Linux."""
    nombre = re.sub(r'[\\/:*?"<>|]', "-", medio or "Sin marca").strip()
    return nombre or "Sin marca"


def _carpeta_proyecto(carpeta_salida, titulo, medio=None, sello=None):
    """
    Carpeta de UNA corrida para UN medio (v2.2):
        <salida>/<MEDIO>/<titulo>-<AAAA-MM-DD-HHMMSS>/
    El sello lleva fecha Y HORA: cada corrida es irrepetible y
    NUNCA pisa la carpeta de otra corrida del mismo video (esa era
    la causa del bug de sobrescritura: antes la carpeta era solo
    <fecha>/<titulo> y se reutilizaba todo el día). Si aun así la
    carpeta existiera (dos corridas en el mismo segundo), se añade
    sufijo -2, -3… hasta encontrar un nombre libre.
    """
    sello = sello or datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    base = os.path.join(carpeta_salida, _nombre_carpeta_medio(medio))
    nombre = f"{_nombre_seguro(titulo)}-{sello}"
    carpeta = os.path.join(base, nombre)
    n = 2
    while os.path.exists(carpeta):
        carpeta = os.path.join(base, f"{nombre}-{n}")
        n += 1
    os.makedirs(carpeta)
    return carpeta


def _ruta_reel_libre(carpeta, numero):
    """
    Segunda defensa anti-sobrescritura: devuelve (numero, ruta) del
    primer reel-<numero>.mp4 que NO exista ya en la carpeta,
    avanzando la numeración si hace falta en vez de pisar un reel.
    """
    while True:
        ruta = os.path.join(carpeta, f"reel-{numero:02d}.mp4")
        if not os.path.exists(ruta):
            return numero, ruta
        numero += 1


def _escribir_textos_todos(carpetas, resultados_por_medio, titulo, url,
                           duracion_clip, nota=""):
    """Escribe textos.txt/json en la carpeta de CADA medio."""
    for medio, carpeta in carpetas.items():
        _escribir_textos(carpeta, titulo, url,
                         resultados_por_medio.get(medio, []),
                         duracion_clip, nota=nota, medio=medio)


def _total_reels(resultados_por_medio):
    return sum(len(v) for v in resultados_por_medio.values())


# ------------------------------------- manifiesto para otra IA
NOMBRE_MANIFIESTO = "manifiesto-reels.json"


def _entradas_manifiesto(carpetas, resultados_por_medio, titulo, url,
                         archivo_origen=None):
    """
    Entradas del manifiesto (v2.7 — CAMBIO 5 de José: «una forma
    donde se organicen los reels para que otra IA que tengo los
    elija y los programe para ser publicados en dichas marcas»).
    Una entrada por reel listo, con todo lo que una IA externa
    necesita para elegir y programar: medio, ruta del archivo,
    título, descripción, hashtags, duración, link fuente,
    fecha/hora de creación y estado «listo».
    """
    creado = datetime.datetime.now().isoformat(timespec="seconds")
    entradas = {}
    for medio, carpeta in carpetas.items():
        lista = []
        for r in resultados_por_medio.get(medio, []):
            ruta = os.path.abspath(os.path.join(carpeta, r["archivo"]))
            # v2.10: ya NO hay clave «portada» (la portada se
            # eliminó a pedido de José). Las entradas viejas
            # del manifiesto global que sí la tengan se quedan
            # como están: aquí solo se construyen las nuevas.
            lista.append({
                "medio": medio,
                "ruta": ruta,
                "archivo": r["archivo"],
                "titulo": r.get("titulo", ""),
                "descripcion": r.get("descripcion", ""),
                "hashtags": r.get("hashtags", []),
                # Duración REAL del archivo (v2.10: con el
                # corte de silencios el reel dura menos que
                # su ventana original); si no se midió, la de
                # la ventana.
                "duracion_seg": round(
                    float(r.get("duracion_real") or
                          (float(r.get("fin_seg", 0)) -
                           float(r.get("inicio_seg", 0)))), 1),
                "link": url or "",
                # v2.7 (CAMBIO 8): de dónde salió el video —
                # «link» o «archivo local» (+ su nombre
                # original en la PC del usuario).
                "fuente": "link" if url else "archivo local",
                "archivo_origen": archivo_origen or "",
                "proyecto": titulo,
                "creado": creado,
                # La rellena _planificar_horas al actualizar el
                # manifiesto (v2.7, CAMBIO 7).
                "hora_sugerida": None,
                "estado": "listo",
            })
        entradas[medio] = lista
    return entradas


def _tz_santo_domingo():
    """Zona America/Santo_Domingo (UTC-4 fijo si falta tzdata)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Santo_Domingo")
    except Exception:
        return datetime.timezone(datetime.timedelta(hours=-4))


def _minuto_humano(dt):
    """Ajusta a un minuto con pinta humana: nunca redondo
    (los múltiplos de 5 — :00, :05, :10… — huelen a robot)."""
    while dt.minute % 5 == 0:
        dt += datetime.timedelta(minutes=1)
    return dt


MAX_REELS_POR_DIA = 12


def _clave_tema(entrada):
    """El «tema» de un reel: su video fuente (el link; si fue
    archivo local, el proyecto/título del video)."""
    return entrada.get("link") or entrada.get("proyecto") or ""


def _planificar_horas(nuevas, existentes, log=None):
    """
    HORARIOS ESCALONADOS (v2.7 — CAMBIO 7, con la corrección
    de José): asigna a cada reel NUEVO del manifiesto su
    «hora_sugerida» (fecha+hora ISO, America/Santo_Domingo)
    con estas reglas:
      * MÁXIMO 12 REELS POR DÍA entre todo el manifiesto:
        el plan reparte lo pendiente en días de hasta 12
        publicaciones; lo que no cabe pasa a los días
        siguientes (contando lo ya asignado ese día).
      * La restricción de horarios es POR VIDEO FUENTE
        (tema): los reels que salen del MISMO link deben
        quedar en horarios DISTINTOS entre sí (separación
        típica de 45 a 90 minutos). Si de un video salen
        10 reels, esos 10 se dividen en horarios y días
        diferentes.
      * Reels de videos DISTINTOS SÍ pueden compartir la
        misma hora, aunque sean de marcas distintas o de
        la misma: publicar a la vez no es problema; lo que
        no puede repetirse a la misma hora es el mismo tema.
      * Minutos nunca redondos (7:12, 9:47, 13:23…) y
        ventana del día 7:00–21:30.
      * La secuencia parte de la hora de creación de la
        corrida; si se crea de noche, empieza al día
        siguiente a las 7 y pico.
      * Las horas YA asignadas en el manifiesto no cambian
        jamás: el plan nuevo se calcula en los huecos
        libres (ver _actualizar_manifiesto). El cálculo es
        determinista por corrida (semilla: creación + tema).
    """
    tz = _tz_santo_domingo()
    ahora = datetime.datetime.now(tz)

    def ventana(dia):
        ini = dia.replace(hour=7, minute=0, second=0, microsecond=0)
        fin = dia.replace(hour=21, minute=30, second=0,
                          microsecond=0)
        return ini, fin

    # Estado previo: publicaciones por día y horas por tema
    por_dia = {}
    horas_tema = {}
    for e in existentes or []:
        hs = e.get("hora_sugerida")
        if not hs:
            continue
        try:
            dt = datetime.datetime.fromisoformat(hs)
        except ValueError:
            continue
        por_dia[dt.date()] = por_dia.get(dt.date(), 0) + 1
        horas_tema.setdefault(_clave_tema(e), []).append(dt)

    por_tema = {}
    for e in nuevas:
        por_tema.setdefault(_clave_tema(e), []).append(e)

    for tema, lista in por_tema.items():
        rng = random.Random(
            f"reels-acn|{lista[0].get('creado', '')}|{tema}")
        desfase = rng.randint(3, 26)
        ini_hoy, fin_hoy = ventana(ahora)
        cursor = max(ahora + datetime.timedelta(minutes=6),
                     ini_hoy) + datetime.timedelta(minutes=desfase)
        if cursor > fin_hoy:
            ini, _f = ventana(ahora + datetime.timedelta(days=1))
            cursor = ini + datetime.timedelta(
                minutes=desfase + rng.randint(0, 8))
        ocupadas_tema = list(horas_tema.get(tema, []))
        for e in lista:
            while True:
                slot = _minuto_humano(cursor)
                _ini, fin = ventana(slot)
                if slot > fin:  # se acabó el día: mañana 7 y pico
                    ini, _f = ventana(
                        slot + datetime.timedelta(days=1))
                    cursor = ini + datetime.timedelta(
                        minutes=rng.randint(2, 17))
                    continue
                if por_dia.get(slot.date(), 0) >= MAX_REELS_POR_DIA:
                    # Día lleno (12): este reel pasa al día siguiente
                    ini, _f = ventana(
                        slot + datetime.timedelta(days=1))
                    cursor = ini + datetime.timedelta(
                        minutes=rng.randint(2, 17))
                    continue
                # Choque de TEMA: mismo video a la misma hora (o
                # demasiado pegado) ese mismo día → se empuja
                # hasta quedar a 45+ min de los suyos.
                choque = [h for h in ocupadas_tema
                          if h.date() == slot.date()
                          and abs((slot - h).total_seconds()) < 45 * 60]
                if choque:
                    cursor = max(choque) + datetime.timedelta(
                        minutes=45 + rng.randint(0, 15))
                    continue
                break
            e["hora_sugerida"] = slot.isoformat()
            ocupadas_tema.append(slot)
            por_dia[slot.date()] = por_dia.get(slot.date(), 0) + 1
            cursor = slot + datetime.timedelta(
                minutes=rng.randint(45, 90))
    return nuevas


def _actualizar_manifiesto(carpeta_salida, carpetas,
                           resultados_por_medio, titulo, url, log=None,
                           archivo_origen=None):
    """
    Actualiza el manifiesto GLOBAL «manifiesto-reels.json» de la
    carpeta de salida AÑADIENDO los reels nuevos (clave: la ruta
    del archivo; sin duplicar y sin borrar los anteriores) y
    deja una copia en la carpeta de la corrida de cada medio
    con los reels de esa corrida. Devuelve la ruta del global.
    """
    log = log or (lambda m: print(m))
    entradas = _entradas_manifiesto(carpetas, resultados_por_medio,
                                    titulo, url,
                                    archivo_origen=archivo_origen)
    nuevas = [e for lista in entradas.values() for e in lista]
    if not nuevas:
        return None
    ruta_global = os.path.join(carpeta_salida, NOMBRE_MANIFIESTO)
    datos = {"version": 1, "reels": []}
    if os.path.isfile(ruta_global):
        try:
            with open(ruta_global, encoding="utf-8") as f:
                previo = json.load(f)
            if isinstance(previo, dict) and \
                    isinstance(previo.get("reels"), list):
                datos = previo
            elif isinstance(previo, list):
                datos = {"version": 1, "reels": previo}
        except Exception:
            log("⚠️ El manifiesto anterior no se pudo leer; se "
                "empieza uno nuevo (los reels viejos no se tocan).")
            datos = {"version": 1, "reels": []}
    por_ruta = {e.get("ruta"): e for e in datos["reels"] if e.get("ruta")}
    # CAMBIO 7: los reels que YA están en el manifiesto se
    # respetan TAL CUAL (su hora_sugerida no se toca jamás);
    # solo entran los nuevos, y su plan se calcula en los
    # huecos libres: tope de 12 por día contando los ya
    # asignados, y sin chocar en hora con los de su mismo
    # video fuente (tema).
    nuevas_reales = [e for e in nuevas if e["ruta"] not in por_ruta]
    _planificar_horas(nuevas_reales, datos["reels"], log=log)
    for e in nuevas_reales:
        por_ruta[e["ruta"]] = e
    datos["reels"] = sorted(por_ruta.values(),
                            key=lambda e: e.get("creado", ""))
    datos["actualizado"] = datetime.datetime.now().isoformat(
        timespec="seconds")
    datos["total"] = len(datos["reels"])
    with open(ruta_global, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)
    # Copia de la corrida en la carpeta de cada medio (con las
    # horas ya asignadas: se toma la entrada final del global)
    for medio, carpeta in carpetas.items():
        if not entradas.get(medio):
            continue
        finales = [por_ruta.get(e["ruta"], e)
                   for e in entradas[medio]]
        copia = {"version": 1, "medio": medio, "proyecto": titulo,
                 "link": url or "",
                 "generado": datos["actualizado"],
                 "reels": finales}
        with open(os.path.join(carpeta, NOMBRE_MANIFIESTO), "w",
                  encoding="utf-8") as f:
            json.dump(copia, f, ensure_ascii=False, indent=2)
    log(f"📋 Manifiesto de reels actualizado ({len(nuevas_reales)} "
        f"nuevo(s), {datos['total']} en total): {ruta_global}")
    return ruta_global


# --------------------------------------- núcleo: de un video a reels
def _generar_reels(video, carpetas, carpeta_tmp, n_clips,
                   rango, modelo, resultados_por_medio,
                   cancel_event=None, log=None, progreso=None,
                   etiqueta="", limites_por_medio=None):
    """
    Transcribe `video` UNA vez y genera los reels de TODOS los
    medios de `carpetas` (dict medio -> carpeta de esa marca en
    esta corrida). `rango` es la tupla (mín, máx) de duración de
    cada reel (v2.7): cada ventana cierra al final de una frase
    completa dentro del rango.

    REELS DISTINTOS POR MARCA (v2.5 — pedido de José: «un reel
    nuevo por cada marca seleccionada, no puede ser el mismo»):
    con B marcas y C clips por proyecto se necesitan C×B momentos
    DIFERENTES. El detector devuelve un pool amplio de candidatos
    (C×B con margen, ordenados de mejor a peor puntuación) y los
    momentos se REPARTEN entre las marcas en round-robin por
    ranking (marca 1: rangos 1, B+1, 2B+1…; marca 2: rangos 2,
    B+2…), así cada marca recibe C momentos PROPIOS y la calidad
    queda repartida. Cada marca corta SU máster de SUS momentos
    (los másters se cachean por momento solo para el relleno) y
    genera sus textos desde la transcripción de SUS momentos.
    Con UNA sola marca el comportamiento es el de siempre: los
    C mejores momentos.

    Si el pool no alcanza para C×B (video corto o con pocos
    momentos cortables), se completa reutilizando los mejores
    momentos y queda constancia clara en el registro; el proyecto
    NUNCA falla por eso.

    Los resultados se acumulan en resultados_por_medio
    (dict medio -> lista), CONTINUANDO la numeración de cada medio
    según lo ya acumulado y sin pisar nunca un archivo existente
    (clave para el live en tramos y para la defensa
    anti-sobrescritura). Devuelve cuántos reels nuevos generó
    (sumando medios).

    `limites_por_medio` (v2.10 — arreglo del live): topes
    PROPIOS por marca para ESTA llamada (en el live, lo que le
    falta a cada marca para llegar a los clips pedidos en
    total, topado por lo que cabe en el tramo); sin él, cada
    marca recibe hasta `n_clips` como siempre.

    v2.10 — rapidez y anti-atasco: el máster se corta YA con la
    marca de su medio quemada (una sola pasada de encode; el
    segundo encode de aplicar_marca desaparece), cada reel
    lleva su línea de tiempos «⏱️ Reel N: análisis… render…»
    al registro, y si UN reel falla se anota y se sigue con
    los demás en vez de matar el proyecto.
    """
    log = log or (lambda m: print(m))
    if limites_por_medio is not None and \
            sum(max(0, int(v)) for v in
                limites_por_medio.values()) <= 0:
        log(f"  {etiqueta}Ya están todos los reels pedidos; "
            "este tramo no necesita generar más.")
        return 0
    dur_total = clips_mod.duracion_video(video)
    import transcribir as tr
    segmentos, _ = tr.transcribir(
        video, carpeta_tmp, nombre_modelo=modelo,
        cancel_event=cancel_event, log=log,
        progreso=(lambda f, m: progreso(f, m)) if progreso else None)
    medios_lista = list(carpetas.keys())
    n_marcas = len(medios_lista)
    # Tope de momentos por marca en ESTA llamada: el de siempre
    # (n_clips) o el propio del live (lo que le falta a cada
    # marca para completar los pedidos en total).
    if limites_por_medio is not None:
        topes = {m: max(0, int(limites_por_medio.get(m, 0)))
                 for m in medios_lista}
    else:
        topes = {m: n_clips for m in medios_lista}
    necesarios = sum(topes.values())
    if n_marcas > 1:
        # Pool con margen sobre C×B (el detector puede descartar
        # ventanas por solape al ir pidiendo más).
        pool_objetivo = necesarios + max(2, necesarios // 2)
    else:
        pool_objetivo = necesarios
    log(f"  {etiqueta}Duración de cada reel: de {rango[0]} a "
        f"{rango[1]} s, cerrando siempre con la idea completa "
        "(sin cortar frases a la mitad).")
    # IA LOCAL DE CORTES (v3.0): primero intenta la IA que corre
    # en la propia PC (elige los momentos POR IDEAS COMPLETAS y
    # escribe el copy de los mejores). Si la IA no está
    # disponible o falla, devuelve None y se usa el sistema de
    # reglas de siempre: el proyecto NUNCA se bloquea por la IA.
    pool = None
    try:
        import ia as ia_mod
        pool = ia_mod.seleccionar_con_ia(
            segmentos, dur_total, pool_objetivo, rango[0],
            rango[1], log=log, cancel_event=cancel_event)
    except Cancelado:
        raise
    except Exception as e:  # noqa: BLE001 - respaldo total
        log(f"  {etiqueta}La IA de cortes no pudo trabajar en "
            f"este proyecto ({e}); se usan las reglas de "
            "siempre.")
        pool = None
    if not pool:
        pool = clips_mod.detectar_momentos(segmentos, dur_total,
                                           pool_objetivo, rango[0],
                                           rango[1], log=log)
    if not pool:
        log(f"  {etiqueta}Sin momentos cortables en este video/tramo.")
        return 0

    # -------- Reparto round-robin por ranking entre las marcas ----
    asignados = {m: [] for m in medios_lista}
    for rango, momento in enumerate(pool):
        medio = medios_lista[rango % n_marcas]
        if len(asignados[medio]) < topes[medio]:
            asignados[medio].append(momento)
    if n_marcas > 1:
        if len(pool) >= necesarios:
            log(f"  {etiqueta}Reparto multimarca: {len(pool)} "
                f"momentos distintos en el pool; cada una de las "
                f"{n_marcas} marcas recibe sus momento(s) "
                f"PROPIOS (ningún reel se repite entre marcas).")
        else:
            log(f"  ⚠️ {etiqueta}El video no tuvo suficientes "
                f"momentos distintos: se necesitaban {necesarios} "
                f"y solo hubo {len(pool)}; algunos reels se "
                f"repiten entre marcas.")
            # Relleno: cada marca se completa con los mejores
            # momentos del pool que ELLA no tenga ya (nunca se
            # duplica un momento dentro de la misma marca).
            for medio in medios_lista:
                propios = {(m["start"], m["end"])
                           for m in asignados[medio]}
                for momento in pool:
                    if len(asignados[medio]) >= topes[medio]:
                        break
                    clave = (momento["start"], momento["end"])
                    if clave not in propios:
                        asignados[medio].append(momento)
                        propios.add(clave)
        for medio in medios_lista:
            rangos = ", ".join(
                f"{m['start']:.0f}s–{m['end']:.0f}s"
                for m in asignados[medio])
            log(f"  {etiqueta}{medio}: {len(asignados[medio])} "
                f"momento(s) propios → {rangos}")

    nvenc = clips_mod.hay_nvenc()
    log("Render: " + ("NVENC (tarjeta NVIDIA)" if nvenc
                      else "CPU (libx264)"))
    carpeta_masters = os.path.join(carpeta_tmp, "masters")
    os.makedirs(carpeta_masters, exist_ok=True)
    # La clave incluye el MEDIO (v2.7): los subtítulos del máster
    # van teñidos con el color de acento de SU marca, así que un
    # mismo momento reutilizado por otra marca se corta de nuevo
    # con los subtítulos de esa marca. Desde la v2.10 el máster
    # se corta ADEMÁS con la marca quemada (medio=medio): el
    # máster ES el reel final de esa marca (una sola pasada de
    # encode por reel; el segundo encode de aplicar_marca y la
    # portada desaparecen).
    masters = {}   # (start, end, medio) -> (ruta, info) del máster
    nuevos = 0
    for medio, carpeta_proyecto in carpetas.items():
        for momento in asignados[medio]:
            if cancel_event is not None and cancel_event.is_set():
                raise Cancelado("Cancelado por el usuario.")
            t0_reel = time.monotonic()
            clave = (momento["start"], momento["end"], medio)
            try:
                if clave not in masters:
                    i_master = len(masters) + 1
                    segs_clip = [s for s in segmentos
                                 if s["end"] > momento["start"]
                                 and s["start"] < momento["end"]]
                    log(f"Cortando reel {i_master} {etiqueta}"
                        f"({momento['start']:.0f}s–"
                        f"{momento['end']:.0f}s) para {medio}…")
                    ruta_master = os.path.join(
                        carpeta_masters, f"master-{i_master:02d}.mp4")
                    ruta_ass = os.path.join(
                        carpeta_tmp, f"master-{i_master:02d}.ass")
                    info_master = clips_mod.cortar_reel(
                        video, momento, segs_clip, ruta_master,
                        ruta_ass, usar_nvenc=nvenc,
                        cancel_event=cancel_event, log=log,
                        medio=medio, medio_subtitulos=medio)
                    masters[clave] = (ruta_master, info_master)
                ruta_master, info_reel = masters[clave]
                numero, ruta_reel = _ruta_reel_libre(
                    carpeta_proyecto,
                    len(resultados_por_medio[medio]) + 1)
                datos = textos_mod.generar_textos(
                    momento["texto"], "", numero, medio=medio,
                    copy_ia=momento.get("copy"))
                shutil.copy2(ruta_master, ruta_reel)
                resultados_por_medio[medio].append({
                    "numero": numero,
                    "archivo": os.path.basename(ruta_reel),
                    "medio": medio,
                    "inicio_seg": momento["start"],
                    "fin_seg": momento["end"],
                    "duracion_real": info_reel.get("duracion_real"),
                    "puntos": round(momento["puntos"], 2),
                    "verificacion": info_reel, **datos,
                })
                nuevos += 1
                tp = clips_mod.TIEMPOS_ULTIMO_CORTE
                log(f"⏱️ Reel {numero} ({medio}){etiqueta}: "
                    f"análisis {tp['analisis']:.0f} s · silencios "
                    f"{tp['silencios']:.0f} s · render "
                    f"{tp['render']:.0f} s · total "
                    f"{time.monotonic() - t0_reel:.0f} s")
            except Cancelado:
                raise
            except Exception as e:
                # v2.10: un reel malo (un encode que falló o se
                # cortó por tiempo) ya NO mata el proyecto: se
                # anota el motivo y se sigue con los demás.
                log(f"  ⚠️ Un reel de {medio} "
                    f"({momento['start']:.0f}s–{momento['end']:.0f}s) "
                    f"no se pudo hacer: {e}. Se sigue con los "
                    "demás reels.")
                continue
    return nuevos


def _generar_reel_completo(video, carpetas, carpeta_tmp, modelo,
                           resultados_por_medio, dur_total,
                           cancel_event=None, log=None, progreso=None):
    """
    VIDEO CORTO (v2.7 — CAMBIO 4 de José): si el video dura
    90 s o menos, NO se buscan momentos ni se corta: se produce
    UN reel por cada marca elegida usando el video COMPLETO tal
    cual (reformateado a 9:16 pantalla completa con el encuadre
    fijo de siempre, su marca al centro, subtítulos con el
    formato nuevo y textos de su transcripción). En este caso
    SÍ es el mismo contenido en todas las marcas: es la
    excepción pedida a la regla de momentos distintos.
    Devuelve cuántos reels generó (uno por marca).
    """
    log = log or (lambda m: print(m))
    log("📎 Video corto: se usa completo y original en cada "
        "marca (sin buscar momentos ni cortar).")
    import transcribir as tr
    segmentos, _ = tr.transcribir(
        video, carpeta_tmp, nombre_modelo=modelo,
        cancel_event=cancel_event, log=log,
        progreso=(lambda f, m: progreso(f, m)) if progreso else None)
    texto_todo = " ".join(s["text"] for s in segmentos)
    ventana = {"start": 0.0, "end": dur_total, "texto": texto_todo,
               "puntos": 1.0}
    nvenc = clips_mod.hay_nvenc()
    nuevos = 0
    for medio, carpeta_proyecto in carpetas.items():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelado("Cancelado por el usuario.")
        t0_reel = time.monotonic()
        ruta_master = os.path.join(carpeta_tmp,
                                   f"master-completo-{nuevos + 1:02d}.mp4")
        ruta_ass = os.path.join(carpeta_tmp,
                                f"master-completo-{nuevos + 1:02d}.ass")
        log(f"Cortando el video completo para {medio} "
            f"({dur_total:.0f}s, sin cortes)…")
        try:
            # v2.10: una sola pasada (la marca va quemada en el
            # máster) y SIN corte de silencios: el video corto
            # va COMPLETO y original, regla expresa de José.
            info_reel = clips_mod.cortar_reel(
                video, ventana, segmentos, ruta_master, ruta_ass,
                usar_nvenc=nvenc, cancel_event=cancel_event,
                log=log, medio=medio, medio_subtitulos=medio,
                cortar_silencios=False)
            numero, ruta_reel = _ruta_reel_libre(
                carpeta_proyecto,
                len(resultados_por_medio[medio]) + 1)
            datos = textos_mod.generar_textos(texto_todo, "",
                                              numero, medio=medio)
            shutil.copy2(ruta_master, ruta_reel)
            resultados_por_medio[medio].append({
                "numero": numero,
                "archivo": os.path.basename(ruta_reel),
                "medio": medio,
                "inicio_seg": 0.0,
                "fin_seg": dur_total,
                "duracion_real": info_reel.get("duracion_real"),
                "puntos": 1.0,
                "verificacion": info_reel, **datos,
            })
            nuevos += 1
            tp = clips_mod.TIEMPOS_ULTIMO_CORTE
            log(f"⏱️ Reel {numero} ({medio}): análisis "
                f"{tp['analisis']:.0f} s · render {tp['render']:.0f} "
                f"s · total {time.monotonic() - t0_reel:.0f} s")
        except Cancelado:
            raise
        except Exception as e:
            log(f"  ⚠️ El reel completo de {medio} no se pudo "
                f"hacer: {e}. Se sigue con las demás marcas.")
            continue
    return nuevos


# ---------------------------------------------------- proyecto normal
def _titulo_de_archivo(ruta):
    """
    Título de un proyecto de ARCHIVO LOCAL (v2.7, CAMBIO 8):
    primero el título de los METADATOS del video, si lo trae;
    si no, el nombre del archivo limpio: sin extensión y con
    los guiones/rayas convertidos en espacios
    («mi-video_final.mp4» → «Mi video final»).
    """
    titulo = ""
    try:
        salida = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format_tags=title", "-of", "json", ruta],
            capture_output=True, text=True, timeout=30).stdout
        datos = json.loads(salida or "{}")
        tags = (datos.get("format", {}) or {}).get("tags", {}) or {}
        titulo = str(tags.get("title") or "").strip()
    except Exception:
        titulo = ""
    if not titulo:
        base = os.path.splitext(os.path.basename(ruta))[0]
        base = re.sub(r"[-_]+", " ", base)
        base = re.sub(r"\s+", " ", base).strip()
        titulo = (base[:1].upper() + base[1:]) if base \
            else "Video local"
    return titulo


def procesar_proyecto(url=None, archivo=None, n_clips=5, duracion_clip=None,
                      carpeta_salida=".", nombre_modelo=None,
                      minutos_tramo=MINUTOS_TRAMO_DEFECTO,
                      cancel_event=None, log=None, progreso=None,
                      medio=None, medios=None, rango=None):
    """
    Procesa UN proyecto. Si el link es un LIVE en curso, lo delega a
    procesar_proyecto_live() (tramos, sin esperar al final del live).
    `medios` es la lista de marcas de la corrida (multimarca v2.2);
    `medio` (uno solo) se sigue aceptando por compatibilidad.
    `rango` (v2.7) es la tupla (mín, máx) de duración de cada
    reel; `duracion_clip` fijo se acepta por compatibilidad y se
    convierte en rango (ese valor, ese valor).
    Si el video dura 90 s o menos, se usa COMPLETO en cada marca
    (v2.7, CAMBIO 4), sin buscar momentos.
    Devuelve dict con «carpetas» (medio -> carpeta), «carpeta» (la
    del primer medio, compatibilidad), la lista total de reels y
    la ruta del «manifiesto» de reels (v2.7, CAMBIO 5).
    """
    log = log or (lambda m: print(m))
    progreso = progreso or (lambda f, m="": None)
    if rango is None:
        rango = (validar_rango(duracion_clip)
                 if duracion_clip is not None else RANGO_DEFECTO)
    else:
        rango = validar_rango(rango[0], rango[1])
    n_clips = max(1, int(n_clips))
    modelo = (nombre_modelo or os.environ.get("REELS_MODELO_WHISPER")
              or "medium")
    lista_medios = _normalizar_medios(medios, medio)

    info_previa = None
    if url and not archivo:
        try:
            info_previa = info_remota(url, log=log)
        except Exception as e:  # noqa: BLE001 - no rendirse aquí
            log(f"⚠️ No se pudo leer la información del link: {e}\n"
                "Se intentará descargar/grabar el video igualmente "
                "(autorreparación v2.6).")
        if info_previa and es_live(info_previa):
            return procesar_proyecto_live(
                url, info=info_previa, n_clips=n_clips,
                rango=rango, carpeta_salida=carpeta_salida,
                nombre_modelo=modelo, minutos_tramo=minutos_tramo,
                cancel_event=cancel_event, log=log, progreso=progreso,
                medios=lista_medios)

    clips_mod.anunciar_modo_gpu(log)
    carpeta_tmp = tempfile.mkdtemp(prefix="reels-acn-",
                                   dir=carpeta_trabajo())
    try:
        progreso(0.02, "Obteniendo el video completo…")
        archivo_origen = None
        if archivo:
            # CAMBIO 8 (v2.7): proyecto de ARCHIVO LOCAL (subido
            # desde la PC o pasado como archivo): NO hay
            # descarga ni estrategias ni grabación; la fuente
            # es el propio archivo (se copia a la carpeta de
            # trabajo y todo lo demás es igual).
            ruta_local = os.path.abspath(archivo)
            destino = os.path.join(carpeta_tmp, "original" +
                                   os.path.splitext(ruta_local)[1])
            shutil.copy2(ruta_local, destino)
            video = destino
            archivo_origen = os.path.basename(ruta_local)
            titulo = _titulo_de_archivo(ruta_local)
            log(f"Archivo local: {ruta_local}")
        else:
            log(f"Descargando video completo: {url}")
            video, info = descargar(url, carpeta_tmp, info=info_previa,
                                    cancel_event=cancel_event, log=log)
            titulo = info.get("title") or info.get("id") or "proyecto"
        dur_total = clips_mod.duracion_video(video)
        log(f"Video listo: {dur_total/60:.1f} min. Se analizará COMPLETO.")
        if len(lista_medios) > 1:
            log(f"Multimarca: saldrán reels para {len(lista_medios)} "
                f"medios de una sola corrida: "
                f"{', '.join(lista_medios)}. Cada medio recibirá "
                f"reels de momentos DISTINTOS del video (v2.5).")

        sello = datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
        carpetas = {m: _carpeta_proyecto(carpeta_salida, titulo,
                                         medio=m, sello=sello)
                    for m in lista_medios}
        resultados_por_medio = {m: [] for m in lista_medios}
        progreso(0.15, "Transcribiendo y cortando…")
        if dur_total <= 90.5:
            # CAMBIO 4 (v2.7): video corto → completo en cada marca
            _generar_reel_completo(
                video, carpetas, carpeta_tmp, modelo,
                resultados_por_medio, dur_total,
                cancel_event=cancel_event, log=log,
                progreso=lambda f, m: progreso(0.15 + 0.8 * f, m))
            nota = ("Video corto (90 s o menos): se usó COMPLETO y "
                    "original en cada marca, sin cortar.")
        else:
            _generar_reels(video, carpetas, carpeta_tmp, n_clips,
                           rango, modelo, resultados_por_medio,
                           cancel_event=cancel_event, log=log,
                           progreso=lambda f, m: progreso(
                               0.15 + 0.8 * f, m))
            nota = (f"Video completo analizado ({dur_total/60:.1f} "
                    f"min). Reels de {_texto_rango(rango)} s, cada "
                    "uno cerrando con la idea completa.")
        todos = [r for m in lista_medios
                 for r in resultados_por_medio[m]]
        if not todos:
            raise RuntimeError("No se encontró ningún momento para cortar.")
        _escribir_textos_todos(
            carpetas, resultados_por_medio, titulo, url, rango,
            nota=nota)
        manifiesto = _actualizar_manifiesto(
            carpeta_salida, carpetas, resultados_por_medio, titulo,
            url, log=log, archivo_origen=archivo_origen)
        progreso(1.0, "Proyecto terminado")
        log(f"✅ Proyecto terminado: {len(todos)} reels "
            f"({len(lista_medios)} marca(s)) en "
            f"{'; '.join(carpetas.values())}")
        return {"carpeta": carpetas[lista_medios[0]],
                "carpetas": carpetas, "reels": todos,
                "titulo": titulo, "manifiesto": manifiesto}
    finally:
        shutil.rmtree(carpeta_tmp, ignore_errors=True)


# ------------------------------------------------------- live en tramos
def _url_directa_stream(url, log=None):
    """
    Dirección directa del stream (un solo flujo) vía yt-dlp -g,
    probando la CADENA DE ESTRATEGIAS de desbloqueo (v2.6: antes
    se pedía sin estrategias y un live bloqueado por YouTube caía
    directo al respaldo lento o moría).
    """
    urls = _url_directa_con_estrategias(url, log=log)
    return urls[0] if urls else None


def _listar_tramos(carpeta):
    return sorted(os.path.join(carpeta, n) for n in os.listdir(carpeta)
                  if re.match(r"tramo-\d+\.ts$", n))


def procesar_proyecto_live(url, info=None, n_clips=5, duracion_clip=None,
                           carpeta_salida=".", nombre_modelo=None,
                           minutos_tramo=MINUTOS_TRAMO_DEFECTO,
                           cancel_event=None, log=None, progreso=None,
                           archivo_simulado=None, medio=None,
                           medios=None, rango=None):
    """
    LIVE EN TRAMOS: graba la transmisión en tramos de `minutos_tramo`
    minutos y procesa cada tramo en cuanto se completa, mientras la
    grabación sigue. Al final procesa el último tramo parcial.
    `rango` (v2.7) es la tupla (mín, máx) de duración de cada
    reel del live; `duracion_clip` fijo se acepta por
    compatibilidad. `archivo_simulado` (solo pruebas): un archivo
    local actúa como fuente «en vivo» (ver _productor_simulado).
    """
    log = log or (lambda m: print(m))
    progreso = progreso or (lambda f, m="": None)
    if rango is None:
        rango = (validar_rango(duracion_clip)
                 if duracion_clip is not None else RANGO_DEFECTO)
    else:
        rango = validar_rango(rango[0], rango[1])
    modelo = (nombre_modelo or os.environ.get("REELS_MODELO_WHISPER")
              or "medium")
    seg_tramo = max(30.0, float(minutos_tramo) * 60.0) \
        if not archivo_simulado else max(5.0, float(minutos_tramo) * 60.0)
    # v2.10: por tramo manda solo el TOPE FÍSICO (cuántos reels
    # del rango caben en un tramo); la cantidad pedida es el
    # total del live por marca (ver _faltan/_limites_tramo).
    tope_por_tramo = max(1, int(seg_tramo // rango[1]) or 1)
    titulo = (info or {}).get("title") or "live"
    lista_medios = _normalizar_medios(medios, medio)
    clips_mod.anunciar_modo_gpu(log)
    sello = datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    carpetas = {m: _carpeta_proyecto(carpeta_salida, titulo, medio=m,
                                     sello=sello)
                for m in lista_medios}
    carpeta_proyecto = carpetas[lista_medios[0]]  # compatibilidad
    carpeta_tmp = tempfile.mkdtemp(prefix="reels-acn-live-",
                                   dir=carpeta_trabajo())
    carpeta_tramos = os.path.join(carpeta_tmp, "tramos")
    os.makedirs(carpeta_tramos, exist_ok=True)
    resultados_por_medio = {m: [] for m in lista_medios}
    nota = (f"Live: {n_clips} reel(s) pedidos por marca EN TOTAL, "
            f"sacados de los tramos de {minutos_tramo:g} min a "
            "medida que se grababan.")

    def _faltan():
        """Cuántos reels le faltan a cada marca para llegar a
        los pedidos (el objetivo del live, v2.10)."""
        return {m: max(0, n_clips - len(resultados_por_medio[m]))
                for m in lista_medios}

    def _limites_tramo():
        """Límites por marca para el próximo tramo: lo que le
        falta a cada una, topado por lo que cabe en el tramo."""
        return {m: min(f, tope_por_tramo)
                for m, f in _faltan().items()}

    def _cumplido():
        return all(v <= 0 for v in _faltan().values())

    try:
        log(f"🔴 LIVE en tramos de {minutos_tramo:g} min: se buscan "
            f"{n_clips} reel(s) por marca EN TOTAL (de "
            f"{_texto_rango(rango)} s), tramo a tramo, DURANTE la "
            "transmisión; de cada tramo salen los que falten.")
        progreso(0.05, "Grabando el live en tramos…")

        # ---------------- Productor: grabación segmentada ----------------
        proc = None
        hilo_sim = None
        detener_sim = threading.Event()
        if archivo_simulado:
            hilo_sim = threading.Thread(
                target=_productor_simulado,
                args=(archivo_simulado, carpeta_tramos, seg_tramo, log),
                kwargs={"stop_event": detener_sim},
                daemon=True)
            hilo_sim.start()
        else:
            stream = _url_directa_stream(url, log=log)
            if stream:
                ruta_log_ff = os.path.join(carpeta_tmp, "grabacion.log")
                log_ff = open(ruta_log_ff, "w", encoding="utf-8")
                cmd = ["ffmpeg", "-y", "-i", stream, "-c", "copy",
                       "-f", "segment", "-segment_time", str(int(seg_tramo)),
                       "-reset_timestamps", "1",
                       os.path.join(carpeta_tramos, "tramo-%03d.ts")]
                proc = subprocess.Popen(cmd, stdout=log_ff,
                                        stderr=subprocess.STDOUT)
                if info and info.get("is_live"):
                    log("Grabando desde el stream en vivo "
                        "(la dirección directa ya incluye el inicio "
                        "cuando la plataforma lo ofrece).")
            else:
                log("⚠️ No se pudo obtener la dirección directa del "
                    "stream ni con las estrategias de desbloqueo. "
                    "Respaldo: se captura el live completo con yt-dlp "
                    "(también con la cadena de estrategias) y se "
                    "segmenta al terminar la captura.")

        def grabando():
            if hilo_sim is not None:
                return hilo_sim.is_alive()
            if proc is not None:
                return proc.poll() is None
            return False

        # ------------- Consumidor: procesar tramos completados -------------
        procesados = set()
        n_tramo = 0
        objetivo_cumplido = False
        while True:
            if cancel_event is not None and cancel_event.is_set():
                log("Deteniendo la grabación del live; se procesará "
                    "lo grabado hasta ahora.")
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                detener_sim.set()
                # Pasada final: procesar los tramos que queden,
                # incluido el último parcial (el TS resiste el corte).
                for tramo in _listar_tramos(carpeta_tramos):
                    if tramo in procesados or _cumplido():
                        continue
                    procesados.add(tramo)
                    n_tramo += 1
                    _procesar_tramo(
                        tramo, n_tramo, carpetas, carpeta_tmp,
                        _limites_tramo(), rango, modelo,
                        resultados_por_medio, cancel_event, log)
                    _escribir_textos_todos(carpetas,
                                           resultados_por_medio, titulo,
                                           url, rango, nota=nota)
                break
            tramos = _listar_tramos(carpeta_tramos)
            # Un tramo está completo si ya existe el siguiente, o si la
            # grabación terminó (o, en el respaldo, si ya se segmentó).
            completos = tramos[:-1] if grabando() else tramos
            for tramo in completos:
                if tramo in procesados or _cumplido():
                    continue
                procesados.add(tramo)
                n_tramo += 1
                nuevos = _procesar_tramo(
                    tramo, n_tramo, carpetas, carpeta_tmp,
                    _limites_tramo(), rango, modelo,
                    resultados_por_medio, cancel_event, log)
                _escribir_textos_todos(carpetas, resultados_por_medio,
                                       titulo, url, rango,
                                       nota=nota)
                if nuevos:
                    log(f"🟢 Tramo {n_tramo} listo: {nuevos} reel(es) "
                        f"nuevo(s); ya van "
                        f"{_total_reels(resultados_por_medio)} en "
                        f"{carpeta_proyecto} (el live sigue).")
                progreso(min(0.95, 0.1 + 0.1 * n_tramo),
                         f"Tramo {n_tramo} procesado "
                         f"({_total_reels(resultados_por_medio)} reels)")
            if _cumplido():
                # v2.10: ya están los reels pedidos: se deja de
                # grabar y se cierra el proyecto (no se sigue
                # grabando un live ya aprovechado).
                objetivo_cumplido = True
                log(f"✅ Ya están los {n_clips} reel(es) pedidos "
                    "por marca: se deja de grabar el live.")
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                detener_sim.set()
                break
            if not grabando():
                # Última pasada por si apareció el tramo final
                tramos = _listar_tramos(carpeta_tramos)
                restantes = [t for t in tramos if t not in procesados]
                if not restantes:
                    break
                continue
            time.sleep(2)

        # Respaldo sin dirección directa: capturar completo y segmentar
        if not objetivo_cumplido and not archivo_simulado and \
                proc is None and \
                _total_reels(resultados_por_medio) == 0 and \
                not _listar_tramos(carpeta_tramos):
            _respaldo_live_completo(url, carpeta_tmp, carpeta_tramos,
                                    seg_tramo, carpetas,
                                    n_clips, tope_por_tramo, rango,
                                    modelo, resultados_por_medio,
                                    titulo, nota, cancel_event, log)

        if cancel_event is not None:
            cancel_event.clear()   # «Detener» en live = dejar de grabar
        _escribir_textos_todos(carpetas, resultados_por_medio, titulo,
                               url, rango, nota=nota)
        manifiesto = _actualizar_manifiesto(
            carpeta_salida, carpetas, resultados_por_medio, titulo,
            url, log=log)
        todos = [r for m in lista_medios
                 for r in resultados_por_medio[m]]
        progreso(1.0, "Live terminado")
        # v2.10: si faltaron reels, el registro lo dice CLARO
        # y por marca (antes el live podía cerrar con 1 reel
        # de 4 pedidos sin explicar nada).
        for m in lista_medios:
            hechos = len(resultados_por_medio[m])
            if hechos < n_clips:
                log(f"⚠️ {m}: el live terminó con {hechos} de "
                    f"los {n_clips} reels pedidos. No salieron "
                    "más porque en los tramos grabados no hubo "
                    f"suficientes momentos completos de "
                    f"{_texto_rango(rango)} s para completar "
                    "los que faltaban.")
        log(f"✅ Live terminado: {len(todos)} reels en total en "
            f"{'; '.join(carpetas.values())}")
        return {"carpeta": carpeta_proyecto, "carpetas": carpetas,
                "reels": todos, "titulo": titulo,
                "manifiesto": manifiesto}
    finally:
        shutil.rmtree(carpeta_tmp, ignore_errors=True)


def _procesar_tramo(tramo, n_tramo, carpetas, carpeta_tmp,
                    limites_por_medio, rango, modelo,
                    resultados_por_medio, cancel_event, log):
    """
    Procesa UN tramo de live ya completo (todas las marcas),
    generando hasta lo que a cada marca le FALTA para llegar a
    los clips pedidos en total (limites_por_medio, v2.10).
    Devuelve cuántas versiones de reel nuevas generó.
    NUNCA lanza por un fallo del tramo (v2.10): si el tramo
    falla, lo anota en español llano y devuelve 0, para que un
    tramo malo no tumbe el live entero (antes una excepción
    aquí mataba el proyecto con los reels que llevara, p. ej.
    solo 1 de los 4 pedidos).
    """
    try:
        dur = clips_mod.duracion_video(tramo)
    except Exception:
        dur = 0
    if dur < 5:
        log(f"  Tramo {n_tramo}: demasiado corto ({dur:.0f} s), "
            "se salta.")
        return 0
    log(f"Procesando tramo {n_tramo} ({dur/60:.1f} min) mientras "
        "el live sigue…")
    # En un tramo, «Detener» no debe abortar el procesamiento a medias:
    # la señal de cancelación se revisa solo entre tramos/grabación.
    try:
        return _generar_reels(
            tramo, carpetas, carpeta_tmp,
            max(limites_por_medio.values(), default=1), rango,
            modelo, resultados_por_medio, cancel_event=None,
            log=log, etiqueta=f"[tramo {n_tramo}] ",
            limites_por_medio=limites_por_medio)
    except Cancelado:
        raise
    except Exception as e:
        log(f"  ⚠️ El tramo {n_tramo} falló ({e}); se sigue "
            "con el siguiente tramo: el live no se detiene por "
            "un tramo malo.")
        return 0


def _respaldo_live_completo(url, carpeta_tmp, carpeta_tramos, seg_tramo,
                            carpetas, n_clips, tope_por_tramo,
                            rango, modelo, resultados_por_medio,
                            titulo, nota, cancel_event, log):
    """Sin stream directo: captura completa con yt-dlp (con la
    cadena de estrategias de desbloqueo, v2.6) y segmenta."""
    plantilla = os.path.join(carpeta_tmp, "original.%(ext)s")

    def _intento(extra):
        for nombre in os.listdir(carpeta_tmp):
            if nombre.startswith("original."):
                try:
                    os.remove(os.path.join(carpeta_tmp, nombre))
                except OSError:
                    pass
        cmd = _yt_dlp_base() + extra + [
            "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
            "--merge-output-format", "mp4", "--live-from-start",
            "--wait-for-video", "10", "-o", plantilla, url]
        clips_mod.ejecutar(cmd, cancel_event=cancel_event, log=log)
        video = _buscar_video(carpeta_tmp)
        if not video:
            raise RuntimeError("La captura del live no produjo video.")
        return video

    try:
        video = _ejecutar_con_estrategias(
            url, _intento, log=log, que="capturar el live",
            cancel_event=cancel_event)
    except Cancelado:
        if cancel_event is not None:
            cancel_event.clear()
        video = _buscar_video(carpeta_tmp)
    except RuntimeError as e:
        log(f"  La captura del live falló por todas las vías: {e}")
        video = _buscar_video(carpeta_tmp)
    if not video:
        log("El respaldo no produjo video; proyecto de live sin reels.")
        return
    clips_mod.ejecutar(
        ["ffmpeg", "-y", "-i", video, "-c", "copy", "-f", "segment",
         "-segment_time", str(int(seg_tramo)), "-reset_timestamps", "1",
         os.path.join(carpeta_tramos, "tramo-%03d.ts")],
        log=log)
    for i, tramo in enumerate(_listar_tramos(carpeta_tramos), start=1):
        # v2.10: también aquí manda el total por marca: cada
        # tramo genera solo lo que falta para los pedidos.
        limites = {m: min(max(0, n_clips -
                              len(resultados_por_medio[m])),
                          tope_por_tramo)
                   for m in carpetas}
        if all(v <= 0 for v in limites.values()):
            break
        _procesar_tramo(tramo, i, carpetas, carpeta_tmp,
                        limites, rango, modelo,
                        resultados_por_medio, cancel_event, log)
        _escribir_textos_todos(carpetas, resultados_por_medio, titulo,
                               url, rango, nota=nota)


def _productor_simulado(archivo, carpeta_tramos, seg_tramo, log,
                        stop_event=None):
    """
    SOLO PRUEBAS: actúa como «live» a partir de un archivo local.
    Segmenta el archivo con ffmpeg (copia, formato TS) en una carpeta
    temporal y va ENTREGANDO los tramos uno a uno, con una pausa
    entre entregas (defecto 75 s; variable de entorno REELS_SIM_PAUSA),
    imitando que en un live real cada tramo tarda sus minutos en
    grabarse. La segmentación y el procesamiento son los reales;
    lo simulado es la llegada en el tiempo (no es un stream de red
    ni pasa por yt-dlp). `stop_event` (v2.10): si el consumidor
    ya cumplió los reels pedidos (o se detuvo el live), el
    productor deja de entregar tramos.
    """
    pausa = float(os.environ.get("REELS_SIM_PAUSA", "75"))
    tmp = tempfile.mkdtemp(prefix="reels-acn-sim-",
                           dir=carpeta_trabajo())
    try:
        clips_mod.ejecutar(
            ["ffmpeg", "-y", "-i", archivo, "-c", "copy", "-f", "segment",
             "-segment_time", str(int(seg_tramo)), "-reset_timestamps", "1",
             os.path.join(tmp, "tramo-%03d.ts")], log=None)
        origen = sorted(os.path.join(tmp, n) for n in os.listdir(tmp)
                        if n.endswith(".ts"))
        for i, ruta in enumerate(origen):
            if stop_event is not None and stop_event.is_set():
                break
            destino = os.path.join(carpeta_tramos, os.path.basename(ruta))
            shutil.copy2(ruta, destino + ".tmp")
            os.replace(destino + ".tmp", destino)
            if log:
                log(f"  [simulado] tramo {i + 1} «grabado» y entregado.")
            if i < len(origen) - 1:
                time.sleep(pausa)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="Korteo — pipeline")
    ap.add_argument("--url", action="append", default=[],
                    help="Link del video o live (se puede repetir)")
    ap.add_argument("--archivo", help="Archivo de video local (pruebas)")
    ap.add_argument("--clips", type=int, default=5,
                    help="Cantidad de clips por proyecto y marca "
                         "(en un live: el TOTAL entre todos los "
                         "tramos; defecto 5)")
    ap.add_argument("--duracion", type=int, default=None,
                    help="Duración FIJA de cada clip en segundos "
                         "(compatibilidad; si se usa --dur-min/"
                         "--dur-max, manda el rango)")
    ap.add_argument("--dur-min", type=int, default=None,
                    help="Mínimo del RANGO de duración de cada "
                         "reel en segundos (v2.7; defecto 45)")
    ap.add_argument("--dur-max", type=int, default=None,
                    help="Máximo del RANGO de duración de cada "
                         "reel en segundos (v2.7; defecto 60)")
    ap.add_argument("--salida", default="SalidaReels",
                    help="Carpeta base de salida")
    ap.add_argument("--modelo", default=None,
                    help="Modelo Whisper (defecto: medium)")
    ap.add_argument("--minutos-tramo", type=float,
                    default=MINUTOS_TRAMO_DEFECTO,
                    help="Minutos por tramo de live (defecto 5)")
    ap.add_argument("--medio", default=None,
                    help="Medio/marca de los reels (ej.: '@MediosACN'; "
                         "defecto: Sin marca)")
    ap.add_argument("--medios", default=None,
                    help="VARIOS medios separados por comas "
                         "(multimarca): de una sola corrida salen los "
                         "reels de cada medio, cada uno en su carpeta "
                         "y de MOMENTOS DISTINTOS del video (v2.5). "
                         "Ej.: '@MediosACN,Diario Libertad,TeleMacro'")
    ap.add_argument("--live-simulado", action="store_true",
                    help="PRUEBAS: tratar --archivo como un live que "
                         "llega en tramos")
    args = ap.parse_args()
    if not args.url and not args.archivo:
        ap.error("Falta --url o --archivo")
    if args.duracion is not None:
        rango_cli = validar_rango(args.duracion)
    elif args.dur_min is not None or args.dur_max is not None:
        rango_cli = validar_rango(args.dur_min or RANGO_DEFECTO[0],
                                  args.dur_max or RANGO_DEFECTO[1])
    else:
        rango_cli = RANGO_DEFECTO
    if args.live_simulado:
        if not args.archivo:
            ap.error("--live-simulado necesita --archivo")
        print(f"\n=== LIVE SIMULADO: {args.archivo} ===")
        r = procesar_proyecto_live(
            None, info={"title": os.path.splitext(
                os.path.basename(args.archivo))[0] + "-live-simulado"},
            n_clips=args.clips, rango=rango_cli,
            carpeta_salida=args.salida, nombre_modelo=args.modelo,
            minutos_tramo=args.minutos_tramo,
            archivo_simulado=os.path.abspath(args.archivo))
        print("Carpeta:", r["carpeta"])
        return
    trabajos = ([("url", u) for u in args.url] +
                ([("archivo", args.archivo)] if args.archivo else []))
    for tipo, valor in trabajos:
        print(f"\n=== Proyecto: {valor} ===")
        try:
            r = procesar_proyecto(
                url=valor if tipo == "url" else None,
                archivo=valor if tipo == "archivo" else None,
                n_clips=args.clips, rango=rango_cli,
                carpeta_salida=args.salida, nombre_modelo=args.modelo,
                minutos_tramo=args.minutos_tramo, medio=args.medio,
                medios=([m.strip() for m in args.medios.split(",")
                         if m.strip()] if args.medios else None))
            print("Carpeta:", r["carpeta"])
        except Exception as e:
            print("ERROR en este proyecto (se sigue con el siguiente):", e)


if __name__ == "__main__":
    main()

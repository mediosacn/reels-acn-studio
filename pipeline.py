# -*- coding: utf-8 -*-
"""
pipeline.py — Orquesta el proceso completo de un proyecto (sin GUI):

VIDEO NORMAL (o live ya terminado):
  1. Obtener el video COMPLETO con yt-dlp.
  2. Transcribir todo el video (faster-whisper, español).
  3. Detectar los N mejores momentos de todo el video.
  4. Cortar los reels verticales 1080x1920 A PANTALLA COMPLETA 9:16
     (recorte inteligente que sigue a la persona; ver clips.py) con
     subtítulos quemados.
  5. Generar textos.txt / textos.json (título, descripción, hashtags).
  6. Borrar el video original y los temporales.

LIVE EN CURSO (v1.3 — corrección de José: NO esperar a que termine):
  1. Se graba la transmisión en TRAMOS de N minutos (defecto 5,
     configurable: «minutos por tramo de live»). Mecanismo: se pide
     a yt-dlp la dirección directa del stream y ffmpeg la graba con
     copia de flujo segmentada (`-f segment -segment_time …`) en
     archivos tramo-XXX.ts (TS resiste cortes: el último tramo
     parcial también se aprovecha). Si no se puede obtener la
     dirección directa, respaldo: yt-dlp captura el live completo y
     al final se segmenta el archivo local (los reels salen por
     tramos, pero al terminar la captura; queda avisado en el log).
  2. En cuanto un tramo se COMPLETA (aparece el siguiente o ffmpeg
     termina), ese tramo se procesa (transcribir → mejores momentos
     → reels) MIENTRAS ffmpeg sigue grabando el siguiente tramo.
     Los reels van apareciendo en la carpeta del proyecto durante
     la transmisión. Cantidad en live: la cantidad de clips que
     eligió José se aplica POR TRAMO, topada por lo que cabe en el
     tramo según la duración de clip (ej.: tramo de 5 min y clips
     de 59 s → hasta 5 clips por tramo).
  3. Al terminar el live (o al pulsar Detener), se procesa el último
     tramo parcial y se cierra el proyecto con textos.txt acumulado.

Uso por línea de comandos (para pruebas):
  python pipeline.py --url https://... --clips 5 --duracion 59
  python pipeline.py --archivo video.mp4 --clips 3 --duracion 30
  python pipeline.py --archivo video.mp4 --live-simulado \
      --minutos-tramo 0.25 --clips 2 --duracion 15

La duración de cada clip debe estar entre 5 y 90 segundos (defecto 59).
"""
import argparse
import datetime
import json
import os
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


def info_remota(url, log=None):
    """Metadatos del link (título, si es live, duración)."""
    cmd = _yt_dlp_base() + ["--dump-single-json", url]
    out = subprocess.run(cmd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=180)
    if out.returncode != 0:
        raise RuntimeError("yt-dlp no pudo leer el link:\n" +
                           (out.stderr or out.stdout)[-1500:])
    return json.loads(out.stdout)


def es_live(info):
    return bool(info.get("is_live")) or info.get("live_status") in (
        "is_live", "is_upcoming")


def descargar(url, carpeta_tmp, info=None, cancel_event=None, log=None):
    """
    Descarga el video COMPLETO (video normal o live ya terminado).
    Devuelve (ruta_video, info). Para lives EN CURSO no se usa esta
    función: ver procesar_proyecto_live().
    """
    if info is None:
        info = info_remota(url, log=log)
    plantilla = os.path.join(carpeta_tmp, "original.%(ext)s")
    cmd = _yt_dlp_base() + [
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "-o", plantilla, url,
    ]
    clips_mod.ejecutar(cmd, cancel_event=cancel_event, log=log)
    video = _buscar_video(carpeta_tmp)
    if not video:
        raise RuntimeError("La descarga terminó pero no se encontró el video.")
    return video, info


def _buscar_video(carpeta_tmp):
    for nombre in sorted(os.listdir(carpeta_tmp)):
        if nombre.startswith("original.") and not nombre.endswith(".part"):
            return os.path.join(carpeta_tmp, nombre)
    return None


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
        f.write(f"CLIPS: {len(resultados)} de hasta {duracion_clip} s\n")
        if nota:
            f.write(nota + "\n")
        f.write("\n")
        for r in resultados:
            f.write(textos_mod.bloque_texto(r["numero"], r))
            f.write("\n")
    with open(os.path.join(carpeta_proyecto, "textos.json"), "w",
              encoding="utf-8") as f:
        json.dump({"proyecto": titulo, "link": url,
                   "duracion_clip_s": duracion_clip,
                   "reels": resultados}, f, ensure_ascii=False, indent=2)


# --------------------------------------- núcleo: de un video a reels
def _generar_reels(video, carpeta_proyecto, carpeta_tmp, n_clips,
                   duracion_clip, modelo, resultados, cancel_event=None,
                   log=None, progreso=None, etiqueta="", medio=None):
    """
    Transcribe `video`, elige sus mejores momentos y corta los reels
    dentro de carpeta_proyecto, CONTINUANDO la numeración según los
    resultados ya acumulados (clave para el live en tramos).
    Devuelve cuántos reels nuevos generó.
    """
    log = log or (lambda m: print(m))
    dur_total = clips_mod.duracion_video(video)
    import transcribir as tr
    segmentos, _ = tr.transcribir(
        video, carpeta_tmp, nombre_modelo=modelo,
        cancel_event=cancel_event, log=log,
        progreso=(lambda f, m: progreso(f, m)) if progreso else None)
    momentos = clips_mod.detectar_momentos(segmentos, dur_total,
                                           n_clips, duracion_clip)
    if not momentos:
        log(f"  {etiqueta}Sin momentos cortables en este video/tramo.")
        return 0
    nvenc = clips_mod.hay_nvenc()
    log("Render: " + ("NVENC (tarjeta NVIDIA)" if nvenc
                      else "CPU (libx264)"))
    nuevos = 0
    for momento in momentos:
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelado("Cancelado por el usuario.")
        numero = len(resultados) + 1
        ruta_reel = os.path.join(carpeta_proyecto, f"reel-{numero:02d}.mp4")
        ruta_ass = os.path.join(carpeta_tmp, f"clip-{numero:02d}.ass")
        segs_clip = [s for s in segmentos
                     if s["end"] > momento["start"]
                     and s["start"] < momento["end"]]
        log(f"Cortando reel {numero} {etiqueta}"
            f"({momento['start']:.0f}s–{momento['end']:.0f}s)…")
        info_reel = clips_mod.cortar_reel(
            video, momento, segs_clip, ruta_reel, ruta_ass,
            usar_nvenc=nvenc, cancel_event=cancel_event, log=log,
            medio=medio)
        datos = textos_mod.generar_textos(momento["texto"], "", numero,
                                          medio=medio)
        resultados.append({
            "numero": numero, "archivo": os.path.basename(ruta_reel),
            "inicio_seg": momento["start"], "fin_seg": momento["end"],
            "puntos": round(momento["puntos"], 2),
            "verificacion": info_reel, **datos,
        })
        nuevos += 1
    return nuevos


def _carpeta_proyecto(carpeta_salida, titulo):
    hoy = datetime.date.today().isoformat()
    carpeta = os.path.join(carpeta_salida, hoy, _nombre_seguro(titulo))
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


# ---------------------------------------------------- proyecto normal
def procesar_proyecto(url=None, archivo=None, n_clips=5, duracion_clip=59,
                      carpeta_salida=".", nombre_modelo=None,
                      minutos_tramo=MINUTOS_TRAMO_DEFECTO,
                      cancel_event=None, log=None, progreso=None,
                      medio=None):
    """
    Procesa UN proyecto. Si el link es un LIVE en curso, lo delega a
    procesar_proyecto_live() (tramos, sin esperar al final del live).
    Devuelve dict con la carpeta de salida y la lista de reels.
    """
    log = log or (lambda m: print(m))
    progreso = progreso or (lambda f, m="": None)
    duracion_clip = validar_duracion(duracion_clip)
    n_clips = max(1, int(n_clips))
    modelo = (nombre_modelo or os.environ.get("REELS_MODELO_WHISPER")
              or "medium")

    if url and not archivo:
        info_previa = info_remota(url, log=log)
        if es_live(info_previa):
            return procesar_proyecto_live(
                url, info=info_previa, n_clips=n_clips,
                duracion_clip=duracion_clip, carpeta_salida=carpeta_salida,
                nombre_modelo=modelo, minutos_tramo=minutos_tramo,
                cancel_event=cancel_event, log=log, progreso=progreso,
                medio=medio)

    carpeta_tmp = tempfile.mkdtemp(prefix="reels-acn-")
    try:
        progreso(0.02, "Obteniendo el video completo…")
        if archivo:
            ruta_local = os.path.abspath(archivo)
            destino = os.path.join(carpeta_tmp, "original" +
                                   os.path.splitext(ruta_local)[1])
            shutil.copy2(ruta_local, destino)
            video = destino
            titulo = os.path.splitext(os.path.basename(ruta_local))[0]
            log(f"Archivo local: {ruta_local}")
        else:
            log(f"Descargando video completo: {url}")
            video, info = descargar(url, carpeta_tmp, info=info_previa,
                                    cancel_event=cancel_event, log=log)
            titulo = info.get("title") or info.get("id") or "proyecto"
        dur_total = clips_mod.duracion_video(video)
        log(f"Video listo: {dur_total/60:.1f} min. Se analizará COMPLETO.")

        carpeta_proyecto = _carpeta_proyecto(carpeta_salida, titulo)
        resultados = []
        progreso(0.15, "Transcribiendo y cortando…")
        _generar_reels(video, carpeta_proyecto, carpeta_tmp, n_clips,
                       duracion_clip, modelo, resultados,
                       cancel_event=cancel_event, log=log,
                       progreso=lambda f, m: progreso(0.15 + 0.8 * f, m),
                       medio=medio)
        if not resultados:
            raise RuntimeError("No se encontró ningún momento para cortar.")
        _escribir_textos(carpeta_proyecto, titulo, url, resultados,
                         duracion_clip,
                         nota=f"Video completo analizado "
                              f"({dur_total/60:.1f} min).",
                         medio=medio)
        progreso(1.0, "Proyecto terminado")
        log(f"✅ Proyecto terminado: {len(resultados)} reels en "
            f"{carpeta_proyecto}")
        return {"carpeta": carpeta_proyecto, "reels": resultados,
                "titulo": titulo}
    finally:
        shutil.rmtree(carpeta_tmp, ignore_errors=True)


# ------------------------------------------------------- live en tramos
def _url_directa_stream(url, log=None):
    """Dirección directa del stream (un solo flujo) vía yt-dlp -g."""
    cmd = _yt_dlp_base() + ["-f", "b[height<=1080]/b", "-g", url]
    out = subprocess.run(cmd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=120)
    lineas = [l.strip() for l in (out.stdout or "").splitlines()
              if l.strip().startswith("http")]
    return lineas[0] if lineas else None


def _listar_tramos(carpeta):
    return sorted(os.path.join(carpeta, n) for n in os.listdir(carpeta)
                  if re.match(r"tramo-\d+\.ts$", n))


def procesar_proyecto_live(url, info=None, n_clips=5, duracion_clip=59,
                           carpeta_salida=".", nombre_modelo=None,
                           minutos_tramo=MINUTOS_TRAMO_DEFECTO,
                           cancel_event=None, log=None, progreso=None,
                           archivo_simulado=None, medio=None):
    """
    LIVE EN TRAMOS: graba la transmisión en tramos de `minutos_tramo`
    minutos y procesa cada tramo en cuanto se completa, mientras la
    grabación sigue. Al final procesa el último tramo parcial.
    `archivo_simulado` (solo pruebas): un archivo local actúa como
    fuente «en vivo» (ver _productor_simulado).
    """
    log = log or (lambda m: print(m))
    progreso = progreso or (lambda f, m="": None)
    duracion_clip = validar_duracion(duracion_clip)
    modelo = (nombre_modelo or os.environ.get("REELS_MODELO_WHISPER")
              or "medium")
    seg_tramo = max(30.0, float(minutos_tramo) * 60.0) \
        if not archivo_simulado else max(5.0, float(minutos_tramo) * 60.0)
    clips_por_tramo = max(1, min(int(n_clips),
                                 int(seg_tramo // duracion_clip) or 1))
    titulo = (info or {}).get("title") or "live"
    carpeta_proyecto = _carpeta_proyecto(carpeta_salida, titulo)
    carpeta_tmp = tempfile.mkdtemp(prefix="reels-acn-live-")
    carpeta_tramos = os.path.join(carpeta_tmp, "tramos")
    os.makedirs(carpeta_tramos, exist_ok=True)
    resultados = []
    nota = (f"Live procesado en tramos de {minutos_tramo:g} min: "
            f"hasta {clips_por_tramo} clip(s) por tramo.")
    try:
        log(f"🔴 LIVE en tramos de {minutos_tramo:g} min: los reels irán "
            f"saliendo DURANTE la transmisión (hasta {clips_por_tramo} "
            f"por tramo, de {duracion_clip} s).")
        progreso(0.05, "Grabando el live en tramos…")

        # ---------------- Productor: grabación segmentada ----------------
        proc = None
        hilo_sim = None
        if archivo_simulado:
            hilo_sim = threading.Thread(
                target=_productor_simulado,
                args=(archivo_simulado, carpeta_tramos, seg_tramo, log),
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
                    "stream. Respaldo: se captura el live completo con "
                    "yt-dlp y se segmenta al terminar la captura.")

        def grabando():
            if hilo_sim is not None:
                return hilo_sim.is_alive()
            if proc is not None:
                return proc.poll() is None
            return False

        # ------------- Consumidor: procesar tramos completados -------------
        procesados = set()
        n_tramo = 0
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
                # Pasada final: procesar los tramos que queden,
                # incluido el último parcial (el TS resiste el corte).
                for tramo in _listar_tramos(carpeta_tramos):
                    if tramo in procesados:
                        continue
                    procesados.add(tramo)
                    n_tramo += 1
                    _procesar_tramo(
                        tramo, n_tramo, carpeta_proyecto, carpeta_tmp,
                        clips_por_tramo, duracion_clip, modelo,
                        resultados, cancel_event, log, medio=medio)
                    _escribir_textos(carpeta_proyecto, titulo, url,
                                     resultados, duracion_clip, nota=nota,
                                     medio=medio)
                break
            tramos = _listar_tramos(carpeta_tramos)
            # Un tramo está completo si ya existe el siguiente, o si la
            # grabación terminó (o, en el respaldo, si ya se segmentó).
            completos = tramos[:-1] if grabando() else tramos
            for tramo in completos:
                if tramo in procesados:
                    continue
                procesados.add(tramo)
                n_tramo += 1
                nuevos = _procesar_tramo(
                    tramo, n_tramo, carpeta_proyecto, carpeta_tmp,
                    clips_por_tramo, duracion_clip, modelo, resultados,
                    cancel_event, log, medio=medio)
                _escribir_textos(carpeta_proyecto, titulo, url,
                                 resultados, duracion_clip, nota=nota,
                                 medio=medio)
                if nuevos:
                    log(f"🟢 Tramo {n_tramo} listo: {nuevos} reel(es) "
                        f"nuevo(s); ya van {len(resultados)} en "
                        f"{carpeta_proyecto} (el live sigue).")
                progreso(min(0.95, 0.1 + 0.1 * n_tramo),
                         f"Tramo {n_tramo} procesado "
                         f"({len(resultados)} reels)")
            if not grabando():
                # Última pasada por si apareció el tramo final
                tramos = _listar_tramos(carpeta_tramos)
                restantes = [t for t in tramos if t not in procesados]
                if not restantes:
                    break
                continue
            time.sleep(2)

        # Respaldo sin dirección directa: capturar completo y segmentar
        if not archivo_simulado and proc is None and not resultados and \
                not _listar_tramos(carpeta_tramos):
            _respaldo_live_completo(url, carpeta_tmp, carpeta_tramos,
                                    seg_tramo, carpeta_proyecto,
                                    clips_por_tramo, duracion_clip, modelo,
                                    resultados, titulo, nota,
                                    cancel_event, log, medio=medio)

        if cancel_event is not None:
            cancel_event.clear()   # «Detener» en live = dejar de grabar
        _escribir_textos(carpeta_proyecto, titulo, url, resultados,
                         duracion_clip, nota=nota, medio=medio)
        progreso(1.0, "Live terminado")
        log(f"✅ Live terminado: {len(resultados)} reels en total en "
            f"{carpeta_proyecto}")
        return {"carpeta": carpeta_proyecto, "reels": resultados,
                "titulo": titulo}
    finally:
        shutil.rmtree(carpeta_tmp, ignore_errors=True)


def _procesar_tramo(tramo, n_tramo, carpeta_proyecto, carpeta_tmp,
                    clips_por_tramo, duracion_clip, modelo, resultados,
                    cancel_event, log, medio=None):
    """Procesa UN tramo de live ya completo. Devuelve reels nuevos."""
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
    return _generar_reels(tramo, carpeta_proyecto, carpeta_tmp,
                          clips_por_tramo, duracion_clip, modelo,
                          resultados, cancel_event=None, log=log,
                          etiqueta=f"[tramo {n_tramo}] ", medio=medio)


def _respaldo_live_completo(url, carpeta_tmp, carpeta_tramos, seg_tramo,
                            carpeta_proyecto, clips_por_tramo,
                            duracion_clip, modelo, resultados, titulo,
                            nota, cancel_event, log, medio=None):
    """Sin stream directo: captura completa con yt-dlp y segmenta."""
    plantilla = os.path.join(carpeta_tmp, "original.%(ext)s")
    cmd = _yt_dlp_base() + [
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4", "--live-from-start",
        "--wait-for-video", "10", "-o", plantilla, url]
    try:
        clips_mod.ejecutar(cmd, cancel_event=cancel_event, log=log)
    except Cancelado:
        if cancel_event is not None:
            cancel_event.clear()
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
        _procesar_tramo(tramo, i, carpeta_proyecto, carpeta_tmp,
                        clips_por_tramo, duracion_clip, modelo,
                        resultados, cancel_event, log, medio=medio)
        _escribir_textos(carpeta_proyecto, titulo, url, resultados,
                         duracion_clip, nota=nota, medio=medio)


def _productor_simulado(archivo, carpeta_tramos, seg_tramo, log):
    """
    SOLO PRUEBAS: actúa como «live» a partir de un archivo local.
    Segmenta el archivo con ffmpeg (copia, formato TS) en una carpeta
    temporal y va ENTREGANDO los tramos uno a uno, con una pausa
    entre entregas (defecto 75 s; variable de entorno REELS_SIM_PAUSA),
    imitando que en un live real cada tramo tarda sus minutos en
    grabarse. La segmentación y el procesamiento son los reales;
    lo simulado es la llegada en el tiempo (no es un stream de red
    ni pasa por yt-dlp).
    """
    pausa = float(os.environ.get("REELS_SIM_PAUSA", "75"))
    tmp = tempfile.mkdtemp(prefix="reels-acn-sim-")
    try:
        clips_mod.ejecutar(
            ["ffmpeg", "-y", "-i", archivo, "-c", "copy", "-f", "segment",
             "-segment_time", str(int(seg_tramo)), "-reset_timestamps", "1",
             os.path.join(tmp, "tramo-%03d.ts")], log=None)
        origen = sorted(os.path.join(tmp, n) for n in os.listdir(tmp)
                        if n.endswith(".ts"))
        for i, ruta in enumerate(origen):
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
    ap = argparse.ArgumentParser(description="Reels ACN Studio — pipeline")
    ap.add_argument("--url", action="append", default=[],
                    help="Link del video o live (se puede repetir)")
    ap.add_argument("--archivo", help="Archivo de video local (pruebas)")
    ap.add_argument("--clips", type=int, default=5,
                    help="Cantidad de clips por proyecto (en un live: "
                         "por tramo; defecto 5)")
    ap.add_argument("--duracion", type=int, default=DURACION_DEFECTO,
                    help="Duración de cada clip en segundos, 5–90 "
                         "(defecto 59)")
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
    ap.add_argument("--live-simulado", action="store_true",
                    help="PRUEBAS: tratar --archivo como un live que "
                         "llega en tramos")
    args = ap.parse_args()
    if not args.url and not args.archivo:
        ap.error("Falta --url o --archivo")
    if args.live_simulado:
        if not args.archivo:
            ap.error("--live-simulado necesita --archivo")
        print(f"\n=== LIVE SIMULADO: {args.archivo} ===")
        r = procesar_proyecto_live(
            None, info={"title": os.path.splitext(
                os.path.basename(args.archivo))[0] + "-live-simulado"},
            n_clips=args.clips, duracion_clip=args.duracion,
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
                n_clips=args.clips, duracion_clip=args.duracion,
                carpeta_salida=args.salida, nombre_modelo=args.modelo,
                minutos_tramo=args.minutos_tramo, medio=args.medio)
            print("Carpeta:", r["carpeta"])
        except Exception as e:
            print("ERROR en este proyecto (se sigue con el siguiente):", e)


if __name__ == "__main__":
    main()

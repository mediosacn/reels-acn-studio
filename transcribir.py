# -*- coding: utf-8 -*-
"""
transcribir.py — Transcripción con faster-whisper.

- Extrae el audio con ffmpeg a WAV 16 kHz mono y lo pasa a Whisper como
  arreglo numpy (evita el problema conocido de PyAV en algunas máquinas).
- Usa GPU (CUDA) si está disponible: modelo medium int8, ideal para la
  RTX 3050 de 4 GB. Si la GPU falla, cae a CPU automáticamente.
- Idioma: español.
"""
import os
import subprocess
import wave

import numpy as np


def extraer_audio_wav(video, ruta_wav, cancel_event=None, log=None):
    from clips import ejecutar
    ejecutar(["ffmpeg", "-y", "-i", video, "-vn", "-ac", "1", "-ar", "16000",
              "-c:a", "pcm_s16le", ruta_wav],
             cancel_event=cancel_event, log=log)
    return ruta_wav


def _cargar_wav_numpy(ruta_wav):
    with wave.open(ruta_wav, "rb") as w:
        n = w.getnframes()
        datos = w.readframes(n)
        canales = w.getnchannels()
    audio = np.frombuffer(datos, dtype=np.int16).astype(np.float32) / 32768.0
    if canales > 1:
        audio = audio.reshape(-1, canales).mean(axis=1)
    return audio


_MODELOS = {}


def _cargar_modelo(nombre_modelo, log):
    # CACHÉ DEL MODELO (v2.10 — rapidez): cargar Whisper cuesta
    # segundos y memoria; antes se cargaba EN CADA llamada
    # (en un live, una vez por tramo; en la cola del servidor,
    # una vez por proyecto). Ahora el modelo queda cargado en
    # el proceso y se reutiliza en todos los tramos, reels y
    # proyectos de la sesión, sin cambiar la transcripción.
    if nombre_modelo in _MODELOS:
        if log:
            log("Whisper ya estaba cargado: se reutiliza "
                "(sin volver a cargarlo).")
        return _MODELOS[nombre_modelo]
    from faster_whisper import WhisperModel
    # Tarjeta primero (v2.5 — pedido de José: usar la GPU lo más
    # posible): CUDA con int8_float16, el tipo que cabe en los
    # 4 GB de VRAM de su RTX 3050 con el modelo medium; respaldo
    # limpio a CPU si no hay tarjeta o el driver falla.
    intentos = [
        ("cuda", "int8_float16"),
        ("cuda", "int8"),
        ("cpu", "int8"),
    ]
    ultimo_error = None
    for device, compute in intentos:
        try:
            if log:
                log(f"Cargando Whisper '{nombre_modelo}' en {device} ({compute})…")
            modelo = WhisperModel(nombre_modelo, device=device,
                                  compute_type=compute)
            if log:
                log(f"Whisper listo en {device}.")
                if device == "cuda":
                    log("🎮 Transcribiendo con tarjeta de video "
                        "(CUDA): va rápido.")
                else:
                    log("🐢 Transcribiendo con procesador (CPU), "
                        "más lento: no se pudo usar la tarjeta "
                        "de video.")
            _MODELOS[nombre_modelo] = modelo
            return modelo
        except Exception as e:  # sin GPU / sin CUDA → siguiente intento
            ultimo_error = e
            if log:
                log(f"  No se pudo en {device}: {e}")
    raise RuntimeError(f"No se pudo cargar Whisper: {ultimo_error}")


def transcribir(video, carpeta_tmp, nombre_modelo="medium",
                cancel_event=None, log=None, progreso=None):
    """
    Devuelve (segmentos, duracion_total) con segmentos
    [{start, end, text}] de TODO el video.
    """
    ruta_wav = os.path.join(carpeta_tmp, "audio.wav")
    extraer_audio_wav(video, ruta_wav, cancel_event=cancel_event, log=log)
    audio = _cargar_wav_numpy(ruta_wav)
    duracion = len(audio) / 16000.0

    modelo = _cargar_modelo(nombre_modelo, log)
    if log:
        log("Transcribiendo el video completo (español)…")
    # word_timestamps (v2.7): los tiempos POR PALABRA alimentan
    # los subtítulos cortos de 2 líneas × 3-4 palabras y el cierre
    # de cada reel al final de una frase completa (rangos de
    # duración con sentido completo).
    segmentos_gen, _info = modelo.transcribe(
        audio, language="es", beam_size=5, vad_filter=True,
        word_timestamps=True,
        vad_parameters={"min_silence_duration_ms": 500})
    segmentos = []
    for s in segmentos_gen:
        if cancel_event is not None and cancel_event.is_set():
            from clips import Cancelado
            raise Cancelado("Cancelado durante la transcripción.")
        palabras = []
        for w in (getattr(s, "words", None) or []):
            texto_w = (w.word or "").strip()
            if texto_w:
                palabras.append({"start": float(w.start),
                                 "end": float(w.end),
                                 "word": texto_w})
        segmentos.append({"start": float(s.start), "end": float(s.end),
                          "text": (s.text or "").strip(),
                          "words": palabras})
        if progreso and duracion > 0:
            progreso(min(0.99, s.end / duracion),
                     "Transcribiendo… %d%%" % int(100 * s.end / duracion))
    if log:
        log(f"Transcripción lista: {len(segmentos)} segmentos, "
            f"{duracion/60:.1f} min de audio.")
    return segmentos, duracion

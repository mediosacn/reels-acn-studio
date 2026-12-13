# -*- mode: python ; coding: utf-8 -*-
"""
ReelsACNStudio.spec — PyInstaller onefile para «Korteo.exe»
(la app se llama Korteo desde la v2.7; el nombre del .spec se
mantiene porque el workflow lo invoca por este nombre).

- Un solo archivo .exe, con consola visible (es el registro de la app).
- Incluye: logos de marcas (marcas/), ffmpeg.exe y ffprobe.exe (bin/,
  que el workflow descarga antes de compilar) y todas las piezas de
  faster-whisper / ctranslate2 / av / yt-dlp / cv2 / curl_cffi (este
  último habilita la impersonación de Chrome de yt-dlp, v2.6) vía
  collect_all.
- El modelo Whisper NO va dentro: se descarga solo la primera vez que
  la app transcribe (necesita internet esa primera vez).
"""
from PyInstaller.utils.hooks import collect_all

datas = [("marcas", "marcas")]
binaries = [("bin/ffmpeg.exe", "bin"), ("bin/ffprobe.exe", "bin")]
# «ia» (v3.0): la IA local de cortes se importa de forma diferida
# dentro de pipeline; se declara para que nunca falte en el .exe.
# El modelo y el motor llama.cpp NO van dentro: la app los
# descarga a la carpeta IA en el primer uso (ver ia.py).
hiddenimports = ["ia"]

for _pkg in ("faster_whisper", "ctranslate2", "av", "tokenizers",
             "yt_dlp", "cv2", "curl_cffi", "PIL"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception as _e:  # si un paquete cambia de nombre, que se sepa
        print("collect_all falló para %s: %s" % (_pkg, _e))

a = Analysis(
    ["server.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Korteo",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

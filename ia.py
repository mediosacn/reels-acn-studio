# -*- coding: utf-8 -*-
"""
ia.py — IA LOCAL de cortes y copy (v3.0 — pedido de José: que los
reels se elijan POR IDEAS COMPLETAS y con copy de verdad, mejor
que Opus Clip, sin suscripción y sin que nada salga de su PC).

QUÉ HACE
--------
Un modelo de lenguaje que corre EN LA PROPIA PC (Qwen3-14B,
especializado en español) lee la transcripción completa del
video — la misma que ya produce Whisper — y:

  1. MAP: revisa el video por bloques de ~8 minutos y propone
     los fragmentos con más potencial de reel, puntuados.
  2. REDUCE: compara TODOS los candidatos del video, los ordena
     en un ranking global y escribe el copy final de los
     mejores: título gancho (que NO copia la transcripción),
     descripción corta y 4 hashtags (el 5º, el del medio, lo
     sigue poniendo el código como siempre).

El modelo devuelve SOLO números de frase (nunca segundos): el
código traduce esos números a tiempos con las frases completas
de Whisper (clips.frases_con_tiempos), así que cada reel
empieza y termina EXACTAMENTE en un límite de frase, por
construcción, y la duración se ajusta al rango elegido
extendiendo o recortando POR FRASES ENTERAS.

CÓMO CORRE
----------
El modelo NO va dentro del .exe: la primera vez que hace
falta, la app descarga a la carpeta «IA» (junto al .exe) el
motor llama.cpp oficial (~0,77 GB) y el modelo (9 GB), con
curl (reanuda si se corta) y verificación SHA-256. Después
trabaja sin internet. El motor es un programa externo
(llama-server) que la app arranca en 127.0.0.1, igual que ya
hace con ffmpeg: si el motor falla, la app no se cae.

RESPALDO TOTAL: si la IA no está disponible (sin descarga,
sin internet la primera vez, el motor no arranca, el modelo
contesta mal dos veces…), `seleccionar_con_ia` devuelve None
y el proyecto sigue con el sistema de reglas de siempre
(clips.detectar_momentos + textos por reglas). La IA NUNCA
bloquea un proyecto.

Variables de entorno (pruebas y ajustes finos):
  KORTEO_IA_DESACTIVADA=1   apaga la IA (todo va por reglas).
  KORTEO_IA_MODELO=ruta     usa otro archivo .gguf.
  KORTEO_IA_LLAMA_DIR=dir   carpeta con llama-server ya puesto.
  KORTEO_IA_NGL=n           capas a GPU al arrancar el motor.
"""
import atexit
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
import unicodedata
import urllib.request
import zipfile

import clips as clips_mod
from clips import Cancelado

# ------------------------------------------------------------ constantes
# Versión FIJADA de llama.cpp y hash de cada paquete oficial
# (ggml-org/llama.cpp, release b13171, verificados el 2026-12-13
# contra la API de GitHub: tamaño y SHA-256 de cada asset).
LLAMA_VERSION = "b13171"
_LLAMA_BASE = ("https://github.com/ggml-org/llama.cpp/releases/"
               "download/" + LLAMA_VERSION + "/")
# (nombre, url, tamaño, sha256) — el paquete CUDA necesita
# ADEMÁS el paquete cudart (sus DLL) en la MISMA carpeta.
PAQUETES_WIN = {
    "cuda": [
        ("llama-b13171-bin-win-cuda-12.4-x64.zip",
         _LLAMA_BASE + "llama-b13171-bin-win-cuda-12.4-x64.zip",
         377856069,
         "eeb76673d161f9711eccc069628d922ed2e21447f9204908a8b51c48"
         "bf07207b"),
        ("cudart-llama-bin-win-cuda-12.4-x64.zip",
         _LLAMA_BASE + "cudart-llama-bin-win-cuda-12.4-x64.zip",
         391443627,
         "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded"
         "7e32ae1d6"),
    ],
    "vulkan": [
        ("llama-b13171-bin-win-vulkan-x64.zip",
         _LLAMA_BASE + "llama-b13171-bin-win-vulkan-x64.zip",
         39010051,
         "71436f810fce3195ce5f90603184cc14da31f5401c60d1624ef8c7"
         "23ff74a0cd"),
    ],
    "cpu": [
        ("llama-b13171-bin-win-cpu-x64.zip",
         _LLAMA_BASE + "llama-b13171-bin-win-cpu-x64.zip",
         25741203,
         "5d91f747a77f5418ba825ec7f6b7a51c31fdbada720a51ad6ba3c39"
         "82525fbef"),
    ],
}
ORDEN_VARIANTES = ["cuda", "vulkan", "cpu"]
NOMBRES_VARIANTE = {
    "cuda": "tarjeta de video (CUDA)",
    "vulkan": "tarjeta de video (Vulkan)",
    "cpu": "procesador (CPU)",
}

# Modelo FIJADO: Qwen3-14B Q4_K_M oficial (Qwen/Qwen3-14B-GGUF,
# revisión 530227a7…, verificado el 2026-12-13 contra la API de
# Hugging Face: tamaño exacto y SHA-256 del archivo).
MODELO_NOMBRE = "Qwen3-14B-Q4_K_M.gguf"
MODELO_URL = ("https://huggingface.co/Qwen/Qwen3-14B-GGUF/resolve/"
              "530227a7d994db8eca5ab5ced2fb692b614357fd/"
              "Qwen3-14B-Q4_K_M.gguf")
MODELO_TAM = 9001752960
MODELO_SHA256 = ("500a8806e85ee9c83f3ae08420295592451379b4f8cf2d0f41c"
                 "15dffeb6b81f0")

CTX_TOKENS = 16384
SEG_BLOQUE = 480.0          # bloque MAP ≈ 8 minutos de habla
MAX_CANDIDATOS_REDUCE = 24  # cuántos candidatos comparan en REDUCE
TIMEOUT_MAP_S = 240
TIMEOUT_REDUCE_S = 420
TIMEOUT_ARRANQUE_S = 240    # cargar 9 GB desde disco puede tardar

ESQUEMA_MAP = {
    "type": "object", "additionalProperties": False,
    "required": ["candidatos"],
    "properties": {
        "candidatos": {
            "type": "array", "maxItems": 6,
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["frase_inicio", "frase_fin", "puntos",
                             "gancho", "motivo"],
                "properties": {
                    "frase_inicio": {"type": "integer"},
                    "frase_fin": {"type": "integer"},
                    "puntos": {"type": "integer"},
                    "gancho": {"type": "string"},
                    "motivo": {"type": "string"},
                },
            },
        }
    },
}

ESQUEMA_REDUCE = {
    "type": "object", "additionalProperties": False,
    "required": ["momentos"],
    "properties": {
        "momentos": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["candidato", "puntos",
                             "titulo", "descripcion", "hashtags"],
                "properties": {
                    "candidato": {"type": "integer"},
                    "puntos": {"type": "integer"},
                    "titulo": {"type": "string"},
                    "descripcion": {"type": "string"},
                    "hashtags": {"type": "array",
                                 "items": {"type": "string"}},
                },
            },
        }
    },
}

ESQUEMA_TITULO = {
    "type": "object", "additionalProperties": False,
    "required": ["titulo"],
    "properties": {"titulo": {"type": "string"}},
}

SISTEMA_MAP = (
    "Eres el editor de cortes virales de una red de medios en español. "
    "Recibes las frases numeradas de la transcripción de un video y "
    "eliges los fragmentos con más potencial de reel. Un buen momento: "
    "(1) se entiende solo, sin necesitar lo anterior; (2) contiene UNA "
    "idea completa que empieza y termina dentro del fragmento; "
    "(3) engancha en los primeros 3 segundos (pregunta fuerte, "
    "afirmación sorprendente, historia, dato concreto o emoción real); "
    "(4) cierra con conclusión, remate o frase memorable, no a mitad de "
    "una explicación. Penaliza: saludos, despedidas, presentaciones, "
    "relleno, muletillas, repeticiones, temas administrativos y "
    "fragmentos que necesitan contexto externo. Devuelve SOLO el JSON "
    "del esquema. Los candidatos deben durar entre {dur_min} y "
    "{dur_max} segundos según las marcas de tiempo de las frases. "
    "Sé breve: «gancho» máximo 90 caracteres y «motivo» máximo 140. "
    "/no_think"
)

SISTEMA_REDUCE = (
    "Eres el editor jefe de cortes virales en español de una red de "
    "medios. Recibes los mejores fragmentos candidatos de UN video, ya "
    "puntuados por bloque, y debes: (1) reordenarlos en un ranking "
    "global de mejor a peor potencial de reel, re-puntuando 1-100 con "
    "este criterio: idea completa y autónoma 30, gancho inicial 25, "
    "emoción/dato/historia 20, cierre memorable 15, claridad sin "
    "contexto 10; (2) para cada uno de los {n_copy} primeros, escribir "
    "el copy final: un título gancho de máximo 70 caracteres que NO "
    "copie ninguna frase literal del fragmento, una descripción de "
    "máximo 240 caracteres que invite a ver el video completo sin "
    "revelar todo el contenido, y exactamente 4 hashtags en español "
    "relacionados con el tema. Para los demás, deja titulo y "
    "descripcion vacíos y hashtags vacío. Español natural de "
    "República Dominicana, sin anglicismos innecesarios. Devuelve "
    "SOLO el JSON del esquema. /no_think"
)


# ------------------------------------------------------------ utilidades
def _log_defecto(m):
    print(m)


def carpeta_ia():
    """Carpeta «IA» junto al .exe (o junto a este archivo en
    desarrollo); KORTEO_IA_DIR la puede mover (pruebas)."""
    base = os.environ.get("KORTEO_IA_DIR")
    if not base:
        if getattr(sys, "frozen", False):
            base = os.path.dirname(sys.executable)
        else:
            base = os.path.dirname(os.path.abspath(__file__))
        base = os.path.join(base, "IA")
    os.makedirs(base, exist_ok=True)
    return base


def _sha256(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        while True:
            bloque = f.read(8 * 1024 * 1024)
            if not bloque:
                break
            h.update(bloque)
    return h.hexdigest()


def _curl():
    return "curl.exe" if os.name == "nt" else "curl"


def _descargar(url, destino, tam_esperado, sha_esperado, log,
               texto_progreso):
    """
    Descarga con curl reanudando (-C -) lo que ya hubiera, con
    progreso en el registro (solo cuando el % cambia de verdad)
    y verificación final de tamaño y SHA-256. Devuelve True si
    el archivo quedó completo y verificado.
    """
    for intento in range(1, 7):
        if os.path.exists(destino) and \
                os.path.getsize(destino) >= tam_esperado:
            break
        cmd = [_curl(), "-L", "-C", "-", "--retry", "3",
               "--retry-delay", "5", "--speed-time", "90",
               "--speed-limit", "1024", "-o", destino, url]
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except Exception as e:
            log(f"  No se pudo arrancar la descarga: {e}")
            return False
        # El progreso se mide por el TAMAÑO del archivo que va
        # creciendo (el medidor de curl no escribe el % de forma
        # fiable cuando su salida no es una terminal).
        ultimo_pct = -5
        while proc.poll() is None:
            if os.path.exists(destino):
                pct = int(100 * os.path.getsize(destino)
                          / tam_esperado)
                if pct >= ultimo_pct + 5:
                    ultimo_pct = pct
                    log(f"{texto_progreso}: {pct} %")
            time.sleep(0.5)
        if os.path.exists(destino) and \
                os.path.getsize(destino) >= tam_esperado:
            if ultimo_pct < 100:
                log(f"{texto_progreso}: 100 %")
            break
        log(f"  La descarga se cortó (intento {intento} de 6); "
            "se reanuda donde iba…")
        time.sleep(3)
    if not os.path.exists(destino) or \
            os.path.getsize(destino) != tam_esperado:
        tam = (os.path.getsize(destino)
               if os.path.exists(destino) else 0)
        log(f"  La descarga no llegó completa ({tam} de "
            f"{tam_esperado} bytes).")
        return False
    log("  Verificando que el archivo llegó íntegro…")
    if _sha256(destino) != sha_esperado:
        log("  ⚠️ El archivo descargado no coincide con el "
            "original (llegó dañado): se borra para no usarlo.")
        try:
            os.remove(destino)
        except OSError:
            pass
        return False
    return True


def _extraer_zip(ruta_zip, carpeta_destino):
    os.makedirs(carpeta_destino, exist_ok=True)
    with zipfile.ZipFile(ruta_zip) as z:
        z.extractall(carpeta_destino)


def _ruta_modelo(log):
    """Ruta del .gguf, descargándolo si falta. None si no se
    pudo (el proyecto seguirá por reglas)."""
    personalizado = os.environ.get("KORTEO_IA_MODELO")
    if personalizado:
        return personalizado if os.path.exists(personalizado) \
            else None
    destino = os.path.join(carpeta_ia(), MODELO_NOMBRE)
    if os.path.exists(destino) and \
            os.path.getsize(destino) == MODELO_TAM:
        return destino
    log("🧠 La IA de cortes se usa por primera vez: hay que "
        "descargar su cerebro (el modelo de lenguaje, "
        f"{MODELO_TAM / 1e9:.1f} GB). Es SOLO esta vez; "
        "después trabaja sin internet.")
    if not _descargar(MODELO_URL, destino, MODELO_TAM,
                      MODELO_SHA256, log,
                      "Descargando el cerebro de IA de Korteo "
                      "(solo la primera vez)"):
        return None
    log("  Cerebro de IA descargado y verificado. ✅")
    return destino


def _ruta_llama_server(log):
    """
    Ruta de llama-server, instalando el runtime si falta.
    Orden: la variante que ya funcionó (marcador), y si no
    CUDA → Vulkan → CPU. None si nada se pudo instalar.
    Solo Windows descarga; en otro sistema se acepta
    KORTEO_IA_LLAMA_DIR (pruebas en esta máquina).
    """
    carpeta_env = os.environ.get("KORTEO_IA_LLAMA_DIR")
    if carpeta_env:
        for nombre in ("llama-server", "llama-server.exe"):
            ruta = os.path.join(carpeta_env, nombre)
            if os.path.exists(ruta):
                return ruta, "env"
        return None, None
    if os.name != "nt":
        return None, None
    base = carpeta_ia()
    marcador = os.path.join(base, "variante.txt")
    orden = list(ORDEN_VARIANTES)
    try:
        with open(marcador, encoding="utf-8") as f:
            previa = f.read().strip()
        if previa in orden:
            orden.remove(previa)
            orden.insert(0, previa)
    except OSError:
        pass
    for variante in orden:
        carpeta_var = os.path.join(base, "llama-" + variante)
        exe = os.path.join(carpeta_var, "llama-server.exe")
        if os.path.exists(exe):
            return exe, variante
    # Nada instalado: descargar la primera variante (CUDA); si
    # su arranque falla, ServidorIA pide la siguiente con
    # instalar_variante().
    ruta, variante = instalar_variante(orden[0], log)
    return ruta, variante


def instalar_variante(variante, log):
    """Descarga y extrae el paquete de una variante del motor.
    Devuelve (ruta_llama_server, variante) o (None, variante)."""
    base = carpeta_ia()
    carpeta_var = os.path.join(base, "llama-" + variante)
    exe = os.path.join(carpeta_var, "llama-server.exe")
    if os.path.exists(exe):
        return exe, variante
    paquetes = PAQUETES_WIN[variante]
    total = sum(p[2] for p in paquetes)
    log("🧠 Descargando el motor de la IA de cortes "
        f"({NOMBRES_VARIANTE[variante]}, {total / 1e6:.0f} MB, "
        "solo la primera vez)…")
    for nombre, url, tam, sha in paquetes:
        zip_ruta = os.path.join(base, nombre)
        if not (os.path.exists(zip_ruta)
                and os.path.getsize(zip_ruta) == tam
                and _sha256(zip_ruta) == sha):
            if not _descargar(url, zip_ruta, tam, sha, log,
                              "Descargando el motor de IA de "
                              "Korteo (solo la primera vez)"):
                return None, variante
        _extraer_zip(zip_ruta, carpeta_var)
        try:
            os.remove(zip_ruta)
        except OSError:
            pass
    if os.path.exists(exe):
        log("  Motor de IA instalado. ✅")
        return exe, variante
    return None, variante


def _guardar_variante(variante):
    try:
        with open(os.path.join(carpeta_ia(), "variante.txt"),
                  "w", encoding="utf-8") as f:
            f.write(variante)
    except OSError:
        pass


# ------------------------------------------------------------ el servidor
class ServidorIA:
    """llama-server como subproceso externo (patrón ffmpeg):
    arranca en un puerto libre de 127.0.0.1, se consume por
    HTTP y se apaga limpio; nunca tumba el proceso de la app."""

    def __init__(self, ruta_server, ruta_modelo, log=None):
        self.ruta_server = ruta_server
        self.ruta_modelo = ruta_modelo
        self.log = log or _log_defecto
        self.proc = None
        self.puerto = None
        self.base = None

    # -- arranque con cadena de respaldo de capas GPU --------
    def arrancar(self, timeout_s=TIMEOUT_ARRANQUE_S):
        ngl_env = os.environ.get("KORTEO_IA_NGL")
        if ngl_env is not None:
            intentos = [int(ngl_env)]
        else:
            intentos = [99, 20, 0]
        ultimo = None
        for ngl in intentos:
            try:
                if self._arrancar_con(ngl, timeout_s):
                    return True
            except Exception as e:  # noqa: BLE001
                ultimo = e
                self.log(f"  El motor de IA no arrancó con "
                         f"{ngl} capas en la tarjeta: {e}")
            self.cerrar()
        if ultimo:
            self.log(f"  El motor de IA no pudo arrancar: {ultimo}")
        return False

    def _arrancar_con(self, ngl, timeout_s):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.puerto = s.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.puerto}"
        cmd = [self.ruta_server, "-m", self.ruta_modelo,
               "--host", "127.0.0.1", "--port", str(self.puerto),
               "-c", str(CTX_TOKENS),
               "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
               "-ngl", str(ngl), "--threads", str(os.cpu_count() or 4)]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"el motor se cerró al arrancar "
                    f"(código {self.proc.returncode})")
            try:
                with urllib.request.urlopen(
                        self.base + "/health", timeout=3) as r:
                    if r.status == 200:
                        return True
            except Exception:
                pass
            time.sleep(1.0)
        raise RuntimeError("el motor tardó demasiado en cargar "
                           "el modelo")

    # -- una llamada de chat con JSON forzado por esquema ----
    def chat(self, sistema, usuario, esquema, max_tokens=1024,
             temperature=0.5, timeout_s=240):
        cuerpo = {
            "model": "korteo-ia",
            "messages": [
                {"role": "system", "content": sistema},
                {"role": "user", "content": usuario},
            ],
            "temperature": temperature,
            "top_p": 0.8,
            "top_k": 20,
            "presence_penalty": 1.0,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "respuesta",
                                "schema": esquema, "strict": True},
            },
        }
        req = urllib.request.Request(
            self.base + "/v1/chat/completions",
            data=json.dumps(cuerpo).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            datos = json.loads(r.read().decode("utf-8"))
        contenido = datos["choices"][0]["message"]["content"]
        return json.loads(contenido), datos.get("timings") or {}

    def cerrar(self):
        if self.proc is not None:
            try:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    try:
                        self.proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                        self.proc.wait(timeout=5)
            except Exception:
                pass
            self.proc = None


_SERVIDOR = None


def _cerrar_al_salir():
    global _SERVIDOR
    if _SERVIDOR is not None:
        _SERVIDOR.cerrar()
        _SERVIDOR = None


atexit.register(_cerrar_al_salir)


def obtener_servidor(log):
    """Servidor IA compartido por todo el proceso (queda
    residente entre proyectos y tramos de live). None si la IA
    no está disponible: el llamador sigue por reglas."""
    global _SERVIDOR
    if os.environ.get("KORTEO_IA_DESACTIVADA", "").lower() \
            in ("1", "true", "si", "sí"):
        return None
    if _SERVIDOR is not None and _SERVIDOR.proc is not None \
            and _SERVIDOR.proc.poll() is None:
        return _SERVIDOR
    modelo = _ruta_modelo(log)
    if not modelo:
        log("  La IA de cortes no está disponible (no se pudo "
            "preparar el modelo); este proyecto va con el "
            "sistema de reglas de siempre.")
        return None
    ruta_server, variante = _ruta_llama_server(log)
    if not ruta_server:
        log("  La IA de cortes no está disponible (no se pudo "
            "preparar el motor); este proyecto va con el "
            "sistema de reglas de siempre.")
        return None
    servidor = ServidorIA(ruta_server, modelo, log=log)
    log("🧠 Arrancando la IA de cortes (modelo local, en tu "
        "propia PC)…")
    t0 = time.monotonic()
    if servidor.arrancar():
        if variante in ORDEN_VARIANTES:
            _guardar_variante(variante)
        log(f"  IA lista en {time.monotonic() - t0:.0f} s.")
        _SERVIDOR = servidor
        return servidor
    # El arranque falló con esta variante: probar la siguiente
    # (solo tiene sentido en Windows con paquetes descargables).
    if os.name == "nt" and variante in ORDEN_VARIANTES:
        idx = ORDEN_VARIANTES.index(variante)
        for siguiente in ORDEN_VARIANTES[idx + 1:]:
            ruta2, _ = instalar_variante(siguiente, log)
            if not ruta2:
                continue
            servidor = ServidorIA(ruta2, modelo, log=log)
            if servidor.arrancar():
                _guardar_variante(siguiente)
                log(f"  IA lista (motor {NOMBRES_VARIANTE[siguiente]}).")
                _SERVIDOR = servidor
                return servidor
    log("  La IA de cortes no pudo arrancar; este proyecto va "
        "con el sistema de reglas de siempre.")
    return None


# ------------------------------------------------------- frases y ajuste
def _mmss(segundos):
    segundos = max(0, int(segundos))
    return f"{segundos // 60:02d}:{segundos % 60:02d}"


def _ajustar_rango(frases, i, j, dur_min, dur_max):
    """
    Ajusta la ventana frases[i..j] al rango [dur_min, dur_max]
    SOLO con frases enteras (la misma filosofía que
    clips.detectar_momentos). Devuelve (i, j) ajustado o None
    si no encaja (una sola frase más larga que el máximo, o ni
    extendiendo se llega al 85 % del mínimo).
    """
    n = len(frases)
    while frases[j]["end"] - frases[i]["start"] < dur_min \
            and j + 1 < n:
        j += 1
    while j > i and \
            frases[j]["end"] - frases[i]["start"] > dur_max:
        j -= 1
    dur = frases[j]["end"] - frases[i]["start"]
    if dur > dur_max:
        return None
    if dur < dur_min * 0.85:
        return None
    return i, j


def _bloques(frases):
    """Agrupa las frases en bloques de ~8 min cortados SOLO en
    límites de frase. Devuelve lista de (desde, hasta) índices
    [desde, hasta) sobre la lista global de frases."""
    bloques = []
    desde = 0
    n = len(frases)
    for k in range(1, n + 1):
        if k == n or (frases[k - 1]["end"] - frases[desde]["start"]
                      >= SEG_BLOQUE and k - desde >= 20):
            bloques.append((desde, k))
            desde = k
    # Un último bloque muy corto se funde con el anterior.
    if len(bloques) >= 2:
        d, h = bloques[-1]
        if frases[h - 1]["end"] - frases[d]["start"] < 60:
            bloques[-2] = (bloques[-2][0], h)
            bloques.pop()
    return bloques


def _normalizar(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9 ]+", " ", s).strip()


def _titulo_copia(titulo, texto_momento):
    """True si el título es copia literal de la transcripción
    (normalizando acentos/puntuación)."""
    t = re.sub(r"\s+", " ", _normalizar(titulo))
    if len(t) < 12:
        return False
    cuerpo = re.sub(r"\s+", " ", _normalizar(texto_momento))
    return t in cuerpo


def _sanear_hashtags(tags):
    limpios = []
    for t in tags or []:
        t = re.sub(r"\s+", "", str(t or "").strip())
        if not t:
            continue
        if not t.startswith("#"):
            t = "#" + t
        t = re.sub(r"[^#A-Za-z0-9áéíóúñüÁÉÍÓÚÑÜ]", "", t)
        if len(t) > 2 and t.lower() not in [x.lower() for x in limpios]:
            limpios.append(t)
        if len(limpios) >= 4:
            break
    return limpios


def _recortar_texto(texto, maximo):
    texto = re.sub(r"\s+", " ", (texto or "")).strip()
    if len(texto) <= maximo:
        return texto
    corte = texto[:maximo].rsplit(" ", 1)[0].rstrip(" ,;:")
    return corte + "…"


# ------------------------------------------------------------- fase MAP
def _prompt_bloque(frases, desde, hasta, dur_min, dur_max,
                   n_clips_proyecto):
    lineas = []
    if desde > 0:
        f = frases[desde - 1]
        lineas.append(
            f"[F{desde:04d} {_mmss(f['start'])}–{_mmss(f['end'])}] "
            f"(CONTEXTO, no elegible) {f['text']}")
    for k in range(desde, hasta):
        f = frases[k]
        lineas.append(
            f"[F{k + 1:04d} {_mmss(f['start'])}–{_mmss(f['end'])}] "
            f"{f['text']}")
    return (
        f"El proyecto busca {n_clips_proyecto} reels en total en "
        f"todo el video. Este es uno de los bloques. Elige hasta 6 "
        f"candidatos de ESTE bloque; frase_inicio y frase_fin deben "
        f"ser IDs de frases elegibles de este bloque (nunca la de "
        f"CONTEXTO). Cada candidato debe durar entre {dur_min:.0f} "
        f"y {dur_max:.0f} segundos según las marcas de tiempo.\n\n"
        + "\n".join(lineas))


def _validar_candidatos_map(datos, frases, desde, hasta,
                            dur_min, dur_max):
    """Valida semánticamente la salida MAP (la gramática solo
    garantiza la forma): IDs dentro del bloque, ajuste al rango
    por frases enteras y puntos en 1–100."""
    validos = []
    for c in (datos or {}).get("candidatos") or []:
        try:
            i = int(c["frase_inicio"]) - 1
            j = int(c["frase_fin"]) - 1
            puntos = int(c["puntos"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (desde <= i <= j < hasta):
            continue
        ajuste = _ajustar_rango(frases, i, j, dur_min, dur_max)
        if ajuste is None:
            continue
        i, j = ajuste
        validos.append({
            "i": i, "j": j,
            "start": round(frases[i]["start"], 2),
            "end": round(frases[j]["end"], 2),
            "texto": " ".join(f["text"] for f in frases[i:j + 1]),
            "puntos": max(1, min(100, puntos)),
        })
    return validos


def _sin_solape(candidatos):
    """Quita solapados (gana el de más puntos), con 1 s de
    guarda, como el selector de reglas."""
    ordenados = sorted(candidatos, key=lambda c: -c["puntos"])
    elegidos = []
    for c in ordenados:
        if any(not (c["end"] <= e["start"] - 1.0
                    or c["start"] >= e["end"] + 1.0)
               for e in elegidos):
            continue
        elegidos.append(c)
    return elegidos


# ---------------------------------------------------------- fase REDUCE
def _prompt_reduce(candidatos, n_copy):
    lineas = []
    for num, c in enumerate(candidatos, 1):
        lineas.append(
            f"[CANDIDATO {num} · frases F{c['i'] + 1:04d}–"
            f"F{c['j'] + 1:04d} · {c['end'] - c['start']:.0f} s · "
            f"puntos por bloque: {c['puntos']}]\n{c['texto']}")
    return (
        f"Estos son los {len(candidatos)} mejores fragmentos "
        f"candidatos del video. Devuelve el ranking global "
        f"completo en «momentos» (los {len(candidatos)}, de "
        f"mejor a peor) identificando cada uno SOLO por su "
        f"número de CANDIDATO (el número que va tras la palabra "
        f"CANDIDATO en su encabezado: 1, 2, 3…), y escribe el "
        f"copy final SOLO de los {n_copy} primeros.\n\n"
        + "\n\n".join(lineas))


def _validar_reduce(datos, candidatos, n_copy, servidor, log):
    """
    Valida el ranking+copy de REDUCE contra los candidatos
    reales (por su número de candidato). Devuelve la lista
    ordenada de momentos con «copy» en los primeros n_copy
    (o None si la salida no se puede aprovechar en absoluto).
    """
    # Los momentos se identifican por su NÚMERO DE CANDIDATO
    # (1, 2, 3… en el orden presentado), no por los IDs de
    # frase: en la práctica los modelos tienden a renumerar
    # los IDs grandes y el ranking se perdía entero; el
    # ordinal es imposible de confundir.
    salida = []
    vistos = set()
    crudos = {}
    for m in (datos or {}).get("momentos") or []:
        try:
            idx = int(m["candidato"]) - 1
            puntos = int(m["puntos"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= idx < len(candidatos)) or idx in vistos:
            continue
        vistos.add(idx)
        crudos[idx] = m
        base = dict(candidatos[idx])
        base["_idx"] = idx
        base["puntos"] = max(1, min(100, puntos))
        base["copy"] = None
        salida.append(base)
    if not salida:
        return None
    # Los candidatos que el modelo no devolvió van al final con
    # su puntuación de bloque (salvamento parcial).
    resto = [(k, c) for k, c in enumerate(candidatos)
             if k not in vistos]
    resto.sort(key=lambda kc: -kc[1]["puntos"])
    for k, c in resto:
        cc = dict(c)
        cc["_idx"] = k
        cc["copy"] = None
        salida.append(cc)
    # Copy de los primeros n_copy según el JSON recibido.
    for pos, momento in enumerate(salida[:n_copy]):
        crudo = crudos.get(momento.get("_idx")) or {}
        titulo = _recortar_texto(crudo.get("titulo"), 70)
        descripcion = _recortar_texto(crudo.get("descripcion"), 240)
        hashtags = _sanear_hashtags(crudo.get("hashtags"))
        if titulo and _titulo_copia(titulo, momento["texto"]):
            momento["_titulo_malo"] = titulo
            titulo = _reescribir_titulo(servidor, momento, log) \
                or ""
            momento.pop("_titulo_malo", None)
        if titulo or descripcion or hashtags:
            momento["copy"] = {
                "titulo": titulo or None,
                "descripcion": descripcion or None,
                "hashtags": hashtags,
            }
    for momento in salida:
        momento.pop("_idx", None)
    return salida


def _reescribir_titulo(servidor, momento, log):
    """Micro-llamada barata: solo reescribe el título cuando el
    de REDUCE copió la transcripción literal."""
    try:
        datos, _ = servidor.chat(
            "Eres un editor de titulares virales en español. "
            "Devuelves SOLO el JSON del esquema. /no_think",
            "Este título copia literalmente el texto del "
            f"fragmento y no vale: «{momento.get('_titulo_malo', '')}»"
            f"\n\nFragmento:\n{momento['texto']}\n\nEscribe OTRO "
            "título gancho de máximo 70 caracteres, con tus "
            "propias palabras, que NO copie ninguna frase del "
            "fragmento y dé ganas de ver el video.",
            ESQUEMA_TITULO, max_tokens=120, temperature=0.7,
            timeout_s=120)
        titulo = _recortar_texto(datos.get("titulo"), 70)
        if titulo and not _titulo_copia(titulo, momento["texto"]):
            return titulo
    except Exception as e:  # noqa: BLE001
        log(f"  No se pudo reescribir un título: {e}")
    return None


# ------------------------------------------------------------ las fases
def _fase_map(servidor, frases, bloques, dur_min, dur_max,
              n_objetivo, log, cancel_event=None):
    """
    Fase MAP: un pase por bloque de ~8 min. Devuelve
    (candidatos, bloques_fallidos); cada candidato trae
    {i, j, start, end, texto, puntos} con la ventana YA
    ajustada al rango por frases enteras.
    """
    candidatos = []
    bloques_fallidos = 0
    t_map = time.monotonic()
    for num, (desde, hasta) in enumerate(bloques, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelado("Cancelado durante la fase IA.")
        sistema = SISTEMA_MAP.format(dur_min=dur_min,
                                     dur_max=dur_max)
        usuario = _prompt_bloque(frases, desde, hasta,
                                 dur_min, dur_max, n_objetivo)
        datos = None
        error = ""
        for intento in (1, 2):
            try:
                datos, _ = servidor.chat(
                    sistema,
                    usuario if intento == 1 else
                    usuario + f"\n\nNOTA: tu respuesta anterior "
                    f"no fue válida ({error}). Devuelve SOLO "
                    "el JSON del esquema, con IDs de frases "
                    "elegibles de este bloque.",
                    ESQUEMA_MAP, max_tokens=1000,
                    temperature=0.5 if intento == 1 else 0.2,
                    timeout_s=TIMEOUT_MAP_S)
                break
            except Exception as e:  # noqa: BLE001
                datos = None
                error = str(e)[:120]
        if datos is None:
            bloques_fallidos += 1
            log(f"  ⚠️ IA: el bloque {num} no contestó bien "
                f"({error}); se sigue con los demás bloques.")
            continue
        validos = _validar_candidatos_map(
            datos, frases, desde, hasta, dur_min, dur_max)
        candidatos.extend(validos)
        log(f"  🧠 IA: bloque {num}/{len(bloques)} revisado "
            f"({len(validos)} candidato(s), "
            f"{time.monotonic() - t_map:.0f} s de fase IA).")
    return candidatos, bloques_fallidos


def _fase_reduce(servidor, candidatos, n_objetivo, log):
    """
    Fase REDUCE: ranking global + copy de los mejores sobre
    los candidatos de MAP (ya sin solape y ordenados). Si la
    llamada no se puede aprovechar, devuelve el orden de MAP
    sin copy (salvamento). Los momentos conservan {i, j} para
    que el llamador decida; el copy va en «copy».
    """
    para_reduce = candidatos[:MAX_CANDIDATOS_REDUCE]
    n_copy = min(len(para_reduce), max(1, n_objetivo))
    log(f"🧠 IA: comparando los {len(para_reduce)} mejores "
        f"momentos de todo el video y escribiendo los "
        f"textos de los {n_copy} primeros…")
    sistema = SISTEMA_REDUCE.format(n_copy=n_copy)
    usuario = _prompt_reduce(para_reduce, n_copy)
    pool = None
    error = ""
    for intento in (1, 2):
        try:
            datos, _ = servidor.chat(
                sistema,
                usuario if intento == 1 else
                usuario + f"\n\nNOTA: tu respuesta anterior "
                f"no fue válida ({error}). Devuelve SOLO el "
                "JSON del esquema.",
                ESQUEMA_REDUCE, max_tokens=3072,
                temperature=0.5 if intento == 1 else 0.2,
                timeout_s=TIMEOUT_REDUCE_S)
        except Exception as e:  # noqa: BLE001
            error = str(e)[:120]
            continue
        pool = _validar_reduce(datos, para_reduce, n_copy,
                               servidor, log)
        if pool:
            break
        error = "ningún momento válido en el ranking"
    if not pool:
        # Salvamento: el ranking de bloques sirve tal cual,
        # sin copy (los textos salen por reglas).
        log("  ⚠️ IA: la comparación final no salió bien; "
            "se usa el orden por bloques, sin textos de IA.")
        pool = [dict(c, copy=None) for c in candidatos]
    return pool


# ------------------------------------------------------- entrada pública
def seleccionar_con_ia(segmentos, duracion_total, n_objetivo,
                       dur_min, dur_max, log=None,
                       cancel_event=None):
    """
    Pool de momentos elegido por la IA local, en el MISMO
    formato que clips.detectar_momentos: lista ordenada de
    {start, end, texto, puntos} y, en los mejores, «copy» =
    {titulo, descripcion, hashtags(≤4)} para textos.py.
    Devuelve None si la IA no está disponible o falla del todo
    (el llamador cae al sistema de reglas). Si el pool válido
    queda corto, lo completa con momentos de reglas (sin copy)
    y lo anota en el registro.
    """
    log = log or _log_defecto
    t0 = time.monotonic()
    frases = clips_mod.frases_con_tiempos(segmentos)
    if len(frases) < 3 or duracion_total <= 0:
        return None
    servidor = obtener_servidor(log)
    if servidor is None:
        return None
    try:
        # ---------------- MAP por bloques ----------------
        bloques = _bloques(frases)
        log(f"🧠 IA: revisando el video por ideas completas "
            f"({len(frases)} frases en {len(bloques)} bloque(s))…")
        t_map = time.monotonic()
        candidatos, bloques_fallidos = _fase_map(
            servidor, frases, bloques, dur_min, dur_max,
            n_objetivo, log, cancel_event)
        if not candidatos:
            if bloques_fallidos:
                log("  La IA no pudo revisar el video (los "
                    "bloques no contestaron a tiempo); se usan "
                    "las reglas de siempre.")
            else:
                log("  La IA no encontró momentos con idea "
                    "completa en este video; se usan las reglas "
                    "de siempre.")
            return None
        candidatos = _sin_solape(candidatos)
        candidatos.sort(key=lambda c: -c["puntos"])

        # ---------------- REDUCE: ranking + copy ------------
        t_red = time.monotonic()
        pool = _fase_reduce(servidor, candidatos, n_objetivo, log)
        for c in pool:
            c.pop("_titulo_crudo", None)
            c.pop("i", None)
            c.pop("j", None)
        pool = pool[:max(n_objetivo, 1)]

        # -------- Completar con reglas si el pool quedó corto --
        if len(pool) < n_objetivo:
            faltan = n_objetivo - len(pool)
            respaldo = clips_mod.detectar_momentos(
                segmentos, duracion_total,
                n_objetivo + len(pool) + 4, dur_min, dur_max,
                log=None)
            agregados = 0
            for r in respaldo:
                if agregados >= faltan:
                    break
                if any(not (r["end"] <= p["start"] - 1.0
                            or r["start"] >= p["end"] + 1.0)
                       for p in pool):
                    continue
                r = dict(r)
                r["copy"] = None
                pool.append(r)
                agregados += 1
            if agregados:
                log(f"  🧠 IA: el pool quedó en {len(pool)} "
                    f"momentos ({agregados} completados con el "
                    "sistema de reglas).")
        con_copy = sum(1 for p in pool if p.get("copy"))
        log(f"⏱️ Fase IA: {time.monotonic() - t0:.0f} s en "
            f"total (bloques {t_red - t_map:.0f} s · comparación "
            f"final {time.monotonic() - t_red:.0f} s) — "
            f"{len(pool)} momentos elegidos por ideas completas, "
            f"{con_copy} con textos escritos por la IA.")
        return pool
    except Cancelado:
        raise
    except Exception as e:  # noqa: BLE001 - la IA nunca bloquea
        log(f"  La IA de cortes falló ({e}); se usan las reglas "
            "de siempre.")
        return None

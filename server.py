# -*- coding: utf-8 -*-
"""
server.py — Reels ACN Studio v2.0 (versión PORTÁTIL WEB).

Sustituye la ventana Tkinter por una página en el navegador:
  http://127.0.0.1:8765

- Solo usa la biblioteca estándar de Python (http.server). Sin Flask.
- Reutiliza pipeline.py / clips.py / transcribir.py / textos.py tal cual:
  análisis del video completo, reels a pantalla completa 9:16 con
  seguimiento de cara, live en tramos, título/descripción/hashtags.
- Pensado para el paquete portátil: el .bat arranca este servidor con el
  Python incluido en la carpeta y abre el navegador solo.

Uso:
  python server.py [--puerto 8765] [--sin-navegador]
"""
import argparse
import collections
import json
import os
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------------------------------------------------------- rutas
CONGELADO = getattr(sys, "frozen", False)
DIR_APP = os.path.dirname(os.path.abspath(__file__))
if CONGELADO:
    # .exe de PyInstaller: los recursos de solo lectura (logos, bin/)
    # viven en la carpeta temporal de desempaque (_MEIPASS), pero la
    # SALIDA y el REGISTRO quedan JUNTO AL .EXE, nunca en _MEIPASS.
    RECURSOS = os.path.abspath(sys._MEIPASS)
    DIR_BASE = os.path.dirname(os.path.abspath(sys.executable))
else:
    # Script suelto / paquete portátil: la raíz es la carpeta de la app
    # (o su padre si server.py vive en app/).
    RECURSOS = os.path.dirname(DIR_APP) \
        if os.path.basename(DIR_APP) == "app" else DIR_APP
    DIR_BASE = RECURSOS
RAIZ = RECURSOS
for extra in (os.path.join(RECURSOS, "packages"), DIR_APP, RECURSOS):
    if os.path.isdir(extra) and extra not in sys.path:
        sys.path.insert(0, extra)
for _carpeta_bin in (os.path.join(RECURSOS, "bin"),
                     os.path.join(DIR_BASE, "bin")):
    if os.path.isdir(_carpeta_bin) and \
            _carpeta_bin not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _carpeta_bin + os.pathsep + \
            os.environ.get("PATH", "")

SALIDA_DEFECTO = os.path.join(DIR_BASE, "SalidaReels")
ARCHIVO_REGISTRO = os.path.join(DIR_BASE, "registro.txt")
PUERTO_DEFECTO = 8765

# ---------------------------------------------------------------- estado
_lock = threading.Lock()
_proyectos = []            # dicts: id, url, clips, duracion, minutos,
                           # estado, mensaje, carpeta
_log = collections.deque(maxlen=600)
_estado = {"procesando": False, "salida": SALIDA_DEFECTO}
_cancel = threading.Event()
_siguiente_id = [1]


def registrar(mensaje):
    texto = str(mensaje)
    with _lock:
        _log.append(texto)
    print(texto, flush=True)
    try:  # el registro también queda en un archivo junto a la app/.exe
        with open(ARCHIVO_REGISTRO, "a", encoding="utf-8") as f:
            f.write(texto + "\n")
    except Exception:
        pass


def _progreso_de(proyecto):
    def _prog(fraccion, mensaje=""):
        proyecto["mensaje"] = mensaje or proyecto["mensaje"]
    return _prog


def _trabajador():
    """Procesa la cola de proyectos, de uno en uno."""
    import pipeline
    with _lock:
        _estado["procesando"] = True
    try:
        while True:
            with _lock:
                pendientes = [p for p in _proyectos
                              if p["estado"] == "en cola"]
            if not pendientes:
                break
            proyecto = pendientes[0]
            proyecto["estado"] = "procesando"
            proyecto["mensaje"] = "Empezando…"
            registrar(f"\n=== Proyecto: {proyecto['url']} "
                      f"({proyecto['clips']} clips de "
                      f"{proyecto['duracion']} s, "
                      f"medio: {proyecto.get('medio') or 'Sin marca'}) ===")
            try:
                resultado = pipeline.procesar_proyecto(
                    url=proyecto["url"],
                    medio=proyecto.get("medio"),
                    n_clips=proyecto["clips"],
                    duracion_clip=proyecto["duracion"],
                    carpeta_salida=_estado["salida"],
                    minutos_tramo=proyecto["minutos"],
                    cancel_event=_cancel,
                    log=registrar,
                    progreso=_progreso_de(proyecto))
                proyecto["carpeta"] = resultado.get("carpeta", "")
                proyecto["estado"] = "terminado"
                proyecto["mensaje"] = (
                    f"Listo: {len(resultado.get('reels', []))} reels en "
                    f"{proyecto['carpeta']}")
            except Exception as e:  # un proyecto malo no detiene la cola
                from clips import Cancelado
                if isinstance(e, Cancelado) or _cancel.is_set():
                    proyecto["estado"] = "detenido"
                    proyecto["mensaje"] = "Detenido por ti."
                    registrar("Proyecto detenido.")
                    _cancel.clear()
                else:
                    proyecto["estado"] = "error"
                    proyecto["mensaje"] = f"Error: {e}"
                    registrar(f"ERROR en este proyecto: {e}")
    finally:
        with _lock:
            _estado["procesando"] = False
        registrar("Cola terminada. Tus reels están en la carpeta de salida.")


# ---------------------------------------------------------------- página
PAGINA = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Reels ACN Studio</title>
<style>
  body { font-family: 'Segoe UI', Arial, sans-serif; background:#111418;
         color:#f2f2f2; margin:0; padding:0; }
  .caja { max-width: 860px; margin: 0 auto; padding: 20px 16px 40px; }
  h1 { font-size: 28px; margin: 10px 0 2px; }
  .sub { color:#b9c0c8; margin: 0 0 18px; }
  .panel { background:#1b2027; border:1px solid #2c333d; border-radius:12px;
           padding:16px; margin-bottom:16px; }
  .panel h2 { font-size:18px; margin:0 0 10px; }
  textarea { width:100%; box-sizing:border-box; min-height:110px;
             border-radius:8px; border:1px solid #39424e; padding:10px;
             font-size:15px; background:#0d1013; color:#fff; }
  label { display:block; font-size:14px; color:#cfd6dd; margin:10px 0 4px; }
  input[type=number], select { font-size:16px; padding:8px; border-radius:8px;
             border:1px solid #39424e; background:#0d1013; color:#fff;
             width:110px; }
  .fila { display:flex; gap:18px; flex-wrap:wrap; }
  button { font-size:17px; font-weight:600; border:0; border-radius:10px;
           padding:12px 22px; cursor:pointer; }
  .grande { background:#e63946; color:#fff; width:100%; margin-top:14px; }
  .grande:disabled { background:#555; cursor:default; }
  .normal { background:#2f6fed; color:#fff; }
  .gris { background:#39424e; color:#fff; }
  table { width:100%; border-collapse:collapse; font-size:14px; }
  td, th { padding:8px 6px; border-bottom:1px solid #2c333d;
           text-align:left; vertical-align:top; }
  .estado { font-weight:700; }
  .ok { color:#5ad06e; } .mal { color:#ff7b72; } .curso { color:#ffd166; }
  #log { background:#0d1013; border:1px solid #2c333d; border-radius:8px;
         padding:10px; height:220px; overflow-y:auto; white-space:pre-wrap;
         font-family:Consolas, monospace; font-size:13px; }
  .mini { font-size:13px; color:#b9c0c8; }
  td input[type=number] { width:64px; font-size:14px; padding:4px; }
</style>
</head>
<body>
<div class="caja">
  <h1>🎬 Reels ACN Studio</h1>
  <p class="sub">Pega los links, elige cuántos clips quieres y de qué
  duración, y pulsa el botón grande. Los reels salen solos, en vertical
  a pantalla completa, con subtítulos, título, descripción y hashtags.</p>

  <div class="panel">
    <h2>1. Pega los links (uno por línea)</h2>
    <textarea id="links" placeholder="https://www.youtube.com/watch?v=...
https://www.facebook.com/..."></textarea>
    <div class="fila">
      <div><label>¿Cuántos clips por proyecto?</label>
        <input type="number" id="clips" value="5" min="1" max="30"></div>
      <div><label>Duración de cada clip (segundos)</label>
        <select id="duracion">
          <option>15</option><option>30</option><option>45</option>
          <option selected>59</option><option>60</option><option>90</option>
        </select>
        <input type="number" id="duracion_otra" min="5" max="90"
               placeholder="Otro: 5–90" style="width:130px"></div>
      <div><label>Medio / marca de los reels</label>
        <select id="medio" style="width:230px">
          <option>@MediosACN</option><option>Diario Libertad</option>
          <option>Noticias SIM</option><option>TeleMacro</option>
          <option>Cristianos Unidos</option>
          <option>Comunitarios al Día</option>
          <option>Diario La Vox</option><option>Fe y Política</option>
          <option>Líder Municipal</option>
          <option>Lo Último de Hoy</option>
          <option>Sociedad Comunitaria</option>
          <option>Ranking Político</option>
          <option>Villaman con el Pueblo</option>
          <option>El Papá de las Redes</option>
          <option>Sin marca</option>
        </select>
        <div class="mini">Los reels salen con el logo (o el nombre)
        de ese medio en la esquina, y su hashtag en los textos.</div></div>
      <div><label>Si es un LIVE: minutos por tramo</label>
        <input type="number" id="minutos" value="5" min="1" max="30">
        <div class="mini">En un live, los reels van saliendo cada
        tramo, sin esperar a que termine.</div></div>
    </div>
    <button class="grande" id="btn_agregar">➕ Agregar a la lista</button>
  </div>

  <div class="panel">
    <h2>2. Tus proyectos</h2>
    <table><thead><tr><th>Link</th><th>Medio</th><th>Clips</th>
      <th>Segundos</th><th>Estado</th></tr></thead><tbody id="tabla">
      <tr><td colspan="5" class="mini">Todavía no hay proyectos.</td></tr>
      </tbody></table>
    <button class="grande" id="btn_procesar">▶ HACER MIS REELS</button>
    <div class="fila" style="margin-top:12px">
      <button class="gris" id="btn_detener">■ Detener</button>
      <button class="normal" id="btn_carpeta">📂 Abrir carpeta de reels</button>
    </div>
    <p class="mini" id="salida"></p>
  </div>

  <div class="panel">
    <h2>3. Lo que va pasando</h2>
    <div id="log">Cargando…</div>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
async function api(ruta, datos) {
  const r = await fetch(ruta, {method: datos ? 'POST' : 'GET',
    headers: {'Content-Type': 'application/json'},
    body: datos ? JSON.stringify(datos) : undefined});
  return r.json();
}
$('btn_agregar').onclick = async () => {
  const links = $('links').value.trim();
  if (!links) { alert('Pega al menos un link.'); return; }
  let dur = parseInt($('duracion_otra').value) ||
            parseInt($('duracion').value);
  await api('/api/agregar', {links,
    clips: parseInt($('clips').value) || 5, duracion: dur,
    minutos: parseFloat($('minutos').value) || 5,
    medio: $('medio').value});
  $('links').value = ''; $('duracion_otra').value = '';
  refrescar();
};
$('btn_procesar').onclick = async () => {
  await api('/api/procesar', {}); refrescar();
};
$('btn_detener').onclick = async () => { await api('/api/detener', {}); };
$('btn_carpeta').onclick = async () => { await api('/api/carpeta', {}); };
function claseEstado(e) {
  return e === 'terminado' ? 'ok' : (e === 'error' ? 'mal' :
         (e === 'procesando' ? 'curso' : ''));
}
async function refrescar() {
  try {
    const e = await api('/api/estado');
    $('salida').textContent = 'Carpeta de salida: ' + e.salida;
    $('btn_procesar').disabled = e.procesando;
    const tb = $('tabla');
    if (!e.proyectos.length) {
      tb.innerHTML = '<tr><td colspan="5" class="mini">' +
        'Todavía no hay proyectos.</td></tr>';
    } else {
      tb.innerHTML = e.proyectos.map(p =>
        '<tr><td style="word-break:break-all">' + p.url + '</td>' +
        '<td>' + (p.medio || 'Sin marca') + '</td>' +
        '<td>' + p.clips + '</td><td>' + p.duracion + '</td>' +
        '<td class="estado ' + claseEstado(p.estado) + '">' + p.estado +
        (p.mensaje ? '<div class="mini">' + p.mensaje + '</div>' : '') +
        '</td></tr>').join('');
    }
    $('log').textContent = e.log.join('\\n');
    $('log').scrollTop = $('log').scrollHeight;
  } catch (err) { /* el servidor puede estar arrancando */ }
}
setInterval(refrescar, 2000); refrescar();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- HTTP
class Manejador(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silencio en consola
        pass

    def _json(self, datos, codigo=200):
        cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _leer_json(self):
        largo = int(self.headers.get("Content-Length") or 0)
        if largo <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(largo).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            cuerpo = PAGINA.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)
        elif self.path == "/api/estado":
            with _lock:
                self._json({
                    "proyectos": [dict(p) for p in _proyectos],
                    "log": list(_log),
                    "procesando": _estado["procesando"],
                    "salida": _estado["salida"],
                })
        else:
            self._json({"error": "no encontrado"}, 404)

    def do_POST(self):
        datos = self._leer_json()
        if self.path == "/api/agregar":
            import pipeline
            import marcas as marcas_mod
            medio = str(datos.get("medio") or "Sin marca")
            if medio not in marcas_mod.MEDIOS:
                medio = "Sin marca"
            creados = 0
            for linea in str(datos.get("links", "")).splitlines():
                url = linea.strip()
                if not url:
                    continue
                try:
                    duracion = pipeline.validar_duracion(
                        datos.get("duracion", 59))
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                with _lock:
                    _proyectos.append({
                        "id": _siguiente_id[0], "url": url,
                        "medio": medio,
                        "clips": max(1, int(datos.get("clips", 5))),
                        "duracion": duracion,
                        "minutos": float(datos.get("minutos", 5)),
                        "estado": "en cola", "mensaje": "", "carpeta": "",
                    })
                    _siguiente_id[0] += 1
                creados += 1
            registrar(f"Se agregaron {creados} proyecto(s) a la lista.")
            self._json({"ok": True, "creados": creados})
        elif self.path == "/api/procesar":
            with _lock:
                if _estado["procesando"]:
                    return self._json({"ok": False,
                                       "error": "Ya está trabajando."})
                _estado["procesando"] = True
            threading.Thread(target=_trabajador, daemon=True).start()
            self._json({"ok": True})
        elif self.path == "/api/detener":
            _cancel.set()
            registrar("Deteniendo el proyecto actual…")
            self._json({"ok": True})
        elif self.path == "/api/carpeta":
            carpeta = _estado["salida"]
            os.makedirs(carpeta, exist_ok=True)
            try:
                if sys.platform.startswith("win"):
                    os.startfile(carpeta)  # noqa: S606 - explorador Windows
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", carpeta])
                else:
                    subprocess.Popen(["xdg-open", carpeta])
                abierto = True
            except Exception as e:
                registrar(f"No se pudo abrir la carpeta: {e}")
                abierto = False
            self._json({"ok": abierto, "carpeta": carpeta})
        else:
            self._json({"error": "no encontrado"}, 404)


def main():
    ap = argparse.ArgumentParser(description="Reels ACN Studio — web local")
    ap.add_argument("--puerto", type=int, default=PUERTO_DEFECTO)
    ap.add_argument("--sin-navegador", action="store_true",
                    help="No abrir el navegador (pruebas)")
    args = ap.parse_args()
    os.makedirs(_estado["salida"], exist_ok=True)
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", args.puerto), Manejador)
    except OSError:
        # Puerto ocupado: probablemente ya está abierta la app.
        print("La app ya está abierta. Abriendo el navegador…", flush=True)
        if not args.sin_navegador:
            webbrowser.open(f"http://127.0.0.1:{args.puerto}")
        return
    url = f"http://127.0.0.1:{args.puerto}"
    registrar(f"Reels ACN Studio listo en {url}")
    registrar(f"Carpeta de salida: {_estado['salida']}")
    if not args.sin_navegador:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    # Subproceso hijo: dentro del .exe no existe «python -m yt_dlp»;
    # pipeline.py invoca «<exe> --hijo-ytdlp ...» y aquí se despacha.
    if len(sys.argv) > 1 and sys.argv[1] == "--hijo-ytdlp":
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        import yt_dlp
        try:
            resultado = yt_dlp.main()
        except SystemExit as e:
            sys.exit(e.code if isinstance(e.code, int) else 0)
        sys.exit(resultado if isinstance(resultado, int) else 0)
    main()

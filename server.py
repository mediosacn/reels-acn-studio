# -*- coding: utf-8 -*-
"""
server.py — Reels ACN Studio v2.0 (versión PORTÁTIL WEB).

Sustituye la ventana Tkinter por una página en el navegador:
  http://127.0.0.1:8765

- Solo usa la biblioteca estándar de Python (http.server). Sin Flask.
- Reutiliza pipeline.py / clips.py / transcribir.py / textos.py tal cual:
  análisis del video completo, reels a pantalla completa 9:16 con
  encuadre FIJO centrado en la persona, live en tramos,
  título/descripción/hashtags.
- v2.2: el medio es de SELECCIÓN MÚLTIPLE (multimarca): de un mismo
  video salen los reels de cada medio elegido en una sola corrida,
  cada medio en su carpeta SalidaReels/<MEDIO>/<proyecto-fecha-hora>/
  y sin sobrescribir nunca los reels de corridas anteriores.
- v2.5: con varias marcas, cada medio recibe reels de MOMENTOS
  DISTINTOS del video (no el mismo reel repetido con otro logo).
- v2.6: autorreparación (cadena de descarga ampliada con
  impersonación de Chrome y segunda vuelta tras esperar 60 s;
  si descargar es imposible, se GRABA el flujo; el live graba
  con las estrategias de desbloqueo) y botón «Borrar archivos
  descargados» que vacía las carpetas completas de la carpeta de
  trabajo «Trabajo», sin tocar jamás la salida de reels.
- Pensado para el paquete portátil: el .bat arranca este servidor con el
  Python incluido en la carpeta y abre el navegador solo.

Uso:
  python server.py [--puerto 8765] [--sin-navegador]
"""
import argparse
import collections
import json
import os
import shutil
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
# Carpeta de trabajo/descargas (v2.6): aquí viven las carpetas que
# la app genera con los videos descargados o grabados y los restos
# temporales de cada proyecto. El botón «Borrar archivos
# descargados» borra esas carpetas COMPLETAS (todo su árbol) hasta
# dejar esta carpeta vacía; la carpeta de SALIDA con los reels
# terminados NUNCA se toca desde ese botón.
DIR_TRABAJO = os.environ.get("REELS_DIR_TRABAJO") or \
    os.path.join(DIR_BASE, "Trabajo")
os.environ["REELS_DIR_TRABAJO"] = DIR_TRABAJO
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
# Estados en los que un proyecto ya no trabaja y se puede quitar de
# la lista (v2.2). Quitar NUNCA borra archivos del disco.
ESTADOS_QUITABLES = ("terminado", "error", "detenido")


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


def _tamano_carpeta(ruta):
    """Bytes totales de una carpeta y todo lo que contiene."""
    total = 0
    for base, _dirs, archivos in os.walk(ruta):
        for nombre in archivos:
            try:
                total += os.path.getsize(os.path.join(base, nombre))
            except OSError:
                pass
    return total


def _humano(nbytes):
    """Tamaño legible: «0 B», «12.3 MB», «1.8 GB»…"""
    n = float(nbytes or 0)
    for unidad in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unidad == "TB":
            return f"{n:.0f} {unidad}" if unidad == "B" \
                else f"{n:.1f} {unidad}"
        n /= 1024
    return f"{n:.1f} TB"


def _vaciar_carpeta_trabajo():
    """
    Borra LAS CARPETAS COMPLETAS generadas en la carpeta de
    trabajo/descargas (v2.6, aclaración de José: «borra las
    carpetas completas, con todos los archivos»): cada elemento de
    la carpeta de trabajo — carpeta de proyecto con su video
    descargado/grabado y restos, o archivo suelto — se elimina con
    TODO su árbol, hasta dejar la carpeta vacía (se recrea limpia
    si hiciera falta). No borra archivos sueltos uno a uno dentro
    de las carpetas de salida: esta función SOLO actúa sobre
    DIR_TRABAJO, nunca sobre la carpeta de reels terminados.
    Devuelve (bytes_liberados, nombres_que_no_se_pudieron_borrar).
    """
    os.makedirs(DIR_TRABAJO, exist_ok=True)
    antes = _tamano_carpeta(DIR_TRABAJO)
    saltados = []
    for nombre in os.listdir(DIR_TRABAJO):
        ruta = os.path.join(DIR_TRABAJO, nombre)
        try:
            if os.path.isdir(ruta) and not os.path.islink(ruta):
                shutil.rmtree(ruta)
            else:
                os.remove(ruta)
        except OSError:
            saltados.append(nombre)
    os.makedirs(DIR_TRABAJO, exist_ok=True)
    despues = _tamano_carpeta(DIR_TRABAJO)
    return max(0, antes - despues), saltados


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
            medios_proy = proyecto.get("medios") or \
                [proyecto.get("medio") or "Sin marca"]
            registrar(f"\n=== Proyecto: {proyecto['url']} "
                      f"({proyecto['clips']} clips de "
                      f"{proyecto['duracion']} s, "
                      f"medios: {', '.join(medios_proy)}) ===")
            try:
                resultado = pipeline.procesar_proyecto(
                    url=proyecto["url"],
                    medios=medios_proy,
                    n_clips=proyecto["clips"],
                    duracion_clip=proyecto["duracion"],
                    carpeta_salida=_estado["salida"],
                    minutos_tramo=proyecto["minutos"],
                    cancel_event=_cancel,
                    log=registrar,
                    progreso=_progreso_de(proyecto))
                carpetas_res = resultado.get("carpetas") or {}
                proyecto["carpeta"] = "; ".join(
                    carpetas_res.values()) or resultado.get("carpeta", "")
                proyecto["estado"] = "terminado"
                proyecto["mensaje"] = (
                    f"Listo: {len(resultado.get('reels', []))} reels "
                    f"en {len(carpetas_res) or 1} carpeta(s) de marca")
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
  * { box-sizing: border-box; }
  html, body { height: 100%; overflow: hidden; }
  body { font-family: 'Segoe UI', Arial, sans-serif; background:#111418;
         color:#f2f2f2; margin:0; padding:0; }
  .caja { height: 100vh; height: 100dvh; display: flex;
          flex-direction: column; gap: 8px; padding: 8px 12px; }
  header { display: flex; align-items: baseline; gap: 14px;
           flex-wrap: wrap; }
  h1 { font-size: 21px; margin: 0; white-space: nowrap; }
  .sub { color:#b9c0c8; margin: 0; font-size: 12.5px; flex: 1;
         min-width: 280px; }
  main { flex: 1; min-height: 0; display: grid;
         grid-template-columns: minmax(480px, 44%) 1fr; gap: 10px; }
  .panel { background:#1b2027; border:1px solid #2c333d;
           border-radius:10px; padding:10px 12px; }
  .panel h2 { font-size:15px; margin:0 0 6px; }
  .col-form { display: flex; flex-direction: column; min-height: 0;
              overflow: hidden; }
  textarea { width:100%; height:56px; resize:none; border-radius:8px;
             border:1px solid #39424e; padding:7px 9px; font-size:13.5px;
             background:#0d1013; color:#fff; }
  label { display:block; font-size:12.5px; color:#cfd6dd;
          margin:7px 0 3px; }
  input[type=number], select { font-size:14px; padding:5px 6px;
             border-radius:7px; border:1px solid #39424e;
             background:#0d1013; color:#fff; width:96px; }
  .fila { display:flex; gap:14px; flex-wrap:wrap; }
  button { font-size:15px; font-weight:600; border:0; border-radius:9px;
           padding:8px 16px; cursor:pointer; }
  .grande { background:#e63946; color:#fff; width:100%; margin-top:8px;
            padding:10px 16px; }
  .grande:disabled { background:#555; cursor:default; }
  .normal { background:#2f6fed; color:#fff; }
  .gris { background:#39424e; color:#fff; }
  .btn-quitar { font-size:12px; padding:4px 10px; }
  .medios { display:grid; grid-template-columns:repeat(3, minmax(0,1fr));
            gap:1px 10px; background:#0d1013; border:1px solid #39424e;
            border-radius:8px; padding:6px 9px; }
  .chk { display:flex; align-items:center; gap:5px; font-size:12.5px;
         color:#f2f2f2; margin:0; padding:1.5px 0; cursor:pointer; }
  .chk input { width:15px; height:15px; flex:none; margin:0; }
  .mini { font-size:11.5px; color:#b9c0c8; line-height:1.35;
          margin:5px 0 0; }
  .col-proy { display:flex; flex-direction:column; min-height:0; }
  .tabla-wrap { flex:1; min-height:0; overflow-y:auto; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  td, th { padding:5px 6px; border-bottom:1px solid #2c333d;
           text-align:left; vertical-align:top; }
  thead th { position:sticky; top:0; background:#1b2027; }
  .estado { font-weight:700; }
  .ok { color:#5ad06e; } .mal { color:#ff7b72; } .curso { color:#ffd166; }
  td input[type=number] { width:64px; font-size:14px; padding:4px; }
  #carpeta_salida { flex:1; min-width:180px; font-size:13.5px;
             padding:7px 9px; border-radius:8px; border:1px solid #39424e;
             background:#0d1013; color:#fff; }
  footer.panel { padding:6px 12px 8px; }
  footer h2 { font-size:13px; margin:0 0 4px; }
  #log { background:#0d1013; border:1px solid #2c333d; border-radius:8px;
         padding:6px 9px; height:62px; overflow:hidden;
         white-space:pre-wrap; font-family:Consolas, monospace;
         font-size:12px; }
  @media (max-width: 980px) {
    main { grid-template-columns: 1fr;
           grid-template-rows: auto 1fr; }
    .medios { grid-template-columns: repeat(2, minmax(0,1fr)); }
    textarea { height: 42px; }
    #log { height: 46px; }
    h1 { font-size: 18px; }
  }
</style>
</head>
<body>
<div class="caja">
  <header>
    <h1>🎬 Reels ACN Studio</h1>
    <p class="sub">Pega los links, elige cuántos clips quieres y de qué
    duración, y pulsa el botón grande. Los reels salen solos, en vertical
    a pantalla completa, con subtítulos, título, descripción y
    hashtags.</p>
  </header>
  <main>
  <div class="panel col-form">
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
               placeholder="Otro: 5–90" style="width:110px"></div>
      <div><label>Si es un LIVE: minutos por tramo</label>
        <input type="number" id="minutos" value="5" min="1" max="30">
        </div>
    </div>
    <label>Medios / marcas de los reels
      (puedes elegir VARIOS a la vez)</label>
    <div class="medios" id="medios">
      <label class="chk"><input type="checkbox" class="medio-check"
        value="@MediosACN" checked> @MediosACN</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Diario Libertad"> Diario Libertad</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Noticias SIM"> Noticias SIM</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="TeleMacro"> TeleMacro</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Cristianos Unidos"> Cristianos Unidos</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Comunitarios al Día"> Comunitarios al Día</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Diario La Vox"> Diario La Vox</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Fe y Política"> Fe y Política</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Líder Municipal"> Líder Municipal</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Lo Último de Hoy"> Lo Último de Hoy</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Sociedad Comunitaria"> Sociedad Comunitaria</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Ranking Político"> Ranking Político</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Villaman con el Pueblo"> Villaman con el Pueblo</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="El Papá de las Redes"> El Papá de las Redes</label>
      <label class="chk"><input type="checkbox" class="medio-check"
        value="Sin marca"> Sin marca</label>
    </div>
    <p class="mini">De UN mismo video salen los reels para CADA
    medio elegido en una sola corrida (no hay que repetir el
    proyecto por marca), y cada medio recibe reels DIFERENTES:
    momentos distintos del video, no el mismo reel repetido con
    otro logo. Cada medio guarda sus reels en su propia
    carpeta, con su logo (o su nombre) como marca de agua en el
    centro y su hashtag en los textos. Si no marcas ninguno,
    salen «Sin marca». En un live, los reels van saliendo cada
    tramo, sin esperar a que termine.</p>
    <label>📁 Carpeta donde se guardan los reels</label>
    <div class="fila" style="flex-wrap:nowrap; align-items:center">
      <input type="text" id="carpeta_salida">
      <button class="normal" id="btn_usar_carpeta">Usar esta carpeta</button>
    </div>
    <p class="mini">Ahí dentro cada medio guarda sus reels en su propia
    subcarpeta. El cambio aplica a los proyectos que se procesen
    DESPUÉS de pulsarlo. Si la carpeta no existe, se crea sola.</p>
    <button class="grande" id="btn_agregar">➕ Agregar a la lista</button>
  </div>

  <div class="panel col-proy">
    <h2>2. Tus proyectos</h2>
    <div class="tabla-wrap">
    <table><thead><tr><th>Link</th><th>Medio</th><th>Clips</th>
      <th>Segundos</th><th>Estado</th><th></th></tr></thead>
      <tbody id="tabla">
      <tr><td colspan="6" class="mini">Todavía no hay proyectos.</td></tr>
      </tbody></table>
    </div>
    <button class="grande" id="btn_procesar">▶ HACER MIS REELS</button>
    <div class="fila" style="margin-top:8px">
      <button class="gris" id="btn_detener">■ Detener</button>
      <button class="normal" id="btn_carpeta">📂 Abrir carpeta de reels</button>
      <button class="gris" id="btn_limpiar">🧹 Limpiar terminados</button>
      <button class="gris" id="btn_borrar_descargas">🗑 Borrar archivos descargados</button>
    </div>
    <p class="mini">«Quitar» y «Limpiar terminados» SOLO limpian esta
    lista: NO borran los archivos de reels ya guardados en tu disco.</p>
    <p class="mini">«Borrar archivos descargados» elimina las
    CARPETAS COMPLETAS de los videos descargados o grabados y los
    restos temporales de los proyectos, para liberar espacio.
    NUNCA toca tus reels terminados de la carpeta de salida.</p>
    <p class="mini" id="salida"></p>
  </div>
  </main>

  <footer class="panel">
    <h2>3. Lo que va pasando</h2>
    <div id="log">Cargando…</div>
  </footer>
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
  const medios = [...document.querySelectorAll('.medio-check:checked')]
    .map(c => c.value);
  await api('/api/agregar', {links,
    clips: parseInt($('clips').value) || 5, duracion: dur,
    minutos: parseFloat($('minutos').value) || 5,
    medios: medios.length ? medios : ['Sin marca']});
  $('links').value = ''; $('duracion_otra').value = '';
  refrescar();
};
$('btn_procesar').onclick = async () => {
  await api('/api/procesar', {}); refrescar();
};
$('btn_detener').onclick = async () => { await api('/api/detener', {}); };
$('btn_carpeta').onclick = async () => { await api('/api/carpeta', {}); };
$('btn_usar_carpeta').onclick = async () => {
  const r = await api('/api/salida',
    {carpeta: $('carpeta_salida').value.trim()});
  if (r.error) { alert(r.error); }
  refrescar();
};
$('btn_limpiar').onclick = async () => {
  await api('/api/limpiar', {}); refrescar();
};
$('btn_borrar_descargas').onclick = async () => {
  const e = await api('/api/estado');
  if (e.procesando) {
    alert('Hay un proyecto trabajando ahora mismo; ' +
          'espera a que termine para borrar las descargas.');
    return;
  }
  if (!confirm('Se borrarán TODAS las carpetas de los videos ' +
      'descargados o grabados y sus restos temporales, y se ' +
      'liberarán ' + (e.descargas_humano || '0 B') +
      '. Tus reels terminados NO se tocan. ¿Seguro?')) { return; }
  const r = await api('/api/borrar-descargas', {});
  if (r.error) { alert(r.error); }
  refrescar();
};
async function quitarProyecto(id) {
  await api('/api/quitar', {id}); refrescar();
}
function claseEstado(e) {
  return e === 'terminado' ? 'ok' : (e === 'error' ? 'mal' :
         (e === 'procesando' ? 'curso' : ''));
}
const QUITABLES = ['terminado', 'error', 'detenido'];
async function refrescar() {
  try {
    const e = await api('/api/estado');
    $('salida').textContent = 'Carpeta de salida: ' + e.salida;
    if (document.activeElement !== $('carpeta_salida')) {
      $('carpeta_salida').value = e.salida;
    }
    $('btn_procesar').disabled = e.procesando;
    $('btn_borrar_descargas').disabled = e.procesando;
    $('btn_borrar_descargas').textContent =
      '🗑 Borrar archivos descargados (' +
      (e.descargas_humano || '0 B') + ')';
    const tb = $('tabla');
    if (!e.proyectos.length) {
      tb.innerHTML = '<tr><td colspan="6" class="mini">' +
        'Todavía no hay proyectos.</td></tr>';
    } else {
      tb.innerHTML = e.proyectos.map(p =>
        '<tr><td style="word-break:break-all">' + p.url + '</td>' +
        '<td>' + ((p.medios && p.medios.length) ? p.medios.join(', ')
                 : (p.medio || 'Sin marca')) + '</td>' +
        '<td>' + p.clips + '</td><td>' + p.duracion + '</td>' +
        '<td class="estado ' + claseEstado(p.estado) + '">' + p.estado +
        (p.mensaje ? '<div class="mini">' + p.mensaje + '</div>' : '') +
        '</td><td>' + (QUITABLES.includes(p.estado)
          ? '<button class="gris btn-quitar" data-id="' + p.id +
            '">Quitar</button>' : '') +
        '</td></tr>').join('');
      tb.querySelectorAll('.btn-quitar').forEach(b => {
        b.onclick = () => quitarProyecto(parseInt(b.dataset.id));
      });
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
            tam_descargas = _tamano_carpeta(DIR_TRABAJO)
            with _lock:
                self._json({
                    "proyectos": [dict(p) for p in _proyectos],
                    "log": list(_log),
                    "procesando": _estado["procesando"],
                    "salida": _estado["salida"],
                    "descargas_bytes": tam_descargas,
                    "descargas_humano": _humano(tam_descargas),
                })
        else:
            self._json({"error": "no encontrado"}, 404)

    def do_POST(self):
        datos = self._leer_json()
        if self.path == "/api/agregar":
            import pipeline
            # Multimarca (v2.2): la página manda «medios» (lista de
            # los medios marcados). Se sigue aceptando el «medio»
            # único de la v2.1 por compatibilidad.
            crudos = datos.get("medios")
            if not isinstance(crudos, list) or not crudos:
                crudos = [datos.get("medio") or "Sin marca"]
            medios = pipeline._normalizar_medios(
                [str(m) for m in crudos])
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
                        "medio": ", ".join(medios),
                        "medios": medios,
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
        elif self.path == "/api/salida":
            # Cambiar la carpeta donde se guardan los reels (v2.2).
            # Aplica a los proyectos que se procesen después; si la
            # carpeta no existe, se crea. Queda avisado en el registro.
            ruta = str(datos.get("carpeta") or "").strip()
            if not ruta:
                return self._json(
                    {"error": "Escribe la ruta de la carpeta."}, 400)
            ruta = os.path.abspath(os.path.expanduser(ruta))
            try:
                os.makedirs(ruta, exist_ok=True)
            except Exception as e:
                return self._json(
                    {"error": f"No se pudo crear esa carpeta: {e}"},
                    400)
            with _lock:
                _estado["salida"] = ruta
            registrar(f"📁 Carpeta de salida cambiada a: {ruta} "
                      "(aplica a los proyectos siguientes)")
            self._json({"ok": True, "salida": ruta})
        elif self.path == "/api/quitar":
            # Quitar UN proyecto de la lista (solo si ya terminó,
            # dio error o fue detenido). NO borra archivos del disco.
            try:
                pid = int(datos.get("id"))
            except (TypeError, ValueError):
                return self._json({"error": "Falta el proyecto."}, 400)
            with _lock:
                proyecto = next((p for p in _proyectos
                                 if p["id"] == pid), None)
                if proyecto is None:
                    return self._json(
                        {"error": "Ese proyecto ya no está en la "
                                  "lista."}, 404)
                if proyecto["estado"] not in ESTADOS_QUITABLES:
                    return self._json(
                        {"error": "Ese proyecto todavía está trabajando "
                                  "o en cola; solo se pueden quitar los "
                                  "terminados, detenidos o con error."},
                        400)
                _proyectos.remove(proyecto)
            registrar(f"Proyecto quitado de la lista: {proyecto['url']} "
                      "(los reels guardados en el disco NO se borran)")
            self._json({"ok": True})
        elif self.path == "/api/limpiar":
            # Quitar de una vez todos los terminados/detenidos/error.
            # NO borra archivos del disco.
            with _lock:
                antes = len(_proyectos)
                _proyectos[:] = [p for p in _proyectos
                                 if p["estado"] not in
                                 ESTADOS_QUITABLES]
                quitados = antes - len(_proyectos)
            registrar(f"🧹 Lista limpiada: {quitados} proyecto(s) "
                      "quitado(s). Los reels guardados en el disco "
                      "NO se borran.")
            self._json({"ok": True, "quitados": quitados})
        elif self.path == "/api/borrar-descargas":
            # Borrar archivos descargados (v2.6): borra las
            # CARPETAS COMPLETAS de descargas/grabaciones que la
            # app generó en su carpeta de trabajo (con todos sus
            # archivos), hasta dejarla vacía. La carpeta de salida
            # con los reels terminados NUNCA se toca. Si hay un
            # proyecto trabajando, no se borra nada (sus archivos
            # están en uso).
            with _lock:
                trabajando = _estado["procesando"]
            if trabajando:
                return self._json(
                    {"error": "Hay un proyecto trabajando ahora "
                              "mismo; espera a que termine para "
                              "borrar las descargas."}, 400)
            liberados, saltados = _vaciar_carpeta_trabajo()
            registrar(f"🗑 Carpetas de descargas borradas por "
                      f"completo: se liberaron "
                      f"{_humano(liberados)}. Los reels de la "
                      "carpeta de salida NO se tocaron.")
            if saltados:
                registrar("⚠️ No se pudieron borrar estas carpetas "
                          "(¿en uso?): " + ", ".join(saltados))
            self._json({"ok": True, "liberados_bytes": liberados,
                        "liberados": _humano(liberados),
                        "saltados": saltados})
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
    os.makedirs(DIR_TRABAJO, exist_ok=True)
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

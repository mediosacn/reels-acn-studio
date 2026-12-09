# -*- coding: utf-8 -*-
"""
marcas.py — Marca por medio para los reels (pedido de José, 2026-12-04).

Cada proyecto elige un medio y sus reels salen con la marca puesta:
- Si en la carpeta «marcas» (junto a la app) hay un logo PNG del medio
  (ej.: marcas/mediosacn.png), se usa ese logo como marca de agua en
  el CENTRO del reel, a ~38 % del ancho y semitransparente (v2.4).
- Si NO hay logo, la marca es el USUARIO de red social del medio
  con su @ (v2.7 — pedido de José: «si una marca no tiene logo,
  que su logo sea ejemplo @feypolitica»), en texto centrado y
  semitransparente, igual que el logo.
- Cada medio tiene además su COLOR de acento (v2.7): los
  subtítulos de sus reels llevan ese color, para que se vean
  diferentes entre marcas.
- Cada medio tiene su WEB (v2.9; FIJA desde la v2.11): en
  los medios CON logo, la dirección de su página va en
  texto pequeño FIJO en una posición de los bordes ASIGNADA
  a ese medio (cada medio tiene la suya, distinta de la de
  los demás: ver posicion_dominio()); el LOGO va FIJO, un
  poco más abajo del centro, sin moverse (ver clips.py).
  Sin web conocida, no se muestra texto. Los medios sin
  logo (su marca es el @) no muestran dominio.
- En los textos, el hashtag propio del medio va como QUINTO hashtag
  (regla de José: 5 hashtags, el quinto es el del propio medio) y el
  nombre del medio aparece en la descripción.

«Sin marca» no pone nada.
"""
import os
import sys

# nombre visible -> (archivo de logo en marcas/, hashtag propio,
#                     usuario @ de red social, color de acento #RRGGBB,
#                     web del medio)
MEDIOS = {
    "@MediosACN": ("mediosacn.png", "#MediosACN",
                   "@mediosacn", "#E63946", "mediosacn.com"),
    "Diario Libertad": ("diariolibertad.png", "#DiarioLibertad",
                        "@diariolibertad", "#2F6FED",
                        "diariolibertad.net"),
    "Noticias SIM": ("noticiassim.png", "#NoticiasSIM",
                     "@noticiassim", "#FF9500", "noticiassim.com"),
    "TeleMacro": ("telemacro.png", "#TeleMacro",
                  "@telemacro", "#BF5AF2", "telemacro.net"),
    "Cristianos Unidos": ("cristianosunidos.png", "#CristianosUnidos",
                          "@cristianosunidos", "#FFD60A",
                          "cristianosunidos.net"),
    "Comunitarios al Día": ("comunitariosaldia.png", "#ComunitariosAlDia",
                            "@comunitariosaldia", "#30D158",
                            "comunitariosaldia.com"),
    "Diario La Vox": ("diariolavox.png", "#DiarioLaVox",
                      "@diariolavox", "#64D2FF", "diariolavox.com"),
    "Fe y Política": ("feypolitica.png", "#FeYPolitica",
                      "@feypolitica", "#5E5CE6", "feypolitica.com"),
    "Líder Municipal": ("lidermunicipal.png", "#LiderMunicipal",
                        "@lidermunicipal", "#00C7BE",
                        "lidermunicipal.com"),
    "Lo Último de Hoy": ("loultimodehoy.png", "#LoUltimoDeHoy",
                         "@loultimodehoy", "#FF6482",
                         "loultimodehoy.com"),
    "Sociedad Comunitaria": ("sociedadcomunitaria.png",
                             "#SociedadComunitaria",
                             "@sociedadcomunitaria", "#32ADE6",
                             "sociedadcomunitaria.com"),
    "Ranking Político": ("rankingpolitico.png", "#RankingPolitico",
                         "@rankingpolitico", "#FF6B00",
                         "rankingpolitico.net"),
    "Villaman con el Pueblo": ("villamanconelpueblo.png",
                               "#VillamanConElPueblo",
                               "@villamanconelpueblo", "#AC8E68",
                               "villamanconelpueblo.com"),
    "El Papá de las Redes": ("elpapadelaredes.png", "#ElPapaDeLasRedes",
                             "@elpapadelaredes", "#FF375F",
                             "elpapadelaredes.com"),
    "Sin marca": (None, None, None, None, None),
}

SIN_MARCA = "Sin marca"


def nombres_medios():
    return list(MEDIOS.keys())


def hashtag_medio(medio):
    datos = MEDIOS.get(medio or "")
    return datos[1] if datos else None


def usuario_medio(medio):
    """
    Usuario de red social del medio, con @ (ej.: «@feypolitica»).
    Es la «marca» de texto cuando el medio no tiene logo (v2.7).
    """
    datos = MEDIOS.get(medio or "")
    return datos[2] if datos else None


def color_medio(medio):
    """
    Color de acento del medio en formato web «#RRGGBB» (v2.7):
    lo usan los subtítulos de sus reels. None si el medio no
    tiene color definido (los subtítulos salen en blanco).
    """
    datos = MEDIOS.get(medio or "")
    return datos[3] if datos else None


def web_medio(medio):
    """
    Dirección web del medio (ej.: «mediosacn.com»): en los
    medios CON logo va en texto pequeño FIJO en la posición
    propia del medio (v2.11; el logo también va fijo). None
    si el medio no tiene web conocida (no se muestra texto).
    """
    datos = MEDIOS.get(medio or "")
    return datos[4] if datos else None


# Posiciones de borde entre las que se REPARTE el dominio
# (v2.11): en este orden, una por medio con web, según su
# orden en MEDIOS. Las coordenadas concretas (que nunca
# caen sobre el logo ni sobre los subtítulos) viven en
# clips.py (_xy_dominio).
POSICIONES_DOMINIO = ("arriba-izquierda", "arriba-derecha",
                      "medio-izquierda", "medio-derecha",
                      "abajo-izquierda", "abajo-derecha")


def posicion_dominio(medio):
    """
    Posición FIJA del dominio del medio (v2.11 — pedido de
    José: fuera el dominio que cambiaba de lugar cada 3 s;
    ahora cada medio tiene SU lugar, distinto del de los
    demás). El reparto es determinista y estable: los
    medios CON web, en el orden en que están en MEDIOS,
    reciben por turno las 6 posiciones de POSICIONES_DOMINIO
    (los primeros 6 medios tienen todos posiciones
    distintas; del séptimo en adelante la rotación se
    repite). None si el medio no tiene web (no muestra
    dominio).
    """
    con_web = [nombre for nombre, datos in MEDIOS.items()
               if datos[4]]
    if medio not in con_web:
        return None
    return POSICIONES_DOMINIO[con_web.index(medio)
                              % len(POSICIONES_DOMINIO)]


def carpeta_marcas():
    """
    Carpeta «marcas»: junto a la raíz del paquete portátil (padre de
    app/), junto a este archivo si no hay estructura app/, o la de la
    variable de entorno REELS_MARCAS si está definida.
    """
    candidatos = []
    if os.environ.get("REELS_MARCAS"):
        candidatos.append(os.environ["REELS_MARCAS"])
    if getattr(sys, "frozen", False):
        # .exe: los logos viajan dentro del paquete (solo lectura).
        candidatos.append(os.path.join(os.path.abspath(sys._MEIPASS),
                                       "marcas"))
    aqui = os.path.dirname(os.path.abspath(__file__))
    candidatos.append(os.path.join(os.path.dirname(aqui), "marcas"))
    candidatos.append(os.path.join(aqui, "marcas"))
    for c in candidatos:
        if os.path.isdir(c):
            return c
    return candidatos[0]


def buscar_logo(medio):
    """Ruta del logo PNG del medio en la carpeta marcas, o None."""
    datos = MEDIOS.get(medio or "")
    if not datos or not datos[0]:
        return None
    ruta = os.path.join(carpeta_marcas(), datos[0])
    return ruta if os.path.isfile(ruta) else None

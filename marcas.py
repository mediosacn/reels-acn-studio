# -*- coding: utf-8 -*-
"""
marcas.py — Marca por medio para los reels (pedido de José, 2026-12-04).

Cada proyecto elige un medio y sus reels salen con la marca puesta:
- Si en la carpeta «marcas» (junto a la app) hay un logo PNG del medio
  (ej.: marcas/mediosacn.png), se usa ese logo en la esquina superior
  derecha del reel, a ~18 % del ancho y semitransparente.
- Si NO hay logo, se genera una imagen con el NOMBRE del medio en
  texto limpio y se pone en la misma esquina.
- En los textos, el hashtag propio del medio va como QUINTO hashtag
  (regla de José: 5 hashtags, el quinto es el del propio medio) y el
  nombre del medio aparece en la descripción.

«Sin marca» no pone nada.
"""
import os
import sys

# nombre visible -> (archivo de logo en marcas/, hashtag propio)
MEDIOS = {
    "@MediosACN": ("mediosacn.png", "#MediosACN"),
    "Diario Libertad": ("diariolibertad.png", "#DiarioLibertad"),
    "Noticias SIM": ("noticiassim.png", "#NoticiasSIM"),
    "TeleMacro": ("telemacro.png", "#TeleMacro"),
    "Cristianos Unidos": ("cristianosunidos.png", "#CristianosUnidos"),
    "Comunitarios al Día": ("comunitariosaldia.png", "#ComunitariosAlDia"),
    "Diario La Vox": ("diariolavox.png", "#DiarioLaVox"),
    "Fe y Política": ("feypolitica.png", "#FeYPolitica"),
    "Líder Municipal": ("lidermunicipal.png", "#LiderMunicipal"),
    "Lo Último de Hoy": ("loultimodehoy.png", "#LoUltimoDeHoy"),
    "Sociedad Comunitaria": ("sociedadcomunitaria.png",
                             "#SociedadComunitaria"),
    "Ranking Político": ("rankingpolitico.png", "#RankingPolitico"),
    "Villaman con el Pueblo": ("villamanconelpueblo.png",
                               "#VillamanConElPueblo"),
    "El Papá de las Redes": ("elpapadelaredes.png", "#ElPapaDeLasRedes"),
    "Sin marca": (None, None),
}

SIN_MARCA = "Sin marca"


def nombres_medios():
    return list(MEDIOS.keys())


def hashtag_medio(medio):
    datos = MEDIOS.get(medio or "")
    return datos[1] if datos else None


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

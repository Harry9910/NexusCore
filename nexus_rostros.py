# -*- coding: utf-8 -*-
"""
nexus_rostros.py — La cara de cada agente (sin Streamlit): un retrato animado en SVG, único para cada uno, con su nombre.

    persona(clave)                      -> Persona (nombre, rol, rasgos): el «quién es» del agente
    rostro_svg(clave, estado)           -> el SVG (texto) del retrato en ese estado
    rostro_img(clave, estado, px)       -> <img> con el SVG incrustado (listo para st.markdown(..., unsafe_allow_html=True))
    estado_de_veredicto(veredicto)      -> «ok» | «revisar» | «mal»

Estados: reposo (parpadea y flota suave) · leyendo (los ojos recorren la página y pasa un barrido de luz) · ok (sonríe, destellos) ·
revisar (duda, una gota de sudor) · mal (serio, tiembla, «!») · apagado (ojos cerrados, «zzz», en gris) · pendiente (silueta gris: aún no se construye).

Todo es dibujo vectorial propio de NexusCore (personajes originales). Las animaciones son CSS dentro del propio SVG, sin scripts ni archivos externos,
y se detienen si la persona tiene activada la opción «reducir movimiento» de su sistema.
"""
from __future__ import annotations

VERSION = "1.0"

import base64
import functools
import hashlib
import html
from dataclasses import dataclass
from typing import Dict, Tuple

ESTADOS = ("reposo", "leyendo", "ok", "revisar", "mal", "apagado", "pendiente")

# ---- paletas por grupo: (fondo claro, fondo medio, ropa, ropa oscura, acento) ----------------------------------------------------------------------------
PALETAS: Dict[str, Tuple[str, str, str, str, str]] = {
    "gerencia": ("#dbeafe", "#93c5fd", "#1e3a8a", "#172554", "#f59e0b"),
    "riesgo": ("#ffedd5", "#fdba74", "#9a3412", "#7c2d12", "#dc2626"),
    "documento": ("#ccfbf1", "#5eead4", "#0f766e", "#134e4a", "#0ea5e9"),
    "dossier": ("#fef3c7", "#fcd34d", "#92400e", "#78350f", "#2563eb"),
    "calidad": ("#ede9fe", "#c4b5fd", "#6d28d9", "#4c1d95", "#16a34a"),
}
PALETA_NEUTRA = ("#f1f5f9", "#cbd5e1", "#64748b", "#475569", "#94a3b8")

PIELES = ("#fbd5b5", "#f1c27d", "#e0ac69", "#c68642", "#8d5524", "#f9e0cf")
PELOS = ("#2b1d14", "#4a2f1b", "#7a4a2a", "#b5651d", "#1c1c1c", "#9ca3af", "#d4a55a")
PEINADOS = ("corto", "largo", "mono", "bob", "rizado", "calvo", "flequillo", "ondas")
ACCESORIOS = ("gafas_redondas", "gafas_cuadradas", "audifonos", "corbata", "casco")
NOMBRES_PENDIENTES = ("Dani", "Lola", "Nico", "Sofi", "Tomás", "Ana", "Leo", "Mía", "Hugo", "Eva", "Iker", "Zoe", "Bruno", "Lía", "Marco", "Inés", "Saúl", "Olga",
                      "Raúl", "Emma", "Pablo", "Noa", "Gael", "Irene")


@dataclass(frozen=True)
class Persona:
    clave: str
    nombre: str
    peinado: str
    pelo: str
    piel: str
    accesorios: Tuple[str, ...]
    grupo: str = "documento"
    fase: float = 0.0               # desfase de las animaciones (para que no parpadeen todos a la vez)


# Los agentes ya construidos tienen su personaje a mano; los demás se generan siempre igual a partir de su clave.
PERSONAJES: Dict[str, Tuple[str, str, str, str, Tuple[str, ...], str]] = {
    #  clave        nombre     peinado     pelo       piel       accesorios                          grupo
    "mesa":        ("Mateo",   "corto",     "#4a2f1b", "#e0ac69", ("corbata", "audifonos"),            "gerencia"),
    "riesgo":      ("Rita",    "largo",     "#1c1c1c", "#f1c27d", ("gafas_cuadradas",),                "riesgo"),
    "cvl":         ("Vera",    "mono",      "#7a4a2a", "#fbd5b5", ("gafas_redondas",),                 "documento"),
    "erl":         ("Cami",    "bob",       "#2b1d14", "#c68642", (),                                  "documento"),
    "ccaa":        ("Alma",    "corto",     "#4a2f1b", "#f1c27d", ("casco",),                          "documento"),
    "aut_fabricante":     ("Aída",    "ondas",     "#2b1d14", "#f1c27d", ("gafas_redondas",),          "documento"),
    "descripcion":        ("Dora",    "largo",     "#b5651d", "#fbd5b5", (),                           "documento"),
    "estudios_tecnicos":  ("Estela",  "rizado",    "#4a2f1b", "#8d5524", ("gafas_cuadradas",),         "documento"),
    "decl_conformidad":   ("Conrado", "corto",     "#7a4a2a", "#e0ac69", ("corbata",),                 "documento"),
    "met_esterilizacion": ("Sara",    "bob",       "#d4a55a", "#f9e0cf", ("gafas_redondas",),          "documento"),
    "met_desecho":        ("Darío",   "calvo",     "#9ca3af", "#c68642", (),                           "documento"),
    "vida_util":          ("Viviana", "mono",      "#2b1d14", "#fbd5b5", (),                           "documento"),
    "etiquetas":          ("Eli",     "flequillo", "#1c1c1c", "#c68642", ("audifonos",),               "documento"),
    "info_cientifica":    ("Ismael",  "corto",     "#1c1c1c", "#f1c27d", ("gafas_redondas", "corbata"), "documento"),
    "analisis_riesgos":   ("Ariel",   "ondas",     "#4a2f1b", "#e0ac69", ("casco",),                   "documento"),
    "lista_normas":       ("Norma",   "largo",     "#7a4a2a", "#f1c27d", ("gafas_cuadradas",),         "documento"),
    "hist_comercial":     ("Hernán",  "rizado",    "#b5651d", "#8d5524", (),                           "documento"),
    "armador":         ("Armando", "corto",     "#7a4a2a", "#e0ac69", ("casco",),                          "dossier"),
    "traducciones":    ("Tere",    "bob",       "#4a2f1b", "#f9e0cf", ("gafas_redondas", "audifonos"),     "dossier"),
    "auditor_someter": ("Octavio", "calvo",     "#9ca3af", "#c68642", ("gafas_cuadradas", "corbata"),      "dossier"),
    "formato":     ("Fabio",   "corto",     "#1c1c1c", "#fbd5b5", ("gafas_cuadradas",),                "calidad"),
    "coherencia":  ("Cora",    "rizado",    "#2b1d14", "#8d5524", (),                                  "calidad"),
    "vocabulario": ("Vicky",   "flequillo", "#b5651d", "#f9e0cf", ("gafas_redondas",),                 "calidad"),
    "fuentes":     ("Fer",     "ondas",     "#7a4a2a", "#e0ac69", (),                                  "calidad"),
    "gmdn":        ("Gema",    "mono",      "#1c1c1c", "#c68642", ("gafas_cuadradas",),                "calidad"),
    "completitud": ("Clara",   "largo",     "#d4a55a", "#f9e0cf", (),                                  "calidad"),
    "auditor":     ("Aurelio", "calvo",     "#9ca3af", "#fbd5b5", ("corbata", "gafas_cuadradas"),      "calidad"),
}


def _n(clave: str, mod: int, sal: str = "") -> int:
    return int(hashlib.sha256((sal + clave).encode("utf-8")).hexdigest()[:8], 16) % mod


def persona(clave: str, grupo: str = "documento", indice: int = 0) -> Persona:
    """Quién es el agente. Los construidos tienen su personaje; los demás salen de su clave (siempre el mismo)."""
    fase = (_n(clave, 1000, "f") / 1000.0) * 5.0
    if clave in PERSONAJES:
        nombre, peinado, pelo, piel, acc, g = PERSONAJES[clave]
        return Persona(clave, nombre, peinado, pelo, piel, tuple(acc), g, fase)
    acc = (ACCESORIOS[_n(clave, len(ACCESORIOS) + 2, "a")],) if _n(clave, len(ACCESORIOS) + 2, "a") < len(ACCESORIOS) else ()
    if "casco" in acc:
        acc = ()
    return Persona(clave, NOMBRES_PENDIENTES[(indice if indice else _n(clave, len(NOMBRES_PENDIENTES), "n")) % len(NOMBRES_PENDIENTES)],
                   PEINADOS[_n(clave, len(PEINADOS), "p")], PELOS[_n(clave, len(PELOS), "c")], PIELES[_n(clave, len(PIELES), "s")], acc, grupo, fase)


def estado_de_veredicto(veredicto: str) -> str:
    return {"SIRVE": "ok", "NO SIRVE": "mal", "REVISAR": "revisar"}.get(str(veredicto or "").upper(), "reposo")


# =============================================================================================
#  Dibujo
# =============================================================================================
def _oscuro(hex_: str, f: float = 0.82) -> str:
    h = hex_.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#{:02x}{:02x}{:02x}".format(int(r * f), int(g * f), int(b * f))


def _pelo_atras(p: Persona) -> str:
    c = p.pelo
    if p.peinado == "largo":
        return f'<path d="M31 52 C26 88 34 104 46 108 L74 108 C86 104 94 88 89 52 Z" fill="{c}"/>'
    if p.peinado == "bob":
        return f'<path d="M32 48 C28 76 34 86 46 88 L74 88 C86 86 92 76 88 48 Z" fill="{c}"/>'
    if p.peinado == "mono":
        return f'<circle cx="60" cy="19" r="10" fill="{c}"/><circle cx="60" cy="19" r="10" fill="none" stroke="{_oscuro(c)}" stroke-width="1.2"/>'
    if p.peinado == "ondas":
        return f'<path d="M32 50 C27 66 36 72 31 86 C42 84 44 76 44 70 L76 70 C76 76 78 84 89 86 C84 72 93 66 88 50 Z" fill="{c}"/>'
    return ""


def _pelo_frente(p: Persona) -> str:
    c, o = p.pelo, _oscuro(p.pelo)
    base = "M35 50 C34 30 47 21 60 21 C74 21 86 30 85 50 C80 41 72 37 60 37 C48 37 40 41 35 50 Z"
    if p.peinado == "calvo":
        return f'<path d="M36 40 C40 30 50 26 60 26" fill="none" stroke="#ffffff" stroke-opacity=".35" stroke-width="2.4" stroke-linecap="round"/>' \
               f'<path d="M35 52 C33 46 34 42 36 40 M85 52 C87 46 86 42 84 40" fill="none" stroke="{c}" stroke-width="3" stroke-linecap="round"/>'
    if p.peinado == "flequillo":
        return (f'<path d="M34 52 C32 28 46 20 60 20 C75 20 88 28 86 52 L86 40 C76 34 68 43 60 43 C52 43 44 34 34 40 Z" fill="{c}"/>'
                f'<path d="M44 38 C47 34 50 33 52 33 M58 36 C62 32 66 32 68 33" fill="none" stroke="{o}" stroke-width="1.2" stroke-linecap="round"/>')
    if p.peinado == "rizado":
        circulos = "".join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{c}"/>' for x, y, r in
                           ((38, 38, 9), (46, 29, 10), (58, 25, 10.5), (70, 29, 10), (81, 38, 9), (35, 50, 7), (85, 50, 7)))
        return circulos + f'<path d="M40 44 C48 38 72 38 80 44 C74 41 46 41 40 44 Z" fill="{c}"/>'
    if p.peinado == "ondas":
        return f'<path d="{base}" fill="{c}"/><path d="M40 38 C46 32 54 31 60 33 C66 31 74 32 80 38" fill="none" stroke="{o}" stroke-width="1.3" stroke-linecap="round"/>'
    if p.peinado == "bob":
        return f'<path d="M33 54 C31 28 46 20 60 20 C75 20 89 28 87 54 C84 42 78 36 70 35 C62 40 46 40 38 35 C37 40 34 46 33 54 Z" fill="{c}"/>'
    if p.peinado == "largo":
        return (f'<path d="M33 56 C30 28 46 20 60 20 C75 20 90 28 87 56 C85 44 80 38 72 36 C64 41 50 40 44 34 C38 38 35 46 33 56 Z" fill="{c}"/>'
                f'<path d="M60 22 C58 28 54 33 48 36" fill="none" stroke="{o}" stroke-width="1.2" stroke-linecap="round"/>')
    if p.peinado == "mono":
        return f'<path d="{base}" fill="{c}"/><path d="M60 22 C56 28 50 33 44 36" fill="none" stroke="{o}" stroke-width="1.2" stroke-linecap="round"/>'
    return f'<path d="{base}" fill="{c}"/><path d="M46 36 C52 31 60 30 66 31" fill="none" stroke="{o}" stroke-width="1.2" stroke-linecap="round"/>'   # corto


def _ojos(estado: str, p: Persona) -> str:
    cx = (49, 71)
    if estado == "apagado":
        return "".join(f'<path d="M{x - 5} 55 C{x - 2} 58 {x + 2} 58 {x + 5} 55" fill="none" stroke="#1f2937" stroke-width="1.8" stroke-linecap="round"/>' for x in cx)
    if estado == "ok":
        return "".join(f'<path d="M{x - 5} 56 C{x - 2.5} 50 {x + 2.5} 50 {x + 5} 56" fill="none" stroke="#1f2937" stroke-width="2.2" stroke-linecap="round"/>' for x in cx)
    cls_g = "ojos mira" if estado == "leyendo" else "ojos"
    ojos = []
    for x in cx:
        g = (f'<g class="{cls_g}"><ellipse cx="{x}" cy="54" rx="5.3" ry="5.7" fill="#ffffff" stroke="#cbd5e1" stroke-width=".6"/>'
             f'<g class="pupila"><circle cx="{x}" cy="54.4" r="2.9" fill="#1f2937"/><circle cx="{x + 1}" cy="53.2" r=".95" fill="#ffffff"/></g></g>')
        ojos.append(f'<g transform="translate(0 12.1) scale(1 .78)">{g}</g>' if estado == "mal" else g)       # «mal»: ojos entrecerrados
    return "".join(ojos)


def _cejas(estado: str, c: str) -> str:
    f = _oscuro(c, 0.9)
    if estado == "revisar":
        return (f'<path d="M43 44 C46 42 50 42 54 44" fill="none" stroke="{f}" stroke-width="2.2" stroke-linecap="round"/>'
                f'<path d="M66 41 C70 39 74 40 77 43" fill="none" stroke="{f}" stroke-width="2.2" stroke-linecap="round"/>')
    if estado == "mal":
        return (f'<path d="M43 41 L55 45" fill="none" stroke="{f}" stroke-width="2.6" stroke-linecap="round"/>'
                f'<path d="M77 41 L65 45" fill="none" stroke="{f}" stroke-width="2.6" stroke-linecap="round"/>')
    if estado in ("ok", "leyendo"):
        return (f'<path d="M43 44 C46 41 51 41 54 43" fill="none" stroke="{f}" stroke-width="2.2" stroke-linecap="round"/>'
                f'<path d="M66 43 C69 41 74 41 77 44" fill="none" stroke="{f}" stroke-width="2.2" stroke-linecap="round"/>')
    return (f'<path d="M43 45 C46 43 51 43 54 44.5" fill="none" stroke="{f}" stroke-width="2.2" stroke-linecap="round"/>'
            f'<path d="M66 44.5 C69 43 74 43 77 45" fill="none" stroke="{f}" stroke-width="2.2" stroke-linecap="round"/>')


def _boca(estado: str) -> str:
    if estado == "ok":
        return '<path d="M50 67 C53 76 67 76 70 67 Z" fill="#7f1d1d"/><path d="M52.5 70 C56 73 64 73 67.5 70" fill="none" stroke="#ffffff" stroke-width="1.6" stroke-linecap="round"/>'
    if estado == "revisar":
        return '<path d="M52 71 C55 68 58 73 61 70 C63 68 66 70 68 71" fill="none" stroke="#7f1d1d" stroke-width="2" stroke-linecap="round"/>'
    if estado == "mal":
        return '<path d="M52 72 C56 68 64 68 68 72" fill="none" stroke="#7f1d1d" stroke-width="2.2" stroke-linecap="round"/>'
    if estado == "leyendo":
        return '<ellipse cx="60" cy="70" rx="3" ry="2.2" fill="#7f1d1d"/>'
    if estado in ("apagado", "pendiente"):
        return '<path d="M54 70 L66 70" fill="none" stroke="#7f1d1d" stroke-width="2" stroke-linecap="round"/>'
    return '<path d="M52 68 C56 73 64 73 68 68" fill="none" stroke="#7f1d1d" stroke-width="2.2" stroke-linecap="round"/>'


def _accesorios(p: Persona, pal: Tuple[str, ...], estado: str) -> Tuple[str, str, str]:
    """(encima del cuerpo, encima de la cara, encima del pelo)."""
    cuerpo, cara, cabeza = "", "", ""
    ropa_osc, acento = pal[3], pal[4]
    if "corbata" in p.accesorios:
        cuerpo += (f'<path d="M52 88 L60 96 L68 88 L66 86 L60 90 L54 86 Z" fill="#ffffff"/>'
                   f'<path d="M58 94 L62 94 L64 100 L66 114 L60 120 L54 114 L56 100 Z" fill="{acento}"/><path d="M58 94 L62 94 L61 97 L59 97 Z" fill="{_oscuro(acento)}"/>')
    else:
        cuerpo += '<path d="M50 87 L60 99 L70 87 L66 85 L60 91 L54 85 Z" fill="#ffffff" fill-opacity=".92"/>'
    cuerpo += f'<path d="M14 122 C14 100 28 90 44 87" fill="none" stroke="{ropa_osc}" stroke-width="1.4" stroke-opacity=".5"/>'
    if "gafas_redondas" in p.accesorios:
        cara += ('<g fill="none" stroke="#111827" stroke-width="1.7"><circle cx="49" cy="54" r="8.6"/><circle cx="71" cy="54" r="8.6"/>'
                 '<path d="M57.6 53 C59 51.8 61 51.8 62.4 53"/><path d="M40.4 53 L35 51 M79.6 53 L85 51" stroke-linecap="round"/></g>'
                 '<path d="M43 49 C45 47 48 46.5 50 47" fill="none" stroke="#ffffff" stroke-opacity=".7" stroke-width="1.2" stroke-linecap="round"/>')
    if "gafas_cuadradas" in p.accesorios:
        cara += ('<g fill="none" stroke="#111827" stroke-width="1.8"><rect x="39.5" y="47" width="19" height="14" rx="3.5"/><rect x="61.5" y="47" width="19" height="14" rx="3.5"/>'
                 '<path d="M58.5 52 L61.5 52"/><path d="M39.5 51 L35 49.5 M80.5 51 L85 49.5" stroke-linecap="round"/></g>'
                 '<path d="M42 50.5 L47 50.5" fill="none" stroke="#ffffff" stroke-opacity=".7" stroke-width="1.2" stroke-linecap="round"/>')
    if "audifonos" in p.accesorios:
        cabeza += (f'<path d="M33 54 C32 24 88 24 87 54" fill="none" stroke="#111827" stroke-width="4" stroke-linecap="round"/>'
                   f'<rect x="28" y="49" width="9" height="16" rx="4" fill="#111827"/><rect x="83" y="49" width="9" height="16" rx="4" fill="#111827"/>'
                   f'<path d="M32 65 C32 77 44 79 52 76" fill="none" stroke="#111827" stroke-width="2.2" stroke-linecap="round"/><circle cx="53" cy="76" r="2.6" fill="{acento}"/>')
    if "casco" in p.accesorios:
        cabeza += ('<path d="M31 45 C31 22 89 22 89 45 Z" fill="#facc15" stroke="#ca8a04" stroke-width="1.4"/>'
                   '<path d="M56 24 L64 24 L64 44 L56 44 Z" fill="#fde047" stroke="#ca8a04" stroke-width="1"/>'
                   '<rect x="27" y="43" width="66" height="6" rx="3" fill="#eab308" stroke="#ca8a04" stroke-width="1.2"/>'
                   '<path d="M38 32 C44 27 50 26 53 26" fill="none" stroke="#ffffff" stroke-opacity=".6" stroke-width="2" stroke-linecap="round"/>')
    return cuerpo, cara, cabeza


def _efectos(estado: str, pal: Tuple[str, ...]) -> Tuple[str, str]:
    """(lo que va dentro del círculo, la insignia que sobresale del borde)."""
    acento = pal[4]
    if estado == "leyendo":
        return ('<g clip-path="url(#cara)"><rect class="barrido" x="20" y="0" width="80" height="9" fill="url(#luz)"/></g>'
                f'<g fill="{acento}"><circle class="pt p1" cx="92" cy="22" r="3"/><circle class="pt p2" cx="101" cy="22" r="3"/><circle class="pt p3" cx="110" cy="22" r="3"/></g>'), ""
    if estado == "ok":
        def estrella(x, y, s, c):
            return (f'<g transform="translate({x} {y}) scale({s})"><path class="{c}" d="M0 -8 L2.2 -2.2 L8 0 L2.2 2.2 L0 8 L-2.2 2.2 L-8 0 L-2.2 -2.2 Z" fill="#fbbf24"/></g>')
        return (estrella(98, 24, 1.0, "brillo b1") + estrella(20, 34, 0.7, "brillo b2") + estrella(103, 52, 0.55, "brillo b3") +
                '<ellipse cx="41" cy="64" rx="5" ry="3" fill="#fb7185" fill-opacity=".35"/><ellipse cx="79" cy="64" rx="5" ry="3" fill="#fb7185" fill-opacity=".35"/>',
                '<g><circle cx="98" cy="98" r="12" fill="#16a34a" stroke="#ffffff" stroke-width="2.5"/>'
                '<path d="M92 98 L96.5 102.5 L104 94" fill="none" stroke="#ffffff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></g>')
    if estado == "revisar":
        return ('<path class="gota" d="M86 38 C86 38 81 45 81 48.5 C81 51.5 83.2 53.5 86 53.5 C88.8 53.5 91 51.5 91 48.5 C91 45 86 38 86 38 Z" fill="#38bdf8" stroke="#0284c7" stroke-width="1"/>',
                '<g><circle cx="98" cy="98" r="12" fill="#f59e0b" stroke="#ffffff" stroke-width="2.5"/>'
                '<text x="98" y="104" text-anchor="middle" font-family="Arial,Helvetica,sans-serif" font-size="17" font-weight="800" fill="#ffffff">?</text></g>')
    if estado == "mal":
        return ("",
                '<g><circle cx="98" cy="98" r="12" fill="#dc2626" stroke="#ffffff" stroke-width="2.5"/>'
                '<text x="98" y="104.5" text-anchor="middle" font-family="Arial,Helvetica,sans-serif" font-size="17" font-weight="800" fill="#ffffff">!</text></g>')
    if estado == "apagado":
        return ('<g font-family="Arial,Helvetica,sans-serif" font-weight="800" fill="#64748b"><text class="z z1" x="86" y="34" font-size="13">z</text>'
                '<text class="z z2" x="94" y="26" font-size="10">z</text><text class="z z3" x="101" y="19" font-size="8">z</text></g>'), ""
    if estado == "pendiente":
        return ("",
                '<g><circle cx="98" cy="98" r="12" fill="#94a3b8" stroke="#ffffff" stroke-width="2.5"/>'
                '<text x="98" y="104" text-anchor="middle" font-family="Arial,Helvetica,sans-serif" font-size="16" font-weight="800" fill="#ffffff">?</text></g>')
    return "", ""


def _css(estado: str, p: Persona) -> str:
    d = f"{p.fase:.2f}s"
    flota = "none" if estado in ("mal", "pendiente") else "flota 4.2s ease-in-out infinite"
    tiembla = "tiembla .55s ease-in-out infinite" if estado == "mal" else "none"
    return ("<style>"
            "@keyframes flota{0%,100%{transform:translateY(0)}50%{transform:translateY(-2.2px)}}"
            "@keyframes parpadeo{0%,91%,100%{transform:scaleY(1)}95%{transform:scaleY(.07)}}"
            "@keyframes mira{0%,100%{transform:translateX(-2.3px)}50%{transform:translateX(2.3px)}}"
            "@keyframes barrido{0%{transform:translateY(8px)}100%{transform:translateY(104px)}}"
            "@keyframes pt{0%,100%{opacity:.18}40%{opacity:1}}"
            "@keyframes brillo{0%,100%{transform:scale(.35) rotate(0deg);opacity:.2}50%{transform:scale(1.05) rotate(25deg);opacity:1}}"
            "@keyframes tiembla{0%,100%{transform:translateX(0)}20%{transform:translateX(-1.8px)}40%{transform:translateX(1.8px)}60%{transform:translateX(-1.2px)}80%{transform:translateX(1.2px)}}"
            "@keyframes gota{0%,100%{transform:translateY(0);opacity:.9}60%{transform:translateY(6px);opacity:.45}}"
            "@keyframes zz{0%{transform:translate(0,0);opacity:0}25%{opacity:1}100%{transform:translate(6px,-11px);opacity:0}}"
            f".p{{animation:{flota};animation-delay:-{d};transform-box:fill-box;transform-origin:50% 100%}}"
            f".t{{animation:{tiembla}}}"
            f".ojos{{transform-box:fill-box;transform-origin:center;animation:parpadeo 5.2s infinite;animation-delay:-{d}}}"
            ".mira .pupila{animation:mira 1.5s ease-in-out infinite}"
            ".barrido{animation:barrido 1.9s linear infinite}"
            ".pt{animation:pt 1.2s ease-in-out infinite}.p2{animation-delay:.2s}.p3{animation-delay:.4s}"
            ".brillo{transform-box:fill-box;transform-origin:center;animation:brillo 1.9s ease-in-out infinite}"
            ".b2{animation-delay:.5s}.b3{animation-delay:1s}"
            ".gota{animation:gota 1.8s ease-in-out infinite}"
            ".z{animation:zz 2.6s ease-in infinite}.z2{animation-delay:.8s}.z3{animation-delay:1.6s}"
            "@media (prefers-reduced-motion:reduce){*{animation:none!important}}"
            "</style>")


@functools.lru_cache(maxsize=512)
def _svg(clave: str, grupo: str, indice: int, estado: str) -> str:
    estado = estado if estado in ESTADOS else "reposo"
    p = persona(clave, grupo, indice)
    pal = PALETA_NEUTRA if estado == "pendiente" else PALETAS.get(p.grupo, PALETAS["documento"])
    fondo_c, fondo_m, ropa, ropa_osc, _ac = pal
    piel = "#cbd5e1" if estado == "pendiente" else p.piel
    piel_s = _oscuro(piel, 0.86)
    gris = "grayscale(1) opacity(.82)" if estado in ("apagado", "pendiente") else "none"
    cuerpo_acc, cara_acc, cabeza_acc = _accesorios(p, pal, estado)
    pelo_frente = "" if "casco" in p.accesorios else _pelo_frente(p)
    pelo_atras = _pelo_atras(p)
    nariz = f'<path d="M60 56 C58 61 58 64 61 65" fill="none" stroke="{piel_s}" stroke-width="1.6" stroke-linecap="round"/>'
    cabeza = (f'<ellipse cx="36" cy="57" rx="4" ry="6.2" fill="{piel}"/><ellipse cx="84" cy="57" rx="4" ry="6.2" fill="{piel}"/>'
              f'<ellipse cx="36" cy="58" rx="1.8" ry="3.2" fill="{piel_s}" fill-opacity=".7"/><ellipse cx="84" cy="58" rx="1.8" ry="3.2" fill="{piel_s}" fill-opacity=".7"/>'
              f'<ellipse cx="60" cy="54" rx="24" ry="27" fill="url(#piel)"/>')
    cara_detalle = _cejas(estado, p.pelo) + _ojos(estado, p) + nariz + _boca(estado)
    dentro, fuera = _efectos(estado, pal)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120" role="img" aria-label="{html.escape(p.nombre)}">'
            f'<defs>{_css(estado, p)}'
            f'<clipPath id="r"><circle cx="60" cy="60" r="58"/></clipPath><clipPath id="cara"><ellipse cx="60" cy="54" rx="24" ry="27"/></clipPath>'
            f'<radialGradient id="fondo" cx="50%" cy="38%" r="70%"><stop offset="0" stop-color="{fondo_c}"/><stop offset="1" stop-color="{fondo_m}"/></radialGradient>'
            f'<linearGradient id="piel" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{piel}"/><stop offset="1" stop-color="{piel_s}"/></linearGradient>'
            f'<linearGradient id="luz" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{pal[4]}" stop-opacity="0"/><stop offset=".5" stop-color="{pal[4]}" stop-opacity=".75"/>'
            f'<stop offset="1" stop-color="{pal[4]}" stop-opacity="0"/></linearGradient></defs>'
            f'<g filter="none" style="filter:{gris}"><circle cx="60" cy="60" r="59" fill="url(#fondo)"/>'
            f'<g clip-path="url(#r)"><g class="t"><g class="p">'
            f'{pelo_atras}'
            f'<rect x="51" y="74" width="18" height="18" rx="7" fill="{piel_s}"/>'
            f'<path d="M12 124 C12 98 32 86 60 86 C88 86 108 98 108 124 Z" fill="{ropa}"/>{cuerpo_acc}'
            f'{cabeza}{pelo_frente}{cara_detalle}{cara_acc}{cabeza_acc}'
            f'</g></g>{dentro}</g>'
            f'<circle cx="60" cy="60" r="58.4" fill="none" stroke="{ropa}" stroke-opacity=".28" stroke-width="1.6"/>{fuera}</g></svg>')


def rostro_svg(clave: str, estado: str = "reposo", grupo: str = "documento", indice: int = 0) -> str:
    """El retrato del agente en ese estado, como texto SVG."""
    return _svg(clave, grupo, indice, estado)


def rostro_img(clave: str, estado: str = "reposo", px: int = 72, grupo: str = "documento", indice: int = 0, clase: str = "ag-rostro") -> str:
    """Etiqueta <img> con el SVG incrustado (data URI): se puede meter en st.markdown(..., unsafe_allow_html=True)."""
    datos = base64.b64encode(rostro_svg(clave, estado, grupo, indice).encode("utf-8")).decode("ascii")
    nombre = html.escape(persona(clave, grupo, indice).nombre, quote=True)
    return f'<img class="{clase}" alt="{nombre}" width="{px}" height="{px}" src="data:image/svg+xml;base64,{datos}"/>'

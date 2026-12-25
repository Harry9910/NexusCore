# -*- coding: utf-8 -*-
"""
nexus_dossier.py — Armado del dossier foliado para trámites INVIMA (NexusCore).

Hace, solo con `pypdf` (que la app ya usa) y PDF "en crudo" (sin librerías nuevas):
  * ordena los documentos por anexo (numeral del formulario) y por orden dentro del anexo,
  * crea la HOJA SEPARADORA de cada anexo con el diseño de los dossier de Tree (medido en dossier reales ya presentados, en blanco y negro):
        encabezado (producto; debajo, solicitud · tipo/riesgo · importador), «ANEXO N», título, artículo/literal («Art.18/ literal b»),
        «A continuación:» con cada documento y su folio (original / «Traducción al español»),
        y al pie «Folios de este anexo: a – b» (izquierda) y «Total del dossier: N folios» (derecha),
  * estampa el FOLIO en cada página (respeta rotación y recortes de página): solo el número, en un recuadro abajo a la derecha;
    la separadora también lleva folio y entra en el rango del anexo,
  * crea los MARCADORES (nivel 1 = anexo, nivel 2 = cada documento con su traducción),
  * quita los HIPERVÍNCULOS de los documentos (la Oficina Virtual del INVIMA no los admite),
  * corta del dossier ya foliado un PDF por anexo (carpeta SOMETER, cada uno con su separadora) para que los folios coincidan con el formulario,
  * entrega el PLAN DE FOLIOS (Excel) para copiar a la columna FOLIO del formulario.

Reglas: no se inventa ningún documento; si un PDF no se puede leer se avisa y NO se omite en silencio;
los documentos de terceros conservan sus pies de página (el folio es un sello pequeño en la esquina).
Cada convención se puede cambiar con los parámetros de `armar_dossier` (posición del folio, prefijo, si la separadora cuenta como folio…).
"""
from __future__ import annotations

import hashlib
import io
import re
import threading
import unicodedata
from typing import Dict, List, Optional

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject, NullObject

# ----------------------------------------------------------------------------------------
# Medidas de texto (Helvetica estándar; no se incrustan fuentes)
# ----------------------------------------------------------------------------------------
_REG = {
    " ": 278, "!": 278, '"': 355, "#": 556, "$": 556, "%": 889, "&": 667, "'": 191, "(": 333, ")": 333, "*": 389,
    "+": 584, ",": 278, "-": 333, ".": 278, "/": 278, ":": 278, ";": 278, "<": 584, "=": 584, ">": 584, "?": 556,
    "@": 1015, "A": 667, "B": 667, "C": 722, "D": 722, "E": 667, "F": 611, "G": 778, "H": 722, "I": 278, "J": 500,
    "K": 667, "L": 556, "M": 833, "N": 722, "O": 778, "P": 667, "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722,
    "V": 667, "W": 944, "X": 667, "Y": 667, "Z": 611, "[": 278, "\\": 278, "]": 278, "^": 469, "_": 556, "`": 333,
    "a": 556, "b": 556, "c": 500, "d": 556, "e": 556, "f": 278, "g": 556, "h": 556, "i": 222, "j": 222, "k": 500,
    "l": 222, "m": 833, "n": 556, "o": 556, "p": 556, "q": 556, "r": 333, "s": 500, "t": 278, "u": 556, "v": 500,
    "w": 722, "x": 500, "y": 500, "z": 500, "{": 334, "|": 260, "}": 334, "~": 584,
}
_BOLD = dict(_REG)
_BOLD.update({
    "!": 333, '"': 474, "&": 722, "'": 238, ":": 333, ";": 333, "?": 611, "@": 975, "J": 556, "K": 722, "L": 611,
    "a": 556, "b": 611, "c": 556, "d": 611, "e": 556, "f": 333, "g": 611, "h": 611, "i": 278, "j": 278, "k": 556,
    "l": 278, "m": 889, "n": 611, "o": 611, "p": 611, "q": 611, "r": 389, "s": 556, "t": 333, "u": 611, "v": 556,
    "w": 778, "x": 556, "y": 556, "z": 500, "A": 722, "B": 722, "H": 722, "N": 722, "R": 722, "U": 722,
})
for _d in "0123456789":
    _REG[_d] = 556
    _BOLD[_d] = 556


def _ancho_char(ch: str, bold: bool) -> int:
    tabla = _BOLD if bold else _REG
    if ch in tabla:
        return tabla[ch]
    base = unicodedata.normalize("NFD", ch)[:1]
    if base in tabla:
        return tabla[base]
    return {"•": 350, "–": 556, "—": 1000, "·": 278, "°": 400, "…": 1000}.get(ch, 556)


def ancho_texto(texto: str, size: float, bold: bool = False) -> float:
    return sum(_ancho_char(c, bold) for c in str(texto)) * size / 1000.0 * 1.02  # 2 % de margen de seguridad


def ajustar_texto(texto: str, size: float, ancho_max: float, bold: bool = False) -> List[str]:
    """Parte un texto en líneas que caben en `ancho_max` (palabras muy largas se cortan)."""
    lineas, actual = [], ""
    for palabra in str(texto).split():
        while ancho_texto(palabra, size, bold) > ancho_max and len(palabra) > 1:
            corte = len(palabra) - 1
            while corte > 1 and ancho_texto(palabra[:corte], size, bold) > ancho_max:
                corte -= 1
            if actual:
                lineas.append(actual)
                actual = ""
            lineas.append(palabra[:corte])
            palabra = palabra[corte:]
        prueba = f"{actual} {palabra}".strip()
        if ancho_texto(prueba, size, bold) <= ancho_max or not actual:
            actual = prueba
        else:
            lineas.append(actual)
            actual = palabra
    if actual:
        lineas.append(actual)
    return lineas or [""]


# ----------------------------------------------------------------------------------------
# PDF en crudo
# ----------------------------------------------------------------------------------------
def _esc(texto: str) -> bytes:
    b = str(texto).encode("cp1252", errors="replace")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _pdf_raw(paginas: List[tuple]) -> bytes:
    """paginas: lista de (ancho, alto, contenido_bytes). Fuentes: F1 Helvetica, F2 Helvetica-Bold, F3 Helvetica-Oblique."""
    cuerpo: Dict[int, bytes] = {}
    n = len(paginas)
    cuerpo[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(n))
    cuerpo[2] = f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode()
    for num, nombre in ((3, "Helvetica"), (4, "Helvetica-Bold"), (5, "Helvetica-Oblique")):
        cuerpo[num] = f"<< /Type /Font /Subtype /Type1 /BaseFont /{nombre} /Encoding /WinAnsiEncoding >>".encode()
    for i, (w, h, c) in enumerate(paginas):
        pid, cid = 6 + 2 * i, 7 + 2 * i
        cuerpo[pid] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:.2f} {h:.2f}] "
                       f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> /Contents {cid} 0 R >>").encode()
        cuerpo[cid] = b"<< /Length %d >>\nstream\n" % len(c) + c + b"\nendstream"
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offs = {}
    for num in sorted(cuerpo):
        offs[num] = len(out)
        out += f"{num} 0 obj\n".encode() + cuerpo[num] + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(cuerpo) + 1}\n0000000000 65535 f \n".encode()
    for num in sorted(cuerpo):
        out += f"{offs[num]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(cuerpo) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


class _Lienzo:
    """Acumula operadores de contenido de una página (origen abajo-izquierda, unidades en puntos)."""

    def __init__(self):
        self.partes: List[bytes] = []

    def texto(self, x, y, txt, size=11, fuente="F1", color=(0, 0, 0)):
        r, g, b = color
        self.partes.append(b"BT /%s %.2f Tf %.3f %.3f %.3f rg %.2f %.2f Td (" % (fuente.encode(), size, r, g, b, x, y)
                           + _esc(txt) + b") Tj ET")

    def texto_der(self, x_der, y, txt, size=11, fuente="F1", color=(0, 0, 0)):
        self.texto(x_der - ancho_texto(txt, size, fuente == "F2"), y, txt, size, fuente, color)

    def texto_centro(self, x_c, y, txt, size=11, fuente="F1", color=(0, 0, 0)):
        self.texto(x_c - ancho_texto(txt, size, fuente == "F2") / 2, y, txt, size, fuente, color)

    def linea(self, x1, y1, x2, y2, grosor=0.8, color=(0.6, 0.6, 0.6)):
        r, g, b = color
        self.partes.append(b"%.3f %.3f %.3f RG %.2f w %.2f %.2f m %.2f %.2f l S" % (r, g, b, grosor, x1, y1, x2, y2))

    def rect(self, x, y, w, h, relleno=None, borde=None, grosor=0.6):
        s = b""
        if relleno:
            s += b"%.3f %.3f %.3f rg " % relleno
        if borde:
            s += b"%.3f %.3f %.3f RG %.2f w " % (borde + (grosor,))
        op = b"B" if (relleno and borde) else (b"f" if relleno else b"S")
        self.partes.append(s + b"%.2f %.2f %.2f %.2f re %s" % (x, y, w, h, op))

    def bytes(self) -> bytes:
        return b"\n".join(self.partes)


# ----------------------------------------------------------------------------------------
# Formato de artículo/literal
# ----------------------------------------------------------------------------------------
def formatear_articulo(texto: str) -> str:
    """'Art.29 lit. b' -> 'Art.29/ literal b' (el formato de las hojas separadoras de Tree, con «literal» en minúscula). Vacío -> vacío."""
    t = str(texto or "").strip()
    if not t:
        return ""
    m = re.match(r"(?i)^\s*art\.?\s*(\d+)\s*(?:[,/]?\s*(?:lit\.?|literal)\s*([a-zA-Z]))?\s*$", t)
    if m:
        return f"Art.{m.group(1)}" + (f"/ literal {m.group(2).lower()}" if m.group(2) else "")
    return t


def _rango(a: int, b: int) -> str:
    return f"{a}" if a == b else f"{a} – {b}"


# ----------------------------------------------------------------------------------------
# Hoja separadora
# ----------------------------------------------------------------------------------------
NEGRO = (0.05, 0.05, 0.05)
GRIS = (0.30, 0.30, 0.30)


def hoja_separadora(ancho: float, alto: float, encabezado: dict, numero: str, titulo: str, articulo: str,
                    items: List[dict], folios_anexo: str, total_folios: int) -> bytes:
    """Contenido (bytes) de UNA página separadora, en blanco y negro como las de los dossier de Tree (medidas en dossier reales ya presentados): arriba el producto y, debajo,
    «solicitud · tipo/riesgo · importador»; el «ANEXO N» grande con su título y el artículo/literal; «A continuación:» con cada documento y su folio; y al pie
    «Folios de este anexo» (a la izquierda) y «Total del dossier» (a la derecha). `items`: [{"texto": str, "folios": "a – b"}]."""
    L = _Lienzo()
    mx = 72.0
    ancho_util = ancho - 2 * mx
    # --- encabezado
    y = alto - 70
    if encabezado.get("producto"):
        for linea in ajustar_texto(str(encabezado["producto"]), 9, ancho_util, True):
            L.texto(mx, y, linea, 9, "F2", NEGRO)
            y -= 13
    resto = " · ".join(p for p in (encabezado.get("solicitud"), encabezado.get("importador")) if p)
    for linea in ajustar_texto(resto, 8.5, ancho_util):
        L.texto(mx, y, linea, 8.5, "F1", NEGRO)
        y -= 12
    y_regla = y - 6
    L.linea(mx, y_regla, ancho - mx, y_regla, 0.8, NEGRO)
    # --- bloque principal
    y = min(alto - 235, y_regla - 70)
    L.texto(mx, y, f"ANEXO {numero}", 30, "F2", NEGRO)
    y -= 39
    size_t = 19 if len(titulo) < 70 else 15
    for linea in ajustar_texto(titulo, size_t, ancho_util, True):
        L.texto(mx, y, linea, size_t, "F2", NEGRO)
        y -= size_t + 6
    if articulo:
        y -= 4
        L.texto(mx, y, articulo, 12, "F1", GRIS)
        y -= 14
    y_regla2 = min(y - 14, alto * 0.575)
    L.linea(mx, y_regla2, ancho - mx, y_regla2, 0.8, NEGRO)
    # --- lista de documentos
    y = y_regla2 - 30
    L.texto(mx, y, "A continuación:", 12, "F2", NEGRO)
    y -= 24
    piso = 78
    n_total = len(items)
    size_i = 11 if n_total <= 12 else (10 if n_total <= 18 else 9)
    interlinea = size_i + 5
    mostradas = 0
    for it in items:
        etiqueta_folios = f"Folios {it['folios']}" if "–" in it["folios"] else f"Folio {it['folios']}"
        ancho_folios = ancho_texto(etiqueta_folios, size_i, False) + 14
        lineas = ajustar_texto(it["texto"], size_i, ancho_util - 18 - ancho_folios)
        if y - interlinea * len(lineas) < piso:
            break
        L.texto(mx, y, "•", size_i, "F1", NEGRO)
        for k, ln in enumerate(lineas):
            L.texto(mx + 14, y, ln, size_i, "F1", NEGRO)
            if k == 0:
                L.texto_der(ancho - mx, y, etiqueta_folios, size_i, "F1", NEGRO)
            y -= interlinea
        mostradas += 1
    if mostradas < n_total:
        L.texto(mx + 14, y, f"(+ {n_total - mostradas} documento(s) más; ver el plan de folios)", 9, "F3", GRIS)
    # --- pie
    if folios_anexo:
        L.texto(mx, 40, f"Folios de este anexo: {folios_anexo}", 9.5, "F2", NEGRO)
    L.texto_der(ancho - mx, 40, f"Total del dossier: {total_folios} folios", 9.5, "F1", NEGRO)
    return L.bytes()


# ----------------------------------------------------------------------------------------
# Sello de folio (respeta rotación y recorte)
# ----------------------------------------------------------------------------------------
def _caja_visible(page):
    caja = page.cropbox if page.get("/CropBox") is not None else page.mediabox
    x0, y0, x1, y1 = (float(caja.left), float(caja.bottom), float(caja.right), float(caja.top))
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _contenido_sello(page, texto: str, posicion: str, size: float = 10.0, margen: float = 14.0) -> bytes:
    x0, y0, x1, y1 = _caja_visible(page)
    try:
        rot = int(page.get("/Rotate", 0) or 0) % 360
    except Exception:
        rot = 0
    if rot == 0:
        cm, Wd, Hd = (1, 0, 0, 1, x0, y0), x1 - x0, y1 - y0
    elif rot == 90:
        cm, Wd, Hd = (0, 1, -1, 0, x1, y0), y1 - y0, x1 - x0
    elif rot == 180:
        cm, Wd, Hd = (-1, 0, 0, -1, x1, y1), x1 - x0, y1 - y0
    else:  # 270
        cm, Wd, Hd = (0, -1, 1, 0, x0, y1), y1 - y0, x1 - x0
    tw = ancho_texto(texto, size, True)
    bw, bh = tw + 12, size + 7
    bx = Wd - margen - bw
    by = (Hd - margen - bh) if posicion.startswith("sup") else margen
    if posicion.endswith("izq"):
        bx = margen
    L = _Lienzo()
    L.rect(bx, by, bw, bh, relleno=(1, 1, 1), borde=(0.15, 0.15, 0.15), grosor=0.7)
    L.texto(bx + 6, by + 3.8, texto, size, "F2", (0, 0, 0))
    return b"q %.4f %.4f %.4f %.4f %.4f %.4f cm\n" % cm + L.bytes() + b"\nQ"


def _texto_folio(prefijo: str, n: int) -> str:
    """El texto del sello: el número solo (como en los dossier de Tree) o, si se pide un prefijo, «Folio 12»."""
    return f"{prefijo} {n}".strip()


def _agregar(escritor: PdfWriter, pagina):
    """Agrega la página al escritor y devuelve esa página, ya dentro de él (pypdf la devuelve; en versiones muy viejas hay que buscarla al final)."""
    r = escritor.add_page(pagina)
    return r if r is not None else escritor.pages[-1]


def _comprimir_pagina(pagina) -> None:
    """`merge_page` deja el contenido de la página sin comprimir: en un PDF escaneado o de dibujos pasa de 2 MB a 13 MB. Se vuelve a comprimir."""
    try:
        pagina.compress_content_streams()
    except Exception:                                                    # noqa: BLE001 — una versión de pypdf sin esa función solo deja el PDF más grande
        pass


def _firma_valor(v, canon: Dict[int, int], escritor, nivel: int = 0) -> bytes:
    """Una forma estable de escribir un valor de PDF para poder compararlo. Una referencia lleva el número del objeto que representa al apuntado (los repetidos ya reunidos cuentan como uno solo)."""
    if nivel > 30:
        raise ValueError("estructura demasiado anidada")
    if isinstance(v, IndirectObject):
        if v.pdf is escritor:
            return b"R%d" % canon.get(v.idnum, v.idnum)
        return b"X%d:%d" % (id(v.pdf), v.idnum)                          # una referencia a otro PDF (aún no copiada): nunca se confunde con una de este
    if isinstance(v, DictionaryObject):
        return b"<<" + b"".join(sorted(str(k).encode("utf-8", "replace") + b" " + _firma_valor(x, canon, escritor, nivel + 1) for k, x in v.items())) + b">>"
    if isinstance(v, ArrayObject):
        return b"[" + b" ".join(_firma_valor(x, canon, escritor, nivel + 1) for x in v) + b"]"
    return type(v).__name__.encode() + b":" + repr(v).encode("utf-8", "replace")


_FLUJOS_COMPARABLES = ("EncodedStreamObject", "DecodedStreamObject")


def _firma_flujo(obj, canon: Dict[int, int], escritor) -> Optional[bytes]:
    """Huella de un flujo (una imagen, una fuente incrustada, un perfil de color…): su diccionario y sus bytes tal como están guardados.
    No se descomprime nada: hacerlo es lo que fallaba con las imágenes grandes (pypdf se niega a abrir las que pasan de 75 MB ya descomprimidas). None si no es un flujo comparable."""
    if type(obj).__name__ not in _FLUJOS_COMPARABLES:
        return None
    datos = getattr(obj, "_data", None)
    if not isinstance(datos, (bytes, bytearray)):
        return None
    h = hashlib.sha1()
    for k, v in sorted(obj.items(), key=lambda kv: str(kv[0])):
        if str(k) == "/Length":                                          # el largo se vuelve a calcular al escribir
            continue
        h.update(str(k).encode("utf-8", "replace") + b" " + _firma_valor(v, canon, escritor) + b"\n")
    h.update(b"\0")
    h.update(datos)
    return h.digest()


def _reapuntar(objetos: list, escritor, destino: Dict[int, IndirectObject]) -> None:
    """En todos los objetos, cambia cada referencia que esté en `destino` por la que ahí se indica."""
    vistos = set()
    pila = [o for o in objetos if o is not None]
    while pila:
        o = pila.pop()
        if id(o) in vistos:
            continue
        vistos.add(id(o))
        if isinstance(o, DictionaryObject):
            for k, v in list(o.items()):
                if isinstance(v, IndirectObject):
                    nuevo = destino.get(v.idnum) if v.pdf is escritor else None
                    if nuevo is not None:
                        o[k] = nuevo
                elif isinstance(v, (DictionaryObject, ArrayObject)):
                    pila.append(v)
        elif isinstance(o, ArrayObject):
            for j, v in enumerate(list(o)):
                if isinstance(v, IndirectObject):
                    nuevo = destino.get(v.idnum) if v.pdf is escritor else None
                    if nuevo is not None:
                        o[j] = nuevo
                elif isinstance(v, (DictionaryObject, ArrayObject)):
                    pila.append(v)


def _juntar_flujos(escritor, objetos: list) -> int:
    """Reúne los flujos idénticos (la misma imagen o la misma fuente que trae cada documento, o que se copió una vez por página): deja uno y hace que todas las referencias apunten a ese.
    Aquí no se borra nada: si algo falla a la mitad, los repetidos siguen existiendo y el PDF queda completo; lo que ya nadie usa lo quita `_quitar_sin_uso`."""
    canon: Dict[int, int] = {}                                           # número del repetido -> número del que lo representa
    vistos: Dict[bytes, int] = {}
    for i in range(len(objetos) - 1, -1, -1):                            # de atrás hacia adelante: lo que un objeto nombra suele estar después, así sus hijos ya están reunidos cuando se le compara
        obj = objetos[i]
        if obj is None:
            continue
        ref = getattr(obj, "indirect_reference", None)
        if ref is None or ref.idnum != i + 1 or ref.pdf is not escritor:
            continue
        try:
            huella = _firma_flujo(obj, canon, escritor)
        except Exception:                                                # noqa: BLE001  (un objeto raro se deja como está)
            huella = None
        if huella is None:
            continue
        previo = vistos.get(huella)
        if previo is None:
            vistos[huella] = i + 1
        else:
            canon[i + 1] = previo
    if not canon:
        return 0
    _reapuntar(objetos, escritor, {idnum: objetos[c - 1].indirect_reference for idnum, c in canon.items()})
    return len(canon)


def _quitar_sin_uso(escritor, objetos: list) -> int:
    """Quita los objetos a los que ya no llega nadie desde el catálogo: el contenido viejo de las páginas selladas, las páginas del sello, los repetidos ya reunidos.
    Antes de borrar comprueba que todo lo que se alcanza existe; si encontrara una referencia a algo que ya no está, no borra nada (mejor un PDF más pesado que uno dañado)."""
    n = len(objetos)
    vivo = bytearray(n + 1)
    pendientes: List[int] = []

    def marcar(r) -> None:
        if isinstance(r, IndirectObject) and r.pdf is escritor and 1 <= r.idnum <= n and not vivo[r.idnum]:
            vivo[r.idnum] = 1
            pendientes.append(r.idnum)

    for valor in list(vars(escritor).values()):                          # todo lo que el escritor guarda por su cuenta: catálogo, páginas, información del documento, identificador…
        marcar(valor if isinstance(valor, IndirectObject) else getattr(valor, "indirect_reference", None))
    if not pendientes:
        return 0                                                         # ni siquiera se encontró el catálogo: no se toca nada
    while pendientes:
        obj = objetos[pendientes.pop() - 1]
        if obj is None:
            return 0                                                     # algo que se alcanza ya no existe: no se borra nada
        pila = [obj]
        vistos = set()
        while pila:
            o = pila.pop()
            if id(o) in vistos:
                continue
            vistos.add(id(o))
            if isinstance(o, DictionaryObject):
                hijos = [v for _, v in o.items()]
            elif isinstance(o, ArrayObject):
                hijos = list(o)
            else:
                continue
            for v in hijos:
                if isinstance(v, IndirectObject):
                    marcar(v)
                elif isinstance(v, (DictionaryObject, ArrayObject)):
                    pila.append(v)
    quitados = 0
    for i in range(n):
        if objetos[i] is not None and not vivo[i + 1]:
            objetos[i] = None
            quitados += 1
    return quitados


def compactar_pdf(escritor: PdfWriter) -> None:
    """Deja el PDF más liviano antes de escribirlo: junta los flujos idénticos y quita lo que ya no usa nadie (el contenido viejo de cada página sellada).
    Lo primero importa mucho: al unir documentos, la misma imagen o la misma fuente viene dentro de cada uno (y pypdf la copia de nuevo en cada corte), y un PDF de 2,9 MB llegaba a pesar 8,9 MB.
    Juntar flujos idénticos no cambia cómo se ve el PDF.
    Ya no se usa `compress_identical_objects` de pypdf: con una imagen que pasa de 75 MB ya descomprimida falla A LA MITAD (después de haber quitado objetos y antes de apuntar las referencias a los que quedan),
    y como el error se tragaba, el PDF quedaba con las fuentes del sello borradas: el recuadro del folio salía vacío. Esta versión solo reescribe referencias hacia objetos que existen y solo borra
    lo que comprobó que nadie usa; si algo sale mal, deja el PDF como estaba (más pesado, pero completo)."""
    objetos = getattr(escritor, "_objects", None)
    if not isinstance(objetos, list):                                    # una versión de pypdf que guarda sus objetos de otra manera: solo queda el PDF más grande
        return
    try:
        _juntar_flujos(escritor, objetos)
    except Exception:                                                    # noqa: BLE001
        pass
    try:
        _quitar_sin_uso(escritor, objetos)
    except Exception:                                                    # noqa: BLE001
        pass
    traducidos = getattr(escritor, "_id_translated", None)               # lo copiado antes de compactar ya no es lo que hay: que nada vuelva a apuntar a un objeto que se quitó
    if isinstance(traducidos, dict):
        traducidos.clear()


_compactar = compactar_pdf                                               # nombre anterior, por si algo más lo usa


def paginas_con_recursos_rotos(lector: PdfReader, exigir_fuente: bool = True) -> List[int]:
    """Páginas (contando desde 1) cuyo contenido o cuyos recursos (fuentes, imágenes, estilos…) apuntan a objetos que no existen: en ellas el sello del folio no se vería.
    Con `exigir_fuente`, una página sin ninguna fuente también cuenta como rota (todas las del dossier llevan sello). Debe dar [] siempre."""
    def vivo(v) -> bool:
        try:
            o = v.get_object() if isinstance(v, IndirectObject) else v
        except Exception:                                                # noqa: BLE001
            return False
        return o is not None and not isinstance(o, NullObject)

    malas: List[int] = []
    try:
        paginas = list(lector.pages)
    except Exception:                                                    # noqa: BLE001
        return [0]
    for i, p in enumerate(paginas, 1):
        try:
            bien = True
            c = p.get("/Contents")
            if c is None or not vivo(c):
                bien = False
            elif isinstance(c.get_object(), ArrayObject):
                bien = all(vivo(x) for x in c.get_object())
            res = p.get("/Resources")
            if res is not None and not vivo(res):
                bien = False
            elif res is not None:
                res = res.get_object()
                for cat in ("/Font", "/XObject", "/ExtGState", "/ColorSpace", "/Pattern", "/Shading", "/Properties"):
                    sub = res.get(cat)
                    if sub is None:
                        continue
                    if not vivo(sub):
                        bien = False
                        break
                    sub = sub.get_object()
                    if hasattr(sub, "items") and not all(vivo(v) for _, v in sub.items()):
                        bien = False
                        break
                if bien and exigir_fuente:
                    fuentes = res.get("/Font")
                    if fuentes is None or not hasattr(fuentes.get_object(), "items") or not len(fuentes.get_object()):
                        bien = False
            elif exigir_fuente:
                bien = False
            if not bien:
                malas.append(i)
        except Exception:                                                # noqa: BLE001
            malas.append(i)
    return malas


def sellar_pdf(reader: PdfReader, folio_inicial: int, posicion: str = "inf_der", prefijo: str = "", escritor: Optional[PdfWriter] = None) -> List:
    """Devuelve la lista de páginas ya selladas (objetos de pypdf) con folios consecutivos desde `folio_inicial`.
    Las páginas se sellan una vez dentro de un escritor (`escritor`, que las deja agregadas, o uno temporal si no se da): desde pypdf 7 ya no se puede
    cambiar el contenido de una página suelta de un lector."""
    esc = escritor if escritor is not None else PdfWriter()
    paginas = list(reader.pages)
    contenidos = [(612, 792, _contenido_sello(p, _texto_folio(prefijo, folio_inicial + i), posicion)) for i, p in enumerate(paginas)]
    overlay = PdfReader(io.BytesIO(_pdf_raw(contenidos)))
    selladas = []
    for p, ov in zip(paginas, overlay.pages):
        pw = _agregar(esc, p)
        pw.merge_page(ov)
        _comprimir_pagina(pw)
        selladas.append(pw)
    return selladas


# ----------------------------------------------------------------------------------------
# Armado
# ----------------------------------------------------------------------------------------
def quitar_hipervinculos(pagina) -> int:
    """Quita de una página (de pypdf) los hipervínculos: las anotaciones «/Link», tanto las que llevan a una dirección web como las que saltan a otra parte del PDF.
    La Oficina Virtual del INVIMA no admite PDF con hipervínculos. El texto subrayado queda como está (solo deja de ser clicable); los marcadores del dossier no se tocan.
    Devuelve cuántos quitó."""
    try:
        anotaciones = pagina.get("/Annots")
        if anotaciones is None:
            return 0
        conservar, quitados = [], 0
        for a in anotaciones.get_object():
            try:
                if str(a.get_object().get("/Subtype")) == "/Link":
                    quitados += 1
                    continue
            except Exception:                                  # noqa: BLE001  (una anotación rara se deja como está)
                pass
            conservar.append(a)
        if quitados:
            if conservar:
                pagina[NameObject("/Annots")] = ArrayObject(conservar)
            else:
                del pagina["/Annots"]
        return quitados
    except Exception:                                          # noqa: BLE001  (si no se puede revisar, el documento se incluye igual)
        return 0


def _limpiar_nombre(t: str, maximo=90) -> str:
    t = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(t)).strip(" .")
    return re.sub(r"\s{2,}", " ", t)[:maximo].strip() or "documento"


def reparar_paginas(bytes_pdf: bytes, nombre: str = "documento") -> tuple:
    """Devuelve (pdf, aviso). Algunos PDF están mal armados por dentro (p. ej. dos archivos pegados uno tras otro, o editados varias veces): pypdf los cuenta con 1 página y los visores
    (Chrome, Adobe, poppler) con las 3 o 4 que de verdad tienen; si se armara el dossier con la cuenta de pypdf, las demás páginas quedarían por fuera sin avisar.
    Se cuentan las páginas con un segundo lector (pdfium, el de Chrome); si no coinciden, pdfium reescribe el archivo completo (el dibujo queda igual) y se comprueba que ya coincidan.
    `aviso` va vacío si no hubo nada raro. Nunca lanza excepciones: si no se puede comprobar o reparar, devuelve el mismo PDF."""
    try:
        n_pypdf = len(PdfReader(io.BytesIO(bytes_pdf), strict=False).pages)
    except Exception:                                          # noqa: BLE001  (si pypdf no lo abre, lo dirá quien lo use)
        n_pypdf = None
    try:
        import pypdfium2 as pdfium
        try:
            from nexus_ocr import _lock_pdfium as cerrojo       # pdfium no es seguro entre hilos: el mismo cerrojo que usa el OCR
        except Exception:                                      # noqa: BLE001
            cerrojo = threading.Lock()
        with cerrojo:
            doc = pdfium.PdfDocument(bytes_pdf)
            try:
                n_pdfium = len(doc)
                if n_pdfium == 0 or n_pdfium == n_pypdf:
                    return bytes_pdf, ""
                salida = io.BytesIO()
                doc.save(salida)
                nuevo = salida.getvalue()
            finally:
                try:
                    doc.close()
                except Exception:                              # noqa: BLE001
                    pass
    except Exception:                                          # noqa: BLE001  (sin pdfium, o pdfium no lo abre: no hay con qué comparar)
        return bytes_pdf, ""
    try:
        n_nuevo = len(PdfReader(io.BytesIO(nuevo), strict=False).pages)
    except Exception:                                          # noqa: BLE001
        n_nuevo = None
    antes = "no lo abría" if n_pypdf is None else f"contaba {n_pypdf} página(s)"
    if n_nuevo == n_pdfium:
        return nuevo, (f"«{nombre}»: el PDF estaba mal armado por dentro (un lector {antes} y otro {n_pdfium}). Lo reconstruí y quedó con {n_pdfium} página(s), "
                       f"como se ve al abrirlo; el dibujo es el mismo.")
    return bytes_pdf, (f"⚠ «{nombre}»: el PDF está mal armado por dentro (un lector {antes} y otro {n_pdfium}) y no pude reconstruirlo: ábrelo y guárdalo de nuevo "
                       f"como PDF (Imprimir → Guardar como PDF) antes de subirlo; si no, podrían quedar páginas por fuera.")


def _abrir(bytes_pdf: bytes, nombre: str, avisos: List[str]) -> Optional[PdfReader]:
    bytes_pdf, aviso = reparar_paginas(bytes_pdf, nombre)
    if aviso:
        avisos.append(aviso)
    try:
        r = PdfReader(io.BytesIO(bytes_pdf), strict=False)
        if r.is_encrypted:
            try:
                r.decrypt("")
            except Exception:
                pass
        n = len(r.pages)  # fuerza a leer el árbol de páginas
        if n == 0:
            raise ValueError("el PDF no tiene páginas")
        return r
    except Exception as e:
        avisos.append(f"⚠ No se pudo leer «{nombre}» ({type(e).__name__}: {str(e)[:90]}). NO se incluyó en el dossier: revísalo.")
        return None


def _num_orden(numero: str):
    m = re.match(r"^\s*(\d+)\s*[\.\-]?\s*([A-Za-z]*)", str(numero))
    return (int(m.group(1)), m.group(2).upper()) if m else (9999, str(numero))


def armar_dossier(anexos: List[dict], encabezado: dict, posicion_folio: str = "inf_der", contar_separadoras: bool = True,
                  incluir_separadoras: bool = True, tamano_hoja: str = "carta", incluir_separadora_en_cortes: bool = True,
                  prefijo_folio: str = "", progreso=None, quitar_vinculos: bool = True, compactar: bool = True) -> dict:
    """
    anexos: [{"numero": "4", "titulo": "...", "articulo": "Art.29 lit. b",
              "docs": [{"nombre": "x.pdf", "bytes": b"...", "tipo": "original"|"traduccion", "titulo": ""}]}]
    Devuelve {"pdf": bytes, "plan": [...], "cortes": {nombre_archivo: bytes}, "total_folios": int, "total_paginas": int,
              "avisos": [...], "rangos_anexo": {numero: "a – b"}}
    Los valores por defecto son los de los dossier de Tree (medidos en dossier reales ya presentados): el folio es solo el número, en un recuadro abajo a la derecha; la separadora lleva folio y
    cuenta en el rango del anexo («Folios de este anexo: 135 – 136»); y cada PDF para SOMETER empieza con su separadora.
    quitar_vinculos: quita los hipervínculos de los documentos (la Oficina Virtual del INVIMA no los admite) y lo dice en los avisos.
    compactar: junta las imágenes y fuentes repetidas para que el PDF pese menos. Cada PDF armado se revisa al final (que ninguna página haya perdido las fuentes del sello);
    si alguno saliera dañado, se vuelve a armar sin compactar (pesa más, pero está completo) y se avisa.
    """
    avisos: List[str] = []
    ancho, alto = (595.0, 842.0) if str(tamano_hoja).lower() == "a4" else (612.0, 792.0)

    # 1) Leer todo y contar páginas
    modelo = []
    for an in sorted(anexos, key=lambda a: _num_orden(a.get("numero", ""))):
        docs = []
        for d in an.get("docs", []):
            r = _abrir(d["bytes"], d.get("nombre", "documento"), avisos)
            if r is None:
                continue
            docs.append({**d, "reader": r, "n": len(r.pages)})
        if docs:
            modelo.append({**an, "docs": docs})
        else:
            avisos.append(f"El anexo {an.get('numero')} no tiene documentos legibles: no se creó su separadora.")
    if not modelo:
        return {"pdf": b"", "plan": [], "cortes": {}, "total_folios": 0, "total_paginas": 0, "avisos": avisos + ["No hay documentos para armar."], "rangos_anexo": {}}

    # 2) Asignar folios
    folio = 1
    plan = []
    for an in modelo:
        an["folio_sep"] = None
        if incluir_separadoras and contar_separadoras:
            an["folio_sep"] = folio
            folio += 1
        for d in an["docs"]:
            d["ini"], d["fin"] = folio, folio + d["n"] - 1
            folio += d["n"]
        an["ini"], an["fin"] = (an["folio_sep"] if an["folio_sep"] is not None else an["docs"][0]["ini"]), an["docs"][-1]["fin"]
    total_folios = folio - 1

    # 3) Escribir
    w = PdfWriter()
    marcadores = []  # (nivel, titulo, pagina, padre_idx)
    cortes_idx = {}  # numero -> (pagina_ini, pagina_fin_inclusive, [(titulo_doc, pagina)])
    pag_actual = 0
    total_pasos = sum(len(a["docs"]) for a in modelo)
    paso = 0
    vinculos_quitados, docs_con_vinculos = 0, []
    for an in modelo:
        titulo_anexo = f"ANEXO {an['numero']}. {an['titulo']}"
        pag_anexo = pag_actual
        if incluir_separadoras:
            items = []
            for d in an["docs"]:
                etiqueta = d.get("titulo") or re.sub(r"\.pdf$", "", d.get("nombre", ""), flags=re.I)
                if d.get("tipo") == "traduccion":
                    texto = "Traducción al español" + (f" — {d['titulo']}" if d.get("titulo") else "")
                else:
                    texto = etiqueta + (" (original)" if any(x.get("tipo") == "traduccion" for x in an["docs"]) else "")
                items.append({"texto": texto, "folios": _rango(d["ini"], d["fin"])})
            cont = hoja_separadora(ancho, alto, encabezado, str(an["numero"]), an["titulo"], formatear_articulo(an.get("articulo", "")),
                                   items, _rango(an["ini"], an["fin"]), total_folios)
            sep_reader = PdfReader(io.BytesIO(_pdf_raw([(ancho, alto, cont)])))
            sep_page = _agregar(w, sep_reader.pages[0])
            if contar_separadoras:
                # esta página sí lleva sello con su folio
                sep_page.merge_page(PdfReader(io.BytesIO(_pdf_raw([(612, 792, _contenido_sello(sep_page, _texto_folio(prefijo_folio, an['folio_sep']), posicion_folio))]))).pages[0])
            pag_actual += 1
        pag_primera_doc = pag_actual
        hijos = []
        for d in an["docs"]:
            paginas = sellar_pdf(d["reader"], d["ini"], posicion_folio, prefijo_folio, escritor=w)      # quedan agregadas a `w`, ya selladas
            quitados_doc = 0
            for p in paginas:
                if quitar_vinculos:
                    quitados_doc += quitar_hipervinculos(p)
            if quitados_doc:
                vinculos_quitados += quitados_doc
                docs_con_vinculos.append(d.get("nombre", "documento"))
            etiqueta = d.get("titulo") or re.sub(r"\.pdf$", "", d.get("nombre", ""), flags=re.I)
            hijos.append(((("Traducción al español — " + d["titulo"]) if d.get("titulo") else "Traducción al español")
                          if d.get("tipo") == "traduccion" else etiqueta, pag_actual))
            pag_actual += d["n"]
            paso += 1
            if progreso:
                progreso(paso, total_pasos, d.get("nombre", ""))
        marcadores.append((titulo_anexo, pag_anexo, hijos))
        cortes_idx[str(an["numero"])] = (pag_primera_doc, pag_actual - 1, hijos, pag_anexo, an)
        if an["folio_sep"] is not None:                          # la separadora también es un folio: sale en el plan para que las sumas cuadren con el total
            plan.append({"Anexo": an["numero"], "Título del anexo": an["titulo"], "Documento": "(hoja separadora)", "Tipo": "Hoja separadora", "Páginas": 1,
                         "Folio inicial": an["folio_sep"], "Folio final": an["folio_sep"], "Folios": str(an["folio_sep"])})
        for d in an["docs"]:
            plan.append({"Anexo": an["numero"], "Título del anexo": an["titulo"], "Documento": d.get("nombre", ""),
                         "Tipo": "Traducción al español" if d.get("tipo") == "traduccion" else "Original",
                         "Páginas": d["n"], "Folio inicial": d["ini"], "Folio final": d["fin"], "Folios": _rango(d["ini"], d["fin"])})
    if vinculos_quitados:
        avisos.append(f"Se quitaron {vinculos_quitados} hipervínculo(s) de {len(docs_con_vinculos)} documento(s) ({', '.join(docs_con_vinculos[:4])}{'…' if len(docs_con_vinculos) > 4 else ''}): "
                      "la Oficina Virtual del INVIMA no admite PDF con hipervínculos. El texto sigue igual, solo dejó de ser clicable.")
    # marcadores
    for titulo_anexo, pag, hijos in marcadores:
        padre = w.add_outline_item(titulo_anexo, pag)
        for t, pg in hijos:
            w.add_outline_item(t, pg, parent=padre)
    w.add_metadata({"/Title": f"Dossier — {encabezado.get('producto', '')}".strip(" —"), "/Producer": "NexusCore"})
    if compactar:
        compactar_pdf(w)
    buf = io.BytesIO()
    w.write(buf)
    pdf_bytes = buf.getvalue()
    lector = PdfReader(io.BytesIO(pdf_bytes))
    rotas = paginas_con_recursos_rotos(lector)
    if rotas and compactar:                                              # no debería pasar; si pasa, se arma de nuevo sin compactar: pesa más, pero el folio de cada página se ve
        res = armar_dossier(anexos, encabezado, posicion_folio, contar_separadoras, incluir_separadoras, tamano_hoja, incluir_separadora_en_cortes,
                            prefijo_folio, progreso, quitar_vinculos, compactar=False)
        res["avisos"].insert(0, "El PDF se armó SIN compactar: al compactarlo quedaban páginas con las fuentes del sello dañadas (el número del folio no se habría visto). Pesa más, pero está completo.")
        return res
    if rotas:
        avisos.append(f"⚠ {len(rotas)} página(s) del dossier quedaron con recursos dañados (por ejemplo la {rotas[0]}): el folio podría no verse. Revísalas antes de radicar.")

    # 4) Cortes SOMETER (del dossier ya foliado)
    cortes: Dict[str, bytes] = {}

    def _cortar(p_sep_o_ini: int, p_fin: int, hijos, juntar: bool) -> bytes:
        cw = PdfWriter()
        for i in range(p_sep_o_ini, p_fin + 1):
            cw.add_page(lector.pages[i])
        for t, pg in hijos:                                              # un marcador por documento, también si el ítem lleva uno solo: el auditor sabe dónde empieza cada uno
            cw.add_outline_item(t, pg - p_sep_o_ini)
        if juntar:
            compactar_pdf(cw)                                            # al copiar páginas del dossier vuelven a repetirse las fuentes y las imágenes
        b = io.BytesIO()
        cw.write(b)
        return b.getvalue()

    cortes_sin_compactar = []
    for numero, (p_ini, p_fin, hijos, p_sep, an) in cortes_idx.items():
        desde = p_sep if (incluir_separadoras and incluir_separadora_en_cortes) else p_ini
        datos = _cortar(desde, p_fin, hijos, compactar)
        if compactar and paginas_con_recursos_rotos(PdfReader(io.BytesIO(datos))):          # el PDF que se sube al INVIMA es este: se revisa también
            datos = _cortar(desde, p_fin, hijos, False)
            cortes_sin_compactar.append(str(numero))
        cortes[f"{_limpiar_nombre(str(numero))}. {_limpiar_nombre(an['titulo'])}.pdf"] = datos
    if cortes_sin_compactar:
        avisos.append(f"Los PDF de SOMETER de los anexos {', '.join(cortes_sin_compactar)} se armaron sin compactar (al compactarlos quedaban páginas dañadas): pesan más, pero están completos.")
    for fila in plan:
        fila["Archivo SOMETER"] = f"{_limpiar_nombre(str(fila['Anexo']))}. {_limpiar_nombre(fila['Título del anexo'])}.pdf"
    return {"pdf": pdf_bytes, "plan": plan, "cortes": cortes, "total_folios": total_folios,
            "total_paginas": pag_actual, "avisos": avisos,
            "rangos_anexo": {str(a["numero"]): _rango(a["ini"], a["fin"]) for a in modelo}}


def plan_a_excel(plan: List[dict], rangos_anexo: Dict[str, str], total_folios: int) -> bytes:
    """Excel con (1) el plan completo de folios y (2) el resumen por anexo para la columna FOLIO del formulario."""
    import pandas as pd
    out = io.BytesIO()
    df = pd.DataFrame(plan)
    resumen = df.groupby("Anexo", sort=False).agg(**{"Título": ("Título del anexo", "first"), "Páginas": ("Páginas", "sum"),
                                                     "Folio inicial": ("Folio inicial", "min"), "Folio final": ("Folio final", "max")}).reset_index()
    resumen["FOLIO (para el formulario)"] = resumen["Anexo"].astype(str).map(rangos_anexo)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        resumen.to_excel(xw, sheet_name="Folios por anexo", index=False)
        df.to_excel(xw, sheet_name="Plan completo", index=False)
        pd.DataFrame([{"Total de folios del dossier": total_folios}]).to_excel(xw, sheet_name="Total", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ancho = max(len(str(c.value)) if c.value is not None else 0 for c in col[:80])
                ws.column_dimensions[col[0].column_letter].width = min(max(ancho + 2, 10), 60)
    return out.getvalue()


def detectar_tipo_por_nombre(nombre: str) -> str:
    """'traduccion' si el nombre sugiere versión en español; si no, 'original' (siempre editable por el usuario)."""
    n = re.sub(r"[_\-\.]+", " ", unicodedata.normalize("NFD", str(nombre)).encode("ascii", "ignore").decode().upper())
    if re.search(r"\b(TRAD|TRADUCCION|TRADUCIDO|ESPANOL|SPANISH|CASTELLANO)\b", n) or re.search(r"\bES\b$", re.sub(r"\bPDF\b", "", n).strip()):
        return "traduccion"
    return "original"

# -*- coding: utf-8 -*-
"""
nexus_auditor.py — Auditor de la carpeta SOMETER (lo último que se revisa antes de radicar). Sin Streamlit y sin IA.

Revisa la carpeta tal como se va a subir a la Oficina Virtual del INVIMA —los archivos, no lo que la herramienta cree que armó— y entrega hallazgos con su estado:
    cumple · no cumple (⛔ impide radicar) · revisar (🟡 hay que mirarlo) · nota (ℹ️ informa)
y un veredicto: LISTO PARA RADICAR · REVISAR ANTES DE RADICAR · NO RADICAR.

Grupos de revisión:
  A. Archivos: solo PDF (y el Excel del formulario), un archivo por ítem, PDF que abre y sin clave, tamaño, hipervínculos, contenido activo, páginas en blanco.
  B. Completitud: cada ítem que pide el formulario para este trámite, el formulario (Excel y PDF), la exención de tarifa (3 documentos y que vayan antes de la cámara).
  C. Folios: legibles y consecutivos dentro de cada PDF y entre PDF, y los mismos que la columna FOLIO del formulario.
  D. Idiomas y traducciones: todo lo que está en otro idioma tiene su traducción al español justo después, con las mismas páginas; y la traducción del CVL es
     OFICIAL (constancia del traductor, número de resolución, firma y sello — ver nexus_trad.py). Lo mismo, como «por revisar», para el Poder y la existencia y representación legal del exterior.
  E. Revisiones: lo que dijeron los agentes de la Mesa de trámite de cada documento (si se les pasa).
  F. Coherencia: las referencias del trámite en el CVL y en la descripción (si se les pasa).
Lo que no se puede saber con el texto (la firma y el sello del traductor, una página escaneada que no se pudo leer) queda «por revisar», nunca «cumple».
"""
from __future__ import annotations

VERSION = "1.0"

import io
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import nexus_cvl as ncv
import nexus_idioma as ni
import nexus_refs as nr
import nexus_someter as ns
import nexus_trad as ntr
import nexus_tramite as nt

REGLAS = {
    "auditor_someter": (
        "Revisa la carpeta SOMETER tal como se va a subir a la Oficina Virtual (los archivos, no lo que la herramienta cree que armó) y dice LISTO PARA RADICAR, REVISAR ANTES DE RADICAR o NO RADICAR.",
        "A. Archivos: solo PDF (y el Excel del formulario), un PDF por ítem, que abra, sin contraseña, sin hipervínculos, sin contenido activo, sin páginas en blanco y de menos de 10 MB.",
        "B. Completitud: está cada ítem que pide el formulario para este trámite y este riesgo (los condicionales sin definir quedan «por revisar»), el formulario en Excel y en PDF, y con exención de tarifa los tres documentos antes de la cámara. No debe haber comprobante de pago.",
        "C. Folios: se leen del propio PDF; son consecutivos dentro de cada archivo y entre archivos, y los de cada ítem son los mismos de la columna FOLIO del formulario.",
        "D. Idiomas: todo lo que está en otro idioma lleva su traducción al español justo después y con las mismas páginas. La traducción del CVL debe ser oficial: constancia del traductor oficial en el texto (sin ella, NO RADICAR) y firma y sello confirmados por una persona mirando la hoja.",
        "E. Revisiones: si hay revisiones de los agentes de documento, un NO SIRVE impide radicar y un documento sin revisar queda «por revisar».",
        "F. Coherencia: las referencias del trámite aparecen en el CVL y en la descripción del dispositivo (y se avisa si no están en la autorización ni en la declaración de conformidad).",
        "Lo que no se puede saber con el texto (la firma, una página escaneada que no se pudo leer) queda «por revisar»: nunca se da por cumplido. No usa IA.",
    ),
}


OK, MAL, REV, NOTA = "cumple", "no cumple", "revisar", "nota"
ICONO = {OK: "✅", MAL: "⛔", REV: "🟡", NOTA: "ℹ️"}
LISTO, REVISAR_ANTES, NO_RADICAR = "LISTO PARA RADICAR", "REVISAR ANTES DE RADICAR", "NO RADICAR"
GRUPOS = {"A": "A. Archivos", "B": "B. Completitud", "C": "C. Folios", "D": "D. Idiomas y traducciones", "E": "E. Revisiones de los agentes", "F": "F. Coherencia"}

MB = 1024 * 1024
LIMITE_MB = 10                    # la Oficina Virtual admite 10 MB por campo (hasta 20 MB por requisito si se pide; más, en campos múltiples)
LIMITE_MAX_MB = 20
MAX_OCR_CVL = 24
MAX_OCR_OTROS = 6
ITEM_PODER, ITEM_CVL, ITEM_AUT, ITEM_ERL, ITEM_DECL = 2, 4, 5, 6, 10
# qué criterios de nexus_trad se muestran en cada ítem: el CVL, todos; el Poder y la existencia y representación legal del exterior (Concepto 174/2023), solo la constancia del traductor
# (como «por revisar»); la autorización y la declaración de conformidad, que conserven los números y códigos del original
MOSTRAR_CRITERIOS = {ITEM_CVL: (1, 2, 3, 4, 5, 6, 7, 8, 9), ITEM_PODER: (2, 3), ITEM_ERL: (2, 3), ITEM_AUT: (8,), ITEM_DECL: (8,)}
NOMBRE_DOC = {ITEM_CVL: "CVL", ITEM_PODER: "Poder", ITEM_ERL: "Existencia y representación legal", ITEM_AUT: "Autorización del fabricante", ITEM_DECL: "Declaración de conformidad"}
EXTENSIONES_EXCEL = ("xlsx", "xlsm", "xls")


@dataclass
class Hallazgo:
    grupo: str
    codigo: str
    estado: str                    # cumple · no cumple · revisar · nota
    titulo: str
    detalle: str = ""
    item: Optional[int] = None
    archivo: str = ""
    como_arreglar: str = ""
    clave: str = ""                # para cosas que se pueden resolver después (p. ej. la firma del traductor)


@dataclass
class Auditoria:
    veredicto: str = ""
    hallazgos: List[Hallazgo] = field(default_factory=list)
    archivos: List[dict] = field(default_factory=list)
    traducciones: List[dict] = field(default_factory=list)       # una por traducción oficial revisada (CVL…): {"archivo","item","resultado","paginas"}
    avisos: List[str] = field(default_factory=list)
    firma_confirmada: bool = False
    firma_confirmada_por: str = ""

    def conteo(self) -> Dict[str, int]:
        c = {OK: 0, MAL: 0, REV: 0, NOTA: 0}
        for h in self.hallazgos:
            c[h.estado] = c.get(h.estado, 0) + 1
        return c


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", "".join(c for c in unicodedata.normalize("NFKD", str(s or "")) if not unicodedata.combining(c)).lower())


# =============================================================================================
#  Leer la carpeta
# =============================================================================================
def archivos_de_zip(datos: bytes) -> Dict[str, bytes]:
    """Los archivos de la carpeta SOMETER de un ZIP: la subcarpeta SOMETER si la hay (DOSSIER/SOMETER/…), si no los de la raíz."""
    zf = zipfile.ZipFile(io.BytesIO(datos))
    nombres = [n for n in zf.namelist() if not n.endswith("/") and "__MACOSX" not in n and not n.rsplit("/", 1)[-1].startswith(".")]
    con_someter = [n for n in nombres if any(p.lower() == "someter" for p in n.split("/")[:-1])]
    if con_someter:
        elegidos = [n for n in con_someter if "/" not in n[n.lower().rfind("someter/") + len("someter/"):]]
    else:
        raiz = {n.split("/")[0] for n in nombres if "/" in n}
        elegidos = [n for n in nombres if "/" not in n] or ([n for n in nombres if n.count("/") == 1] if len(raiz) == 1 else [])
    return {n.rsplit("/", 1)[-1]: zf.read(n) for n in elegidos}


_RE_NUM_ARCHIVO = re.compile(r"^\s*(\d{1,2})\s*[.\-)]\s*(.*?)(?:\.([A-Za-z0-9]{1,5}))?$")


@dataclass
class Leido:
    nombre: str
    n: Optional[int]
    ext: str
    datos: bytes
    info: Optional["ncv.InfoPDF"] = None
    crudo: List[str] = field(default_factory=list)                  # texto de cada página SIN OCR (de ahí salen los folios)
    error: str = ""
    n_paginas: int = 0
    enlaces: int = 0
    activo: List[str] = field(default_factory=list)
    en_blanco: List[int] = field(default_factory=list)
    separadora: bool = False
    folios: List[Optional[int]] = field(default_factory=list)
    idiomas: List[Tuple[str, bool]] = field(default_factory=list)   # por página: (código, ¿trae también español?)
    inicios_doc: Optional[List[int]] = None                         # páginas (desde 1) donde empieza cada documento, según los marcadores del PDF; None si no tiene marcadores

    @property
    def mb(self) -> float:
        return len(self.datos) / MB


def _clasificar_nombres(archivos: Dict[str, bytes]) -> List[Leido]:
    res = []
    for nombre, datos in archivos.items():
        m = _RE_NUM_ARCHIVO.match(nombre)
        n = int(m.group(1)) if m else None
        ext = (m.group(3) if m and m.group(3) else (nombre.rsplit(".", 1)[-1] if "." in nombre else "")).lower()
        res.append(Leido(nombre=nombre, n=n, ext=ext, datos=datos))
    return sorted(res, key=lambda x: (x.n if x.n is not None else 999, x.nombre))


def _es_separadora(texto: str) -> bool:
    t = _norm(texto)
    return "folios de este anexo" in t and "a continuacion" in t


_RE_SELLO = re.compile(r"^[^\d\n]{0,14}?(\d{1,6})\s*$")


def _folio_de(texto: str, ultimo: Optional[str]) -> Optional[int]:
    """El número del sello de folio de una página. El sello es lo último que se dibuja en la página, así que se lee solo ese trozo de texto: no el final de todo el texto,
    porque si el documento ya traía su propia numeración (de una armada anterior) o un «Página 1 de 6», sus números se pegan con el del sello («34» y «36» dan 3436)."""
    if ultimo is not None:
        m = _RE_SELLO.match(ultimo.strip())
        return int(m.group(1)) if m else None
    m = re.search(r"(\d{1,6})\s*$", texto.strip())                       # una versión de pypdf sin `visitor_text`: se lee el final del texto
    return int(m.group(1)) if m else None


def _estudiar_pdf(x: Leido) -> None:
    """Abre el PDF: páginas, texto sin OCR, hipervínculos, contenido activo, páginas en blanco y folios."""
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(x.datos), strict=False)
        if r.is_encrypted:
            try:
                if not r.decrypt(""):
                    x.error = "El PDF está protegido con contraseña."
                    return
            except Exception:                                           # noqa: BLE001
                x.error = "El PDF está protegido con contraseña."
                return
        paginas = list(r.pages)
    except Exception as e:                                               # noqa: BLE001
        x.error = f"No se pudo abrir el PDF ({type(e).__name__})."
        return
    x.n_paginas = len(paginas)
    if not paginas:
        x.error = "El PDF no tiene páginas."
        return
    try:                                                                 # un marcador de primer nivel por documento (así arma los ítems NexusCore)
        marcas = [r.get_destination_page_number(m) + 1 for m in r.outline if not isinstance(m, list)]
        x.inicios_doc = sorted(set(marcas)) if marcas else None
    except Exception:                                                    # noqa: BLE001
        x.inicios_doc = None
    try:
        raiz = r.trailer["/Root"]
        if raiz.get("/OpenAction") is not None:
            oa = raiz["/OpenAction"]
            oa = oa.get_object() if hasattr(oa, "get_object") else oa
            if hasattr(oa, "get") and str(oa.get("/S")) in ("/JavaScript", "/Launch", "/URI"):
                x.activo.append("una acción al abrir (" + str(oa.get("/S")).lstrip("/") + ")")
        nombres = raiz.get("/Names")
        nombres = nombres.get_object() if nombres is not None else None
        if nombres is not None and "/JavaScript" in nombres:
            x.activo.append("JavaScript")
        if nombres is not None and "/EmbeddedFiles" in nombres:
            x.activo.append("archivos incrustados")
    except Exception:                                                    # noqa: BLE001
        pass
    ultimos: List[Optional[str]] = []                                    # el último trozo de texto que dibuja cada página: ahí queda el sello del folio
    for i, p in enumerate(paginas):
        trozos: List[str] = []

        def _ver(texto, cm, tm, fuente, tam, _t=trozos):               # noqa: ANN001
            if texto and texto.strip():
                _t.append(texto)
        try:
            try:
                t = p.extract_text(visitor_text=_ver) or ""
            except TypeError:                                            # una versión de pypdf sin `visitor_text`
                trozos = []
                t = p.extract_text() or ""
        except Exception:                                                # noqa: BLE001
            t = ""
        ultimos.append(trozos[-1] if trozos else None)
        x.crudo.append(t)
        tiene_imagen = False
        try:
            an = p.get("/Annots")
            if an is not None:
                for a in an.get_object():
                    try:
                        if str(a.get_object().get("/Subtype")) == "/Link":
                            x.enlaces += 1
                    except Exception:                                    # noqa: BLE001
                        pass
            if p.get("/AA") is not None:
                x.activo.append(f"acciones en la página {i + 1}")
            res = p.get("/Resources")
            res = res.get_object() if res is not None else None
            xo = res.get("/XObject") if res is not None else None
            tiene_imagen = bool(xo and any(str(v.get_object().get("/Subtype")) == "/Image" for v in xo.get_object().values()))
            contenido = p.get_contents()
            largo = len(contenido.get_data()) if contenido is not None else 0
        except Exception:                                                # noqa: BLE001
            largo = 10 ** 6
        if not t.strip() and not tiene_imagen and largo < 200:
            x.en_blanco.append(i + 1)
    x.separadora = _es_separadora(x.crudo[0]) if x.crudo else False
    for t, ult in zip(x.crudo, ultimos):
        x.folios.append(_folio_de(t, ult))


# =============================================================================================
#  El formulario (Excel): la columna FOLIO de cada ítem
# =============================================================================================
_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _col_a_numero(letras: str) -> int:
    n = 0
    for c in letras:
        n = n * 26 + (ord(c) - 64)
    return n


def leer_folios_formulario(xlsx: bytes, hoja_preferida: str = "") -> Tuple[Dict[int, str], str, str]:
    """(texto de la columna FOLIO por número de ítem, nombre de la hoja, error). Se lee el XML del Excel (no se modifica nada)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(xlsx))
        ss: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss = ["".join(t.text or "" for t in si.iter(_M + "t")) for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).findall(_M + "si")]
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))}
        hojas = []
        for s in wb.find(_M + "sheets"):
            if s.get("state") in ("hidden", "veryHidden"):
                continue
            objetivo = rels.get(s.get(_R + "id"), "")
            ruta = objetivo.lstrip("/") if objetivo.startswith("/") else "xl/" + objetivo
            hojas.append((s.get("name") or "", ruta))
    except Exception as e:                                               # noqa: BLE001
        return {}, "", f"No pude abrir el Excel ({type(e).__name__})."
    pref = _norm(hoja_preferida).strip()
    hojas.sort(key=lambda h: 0 if pref and _norm(h[0]).strip() == pref else 1)
    for nombre, ruta in hojas:
        try:
            raiz = ET.fromstring(zf.read(ruta))
        except Exception:                                                # noqa: BLE001
            continue
        celdas: Dict[Tuple[int, str], str] = {}
        for c in raiz.iter(_M + "c"):
            ref = c.get("r") or ""
            m = re.match(r"([A-Z]+)(\d+)$", ref)
            if not m:
                continue
            t, v = c.get("t"), c.find(_M + "v")
            if t == "s" and v is not None and v.text is not None:
                try:
                    texto = ss[int(v.text)]
                except Exception:                                        # noqa: BLE001
                    continue
            elif t == "inlineStr":
                texto = "".join(x.text or "" for x in c.iter(_M + "t"))
            elif v is not None and v.text is not None:
                texto = v.text
                if t in (None, "n") and re.fullmatch(r"-?\d+\.0+", texto):
                    texto = texto.split(".")[0]
            else:
                continue
            celdas[(int(m.group(2)), m.group(1))] = texto.strip()
        cab = [(f, c) for (f, c), v in celdas.items() if _norm(v).strip() == "folio"]
        for fila, col in sorted(cab):
            if not any(_norm(v).startswith("documentos") for (f, c), v in celdas.items() if f == fila):
                continue
            res: Dict[int, str] = {}
            vacias = 0
            for f in range(fila + 1, fila + 60):
                a = celdas.get((f, "A"), "")
                if re.fullmatch(r"\d{1,2}", a):
                    vacias = 0
                    n = int(a)
                    val = celdas.get((f, col), "")
                    if n not in res or (val and not res[n]):
                        res[n] = val
                elif a:
                    break                                                # «OTROS ELEMENTOS DE TRÁMITE»: se acabó la tabla
                else:
                    vacias += 1
                    if vacias > 8:
                        break
            if res:
                return res, nombre, ""
    return {}, "", "No encontré la tabla de anexos con su columna FOLIO."


def _rango(txt: str) -> Optional[Tuple[int, int]]:
    t = str(txt or "").strip()
    if not t:
        return None
    m = re.fullmatch(r"(\d+)\s*(?:[–—\-]|a|al|hasta)\s*(\d+)", _norm(t))
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.fullmatch(r"(\d+)", t)
    if m:
        return int(m.group(1)), int(m.group(1))
    return None


# =============================================================================================
#  Idiomas por página y bloques
# =============================================================================================
def _idiomas_de(x: Leido) -> None:
    """Para cada página: (idioma, ¿bilingüe con español?). Las páginas separadoras y las que no tienen texto quedan sin idioma."""
    x.idiomas = []
    info = x.info
    for i in range(x.n_paginas):
        t = (info.paginas[i] if info and i < len(info.paginas) else x.crudo[i] if i < len(x.crudo) else "") or ""
        if (i == 0 and x.separadora) or len(t.strip()) < 40:
            x.idiomas.append(("", False))
            continue
        idi = ni.idioma_de_paginas([t])
        if not idi.confiable:
            x.idiomas.append(("", False))
        elif idi.bilingue_es:
            x.idiomas.append(("es", True))
        else:
            x.idiomas.append((idi.principal, False))


def _bloques(x: Leido) -> List[dict]:
    """Corridas de páginas del mismo tipo: «es» (español o bilingüe) y «ext» (otro idioma). Una página sin texto legible o sin idioma claro (una tabla de códigos, un escaneo)
    toma el tipo de la página anterior, porque lo normal es que siga siendo parte del mismo documento; se cuenta aparte (`desconocidas`, `cola_desconocida`) para avisarlo."""
    tipos: List[Optional[str]] = []
    for i, (cod, _bil) in enumerate(x.idiomas):
        if i == 0 and x.separadora:
            tipos.append(None)                                   # la hoja separadora no es parte de ningún documento
        else:
            tipos.append("?" if not cod else "es" if cod == "es" else "ext")
    lleno = list(tipos)
    previo = None
    for i, t in enumerate(lleno):
        if t is None:
            continue
        if t == "?":
            lleno[i] = previo or "?"
        else:
            previo = t
    siguiente = None
    for i in range(len(lleno) - 1, -1, -1):
        t = lleno[i]
        if t is None:
            continue
        if t == "?" and siguiente:
            lleno[i] = siguiente
        elif t != "?":
            siguiente = t
    res: List[dict] = []
    for i, t in enumerate(lleno):
        if t is None:
            continue
        if res and res[-1]["tipo"] == t:
            b = res[-1]
            b["fin"] = i + 1
        else:
            b = {"tipo": t, "ini": i + 1, "fin": i + 1, "codigos": set(), "desconocidas": 0, "cola_desconocida": 0}
            res.append(b)
        if tipos[i] == "?":
            b["desconocidas"] += 1
            b["cola_desconocida"] += 1
        else:
            b["codigos"].add(x.idiomas[i][0])
            b["cola_desconocida"] = 0
    return res


def _texto_paginas(x: Leido, ini: int, fin: int) -> List[str]:
    info = x.info
    return [((info.paginas[i - 1] if info and i - 1 < len(info.paginas) else x.crudo[i - 1]) or "") for i in range(ini, fin + 1)]


MAX_PAG_CONSTANCIA = 4          # páginas de una traducción oficial en las que se buscan firmas y sellos para leerlos con OCR (las primeras y las últimas)


def _texto_de_imagenes(x: Leido, ini: int, fin: int) -> Dict[int, str]:
    """Lo que dicen las imágenes chicas (firma, sello) de las páginas `ini`…`fin` del PDF `x`, leídas con OCR: el traductor oficial suele firmar con una imagen (su firma con el nombre,
    «Traductor e Intérprete Oficial» y el número de su certificado) puesta encima de una hoja de texto, y esa imagen no está en el texto del PDF. {página: texto}; vacío si no hay OCR o no hay imágenes."""
    info = x.info
    paginas = [i for i in range(ini, fin + 1) if not (info is not None and info.es_ocr(i))]               # las hojas escaneadas ya se leyeron con OCR
    if len(paginas) > MAX_PAG_CONSTANCIA:
        k = MAX_PAG_CONSTANCIA // 2
        paginas = paginas[:MAX_PAG_CONSTANCIA - k] + paginas[-k:]
    if not paginas:
        return {}
    try:
        import nexus_ocr
        return nexus_ocr.leer_sellos(x.datos, paginas)
    except Exception:                                                                                    # noqa: BLE001 — sin OCR se queda con el texto del PDF
        return {}


def _pares(bloques: List[dict], inicios: Optional[List[int]] = None) -> Tuple[List[Tuple[dict, dict]], List[dict]]:
    """Cada bloque en otro idioma con el bloque en español que lo sigue. Devuelve (pares, bloques en otro idioma sin traducción).
    Un bloque en otro idioma que viene DESPUÉS de uno en español, sin que ahí empiece otro documento (marcadores del PDF, `inicios`), es el mismo documento escrito en los dos idiomas
    (una carta bilingüe con el español primero): cuenta como par. Sin marcadores no se puede saber: el bloque queda sin traducción, marcado con `tras_espanol` para pedir que se mire."""
    pares, sin = [], []
    for k, b in enumerate(bloques):
        if b["tipo"] != "ext":
            continue
        sig = bloques[k + 1] if k + 1 < len(bloques) else None
        ant = bloques[k - 1] if k > 0 else None
        if sig is not None and sig["tipo"] == "es":
            pares.append((b, sig))
        elif ant is not None and ant["tipo"] == "es" and ant["fin"] + 1 == b["ini"] and inicios is not None and b["ini"] not in inicios:
            pares.append((b, ant))
        else:
            if ant is not None and ant["tipo"] == "es" and ant["fin"] + 1 == b["ini"] and inicios is None:
                b["tras_espanol"] = True
            sin.append(b)
    return pares, sin


# =============================================================================================
#  La auditoría
# =============================================================================================
def _paginas_txt(ini: int, fin: int) -> str:
    return f"página {ini}" if ini == fin else f"páginas {ini}–{fin}"


def _estan_en(ini: int, fin: int, idiomas: str) -> str:
    una = ini == fin
    return f"{'la página' if una else 'las páginas'} {ini if una else f'{ini}–{fin}'} {'está' if una else 'están'} en {idiomas}"


def auditar(plan: "nt.Plan", archivos: Dict[str, bytes], contexto: Optional[dict] = None, usar_ocr: bool = True, progreso=None) -> Auditoria:
    """`archivos`: nombre -> bytes de lo que hay en la carpeta SOMETER. `contexto` (todo opcional): formulario_xlsx (bytes), revisiones {ítem: [{"nombre","veredicto"}]},
    sin_traducir_items (ítems cuya falta de traducción decidió la persona), referencias (lista), firma_confirmada (bool), firma_confirmada_por (str),
    formulario_firmas (bool: la persona confirmó que el PDF del formulario lleva las firmas; si la clave no viene, no se evalúa) y formulario_firmas_por (str),
    manuales_firmada (bool: la persona confirmó que la declaración de manuales lleva la firma del representante legal; si la clave no viene, no se evalúa) y manuales_firmada_por (str)."""
    ctx = contexto or {}
    aud = Auditoria()
    H = aud.hallazgos

    def h(grupo, codigo, estado, titulo, detalle="", item=None, archivo="", como="", clave=""):
        H.append(Hallazgo(grupo, codigo, estado, titulo, detalle, item, archivo, como, clave))

    # ------------------------------------------------------------------ A. los archivos
    lista = _clasificar_nombres(archivos)
    pdfs = [x for x in lista if x.ext == "pdf"]
    excels = [x for x in lista if x.ext in EXTENSIONES_EXCEL]
    otros = [x for x in lista if x.ext != "pdf" and x.ext not in EXTENSIONES_EXCEL]
    form_bytes = ctx.get("formulario_xlsx") or (excels[0].datos if excels else None)
    if not lista:
        h("A", "A0", MAL, "La carpeta está vacía", "No hay ningún archivo para revisar.", como="Arma la carpeta SOMETER o sube el ZIP.")
        aud.veredicto = NO_RADICAR
        return aud
    for x in otros:
        h("A", "A1", MAL, "Tipo de archivo no admitido", f"«{x.nombre}» no es PDF ni el Excel del formulario. La Oficina Virtual solo recibe PDF.", archivo=x.nombre,
          como="Conviértelo a PDF (o sácalo de la carpeta).")
    if len(excels) > 1:
        h("A", "A1", REV, "Hay más de un Excel", "Solo debe ir el Excel del formulario: " + ", ".join(e.nombre for e in excels), como="Deja solo el formulario.")
    por_n: Dict[int, List[Leido]] = {}
    for x in pdfs:
        if x.n is None:
            h("A", "A2", MAL, "El nombre no empieza por el número del ítem", f"«{x.nombre}»: el PDF debe llamarse como «4. CERTIFICADO DE VENTA LIBRE.pdf».", archivo=x.nombre,
              como="Renómbralo con el número del ítem del formulario.")
        else:
            por_n.setdefault(x.n, []).append(x)
    for n, xs in sorted(por_n.items()):
        if len(xs) > 1 and n != 0:
            h("A", "A3", MAL, f"Hay {len(xs)} archivos del ítem {n}", "SOMETER lleva un solo PDF por ítem (todos los documentos del ítem juntos): " + ", ".join(f"«{x.nombre}»" for x in xs), item=n,
              como="Junta los documentos del ítem en un solo PDF (primero el original, luego su traducción).")
    items_plan = {it.n: it for it in plan.anexos if it.n is not None}
    for n, xs in sorted(por_n.items()):
        it = items_plan.get(n)
        if it is not None and n not in (0,):
            esperado = ns.nombre_someter(it)
            if any(_norm(x.nombre).strip() != _norm(esperado).strip() for x in xs) and len(xs) == 1:
                h("A", "A2", NOTA, f"Ítem {n}: el nombre no es el habitual de Tree", f"«{xs[0].nombre}» (lo habitual: «{esperado}»).", item=n, archivo=xs[0].nombre)
    # abrir los PDF (en paralelo el OCR)
    trabajos = []
    for k, x in enumerate(pdfs):
        if progreso:
            progreso(k, len(pdfs) * 2, f"Abriendo {x.nombre}")
        _estudiar_pdf(x)
        if x.error:
            h("A", "A4", MAL, "El PDF no se puede abrir", f"«{x.nombre}»: {x.error}", item=x.n, archivo=x.nombre, como="Vuelve a exportar el PDF (sin contraseña).")
            continue
        x.info = ncv.leer_pdf(x.datos)
        trabajo = None
        if usar_ocr and x.info and not x.info.error:
            trabajo = ns._ocr_muestra(x.datos, x.info, MAX_OCR_CVL if x.n == ITEM_CVL else MAX_OCR_OTROS, extremos=True)
        trabajos.append((x, trabajo))
    for k, (x, trabajo) in enumerate(trabajos):
        if progreso:
            progreso(len(pdfs) + k, len(pdfs) * 2, f"Leyendo {x.nombre}")
        if trabajo is not None:
            ncv.completar_ocr(x.info, trabajo)
        _idiomas_de(x)
    for x in pdfs:
        if x.error:
            continue
        if x.mb > LIMITE_MAX_MB:
            h("A", "A5", MAL, "El archivo pesa demasiado", f"«{x.nombre}» pesa {x.mb:.1f} MB (el máximo es {LIMITE_MAX_MB} MB por requisito).", item=x.n, archivo=x.nombre,
              como="Comprímelo o pídelo en «campos múltiples» de la Oficina Virtual.")
        elif x.mb > LIMITE_MB:
            h("A", "A5", REV, "El archivo pesa más de 10 MB", f"«{x.nombre}» pesa {x.mb:.1f} MB. La Oficina Virtual admite 10 MB por campo (hasta 20 MB por requisito si se solicita; más, en campos múltiples).",
              item=x.n, archivo=x.nombre, como="Comprímelo, o solicita el aumento del límite o sube el ítem en campos múltiples.")
        if x.enlaces:
            h("A", "A6", MAL, "El PDF tiene hipervínculos", f"«{x.nombre}» tiene {x.enlaces} hipervínculo(s). La Oficina Virtual no admite PDF con hipervínculos.", item=x.n, archivo=x.nombre,
              como="Rearma la carpeta con la herramienta (quita los vínculos) o imprímelo de nuevo a PDF.")
        if x.activo:
            h("A", "A7", REV, "El PDF trae contenido activo", f"«{x.nombre}» trae {', '.join(sorted(set(x.activo)))}.", item=x.n, archivo=x.nombre, como="Imprímelo de nuevo a PDF para quitarlo.")
        if x.en_blanco:
            h("A", "A8", REV, "Hay páginas en blanco", f"«{x.nombre}»: {_paginas_txt(x.en_blanco[0], x.en_blanco[0]) if len(x.en_blanco) == 1 else 'páginas ' + ', '.join(map(str, x.en_blanco[:10]))} sin contenido.",
              item=x.n, archivo=x.nombre, como="Quita las páginas en blanco (y vuelve a foliar).")
    buenos = [x for x in pdfs if not x.error]
    if buenos and not any(h_.grupo == "A" and h_.estado in (MAL, REV) for h_ in H):
        h("A", "A9", OK, "Archivos", f"{len(buenos)} PDF abren, sin clave, sin hipervínculos, sin contenido activo, sin páginas en blanco y de menos de {LIMITE_MB} MB.")

    # ------------------------------------------------------------------ B. completitud
    por_item = {n: xs[0] for n, xs in por_n.items() if xs}
    exencion = any(it.clave == ns.SIGLA_EXENCION and it.aplica for it in plan.anexos)
    for it in plan.anexos:
        if it.n is None or it.clave in ns.SIN_DOCUMENTO_REQUERIDO:
            continue
        tiene = it.n in por_item
        if it.estado == nt.NA or (it.estado == nt.COND and it.aplica is False):
            if tiene:
                h("B", "B3", REV, f"Ítem {it.n}: hay un PDF pero el ítem no aplica", f"{it.titulo}. {it.condicion}", item=it.n, archivo=por_item[it.n].nombre,
                  como="Sácalo de SOMETER, o cambia el dato del trámite si sí aplica.")
        elif it.estado == nt.COND and it.aplica is None:
            h("B", "B2", REV, f"Ítem {it.n}: falta definir si aplica", f"{it.titulo}. {it.condicion}", item=it.n, archivo=por_item[it.n].nombre if tiene else "",
              como="Define el dato en el trámite (riesgo, implantable…).")
        elif not tiene:
            h("B", "B1", MAL, f"Falta el ítem {it.n}", it.titulo, item=it.n, como=f"Agrega «{ns.nombre_someter(it)}».")
        else:
            h("B", "B1", OK, f"Ítem {it.n}", it.titulo, item=it.n, archivo=por_item[it.n].nombre)
    if 3 in por_n:
        h("B", "B7", REV, "Hay un archivo de pago", f"«{por_n[3][0].nombre}»: desde el 30-nov-2026 se radica primero y se paga después; el comprobante de pago no va en SOMETER.", item=3,
          archivo=por_n[3][0].nombre, como="Sácalo de la carpeta.")
    xl = excels[0] if excels else None
    if form_bytes is None:
        h("B", "B4", MAL, "Falta el Excel del formulario", "SOMETER lleva el formulario único (ASS-RSA-FM007) en Excel.", item=1, como="Copia el Excel del formulario a la carpeta («3. FORMULARIO UNICO.xlsx»).")
    else:
        h("B", "B4", OK, "Excel del formulario", xl.nombre if xl else "Formulario recibido.", item=1, archivo=xl.nombre if xl else "")
    if 1 not in por_n:
        h("B", "B5", REV, "Falta el PDF del formulario firmado", "El ítem 1 va en PDF (el formulario impreso y firmado, con la columna FOLIO diligenciada).", item=1,
          como="Imprime el formulario a PDF, fírmalo y agrégalo como «1. FORMULARIO UNICO.pdf».")
    elif "formulario_firmas" in ctx:                                           # las firmas son un dibujo: no se comprueban por el texto; las confirma la persona al mirar el PDF
        x1 = por_n[1][0]
        if ctx.get("formulario_firmas"):
            quien = str(ctx.get("formulario_firmas_por") or "")
            h("B", "B6", OK, "Formulario firmado", (f"Lo confirmó {quien}: " if quien else "Confirmado: ") + "lleva las firmas del director técnico y del representante legal o apoderado.",
              item=1, archivo=x1.nombre)
        else:
            digital = sum(len(t or "") for t in x1.crudo) / max(x1.n_paginas, 1) > 400                          # texto digital en todas las hojas: parece el PDF exportado del Excel, no el escaneo firmado
            h("B", "B6", REV, "Falta confirmar que el formulario lleva las firmas",
              "El formulario único va firmado por el director técnico y por el representante legal o apoderado. Las firmas son un dibujo: no se pueden comprobar por el texto."
              + (" Este PDF trae texto digital en todas sus hojas: parece el PDF exportado del Excel y no el escaneo con las firmas." if digital else ""),
              item=1, archivo=x1.nombre, como="Mira el PDF del formulario (paso ②, «Formulario único») y marca que lleva las firmas; si no las lleva, fírmalo, escanéalo y súbelo de nuevo.")
    if exencion:
        x6 = por_item.get(ITEM_ERL)
        if x6 is not None and not x6.error:
            desde = 2 if x6.separadora else 1                                  # la hoja separadora nombra el anexo («Existencia y representación legal»): no es la cámara
            txt = [_norm(t) for t in _texto_paginas(x6, desde, x6.n_paginas)]
            def donde(pat, hasta=None):
                return next((i for i, t in enumerate(txt[:hasta]) if re.search(pat, t)), None)
            # la cámara empieza donde está su encabezado propio; una carta que solo la nombra («inscrita en la Cámara de Comercio…») no cuenta
            camara = donde(r"certificado de (existencia y representacion|matricula mercantil)|codigo (de )?verificacion|sede virtual")
            patrones = {"carta del contador": r"contador", "cédula": r"cedula|identificacion personal", "tarjeta profesional": r"tarjeta profesional|junta central de contadores"}
            pos = {k: donde(v, camara) for k, v in patrones.items()}          # los tres documentos se buscan ANTES de la cámara (si se la encuentra)
            faltan = [k for k, v in pos.items() if v is None]
            if faltan:
                h("B", "B6", REV, "Exención de tarifa: no encontré todos los documentos en el ítem 6" + (", antes de la cámara" if camara is not None else ""),
                  "Faltan (según el texto" + (", antes de la cámara" if camara is not None else "") + "): " + ", ".join(faltan) +
                  ". Con la exención van tres documentos: carta del contador, cédula y tarjeta profesional, y después la cámara de comercio.", item=ITEM_ERL, archivo=x6.nombre,
                  como="Revísalo: si son imágenes sin texto, confirma a ojo; si están después de la cámara, ponlos antes.")
            else:
                h("B", "B6", OK, "Exención de tarifa", "Están la carta del contador, la cédula y la tarjeta profesional, antes de la cámara de comercio.", item=ITEM_ERL, archivo=x6.nombre)

    # ---- la declaración de manuales (suelta, «0.»): el portal la pide al someter un registro nuevo de riesgo I y IIa; en equipos biomédicos es el ítem 15 y se revisa arriba como cualquier ítem
    it_man = next((it for it in plan.anexos if it.clave == ns.SIGLA_MANUALES), None)
    if it_man is not None:
        mans = [x for x in por_n.get(0, []) if re.search(r"\bmanuales?\b", _norm(x.nombre))]
        if it_man.estado == nt.NA or (it_man.estado == nt.COND and it_man.aplica is False):
            if mans:
                h("B", "B8", NOTA, "Hay una declaración de manuales y el portal la pide solo para riesgo I y IIa", f"«{mans[0].nombre}». {it_man.condicion}", item=0, archivo=mans[0].nombre)
        elif not mans:
            if it_man.aplica is None:
                h("B", "B8", REV, "Declaración de manuales: falta definir el riesgo", it_man.condicion, item=0, como="Elige el riesgo en el paso ①.")
            else:
                h("B", "B8", MAL, "Falta la declaración de manuales de operación y mantenimiento",
                  "El portal la exige como documento obligatorio al someter un registro nuevo de riesgo I y IIa (PDF, máx. 10 MB), aunque el formulario de dispositivos médicos no la pida: "
                  "carta del cliente que declare que posee manuales de operación y mantenimiento en idioma castellano y que los entrega al usuario, firmada por el representante legal.",
                  item=0, como=f"Agrega «{ns.NOMBRE_SOMETER_MANUALES}.pdf» (la carta con el membrete del cliente, firmada).")
        else:
            x8 = mans[0]
            if len(mans) > 1:
                h("B", "B8", REV, f"Hay {len(mans)} declaraciones de manuales", "A SOMETER solo debe ir la firmada: " + ", ".join(f"«{m.nombre}»" for m in mans), item=0, archivo=x8.nombre,
                  como="Deja una sola (la firmada).")
            if x8.error:
                pass                                                          # ya salió como «el PDF no se puede abrir»
            else:
                t8 = _norm(" ".join(_texto_paginas(x8, 1, x8.n_paginas)))
                if not t8.strip():
                    h("B", "B8", REV, "Declaración de manuales: no pude leer el texto", "Es una imagen sin texto: confirma a ojo que declara que posee manuales de operación y mantenimiento en castellano y que los entrega al usuario.",
                      item=0, archivo=x8.nombre)
                else:
                    faltan8 = [k for k, pat in (("manuales de operación y mantenimiento", r"manuales? de operacion y mantenimiento"), ("idioma castellano", r"castellano|espanol"),
                                                ("la entrega al usuario", r"entreg\w*[^.]{0,80}usuario|usuario[^.]{0,80}entreg\w*")) if not re.search(pat, t8)]
                    if faltan8:
                        h("B", "B8", REV, "Declaración de manuales: no encontré en el texto " + ", ".join(faltan8),
                          "La declaración debe afirmar que posee manuales de operación y mantenimiento en idioma castellano y que los entrega al usuario.", item=0, archivo=x8.nombre,
                          como="Revisa la carta.")
                    else:
                        h("B", "B8", OK, "Declaración de manuales", "Dice que posee manuales de operación y mantenimiento en castellano y que los entrega al usuario.", item=0, archivo=x8.nombre)
                if "manuales_firmada" in ctx:                                 # la firma es un dibujo: la confirma la persona al mirar el PDF
                    if ctx.get("manuales_firmada"):
                        quien = str(ctx.get("manuales_firmada_por") or "")
                        h("B", "B8", OK, "Declaración de manuales firmada", (f"Lo confirmó {quien}: " if quien else "Confirmado: ") + "lleva la firma del representante legal.", item=0, archivo=x8.nombre)
                    else:
                        h("B", "B8", REV, "Falta confirmar que la declaración de manuales lleva la firma del representante legal",
                          "La carta va firmada por el representante legal; la firma es un dibujo y no se comprueba por el texto.", item=0, archivo=x8.nombre,
                          como="Mira el PDF (paso ②, «Declaración de manuales») y marca que lleva la firma; si no la lleva, fírmala, escanéala y súbela de nuevo.")

    # ------------------------------------------------------------------ C. folios
    rangos: Dict[int, Tuple[int, int]] = {}
    for n, x in sorted(por_item.items()):
        if x.error or n == 0:
            continue
        leidos = [f for f in x.folios if f is not None]
        if len(leidos) < max(1, int(0.9 * x.n_paginas)):
            h("C", "C1", REV, f"Ítem {n}: no pude leer los folios", f"«{x.nombre}»: solo encontré el folio de {len(leidos)} de {x.n_paginas} páginas (¿están foliadas?).", item=n, archivo=x.nombre,
              como="Folia el dossier con la herramienta (el número va en una esquina de cada página).")
            continue
        malos = [i + 1 for i in range(1, x.n_paginas) if x.folios[i] is None or x.folios[i - 1] is None or x.folios[i] != x.folios[i - 1] + 1]
        if malos:
            h("C", "C1", MAL, f"Ítem {n}: los folios no son consecutivos", f"«{x.nombre}»: saltos en la(s) página(s) {', '.join(map(str, malos[:8]))} (folios: {', '.join(str(x.folios[i - 1]) for i in malos[:4])}…).", item=n,
              archivo=x.nombre, como="Vuelve a foliar el dossier completo y rearma SOMETER.")
        else:
            rangos[n] = (x.folios[0], x.folios[-1])
    ordenados = sorted(rangos.items())
    previo = None
    huecos = []
    for n, (a, b) in ordenados:
        if previo is not None and a != previo[1] + 1:
            huecos.append(f"ítem {previo[0]} termina en {previo[1]} y el {n} empieza en {a}")
        previo = (n, b)
    if huecos:
        h("C", "C2", REV, "Los folios no siguen entre un ítem y el siguiente", "; ".join(huecos[:6]) + ".", como="Si faltan o sobran hojas, vuelve a foliar. Si el ítem que falta no aplica, verifica el formulario.")
    elif ordenados:
        h("C", "C2", OK, "Folios", f"Consecutivos dentro de cada PDF y entre los {len(ordenados)} PDF (del {ordenados[0][1][0]} al {ordenados[-1][1][1]}).")
    if form_bytes is not None and rangos:
        folios_form, hoja, err = leer_folios_formulario(form_bytes, plan.hoja)
        if err:
            h("C", "C3", NOTA, "No pude leer la columna FOLIO del formulario", err)
        else:
            difs, sin_llenar = [], []
            for n, (a, b) in sorted(rangos.items()):
                if n == 1 or n not in folios_form:
                    continue
                txt = folios_form[n]
                r = _rango(txt)
                if not txt:
                    sin_llenar.append(n)
                elif r is None:
                    difs.append(f"ítem {n}: el formulario dice «{txt}» y no lo pude leer (el PDF tiene {a}–{b})")
                elif r != (a, b):
                    difs.append(f"ítem {n}: el formulario dice {r[0]}–{r[1]} y el PDF tiene {a}–{b}")
            sobran = [n for n, txt in folios_form.items() if txt and _rango(txt) and n not in rangos and n not in (1,)]
            for n in sobran:
                difs.append(f"ítem {n}: el formulario trae folios ({folios_form[n]}) pero no hay PDF")
            if difs:
                h("C", "C3", MAL, "Los folios del formulario no coinciden con los PDF", "; ".join(difs[:8]) + ".", como="Copia a la columna FOLIO los rangos del «Plan de folios» y vuelve a imprimir el formulario firmado.")
            if sin_llenar:
                h("C", "C3", REV, "La columna FOLIO del formulario está vacía en algunos ítems", "Ítems: " + ", ".join(map(str, sin_llenar)) + ".",
                  como="Copia a la columna FOLIO los rangos del «Plan de folios».")
            if not difs and not sin_llenar:
                h("C", "C3", OK, "Folios del formulario", f"La columna FOLIO de la hoja «{hoja.strip()}» coincide con los PDF.")

    # ------------------------------------------------------------------ D. idiomas y traducciones
    traducciones_activo = ctx.get("traducciones_activo") is not False
    sin_traducir_items = set(ctx.get("sin_traducir_items") or [])
    firma_confirmada = bool(ctx.get("firma_confirmada"))
    aud.firma_confirmada = firma_confirmada
    aud.firma_confirmada_por = str(ctx.get("firma_confirmada_por") or "")
    traducidos_ok = 0
    if not traducciones_activo:
        h("D", "D0", REV, "Idiomas y traducciones sin revisar", "El agente «Idiomas y traducción oficial» está apagado en tu cuenta: no se revisó el idioma de los documentos ni la traducción oficial del CVL.",
          como="Enciéndelo en «🤖 Equipo de agentes» y vuelve a auditar, o revisa esto a mano.")
    for n, x in (sorted(por_item.items()) if traducciones_activo else []):
        if x.error or n == 0 or n == 1:
            continue
        bl = _bloques(x)
        pares, sin = _pares(bl, x.inicios_doc)
        sin_idioma = sum(b["desconocidas"] for b in bl)
        it = items_plan.get(n)
        exento = it is not None and it.clave in ns.NO_SE_TRADUCEN
        for b in sin:
            idiomas = ", ".join(sorted(ni.NOMBRES.get(c, c).lower() for c in b["codigos"] if c)) or "otro idioma"
            if exento:
                h("D", "D1", NOTA, f"Ítem {n}: páginas en {idiomas} sin traducción", f"«{x.nombre}», {_paginas_txt(b['ini'], b['fin'])}. Las etiquetas del fabricante extranjero se aceptan como vienen del país de origen (Guía de etiquetado del INVIMA).",
                  item=n, archivo=x.nombre)
            elif n in sin_traducir_items:
                h("D", "D1", REV, f"Ítem {n}: sin traducción por decisión tuya", f"«{x.nombre}», {_paginas_txt(b['ini'], b['fin'])} ({idiomas}). Lo dejaste sin traducir a propósito.", item=n, archivo=x.nombre,
                  como="Confirma que el INVIMA lo acepta sin traducción.")
            elif b.get("tras_espanol"):
                h("D", "D1", REV, f"Ítem {n}: ¿documento bilingüe o falta la traducción?", f"«{x.nombre}»: {_estan_en(b['ini'], b['fin'], idiomas)}, después de páginas en español, y no las sigue "
                  "ninguna traducción. Si es el mismo documento escrito en los dos idiomas (una carta bilingüe), está bien.", item=n, archivo=x.nombre,
                  como="Mira esas páginas: si el español es la traducción de ese mismo texto, no falta nada; si no, sube la traducción y rearma el ítem.")
            elif b["cola_desconocida"] > 0:
                c0 = b["fin"] - b["cola_desconocida"] + 1
                h("D", "D1", REV, f"Ítem {n}: no pude comprobar la traducción", f"«{x.nombre}»: {_estan_en(b['ini'], c0 - 1, idiomas) if c0 - 1 >= b['ini'] else 'el documento está en ' + idiomas}, y {_paginas_txt(c0, b['fin'])} "
                  "no tienen texto legible (¿es la traducción, escaneada?).", item=n, archivo=x.nombre, como="Mira esas páginas: si son la traducción al español, está bien; si no, falta.")
            else:
                h("D", "D1", MAL, f"Ítem {n}: falta la traducción al español", f"«{x.nombre}»: {_estan_en(b['ini'], b['fin'], idiomas)} y no la sigue ninguna traducción al español.",
                  item=n, archivo=x.nombre, como="Sube la traducción y rearma el ítem (cada documento va seguido de su traducción).")
        pendientes = []                                                            # (parte, original, traducción, resultado): se escriben después de mirarlas todas
        for k, (e, t) in enumerate(pares):
            ne, nt_ = e["fin"] - e["ini"] + 1, t["fin"] - t["ini"] + 1
            if abs(ne - nt_) > ntr.TOLERANCIA_PAGINAS and n not in (ITEM_CVL,):
                h("D", "D2", REV, f"Ítem {n}: la traducción no tiene las páginas del original", f"«{x.nombre}»: original {_paginas_txt(e['ini'], e['fin'])} ({ne}) y traducción {_paginas_txt(t['ini'], t['fin'])} ({nt_}).",
                  item=n, archivo=x.nombre, como="La traducción debe llevar lo mismo que el original (misma información, orden y diseño).")
            else:
                traducidos_ok += 1
            if n in MOSTRAR_CRITERIOS:
                exigente = n == ITEM_CVL
                orig_txt, trad_txt = _texto_paginas(x, e["ini"], e["fin"]), _texto_paginas(x, t["ini"], t["fin"])
                orc = x.info.es_ocr if x.info else (lambda i: False)
                orig_ocr = any(orc(i) for i in range(e["ini"], e["fin"] + 1))
                revisar = lambda textos, con_ocr: ntr.revisar_traduccion(textos, orig_txt, original_ocr=orig_ocr, traduccion_ocr=con_ocr,       # noqa: E731
                                                                         idiomas_original=sorted(c for c in e["codigos"] if c),
                                                                         firma_confirmada=firma_confirmada if exigente else False, exigente=exigente)
                res = revisar(trad_txt, any(orc(i) for i in range(t["ini"], t["fin"] + 1)))
                if usar_ocr and n in (ITEM_CVL, ITEM_PODER, ITEM_ERL) and not (res.designacion.pagina and res.numero.pagina):
                    # el texto del PDF no trae la constancia (o no su número): el traductor suele firmar con una imagen (nombre, «Traductor e Intérprete Oficial», n.º de certificado)
                    # puesta sobre una hoja que sí tiene texto; se lee esa imagen con OCR antes de decir que falta
                    extra = _texto_de_imagenes(x, t["ini"], t["fin"])
                    if extra:
                        trad_txt = [(txt + "\n" + extra[t["ini"] + k]) if (t["ini"] + k) in extra else txt for k, txt in enumerate(trad_txt)]
                        res = revisar(trad_txt, True)
                pendientes.append((k, e, t, res))
        # Un CVL no siempre es una sola parte: también van una carta anexa («Declaración del nombre»), la lista de productos o la apostilla. Si alguna parte ya trae la constancia
        # del traductor oficial, a las demás se les pide mirarlo pero no se les da por «no cumple»; si ninguna la trae, sigue siendo «no cumple».
        def _constancia_ok(r):
            return any(c.n == 2 and c.estado == ntr.OK for c in r.criterios)

        for (k, e, t, res) in pendientes:
            etiqueta = NOMBRE_DOC.get(n, f"ítem {n}")
            nombre_trad = etiqueta + (f" {k + 1}" if len(pares) > 1 else "")
            if n in (ITEM_CVL, ITEM_PODER, ITEM_ERL):
                aud.traducciones.append({"archivo": x.nombre, "item": n, "nombre": nombre_trad, "resultado": res, "paginas": {"original": (e["ini"], e["fin"]), "traduccion": (t["ini"], t["fin"])},
                                         "pagina_constancia": (t["ini"] + res.pagina_constancia - 1) if res.pagina_constancia else None,
                                         "paginas_a_mirar": [t["ini"] + p - 1 for p in res.paginas_a_mirar]})
            for c in res.criterios:
                if c.n not in MOSTRAR_CRITERIOS[n] or c.estado == ntr.NA:
                    continue
                est = {ntr.OK: OK, ntr.MAL: MAL, ntr.REV: REV}.get(c.estado, NOTA)
                detalle = c.detalle
                if n == ITEM_CVL and c.n == 2 and est == MAL and any(_constancia_ok(r2) for (k2, _, _, r2) in pendientes if k2 != k):
                    est = REV
                    detalle += (f" (Páginas {e['ini']}–{t['fin']}.) Otra parte del CVL sí trae la constancia del traductor oficial: si estas páginas son una carta anexa, la lista de productos o la apostilla, "
                                "está bien; si son otro CVL, necesita la suya.")
                oficial = n in (ITEM_CVL, ITEM_PODER, ITEM_ERL)
                titulo = (f"Traducción oficial del {nombre_trad}: " if oficial else f"Traducción de «{nombre_trad}»: ") + c.nombre[0].lower() + c.nombre[1:]
                como = ""
                if c.n == 2 and est == MAL:
                    como = "La traducción del CVL debe hacerla un traductor oficial y llevar su constancia (nombre, firma, sello y número de resolución o de certificado de idoneidad)."
                elif c.n == 2 and est == REV and oficial:
                    como = "Si este documento viene del exterior, el INVIMA pide traducción oficial (Concepto 174 de 2023): verifica que la constancia del traductor esté."
                elif c.n == 4 and est == REV:
                    como = "Mira la hoja de la constancia (se muestra abajo) y confirma que lleva la firma y el sello del traductor oficial."
                elif c.n == 3 and est == REV:
                    como = "Verifica en el sello el número de resolución o de certificado de idoneidad."
                h("D", f"D3.{c.n}" if n == ITEM_CVL else f"D4.{n}.{c.n}", est, titulo, detalle, item=n, archivo=x.nombre, como=como,
                  clave="firma_cvl" if (n == ITEM_CVL and c.n == 4) else "")
        total_paginas = x.n_paginas - (1 if x.separadora else 0)
        if not exento and total_paginas > 0 and sin_idioma >= max(1, total_paginas // 2):
            h("D", "D5", REV, f"Ítem {n}: no pude saber el idioma de {sin_idioma} página(s)", f"«{x.nombre}»: {sin_idioma} de {total_paginas} páginas no tienen texto legible (¿escaneos o imágenes?): no pude comprobar si están en español o si llevan traducción.",
              item=n, archivo=x.nombre, como="Confirma a ojo que están en español o que van con su traducción.")
    if traducciones_activo and not any(h_.grupo == "D" and h_.estado in (MAL, REV) for h_ in H) and buenos:
        h("D", "D1", OK, "Idiomas y traducciones", "Todo lo que está en otro idioma tiene su traducción al español.")
    if traducciones_activo and not any(t_["item"] == ITEM_CVL for t_ in aud.traducciones):
        x4 = por_item.get(ITEM_CVL)
        if x4 is not None and not x4.error:
            bl = _bloques(x4)
            if not any(b["tipo"] == "ext" for b in bl):
                h("D", "D3.0", REV, "CVL: no encontré páginas en otro idioma", f"«{x4.nombre}» parece estar solo en español (o sin texto legible). Un CVL del exterior va con su original y su traducción oficial.",
                  item=ITEM_CVL, archivo=x4.nombre, como="Confirma que el original del CVL (con su apostilla) está en el PDF, seguido de la traducción oficial.")

    # ------------------------------------------------------------------ E. revisiones de los agentes
    revs = ctx.get("revisiones")
    if revs:
        for n, lst in sorted(revs.items()):
            for r in lst:
                v = str(r.get("veredicto") or "").upper()
                if v == "NO SIRVE":
                    h("E", "E1", MAL, f"Ítem {n}: un agente dijo NO SIRVE", f"«{r.get('nombre', '')}» no pasó la revisión.", item=n, como="Corrige el documento o pídelo de nuevo.")
                elif v != "SIRVE":
                    h("E", "E1", REV, f"Ítem {n}: sin revisión completa", f"«{r.get('nombre', '')}»: {v.lower() or 'sin revisar'}.", item=n, como="Revísalo en la Mesa de trámite o márcalo como revisado.")
        if not any(h_.grupo == "E" and h_.estado in (MAL, REV) for h_ in H):
            h("E", "E1", OK, "Revisiones de los agentes", "Todos los documentos revisados dicen SIRVE.")
    else:
        h("E", "E0", NOTA, "No se cruzó con la Mesa de trámite", "Esta auditoría no recibió las revisiones de los agentes; úsala junto con la Mesa.")

    # ------------------------------------------------------------------ F. coherencia (referencias)
    refs = nr.parsear(ctx.get("referencias") or "")
    if refs:
        for n, politica, nombre in ((ITEM_CVL, "estricta", "CVL"), (8, "estricta", "descripción del dispositivo"), (ITEM_AUT, "revisar", "autorización del fabricante"),
                                    (ITEM_DECL, "revisar", "declaración de conformidad")):
            x = por_item.get(n)
            if x is None or x.error or x.info is None:
                continue
            cob = nr.cobertura(refs, x.info)
            c = nr.criterio(n, f"Referencias del trámite en el ítem {n}", cob, politica, f"el ítem {n} ({nombre})")
            est = {ncv.OK: OK, ncv.MAL: MAL, ncv.REV: REV}.get(c.estado, NOTA)
            h("F", f"F{n}", est, f"Referencias en el ítem {n} ({nombre})", c.detalle, item=n, archivo=x.nombre,
              como="" if est == OK else "Revisa qué referencias faltan: o se sacan del trámite o se corrige el documento.")
    else:
        h("F", "F0", NOTA, "Sin lista de referencias", "No se pasó la lista de referencias del trámite: no se cruzó con el CVL ni con la descripción.")

    # ------------------------------------------------------------------ la tabla de archivos y el veredicto
    for x in lista:
        fila = {"Archivo": x.nombre, "Ítem": x.n if x.n is not None else "", "Tipo": x.ext.upper(), "Tamaño (MB)": round(x.mb, 2), "Páginas": x.n_paginas or ""}
        if x.folios and not x.error:
            leidos = [f for f in x.folios if f is not None]
            fila["Folios"] = f"{leidos[0]} – {leidos[-1]}" if leidos else ""
        bl = _bloques(x) if (x.ext == "pdf" and not x.error) else []
        fila["Idiomas"] = ", ".join(sorted({ni.NOMBRES.get(c, c) for b in bl for c in b["codigos"] if c})) if bl else ""
        aud.archivos.append(fila)
    aud.veredicto = _veredicto(H)
    return aud


def _veredicto(hallazgos: List[Hallazgo]) -> str:
    if any(h.estado == MAL for h in hallazgos):
        return NO_RADICAR
    if any(h.estado == REV for h in hallazgos):
        return REVISAR_ANTES
    return LISTO


def confirmar_firma(aud: Auditoria, confirmada: bool, quien: str = "") -> Auditoria:
    """La persona miró la hoja de la constancia y confirma (o retira la confirmación de) que lleva la firma y el sello del traductor oficial.
    Solo cambia ese criterio y el veredicto; no vuelve a leer los PDF. Si el texto no traía ninguna constancia de traductor oficial sigue siendo «no cumple»."""
    aud.firma_confirmada = bool(confirmada)
    aud.firma_confirmada_por = quien if confirmada else ""
    for h in aud.hallazgos:
        if h.clave == "firma_cvl":
            if confirmada:
                h.estado = OK
                h.detalle = f"Confirmado por {quien or 'la persona que revisó'}: la hoja del traductor oficial lleva su firma y su sello."
                h.como_arreglar = ""
            else:
                h.estado = REV
                h.detalle = "La firma y el sello son un dibujo: no se pueden comprobar por el texto. Mira la hoja de la constancia del traductor y confírmalo."
                h.como_arreglar = "Mira la hoja de la constancia y confirma que lleva la firma y el sello del traductor oficial."
    for t in aud.traducciones:
        if t["item"] == ITEM_CVL:
            r = t["resultado"]
            r.firma_confirmada = bool(confirmada)
            for c in r.criterios:
                if c.n == 4:
                    c.estado = ntr.OK if confirmada else ntr.REV
            estados = [c.estado for c in r.criterios]
            r.veredicto = ntr.NO_SIRVE if ntr.MAL in estados else ntr.REVISAR if ntr.REV in estados else ntr.SIRVE
    aud.veredicto = _veredicto(aud.hallazgos)
    return aud


def auditoria_a_excel(aud: Auditoria) -> bytes:
    import pandas as pd
    out = io.BytesIO()
    filas = [{"Grupo": GRUPOS.get(h.grupo, h.grupo), "Código": h.codigo, "Estado": f"{ICONO.get(h.estado, '')} {h.estado}", "Ítem": h.item if h.item is not None else "", "Archivo": h.archivo,
              "Qué se revisó": h.titulo, "Detalle": h.detalle, "Cómo arreglarlo": h.como_arreglar} for h in aud.hallazgos]
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        c = aud.conteo()
        pd.DataFrame([{"Veredicto": aud.veredicto, "Cumple": c[OK], "No cumple": c[MAL], "Por revisar": c[REV], "Notas": c[NOTA],
                       "Firma del traductor confirmada por": aud.firma_confirmada_por or ("—" if not aud.firma_confirmada else "")}]).to_excel(xw, sheet_name="Resumen", index=False)
        pd.DataFrame(filas).to_excel(xw, sheet_name="Hallazgos", index=False)
        pd.DataFrame(aud.archivos).to_excel(xw, sheet_name="Archivos", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ancho = max(len(str(x.value)) if x.value is not None else 0 for x in col[:80])
                ws.column_dimensions[col[0].column_letter].width = min(max(ancho + 2, 10), 80)
    return out.getvalue()

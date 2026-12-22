# -*- coding: utf-8 -*-
"""
nexus_invima.py — Plantilla de atributos de INVIMA (estándar semántico, hoja «Atributos»), sin Streamlit.

Qué hace:
  * analizar_plantilla(bytes)      -> reconoce una plantilla de INVIMA (v4.x, «Adicionar información», etc.) por los NOMBRES de sus
                                      columnas (no por posición) y lee de ella las listas desplegables permitidas.
  * llenar_plantilla(bytes|None, filas) -> escribe las filas en la plantilla CONSERVANDO todo lo demás (estilos, tabla, listas
                                      desplegables, hoja oculta «Listas»). Si no se da plantilla usa la base incluida aquí.
  * generar_plantilla_base(n)      -> plantilla limpia equivalente a la v4.2 (sin datos de terceros), con sus mismas listas.
  * leer_filas(bytes)              -> lee un archivo ya diligenciado (para auditarlo o para traerlo a la tabla de trabajo).

Reglas que se respetan:
  * Los códigos (UDI-DI, referencias) se escriben SIEMPRE como texto: no pierden ceros a la izquierda ni pasan a notación científica.
  * Nunca se deduce ni se corrige un código: lo único que se normaliza es la ortografía de los valores de las listas desplegables
    (p. ej. «gs1» -> «GS1», «unidad» -> «Unidad »), y solo cuando coincide con uno oficial.
  * Se edita el XML de la hoja directamente (no con openpyxl) porque openpyxl pierde las listas desplegables que referencian otra hoja.
"""
from __future__ import annotations

VERSION = "2.0"

import copy
import datetime
import hashlib
import html
import io
import re
import unicodedata
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _esc

# ----------------------------------------------------------------------------------------
# Definición de campos (orden y encabezados oficiales de la plantilla v4.2)
# ----------------------------------------------------------------------------------------
CAMPOS: List[Tuple[str, str]] = [
    ("ref", "Modelo o Referencia"),
    ("desc", "Descripción de la referencia"),
    ("empaque", "Empaque"),
    ("contenido", "Contenido"),
    ("unidad", "Unidad de medida"),
    ("di", "Código UDI-DI"),
    ("ag", "Agencia Emisora de código"),
    ("di1", "Código UDI-DI alterno 1"),
    ("ag1", "Agencia Emisora de código alterno 1"),
    ("di2", "Código UDI-DI alterno 2"),
    ("ag2", "Agencia Emisora de código alterno 2"),
    ("di3", "Código UDI-DI alterno 3"),
    ("ag3", "Agencia Emisora de código alterno 3"),
    ("gmdn", "Código GMDN"),
    ("alm", "Condición especial de almacenamiento"),
    ("cond_emp", "Condición especial de empaque"),
    ("desc_min", "Descripción Unidad Mínima de Consumo"),
    ("catalogo", "Catálogo Unidad Mínima"),
    ("otra", "¿Otra? ¿Cuál?"),
]
CLAVES = [c for c, _ in CAMPOS]
ENCABEZADO = dict(CAMPOS)
CAMPOS_TEXTO_CODIGO = ("ref", "di", "di1", "di2", "di3")           # siempre como texto
CAMPOS_AGENCIA = ("ag", "ag1", "ag2", "ag3")
CAMPOS_ALTERNOS = (("di1", "ag1"), ("di2", "ag2"), ("di3", "ag3"))
# Obligatorios según la plantilla (los demás son opcionales o condicionales)
OBLIGATORIOS = ("ref", "desc", "empaque", "contenido", "unidad", "di", "ag", "gmdn", "desc_min", "catalogo")

# Listas desplegables de la v4.2 (se usan en la plantilla base y como respaldo cuando una plantilla no trae las suyas)
AGENCIAS = ["GS1", "HIBCC", "IFA", "ICCBBA", "Ali Health (China)", "ZIIOT (China)"]
COND_EMPAQUE = ["esteril", "No esteril", "Ninguno", "Otro", "Al vacio"]
CATALOGO = ["Unidad ", "Prueba", "Otra"]
UNIDADES_MEDIDA = ["Miligramo(s)", "Centigramo(s)", "Gramo(s)", "Decagramo(s)", "Hectogramo(s)", "Kilogramo(s)", "Microlitro(s)",
                   "Mililitro(s)", "Centrilitro(s)", "Decilitro(s)", "Litro(s)", "Decalitro(s)", "Hectolitro(s)", "Kilolitro(s)",
                   "Metro(s) cúbico(s)", "Milímetro(s) Cúbico(s)", "Centímetro(s) Cúbico(s)", "Decímetro(s) Cúbico(s)",
                   "Milimetro(s)", "Centimetro(s)", "Metro(s)"]
CONTENEDORES = ["Ampolla(s)", "Anillo(s)", "Aplicador(es)", "Aplicador(es) pen", "Atomizador(es) (Spray)", "Balde(s)", "Bandeja(s)",
                "Banderola(s)", "Barra(s)", "Blíster(es)", "Bloque(s)", "Bolo(s)", "Bolsa(s)", "Bombo(s)", "Bote(s)", "Botella(s)",
                "Bulto(s)", "Caja(s)", "Cápsula(s)", "Carrete(s)", "Cartón(es)", "Cartuchera(s)", "Cartucho(s)", "Casete(s)",
                "Casquillo(s)", "Cilindro(s)", "Colector(es)", "Compresa(s)", "Cono(s)", "Contenedor(es)", "Copa(s)", "Cubeta(s)",
                "Cuchara medidora(s)", "Dial Pack(s)", "Disco(s)", "Dispensador(es)", "Display(s)", "Estuche(s)", "Foil(es)",
                "Frasco(s)", "Frasco(s) gotero(s)", "Funda(s)", "Galón(es)", "Gancho(s)", "Garrafa(s)", "Gota(s)", "Gotero(s)",
                "Gradilla(s)", "Granel o bulk", "Inserto(s)", "Inyector(es)", "Jarra(s)", "Jeringa(s)", "Jeringa(s) precargada(s)",
                "Jeringa(s) prellenada(s)", "Kit(s)", "Lámina(s)", "Lápiz(ces)", "Lata(s)", "Maletín(es)", "Oblea(s)", "Panel(es)",
                "Paquete(s)", "Parche(s)", "Pasta(s)", "Pastilla(s)", "Película(s)", "Pieza(s)", "Píldora(s)", "Placa(s)", "Plancha(s)",
                "Polvo(s)", "Portador(es)", "Pote(s)", "Prueba(s)", "Punta(s)", "Recuento(s)", "Rollo(s)", "Sachet(s)", "Set(s)",
                "Sistema(s)", "Sobre(s)", "Software", "Supositorio(s)", "Tableta(s)", "Tambor(es)", "Tampón(es)", "Tanque(s)",
                "Tarjeta(s)", "Tarro(s)", "Termo(s)", "Tira(s)", "Troche(s)", "Tubo(s)", "Unidad(es)", "Vaso(s)", "Vaso(s) Dewar",
                "Vial(es)"]
LISTAS_V42: Dict[str, List[str]] = {
    "empaque": CONTENEDORES,
    "unidad": UNIDADES_MEDIDA + CONTENEDORES,
    "ag": AGENCIAS, "ag1": AGENCIAS, "ag2": AGENCIAS, "ag3": AGENCIAS,
    "cond_emp": COND_EMPAQUE,
    "catalogo": CATALOGO,
}

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


# ----------------------------------------------------------------------------------------
# Utilidades de texto / columnas
# ----------------------------------------------------------------------------------------
def norm(t) -> str:
    """Minúsculas sin tildes ni signos: «¿Otra? ¿Cuál?» -> «otra cual»."""
    t = unicodedata.normalize("NFKD", str(t if t is not None else "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


_NORM_ENCABEZADO = {norm(h): c for c, h in CAMPOS}


def col_num(letra: str) -> int:
    n = 0
    for ch in letra.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def col_letra(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _limpiar_xml(t: str) -> str:
    """Quita caracteres que no son válidos en XML 1.0."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", t)


def _txt_xml(t) -> str:
    return _esc(_limpiar_xml(str(t)), {'"': "&quot;"})


def _desescapar(t: str) -> str:
    t = html.unescape(t)
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), t)


_RE_ATRIBUTO = re.compile(r'([\w:.\-]+)\s*=\s*(["\'])(.*?)\2', re.S)


def _attrs(tag: str) -> Dict[str, str]:
    return {m.group(1): (html.unescape(m.group(3)) if "&" in m.group(3) else m.group(3)) for m in _RE_ATRIBUTO.finditer(tag)}


def num_a_texto(v) -> str:
    """'61495' -> '61495'; '1E+3' -> '1000'; '2.50' -> '2.5'; sin notación científica."""
    t = str(v).strip()
    try:
        d = Decimal(t)
    except InvalidOperation:
        return t
    if d == d.to_integral_value():
        return format(d.quantize(Decimal(1)), "f")
    return format(d.normalize(), "f")


# ----------------------------------------------------------------------------------------
# Paquete xlsx (zip) — lectura de partes
# ----------------------------------------------------------------------------------------
def _abrir(b: bytes) -> List[Tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        return [(i.filename, z.read(i.filename)) for i in z.infolist()]


def _parte(pkg: List[Tuple[str, bytes]], nombre: str) -> Optional[bytes]:
    for n, d in pkg:
        if n == nombre:
            return d
    return None


def _txt(pkg, nombre: str) -> str:
    d = _parte(pkg, nombre)
    return d.decode("utf-8", errors="replace") if d is not None else ""


def _hojas(pkg) -> List[dict]:
    """[{nombre, estado, ruta}] resolviendo workbook.xml + sus relaciones."""
    wb = _txt(pkg, "xl/workbook.xml")
    rels = _txt(pkg, "xl/_rels/workbook.xml.rels")
    destinos = {}
    for m in re.finditer(r"<Relationship\b[^>]*>", rels):
        a = _attrs(m.group(0))
        if "Id" in a and "Target" in a:
            t = a["Target"]
            destinos[a["Id"]] = t.lstrip("/") if t.startswith("/") else "xl/" + t
    salida = []
    for m in re.finditer(r"<sheet\b[^>]*?/?>", wb):
        a = _attrs(m.group(0))
        rid = a.get("r:id") or next((v for k, v in a.items() if k.endswith(":id")), "")
        ruta = destinos.get(rid, "")
        ruta = re.sub(r"[^/]+/\.\./", "", ruta)
        salida.append({"nombre": a.get("name", ""), "estado": a.get("state", "visible"), "ruta": ruta})
    return salida


def _cadenas_compartidas(pkg) -> List[str]:
    sst = _txt(pkg, "xl/sharedStrings.xml")
    salida = []
    for si in re.findall(r"<si\b[^>]*?(?:/>|>.*?</si>)", sst, re.S):
        si = re.sub(r"<rPh\b.*?</rPh>", "", si, flags=re.S)
        salida.append(_desescapar("".join(re.findall(r"<t\b[^>]*?>(.*?)</t>", si, re.S))))
    return salida


_RE_FILA = re.compile(r"<row\b([^>]*?)(?:/>|>(.*?)</row>)", re.S)
_RE_CELDA = re.compile(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", re.S)


def _valor_celda(attrs: Dict[str, str], inner: str, compartidas: List[str]) -> str:
    if not inner:
        return ""
    t = attrs.get("t", "")
    if t == "inlineStr":
        return _desescapar("".join(re.findall(r"<t\b[^>]*?>(.*?)</t>", inner, re.S)))
    m = re.search(r"<v>(.*?)</v>", inner, re.S)
    if not m:
        return ""
    v = m.group(1)
    if t == "s":
        try:
            return compartidas[int(v)]
        except (ValueError, IndexError):
            return ""
    if t in ("str", "e"):
        return _desescapar(v)
    if t == "b":
        return "TRUE" if v.strip() == "1" else "FALSE"
    return num_a_texto(v)


def _filas_de_hoja(xml: str, compartidas: List[str]) -> Dict[int, Dict[str, str]]:
    """{fila: {letra_columna: valor_texto}} solo con celdas que tienen valor."""
    salida: Dict[int, Dict[str, str]] = {}
    i = xml.find("<sheetData")
    if i < 0:
        return salida
    for mf in _RE_FILA.finditer(xml, i):
        a = _attrs("<row " + mf.group(1))
        try:
            n = int(a.get("r", "0"))
        except ValueError:
            continue
        inner = mf.group(2) or ""
        if not inner or ("<v>" not in inner and "<is>" not in inner):
            continue
        celdas = {}
        for mc in _RE_CELDA.finditer(inner):
            if not mc.group(2):                       # celda vacía solo con estilo: no tiene valor que leer
                continue
            ca = _attrs("<c " + mc.group(1))
            ref = ca.get("r", "")
            letra = re.match(r"[A-Z]+", ref)
            if not letra:
                continue
            v = _valor_celda(ca, mc.group(2) or "", compartidas)
            if v != "":
                celdas[letra.group(0)] = v
        if celdas:
            salida[n] = celdas
    return salida


# ----------------------------------------------------------------------------------------
# Análisis de una plantilla
# ----------------------------------------------------------------------------------------
def _columnas_de_sqref(sqref: str) -> List[str]:
    letras = []
    for parte in sqref.split():
        for ref in parte.split(":"):
            m = re.match(r"([A-Z]+)\d*", ref)
            if m and m.group(1) not in letras:
                letras.append(m.group(1))
        m1, m2 = re.match(r"([A-Z]+)", parte.split(":")[0]), re.match(r"([A-Z]+)", parte.split(":")[-1])
        if m1 and m2 and m1.group(1) != m2.group(1):  # rango de varias columnas
            for n in range(col_num(m1.group(1)), col_num(m2.group(1)) + 1):
                if col_letra(n) not in letras:
                    letras.append(col_letra(n))
    return letras


def _valores_de_rango(formula: str, pkg, hojas: List[dict], compartidas: List[str], nombres_def: Dict[str, str]) -> List[str]:
    f = formula.strip()
    if f.startswith("="):
        f = f[1:]
    if f.startswith('"') and f.endswith('"'):                    # lista escrita en la propia validación
        return [x for x in f[1:-1].split(",")]
    if f in nombres_def:
        f = nombres_def[f]
    m = re.fullmatch(r"(?:'([^']+)'|([^!']+))!\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?", f)
    if not m:
        return []
    hoja = m.group(1) or m.group(2)
    h = next((x for x in hojas if x["nombre"] == hoja), None)
    if not h:
        return []
    celdas = _filas_de_hoja(_txt(pkg, h["ruta"]), compartidas)
    c1, r1 = m.group(3), int(m.group(4))
    c2, r2 = (m.group(5) or c1), int(m.group(6) or r1)
    salida = []
    for r in range(r1, r2 + 1):
        for cn in range(col_num(c1), col_num(c2) + 1):
            v = celdas.get(r, {}).get(col_letra(cn), "")
            if v != "":
                salida.append(v)
    return salida


def _validaciones_lista(xml_hoja: str) -> List[Tuple[str, str]]:
    """[(sqref, formula)] de las validaciones tipo lista (estándar y x14)."""
    out = []
    for m in re.finditer(r"<dataValidation\b([^>]*?)>(.*?)</dataValidation>", xml_hoja, re.S):
        a = _attrs("<x " + m.group(1))
        if a.get("type") == "list":
            f = re.search(r"<formula1>(.*?)</formula1>", m.group(2), re.S)
            if f and a.get("sqref"):
                out.append((a["sqref"], html.unescape(f.group(1))))
    for m in re.finditer(r"<x14:dataValidation\b([^>]*?)>(.*?)</x14:dataValidation>", xml_hoja, re.S):
        a = _attrs("<x " + m.group(1))
        if a.get("type") == "list":
            f = re.search(r"<xm:f>(.*?)</xm:f>", m.group(2), re.S)
            s = re.search(r"<xm:sqref>(.*?)</xm:sqref>", m.group(2), re.S)
            if f and s:
                out.append((html.unescape(s.group(1)), html.unescape(f.group(1))))
    return out


_CACHE_ANALISIS: Dict[str, dict] = {}
_RE_REGISTRO_TITULO = re.compile(r"(\d{4})\s*([A-Za-z]{2})\s*-\s*(\d{1,7})")


def _expediente_del_titulo(titulo: str) -> Optional[dict]:
    """Si el título de la hoja nombra un registro y/o un expediente («ADICIÓN DE INFORMACIÓN - Registro sanitario INVIMA
    2021DM-0007042-R1 - Expediente 20028541 …»), devuelve {registro, expediente}; si no, None."""
    t = str(titulo or "")
    mr = _RE_REGISTRO_TITULO.search(t)
    me = re.search(r"[Ee]xpediente\s*(?:No\.?|N[º°]|:)?\s*(\d{5,9})", t)
    if not (mr or me):
        return None
    return {"registro": f"{mr.group(1)}{mr.group(2).upper()}-{mr.group(3).zfill(7)}" if mr else "", "expediente": me.group(1) if me else ""}


def analizar_plantilla(b: bytes) -> dict:
    """Igual que _analizar_plantilla, pero recuerda el resultado de las últimas plantillas (la misma plantilla se analiza
    una vez por cada archivo que se genera y por cada auditoría: con la plantilla oficial grande eso eran muchos segundos)."""
    clave = hashlib.md5(b).hexdigest()
    if clave not in _CACHE_ANALISIS:
        if len(_CACHE_ANALISIS) >= 6:
            _CACHE_ANALISIS.pop(next(iter(_CACHE_ANALISIS)))
        _CACHE_ANALISIS[clave] = _analizar_plantilla(b)
    return copy.deepcopy(_CACHE_ANALISIS[clave])


def _analizar_plantilla(b: bytes) -> dict:
    """Reconoce la hoja de atributos por los nombres de columna y lee las listas permitidas.
    Devuelve {ok, errores, avisos, hoja, ruta_hoja, fila_encabezado, primera_fila, ultima_fila, columnas, encabezados, listas,
              n_filas_con_datos}."""
    info = {"ok": False, "errores": [], "avisos": [], "hoja": "", "ruta_hoja": "", "fila_encabezado": 0, "primera_fila": 0,
            "ultima_fila": 0, "columnas": {}, "encabezados": {}, "listas": {}, "n_filas_con_datos": 0, "titulo": "", "especifica": None}
    try:
        pkg = _abrir(b)
    except Exception as e:  # zip dañado
        info["errores"].append(f"El archivo no es un .xlsx válido ({e}).")
        return info
    hojas = _hojas(pkg)
    if not hojas:
        info["errores"].append("El libro no tiene hojas.")
        return info
    compartidas = _cadenas_compartidas(pkg)
    candidata = next((h for h in hojas if norm(h["nombre"]) == "atributos"), None)
    orden = ([candidata] if candidata else []) + [h for h in hojas if h is not candidata and h["estado"] == "visible"]
    for h in orden:
        xml = _txt(pkg, h["ruta"])
        filas_hoja = filas = _filas_de_hoja(xml, compartidas)
        for n in sorted(filas)[:12]:
            cols = {}
            for letra, v in filas[n].items():
                c = _NORM_ENCABEZADO.get(norm(v))
                if c and c not in cols:
                    cols[c] = letra
            if len(cols) >= 8:
                info.update(hoja=h["nombre"], ruta_hoja=h["ruta"], fila_encabezado=n, primera_fila=n + 1, columnas=cols,
                            encabezados={c: filas[n][l] for c, l in cols.items()})
                break
        if info["columnas"]:
            break
    if not info["columnas"]:
        info["errores"].append("No encontré una hoja con los encabezados de la plantilla de atributos "
                               "(«Modelo o Referencia», «Código UDI-DI», «Código GMDN»…).")
        return info
    faltan = [ENCABEZADO[c] for c in CLAVES if c not in info["columnas"]]
    if faltan:
        info["avisos"].append("La plantilla no tiene estas columnas (no se llenarán): " + ", ".join(faltan))
    esenciales = [c for c in ("ref", "di", "ag", "gmdn") if c not in info["columnas"]]
    if esenciales:
        info["errores"].append("Faltan columnas esenciales: " + ", ".join(ENCABEZADO[c] for c in esenciales))
        return info
    xml = _txt(pkg, info["ruta_hoja"])
    filas = filas_hoja
    info["n_filas_con_datos"] = sum(1 for n in filas if n >= info["primera_fila"])
    # «Adicionar información»: la fila 1 trae un título que nombra el registro y el expediente al que pertenece la plantilla
    if info["fila_encabezado"] > 1:
        info["titulo"] = " ".join(v for v in (filas.get(1) or {}).values() if v).strip()
        info["especifica"] = _expediente_del_titulo(info["titulo"])
    m = re.search(r'<dimension\s+ref="[A-Z]+\d+:[A-Z]+(\d+)"', xml)
    t = re.search(r'<table\b[^>]*\bref="[A-Z]+\d+:[A-Z]+(\d+)"', _txt(pkg, "xl/tables/table1.xml"))
    info["ultima_fila"] = max([int(x.group(1)) for x in (m, t) if x] + [max(filas) if filas else info["primera_fila"]])
    # listas desplegables
    wb = _txt(pkg, "xl/workbook.xml")
    nombres_def = {}
    for md in re.finditer(r"<definedName\b([^>]*)>(.*?)</definedName>", wb, re.S):
        nombres_def[_attrs("<x " + md.group(1)).get("name", "")] = html.unescape(md.group(2))
    inverso = {l: c for c, l in info["columnas"].items()}
    for sqref, formula in _validaciones_lista(xml):
        valores = _valores_de_rango(formula, pkg, hojas, compartidas, nombres_def)
        if not valores:
            continue
        for letra in _columnas_de_sqref(sqref):
            c = inverso.get(letra)
            if c:
                info["listas"].setdefault(c, valores)
    info["ok"] = True
    return info


# ----------------------------------------------------------------------------------------
# Normalización de valores de lista (solo ortografía oficial; jamás cambia un código)
# ----------------------------------------------------------------------------------------
def _clave_vocab(t) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()).strip()


def valor_de_lista(valor: str, lista: List[str]) -> Optional[str]:
    """Devuelve el valor OFICIAL de la lista que coincide (ignorando mayúsculas, tildes y espacios sobrantes); None si no hay."""
    v = str(valor or "")
    if v in lista:
        return v
    k = _clave_vocab(v)
    if not k:
        return None
    for x in lista:
        if _clave_vocab(x) == k:
            return x
    return None


def sugerir_de_lista(valor: str, lista: List[str], n: int = 3) -> List[str]:
    import difflib
    claves = {_clave_vocab(x): x for x in lista}
    return [claves[k] for k in difflib.get_close_matches(_clave_vocab(valor), list(claves), n=n, cutoff=0.6)]


def normalizar_fila(fila: dict, listas: Optional[Dict[str, List[str]]] = None) -> dict:
    """Limpia una fila (dict campo->valor) para escribirla: recorta espacios, deja el contenido como número, el GMDN como dígitos
    y pone la ortografía oficial en los campos de lista. NO toca el contenido de ningún código."""
    listas = listas or LISTAS_V42
    f = {c: ("" if fila.get(c) is None else str(fila.get(c))) for c in CLAVES}
    for c in CLAVES:
        v = re.sub(r"[\r\n\t\x0b\x0c]", " ", f[c])      # \x0b/\x0c (salto de página del PDF) también son espacio: no pegar palabras
        if v.lower() in ("nan", "none"):
            v = ""
        v = _limpiar_xml(v)                               # lo que se escribe es lo mismo que se compara (el auditor no ve «diferencias» falsas)
        f[c] = v.strip() if c != "catalogo" else v
    f["ref"] = f["ref"].strip()
    f["desc"] = re.sub(r"\s{2,}", " ", f["desc"])
    f["desc_min"] = re.sub(r"\s{2,}", " ", f["desc_min"])
    for c in ("di", "di1", "di2", "di3"):
        f[c] = re.sub(r"\s+", "", f[c])
    f["gmdn"] = re.sub(r"\.0$", "", f["gmdn"])
    for c, lista in listas.items():
        if c in f and f[c]:
            oficial = valor_de_lista(f[c], lista)
            if oficial is not None:
                f[c] = oficial
    f["contenido"] = f["contenido"].replace(",", ".") if re.fullmatch(r"\d+,\d+", f["contenido"]) else f["contenido"]
    return f


# ----------------------------------------------------------------------------------------
# Escritura
# ----------------------------------------------------------------------------------------
def _estilo_texto(styles_xml: str) -> Optional[int]:
    """Índice de un estilo de celda con formato Texto (@) sin relleno ni borde, si la plantilla lo tiene."""
    m = re.search(r"<cellXfs\b[^>]*>(.*?)</cellXfs>", styles_xml, re.S)
    if not m:
        return None
    for i, x in enumerate(re.findall(r"<xf\b[^>]*?(?:/>|>.*?</xf>)", m.group(1), re.S)):
        a = _attrs(x)
        if a.get("numFmtId") == "49" and a.get("fillId", "0") == "0" and a.get("borderId", "0") == "0":
            return i
    return None


class _Cadenas:
    """Tabla de cadenas compartidas nueva: conserva solo lo que sigue usándose y agrega lo nuevo."""

    def __init__(self, si_viejos: List[str], usados: List[int]):
        self.si: List[str] = [si_viejos[i] for i in usados]
        self.mapa = {viejo: nuevo for nuevo, viejo in enumerate(usados)}
        self.nuevos: Dict[str, int] = {}

    def agregar(self, texto: str) -> int:
        if texto not in self.nuevos:
            self.si.append('<si><t xml:space="preserve">' + _txt_xml(texto) + "</t></si>")
            self.nuevos[texto] = len(self.si) - 1
        return self.nuevos[texto]


def _remapear_cadenas(xml: str, mapa: Dict[int, int]) -> str:
    def cambiar(m):
        celda = m.group(0)
        if not re.search(r'\bt="s"', celda):
            return celda
        return re.sub(r"(<v>)(\d+)(</v>)", lambda x: x.group(1) + str(mapa.get(int(x.group(2)), 0)) + x.group(3), celda)
    return re.sub(r"<c\b[^>]*?>.*?</c>", cambiar, xml, flags=re.S)


def _celda(letra: str, fila: int, estilo: Optional[str], tipo: str, valor) -> str:
    s = f' s="{estilo}"' if estilo not in (None, "") else ""
    if tipo == "vacia":
        return f'<c r="{letra}{fila}"{s}/>'
    if tipo == "num":
        return f'<c r="{letra}{fila}"{s}><v>{valor}</v></c>'
    return f'<c r="{letra}{fila}"{s} t="s"><v>{valor}</v></c>'


def _es_numero_simple(t: str) -> bool:
    return bool(re.fullmatch(r"(0|[1-9][0-9]{0,14})(\.[0-9]{1,10})?", t))


def llenar_plantilla(b_plantilla: Optional[bytes], filas: List[dict], listas: Optional[Dict[str, List[str]]] = None) -> bytes:
    """Escribe `filas` (lista de dicts campo->valor) en la plantilla y devuelve el .xlsx.
    Con plantilla propia se conserva TODO (estilos, tabla, validaciones, hoja de listas); se borran los datos que traía.
    Sin plantilla se usa la base limpia incluida (con el tamaño justo)."""
    if b_plantilla is None:
        b_plantilla = generar_plantilla_base(max(len(filas), 1))
    info = analizar_plantilla(b_plantilla)
    if not info["ok"]:
        raise ValueError("; ".join(info["errores"]))
    capacidad = info["ultima_fila"] - info["primera_fila"] + 1
    if len(filas) > capacidad:
        raise ValueError(f"La plantilla solo admite {capacidad} filas de datos y se intentan escribir {len(filas)}.")
    listas = listas or {**LISTAS_V42, **info["listas"]}
    pkg = _abrir(b_plantilla)
    nombres = [n for n, _ in pkg]
    hojas = _hojas(pkg)
    xml = _txt(pkg, info["ruta_hoja"])
    compartidas_si = re.findall(r"<si\b[^>]*?(?:/>|>.*?</si>)", _txt(pkg, "xl/sharedStrings.xml"), re.S)
    i0 = xml.index("<sheetData")
    i1 = xml.index("</sheetData>") + len("</sheetData>")
    prefijo, cuerpo, sufijo = xml[:i0], xml[i0:i1], xml[i1:]
    m_ab = re.match(r"<sheetData\b[^>]*>", cuerpo)
    apertura = m_ab.group(0)
    filas_xml = [(int(_attrs("<row " + m.group(1)).get("r", "0")), m.group(0)) for m in _RE_FILA.finditer(cuerpo)]
    primera = info["primera_fila"]
    cab = [(n, x) for n, x in filas_xml if n < primera]
    dat = {n: x for n, x in filas_xml if n >= primera}

    # --- cadenas que siguen en uso fuera de las filas de datos
    usados = set()
    def _recoger(xml_parte: str):
        for mc in _RE_CELDA.finditer(xml_parte):
            a = _attrs("<c " + mc.group(1))
            if a.get("t") == "s":
                v = re.search(r"<v>(\d+)</v>", mc.group(2) or "")
                if v:
                    usados.add(int(v.group(1)))
    _recoger("".join(x for _, x in cab))
    otras = {h["ruta"] for h in hojas if h["ruta"] != info["ruta_hoja"]}
    for n, d in pkg:
        if n in otras:
            _recoger(d.decode("utf-8", errors="replace"))
    usados = sorted(u for u in usados if u < len(compartidas_si))
    cad = _Cadenas(compartidas_si, usados)

    estilos_xml = _txt(pkg, "xl/styles.xml")
    est_texto = _estilo_texto(estilos_xml)
    cols = info["columnas"]
    ordenadas = sorted(cols.items(), key=lambda kv: col_num(kv[1]))

    nuevas_filas: List[str] = []
    ult = dat[max(dat)] if dat else None
    for n in range(primera, primera + len(filas)):                 # toda fila que se va a escribir debe existir (también con huecos o sin filas)
        if n not in dat:
            if ult is None:
                dat[n] = f'<row r="{n}"></row>'
                continue
            dat[n] = re.sub(r'(<row\b[^>]*?\br=")\d+(")', lambda m: m.group(1) + str(n) + m.group(2), ult, count=1)
            dat[n] = re.sub(r'(<c\b[^>]*?\br="[A-Z]+)\d+(")', lambda m: m.group(1) + str(n) + m.group(2), dat[n])
            dat[n] = re.sub(r"<v>.*?</v>", "", re.sub(r'\s+t="(s|str|b|e|inlineStr)"', "", dat[n]))
    for n in sorted(dat):
        idx = n - primera
        original = dat[n]
        if idx >= len(filas) and "<v>" not in original and "<is>" not in original:
            nuevas_filas.append(original)           # fila libre que ya viene sin valores: queda igual (no hace falta analizarla celda por celda)
            continue
        attrs_fila = re.match(r"<row\b([^>]*?)/?>", original).group(1)
        attrs_fila = re.sub(r"\s*/\s*$", "", attrs_fila)
        # estilos por columna de la fila original
        est = {}
        for mc in _RE_CELDA.finditer(original):
            ca = _attrs("<c " + mc.group(1))
            lt = re.match(r"[A-Z]+", ca.get("r", ""))
            if lt:
                est[lt.group(0)] = ca.get("s")
        if idx >= len(filas):
            # fila que traía valores: se vacía (mismos estilos, sin valores)
            celdas = "".join(_celda(l, n, s, "vacia", None) for l, s in sorted(est.items(), key=lambda kv: col_num(kv[0])))
            nuevas_filas.append(f"<row{attrs_fila}>{celdas}</row>")
            continue
        f = normalizar_fila(filas[idx], listas)
        celdas = []
        usados_letras = set()
        for c, letra in ordenadas:
            usados_letras.add(letra)
            v = f[c]
            estilo = est.get(letra)
            if c in CAMPOS_TEXTO_CODIGO and est_texto is not None:
                estilo = str(est_texto)
            if v == "":
                celdas.append(_celda(letra, n, estilo, "vacia", None))
            elif (c == "contenido" and _es_numero_simple(v)) or (c == "gmdn" and re.fullmatch(r"[1-9][0-9]{0,14}", v)):
                celdas.append(_celda(letra, n, estilo, "num", v))
            else:
                celdas.append(_celda(letra, n, estilo, "str", cad.agregar(v)))
        for letra, s in est.items():                       # columnas de la plantilla que no son de datos: se conservan vacías
            if letra not in usados_letras:
                celdas.append(_celda(letra, n, s, "vacia", None))
        celdas.sort(key=lambda x: col_num(re.match(r'<c r="([A-Z]+)', x).group(1)))
        nuevas_filas.append(f"<row{attrs_fila}>{''.join(celdas)}</row>")

    cabecera_xml = "".join(x for _, x in cab)
    # las filas de encabezado conservan sus textos: se remapean sus índices
    cabecera_xml = _remapear_cadenas(cabecera_xml, cad.mapa)
    nuevo_xml = prefijo + apertura + cabecera_xml + "".join(nuevas_filas) + "</sheetData>" + sufijo

    # --- cadenas compartidas nuevas + otras hojas remapeadas
    total_refs = 0
    partes = {}
    for n, d in pkg:
        if n == info["ruta_hoja"]:
            partes[n] = nuevo_xml.encode("utf-8")
        elif n in otras:
            partes[n] = _remapear_cadenas(d.decode("utf-8", errors="replace"), cad.mapa).encode("utf-8")
    for d in partes.values():
        total_refs += len(re.findall(rb'<c\b[^>]*\bt="s"', d))
    sst_viejo = _txt(pkg, "xl/sharedStrings.xml")
    apertura_sst = re.search(r"<sst\b[^>]*>", sst_viejo).group(0)
    apertura_sst = re.sub(r'\bcount="\d+"', f'count="{total_refs}"', apertura_sst)
    apertura_sst = re.sub(r'\buniqueCount="\d+"', f'uniqueCount="{len(cad.si)}"', apertura_sst)
    cabecera_doc = sst_viejo[:sst_viejo.index("<sst")]
    partes["xl/sharedStrings.xml"] = (cabecera_doc + apertura_sst + "".join(cad.si) + "</sst>").encode("utf-8")

    # --- libro: se quita la ruta local del archivo de origen (puede traer el nombre de otro cliente)
    wb = _txt(pkg, "xl/workbook.xml")
    wb = re.sub(r"<mc:AlternateContent\b[^>]*>\s*<mc:Choice\b[^>]*>\s*<x15ac:absPath\b[^>]*/>\s*</mc:Choice>\s*</mc:AlternateContent>", "", wb)
    partes["xl/workbook.xml"] = wb.encode("utf-8")

    final = {n: (partes[n] if partes.get(n) is not None else _parte(pkg, n)) for n in nombres}
    final = sanear_paquete(final)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in nombres:
            if n in final:
                z.writestr(n, final[n])
    return out.getvalue()


# ----------------------------------------------------------------------------------------
# Saneamiento del paquete: la plantilla subida puede venir de OTRA empresa (autor, SharePoint, impresora, pie de página…)
# ----------------------------------------------------------------------------------------
_RE_REL = re.compile(r"<Relationship\b[^>]*?/>|<Relationship\b[^>]*?>.*?</Relationship>", re.S)


def sanear_paquete(partes: Dict[str, bytes]) -> Dict[str, bytes]:
    """Quita de un paquete .xlsx lo que identifica a otra persona o empresa y no hace falta para abrirlo: propiedades
    personalizadas (etiquetas de sensibilidad, ids de SharePoint), «customXml», configuración de impresora (trae el nombre del
    servidor de impresión), pie/encabezado de página, autor, última persona que lo guardó y empresa. Devuelve un dict nuevo."""
    out = dict(partes)
    quitar = {n for n in out if n.startswith(("customXml/", "xl/printerSettings/")) or n == "docProps/custom.xml"}
    ids_impresora: Dict[str, set] = {}                                  # rels de una hoja -> ids de las relaciones de impresora quitadas
    for n in [x for x in out if x.endswith(".rels") and x not in quitar]:
        base = n.replace("_rels/", "", 1).rsplit(".rels", 1)[0]
        carpeta = base.rsplit("/", 1)[0] + "/" if "/" in base else ""
        def _f(m, carpeta=carpeta, n=n):
            a = _attrs(m.group(0))
            t = a.get("Target", "")
            if a.get("TargetMode") == "External" or not t:
                return m.group(0)
            ruta = re.sub(r"[^/]+/\.\./", "", t.lstrip("/") if t.startswith("/") else carpeta + t)
            if ruta in quitar:
                ids_impresora.setdefault(base, set()).add(a.get("Id", ""))
                return ""
            return m.group(0)
        out[n] = _RE_REL.sub(_f, out[n].decode("utf-8", errors="replace")).encode("utf-8")
    for n in quitar:
        out.pop(n, None)
    ct = out["[Content_Types].xml"].decode("utf-8", errors="replace") if "[Content_Types].xml" in out else ""
    for n in quitar:
        ct = re.sub(r'<Override\b[^>]*PartName="/' + re.escape(n) + r'"[^>]*/>', "", ct)
    if ct:
        out["[Content_Types].xml"] = ct.encode("utf-8")
    for hoja, ids in ids_impresora.items():                              # <pageSetup r:id="…"> ya no apunta a nada
        if hoja in out:
            x = out[hoja].decode("utf-8", errors="replace")
            for i in ids:
                x = re.sub(r'(<pageSetup\b[^>]*?)\s+r:id="' + re.escape(i) + '"', r"\1", x)
            out[hoja] = x.encode("utf-8")
    for n in [x for x in out if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", x)]:
        x = out[n].decode("utf-8", errors="replace")
        x2 = re.sub(r"<headerFooter\b[^>]*?/>|<headerFooter\b.*?</headerFooter>", "", x, flags=re.S)
        if x2 != x:
            out[n] = x2.encode("utf-8")
    ahora = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    if "docProps/core.xml" in out:
        out["docProps/core.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            '<dc:title>Atributos UDI-DI / GMDN (estándar semántico INVIMA)</dc:title><dc:creator>NexusCore</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{ahora}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{ahora}</dcterms:modified>'
            '</cp:coreProperties>').encode("utf-8")
    if "docProps/app.xml" in out:
        x = out["docProps/app.xml"].decode("utf-8", errors="replace")
        x = re.sub(r"<(Company|Manager|HyperlinkBase)>.*?</\1>|<(Company|Manager|HyperlinkBase)\s*/>", "", x, flags=re.S)
        out["docProps/app.xml"] = x.encode("utf-8")
    return out


# ----------------------------------------------------------------------------------------
# Lectura de un archivo ya diligenciado
# ----------------------------------------------------------------------------------------
def leer_filas(b: bytes) -> Tuple[List[dict], dict]:
    """Devuelve (filas, info). Cada fila es {campo: texto, "_fila": n}. Ignora filas totalmente vacías."""
    info = analizar_plantilla(b)
    if not info["ok"]:
        return [], info
    pkg = _abrir(b)
    celdas = _filas_de_hoja(_txt(pkg, info["ruta_hoja"]), _cadenas_compartidas(pkg))
    filas = []
    for n in sorted(celdas):
        if n < info["primera_fila"]:
            continue
        f = {c: celdas[n].get(l, "") for c, l in info["columnas"].items()}
        if any(v != "" for v in f.values()):
            for c in CLAVES:
                f.setdefault(c, "")
            f["_fila"] = n
            filas.append(f)
    return filas, info


# ----------------------------------------------------------------------------------------
# Plantilla base limpia (equivalente a la v4.2)
# ----------------------------------------------------------------------------------------
_ANCHOS = [21.6, 28.4, 37.1, 13.0, 37.1, 42.6, 33.1, 43.7, 37.3, 43.7, 37.3, 43.7, 37.3, 14.7, 39.0, 32.3, 41.1, 28.7, 28.7]
_PROMPTS = {
    "H": ("No es obligatoria", "Solo diligenciar en caso de tener UDI-DI alterno"),
    "J": ("No es obligatoria", "Solo diligenciar en caso de tener UDI-DI alterno"),
    "L": ("No es obligatoria", "Solo diligenciar en caso de tener UDI-DI alterno"),
    "B": ("Nombre descriptivo de referencia", "Se puede basar del término GMDN"),
    "Q": ("Nombre descriptivo de referencia", "Para esta descripción se puede apoyar en el término GMDN asociado a su referencia"),
    "S": ("Solo diligenciar", "si en la columna R eligió la opción OTRA"),
    "A": ("En caso de duplicar", "Se debe asegurar de que el nombre de cada referencia quede escrito exactamente igual cada vez que lo duplique, "
                                 "de no ser así sus datos quedarán erroneos."),
    "O": ("No es obligatoria", "Solo reportar si tiene condición ESPECIAL de almacenamiento"),
}


def generar_plantilla_base(n_filas: int = 1, titulo_columnas_c_e: str = "Presentación comercial") -> bytes:
    """Libro limpio con la misma estructura que la plantilla v4.2 de INVIMA (hoja «Atributos» con la tabla «Tabla1», listas
    desplegables y hoja oculta «Listas»). No contiene datos de ningún cliente. La tabla y las validaciones cubren exactamente
    `n_filas` filas de datos."""
    n_filas = max(int(n_filas), 1)
    ultima = n_filas + 2
    cadenas: List[str] = []
    idx: Dict[str, int] = {}

    def s(t: str) -> int:
        if t not in idx:
            idx[t] = len(cadenas)
            cadenas.append('<si><t xml:space="preserve">' + _txt_xml(t) + "</t></si>")
        return idx[t]

    # ---- Hoja Listas (mismo diseño que la v4.2: B agencias, D empaque, F catálogo, L/M unidades y envases)
    L: Dict[int, Dict[str, int]] = {}
    def poner(col: str, fila: int, texto: str):
        L.setdefault(fila, {})[col] = s(texto)
    poner("B", 1, "Agencias emisoras")
    for i, v in enumerate(AGENCIAS, 2):
        poner("B", i, v)
    poner("D", 1, "Empaque")
    for i, v in enumerate(COND_EMPAQUE, 2):
        poner("D", i, v)
    poner("F", 1, "Catálogo")
    for i, v in enumerate(CATALOGO, 2):
        poner("F", i, v)
    poner("L", 1, "Unidades")
    poner("L", len(UNIDADES_MEDIDA) + 1, "Envase")
    for i, v in enumerate(UNIDADES_MEDIDA + CONTENEDORES, 1):
        poner("M", i, v)
    n_unid = len(UNIDADES_MEDIDA)
    fin_lista = n_unid + len(CONTENEDORES)
    filas_l = []
    for fila in sorted(L):
        celdas = "".join(f'<c r="{c}{fila}" t="s"><v>{L[fila][c]}</v></c>' for c in sorted(L[fila], key=col_num))
        filas_l.append(f'<row r="{fila}">{celdas}</row>')
    hoja_listas = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                   f'<worksheet xmlns="{_NS_MAIN}"><dimension ref="B1:M{fin_lista}"/><sheetViews><sheetView workbookViewId="0"/></sheetViews>'
                   '<sheetFormatPr defaultRowHeight="15"/><cols><col min="2" max="2" width="20" customWidth="1"/>'
                   '<col min="13" max="13" width="40" customWidth="1"/></cols>'
                   f'<sheetData>{"".join(filas_l)}</sheetData><pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/></worksheet>')

    # ---- Hoja Atributos
    cab1 = "".join(
        f'<c r="{col_letra(i)}1" s="{4 if i == 3 else (5 if i == 5 else (6 if i == 4 else 0))}"'
        + (f' t="s"><v>{s(titulo_columnas_c_e)}</v></c>' if i == 3 else "/>") for i in range(1, 20))
    fila1 = f'<row r="1" spans="1:19" ht="30" customHeight="1">{cab1}</row>'
    cab2 = "".join(f'<c r="{col_letra(i)}2" s="1" t="s"><v>{s(h)}</v></c>' for i, (_, h) in enumerate(CAMPOS, 1))
    fila2 = f'<row r="2" spans="1:19" ht="30" customHeight="1">{cab2}</row>'
    texto_cols = {col_num(c) for c in ("A", "F", "H", "J", "L")}
    cuerpo = []
    for r in range(3, ultima + 1):
        celdas = "".join(f'<c r="{col_letra(i)}{r}" s="{3 if i in texto_cols else 2}"/>' for i in range(1, 20))
        cuerpo.append(f'<row r="{r}" spans="1:19" ht="30" customHeight="1">{celdas}</row>')
    cols_xml = "".join(f'<col min="{i}" max="{i}" width="{w}" style="7" customWidth="1"/>' for i, w in enumerate(_ANCHOS, 1))
    validaciones = []
    def val_msg(letras: str, titulo: str, texto: str) -> str:
        return (f'<dataValidation allowBlank="1" showInputMessage="1" showErrorMessage="1" promptTitle="{_txt_xml(titulo)}" '
                f'prompt="{_txt_xml(texto)}" sqref="{letras}"/>')
    def val_lista(letras: str, formula: str, titulo: str = "", texto: str = "") -> str:
        p = f' promptTitle="{_txt_xml(titulo)}" prompt="{_txt_xml(texto)}"' if titulo else ""
        return (f'<dataValidation type="list" allowBlank="1" showInputMessage="1" showErrorMessage="1"{p} sqref="{letras}">'
                f'<formula1>{_txt_xml(formula)}</formula1></dataValidation>')
    rng = lambda c: f"{c}3:{c}{ultima}"
    for letras in ("H", "J", "L", "B", "Q", "S", "A", "O"):
        t, p = _PROMPTS[letras]
        validaciones.append(val_msg(rng(letras), t, p))
    validaciones.append(val_lista(rng("G"), "Listas!$B$2:$B$7"))
    validaciones.append(val_lista(" ".join(rng(c) for c in "IKM"), "Listas!$B$2:$B$7", "No es obligatoria", "Solo diligenciar en caso de tener UDI-DI alterno"))
    validaciones.append(val_lista(rng("P"), "Listas!$D$2:$D$6", "No es obligatoria",
                                  "Solo reportar si tiene condición ESPECIAL de empaque, puede dejar la celda vacía o diligenciar la opción ninguno"))
    validaciones.append(val_lista(rng("R"), "Listas!$F$2:$F$4"))
    validaciones.append(val_lista(rng("C"), f"Listas!$M${n_unid + 1}:$M${fin_lista}", "Contenedor", "Este campo hace referencia al contenedor del producto"))
    validaciones.append(val_lista(rng("E"), f"Listas!$M$1:$M${fin_lista}"))
    hoja_atrib = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                  f'<worksheet xmlns="{_NS_MAIN}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                  f'<dimension ref="A1:S{ultima}"/>'
                  '<sheetViews><sheetView tabSelected="1" workbookViewId="0"><pane ySplit="2" topLeftCell="A3" activePane="bottomLeft" state="frozen"/>'
                  '<selection pane="bottomLeft" activeCell="A3" sqref="A3"/></sheetView></sheetViews>'
                  '<sheetFormatPr baseColWidth="10" defaultRowHeight="30" customHeight="1"/>'
                  f'<cols>{cols_xml}</cols>'
                  f'<sheetData>{fila1}{fila2}{"".join(cuerpo)}</sheetData>'
                  '<mergeCells count="1"><mergeCell ref="C1:E1"/></mergeCells>'
                  f'<dataValidations count="{len(validaciones)}">{"".join(validaciones)}</dataValidations>'
                  '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
                  '<tableParts count="1"><tablePart r:id="rId1"/></tableParts></worksheet>')
    columnas_tabla = "".join(f'<tableColumn id="{i}" name="{_txt_xml(h)}"/>' for i, (_, h) in enumerate(CAMPOS, 1))
    tabla = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
             f'<table xmlns="{_NS_MAIN}" id="1" name="Tabla1" displayName="Tabla1" ref="A2:S{ultima}" totalsRowShown="0">'
             f'<autoFilter ref="A2:S{ultima}"/><tableColumns count="19">{columnas_tabla}</tableColumns>'
             '<tableStyleInfo name="TableStyleLight9" showFirstColumn="0" showLastColumn="0" showRowStripes="1" showColumnStripes="0"/></table>')
    estilos = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
               f'<styleSheet xmlns="{_NS_MAIN}">'
               '<fonts count="3"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
               '<font><b/><sz val="12"/><name val="Calibri"/><family val="2"/></font>'
               '<font><sz val="12"/><name val="Calibri"/><family val="2"/></font></fonts>'
               '<fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
               '<fill><patternFill patternType="solid"><fgColor rgb="FFDDEBF7"/><bgColor indexed="64"/></patternFill></fill>'
               '<fill><patternFill patternType="solid"><fgColor rgb="FFBDD7EE"/><bgColor indexed="64"/></patternFill></fill></fills>'
               '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
               '<border><left style="thin"><color indexed="64"/></left><right style="thin"><color indexed="64"/></right>'
               '<top style="thin"><color indexed="64"/></top><bottom style="thin"><color indexed="64"/></bottom><diagonal/></border></borders>'
               '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
               '<cellXfs count="8">'
               '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'                                                   # 0 normal
               '<xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
               '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'                                              # 1 encabezado
               '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
               '<alignment horizontal="center" vertical="center"/></xf>'                                                           # 2 cuerpo
               '<xf numFmtId="49" fontId="2" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyAlignment="1">'
               '<alignment horizontal="center" vertical="center"/></xf>'                                                           # 3 cuerpo texto (@)
               '<xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
               '<alignment horizontal="center" vertical="center"/></xf>'                                                           # 4 banda título
               '<xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>'      # 5
               '<xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>'      # 6
               '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
               '<alignment horizontal="center" vertical="center"/></xf>'                                                           # 7 cuerpo (igual a 2)
               '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    ahora = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    partes = {
        "[Content_Types].xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            '<Override PartName="/xl/tables/table1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.table+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>'),
        "_rels/.rels": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>'),
        "docProps/core.xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            '<dc:title>Atributos UDI-DI / GMDN (estándar semántico INVIMA)</dc:title><dc:creator>NexusCore</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{ahora}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{ahora}</dcterms:modified>'
            '</cp:coreProperties>'),
        "docProps/app.xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>NexusCore</Application></Properties>'),
        "xl/workbook.xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<workbook xmlns="{_NS_MAIN}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<bookViews><workbookView activeTab="0"/></bookViews>'
            '<sheets><sheet name="Atributos" sheetId="1" r:id="rId1"/><sheet name="Listas" sheetId="2" state="hidden" r:id="rId2"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>'),
        "xl/worksheets/_rels/sheet1.xml.rels": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/table" Target="../tables/table1.xml"/></Relationships>'),
        "xl/worksheets/sheet1.xml": hoja_atrib,
        "xl/worksheets/sheet2.xml": hoja_listas,
        "xl/tables/table1.xml": tabla,
        "xl/styles.xml": estilos,
    }
    total = len(re.findall(r't="s"', hoja_atrib + hoja_listas))
    partes["xl/sharedStrings.xml"] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                      f'<sst xmlns="{_NS_MAIN}" count="{total}" uniqueCount="{len(cadenas)}">' + "".join(cadenas) + "</sst>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in ("[Content_Types].xml", "_rels/.rels", "docProps/core.xml", "docProps/app.xml", "xl/workbook.xml",
                  "xl/_rels/workbook.xml.rels", "xl/worksheets/_rels/sheet1.xml.rels", "xl/worksheets/sheet1.xml",
                  "xl/worksheets/sheet2.xml", "xl/tables/table1.xml", "xl/styles.xml", "xl/sharedStrings.xml"):
            z.writestr(n, partes[n])
    return out.getvalue()


# ----------------------------------------------------------------------------------------
# Validación estructural (lo que Excel exige para abrir el archivo sin «reparar»)
# ----------------------------------------------------------------------------------------
def validar_estructura(b: bytes) -> List[str]:
    """Devuelve la lista de problemas estructurales del .xlsx (vacía = bien). No usa Excel: revisa las reglas que Excel aplica."""
    import xml.etree.ElementTree as ET
    problemas: List[str] = []
    try:
        pkg = _abrir(b)
    except Exception as e:
        return [f"No es un zip válido: {e}"]
    nombres = {n for n, _ in pkg}
    for n, d in pkg:
        if n.endswith((".xml", ".rels")):
            try:
                ET.fromstring(d)
            except ET.ParseError as e:
                problemas.append(f"XML mal formado en {n}: {e}")
    if problemas:
        return problemas
    ct = _txt(pkg, "[Content_Types].xml")
    for n in nombres:
        if n.endswith(".xml") and n != "[Content_Types].xml" and not n.startswith("customXml/") and n.split("/")[0] in ("xl", "docProps"):
            if f'PartName="/{n}"' not in ct and not n.endswith(".rels"):
                problemas.append(f"Falta declarar {n} en [Content_Types].xml")
    for n, d in pkg:
        if n.endswith(".rels"):
            base = n.replace("_rels/", "").rsplit(".rels", 1)[0]
            carpeta = base.rsplit("/", 1)[0] + "/" if "/" in base else ""
            for m in re.finditer(r"<Relationship\b[^>]*>", d.decode("utf-8", errors="replace")):
                a = _attrs(m.group(0))
                if a.get("TargetMode") == "External" or "Target" not in a:
                    continue
                t = a["Target"]
                ruta = t.lstrip("/") if t.startswith("/") else carpeta + t
                ruta = re.sub(r"[^/]+/\.\./", "", ruta)
                if ruta not in nombres:
                    problemas.append(f"{n}: la relación apunta a una parte que no existe ({ruta})")
    info = analizar_plantilla(b)
    if not info["ok"]:
        return problemas + info["errores"]
    compartidas_n = len(re.findall(r"<si\b", _txt(pkg, "xl/sharedStrings.xml")))
    m = re.search(r'uniqueCount="(\d+)"', _txt(pkg, "xl/sharedStrings.xml"))
    if m and int(m.group(1)) != compartidas_n:
        problemas.append(f"sharedStrings: uniqueCount={m.group(1)} pero hay {compartidas_n} cadenas")
    estilos = _txt(pkg, "xl/styles.xml")
    mx = re.search(r"<cellXfs\b[^>]*>(.*?)</cellXfs>", estilos, re.S)
    n_xf = len(re.findall(r"<xf\b", mx.group(1))) if mx else 0
    for h in _hojas(pkg):
        xml = _txt(pkg, h["ruta"])
        ultima_fila, ultima_col = 0, 0
        i = xml.find("<sheetData")
        for mf in _RE_FILA.finditer(xml, max(i, 0)):
            rn = int(_attrs("<row " + mf.group(1)).get("r", "0"))
            if rn <= ultima_fila:
                problemas.append(f"{h['nombre']}: filas desordenadas o repetidas (fila {rn})")
            ultima_fila, ultima_col = rn, 0
            for mc in _RE_CELDA.finditer(mf.group(2) or ""):
                ca = _attrs("<c " + mc.group(1))
                mr = re.fullmatch(r"([A-Z]+)(\d+)", ca.get("r", ""))
                if not mr or int(mr.group(2)) != rn:
                    problemas.append(f"{h['nombre']}: celda {ca.get('r')} no corresponde a la fila {rn}")
                    continue
                cn = col_num(mr.group(1))
                if cn <= ultima_col:
                    problemas.append(f"{h['nombre']}: celdas desordenadas en la fila {rn} ({ca.get('r')})")
                ultima_col = cn
                if "s" in ca and n_xf and int(ca["s"]) >= n_xf:
                    problemas.append(f"{h['nombre']}: {ca['r']} usa el estilo {ca['s']} que no existe")
                if ca.get("t") == "s":
                    v = re.search(r"<v>(\d+)</v>", mc.group(2) or "")
                    if not v or int(v.group(1)) >= compartidas_n:
                        problemas.append(f"{h['nombre']}: {ca['r']} apunta a una cadena compartida inexistente")
    # tabla: encabezados idénticos a los nombres de columna
    for n in sorted(nombres):
        if n.startswith("xl/tables/") and n.endswith(".xml"):
            t = _txt(pkg, n)
            nombres_col = [html.unescape(_attrs(x).get("name", "")) for x in re.findall(r"<tableColumn\b[^>]*>", t)]
            mc = re.search(r'<tableColumns\b[^>]*count="(\d+)"', t)
            if mc and int(mc.group(1)) != len(nombres_col):
                problemas.append(f"{n}: count={mc.group(1)} pero hay {len(nombres_col)} columnas")
            mref = re.search(r'<table\b[^>]*\bref="([A-Z]+)(\d+):([A-Z]+)(\d+)"', t)
            if mref:
                fila_cab = int(mref.group(2))
                compartidas = _cadenas_compartidas(pkg)
                celdas = _filas_de_hoja(_txt(pkg, info["ruta_hoja"]), compartidas).get(fila_cab, {})
                c1, c2 = col_num(mref.group(1)), col_num(mref.group(3))
                for k, nombre in enumerate(nombres_col):
                    letra = col_letra(c1 + k)
                    if celdas.get(letra, "") != nombre:
                        problemas.append(f"La tabla exige que {letra}{fila_cab} diga «{nombre}» y dice «{celdas.get(letra, '')}»")
                if c2 - c1 + 1 != len(nombres_col):
                    problemas.append(f"{n}: el rango no coincide con el número de columnas")
    xml = _txt(pkg, info["ruta_hoja"])
    mv = re.search(r"<dataValidations\b[^>]*count=\"(\d+)\"", xml)
    if mv and int(mv.group(1)) != len(re.findall(r"<dataValidation\b", xml)):
        problemas.append("dataValidations: el atributo count no coincide con las validaciones presentes")
    return problemas


# ----------------------------------------------------------------------------------------
# Nombres de archivo y empaquetado
# ----------------------------------------------------------------------------------------
def _seguro(t: str, largo: int = 60) -> str:
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9._\- ]+", "", t).strip().strip(".")
    return re.sub(r"\s+", " ", t)[:largo].strip() or "SIN NOMBRE"


def _registro_limpio(registro: str) -> str:
    """'INVIMA 2019DM-0020001' -> '2019DM-0020001' (sin repetir la palabra INVIMA en carpetas y nombres)."""
    return re.sub(r"(?i)^\s*invima\s*[:\-]?\s*", "", str(registro or "")).strip()


def nombre_archivo(registro: str, cliente: str = "", borrador: bool = False, expediente: str = "", adicion: bool = False) -> str:
    """Convención del equipo: plantilla_v4.2_INVIMA_<registro>_exp_<expediente>[_BORRADOR].xlsx
    (o Adicionar_informacion_<expediente>_<registro>[_BORRADOR].xlsx cuando la plantilla es la de «Adicionar información»)."""
    sufijo = "_BORRADOR" if borrador else ""
    reg = _seguro(_registro_limpio(registro) or "SIN REGISTRO").replace(" ", "_")
    exp = _seguro(str(expediente)).replace(" ", "_") if str(expediente or "").strip() else ""
    if adicion:
        return f"Adicionar_informacion_{exp + '_' if exp else ''}{reg}{sufijo}.xlsx"
    return f"plantilla_v4.2_INVIMA_{reg}" + (f"_exp_{exp}" if exp else "") + f"{sufijo}.xlsx"


def ruta_en_zip(cliente: str, registro: str, borrador: bool = False, expediente: str = "", adicion: bool = False) -> str:
    return (f"{_seguro(cliente or 'SIN CLIENTE')}/INVIMA {_seguro(_registro_limpio(registro) or 'SIN REGISTRO')}/"
            f"{nombre_archivo(registro, cliente, borrador, expediente, adicion)}")


def empaquetar_zip(archivos: Dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in archivos.items():
            z.writestr(n, d)
    return out.getvalue()

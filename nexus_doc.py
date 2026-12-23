# -*- coding: utf-8 -*-
"""
nexus_doc.py — Base común de los agentes de documento nuevos (Cámara de Comercio, CCAA y los que vengan). Sin Streamlit.

Cada agente vive en su propio módulo (`nexus_erl.py`, `nexus_ccaa.py`…) y entrega una `Espec`: qué se le pide a la IA, cómo se limpia lo que
contesta, las reglas (en Python) y los campos que la pantalla muestra (parámetros, datos del trámite que se comprueban y datos que se pueden
corregir). Esta base hace el trabajo que es igual para todos:

    · leer el PDF, pedirle los datos a la IA (la IA solo LEE y CITA; nunca decide) y comprobar sus citas LITERALMENTE contra el texto del archivo;
    · releer el texto del PDF por su cuenta para las fechas que mandan (si la IA y el texto no coinciden, queda «REVISAR»);
    · volver a aplicar las reglas sin llamar de nuevo a la IA (otra fecha de referencia, otros parámetros, datos corregidos a mano);
    · armar el informe en Excel.

Lo que no se puede leer o no se puede comprobar queda en «REVISAR»: nunca se supone ni se rellena. Un fallo de la IA o del archivo nunca da «SIRVE».
"""
from __future__ import annotations

VERSION = "1.0"

import datetime
import hashlib
import importlib
import io
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import nexus_cvl as ncv
import nexus_cruce as ncr

# ---- vocabulario compartido con el agente CVL (así todos los agentes hablan igual) ------------------------
OK, MAL, REV, NA = ncv.OK, ncv.MAL, ncv.REV, ncv.NA
SIRVE, NO_SIRVE, REVISAR = ncv.SIRVE, ncv.NO_SIRVE, ncv.REVISAR
ICONO_VEREDICTO, ICONO_ESTADO = ncv.ICONO_VEREDICTO, ncv.ICONO_ESTADO
Criterio, ErrorLectura, InfoPDF, Lectura = ncv.Criterio, ncv.ErrorLectura, ncv.InfoPDF, ncv.Lectura
MAX_BYTES_PDF, MAX_PAGINAS = ncv.MAX_BYTES_PDF, ncv.MAX_PAGINAS
hoy_bogota, parse_fecha, sumar_meses = ncv.hoy_bogota, ncv.parse_fecha, ncv.sumar_meses
leer_pdf, cita_en_pdf, nombre_en_pdf, extraer_json = ncv.leer_pdf, ncv.cita_en_pdf, ncv.nombre_en_pdf, ncv.extraer_json
valor_legible, construir_mensaje = ncv.valor_legible, ncv.construir_mensaje
# pequeñas utilidades de limpieza (las mismas del CVL)
txt, booleano, entero, lista_txt, enum, obj, fecha_iso = ncv._s, ncv._b, ncv._i, ncv._lista, ncv._enum, ncv._obj, ncv._fecha_iso
pags, sin_tildes, alnum, fmt_fecha = ncv._pags, ncv._sin_tildes, ncv._alnum, ncv._fmt

UNIDADES = ("dias", "meses", "anos")
ETIQUETA_UNIDAD = {"dias": "días", "meses": "meses", "anos": "años"}


# =============================================================================================
#  Lo que la pantalla necesita saber de cada agente
# =============================================================================================
@dataclass(frozen=True)
class Campo:
    """Un dato que la pantalla pide (parámetro, dato del trámite o dato corregible). La pantalla lo dibuja según su `tipo`."""
    clave: str
    etiqueta: str
    tipo: str = "texto"                                   # texto · fecha · si_no · opcion · multi · entero · marca
    opciones: Tuple[Tuple[Any, str], ...] = ()            # (valor, etiqueta) para «opcion» y «multi»
    defecto: Any = None
    ayuda: str = ""
    minimo: int = 0
    maximo: int = 1000


@dataclass
class ResultadoDoc(ncv.ResultadoCVL):
    """Igual que el resultado del CVL, más los avisos (cosas útiles que no cambian el veredicto) y cuántos criterios aplicaron."""
    clave: str = ""
    avisos: List[str] = field(default_factory=list)
    n_aplican: int = 0

    def resumen(self) -> str:
        """Una línea, al grano: si sirve, «cumple»; si no, solo por qué."""
        if self.error:
            return f"{self.icono} REVISAR — {self.error}"
        if self.veredicto == SIRVE:
            return f"{self.icono} SIRVE — cumple los {self.n_aplican} criterios que aplican."
        if self.veredicto == NO_SIRVE:
            return f"{self.icono} NO SIRVE — " + " ".join(self.motivos)
        return f"{self.icono} REVISAR — " + " ".join(self.por_confirmar)


@dataclass
class Espec:
    clave: str
    slug: str                                             # para nombres de archivo («Camara», «CCAA»)
    nombre: str                                           # «la Cámara de Comercio»
    icono: str
    n_criterios: int
    prompt: str
    normalizar: Callable[[dict], dict]
    grupos_cita: Dict[str, Tuple[str, str]]               # grupo -> (campo con la cita, campo con la página)
    enriquecer: Callable[[dict, InfoPDF], Dict[str, Optional[bool]]]    # relee el texto del PDF; completa campos y devuelve marcas extra
    evaluar: Callable[..., "ResultadoDoc"]                # (campos, hoy, ver, esperado, params, info, confirmado)
    editables: Tuple[str, ...]
    mapa_ver: Dict[str, Tuple[str, ...]]                  # campo corregido -> marcas de verificación que pasan a «confirmadas»
    params: Tuple[Campo, ...] = ()
    esperado: Tuple[Campo, ...] = ()
    correccion: Tuple[Campo, ...] = ()
    etiquetas: Tuple[Tuple[str, str], ...] = ()           # (campo, etiqueta) para el Excel
    datos_tabla: Optional[Callable[["ResultadoDoc"], List[Tuple[str, str, Optional[str]]]]] = None
    fecha_etiqueta: str = "Fecha de revisión (vigente a esa fecha)"
    fecha_ayuda: str = ""
    archivo_etiqueta: str = "Documento (PDF)"
    reglas_texto: tuple = ()                              # qué de lo que dice la IA se comprueba contra el texto del PDF (nexus_cruce)

    def params_por_defecto(self) -> dict:
        return {c.clave: c.defecto for c in self.params}


_MODULOS = {"erl": "nexus_erl", "ccaa": "nexus_ccaa"}


def claves_con_especificacion() -> Tuple[str, ...]:
    return tuple(_MODULOS)


def especificacion(clave: str) -> Optional[Espec]:
    """La especificación del agente (se importa su módulo la primera vez). None si no existe."""
    nombre = _MODULOS.get(clave)
    if not nombre:
        return None
    return importlib.import_module(nombre).ESPEC


# =============================================================================================
#  Fechas, plazos y números
# =============================================================================================
def unidad_de(v) -> str:
    """«años», «year(s)», «days», «meses»… -> dias | meses | anos (vacío si no se entiende)."""
    t = sin_tildes(str(v or "")).strip().lower()
    if t.startswith(("dia", "day")):
        return "dias"
    if t.startswith(("mes", "month")):
        return "meses"
    if t.startswith(("ano", "year", "yr")):
        return "anos"
    return ""


def sumar_duracion(desde: Optional[datetime.date], valor, unidad: str) -> Optional[datetime.date]:
    """Suma una duración (días, meses o años) a una fecha. None si falta algo."""
    n = entero(valor)
    if not desde or not n:
        return None
    if unidad == "dias":
        return desde + datetime.timedelta(days=n)
    if unidad == "meses":
        return sumar_meses(desde, n)
    if unidad == "anos":
        return sumar_meses(desde, 12 * n)
    return None


def texto_duracion(valor, unidad: str) -> str:
    n = entero(valor)
    if not n or unidad not in UNIDADES:
        return ""
    if unidad == "anos":
        return f"{n} año" + ("" if n == 1 else "s")
    if unidad == "meses":
        return f"{n} mes" + ("" if n == 1 else "es")
    return f"{n} día" + ("" if n == 1 else "s")


_MES_RE = "|".join(sorted((re.escape(k) for k in ncv._MESES), key=len, reverse=True))
_FECHA_TXT = re.compile(
    r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"                                                        # 2026/09/03
    r"|(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s/.\-]*(?:de\s+)?(" + _MES_RE + r")(?![a-z])[\s/.\-,]*(?:de\s+|del\s+)?(\d{4})(?!\d)"   # 3 de septiembre de 2026 · 04-DIC-2024
    r"|(?<![a-z])(" + _MES_RE + r")(?![a-z])\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?!\d)"                  # September 3, 2026
    r"|(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?!\d)", re.I)                                                 # 25/11/2026 (solo si no es ambigua)


def _fecha_de_coincidencia(m) -> Optional[datetime.date]:
    g = m.groups()
    meses = ncv._MESES
    try:
        if g[0]:
            return datetime.date(int(g[0]), int(g[1]), int(g[2]))
        if g[3]:
            mes = meses.get(sin_tildes(g[4]).lower())
            return datetime.date(int(g[5]), mes, int(g[3])) if mes else None
        if g[6]:
            mes = meses.get(sin_tildes(g[6]).lower())
            return datetime.date(int(g[8]), mes, int(g[7])) if mes else None
        a, b, y = int(g[9]), int(g[10]), int(g[11])
        if a == b and a <= 12:
            return datetime.date(y, a, b)
        if a > 12 and b <= 12:
            return datetime.date(y, b, a)
        if b > 12 and a <= 12:
            return datetime.date(y, a, b)
        return None                                              # 03/04/2026 puede ser día/mes o mes/día: no se adivina
    except (ValueError, TypeError):
        return None


def fechas_junto_a(info: Optional[InfoPDF], patron: str, despues: int = 70) -> List[Tuple[datetime.date, int]]:
    """Fechas que el texto del PDF escribe justo después de una frase clave (p. ej. «Fecha de expedición: 2026/09/03»).
    Es una segunda lectura, sin IA, de lo que más pesa en la decisión. Devuelve (fecha, página)."""
    if info is None or not info.con_texto:
        return []
    rx = re.compile(patron, re.I)
    out: List[Tuple[datetime.date, int]] = []
    for i, t in enumerate(info.paginas, 1):
        if not t:
            continue
        plano = re.sub(r"\s+", " ", t)
        for m in rx.finditer(plano):
            f = _FECHA_TXT.search(plano[m.end(): m.end() + despues])
            d = _fecha_de_coincidencia(f) if f else None
            if d:
                out.append((d, i))
    return out


def fechas_unicas(pares: List[Tuple[datetime.date, int]]) -> List[str]:
    return sorted({d.isoformat() for d, _ in pares})


def fuente_fechas(pares: List[Tuple[datetime.date, int]], info: Optional[InfoPDF]) -> str:
    """De dónde salieron esas fechas: «texto» (texto propio del PDF) u «ocr» (si alguna salió de una página leída por OCR)."""
    return "ocr" if info is not None and any(info.es_ocr(p) for _, p in pares) else "texto"


def fechas_en_texto(t: str) -> List[datetime.date]:
    """Todas las fechas sin ambigüedad que están escritas en un texto (p. ej. la cita que dio la IA)."""
    plano = re.sub(r"\s+", " ", t or "")
    out: List[datetime.date] = []
    for m in _FECHA_TXT.finditer(plano):
        d = _fecha_de_coincidencia(m)
        if d and d not in out:
            out.append(d)
    return out


def fecha_en_cita(fecha, cita: str) -> Optional[bool]:
    """¿La fecha que leyó la IA está escrita en la frase que citó? False si la cita trae fechas pero ninguna es esa (la IA la habría calculado o confundido
    en vez de copiarla); None si no se puede saber (no hay fecha, no hay cita o la cita no trae ninguna fecha que se lea sin ambigüedad)."""
    d = parse_fecha(fecha)
    if d is None or not cita:
        return None
    fechas = fechas_en_texto(cita)
    return (d in fechas) if fechas else None


def numero_en_pdf(numero, info: Optional[InfoPDF]) -> Optional[bool]:
    """¿Esos dígitos aparecen en el texto del PDF (con o sin puntos, guiones o espacios entre ellos)? True / False / None (no se puede saber).
    En un texto de OCR se igualan las confusiones típicas (O/0, l/1, S/5…) y, si no aparece, no se concluye nada: el OCR se equivoca con los dígitos."""
    d = re.sub(r"\D", "", str(numero or ""))
    if len(d) < 5 or info is None or not info.con_texto:
        return None
    pat = re.compile(r"(?<!\d)" + r"[.\-\s,]{0,3}".join(d) + r"(?!\d)")        # hasta 3 separadores: «900.179.351 - 4» trae espacio, guion y espacio
    for i, t in enumerate(info.paginas, 1):
        if not t:
            continue
        if info.es_ocr(i):
            if pat.search(sin_tildes(t).lower().translate(ncv._CONF)):
                return True
        elif pat.search(t):
            return True
    if info.hay_ocr or any(not info.pagina_tiene_texto(i + 1) for i in range(info.n_paginas)):
        return None
    return False


def dv_nit(digitos: str) -> int:
    """Dígito de verificación de un NIT colombiano (algoritmo de la DIAN)."""
    pesos = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)
    s = sum(int(d) * p for d, p in zip(reversed(digitos), pesos))
    r = s % 11
    return r if r in (0, 1) else 11 - r


def comparar_nit(esperado, leido) -> str:
    """igual · igual_sin_dv (uno trae el dígito de verificación y el otro no) · distinto · no_comparable."""
    a, b = re.sub(r"\D", "", str(esperado or "")), re.sub(r"\D", "", str(leido or ""))
    if not a or not b:
        return "no_comparable"
    if a == b:
        return "igual"
    corto, largo = (a, b) if len(a) < len(b) else (b, a)
    if len(largo) == len(corto) + 1 and largo.startswith(corto) and int(largo[-1]) == dv_nit(corto):
        return "igual_sin_dv"
    return "distinto"


_SUFIJOS = set(ncv._SUFIJOS_EMPRESA) | {"ltda", "sca", "eu", "cia", "sl", "spa", "oy", "ab", "as", "nv", "kg", "llp", "lp", "pllc", "cv", "rl", "de", "y"}


def palabras_empresa(s: str) -> List[str]:
    """Palabras que identifican a una empresa, sin la forma societaria («S.A.S.», «Ltda.», «Co., Ltd.»…)."""
    t = sin_tildes(s).lower()
    t = re.sub(r"\b([a-z])\.", r"\1", t)                      # S.A.S. -> sas
    toks = re.sub(r"[^a-z0-9]+", " ", t).split()
    while toks and len(toks[-1]) == 1:                        # «S A S» suelto al final
        toks.pop()
    return [x for x in toks if x not in _SUFIJOS]


def comparar_empresa(esperado: str, leido: str) -> str:
    """igual · parecido (uno trae palabras de más) · distinto · no_comparable."""
    a, b = set(palabras_empresa(esperado)), set(palabras_empresa(leido))
    if not a or not b:
        return "no_comparable"
    if a == b:
        return "igual"
    if a <= b or b <= a:
        return "parecido"
    return "distinto"


def comparar_entidad(esp_nombre: str, esp_nit: str, nombre: str, nit: str, ver_nombre: Optional[bool], ver_nit: Optional[bool],
                     lo_leido: str = "el documento") -> Tuple[str, str]:
    """Compara la razón social y el NIT del trámite con los del documento. Devuelve (estado, detalle). Sin datos del trámite: no aplica."""
    esp_nombre, esp_nit = (esp_nombre or "").strip(), (esp_nit or "").strip()
    if not esp_nombre and not esp_nit:
        return NA, "Escribe la razón social o el NIT del trámite (en «Datos del trámite») para comprobarlo."
    partes: List[Tuple[str, str]] = []
    if esp_nit:
        r = comparar_nit(esp_nit, nit)
        if r in ("igual", "igual_sin_dv"):
            if ver_nit is False:
                partes.append((REV, f"El NIT que leí ({nit}) coincide con el del trámite, pero no lo encontré en el texto del PDF: confírmalo."))
            else:
                partes.append((OK, f"El NIT coincide ({nit})."))
        elif r == "no_comparable":
            partes.append((REV, f"No pude leer el NIT de {lo_leido} para compararlo con el del trámite ({esp_nit})."))
        else:
            partes.append((MAL, f"El NIT de {lo_leido} ({nit}) no es el del trámite ({esp_nit})."))
    if esp_nombre:
        r = comparar_empresa(esp_nombre, nombre)
        if r == "igual":
            if ver_nombre is False:
                partes.append((REV, f"La razón social que leí («{nombre}») coincide con la del trámite, pero no la encontré en el texto del PDF: confírmala."))
            else:
                partes.append((OK, f"La razón social coincide («{nombre}»)."))
        elif r == "parecido":
            partes.append((REV, f"La razón social de {lo_leido} («{nombre}») es parecida a la del trámite («{esp_nombre}»), pero no igual: confírmalo."))
        elif r == "no_comparable":
            partes.append((REV, f"No pude leer la razón social de {lo_leido} para compararla con la del trámite («{esp_nombre}»)."))
        else:
            partes.append((MAL, f"La razón social de {lo_leido} («{nombre}») no es la del trámite («{esp_nombre}»)."))
    estado = MAL if any(e == MAL for e, _ in partes) else (REV if any(e == REV for e, _ in partes) else OK)
    return estado, " ".join(d for _, d in partes)


# =============================================================================================
#  Lectura: PDF + IA -> datos con citas comprobadas
# =============================================================================================
def verificar_grupos(campos: dict, info: InfoPDF, grupos: Dict[str, Tuple[str, str]]) -> Dict[str, Optional[bool]]:
    """Qué de lo que citó la IA está LITERALMENTE en el texto del PDF (True), qué no (False) y qué no se puede saber (None)."""
    v: Dict[str, Optional[bool]] = {}
    for g, (kc, kp) in grupos.items():
        v[g] = cita_en_pdf(campos.get(kc, ""), campos.get(kp), info) if campos.get(kc) else None
    return v


def leer(espec: Espec, pdf_bytes: bytes, ia: Callable[[str, str, Optional[bytes]], str],
         ia_fuerte: Optional[Callable[[str, str, Optional[bytes]], str]] = None) -> Lectura:
    """Lee el PDF, le pide a la IA los datos y comprueba las citas contra el texto del archivo. Si algo falla, `error` dice qué."""
    h = hashlib.sha256(pdf_bytes or b"").hexdigest()[:16]
    lec = Lectura(hash_pdf=h)
    if not pdf_bytes:
        lec.error = "El archivo está vacío."
        return lec
    if len(pdf_bytes) > MAX_BYTES_PDF:
        lec.error = f"El PDF pesa {len(pdf_bytes) / 1048576:.0f} MB: es demasiado para leerlo. Sube solo las páginas que hacen falta."
        return lec
    info = leer_pdf(pdf_bytes)
    lec.info = info
    lec.lectura = ncv.datos_lectura(info)
    if info.error:
        lec.error = info.error
        return lec
    if info.n_paginas == 0:
        lec.error = "El PDF no tiene páginas."
        return lec
    if info.n_paginas > MAX_PAGINAS:
        lec.error = f"El PDF tiene {info.n_paginas} páginas: es demasiado para leerlo. Sube solo las páginas que hacen falta."
        return lec
    ocr = ncv.lanzar_ocr(pdf_bytes, info)                 # las páginas que son imagen se pasan por OCR mientras la IA lee
    crudo, ultimo = None, ""
    for _ in (1, 2):
        try:
            texto = ia(espec.prompt, construir_mensaje(info), pdf_bytes)
        except Exception as e:                                       # noqa: BLE001 — la IA puede fallar de mil maneras: se informa, no se supone
            lec.error = f"No se pudo leer con la IA: {str(e)[:300]}"
            return lec
        try:
            crudo = extraer_json(texto)
            break
        except ErrorLectura as e:
            ultimo = str(e)
    if crudo is None:
        lec.error = f"{ultimo} Vuelve a intentarlo."
        return lec
    ncv.completar_ocr(info, ocr)
    lec.lectura = ncv.datos_lectura(info)
    lec.campos = espec.normalizar(crudo)
    lec.discrepancias = ncr.revisar_texto(lec.campos, info, espec.reglas_texto)
    lec.campos, lec.discrepancias, nota = ncr.escalar(lec.campos, lec.discrepancias, info, espec.reglas_texto, espec.normalizar, extraer_json, ia_fuerte,
                                                      espec.prompt, construir_mensaje(info), pdf_bytes)
    lec.lectura.update(nota)
    lec.verificacion = verificar_grupos(lec.campos, info, espec.grupos_cita)
    lec.verificacion.update(espec.enriquecer(lec.campos, info) or {})
    return lec


def _error(msg: str, clave: str, hash_pdf: str = "", info: Optional[InfoPDF] = None) -> ResultadoDoc:
    r = ResultadoDoc(veredicto=REVISAR, error=msg, hash_pdf=hash_pdf, hoy=hoy_bogota().isoformat(), clave=clave)
    if info is not None:
        r.lectura = {"n_paginas": info.n_paginas, "con_texto": info.con_texto_propio}
    return r


def evaluar_lectura(espec: Espec, lec: Lectura, hoy: Optional[datetime.date] = None, esperado: Optional[dict] = None, params: Optional[dict] = None,
                    ediciones: Optional[dict] = None, confirmado: bool = False) -> ResultadoDoc:
    """Aplica las reglas a una lectura. `ediciones`: datos que la persona corrigió a mano (cuentan como confirmados); `confirmado=True`:
    la persona dice que revisó el documento y todo lo leído está bien. Nunca llama a la IA."""
    if lec.error:
        return _error(lec.error, espec.clave, lec.hash_pdf, lec.info)
    campos, ver = dict(lec.campos), dict(lec.verificacion)
    corregido = False
    for k, v in (ediciones or {}).items():
        if k in espec.editables:
            if campos.get(k) != v:
                campos[k] = v
                corregido = True
            for g in espec.mapa_ver.get(k, ()):
                ver[g] = True
            for o in [x for x in campos if x.endswith("_origen") and k.startswith(x[: -len("_origen")])]:
                campos[o] = ""                                       # lo corrigió la persona: ya no es «lo que leyó el OCR»
    if confirmado:
        ver = {k: True for k in ver}
        for o in [x for x in campos if x.endswith("_origen")]:
            campos[o] = ""
    p = espec.params_por_defecto()
    p.update({k: v for k, v in (params or {}).items() if k in p and v not in (None, "")})
    res = espec.evaluar(campos, hoy or hoy_bogota(), ver, esperado or {}, p, lec.info, confirmado)
    res.clave = espec.clave
    res.hash_pdf, res.lectura = lec.hash_pdf, dict(lec.lectura)
    if corregido or confirmado:
        res.lectura["corregido"] = True
    if not confirmado:                                   # lo que la persona corrigió o confirmó ya no cuenta como «no coinciden»
        ncr.aplicar_discrepancias(res, [d for d in lec.discrepancias if d["campo"] not in (ediciones or {})])
    return res


def analizar(espec: Espec, pdf_bytes: bytes, ia: Callable[[str, str, Optional[bytes]], str], hoy: Optional[datetime.date] = None,
             esperado: Optional[dict] = None, params: Optional[dict] = None, ia_fuerte: Optional[Callable[[str, str, Optional[bytes]], str]] = None) -> ResultadoDoc:
    """Lectura + reglas de una sola vez. Nunca devuelve «SIRVE» si algo falló: un error de lectura sale como «REVISAR» con el motivo."""
    return evaluar_lectura(espec, leer(espec, pdf_bytes, ia, ia_fuerte), hoy, esperado, params)


def componer(clave: str, criterios: List[Criterio], campos: dict, ver: dict, hoy: datetime.date, avisos: Optional[List[str]] = None,
             umbral_lectura_pobre: int = 5) -> ResultadoDoc:
    """Arma el resultado a partir de los criterios: un solo «no cumple» basta para NO SIRVE; si no, cualquier «revisar» deja el REVISAR."""
    res = ResultadoDoc(criterios=criterios, campos=campos, verificacion=ver, hoy=hoy.isoformat(), clave=clave, avisos=list(avisos or []))
    mal = [x for x in criterios if x.estado == MAL]
    rev = [x for x in criterios if x.estado == REV]
    res.n_aplican = sum(1 for x in criterios if x.estado != NA)
    res.motivos = [x.detalle for x in sorted(mal, key=lambda x: x.n)]
    res.por_confirmar = [x.detalle for x in rev]
    if len(rev) >= umbral_lectura_pobre:
        res.por_confirmar = ["No pude leer datos suficientes del documento (¿escaneo borroso o no es el documento que se esperaba?): revísalo a mano."]
    res.veredicto = NO_SIRVE if mal else (REVISAR if res.por_confirmar else SIRVE)
    return res


def a_dict(res: ResultadoDoc) -> dict:
    """Versión sencilla (para guardar en la sesión o en un informe)."""
    return {"clave": res.clave, "veredicto": res.veredicto, "motivos": res.motivos, "por_confirmar": res.por_confirmar, "avisos": res.avisos, "hoy": res.hoy,
            "criterios": [{"n": x.n, "criterio": x.nombre, "estado": x.estado, "detalle": x.detalle, "pagina": x.pagina} for x in res.criterios],
            "error": res.error, "lectura": res.lectura, "campos": res.campos}


# =============================================================================================
#  Informe en Excel
# =============================================================================================
def informe_xlsx(espec: Espec, resultados: List[Tuple[str, ResultadoDoc]]) -> bytes:
    """Excel con el veredicto de cada documento, sus criterios y los datos que se leyeron."""
    import xlsxwriter
    bio = io.BytesIO()
    wb = xlsxwriter.Workbook(bio, {"in_memory": True})
    f_h = wb.add_format({"bold": True, "bg_color": "#0b1d3a", "font_color": "#ffffff", "border": 1, "text_wrap": True, "valign": "top"})
    f_c = wb.add_format({"text_wrap": True, "valign": "top", "border": 1})
    colores = {SIRVE: "#dcfce7", NO_SIRVE: "#fee2e2", REVISAR: "#fef9c3", OK: "#dcfce7", MAL: "#fee2e2", REV: "#fef9c3", NA: "#f1f5f9"}
    f_col = {k: wb.add_format({"text_wrap": True, "valign": "top", "border": 1, "bold": True, "bg_color": v}) for k, v in colores.items()}

    def hoja(nombre, cab, filas, anchos, col_estado=None):
        ws = wb.add_worksheet(nombre)
        for j, c in enumerate(cab):
            ws.write(0, j, c, f_h)
        for i, fila in enumerate(filas, start=1):
            for j, v in enumerate(fila):
                ws.write(i, j, v, f_col.get(v, f_c) if j == col_estado else f_c)
        for j, w in enumerate(anchos):
            ws.set_column(j, j, w)
        ws.freeze_panes(1, 0)

    resumen, criterios, datos = [], [], []
    for nombre, r in resultados:
        if r.veredicto == NO_SIRVE:
            texto = " ".join(r.motivos)
        elif r.veredicto == REVISAR:
            texto = r.error or " ".join(r.por_confirmar)
        else:
            texto = f"Cumple los {r.n_aplican} criterios que aplican."
        if r.avisos:
            texto += "  ·  Avisos: " + " ".join(r.avisos)
        resumen.append([nombre, r.veredicto, texto, r.hoy])
        for x in r.criterios:
            criterios.append([nombre, x.n, x.nombre, x.estado, x.detalle, x.pagina or ""])
        for k, etq in espec.etiquetas:
            if r.campos:
                datos.append([nombre, etq, valor_legible(r.campos.get(k))])
    hoja("Resumen", ["Archivo", "Veredicto", "Motivo", "Fecha de referencia"], resumen, [42, 14, 100, 18], col_estado=1)
    hoja("Criterios", ["Archivo", "N°", "Criterio", "Resultado", "Detalle", "Pág."], criterios, [42, 5, 48, 12, 100, 6], col_estado=3)
    hoja("Datos leídos", ["Archivo", "Dato", "Valor"], datos, [42, 40, 80])
    wb.close()
    return bio.getvalue()

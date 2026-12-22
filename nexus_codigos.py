# -*- coding: utf-8 -*-
"""
nexus_codigos.py — Motor de búsqueda y verificación de códigos UDI-DI / GMDN para NexusCore.

REGLAS DE DISEÑO (son las reglas de trabajo de Harry, no se negocian):
  1. NUNCA se deduce, completa ni "corrige" un código (ni por secuencia, ni por dígito de control).
     Solo se reporta lo que una fuente pública devuelve tal cual, con su evidencia.
  2. Cada candidato trae: fuente, enlace de verificación, tipo de coincidencia de la referencia,
     afinidad del fabricante y un nivel de confianza (ALTA / MEDIA / BAJA).
  3. "No encontrado" ≠ "no existe": una base nacional solo conoce lo que se registró en ella.
     Y "error de red" jamás se presenta como "no encontrado".
  4. Todo es de SOLO LECTURA sobre APIs / páginas públicas, con pausas y reintentos educados.

FUENTES CON CONECTOR PROPIO (probadas en vivo):
  - openFDA UDI (API pública de la FDA) -> busca por referencia/catálogo/modelo y trae DI, GMDN y estado.
  - AccessGUDID API v3 (NIH/NLM)         -> verifica un DI y a qué referencia pertenece.
  - NMPA UDI (China)                      -> busca por "modelo/especificación" o "número de catálogo".
Otras fuentes (EUDAMED, GMDN Agency, Corea MFDS, GS1…) se entregan como enlaces de verificación
manual (ver `enlaces_verificacion`) o se inyectan como funciones externas (p. ej. el scraper de
EUDAMED que ya tiene la app).

Solo usa `requests` (ya está en la app). Sin dependencias nuevas.
"""
from __future__ import annotations

import re
import time
import threading
import urllib.parse
from typing import Callable, Dict, Iterable, List, Optional

import requests

VERSION_MOTOR = "1.0"
_UA = "NexusCore/1.0 (consulta de solo lectura; asuntos regulatorios)"

URL_OPENFDA_UDI = "https://api.fda.gov/device/udi.json"
URL_GUDID_LOOKUP = "https://accessgudid.nlm.nih.gov/api/v3/devices/lookup.json"
URL_NMPA_LISTA = "https://udi.nmpa.gov.cn/getDeviceList.html"
URL_NMPA_HOME = "https://udi.nmpa.gov.cn/"

# ----------------------------------------------------------------------------------------
# Utilidades de texto
# ----------------------------------------------------------------------------------------
_SUFIJOS_EMPRESA = {
    "INC", "INCORPORATED", "LLC", "LTD", "LIMITED", "GMBH", "AG", "SA", "SAS", "SRL", "S", "A", "AS",
    "CO", "CORP", "CORPORATION", "COMPANY", "PLC", "BV", "NV", "KG", "OY", "AB", "SPA", "LP", "LLP",
    "PTE", "PVT", "PRIVATE", "SL", "SLU", "SARL", "KK", "THE", "OF", "AND", "Y", "DE", "DEL", "LA",
    "EL", "GROUP", "HOLDING", "HOLDINGS", "INTERNATIONAL", "INTL", "MEDICAL", "MEDICALS", "TECHNOLOGY",
    "TECHNOLOGIES", "SYSTEMS", "DEVICES", "INDUSTRIES", "MANUFACTURING", "MFG", "CORPORATIVO", "LTDA",
}
# palabras que, aunque genéricas, si son lo ÚNICO que hay, se conservan
_GENERICAS_SI_UNICAS = {"MEDICAL", "TECHNOLOGY", "SYSTEMS", "INTERNATIONAL", "GROUP"}


def clave_ref(texto) -> str:
    """Clave COMPACTA para comparar referencias: mayúsculas y solo letras/números.
    'H50-0510' y 'H50 0510' -> 'H500510'. Solo sirve para COMPARAR, nunca para escribir códigos."""
    return re.sub(r"[^A-Z0-9]", "", str(texto or "").upper())


def _tokens_empresa(nombre) -> set:
    base = re.sub(r"[^A-Z0-9 ]", " ", str(nombre or "").upper().replace("&", " AND "))
    toks = [t for t in base.split() if t]
    utiles = {t for t in toks if t not in _SUFIJOS_EMPRESA}
    if not utiles:
        utiles = {t for t in toks if t in _GENERICAS_SI_UNICAS} or set(toks)
    return utiles


def afinidad_empresa(a, b) -> Optional[float]:
    """0..1 — qué tanto se parecen dos nombres de empresa. None si falta alguno.
    `a` puede ser una lista de nombres (varios fabricantes del registro): se toma la mejor afinidad."""
    if isinstance(a, (list, tuple, set)):
        vals = [afinidad_empresa(x, b) for x in a]
        vals = [v for v in vals if v is not None]
        return max(vals) if vals else None
    if not str(a or "").strip() or not str(b or "").strip():
        return None
    ta, tb = _tokens_empresa(a), _tokens_empresa(b)
    if not ta or not tb:
        return None
    inter = len(ta & tb)
    if inter:
        return round(inter / min(len(ta), len(tb)), 2) if inter == min(len(ta), len(tb)) else round(inter / len(ta | tb), 2)
    # un nombre contenido dentro del otro (p. ej. 'WIDEX' en 'WIDEXA/S')
    ca, cb = clave_ref(a), clave_ref(b)
    if len(ca) >= 4 and len(cb) >= 4 and (ca in cb or cb in ca):
        return 0.6
    return 0.0


def tipo_coincidencia(ref_buscada, ref_fuente) -> str:
    """'exacta' | 'equivalente' (mismo código con otro formato: guiones/espacios) | 'parcial' | 'ninguna'."""
    a, b = str(ref_buscada or "").strip().upper(), str(ref_fuente or "").strip().upper()
    if not a or not b:
        return "ninguna"
    if a == b:
        return "exacta"
    ka, kb = clave_ref(a), clave_ref(b)
    if ka and ka == kb:
        return "equivalente"
    if len(ka) >= 5 and len(kb) >= 5 and (ka in kb or kb in ka):
        return "parcial"
    return "ninguna"


# ----------------------------------------------------------------------------------------
# Códigos GS1 / agencias emisoras (solo información: NO se usa para modificar códigos)
# ----------------------------------------------------------------------------------------
def agencia_probable(di) -> str:
    d = str(di or "").strip()
    if not d:
        return ""
    if d.startswith("+"):
        return "HIBCC"
    if d[0] in "=&":
        return "ICCBBA"
    if re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", d):
        return "GS1"
    return "Desconocida"


def gtin_digito_control_valido(di) -> Optional[bool]:
    """True/False si es un GTIN-8/12/13/14 con dígito de control correcto/incorrecto; None si no aplica.
    ES SOLO UNA ALERTA INFORMATIVA: jamás se usa para corregir ni completar un código."""
    d = str(di or "").strip()
    if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", d):
        return None
    cuerpo, dv = d[:-1], int(d[-1])
    suma = 0
    for i, ch in enumerate(reversed(cuerpo)):
        suma += int(ch) * (3 if i % 2 == 0 else 1)
    return (10 - suma % 10) % 10 == dv


_GS1_PREFIJOS = [
    (0, 139, "EE. UU. / Canadá (GS1 US)"), (300, 379, "Francia (GS1 France)"), (400, 440, "Alemania (GS1 Germany)"),
    (450, 459, "Japón (GS1 Japan)"), (490, 499, "Japón (GS1 Japan)"), (460, 469, "Rusia"), (471, 471, "Taiwán"),
    (489, 489, "Hong Kong"), (500, 509, "Reino Unido (GS1 UK)"), (520, 521, "Grecia"), (539, 539, "Irlanda"),
    (540, 549, "Bélgica / Luxemburgo"), (560, 560, "Portugal"), (570, 579, "Dinamarca"), (590, 590, "Polonia"),
    (640, 649, "Finlandia"), (690, 699, "China (GS1 China)"), (700, 709, "Noruega"), (729, 729, "Israel"),
    (730, 739, "Suecia"), (750, 750, "México"), (754, 755, "Canadá"), (760, 769, "Suiza"), (770, 771, "Colombia"),
    (773, 773, "Uruguay"), (775, 775, "Perú"), (778, 779, "Argentina"), (780, 780, "Chile"), (786, 786, "Ecuador"),
    (789, 790, "Brasil"), (800, 839, "Italia (GS1 Italy)"), (840, 849, "España (GS1 Spain)"), (858, 858, "Eslovaquia"),
    (859, 859, "Chequia"), (868, 869, "Turquía"), (870, 879, "Países Bajos"), (880, 880, "Corea del Sur (GS1 Korea)"),
    (885, 885, "Tailandia"), (888, 888, "Singapur"), (890, 890, "India"), (893, 893, "Vietnam"), (899, 899, "Indonesia"),
    (900, 919, "Austria"), (930, 939, "Australia"), (940, 949, "Nueva Zelanda"), (955, 955, "Malasia"),
]


def gs1_origen_orientativo(di) -> str:
    """País de la organización GS1 que asignó el prefijo (orientativo; ayuda a decidir en qué base buscar)."""
    d = str(di or "").strip()
    if not re.fullmatch(r"\d{12}|\d{13}|\d{14}", d):
        return ""
    gtin13 = d[1:] if len(d) == 14 else ("0" + d if len(d) == 12 else d)
    try:
        p = int(gtin13[:3])
    except ValueError:
        return ""
    for lo, hi, pais in _GS1_PREFIJOS:
        if lo <= p <= hi:
            return pais
    return ""


# ----------------------------------------------------------------------------------------
# Capa de red (educada y honesta con los errores)
# ----------------------------------------------------------------------------------------
_lock_red = threading.Lock()
_ultimo_golpe: Dict[str, float] = {}


def _pausa_cortes(host: str, intervalo: float):
    with _lock_red:
        ahora = time.time()
        espera = intervalo - (ahora - _ultimo_golpe.get(host, 0))
        if espera > 0:
            time.sleep(espera)
        _ultimo_golpe[host] = time.time()


def _pedir(metodo, url, *, params=None, data=None, headers=None, sesion=None, timeout=25,
           reintentos=3, intervalo=0.35):
    """Devuelve (status_http | None, texto | None, error | None). Reintenta 429/5xx/cortes con espera creciente."""
    host = urllib.parse.urlparse(url).netloc
    cli = sesion or requests
    h = {"User-Agent": _UA, "Accept": "application/json, text/plain, */*"}
    if headers:
        h.update(headers)
    ultimo_err = None
    for intento in range(reintentos + 1):
        try:
            _pausa_cortes(host, intervalo)
            r = cli.request(metodo, url, params=params, data=data, headers=h, timeout=timeout)
            if r.status_code in (429, 500, 502, 503, 504) and intento < reintentos:
                time.sleep(4 * (intento + 1))
                ultimo_err = f"HTTP {r.status_code}"
                continue
            return r.status_code, r.text, None
        except requests.RequestException as e:
            ultimo_err = f"{type(e).__name__}: {str(e)[:120]}"
            if intento < reintentos:
                time.sleep(3 * (intento + 1))
    return None, None, ultimo_err or "sin respuesta"


def _json(texto):
    import json
    try:
        return json.loads(texto)
    except Exception:
        return None


# ----------------------------------------------------------------------------------------
# Candidato estándar
# ----------------------------------------------------------------------------------------
def _candidato(**kw) -> dict:
    base = {
        "referencia_buscada": "", "fuente": "", "udi_di": "", "agencia": "", "tipo_di": "",
        "referencia_fuente": "", "fabricante_fuente": "", "marca": "", "descripcion": "",
        "gmdn_codigo": "", "gmdn_termino": "", "gmdn_estado": "",
        "estado_comercial": "", "cantidad_envase": "", "tipo_envase": "", "di_unidad": "",
        "coincidencia_ref": "", "afinidad_fabricante": None, "confianza": "", "url": "", "nota": "",
        "alertas": "",
    }
    base.update(kw)
    return base


def crear_candidato(referencia_buscada, fuente, udi_di, agencia="", referencia_fuente="", fabricante_fuente="",
                    descripcion="", fabricante_cliente=None, url="", tipo_di="Primary", nota="", **extra) -> dict:
    """Para conectores externos (p. ej. el scraper de EUDAMED de la app): arma un candidato ya clasificado."""
    c = _candidato(referencia_buscada=str(referencia_buscada).strip(), fuente=fuente, udi_di=str(udi_di).strip(),
                   agencia=agencia or agencia_probable(udi_di), tipo_di=tipo_di, referencia_fuente=str(referencia_fuente or "").strip(),
                   fabricante_fuente=fabricante_fuente or "", descripcion=descripcion or "", url=url, nota=nota)
    c.update({k: v for k, v in extra.items() if k in c})
    return _clasificar(c, fabricante_cliente)


def resultado_fuente(estado: str, candidatos: Optional[List[dict]] = None, detalle: str = "") -> dict:
    """Formato que debe devolver cada fuente externa por referencia: estado 'ok' | 'sin_resultados' | 'error'."""
    return {"estado": estado, "candidatos": _ordenar(candidatos or []), "detalle": detalle}


def _clasificar(c: dict, fabricante: Optional[str]) -> dict:
    """Pone coincidencia/afinidad/confianza/alertas a un candidato ya cargado."""
    c["coincidencia_ref"] = tipo_coincidencia(c["referencia_buscada"], c["referencia_fuente"])
    c["afinidad_fabricante"] = afinidad_empresa(fabricante, c["fabricante_fuente"]) if fabricante else None
    alertas = []
    ok_ctrl = gtin_digito_control_valido(c["udi_di"]) if (c["agencia"] or "GS1") == "GS1" else None
    if ok_ctrl is False:
        alertas.append("El dígito de control GS1 de este código no cuadra (revisar con el fabricante; NO se corrige).")
    est = (c.get("estado_comercial") or "").lower()
    if "not in commercial" in est or "no comercial" in est:
        alertas.append("La fuente lo marca fuera de distribución comercial.")
    if (c.get("gmdn_estado") or "").lower() in ("obsoleto", "obsolete"):
        alertas.append("El código GMDN figura OBSOLETO en la fuente.")
    c["alertas"] = " | ".join(alertas)

    m, af = c["coincidencia_ref"], c["afinidad_fabricante"]
    if m in ("exacta", "equivalente"):
        if af is None:
            conf = "MEDIA"
        elif af >= 0.5:
            conf = "ALTA"
        elif af >= 0.25:
            conf = "MEDIA"
        else:
            conf = "BAJA"
    elif m == "parcial":
        conf = "BAJA"
    else:
        conf = "BAJA"
    if m == "equivalente" and conf == "ALTA":
        c["nota"] = (c["nota"] + " " if c["nota"] else "") + "La referencia coincide cambiando solo guiones/espacios."
    if af is not None and af < 0.25 and m in ("exacta", "equivalente"):
        c["nota"] = (c["nota"] + " " if c["nota"] else "") + "La referencia coincide pero la empresa de la fuente es otra: confirmar que es el mismo producto."
    c["confianza"] = conf
    return c


def _grupo_producto(c: dict) -> str:
    """DI de la unidad a la que pertenece el candidato (un DI de caja apunta al DI de su unidad)."""
    if c.get("tipo_di") == "Package" and c.get("di_unidad"):
        return c["di_unidad"]
    return c.get("udi_di", "")


_ORDEN_CONF = {"ALTA": 0, "MEDIA": 1, "BAJA": 2, "": 3}
_ORDEN_TIPO = {"Primary": 0, "Unit of Use": 1, "Package": 2}


def _ordenar(cands: List[dict]) -> List[dict]:
    return sorted(cands, key=lambda c: (_ORDEN_CONF.get(c["confianza"], 3), _ORDEN_TIPO.get(c["tipo_di"], 3),
                                        c["fuente"], c["udi_di"]))


# ----------------------------------------------------------------------------------------
# FUENTE 1 — openFDA UDI (+ detalle GUDID)
# ----------------------------------------------------------------------------------------
def _limpiar_para_consulta(ref) -> str:
    return re.sub(r'["\\\n\r]', " ", str(ref or "")).strip()


def _registros_openfda_a_candidatos(registros: List[dict], ref_buscada: str, fabricante: Optional[str]) -> List[dict]:
    salida = []
    for r in registros or []:
        refs_fuente = []
        for campo in ("catalog_number", "version_or_model_number"):
            v = (r.get(campo) or "").strip()
            if v and v not in refs_fuente:
                refs_fuente.append(v)
        # la referencia de la fuente que mejor coincide con la buscada
        mejor, mejor_tipo = (refs_fuente[0] if refs_fuente else ""), "ninguna"
        orden = {"exacta": 3, "equivalente": 2, "parcial": 1, "ninguna": 0}
        for rf in refs_fuente:
            t = tipo_coincidencia(ref_buscada, rf)
            if orden[t] > orden[mejor_tipo]:
                mejor, mejor_tipo = rf, t
        if mejor_tipo == "ninguna":
            continue
        gm = (r.get("gmdn_terms") or [])
        g0 = gm[0] if gm else {}
        otros_gmdn = ", ".join(f"{g.get('code')} ({g.get('name')})" for g in gm[1:]) if len(gm) > 1 else ""
        est_gmdn = {"active": "Activo", "obsolete": "Obsoleto"}.get(str(g0.get("code_status", "")).lower(), g0.get("code_status", ""))
        ids = r.get("identifiers") or []
        for ident in ids:
            di = str(ident.get("id") or "").strip()
            if not di:
                continue
            c = _candidato(
                referencia_buscada=ref_buscada, fuente="FDA · GUDID (openFDA)", udi_di=di,
                agencia=ident.get("issuing_agency") or agencia_probable(di),
                tipo_di=ident.get("type") or "", referencia_fuente=mejor,
                fabricante_fuente=r.get("company_name") or "", marca=r.get("brand_name") or "",
                descripcion=" ".join(str(r.get("device_description") or "").split()),
                gmdn_codigo=str(g0.get("code") or ""), gmdn_termino=g0.get("name") or "", gmdn_estado=est_gmdn,
                estado_comercial=r.get("commercial_distribution_status") or "",
                cantidad_envase=str(ident.get("quantity_per_package") or ""),
                tipo_envase=ident.get("package_type") or "", di_unidad=str(ident.get("unit_of_use_id") or ""),
                url=f"https://accessgudid.nlm.nih.gov/devices/{di}",
                nota=("Otros GMDN: " + otros_gmdn) if otros_gmdn else "",
            )
            salida.append(_clasificar(c, fabricante))
    return salida


def buscar_openfda(referencias: Iterable[str], fabricante: Optional[str] = None, api_key: Optional[str] = None,
                   progreso: Optional[Callable[[int, int, str], None]] = None, tam_lote: int = 10) -> Dict[str, dict]:
    """Busca cada referencia en la base UDI de la FDA (GUDID) por número de catálogo y por modelo.
    Agrupa referencias en lotes (pocas peticiones) y descarta lo que no coincide.
    Devuelve {referencia: {"estado": 'ok'|'sin_resultados'|'error', "candidatos": [...], "detalle": str}}"""
    refs = [str(r).strip() for r in referencias if str(r or "").strip()]
    unicas = list(dict.fromkeys(refs))
    resultado: Dict[str, dict] = {r: {"estado": "sin_resultados", "candidatos": [], "detalle": ""} for r in unicas}

    def consultar(lista: List[str], limite=100, saltar=0):
        busq = [f'catalog_number:"{_limpiar_para_consulta(r)}"' for r in lista] + \
               [f'version_or_model_number:"{_limpiar_para_consulta(r)}"' for r in lista]
        params = {"search": " OR ".join(busq), "limit": limite}
        if saltar:
            params["skip"] = saltar
        if api_key:
            params["api_key"] = api_key
        st, txt, err = _pedir("GET", URL_OPENFDA_UDI, params=params)
        if st == 404:
            return "vacio", [], 0, ""
        if st != 200:
            return "error", [], 0, err or f"HTTP {st}"
        j = _json(txt) or {}
        return "ok", j.get("results", []), (j.get("meta", {}).get("results", {}) or {}).get("total", 0), ""

    hechos = 0
    for i in range(0, len(unicas), max(1, tam_lote)):
        lote = unicas[i:i + tam_lote]
        estado, regs, total, err = consultar(lote)
        if estado == "ok" and total > len(regs):
            # el lote devolvió más de lo que cabe en una página: se pide ref por ref (con paginación)
            regs = []
            for r in lote:
                e2, rr, t2, er2 = consultar([r])
                if e2 == "error":
                    estado, err = "error", er2
                    break
                regs_r = list(rr)
                saltar = len(regs_r)
                while e2 == "ok" and t2 > saltar and saltar < 1000:
                    e3, rr3, _, _ = consultar([r], saltar=saltar)
                    if e3 != "ok" or not rr3:
                        break
                    regs_r += rr3
                    saltar += len(rr3)
                regs += regs_r
        for r in lote:
            if estado == "error":
                resultado[r] = {"estado": "error", "candidatos": [], "detalle": f"Error de red/servidor: {err}"}
                continue
            cands = _registros_openfda_a_candidatos(regs, r, fabricante) if estado == "ok" else []
            # sin duplicados exactos
            vistos, unic = set(), []
            for c in cands:
                k = (c["udi_di"], c["referencia_fuente"])
                if k not in vistos:
                    vistos.add(k)
                    unic.append(c)
            resultado[r] = {"estado": "ok" if unic else "sin_resultados", "candidatos": _ordenar(unic), "detalle": ""}
            hechos += 1
        if progreso:
            progreso(min(i + len(lote), len(unicas)), len(unicas), "FDA (GUDID)")
    return resultado


# ----------------------------------------------------------------------------------------
# FUENTE 2 — AccessGUDID API v3: verificar un DI
# ----------------------------------------------------------------------------------------
def consultar_gudid_por_di(di: str) -> dict:
    """Consulta el registro de UN DI en GUDID. {"estado": 'ok'|'no_existe'|'error', "datos": {...}}"""
    d = str(di or "").strip()
    if not d:
        return {"estado": "error", "datos": {}, "detalle": "DI vacío"}
    st, txt, err = _pedir("GET", URL_GUDID_LOOKUP, params={"di": d})
    if st == 404:
        return {"estado": "no_existe", "datos": {}, "detalle": ""}
    if st != 200:
        return {"estado": "error", "datos": {}, "detalle": err or f"HTTP {st}"}
    j = _json(txt) or {}
    dev = ((j.get("gudid") or {}).get("device")) or {}
    gm = (((dev.get("gmdnTerms") or {}).get("gmdn")) or [])
    g0 = gm[0] if gm else {}
    ids = ((dev.get("identifiers") or {}).get("identifier")) or []
    tipo = next((i.get("deviceIdType") for i in ids if str(i.get("deviceId")) == d), "")
    agencia = next((i.get("deviceIdIssuingAgency") for i in ids if str(i.get("deviceId")) == d), "")
    datos = {
        "udi_di": d, "tipo_di": tipo or "", "agencia": agencia or agencia_probable(d),
        "referencia_catalogo": (dev.get("catalogNumber") or "").strip(),
        "referencia_modelo": (dev.get("versionModelNumber") or "").strip(),
        "fabricante_fuente": dev.get("companyName") or "", "marca": dev.get("brandName") or "",
        "descripcion": " ".join(str(dev.get("deviceDescription") or "").split()),
        "gmdn_codigo": str(g0.get("gmdnCode") or ""), "gmdn_termino": g0.get("gmdnPTName") or "",
        "gmdn_estado": {"active": "Activo", "obsolete": "Obsoleto"}.get(str(g0.get("gmdnCodeStatus", "")).lower(), g0.get("gmdnCodeStatus", "")),
        "estado_comercial": dev.get("deviceCommDistributionStatus") or "",
        "url": f"https://accessgudid.nlm.nih.gov/devices/{d}",
    }
    return {"estado": "ok", "datos": datos, "detalle": ""}


def verificar_di(di: str, referencia: Optional[str] = None, fabricante: Optional[str] = None,
                 consultar_nmpa_tambien="auto") -> dict:
    """Contrasta un UDI-DI que viene de un documento/cliente con las bases públicas.
    Devuelve: {"veredicto": ..., "detalle": ..., "fuente": ..., "datos": {...}, "alertas": [...]}
    Veredictos:
      CONFIRMADO            la base lo tiene y pertenece a la MISMA referencia (y empresa afín)
      REFERENCIA_DISTINTA   la base lo tiene pero asignado a OTRA referencia  <- ¡ojo! (puede ser de otro producto)
      EMPRESA_DISTINTA      misma referencia pero la empresa de la base es otra
      NO_ENCONTRADO         ninguna base consultada lo tiene (no prueba que sea falso: puede no ser de EE. UU./China)
      ERROR                 falló la consulta (no concluir nada)"""
    d = str(di or "").strip()
    alertas = []
    ctrl = gtin_digito_control_valido(d)
    if ctrl is False:
        alertas.append("El dígito de control GS1 no cuadra (el código podría estar mal digitado; NO se corrige).")
    origen = gs1_origen_orientativo(d)
    errores = []

    g = consultar_gudid_por_di(d)
    if g["estado"] == "ok":
        x = g["datos"]
        refs_fuente = list(dict.fromkeys(r for r in (x["referencia_catalogo"], x["referencia_modelo"]) if r))
        if referencia:
            tipos = [tipo_coincidencia(referencia, r) for r in refs_fuente]
            coincide = any(t in ("exacta", "equivalente") for t in tipos)
        else:
            coincide = None
        af = afinidad_empresa(fabricante, x["fabricante_fuente"]) if fabricante else None
        if coincide is False:
            ver = "REFERENCIA_DISTINTA"
            det = f"En GUDID este DI pertenece a la referencia {' / '.join(refs_fuente) or '(sin referencia)'}, no a {referencia}."
        elif coincide and af is not None and af < 0.25:
            ver = "EMPRESA_DISTINTA"
            det = f"La referencia coincide, pero la empresa en GUDID es {x['fabricante_fuente']}."
        else:
            ver = "CONFIRMADO"
            det = "Existe en GUDID" + (" y corresponde a la misma referencia." if coincide else ".")
        return {"veredicto": ver, "detalle": det, "fuente": "FDA · GUDID", "datos": x, "alertas": alertas, "origen_gs1": origen}
    if g["estado"] == "error":
        errores.append("GUDID: " + g["detalle"])

    # NMPA es más lenta (1 consulta cada ~2 s): en modo "auto" solo se usa si el prefijo GS1 apunta a China
    usar_nmpa = (origen.startswith("China") if consultar_nmpa_tambien == "auto" else bool(consultar_nmpa_tambien))
    if usar_nmpa and re.fullmatch(r"\d{8,14}", d):
        n = buscar_nmpa_por_di(d)
        if n["estado"] == "ok" and n["filas"]:
            f0 = n["filas"][0]
            esp = f0.get("referencia_fuente", "")
            if referencia and tipo_coincidencia(referencia, esp) not in ("exacta", "equivalente"):
                return {"veredicto": "REFERENCIA_DISTINTA",
                        "detalle": f"En NMPA (China) este DI pertenece al modelo «{esp}», no a {referencia}.",
                        "fuente": "NMPA (China)", "datos": f0, "alertas": alertas, "origen_gs1": origen}
            return {"veredicto": "CONFIRMADO", "detalle": "Existe en la base UDI de China (NMPA).",
                    "fuente": "NMPA (China)", "datos": f0, "alertas": alertas, "origen_gs1": origen}
        if n["estado"] == "error":
            errores.append("NMPA: " + n["detalle"])

    if errores:
        return {"veredicto": "ERROR", "detalle": "No se pudo concluir: " + "; ".join(errores), "fuente": "",
                "datos": {}, "alertas": alertas, "origen_gs1": origen}
    pista = f" El prefijo GS1 apunta a: {origen}." if origen else ""
    return {"veredicto": "NO_ENCONTRADO",
            "detalle": "No aparece en GUDID (FDA)" + (" ni en NMPA (China)" if usar_nmpa else "") +
                       ". Eso NO prueba que sea inválido: puede estar registrado solo en otra base (p. ej. EUDAMED, Corea)." + pista,
            "fuente": "", "datos": {}, "alertas": alertas, "origen_gs1": origen}


# ----------------------------------------------------------------------------------------
# FUENTE 3 — NMPA (China): base UDI oficial
# ----------------------------------------------------------------------------------------
_NMPA_SESION: Dict[str, object] = {"s": None, "t": 0.0}


def _nmpa_sesion():
    """Una sola sesión (cookie) para toda la tanda; se renueva a los 15 minutos."""
    with _lock_red:
        if _NMPA_SESION["s"] is not None and time.time() - float(_NMPA_SESION["t"]) < 900:
            return _NMPA_SESION["s"]
    s = requests.Session()
    try:
        s.get(URL_NMPA_HOME, headers={"User-Agent": _UA}, timeout=25)
    except requests.RequestException:
        pass
    with _lock_red:
        _NMPA_SESION["s"], _NMPA_SESION["t"] = s, time.time()
    return s


def _nmpa_consultar(query: str, sesion=None, filas=15, pagina=1) -> dict:
    s = sesion or _nmpa_sesion()
    st, txt, err = _pedir("POST", URL_NMPA_LISTA, sesion=s, intervalo=1.6, reintentos=2,
                          data={"query": query, "searchType": "2", "rows": str(filas), "page": str(pagina)},
                          headers={"Referer": URL_NMPA_HOME, "X-Requested-With": "XMLHttpRequest"})
    if st == 429:
        return {"estado": "error", "filas": [], "detalle": "La base china limitó la frecuencia de consultas (429). Reintentar en unos minutos."}
    if st != 200:
        return {"estado": "error", "filas": [], "detalle": err or f"HTTP {st}"}
    j = _json(txt)
    if not isinstance(j, dict) or "rows" not in j:
        return {"estado": "error", "filas": [], "detalle": "Respuesta inesperada de la base china."}
    out = []
    for r in j.get("rows") or []:
        di = str(r.get("primaryDeviceId") or "").strip()
        out.append({
            "udi_di": di, "agencia": r.get("agencyName") or agencia_probable(di), "tipo_di": "Primary",
            "referencia_fuente": (r.get("specification") or "").strip(),
            "fabricante_fuente": r.get("companyName") or "", "descripcion": r.get("productName") or "",
            "estado_comercial": "" if (r.get("deviceEndDateStatus") or "--") in ("--", "") else str(r.get("deviceEndDateStatus")),
            "cantidad_envase": str(r.get("deviceCount") or ""),
            "url": "https://udi.nmpa.gov.cn/",
        })
    return {"estado": "ok", "filas": out, "total": j.get("records", len(out)), "detalle": ""}


def buscar_nmpa_por_di(di: str, sesion=None) -> dict:
    return _nmpa_consultar(f'PRIMARY_DEVICE_ID:("{_limpiar_para_consulta(di)}")', sesion)


def buscar_nmpa(referencias: Iterable[str], empresa_china: Optional[str] = None,
                progreso: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, dict]:
    """Busca cada referencia por «modelo/especificación» o «número de catálogo» en la base UDI de China.
    `empresa_china`: nombre en chino del registrante si se conoce (mejora la precisión)."""
    refs = list(dict.fromkeys(str(r).strip() for r in referencias if str(r or "").strip()))
    sesion = _nmpa_sesion()
    res: Dict[str, dict] = {}
    for i, ref in enumerate(refs, 1):
        r = _limpiar_para_consulta(ref)
        q = f'SPECIFICATION:("{r}") or CATALOG_NUMBER:("{r}")'
        if empresa_china:
            q = f'({q}) and COMPANY_NAME:(*{_limpiar_para_consulta(empresa_china)}*)'
        out = _nmpa_consultar(q, sesion)
        if out["estado"] != "ok":
            res[ref] = {"estado": "error", "candidatos": [], "detalle": out["detalle"]}
        else:
            cands = []
            for f in out["filas"]:
                c = _candidato(referencia_buscada=ref, fuente="China · NMPA (UDI)", **f)
                c = _clasificar(c, None)
                # el nombre de la empresa viene en chino: la afinidad no aplica
                if c["coincidencia_ref"] in ("exacta", "equivalente"):
                    c["confianza"] = "MEDIA"
                    c["nota"] = ((c["nota"] + " ") if c["nota"] else "") + "Empresa en chino: confirmar que es el fabricante."
                if c["coincidencia_ref"] != "ninguna":
                    cands.append(c)
            res[ref] = {"estado": "ok" if cands else "sin_resultados", "candidatos": _ordenar(cands), "detalle": ""}
        if progreso:
            progreso(i, len(refs), "China (NMPA)")
    return res


# ----------------------------------------------------------------------------------------
# Orquestador: varias fuentes -> un resultado por referencia
# ----------------------------------------------------------------------------------------
def buscar_codigos(referencias: Iterable[str], fabricante: Optional[str] = None,
                   usar_fda: bool = True, usar_nmpa: bool = False, empresa_china: Optional[str] = None,
                   fuentes_externas: Optional[Dict[str, Callable]] = None, openfda_api_key: Optional[str] = None,
                   progreso: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, dict]:
    """Busca en todas las fuentes pedidas y consolida por referencia.

    `fuentes_externas`: {"EUDAMED": funcion(refs, fabricante) -> {ref: {"estado","candidatos","detalle"}}}
    Resultado por referencia:
      {"estado": 'encontrado' | 'revisar' | 'sin_resultados' | 'error',
       "candidatos": [...ordenados], "mejor": candidato | None, "errores": [str], "fuentes_consultadas": [str]}
    'encontrado' = existe UN solo DI de confianza ALTA/MEDIA entre las fuentes; 'revisar' = hay varios o solo BAJA."""
    refs = list(dict.fromkeys(str(r).strip() for r in referencias if str(r or "").strip()))
    por_fuente: Dict[str, Dict[str, dict]] = {}
    if usar_fda:
        por_fuente["FDA · GUDID"] = buscar_openfda(refs, fabricante, openfda_api_key, progreso)
    if usar_nmpa:
        por_fuente["China · NMPA"] = buscar_nmpa(refs, empresa_china, progreso)
    for nombre, fn in (fuentes_externas or {}).items():
        try:
            por_fuente[nombre] = fn(refs, fabricante)
        except Exception as e:  # una fuente externa que falla no tumba a las demás
            por_fuente[nombre] = {r: {"estado": "error", "candidatos": [], "detalle": f"{type(e).__name__}: {str(e)[:100]}"} for r in refs}

    final: Dict[str, dict] = {}
    for ref in refs:
        cands, errores, consultadas = [], [], []
        for nombre, dic in por_fuente.items():
            r = dic.get(ref) or {"estado": "sin_resultados", "candidatos": [], "detalle": ""}
            consultadas.append(nombre)
            if r["estado"] == "error":
                errores.append(f"{nombre}: {r.get('detalle', '')}")
            cands += r.get("candidatos", [])
        cands = _ordenar(cands)
        fiables = [c for c in cands if c["confianza"] in ("ALTA", "MEDIA")]
        # el DI de la caja y el DI de la unidad que contiene son el MISMO producto: cuentan como un solo grupo
        grupos_fiables = {_grupo_producto(c) for c in fiables}
        if fiables and len(grupos_fiables) == 1:
            estado = "encontrado"
        elif cands:
            estado = "revisar"
        elif errores and len(errores) == len(consultadas):
            estado = "error"
        else:
            estado = "sin_resultados"
        mejor = None
        if estado == "encontrado":
            mejor = fiables[0]
        final[ref] = {"estado": estado, "candidatos": cands, "mejor": mejor, "errores": errores,
                      "fuentes_consultadas": consultadas}
    return final


# ----------------------------------------------------------------------------------------
# Enlaces de verificación manual (para lo que no se puede consultar automáticamente)
# ----------------------------------------------------------------------------------------
def enlaces_verificacion(referencia: str = "", di: str = "") -> List[dict]:
    q = urllib.parse.quote(str(referencia or di or ""))
    return [
        {"fuente": "AccessGUDID (FDA)", "url": f"https://accessgudid.nlm.nih.gov/devices/search?query={q}",
         "para": "Códigos UDI-DI y GMDN de dispositivos vendidos en EE. UU."},
        {"fuente": "EUDAMED (UE)", "url": "https://ec.europa.eu/tools/eudamed/#/screen/search-device",
         "para": "UDI-DI de dispositivos con marcado CE (buscar por referencia o nombre comercial)."},
        {"fuente": "NMPA UDI (China)", "url": URL_NMPA_HOME, "para": "Base UDI oficial de China (consulta por modelo / catálogo / DI)."},
        {"fuente": "MFDS UDI (Corea)", "url": "https://udiportal.mfds.go.kr/", "para": "Portal UDI de Corea del Sur."},
        {"fuente": "GMDN Agency", "url": "https://www.gmdnagency.org/", "para": "Fuente oficial para verificar códigos GMDN y si están activos."},
        {"fuente": "Verified by GS1", "url": "https://www.gs1.org/services/verified-by-gs1",
         "para": "Verifica a quién pertenece un prefijo/código GS1 (dueño del código)."},
    ]

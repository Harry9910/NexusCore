# -*- coding: utf-8 -*-
"""
nexus_refs.py — Las referencias del trámite y si cada documento las trae (sin Streamlit, sin IA).

Las referencias que se confirmaron en el CVL son «las del trámite». Cada documento del dossier se revisa contra ellas: el catálogo tiene que traerlas
todas; la declaración de conformidad y la autorización las nombran (o dicen «todos los productos»); los demás documentos pueden traer solo algunas.
Aquí vive esa comprobación, igual para todos los agentes:

    parsear(texto)              -> lista de referencias (una por línea; también «;», tabulador o comas entre palabras sueltas)
    cobertura(refs, info)       -> cuáles aparecen en el texto del PDF (o de su OCR) y cuáles no
    criterio(...)               -> el criterio listo (SIRVE / REVISAR / NO SIRVE) según la política del documento
    filas(cob) / union(...)     -> lo que se muestra en la pantalla y la suma de varios documentos del mismo anexo

Todo se busca en el texto: no usa IA ni gasta usos. Una referencia aparece si está como palabra completa («AED300» no cuenta dentro de «AED3000»);
entre un carácter y otro pueden haber espacios, guiones o puntos («EZ-1» = «EZ 1»); en un texto de OCR se igualan las confusiones típicas (O/0, l/1…).
Lo que no aparece en un PDF con texto propio completo es que no está; en un OCR o en páginas sin texto solo queda «por revisar». Nunca se supone.

Políticas (qué se le exige a cada documento):
    estricta     — las trae todas (el catálogo). Si trae algunas pero no todas: «por revisar» con las que faltan; si no trae ninguna: «no cumple».
    revisar      — debe nombrarlas (declaración de conformidad, autorización con lista…): lo que falte queda «por revisar», nunca «no cumple».
    informativa  — solo se informa cuántas aparecen (COA, análisis de riesgos, historial…): no cambia el veredicto.
"""
from __future__ import annotations

VERSION = "1.0"

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import nexus_cvl as ncv

Criterio, OK, MAL, REV, NA = ncv.Criterio, ncv.OK, ncv.MAL, ncv.REV, ncv.NA

MIN_CARACTERES = 3            # una referencia con menos letras y números no se puede buscar con seguridad
MIN_DIGITOS = 4               # una referencia solo de números necesita al menos 4 (con menos se confunde con páginas, cantidades, años…)
MAX_REFERENCIAS = 3000
POLITICAS = ("estricta", "revisar", "informativa")
SI, NO, QUIZA_NO, SIN_TEXTO, CORTA = "si", "no", "quiza_no", "sin_texto", "corta"


# =============================================================================================
#  Leer la lista que escribe la persona
# =============================================================================================
def parsear(texto) -> List[str]:
    """Una referencia por línea. También se aceptan «;», tabuladores y, en una línea de palabras sueltas, comas. Sin repetidas (aunque cambie el guion o las
    mayúsculas) y en el orden en que se escribieron."""
    if isinstance(texto, (list, tuple)):
        piezas = [str(x) for x in texto]
    else:
        piezas = re.split(r"[\n\r;\t]+", str(texto or ""))
    out: List[str] = []
    vistos = set()
    for p in piezas:
        p = re.sub(r"\s+", " ", p).strip().lstrip("•·*-–—").strip()
        if not p:
            continue
        trozos = [x.strip() for x in p.split(",") if x.strip()]
        subs = trozos if len(trozos) > 1 and all(" " not in x for x in trozos) else [p]
        for s in subs:
            k = ncv._alnum(s)
            if k and k not in vistos:
                vistos.add(k)
                out.append(s)
    return out[:MAX_REFERENCIAS]


def es_corta(ref: str) -> bool:
    a = ncv._alnum(ref)
    return len(a) < MIN_CARACTERES or (a.isdigit() and len(a) < MIN_DIGITOS)


def listar(refs: Iterable[str], max_n: int = 8) -> str:
    refs = list(refs)
    return ", ".join(refs) if len(refs) <= max_n else ", ".join(refs[:max_n]) + f" … (+{len(refs) - max_n} más)"


# =============================================================================================
#  Cobertura: qué referencias aparecen en un documento
# =============================================================================================
@dataclass
class Cobertura:
    refs: List[str] = field(default_factory=list)
    estado: Dict[str, str] = field(default_factory=dict)        # ref -> si | no | quiza_no | sin_texto | corta
    pagina: Dict[str, int] = field(default_factory=dict)        # ref -> primera página donde aparece
    confiable: bool = False                                     # todo el texto es propio y completo: ahí «no aparece» quiere decir «no está»
    desde_ocr: List[str] = field(default_factory=list)          # las que solo se encontraron en un texto de OCR

    def de(self, estado: str) -> List[str]:
        return [r for r in self.refs if self.estado.get(r) == estado]

    @property
    def encontradas(self) -> List[str]:
        return self.de(SI)

    @property
    def faltan(self) -> List[str]:
        return self.de(NO)

    @property
    def dudosas(self) -> List[str]:
        return self.de(QUIZA_NO) + self.de(SIN_TEXTO)

    @property
    def cortas(self) -> List[str]:
        return self.de(CORTA)

    @property
    def comprobables(self) -> List[str]:
        return [r for r in self.refs if self.estado.get(r) != CORTA]


def cobertura(refs, info: Optional[ncv.InfoPDF]) -> Cobertura:
    """Qué referencias están en el texto del PDF. `refs`: lista o el texto que escribió la persona."""
    refs = parsear(refs)
    cob = Cobertura(refs=list(refs))
    if info is None or not info.con_texto:
        for r in refs:
            cob.estado[r] = CORTA if es_corta(r) else SIN_TEXTO
        return cob
    paginas = []                                                # (n, texto plano, solo letras y números, lo mismo con el OCR igualado, es_ocr, tiene texto)
    for i, t in enumerate(info.paginas, 1):
        tiene = info.pagina_tiene_texto(i)
        plano = ncv._sin_tildes(t).lower() if tiene else ""
        al = re.sub(r"[^a-z0-9]", "", plano)
        ocr = info.es_ocr(i)
        paginas.append((i, plano, al, al.translate(ncv._CONF) if ocr else "", ocr, tiene))
    incompleto = any((not p[5]) or p[4] for p in paginas)
    cob.confiable = not incompleto
    for r in refs:
        if es_corta(r):
            cob.estado[r] = CORTA
            continue
        a = ncv._alnum(r)
        ac = a.translate(ncv._CONF)
        rx, rxc = ncv._ref_re(r), ncv._ref_re(r, True)
        hallada, por_ocr = None, False
        for i, plano, al, alc, ocr, tiene in paginas:
            if not tiene:
                continue
            if ocr:
                if ac in alc and rxc.search(plano.translate(ncv._CONF)):
                    hallada, por_ocr = i, True
                    break
            elif a in al and rx.search(plano):
                hallada = i
                break
        if hallada:
            cob.estado[r], cob.pagina[r] = SI, hallada
            if por_ocr:
                cob.desde_ocr.append(r)
        else:
            cob.estado[r] = QUIZA_NO if incompleto else NO
    return cob


def union(coberturas: List[Cobertura]) -> Cobertura:
    """Las referencias que aparecen en AL MENOS UN documento del anexo (un catálogo y un inserto, por ejemplo, se leen juntos)."""
    coberturas = [c for c in coberturas if c is not None and c.refs]
    if not coberturas:
        return Cobertura()
    out = Cobertura(refs=list(coberturas[0].refs), confiable=all(c.confiable for c in coberturas))
    for r in out.refs:
        ests = [c.estado.get(r) for c in coberturas if r in c.estado]
        if CORTA in ests:
            out.estado[r] = CORTA
        elif SI in ests:
            out.estado[r] = SI
            out.pagina[r] = next(c.pagina[r] for c in coberturas if c.estado.get(r) == SI)
        elif QUIZA_NO in ests or SIN_TEXTO in ests:
            out.estado[r] = QUIZA_NO if QUIZA_NO in ests else SIN_TEXTO
        else:
            out.estado[r] = NO
    return out


# =============================================================================================
#  El criterio y las filas para la pantalla
# =============================================================================================
def criterio(n: int, nombre: str, cob: Cobertura, politica: str = "revisar", donde: str = "el documento", pagina: Optional[int] = None) -> Criterio:
    """El criterio «trae las referencias del trámite» según la política del documento (ver el encabezado del módulo)."""
    if not cob.refs:
        return Criterio(n, nombre, NA, "Escribe las referencias del trámite (en «Datos del trámite») para comprobarlas.", None)
    comp = cob.comprobables
    if not comp:
        return Criterio(n, nombre, NA, "Las referencias del trámite son demasiado cortas para buscarlas en el texto: compruébalas a mano.", None)
    enc, falt, dud, total = cob.encontradas, cob.faltan, cob.dudosas, len(comp)
    cortas = f" ({len(cob.cortas)} muy corta(s) no se buscaron: {listar(cob.cortas, 4)})" if cob.cortas else ""
    if len(enc) == total:
        por_ocr = f" ({len(cob.desde_ocr)} leída(s) en el texto del OCR, que puede fallar)" if cob.desde_ocr else ""
        return Criterio(n, nombre, OK, f"Aparecen las {total} referencias del trámite en {donde}{por_ocr}.{cortas}", None)
    if politica == "informativa":
        return Criterio(n, nombre, NA, f"Aparecen {len(enc)} de {total} referencias del trámite en {donde} (a este documento no se le exigen todas).{cortas}", None)
    if dud or not cob.confiable:
        return Criterio(n, nombre, REV, f"Aparecen {len(enc)} de {total} referencias del trámite en {donde}. No encontré: {listar(falt + dud)}. El texto viene de un OCR o hay "
                                         f"páginas sin texto, así que puede que sí estén: búscalas en el documento.{cortas}", None)
    if politica == "estricta" and not enc:
        return Criterio(n, nombre, MAL, f"No aparece ninguna de las {total} referencias del trámite en {donde}: ¿es el documento de este producto?{cortas}", None)
    return Criterio(n, nombre, REV, f"Aparecen {len(enc)} de {total} referencias del trámite en {donde}. Faltan: {listar(falt)}. Si el documento las abrevia (por ejemplo «100-01/02/03») "
                                     f"búscalas a mano; si de verdad no están, no cubre esas referencias.{cortas}", None)


def filas(cob: Cobertura) -> List[dict]:
    """Una fila por referencia para la pantalla y el informe: {que, buscado, estado, detalle, cob, pagina}."""
    out = []
    for r in cob.refs:
        e = cob.estado.get(r)
        if e == SI:
            det, est = "Aparece" + (f" (pág. {cob.pagina[r]})" if cob.pagina.get(r) else "") + (" — en el texto del OCR" if r in cob.desde_ocr else ""), OK
        elif e == NO:
            det, est = "No aparece", MAL
        elif e == CORTA:
            det, est = "Muy corta para buscarla en el texto", NA
        else:
            det, est = "No se pudo comprobar (OCR o páginas sin texto)", REV
        out.append({"que": "Referencia", "buscado": r, "estado": est, "detalle": det, "cob": e or "", "pagina": cob.pagina.get(r)})
    return out


def desde_filas(filas_: List[dict]) -> Cobertura:
    """Vuelve a armar la cobertura a partir de las filas guardadas en un resultado (para sumar varios documentos)."""
    cob = Cobertura(refs=[f["buscado"] for f in filas_ if f.get("que") == "Referencia"])
    for f in filas_:
        if f.get("que") == "Referencia":
            cob.estado[f["buscado"]] = f.get("cob") or NO
            if f.get("pagina"):
                cob.pagina[f["buscado"]] = f["pagina"]
    cob.confiable = bool(cob.refs) and not any(v in (QUIZA_NO, SIN_TEXTO) for v in cob.estado.values())
    return cob


def resumen_union(cob: Cobertura, politica_texto: str = "") -> Tuple[str, str]:
    """(estado, texto) para el resumen del anexo: cuántas referencias del trámite quedan cubiertas por el conjunto de documentos."""
    if not cob.refs:
        return NA, "Sin las referencias del trámite no se puede saber cuáles cubre el anexo."
    comp = cob.comprobables
    if not comp:
        return NA, "Las referencias del trámite son muy cortas para buscarlas en el texto."
    enc, falt, dud = cob.encontradas, cob.faltan, cob.dudosas
    if len(enc) == len(comp):
        return OK, f"Entre todos los documentos aparecen las {len(comp)} referencias del trámite."
    if dud or not cob.confiable:
        return REV, f"Entre todos los documentos aparecen {len(enc)} de {len(comp)} referencias. Sin encontrar: {listar(falt + dud)} (puede ser un OCR que falló)."
    return REV, f"Entre todos los documentos aparecen {len(enc)} de {len(comp)} referencias. Faltan: {listar(falt)}."

# -*- coding: utf-8 -*-
"""
nexus_trad.py — ¿La traducción del CVL (y de otros documentos extranjeros) cumple lo que exige el INVIMA? (sin Streamlit y sin IA)

Qué exige la norma (resumen de lo que se verificó):
  · El formulario único ASS-RSA-FM007, ítem 4: el CVL «debe estar acompañado con la traducción oficial» (Circular 5000-001-22, numeral 7). El Poder, que
    también viene del exterior, se apostilla o consulariza.
  · Decreto 4725 de 2005, arts. 29 y 44: los documentos oficiales extranjeros se apostillan o consularizan y, si no están en español, llevan traducción oficial.
  · Concepto 174 de 2023 del INVIMA: la apostilla/legalización y la traducción oficial se suman: una no reemplaza a la otra.
  · Código General del Proceso, art. 251, y Resolución 1959 de 2020 de la Cancillería: la traducción oficial la hace un traductor oficial (reconocido por la
    Cancillería, o designado por un juez); su constancia debe poder leerse: nombre, firma, sello y el número de su resolución o de su certificado de idoneidad.

Qué se puede comprobar con el texto del PDF y qué no:
  · SÍ: que haya una traducción al español, que el texto diga que la hizo un traductor oficial, que traiga el número de su resolución o certificado de idoneidad,
    que diga que la traducción es fiel, que tenga las páginas del original, que conserve sus números y códigos y que traduzca la apostilla.
  · NO: que la firma y el sello estén ahí (son un dibujo). Eso lo confirma la persona mirando la hoja, y queda anotado: mientras no lo confirme, el resultado es
    «por revisar», nunca «cumple». Si en el texto no hay ninguna constancia de traductor oficial, el resultado es «no cumple».
"""
from __future__ import annotations

VERSION = "1.0"

import io
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import nexus_cvl as ncv

OK, MAL, REV, NA = ncv.OK, ncv.MAL, ncv.REV, ncv.NA
SIRVE, NO_SIRVE, REVISAR = ncv.SIRVE, ncv.NO_SIRVE, ncv.REVISAR

TOLERANCIA_PAGINAS = 1            # la traducción tiene las mismas páginas que el original (±1: una hoja de constancia del traductor)
MIN_TOKENS_COTEJO = 5            # con menos números y códigos en el original no se compara
FRACCION_FALTANTE_REV = 0.25      # si falta más de esto (y al menos 3) de los números y códigos del original, se avisa
FRACCION_FALTANTE_OCR = 0.45      # con OCR en el original hay errores de lectura: se pide más para avisar

REGLAS = {
    "traducciones": (
        "Detecta el idioma de cada documento por su texto (con OCR si es un escaneo), sin IA: español, inglés, portugués, francés, alemán, italiano, y «bilingüe» si trae dos.",
        "Si algo está en otro idioma dice que hay que traducirlo y empareja cada traducción que subes con su original. Las traducciones las haces tú: aquí solo se revisa que estén y que estén bien.",
        "La traducción del CVL tiene que ser oficial: el texto debe traer la constancia del traductor oficial (que diga «traductor oficial» y su número de resolución o de certificado de idoneidad). Sin esa constancia es NO SIRVE.",
        "La firma y el sello son un dibujo y no se pueden comprobar por el texto: nunca se dan por buenos solos. El agente te muestra la hoja y lo confirmas tú; mientras tanto queda «por revisar».",
        "También revisa que el traductor declare que la traducción es fiel, que traduzca del idioma del original, que tenga las mismas páginas que el original (±1 por la hoja de constancia), que conserve los números y códigos del original y que la apostilla también esté traducida.",
        "El Poder y la existencia y representación legal del exterior se revisan igual, pero la falta de constancia queda «por revisar» (la exigencia viene del Concepto 174 de 2023 del INVIMA).",
        "Las etiquetas del fabricante extranjero no se traducen. Lo que no se puede leer queda «por revisar»: nunca se supone.",
    ),
}


CRITERIOS = (
    (1, "Hay una traducción al español"),
    (2, "El texto dice que la hizo un traductor oficial"),
    (3, "Trae el número de resolución o de certificado de idoneidad del traductor"),
    (4, "Lleva la firma y el sello del traductor oficial"),
    (5, "Declara que la traducción es fiel"),
    (6, "El traductor traduce del idioma del original"),
    (7, "Tiene las mismas páginas que el original"),
    (8, "Conserva los números y códigos del original"),
    (9, "Traduce también la apostilla"),
)


def _ligero(s: str) -> str:
    """El texto tal cual (con tildes y mayúsculas) pero con los espacios y saltos de línea colapsados: de aquí salen los recortes que se le muestran a la persona."""
    return re.sub(r"\s+", " ", str(s or ""))


def _norm(s: str) -> str:
    """Sin tildes y en minúsculas, con los espacios colapsados: es sobre lo que se buscan los patrones. Casi siempre tiene el mismo largo que `_ligero`."""
    return "".join(c for c in unicodedata.normalize("NFKD", _ligero(s)) if not unicodedata.combining(c)).lower()


# ---- patrones (sobre texto sin tildes, en minúsculas y con espacios colapsados)
_RE_DESIGNACION = re.compile(
    r"traductor(?:a)?\s+(?:oficial|publico|publica|jurado|jurada|juramentado|juramentada|certificado|certificada|autorizado|autorizada|acreditado|acreditada)|"
    r"interprete\s+(?:oficial|publico|jurado)|traduccion\s+oficial|traduccion\s+jurada|official\s+translat|sworn\s+translat|certified\s+translat|"
    r"traductor(?:a)?\s+e\s+interprete\s+oficial|"
    # el sello leído por OCR sale con letras comidas: «Traductor ¢ interpre! Oficial», «Traductor e lnterprete Oficia|»
    r"traductor(?:a)?\W+(?:\w{1,2}\W+)?[il]nterpr\w*\W+(?:\w{1,2}\W+)?(?:ofi?c\w{0,5}|publico|jurado)")
_RE_NUMERO = re.compile(
    r"(?:resolucion|res\.|certificado\s+de\s+idoneidad|idoneidad|registro|licencia|matricula|credencial|autorizacion)\W{0,30}(?:n[o°º]?\.?|numero|#|nro\.?)?\W{0,8}\d{2,}|"
    # la firma del traductor: «… Traductor e Intérprete Oficial · Inglés-Español · Certificado No. 0217 …» (un «certificado No.» suelto es el del documento, no el del traductor)
    r"(?:traductor|traductora|interprete)\W+(?:\w+\W+){0,14}?certificado\W{0,3}(?:n[o°º]?\.?|numero|nro\.?)\W{0,8}\d{2,}")
_RE_ENTIDAD = re.compile(r"cancilleria|ministerio\s+de\s+relaciones\s+exteriores|ministerio\s+de\s+justicia|ministerio\s+de\s+educacion|juzgado|despacho\s+judicial")
_RE_FIDELIDAD = re.compile(
    r"traduccion\s+(?:fiel|completa|exacta)|fiel\s+traduccion|fiel\s+y\s+completa|la\s+presente\s+traduccion|la\s+anterior\s+traduccion|el\s+presente\s+documento\s+es\s+(?:una\s+)?traduccion|"
    r"(?:certifico|certifica|doy\s+fe|hago\s+constar|declaro)\W+(?:\w+\W+){0,12}?(?:traduccion|traducido|traducida|traductor|traduje)|translation\s+is\s+(?:true|faithful|accurate)")
_RE_APOSTILLA_ORIGINAL = re.compile(r"apostill|hague\s+convention|convention\s+de\s+la\s+haye|convenio\s+de\s+la\s+haya")
_RE_APOSTILLA_TRAD = re.compile(r"apostill|convenio\s+de\s+la\s+haya|convencion\s+de\s+la\s+haya|convenio\s+sobre\s+la\s+apostilla")
_IDIOMAS_TEXTO = {"en": r"ingles|english", "ja": r"japones|japanese", "ko": r"coreano|korean", "zh": r"chino|chinese|mandarin", "fr": r"frances|french",
                  "de": r"aleman|german", "it": r"italiano|italian", "pt": r"portugues|portuguese", "ru": r"ruso|russian", "ar": r"arabe|arabic"}
_RE_TOKEN = re.compile(r"\b(?=[A-Za-z0-9\-/.]*\d)[A-Za-z0-9][A-Za-z0-9\-/.]{3,19}\b")


@dataclass
class Evidencia:
    texto: str = ""                  # lo que encontró (recortado)
    pagina: int = 0                  # página (1 = la primera de la traducción) donde está


@dataclass
class ResultadoTraduccion:
    criterios: List["ncv.Criterio"] = field(default_factory=list)
    veredicto: str = REVISAR
    paginas_traduccion: int = 0
    paginas_original: int = 0
    pagina_constancia: int = 0                 # donde está la constancia del traductor (1 = la primera de la traducción); 0 = no se encontró
    paginas_a_mirar: List[int] = field(default_factory=list)    # para que la persona vea la firma y el sello (1 = la primera de la traducción)
    designacion: Evidencia = field(default_factory=Evidencia)
    numero: Evidencia = field(default_factory=Evidencia)
    fidelidad: Evidencia = field(default_factory=Evidencia)
    faltan_tokens: List[str] = field(default_factory=list)
    firma_digital: bool = False
    firma_confirmada: bool = False
    avisos: List[str] = field(default_factory=list)


def _recorte(texto: str, m: "re.Match", ancho: int = 70) -> str:
    """Un pedazo de `texto` alrededor de lo encontrado, sin cortar palabras (con «…» si se recortó)."""
    a, b = max(0, m.start() - 15), min(len(texto), m.end() + ancho)
    if a > 0 and texto[a - 1] != " ":
        k = texto.find(" ", a)
        a = k + 1 if 0 <= k < m.start() else a
    if b < len(texto) and texto[b] != " ":
        k = texto.rfind(" ", m.end(), b)
        b = k if k > m.end() else b
    return ("…" if a > 0 else "") + texto[a:b].strip() + ("…" if b < len(texto) else "")


def _buscar(patron: "re.Pattern", paginas_norm: List[str], paginas_ligero: Optional[List[str]] = None) -> Evidencia:
    for i, t in enumerate(paginas_norm, 1):
        m = patron.search(t)
        if m:
            original = paginas_ligero[i - 1] if paginas_ligero and i - 1 < len(paginas_ligero) else ""
            return Evidencia(_recorte(original if len(original) == len(t) else t, m), i)
    return Evidencia()


def tiene_firma_digital(pdf_bytes: bytes) -> bool:
    """El PDF trae una firma digital (criptográfica) puesta: un campo de firma con valor. (Al unir PDF esa firma se pierde: se revisa en el archivo de la traducción.)"""
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        campos = r.get_fields() or {}
        for c in campos.values():
            if str(c.get("/FT")) == "/Sig" and c.get("/V"):
                return True
    except Exception:                                                    # noqa: BLE001
        return False
    return False


# Las directivas europeas se citan en el idioma del texto: «2014/53/EU» → «2014/53/UE», «1999/519/EC» → «1999/519/CE», «89/336/EEC» → «89/336/CEE».
_RE_SUFIJO_DIRECTIVA = re.compile(r"(?<=\d)(ce|ue|cee)$")
_SUFIJO_DIRECTIVA = {"ce": "ec", "ue": "eu", "cee": "eec"}


def _fechas_y_texto(texto: str):
    """Las fechas del texto escritas de cualquier modo («2025-01-22», «22/01/2025», «22 de enero de 2025», «January 22, 2025» son la misma) y el texto sin ellas.
    Si no se puede leer una fecha, el texto queda como venía."""
    try:
        import nexus_someter as ns                                   # el mismo lector de fechas con que se emparejan original y traducción
        return ns._fechas(ns._sin_tildes(str(texto or "")).lower())
    except Exception:                                                # noqa: BLE001
        return [], str(texto or "")


def _tokens(paginas: List[str]) -> set:
    res = set()
    for t in paginas:
        fechas, texto = _fechas_y_texto(t)
        res.update(fechas)
        for m in _RE_TOKEN.findall(texto or ""):
            tk = re.sub(r"[^a-z0-9]", "", m.lower())
            if len(tk) >= 4 and not tk.isalpha():
                res.add(_RE_SUFIJO_DIRECTIVA.sub(lambda x: _SUFIJO_DIRECTIVA[x.group(1)], tk))
    return res


def _mostrar_token(tk: str) -> str:
    """Cómo se le muestra a la persona un número o código que falta. Una fecha se guarda sin saber cuál es el día y cuál el mes («fecha:01-2025-22»): se muestra
    como «fecha 01-22-2025» (los dos números menores, de menor a mayor, y el año al final)."""
    if tk.startswith("fecha:"):
        partes = tk[len("fecha:"):].split("-")
        años = [x for x in partes if len(x) == 4]
        otros = sorted(x for x in partes if len(x) != 4)
        if len(años) == 1 and len(otros) == 2:
            return f"fecha {otros[0]}-{otros[1]}-{años[0]}"
    return tk


def revisar_traduccion(paginas_traduccion: List[str], paginas_original: Optional[List[str]] = None, original_ocr: bool = False, traduccion_ocr: bool = False,
                       idiomas_original: Optional[List[str]] = None, firma_digital: bool = False, firma_confirmada: bool = False,
                       exigente: bool = True) -> ResultadoTraduccion:
    """Revisa el texto de una traducción. `paginas_*`: texto de cada página. `exigente`: True para el CVL (la falta de constancia = no cumple);
    False para documentos donde la exigencia viene del Concepto 174/2023 y no del formulario (la falta de constancia = por revisar)."""
    res = ResultadoTraduccion(paginas_traduccion=len(paginas_traduccion), paginas_original=len(paginas_original or []), firma_digital=firma_digital,
                              firma_confirmada=firma_confirmada)
    pn = [_norm(t) for t in paginas_traduccion]
    pl = [_ligero(t) for t in paginas_traduccion]
    on = [_norm(t) for t in (paginas_original or [])]
    hay_texto = any(len(t.strip()) >= 40 for t in pn)
    crit: Dict[int, "ncv.Criterio"] = {}
    nombres = dict(CRITERIOS)

    def poner(n: int, estado: str, detalle: str, pagina: Optional[int] = None):
        crit[n] = ncv.Criterio(n, nombres[n], estado, detalle, pagina)

    # 1) hay traducción
    if not paginas_traduccion:
        poner(1, MAL, "No hay ninguna página en español después del original.")
    elif not hay_texto:
        poner(1, REV, "Las páginas en español no traen texto legible (¿es un escaneo? sin OCR no se puede comprobar).")
    else:
        poner(1, OK, f"Hay {len(paginas_traduccion)} página(s) en español.")
    if not paginas_traduccion:
        for n in range(2, 10):
            poner(n, NA, "No se puede revisar sin la traducción.")
        res.criterios = [crit[n] for n, _ in CRITERIOS]
        res.veredicto = NO_SIRVE
        return res

    # 2) designación de traductor oficial
    res.designacion = _buscar(_RE_DESIGNACION, pn, pl)
    entidad = _buscar(_RE_ENTIDAD, pn, pl)
    aviso_ocr = " (texto leído por OCR: puede tener errores)" if traduccion_ocr else ""
    if res.designacion.pagina:
        poner(2, OK, f"Dice «{res.designacion.texto}»{aviso_ocr}.", res.designacion.pagina)
    elif not hay_texto:
        poner(2, REV, "No se pudo leer texto en la traducción: mira a mano si trae la constancia del traductor oficial.")
    else:
        poner(2, MAL if exigente else REV,
              "En el texto de la traducción no aparece que la haya hecho un traductor oficial (ni «traductor oficial», ni «traductor público», ni «traducción oficial»)"
              + (". El texto viene de un OCR: si la constancia es un sello o una imagen, confírmalo mirando la hoja." if traduccion_ocr else ". Sin esa constancia el INVIMA no la recibe como traducción oficial."))

    # 3) número de resolución / idoneidad
    res.numero = _buscar(_RE_NUMERO, pn, pl)
    if res.numero.pagina:
        poner(3, OK, f"«{res.numero.texto}»" + (f"; entidad: {entidad.texto[:50]}" if entidad.pagina else "") + ".", res.numero.pagina)
    elif res.designacion.pagina:
        poner(3, REV, "Dice que es traductor oficial, pero no encontré el número de su resolución o de su certificado de idoneidad (puede estar solo en el sello: míralo).",
              res.designacion.pagina)
    elif entidad.pagina:
        poner(3, REV, f"Nombra a la entidad («{entidad.texto[:60]}») pero no trae un número de resolución o de certificado de idoneidad.", entidad.pagina)
    else:
        poner(3, REV if hay_texto else NA, "No encontré número de resolución ni de certificado de idoneidad en el texto.")

    # 4) firma y sello (visual)
    res.pagina_constancia = res.designacion.pagina or res.numero.pagina or 0
    mirar = []
    if res.pagina_constancia:
        mirar.append(res.pagina_constancia)
    mirar.append(len(paginas_traduccion))
    res.paginas_a_mirar = sorted(set(m for m in mirar if m))
    if firma_confirmada:
        poner(4, OK, "Confirmado por la persona que revisó la hoja: lleva la firma y el sello del traductor oficial.", res.pagina_constancia or None)
    elif firma_digital:
        poner(4, REV, "El archivo trae una firma digital; falta confirmar mirando la hoja que también lleva el sello y el nombre del traductor oficial.", res.pagina_constancia or None)
    else:
        poner(4, REV, "La firma y el sello son un dibujo: no se pueden comprobar por el texto. Mira la hoja de la constancia del traductor y confírmalo.",
              res.pagina_constancia or None)

    # 5) fidelidad
    res.fidelidad = _buscar(_RE_FIDELIDAD, pn, pl)
    if res.fidelidad.pagina:
        poner(5, OK, f"«{res.fidelidad.texto}».", res.fidelidad.pagina)
    else:
        poner(5, REV, "No encontré la frase en que el traductor declara que la traducción es fiel (suele decir «certifico que la presente traducción es fiel…»).")

    # 6) idiomas del traductor
    nombrados = set()
    ref = " ".join(pn[(res.pagina_constancia - 1):(res.pagina_constancia + 1)]) if res.pagina_constancia else ""
    for cod, pat in _IDIOMAS_TEXTO.items():
        if ref and re.search(pat, ref):
            nombrados.add(cod)
    orig = [c for c in (idiomas_original or []) if c and c != "es"]
    if not ref or not nombrados:
        poner(6, NA if not ref else REV, "La constancia no dice de qué idioma traduce." if ref else "Sin constancia no se puede ver de qué idioma traduce.")
    elif orig and not (set(orig) & nombrados):
        poner(6, REV, f"La constancia habla de {', '.join(sorted(nombrados))}, pero el original parece estar en {', '.join(orig)}.", res.pagina_constancia)
    else:
        poner(6, OK, f"La constancia menciona {', '.join(sorted(nombrados))}.", res.pagina_constancia)

    # 7) páginas
    if paginas_original:
        d = len(paginas_traduccion) - len(paginas_original)
        if abs(d) <= TOLERANCIA_PAGINAS:
            poner(7, OK, f"Original: {len(paginas_original)} página(s); traducción: {len(paginas_traduccion)}.")
        else:
            poner(7, REV, f"El original tiene {len(paginas_original)} página(s) y la traducción {len(paginas_traduccion)}: la traducción debe tener lo mismo que el original "
                          "(misma información, mismo orden y mismo diseño).")
    else:
        poner(7, NA, "No se conoce el original.")

    # 8) números y códigos
    if paginas_original and hay_texto:
        t_orig, t_trad = _tokens(paginas_original), _tokens(paginas_traduccion)
        if len(t_orig) >= MIN_TOKENS_COTEJO:
            faltan = sorted(t_orig - t_trad)
            umbral = FRACCION_FALTANTE_OCR if original_ocr else FRACCION_FALTANTE_REV
            res.faltan_tokens = faltan
            if len(faltan) >= 3 and len(faltan) / len(t_orig) >= umbral:
                poner(8, REV, f"{len(faltan)} de {len(t_orig)} números o códigos del original no aparecen en la traducción (ej.: {', '.join(_mostrar_token(x) for x in faltan[:8])})."
                      + (" El original se leyó por OCR: pueden ser errores de lectura." if original_ocr else ""))
            else:
                poner(8, OK, f"{len(t_orig) - len(faltan)} de {len(t_orig)} números y códigos del original están en la traducción.")
        else:
            poner(8, NA, "El original trae pocos números o códigos para compararlos.")
    else:
        poner(8, NA, "No se pudo comparar con el original.")

    # 9) apostilla
    if on and any(_RE_APOSTILLA_ORIGINAL.search(t) for t in on):
        if any(_RE_APOSTILLA_TRAD.search(t) for t in pn):
            poner(9, OK, "El original trae apostilla y la traducción la menciona.")
        else:
            poner(9, REV, "El original trae apostilla, pero en la traducción no aparece la palabra «apostilla» (la apostilla también se traduce: Concepto 174 de 2023).")
    else:
        poner(9, NA, "No se encontró una apostilla en el texto del original.")

    res.criterios = [crit[n] for n, _ in CRITERIOS]
    estados = [c.estado for c in res.criterios]
    res.veredicto = NO_SIRVE if MAL in estados else REVISAR if REV in estados else SIRVE
    return res

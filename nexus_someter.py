# -*- coding: utf-8 -*-
"""
nexus_someter.py — De los documentos sueltos a la carpeta DOSSIER y a la carpeta SOMETER de un registro sanitario nuevo (sin Streamlit y sin IA).

Lo que hace (en el mismo orden en que se trabaja un trámite en Tree):
  1. Reconoce a qué ítem del formulario pertenece cada documento (primero por el número del nombre —«4. CVL …»—, luego por palabras del nombre y de las primeras páginas)
     y en qué idioma está (por su contenido; con OCR si es un escaneo).
  2. Dice qué falta: documentos de ítems obligatorios, datos por definir, documentos sin revisar y —cuando ya está todo— que SOLO FALTAN LAS TRADUCCIONES.
  3. Entrega la carpeta DOSSIER en un ZIP, con los nombres de Tree («4. CVL APOSTILLADO EN.pdf», «9.A …», «13. VIDA ÚTIL … JA.pdf») y sus subcarpetas SOMETER,
     BORRADORES y VARIOS vacías: se descomprime dentro de la carpeta del trámite y listo.
  4. Con las traducciones que sube la persona (las hace ella), las empareja con sus originales y arma el DOSSIER completo y la carpeta SOMETER:
     un solo PDF por ítem (todos los documentos del ítem, cada original seguido de su traducción), foliado y con su hoja separadora, más el Excel del formulario.

Reglas que no se rompen: no se inventa ningún documento; no se escribe nada en el formulario FM007 (se copia tal cual); lo que no se puede saber (idioma, ítem) queda
«sin determinar» y se pregunta, nunca se supone; los nombres de los códigos y de los clientes no se tocan.
"""
from __future__ import annotations

VERSION = "1.0"

import difflib
import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import nexus_cvl as ncv
import nexus_idioma as ni
import nexus_tramite as nt

REGLAS = {
    "armador": (
        "Reconoce cada archivo que subes por el numeral con que empieza su nombre («4. CVL …») o, si no lo tiene, por lo que dice adentro; lo ubica en su ítem del formulario y te pregunta cuando no está seguro.",
        "Arma la carpeta DOSSIER como la de Tree: los documentos sueltos con el nombre «numeral. DESCRIPCIÓN SUFIJO» (EN, ES, EN-ES…) y las subcarpetas SOMETER, BORRADORES y VARIOS, en un ZIP para descomprimir en la carpeta del trámite.",
        "No toca el formulario: solo copia tu Excel dentro del DOSSIER. El FOLIO, los datos y la firma los pones tú.",
        "Si ya están todos los documentos y revisados y solo falta traducir, lo dice y te pide subir las traducciones (las haces tú).",
        "Con las traducciones agrega cada una junto a su original y arma el DOSSIER foliado y la carpeta SOMETER con un solo PDF por ítem (todos los documentos del ítem juntos, cada original seguido de su traducción), sin hipervínculos y con el folio en cada página.",
        "Con exención de tarifa, el ítem 6 lleva primero la carta del contador, la cédula y la tarjeta profesional, y después la cámara de comercio.",
        "Las etiquetas del fabricante extranjero no se traducen (la Guía de etiquetado del INVIMA las acepta como vienen).",
        "El comprobante de pago no va en SOMETER: desde el 30 de noviembre de 2026 se paga después de radicar.",
        "Nunca deduce ni corrige códigos o datos del fabricante; lo que no reconoce queda «sin asignar» para que lo decidas tú. No usa IA.",
    ),
}


# =============================================================================================
#  Cosas generales
# =============================================================================================
EXT_PDF = ("pdf",)
EXT_IMAGEN = ("jpg", "jpeg", "png")
EXT_EXCEL = ("xlsx", "xlsm", "xls")
MAX_NUMERAL = 30
RAIZ = "DOSSIER"                                                  # la carpeta que se descomprime dentro de la del trámite
CARPETAS_VACIAS = ("SOMETER", "BORRADORES", "VARIOS")            # las que trae la carpeta DOSSIER de Tree
SIGLA_EXENCION = "EXENCION TARIFA"
SIGLA_CESION = "CESION TARIFA"                                    # «0. CESIÓN DE TARIFA»: va a SOMETER tal cual, no se folia
ITEM_ERL = 6                                                      # los documentos de exención de tarifa van primero dentro del PDF del ítem 6
MAX_PAGINAS_OCR = 3                                               # basta para saber el idioma de un escaneo


def hash_corto(datos: bytes) -> str:
    """El mismo identificador que usa la Mesa de trámite para un documento (así se cruzan sus veredictos)."""
    return hashlib.sha256(datos).hexdigest()[:16]


def _sin_tildes(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(s or "")) if not unicodedata.combining(c))


def _norm(s: str) -> str:
    """Minúsculas, sin tildes y solo letras y números separados por un espacio (para comparar nombres y buscar palabras)."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", _sin_tildes(s).lower())).strip()


def _extension(nombre: str) -> str:
    m = re.search(r"\.([A-Za-z0-9]{1,5})$", str(nombre or "").strip())
    return m.group(1).lower() if m else ""


def _sin_extension(nombre: str) -> str:
    return re.sub(r"\.[A-Za-z0-9]{1,5}$", "", str(nombre or "").strip())


def limpiar_nombre(t: str, maximo: int = 120) -> str:
    """Un nombre de archivo válido en Windows (sin \\ / : * ? " < > |, sin puntos ni espacios al final)."""
    t = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(t or "")).strip(" .")
    return re.sub(r"\s{2,}", " ", t)[:maximo].strip(" .") or "documento"


# =============================================================================================
#  El nombre del archivo: «9.A EVALUACIÓN DE DESEMPEÑO ES.pdf» -> número 9, letra A, descripción, idioma
# =============================================================================================
_RE_NUMERAL = re.compile(r"^\s*(?P<num>\d{1,2})(?:\.(?P<letra>[A-Za-z]|\d{1,2})(?=[\s._\-)]|$))?\s*[.\-_)\s]\s*(?P<resto>.*)$")


@dataclass
class Nombre:
    original: str = ""
    ext: str = ""
    numeral: Optional[int] = None
    letra: str = ""
    descripcion: str = ""          # sin número, sin letra y sin el sufijo de idioma
    sufijo: str = ""               # EN, ES, JA, EN-ES, TRAD…
    bilingue: bool = False
    dice_trad: bool = False


def parsear_nombre(nombre: str) -> Nombre:
    n = Nombre(original=str(nombre or ""), ext=_extension(nombre))
    base = _sin_extension(nombre) if n.ext else str(nombre or "").strip()
    resto = base
    m = _RE_NUMERAL.match(base)
    if m and int(m.group("num")) <= MAX_NUMERAL:
        n.numeral = int(m.group("num"))
        n.letra = (m.group("letra") or "").upper()
        resto = m.group("resto")
    resto, n.sufijo, n.bilingue, n.dice_trad = ni.sufijo_de_nombre(resto)
    n.descripcion = re.sub(r"\s{2,}", " ", resto).strip(" ._-")
    return n


_RE_GENERICO = re.compile(
    r"^(?:(?:scan|scanner|escaneo|escaneado|img|image|imagen|foto|photo|picture|pic|doc|docs|document|documento|file|archivo|untitled|sin titulo|nuevo|new|copia|copy)"
    r"(?:\s*\d+)?(?:\s+(?:copia|copy)(?:\s*\d+)?)?"
    r"|(?:whatsapp|captura|screenshot|camscanner|cam scanner|adobe scan).*"
    r"|(?=.*\d.*\d)[0-9a-f ]{6,}"
    r"|\d[\d ]*)$", re.I)


def nombre_generico(descripcion: str) -> bool:
    """«scan», «IMG_2034», «WhatsApp Image 2026-…», un código o solo números: no dice de qué es el documento."""
    d = _norm(descripcion)
    return not d or bool(_RE_GENERICO.match(d)) or len(re.sub(r"[^a-z]", "", d)) < 3


# =============================================================================================
#  Nombres de los ítems
# =============================================================================================
# Nombre con el que cada ítem va en la carpeta SOMETER (mayúsculas y sin tildes, como las carpetas SOMETER reales de Tree: «4. CERTIFICADO DE VENTA LIBRE.pdf»)
NOMBRE_SOMETER = {
    "FORMULARIO": "FORMULARIO UNICO", "PODER": "PODER", "PAGO": "COMPROBANTE DE PAGO", "CVL": "CERTIFICADO DE VENTA LIBRE",
    "AUT FABRICANTE": "AUTORIZACION DEL FABRICANTE", "ERL": "EXISTENCIA Y REPRESENTACION LEGAL", "CCAA": "CERTIFICADO CCAA",
    "DESCRIPCION DM": "DESCRIPCION DEL DISPOSITIVO MEDICO", "DESCRIPCION EB": "DESCRIPCION DEL EQUIPO BIOMEDICO",
    "ESTUDIOS TECNICOS": "ESTUDIOS TECNICOS Y COMPROBACIONES ANALITICAS", "DECL CONFORMIDAD": "DECLARACION DE CONFORMIDAD",
    "MET ESTERILIZACION": "METODO DE ESTERILIZACION", "MET DESECHO": "METODO DE DESECHO O DISPOSICION FINAL", "VIDA UTIL": "VIDA UTIL",
    "ETIQUETAS INSERTOS": "ARTES ORIGINALES DE LAS ETIQUETAS", "INFO CIENTIFICA": "INFORMACION CIENTIFICA DE SEGURIDAD", "ANALISIS RIESGOS": "ANALISIS DE RIESGOS",
    "LISTA NORMAS": "LISTA DE NORMAS", "HIST COMERCIAL": "HISTORIAL COMERCIAL", "ESTUDIOS CLINICOS": "ESTUDIOS CLINICOS", "TARJETA IMPLANTABLE": "TARJETA IMPLANTABLE",
    "DECL IMPORTADOR": "DECLARACION DEL IMPORTADOR", "CERT CALIDAD": "CERTIFICADO DE CALIDAD",
    "DECL IMPORTADOR TC": "DECLARACION DEL IMPORTADOR TECNOLOGIA CONTROLADA", "DECL FABRICANTE TC": "DECLARACION DEL FABRICANTE TECNOLOGIA CONTROLADA",
}
# Descripción con que se nombra un documento del DOSSIER cuando su nombre no dice de qué es (mayúsculas y con tildes, como «9.A EVALUACIÓN DE DESEMPEÑO ES.pdf»)
DESCRIPCION_DOSSIER = {
    "FORMULARIO": "FORMULARIO ÚNICO", "PODER": "PODER", "PAGO": "COMPROBANTE DE PAGO", "CVL": "CVL APOSTILLADO", "AUT FABRICANTE": "AUTORIZACIÓN DEL FABRICANTE",
    "ERL": "EXISTENCIA Y REPRESENTACIÓN LEGAL", "CCAA": "CCAA", "DESCRIPCION DM": "DESCRIPCIÓN DEL DISPOSITIVO MÉDICO", "DESCRIPCION EB": "DESCRIPCIÓN DEL EQUIPO BIOMÉDICO",
    "ESTUDIOS TECNICOS": "ESTUDIOS TÉCNICOS", "DECL CONFORMIDAD": "DECLARACIÓN DE CONFORMIDAD", "MET ESTERILIZACION": "MÉTODO DE ESTERILIZACIÓN",
    "MET DESECHO": "MÉTODO DE DESECHO", "VIDA UTIL": "VIDA ÚTIL", "ETIQUETAS INSERTOS": "ETIQUETA", "INFO CIENTIFICA": "INFORMACIÓN CIENTÍFICA",
    "ANALISIS RIESGOS": "ANÁLISIS DE RIESGOS", "LISTA NORMAS": "LISTA DE NORMAS", "HIST COMERCIAL": "HISTORIAL COMERCIAL", "ESTUDIOS CLINICOS": "ESTUDIOS CLÍNICOS",
    "TARJETA IMPLANTABLE": "TARJETA IMPLANTABLE", "DECL IMPORTADOR": "DECLARACIÓN DEL IMPORTADOR", "CERT CALIDAD": "CERTIFICADO DE CALIDAD",
    "DECL IMPORTADOR TC": "DECLARACIÓN DEL IMPORTADOR TECNOLOGÍA CONTROLADA", "DECL FABRICANTE TC": "DECLARACIÓN DEL FABRICANTE TECNOLOGÍA CONTROLADA",
    SIGLA_EXENCION: "EXENCIÓN DE TARIFA", SIGLA_CESION: "CESIÓN DE TARIFA",
}
DESCRIPCION_EXENCION = {"carta_contador": "CARTA DEL CONTADOR", "cedula": "CÉDULA DEL CONTADOR", "tarjeta_profesional": "TARJETA PROFESIONAL DEL CONTADOR"}
# título de la hoja separadora de cada ítem (el que se lee en el dossier foliado)
TITULO_SEPARADORA = {
    "FORMULARIO": "Formulario de solicitud (ASS-RSA-FM007)", "PODER": "Poder", "PAGO": "Comprobante de pago", "CVL": "Certificado de Venta Libre — CVL",
    "AUT FABRICANTE": "Autorización del fabricante", "ERL": "Existencia y Representación Legal",
    "CCAA": "Certificado de Capacidad de Almacenamiento y Acondicionamiento (CCAA)", "DESCRIPCION DM": "Descripción del dispositivo médico",
    "DESCRIPCION EB": "Descripción del equipo biomédico", "ESTUDIOS TECNICOS": "Estudios técnicos y comprobaciones analíticas",
    "DECL CONFORMIDAD": "Declaración de conformidad", "MET ESTERILIZACION": "Método de esterilización", "MET DESECHO": "Método de desecho o disposición final",
    "VIDA UTIL": "Vida útil", "ETIQUETAS INSERTOS": "Artes originales de las etiquetas", "INFO CIENTIFICA": "Información científica que respalde la seguridad",
    "ANALISIS RIESGOS": "Análisis de riesgos", "LISTA NORMAS": "Lista de normas empleadas", "HIST COMERCIAL": "Historial comercial", "ESTUDIOS CLINICOS": "Estudios clínicos",
    "TARJETA IMPLANTABLE": "Tarjeta implantable", "DECL IMPORTADOR": "Declaración del importador", "CERT CALIDAD": "Certificado de calidad",
    "DECL IMPORTADOR TC": "Declaración del importador (tecnología controlada)", "DECL FABRICANTE TC": "Declaración del fabricante (tecnología controlada)",
}
# Los que NO llevan documentos de la carpeta: el formulario lo trae NexusCore o la persona (se copia tal cual) y el pago se hace después de radicar.
SIN_DOCUMENTO_REQUERIDO = ("FORMULARIO", "PAGO")
# Artes originales: la etiqueta del fabricante extranjero se acepta tal como viene del país de origen (Guía de etiquetado del INVIMA, 2023): no se traduce por defecto.
NO_SE_TRADUCEN = ("ETIQUETAS INSERTOS",)


def sigla_canonica(sigla: str) -> str:
    return "DESCRIPCION" if sigla in ("DESCRIPCION DM", "DESCRIPCION EB") else sigla


def nombre_someter_de(item: "nt.ItemAnexo") -> str:
    return NOMBRE_SOMETER.get(item.clave, limpiar_nombre(_sin_tildes(item.titulo).upper()))


def nombre_someter(item: "nt.ItemAnexo") -> str:
    """«4. CERTIFICADO DE VENTA LIBRE.pdf»"""
    return f"{item.n}. {nombre_someter_de(item)}.pdf"


# =============================================================================================
#  Reconocer el ítem de un documento
# =============================================================================================
# (patrón sobre texto normalizado, peso si está en el nombre del archivo, peso si está en el texto de las primeras páginas)
_REGLAS: Dict[str, List[Tuple[str, float, float]]] = {
    "FORMULARIO": [(r"\bformulario\b|\bfm ?007\b|\bass rsa\b|formato unico|\brsn\b", 4, 0), (r"formulario unico de solicitud|formato unico de diligenciamiento", 0, 4)],
    "PODER": [(r"\bpoder\b|power of attorney|\bapoderad", 5, 0), (r"poder especial|confiere poder|otorgo poder|power of attorney|apoderad[oa] especial", 0, 4)],
    "PAGO": [(r"comprobante de pago|recibo de pago|payment receipt|consignacion|\bpse\b|soporte de pago|transferencia bancaria", 5, 0),
             (r"comprobante de pago|recibo de pago|pago exitoso|referencia de pago", 0, 3)],
    "CVL": [(r"\bcvl\b|venta libre|free sale|\bcfs\b|\bcfg\b|certificate to foreign|libre comercializacion|libre venta", 5, 0),
            (r"free sale|certificate to foreign government|venta libre|libre venta|libre comercializacion|certificate of exportability|export certificate", 0, 5)],
    "AUT FABRICANTE": [(r"autorizacion del fabricante|carta de autorizacion|authori[sz]ation|autorizacion|\baut\b|\bloa\b", 4, 0),
                       (r"hereby authori[sz]e|authori[sz]es|authori[sz]ed distributor|exclusive distributor|sole distributor|authori[sz]ation letter|letter of authori[sz]ation|"
                        r"autoriza a|autorizamos", 0, 4)],
    "ERL": [(r"camara de comercio|existencia y representacion|\berl\b|\brues\b|matricula mercantil|certificate of incorporation|good standing|commercial register|"
             r"company registry|business registration|registro mercantil|certificado de existencia", 5, 0),
            (r"camara de comercio|existencia y representacion legal|matricula mercantil|certificate of incorporation|certificate of good standing|commercial register|"
             r"registro unico empresarial|business registration certificate", 0, 4)],
    "CCAA": [(r"\bccaa\b|capacidad de almacenamiento|\bbpm\b|buenas practicas de manufactura|almacenamiento y acondicionamiento", 5, 0),
             (r"capacidad de almacenamiento|almacenamiento y o acondicionamiento|almacenamiento y acondicionamiento|buenas practicas de manufactura|\bccaa\b", 0, 5)],
    # Los insertos, prospectos y manuales van en el numeral 8 (en el 14 van solo las etiquetas)
    "DESCRIPCION": [(r"catalogo|catalog|catalogue|brochure|folleto|ficha tecnica|datasheet|data sheet|descripcion del|manual|inserto|prospecto|package insert|\binsert\b|\bifu\b|"
                     r"instructions for use|instrucciones de uso|user guide|operation manual|especificaciones|specifications?", 4, 0),
                    (r"product catalog|catalogo|catalogue|instructions for use|user manual|operator s manual|manual de usuario|manual del usuario|ficha tecnica", 0, 3)],
    "ETIQUETAS INSERTOS": [(r"etiqueta|label|labeling|labelling|rotulo|artes|packaging|empaque|\bcaja\b|\bbox\b|\budi\b", 5, 0)],
    "ESTUDIOS TECNICOS": [(r"estudios tecnicos|comprobaciones analiticas|\bcoa\b|certificate of analysis|certificado de analisis|test report|informe de ensayo|informe de prueba|"
                           r"reporte de prueba|evaluacion de desempeno|performance evaluation|performance test|verificacion|validacion|validation|verification|bench test|ensayo", 4, 0),
                          (r"certificate of analysis|certificado de analisis|test report|performance evaluation|evaluacion de desempeno|analytical performance|informe de ensayo", 0, 4)],
    "INFO CIENTIFICA": [(r"informacion cientifica|biocompatib|10993|60601|electrical safety|seguridad electrica|\bemc\b|electromagnetic|compatibilidad electromagnetica|scientific", 4, 0),
                        (r"biocompatibility|biocompatibilidad|iso 10993|iec 60601|electrical safety|seguridad electrica|electromagnetic compatibility", 0, 4)],
    "DECL CONFORMIDAD": [(r"declaracion de conformidad|declaration of conformity|\bdoc\b|ce declaration|eu declaration|conformity|conformidad", 5, 0),
                         (r"declaration of conformity|declaracion de conformidad|ec declaration|eu declaration of conformity", 0, 5)],
    "MET ESTERILIZACION": [(r"esteriliz|steriliz|sterile|sterility|ethylene|oxido de etileno|\beto\b|no esteril|non sterile|not sterile", 5, 0),
                           (r"sterilization|esterilizacion|ethylene oxide|oxido de etileno|non sterile|not sterile|sterility assurance|no esteril", 0, 3)],
    "MET DESECHO": [(r"desecho|disposicion final|disposal|waste|residuos|reciclaje|recycl", 5, 0), (r"disposicion final|desecho|waste disposal|disposal", 0, 3)],
    "VIDA UTIL": [(r"vida util|shelf life|useful life|service life|expiry|estabilidad|stability|lifetime", 5, 0), (r"shelf life|useful life|service life|vida util|stability study", 0, 3)],
    "ANALISIS RIESGOS": [(r"analisis de riesgo|risk analysis|risk management|14971|gestion de riesgo|fmea|risk assessment|riesgos", 5, 0),
                         (r"risk management|iso 14971|risk analysis|analisis de riesgo|fmea|risk assessment", 0, 4)],
    "LISTA NORMAS": [(r"lista de normas|list of standards|standards list|normas empleadas|normas aplicadas|applicable standards|\bnormas\b|standards", 5, 0),
                     (r"list of standards|applicable standards|lista de normas|standards applied|normas aplicadas", 0, 4)],
    "HIST COMERCIAL": [(r"historial comercial|commercial history|sales history|historial de ventas|reporte de ventas|comercializacion|market history", 5, 0),
                       (r"commercial history|sales history|historial comercial|countries where|market history|distribution countries|paises donde", 0, 4)],
    "ESTUDIOS CLINICOS": [(r"estudios clinicos|clinical|evaluacion clinica|\bcer\b|investigacion clinica", 5, 0),
                          (r"clinical evaluation report|clinical study|clinical investigation|clinical trial|estudio clinico|evaluacion clinica", 0, 4)],
    "TARJETA IMPLANTABLE": [(r"tarjeta implant|implant card|implant identification|tarjeta de implante|patient card", 5, 0),
                            (r"implant card|patient implant card|implant identification|tarjeta de implante|tarjeta implantable", 0, 5)],
    "DECL IMPORTADOR": [(r"declaracion del importador|importer declaration|declaracion importador", 5, 0), (r"declaracion del importador|importer declaration", 0, 4)],
    "CERT CALIDAD": [(r"certificado de calidad|quality certificate|certificate of quality", 5, 0), (r"certificado de calidad|certificate of quality", 0, 4)],
    "DECL IMPORTADOR TC": [(r"tecnologia controlada.*importador|importador.*tecnologia controlada|controlled technology.*importer", 6, 4)],
    "DECL FABRICANTE TC": [(r"tecnologia controlada.*fabricante|fabricante.*tecnologia controlada|controlled technology.*manufacturer", 6, 4)],
    SIGLA_EXENCION: [(r"carta del contador|contador publico|tarjeta profesional|cedula|exencion|microempresa|ley 2069|junta central de contadores", 4, 0),
                     (r"contador publico|tarjeta profesional|cedula de ciudadania|junta central de contadores|microempresa|ley 2069", 0, 4)],
    SIGLA_CESION: [(r"cesion de tarifa|cesion tarifa", 6, 5)],
}
_REGLAS_C = {k: [(re.compile(p), wn, wt) for p, wn, wt in v] for k, v in _REGLAS.items()}

UMBRAL_ALTA, UMBRAL_MEDIA, MARGEN_ALTA, MARGEN_MEDIA = 6.0, 3.5, 3.0, 2.0
MAX_CARACTERES_CLASIFICACION = 9000


def subtipo_exencion(texto_norm: str) -> str:
    """Cuál de los tres documentos de la exención parece ser (carta del contador, cédula o tarjeta profesional), o «»."""
    if re.search(r"tarjeta profesional|junta central de contadores", texto_norm):
        return "tarjeta_profesional"
    if re.search(r"cedula|republica de colombia identificacion personal", texto_norm):
        return "cedula"
    if re.search(r"contador", texto_norm) and re.search(r"certifica|carta|hace constar|manifiesto|certificamos", texto_norm):
        return "carta_contador"
    return ""


@dataclass
class Analisis:
    """Lo que se sabe de un archivo subido (nunca lleva sus bytes: pesan mucho y se vuelven a pedir al cargador de archivos)."""
    id: str = ""
    nombre: str = ""
    ext: str = ""
    tamano: int = 0
    n_paginas: int = 0
    texto: str = ""                                    # primeras páginas, para reconocer el ítem
    nombre_parseado: Nombre = field(default_factory=Nombre)
    es_imagen: bool = False
    es_excel: bool = False
    error: str = ""
    ocr_estado: str = ""
    sin_texto_propio: bool = False                     # todas sus páginas son imagen
    # idioma (de nexus_idioma)
    idioma_principal: str = "?"
    idioma_confiable: bool = False
    idioma_props: Dict[str, float] = field(default_factory=dict)
    idioma_por_pagina: List[str] = field(default_factory=list)
    idioma_fuente: str = "sin_texto"

    @property
    def idioma(self) -> "ni.Idioma":
        return ni.Idioma(proporciones=dict(self.idioma_props), principal=self.idioma_principal, confiable=self.idioma_confiable,
                         por_pagina=list(self.idioma_por_pagina), n_paginas=self.n_paginas, fuente=self.idioma_fuente)

    @property
    def es_pdf_valido(self) -> bool:
        return self.ext in EXT_PDF and not self.error and self.n_paginas > 0

    @property
    def aceptable(self) -> bool:
        """Entra a la carpeta SOMETER como PDF (los PDF y las imágenes, que se pasan a PDF)."""
        return (self.ext in EXT_PDF and not self.error) or (self.es_imagen and not self.error)


def imagen_a_pdf(datos: bytes) -> bytes:
    """Una imagen (jpg/png) como PDF de una página (la Oficina Virtual del INVIMA solo recibe PDF)."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(datos))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        fondo = Image.new("RGB", im.size, (255, 255, 255))
        fondo.paste(im, mask=im.split()[-1])
        im = fondo
    elif im.mode != "RGB":
        im = im.convert("RGB")
    res = max(72.0, max(im.size) / 11.0)                  # el lado largo queda en unas 11 pulgadas
    out = io.BytesIO()
    im.save(out, format="PDF", resolution=res, quality=88)
    return out.getvalue()


def _ocr_muestra(datos: bytes, info: "ncv.InfoPDF", max_paginas: int = MAX_PAGINAS_OCR, extremos: bool = False):
    """Lanza el OCR de unas pocas páginas sin texto (basta para saber el idioma). None si no hace falta o no se puede.
    `extremos`: si hay más páginas sin texto que `max_paginas`, se leen las primeras y las últimas (en un CVL con su traducción, la constancia del traductor va al final)."""
    faltan = [i + 1 for i in range(info.n_paginas) if not info.pagina_tiene_texto(i + 1)]
    if extremos and len(faltan) > max_paginas:
        k = max_paginas // 2
        faltan = faltan[:max_paginas - k] + faltan[-k:]
    else:
        faltan = faltan[:max_paginas]
    if not faltan:
        return None
    try:
        import nexus_ocr
        return nexus_ocr.lanzar(datos, faltan, maximo=max(max_paginas, nexus_ocr.MAX_PAGINAS))
    except Exception:                                                   # noqa: BLE001
        return None


def _llenar_idioma(an: Analisis, info: "ncv.InfoPDF") -> None:
    i = ni.idioma_de_info(info)
    an.idioma_principal, an.idioma_confiable, an.idioma_props = i.principal, i.confiable, dict(i.proporciones)
    an.idioma_por_pagina, an.idioma_fuente = list(i.por_pagina), i.fuente


def analizar_archivos(archivos: List[Tuple[str, bytes]], usar_ocr: bool = True, progreso=None) -> List[Analisis]:
    """Analiza varios archivos. El OCR de todos los escaneos corre a la vez (de a 2 páginas), no uno detrás de otro."""
    pendientes = []
    res: List[Analisis] = []
    for k, (nombre, datos) in enumerate(archivos):
        an = Analisis(id=hash_corto(datos), nombre=nombre, ext=_extension(nombre), tamano=len(datos), nombre_parseado=parsear_nombre(nombre))
        an.es_imagen = an.ext in EXT_IMAGEN
        an.es_excel = an.ext in EXT_EXCEL
        pdf = None
        if an.es_imagen:
            try:
                pdf = imagen_a_pdf(datos)
            except Exception as e:                                       # noqa: BLE001
                an.error = f"No pude abrir la imagen ({type(e).__name__})."
        elif an.ext in EXT_PDF:
            pdf = datos
        elif an.es_excel:
            pass
        else:
            an.error = f"Tipo de archivo no admitido (.{an.ext or '?'}): al SOMETER solo entran PDF; conviértelo."
        info = None
        trabajo = None
        if pdf is not None and not an.error:
            info = ncv.leer_pdf(pdf)
            if info.error:
                an.error = info.error
            else:
                an.n_paginas = info.n_paginas
                an.sin_texto_propio = not info.con_texto_propio
                if usar_ocr:
                    trabajo = _ocr_muestra(pdf, info)
        pendientes.append((an, info, trabajo))
        res.append(an)
        if progreso:
            progreso(k + 1, len(archivos), nombre)
    for an, info, trabajo in pendientes:
        if info is None:
            continue
        if trabajo is not None:
            ncv.completar_ocr(info, trabajo)
            an.ocr_estado = info.ocr_estado
        an.texto = "\n".join(info.paginas[:3])[:MAX_CARACTERES_CLASIFICACION]
        _llenar_idioma(an, info)
    return res


def analizar_archivo(nombre: str, datos: bytes, usar_ocr: bool = True) -> Analisis:
    return analizar_archivos([(nombre, datos)], usar_ocr)[0]


# =============================================================================================
#  Qué ítem es
# =============================================================================================
@dataclass
class Sugerencia:
    sigla: str = ""                  # sigla del ítem del plan (o EXENCION TARIFA / CESION TARIFA) · "" si no se pudo
    confianza: str = "baja"          # alta | media | baja
    origen: str = ""                 # numero | palabras
    razon: str = ""
    subtipo: str = ""                # exención: carta_contador | cedula | tarjeta_profesional
    puntajes: Dict[str, float] = field(default_factory=dict)


def puntuar(an: Analisis, siglas_posibles) -> Dict[str, float]:
    nombre = _norm(an.nombre_parseado.descripcion or _sin_extension(an.nombre))
    texto = _norm(an.texto)
    factor = 1.0 if an.n_paginas <= 8 else 0.5
    res: Dict[str, float] = {}
    for sigla in siglas_posibles:
        s = 0.0
        for patron, wn, wt in _REGLAS_C.get(sigla_canonica(sigla), []):
            if wn and nombre and patron.search(nombre):
                s += wn
            if wt and texto and patron.search(texto):
                s += wt * factor
        if s:
            res[sigla] = round(s, 2)
    return res


def reconocer(an: Analisis, plan: "nt.Plan") -> Sugerencia:
    """A qué ítem del plan pertenece el documento: primero el número de su nombre, después las palabras de su nombre y de sus primeras páginas."""
    por_n = {it.n: it for it in plan.anexos if it.n is not None}
    por_clave = {it.clave: it for it in plan.anexos}
    nom = an.nombre_parseado
    # 0. cesión de tarifa (no es un ítem del formulario)
    if nom.numeral == 0 or re.search(r"cesion (de )?tarifa", _norm(nom.original)):
        return Sugerencia(SIGLA_CESION, "alta", "numero", "Va a SOMETER tal cual («0. CESIÓN DE TARIFA»): no se folia.")
    # 1. el número del nombre
    obs = ""
    if nom.numeral is not None:
        it = por_n.get(nom.numeral)
        if it is not None:
            sug = Sugerencia(it.clave, "alta", "numero", f"El nombre empieza por {nom.numeral} («{it.titulo[:50]}»).")
            if nom.numeral == ITEM_ERL:                          # en el ítem 6 también van los tres documentos de la exención
                p = puntuar(an, [SIGLA_EXENCION, "ERL"])
                if p.get(SIGLA_EXENCION, 0) > p.get("ERL", 0) and p.get(SIGLA_EXENCION, 0) >= UMBRAL_MEDIA:
                    sug.sigla, sug.subtipo = SIGLA_EXENCION, subtipo_exencion(_norm(nom.original + " " + an.texto))
                    sug.razon = "Documento de la exención de tarifa (va primero dentro del ítem 6)."
            return sug
        obs = f"El número {nom.numeral} del nombre no existe en el formulario de este trámite. "
    # 2. palabras
    posibles = [it.clave for it in plan.anexos] + [SIGLA_EXENCION, SIGLA_CESION]
    p = puntuar(an, posibles)
    if an.es_imagen and "ETIQUETAS INSERTOS" in por_clave:
        p["ETIQUETAS INSERTOS"] = p.get("ETIQUETAS INSERTOS", 0) + 2.0           # una foto suelta casi siempre es una etiqueta
    orden = sorted(p.items(), key=lambda kv: -kv[1])
    if not orden:
        return Sugerencia("", "baja", "", obs + "El nombre y las primeras páginas no dicen de qué ítem es.")
    mejor, s1 = orden[0]
    s2 = orden[1][1] if len(orden) > 1 else 0.0
    confianza = "alta" if (s1 >= UMBRAL_ALTA and s1 - s2 >= MARGEN_ALTA) else "media" if (s1 >= UMBRAL_MEDIA and s1 - s2 >= MARGEN_MEDIA) else "baja"
    if confianza == "baja":
        alternativas = ", ".join(f"{k} ({v:g})" for k, v in orden[:3])
        return Sugerencia("", "baja", "palabras", obs + f"No es claro de qué ítem es (parece: {alternativas}). Elígelo.", puntajes=p)
    sig = Sugerencia(mejor, confianza, "palabras", obs + "Reconocido por las palabras de su nombre y de sus primeras páginas.", puntajes=p)
    if mejor == SIGLA_EXENCION:
        sig.subtipo = subtipo_exencion(_norm(nom.original + " " + an.texto))
    return sig


# =============================================================================================
#  Lo que la persona decide de cada documento
# =============================================================================================
@dataclass
class Asignacion:
    id: str = ""                       # el del Analisis (hash del contenido)
    clave: str = ""                    # sigla del ítem del plan · EXENCION TARIFA · CESION TARIFA · "" (sin asignar)
    letra: str = ""                    # «A» de «9.A …»
    base: str = ""                     # cómo se llama el documento (sin número, letra ni idioma); "" = que lo ponga la herramienta
    idioma: str = ""                   # "" = el detectado · es · en · ja · ko · zh…
    bilingue: Optional[bool] = None    # None = por contenido o por el nombre («EN-ES»)
    rol: str = "original"              # original | traduccion
    rol_manual: bool = False           # la persona dijo qué es (p. ej. lo subió como traducción)
    par: str = ""                      # traducción: id del original que traduce
    par_manual: bool = False
    no_traducir: Optional[bool] = None  # None = lo normal para ese ítem; True = decidido por la persona
    revisado: bool = False             # la persona lo revisó y sirve
    incluir: bool = True
    orden: int = 0                     # 0 = automático
    subtipo: str = ""                  # exención: carta_contador | cedula | tarjeta_profesional
    origen: str = ""                   # numero | palabras | manual
    confianza: str = ""                # alta | media | baja
    razon: str = ""


def nueva_asignacion(an: Analisis, sug: Sugerencia) -> Asignacion:
    nom = an.nombre_parseado
    return Asignacion(id=an.id, clave=sug.sigla, letra=nom.letra, base="" if nombre_generico(nom.descripcion) else nom.descripcion,
                      subtipo=sug.subtipo, origen=sug.origen, confianza=sug.confianza, razon=sug.razon)


# --------------------------------------------------------------------------------------------- idioma de cada documento
def idioma_de(an: Analisis, a: Asignacion) -> Tuple[str, str]:
    """(código, de dónde sale): manual · contenido · nombre · ("", "") si no se sabe."""
    if a.idioma:
        return a.idioma, "manual"
    if an.idioma_confiable and an.idioma_principal not in ("?", ""):
        return an.idioma_principal, "contenido"
    cod = ni.codigo_de_sufijo(an.nombre_parseado.sufijo)
    if cod:
        return cod, "nombre"
    return "", ""


def es_bilingue(an: Analisis, a: Asignacion) -> bool:
    """Trae el original y su versión en español en el mismo archivo (o en la misma página)."""
    if a.bilingue is not None:
        return a.bilingue
    return bool((an.idioma_confiable and an.idioma.bilingue_es) or an.nombre_parseado.bilingue)


def se_traduce_por_defecto(a: Asignacion) -> bool:
    return a.clave not in NO_SE_TRADUCEN


def necesita_traduccion(an: Analisis, a: Asignacion) -> Optional[bool]:
    """True: está en otro idioma y se traduce · False: no hace falta · None: no se sabe el idioma."""
    if a.rol == "traduccion":
        return False
    if a.no_traducir is True or (a.no_traducir is None and not se_traduce_por_defecto(a)):
        return False
    if es_bilingue(an, a):
        return False
    cod, _ = idioma_de(an, a)
    if not cod:
        return None
    return cod != "es"


def etiqueta_idioma(an: Analisis, a: Asignacion) -> str:
    if es_bilingue(an, a):
        otros = [k for k in (an.idioma.idiomas if an.idioma_confiable else []) if k != "es"]
        return "Bilingüe " + (ni.NOMBRES.get(otros[0], otros[0]) + " + Español" if otros else "(con español)")
    cod, fuente = idioma_de(an, a)
    if not cod:
        return "Sin determinar"
    return ni.NOMBRES.get(cod, cod) + (" (por el nombre)" if fuente == "nombre" else "")


# --------------------------------------------------------------------------------------------- emparejar originales y traducciones
_RE_PALABRAS_TRAD = re.compile(r"\b(traduccion|traducido|traducida|trad|translation|translated|ingles|english|espanol|spanish|castellano)\b")


def raiz(an: Analisis, a: Asignacion) -> str:
    """El nombre sin número, sin idioma y sin «traducción»: «CVL FDA APOSTILLADO» es igual para «4. … EN» y «4. … ES»."""
    base = a.base or an.nombre_parseado.descripcion
    return re.sub(r"\s+", " ", _RE_PALABRAS_TRAD.sub(" ", _norm(base))).strip()


# Palabras que dicen QUÉ clase de documento es: un catálogo no es la traducción de un inserto, aunque los dos estén en el numeral 8
_CLASES_DOC = (("catalogo", r"catalogo|catalog|catalogue|brochure|folleto|datasheet|ficha tecnica"),
               ("inserto", r"inserto|prospecto|insert|ifu|instrucciones de uso|instructions for use"),
               ("manual", r"manual|guia de usuario|user guide"),
               ("etiqueta", r"etiqueta|label|rotulo"))


def clases_doc(an: Analisis, a: Asignacion) -> set:
    t = raiz(an, a)
    return {c for c, pat in _CLASES_DOC if re.search(r"\b(?:" + pat + r")", t)}


def clases_compatibles(an: Dict[str, Analisis], x: Asignacion, y: Asignacion) -> bool:
    """False si los dos nombres dicen claramente que son documentos de distinta clase (catálogo / inserto / manual / etiqueta)."""
    cx, cy = clases_doc(an[x.id], x), clases_doc(an[y.id], y)
    return not (cx and cy and cx.isdisjoint(cy))


def _item_de(plan: "nt.Plan", a: Asignacion) -> Optional["nt.ItemAnexo"]:
    clave = "ERL" if a.clave == SIGLA_EXENCION else a.clave
    for it in plan.anexos:
        if it.clave == clave and it.n is not None:
            return it
    return None


def claves_validas(plan: "nt.Plan") -> set:
    return {it.clave for it in plan.anexos if it.n is not None} | {SIGLA_EXENCION, SIGLA_CESION}


def emparejar(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis]) -> List[str]:
    """Pone a cada traducción el original que traduce (y reconoce como traducción al documento en español que acompaña a uno en otro idioma).
    Devuelve avisos. Lo que la persona fijó a mano (`rol_manual`, `par_manual`) no se toca."""
    avisos: List[str] = []
    for a in asigs:
        if not a.rol_manual:
            a.rol = "original"
        if not a.par_manual:
            a.par = ""
    grupos: Dict[str, List[Asignacion]] = {}
    for a in asigs:
        if a.incluir and a.clave and a.id in an and a.clave not in (SIGLA_CESION,):
            it = _item_de(plan, a)
            grupos.setdefault(str(it.n) if it else a.clave, []).append(a)
    for _, lista in grupos.items():
        def extranjero(x: Asignacion) -> bool:
            if x.rol != "original" or es_bilingue(an[x.id], x):
                return False
            cod, _f = idioma_de(an[x.id], x)
            return cod not in ("es",)                       # incluye «sin determinar»: puede tener su traducción
        def en_espanol(x: Asignacion) -> bool:
            cod, _f = idioma_de(an[x.id], x)
            return cod == "es" and not es_bilingue(an[x.id], x)
        # 1) un documento en español con la misma raíz que uno en otro idioma (o que dice «ES»/«TRAD») es su traducción
        # (un original en otro idioma que ya tiene su traducción, por la raíz o porque la persona la emparejó, no se le ofrece a otro documento en español:
        #  así un inserto que ya viene en español y lleva «ES» en el nombre no se confunde con la traducción del catálogo)
        cubiertos = {t.par for t in lista if t.rol_manual and t.rol == "traduccion" and t.par}
        for t in lista:
            if (t.rol_manual and t.rol == "traduccion") or (not t.rol_manual and t.rol == "original" and en_espanol(t)):
                cubiertos |= {o.id for o in lista if o is not t and extranjero(o) and raiz(an[o.id], o) == raiz(an[t.id], t)}
        for t in lista:
            if t.rol_manual or t.rol != "original" or not en_espanol(t):
                continue
            nom = an[t.id].nombre_parseado
            igual = [o for o in lista if o is not t and extranjero(o) and raiz(an[o.id], o) == raiz(an[t.id], t)]
            dice = nom.dice_trad or nom.sufijo == "ES"
            if igual:
                t.rol = "traduccion"
            elif dice:
                libres = [o for o in lista if o is not t and extranjero(o) and o.rol == "original" and o.id not in cubiertos and clases_compatibles(an, t, o)]
                if len(libres) == 1:
                    t.rol = "traduccion"
        traducciones = [t for t in lista if t.rol == "traduccion"]
        originales = [o for o in lista if o.rol == "original" and not es_bilingue(an[o.id], o)]
        ya = {t.par for t in traducciones if t.par_manual and t.par}
        # 2) misma raíz
        for t in traducciones:
            if t.par:
                continue
            c = [o for o in originales if o is not t and idioma_de(an[o.id], o)[0] != "es" and raiz(an[o.id], o) == raiz(an[t.id], t)]
            if len(c) >= 1:
                t.par = c[0].id
        # 3) uno con uno
        sin_par = [t for t in traducciones if not t.par]
        libres = [o for o in originales if idioma_de(an[o.id], o)[0] != "es" and o.id not in ya and o.id not in {t.par for t in traducciones if t.par}]
        if len(sin_par) == 1 and len(libres) == 1:
            sin_par[0].par = libres[0].id
        # 4) los que más se parecen (≥ 85 %)
        sin_par = [t for t in traducciones if not t.par]
        if sin_par:
            libres = [o for o in originales if idioma_de(an[o.id], o)[0] != "es" and o.id not in {t.par for t in traducciones if t.par}]
            cand = sorted(((difflib.SequenceMatcher(None, raiz(an[o.id], o), raiz(an[t.id], t)).ratio(), t, o) for t in sin_par for o in libres), key=lambda x: -x[0])
            for r, t, o in cand:
                if r >= 0.85 and not t.par and o.id not in {x.par for x in traducciones if x.par}:
                    t.par = o.id
    return avisos


# --------------------------------------------------------------------------------------------- orden dentro de cada ítem
_ORDEN_EXENCION = ("carta_contador", "cedula", "tarjeta_profesional")


def _clave_orden(a: Asignacion, an: Analisis):
    sub = _ORDEN_EXENCION.index(a.subtipo) if a.subtipo in _ORDEN_EXENCION else 9
    return (0 if a.clave == SIGLA_EXENCION else 1, a.orden if a.orden > 0 else 10 ** 6, sub, (0, a.letra) if a.letra else (1, ""), _norm(an.nombre))


def docs_por_item(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis]) -> Dict[int, List[Asignacion]]:
    """Los documentos incluidos de cada ítem (por número), en el orden en que van en el PDF del ítem: primero la exención de tarifa (si hay), después cada
    original seguido de su traducción. Una traducción sin original queda al final."""
    res: Dict[int, List[Asignacion]] = {}
    por_n: Dict[int, List[Asignacion]] = {}
    for a in asigs:
        if not a.incluir or a.id not in an:
            continue
        it = _item_de(plan, a)
        if it is not None:
            por_n.setdefault(it.n, []).append(a)
    for n, lista in por_n.items():
        originales = sorted([a for a in lista if a.rol != "traduccion"], key=lambda a: _clave_orden(a, an[a.id]))
        salida: List[Asignacion] = []
        usados = set()
        for o in originales:
            salida.append(o)
            for t in sorted([t for t in lista if t.rol == "traduccion" and t.par == o.id], key=lambda t: _clave_orden(t, an[t.id])):
                salida.append(t)
                usados.add(t.id)
        salida += sorted([t for t in lista if t.rol == "traduccion" and t.id not in usados], key=lambda t: _clave_orden(t, an[t.id]))
        res[n] = salida
    return res


def letras_por_documento(lista: List[Asignacion], an: Dict[str, Analisis]) -> Dict[str, str]:
    """Si un ítem tiene más de un documento (original + su traducción cuentan como uno), cada uno lleva su letra: «9.A», «9.B». Se respetan las que ya traen."""
    unidades: List[List[Asignacion]] = []
    for a in lista:
        if a.rol == "traduccion" and unidades and any(a.par == x.id for x in unidades[-1]):
            unidades[-1].append(a)
        else:
            unidades.append([a])
    res: Dict[str, str] = {}
    if len(unidades) <= 1:
        for a in lista:
            res[a.id] = a.letra
        return res
    usadas = {a.letra for u in unidades for a in u if a.letra}
    libres = (c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in usadas)
    for u in unidades:
        letra = next((a.letra for a in u if a.letra), "") or next(libres, "")
        for a in u:
            res[a.id] = letra
    return res


# --------------------------------------------------------------------------------------------- nombres de los archivos del DOSSIER
def descripcion_doc(an: Analisis, a: Asignacion) -> str:
    base = (a.base or "").strip()
    if base and not nombre_generico(base):
        return base
    if a.clave == SIGLA_EXENCION:
        return DESCRIPCION_EXENCION.get(a.subtipo, DESCRIPCION_DOSSIER[SIGLA_EXENCION])
    return DESCRIPCION_DOSSIER.get(a.clave, a.clave or "DOCUMENTO")


def sufijo_idioma(an: Analisis, a: Asignacion) -> str:
    """El sufijo que lleva el nombre: el idioma del original («EN», «JA»), «ES» a la traducción, «EN-ES» al bilingüe; el original en español no lleva."""
    nom = an.nombre_parseado
    if a.rol == "traduccion":
        return "ES"
    if es_bilingue(an, a):
        if nom.bilingue and nom.sufijo:
            return nom.sufijo
        otros = [k for k in (an.idioma.idiomas if an.idioma_confiable else []) if k != "es"]
        return f"{otros[0].upper()}-ES" if otros else "ES"
    cod, _ = idioma_de(an, a)
    if cod in ("", "es"):
        return nom.sufijo if (nom.sufijo == "ES" and not a.idioma) or (not cod and nom.sufijo) else ""
    if nom.sufijo and ni.codigo_de_sufijo(nom.sufijo) == cod:
        return nom.sufijo                                           # se respeta como lo escribió la persona («JA», «CN»…)
    return cod.upper()


def nombre_dossier(plan: "nt.Plan", an: Analisis, a: Asignacion, letra: str) -> str:
    """«4. CVL FDA APOSTILLADO EN.pdf» · «9.A EVALUACIÓN DE DESEMPEÑO ES.pdf»."""
    if a.clave == SIGLA_CESION:
        num = "0"
    else:
        it = _item_de(plan, a)
        num = str(it.n) if it else "0"
    pref = f"{num}.{letra}" if letra else f"{num}."
    suf = sufijo_idioma(an, a)
    nombre = f"{pref} {descripcion_doc(an, a)}" + (f" {suf}" if suf else "")
    return limpiar_nombre(nombre) + "." + (an.ext or "pdf")


def _unico(nombre: str, usados: set) -> str:
    if nombre.lower() not in usados:
        usados.add(nombre.lower())
        return nombre
    base, ext = (nombre.rsplit(".", 1) + [""])[:2] if "." in nombre else (nombre, "")
    k = 2
    while True:
        cand = f"{base} ({k})" + (f".{ext}" if ext else "")
        if cand.lower() not in usados:
            usados.add(cand.lower())
            return cand
        k += 1


def nombres_dossier(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis]) -> Dict[str, str]:
    """id -> nombre de archivo en la carpeta DOSSIER (únicos). Solo los documentos incluidos y asignados a un ítem."""
    res: Dict[str, str] = {}
    usados: set = set()
    por_item = docs_por_item(plan, asigs, an)
    for n in sorted(por_item):
        letras = letras_por_documento(por_item[n], an)
        for a in por_item[n]:
            res[a.id] = _unico(nombre_dossier(plan, an[a.id], a, letras.get(a.id, a.letra)), usados)
    for a in asigs:                                                  # la cesión de tarifa va suelta, con su 0.
        if a.incluir and a.clave == SIGLA_CESION and a.id in an:
            res[a.id] = _unico(nombre_dossier(plan, an[a.id], a, ""), usados)
    return res


# =============================================================================================
#  ¿Qué falta?
# =============================================================================================
SIRVE, NO_SIRVE, REVISAR = "SIRVE", "NO SIRVE", "REVISAR"
EXENCION_TIPOS = {"carta_contador": "carta del contador", "cedula": "cédula del contador", "tarjeta_profesional": "tarjeta profesional del contador"}


@dataclass
class Estado:
    codigo: str = "faltan"             # faltan · definir · sin_asignar · no_sirven · por_revisar · idioma · traducciones · pares · listo
    titulo: str = ""
    mensaje: str = ""
    faltan: List[dict] = field(default_factory=list)
    por_definir: List[dict] = field(default_factory=list)
    sin_asignar: List[dict] = field(default_factory=list)
    no_sirven: List[dict] = field(default_factory=list)
    por_revisar: List[dict] = field(default_factory=list)
    sin_idioma: List[dict] = field(default_factory=list)
    por_traducir: List[dict] = field(default_factory=list)
    traducciones_sin_par: List[dict] = field(default_factory=list)
    no_aplican: List[dict] = field(default_factory=list)
    filas: List[dict] = field(default_factory=list)
    n_documentos: int = 0
    n_originales: int = 0
    n_traducciones: int = 0


def veredicto_de(a: Asignacion, veredictos: Dict[str, str]) -> str:
    """SIRVE · NO SIRVE · REVISAR · "" (sin revisar). La marca de la persona manda cuando dice que sirve; un NO SIRVE de la Mesa no se tapa con ella."""
    v = (veredictos or {}).get(a.id, "")
    if v == NO_SIRVE:
        return NO_SIRVE
    if a.revisado:
        return SIRVE
    return v


def _nombre_corto(an: Analisis) -> str:
    return an.nombre if len(an.nombre) <= 60 else an.nombre[:57] + "…"


def estado_tramite(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis], veredictos: Optional[Dict[str, str]] = None,
                   formulario_xlsx: bool = False, formulario_pdf: bool = False, exigir_revision: bool = True) -> Estado:
    """El estado del trámite: qué falta y qué sigue. Toma solo lo que la persona incluyó."""
    est = Estado()
    veredictos = veredictos or {}
    validas = claves_validas(plan)
    activos = [a for a in asigs if a.incluir and a.id in an]
    est.n_documentos = len(activos)
    est.sin_asignar = [{"id": a.id, "nombre": an[a.id].nombre, "razon": a.razon or "No se pudo reconocer el ítem."} for a in activos if a.clave not in validas]
    por_item = docs_por_item(plan, asigs, an)
    exencion_aplica = any(it.clave == SIGLA_EXENCION and it.aplica for it in plan.anexos)

    for it in plan.anexos:
        docs = por_item.get(it.n, []) if it.n is not None else []
        if it.n is None:                                             # la exención de tarifa va dentro del ítem 6
            continue
        originales = [d for d in docs if d.rol != "traduccion" and d.clave != SIGLA_EXENCION]
        fila = {"N": it.n, "Ítem": it.titulo, "Documentos": len(docs), "Estado": "", "Detalle": ""}
        if it.clave in SIN_DOCUMENTO_REQUERIDO:
            if it.clave == "FORMULARIO":
                fila["Estado"] = "📄 Formulario"
                fila["Detalle"] = ("Excel: " + ("sí" if formulario_xlsx else "falta") + " · PDF: " + ("sí" if formulario_pdf else "falta (sin él los folios no cuentan sus páginas)"))
                fila["Documentos"] = int(formulario_xlsx) + int(formulario_pdf)
            else:
                fila["Estado"] = "➖ Después"
                fila["Detalle"] = "El pago se hace después de radicar (desde el 30-nov-2026): no va en SOMETER."
            est.filas.append(fila)
            continue
        if it.estado == nt.NA or (it.estado == nt.COND and it.aplica is False):
            fila["Estado"] = "➖ No aplica"
            fila["Detalle"] = it.condicion
            if docs:
                est.no_aplican.append({"n": it.n, "titulo": it.titulo, "documentos": [an[d.id].nombre for d in docs], "condicion": it.condicion})
                fila["Estado"], fila["Detalle"] = "⚠️ No aplica", "Hay documentos, pero el ítem no aplica: no se incluirán. " + it.condicion
            est.filas.append(fila)
            continue
        if it.estado == nt.COND and it.aplica is None:
            est.por_definir.append({"n": it.n, "titulo": it.titulo, "condicion": it.condicion})
            fila["Estado"], fila["Detalle"] = "❓ Por definir", it.condicion
            est.filas.append(fila)
            continue
        # el ítem se pide
        extra = ""
        if it.clave == "ERL" and exencion_aplica:
            ex = [d for d in docs if d.clave == SIGLA_EXENCION]
            tipos = {d.subtipo for d in ex if d.subtipo}
            if len(ex) < 3:
                faltan_tipos = [EXENCION_TIPOS[k] for k in _ORDEN_EXENCION if k not in tipos]
                est.faltan.append({"n": it.n, "titulo": "Exención de tarifa por microempresa",
                                   "motivo": f"se necesitan 3 documentos (carta del contador, cédula y tarjeta profesional); hay {len(ex)}" +
                                             (f"; falta: {', '.join(faltan_tipos[:3 - len(ex)] if len(faltan_tipos) >= 3 - len(ex) else faltan_tipos)}" if len(ex) < 3 else "")})
                extra = "Falta la exención de tarifa. "
        if not originales:
            ayuda = " ".join(x for x in (it.condicion, it.nota) if x)
            est.faltan.append({"n": it.n, "titulo": it.titulo, "motivo": "no hay ningún documento" + (" (hay una traducción sin su original)" if docs else ""), "ayuda": ayuda})
            fila["Estado"], fila["Detalle"] = "❌ Falta", extra + "No hay ningún documento." + (f" {ayuda}" if ayuda else "")
            est.filas.append(fila)
            continue
        problemas: List[str] = []
        for d in originales:
            a_n = an[d.id]
            v = veredicto_de(d, veredictos)
            if v == NO_SIRVE:
                est.no_sirven.append({"id": d.id, "n": it.n, "nombre": a_n.nombre})
                problemas.append(f"«{_nombre_corto(a_n)}» NO SIRVE")
            elif exigir_revision and v != SIRVE:
                est.por_revisar.append({"id": d.id, "n": it.n, "nombre": a_n.nombre, "veredicto": v or "sin revisar"})
                problemas.append(f"«{_nombre_corto(a_n)}» sin revisar" if not v else f"«{_nombre_corto(a_n)}» por revisar")
            nt_ = necesita_traduccion(a_n, d)
            if nt_ is None:
                est.sin_idioma.append({"id": d.id, "n": it.n, "nombre": a_n.nombre})
                problemas.append(f"idioma de «{_nombre_corto(a_n)}» sin determinar")
            elif nt_ is True:
                traducida = any(t.rol == "traduccion" and t.par == d.id for t in docs)
                if not traducida:
                    cod, _ = idioma_de(a_n, d)
                    est.por_traducir.append({"id": d.id, "n": it.n, "nombre": a_n.nombre, "idioma": ni.NOMBRES.get(cod, cod), "paginas": a_n.n_paginas})
                    problemas.append(f"falta traducir «{_nombre_corto(a_n)}» ({ni.NOMBRES.get(cod, cod)})")
        for t in [d for d in docs if d.rol == "traduccion"]:
            if not t.par or t.par not in an or not any(o.id == t.par for o in docs):
                est.traducciones_sin_par.append({"id": t.id, "n": it.n, "nombre": an[t.id].nombre})
                problemas.append(f"la traducción «{_nombre_corto(an[t.id])}» no tiene original")
        if problemas:
            fila["Estado"] = "🌐 Falta traducción" if all(p.startswith("falta traducir") for p in problemas) else "🟡 Pendiente"
            fila["Detalle"] = extra + "; ".join(problemas)
        else:
            fila["Estado"], fila["Detalle"] = "✅ Listo", extra.strip()
        est.filas.append(fila)

    est.n_traducciones = sum(1 for a in activos if a.rol == "traduccion")
    est.n_originales = len(activos) - est.n_traducciones
    est.filas.sort(key=lambda f: f["N"])
    # --- el mensaje
    if est.faltan:
        est.codigo, est.titulo = "faltan", "Faltan documentos"
        est.mensaje = "Faltan: " + "; ".join(f"{f['n']}. {f['titulo']} ({f['motivo']})" for f in est.faltan)
    elif est.por_definir:
        est.codigo, est.titulo = "definir", "Falta definir qué aplica"
        est.mensaje = "Define si aplican: " + "; ".join(f"{f['n']}. {f['titulo']}" for f in est.por_definir)
    elif est.sin_asignar:
        est.codigo, est.titulo = "sin_asignar", "Hay documentos sin ítem"
        est.mensaje = "Asigna un ítem a: " + "; ".join(f["nombre"] for f in est.sin_asignar[:8])
    elif est.no_sirven:
        est.codigo, est.titulo = "no_sirven", "Hay documentos que no sirven"
        est.mensaje = "No sirven: " + "; ".join(f["nombre"] for f in est.no_sirven[:8]) + ". Pídelos de nuevo o corrígelos."
    elif est.por_revisar:
        est.codigo, est.titulo = "por_revisar", "Ya están todos los documentos; falta revisarlos"
        est.mensaje = "Por revisar: " + "; ".join(f["nombre"] for f in est.por_revisar[:8]) + ("…" if len(est.por_revisar) > 8 else "")
    elif est.sin_idioma:
        est.codigo, est.titulo = "idioma", "Confirma el idioma de algunos documentos"
        est.mensaje = "No pude saber el idioma de: " + "; ".join(f["nombre"] for f in est.sin_idioma[:8])
    elif est.por_traducir:
        est.codigo, est.titulo = "traducciones", "Ya está todo: solo faltan las traducciones"
        est.mensaje = "Falta traducir al español: " + "; ".join(f"{f['nombre']} ({f['idioma']})" for f in est.por_traducir[:10]) + ("…" if len(est.por_traducir) > 10 else "")
    elif est.traducciones_sin_par:
        est.codigo, est.titulo = "pares", "Hay traducciones sin su original"
        est.mensaje = "Dime a qué documento pertenece: " + "; ".join(f["nombre"] for f in est.traducciones_sin_par[:8])
    else:
        est.codigo, est.titulo = "listo", "Todo listo para armar el DOSSIER y la carpeta SOMETER"
        est.mensaje = "Están todos los documentos, revisados y con su traducción."
    return est


# =============================================================================================
#  Tablas para mostrar y para el Excel de estado
# =============================================================================================
def tabla_documentos(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis], veredictos: Optional[Dict[str, str]] = None) -> List[dict]:
    nombres = nombres_dossier(plan, asigs, an)
    filas = []
    for a in asigs:
        if a.id not in an:
            continue
        x = an[a.id]
        it = _item_de(plan, a)
        nt_ = necesita_traduccion(x, a)
        filas.append({
            "Archivo": x.nombre, "Ítem": (f"{it.n}. {it.titulo[:48]}" if it else ("0. Cesión de tarifa" if a.clave == SIGLA_CESION else "— sin asignar —")),
            "Tipo": "Traducción" if a.rol == "traduccion" else "Original", "Idioma": etiqueta_idioma(x, a),
            "Se traduce": "—" if a.rol == "traduccion" else ("Sí" if nt_ else "No" if nt_ is False else "?"),
            "Revisión": veredicto_de(a, veredictos or {}) or "sin revisar", "Páginas": x.n_paginas, "Cómo quedará en el DOSSIER": nombres.get(a.id, ""),
            "Cómo lo reconocí": f"{a.origen or '—'} ({a.confianza or '—'})"})
    return filas


def estado_a_excel(plan: "nt.Plan", est: Estado, asigs: List[Asignacion], an: Dict[str, Analisis], veredictos: Optional[Dict[str, str]] = None) -> bytes:
    import pandas as pd
    out = io.BytesIO()
    pend = []
    for clave, titulo in (("faltan", "Falta el documento"), ("por_definir", "Falta definir si aplica"), ("sin_asignar", "Sin ítem"), ("no_sirven", "No sirve"),
                          ("por_revisar", "Por revisar"), ("sin_idioma", "Idioma sin determinar"), ("por_traducir", "Falta traducir"),
                          ("traducciones_sin_par", "Traducción sin original")):
        for f in getattr(est, clave):
            pend.append({"Pendiente": titulo, "Ítem": f.get("n", ""), "Documento": f.get("nombre") or f.get("titulo", ""),
                         "Detalle": f.get("motivo") or f.get("condicion") or f.get("idioma") or f.get("razon") or f.get("veredicto") or ""})
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        pd.DataFrame([{"Estado": est.titulo, "Detalle": est.mensaje, "Documentos": est.n_documentos}]).to_excel(xw, sheet_name="Resumen", index=False)
        pd.DataFrame(est.filas).to_excel(xw, sheet_name="Por ítem", index=False)
        pd.DataFrame(pend or [{"Pendiente": "Nada pendiente"}]).to_excel(xw, sheet_name="Pendientes", index=False)
        pd.DataFrame(tabla_documentos(plan, asigs, an, veredictos)).to_excel(xw, sheet_name="Documentos", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ancho = max(len(str(c.value)) if c.value is not None else 0 for c in col[:80])
                ws.column_dimensions[col[0].column_letter].width = min(max(ancho + 2, 10), 70)
    return out.getvalue()


# =============================================================================================
#  La carpeta SOMETER: un PDF por ítem
# =============================================================================================
@dataclass
class Resultado:
    pdf: bytes = b""                                    # el dossier foliado completo
    plan: List[dict] = field(default_factory=list)
    cortes: Dict[str, bytes] = field(default_factory=dict)   # nombre final en SOMETER -> PDF del ítem
    total_folios: int = 0
    total_paginas: int = 0
    avisos: List[str] = field(default_factory=list)
    rangos_anexo: Dict[str, str] = field(default_factory=dict)
    xlsx_plan: bytes = b""
    nombres: Dict[str, str] = field(default_factory=dict)    # id -> nombre del archivo en DOSSIER
    items: List[dict] = field(default_factory=list)          # un renglón por PDF de SOMETER (número, archivo, documentos, folios)


def _a_pdf(an: Analisis, datos: bytes) -> bytes:
    return imagen_a_pdf(datos) if an.es_imagen else datos


def _n_paginas(pdf: bytes) -> int:
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(pdf), strict=False).pages) if pdf else 0
    except Exception:                                                    # noqa: BLE001
        return 0


def armar_someter(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_pdf: Optional[Tuple[str, bytes]] = None,
                  encabezado: Optional[dict] = None, opciones: Optional[dict] = None, progreso=None) -> Resultado:
    """Foliado del dossier completo y un PDF por ítem (todos los documentos del ítem, cada original seguido de su traducción)."""
    import nexus_dossier as nd
    res = Resultado()
    opc = {"posicion_folio": "inf_der", "contar_separadoras": True, "tamano_hoja": "carta", "incluir_separadora_en_cortes": True}
    opc.update(opciones or {})
    res.nombres = nombres_dossier(plan, asigs, an)
    por_item = docs_por_item(plan, asigs, an)
    anexos: List[dict] = []
    nuevos: Dict[str, Tuple[str, str]] = {}                  # número -> (nombre que arma nexus_dossier, nombre que lleva en SOMETER)

    def _titulo_pdf(it) -> str:
        return TITULO_SEPARADORA.get(it.clave, it.titulo)

    it_form = next((i for i in plan.anexos if i.clave == "FORMULARIO"), None)
    if formulario_pdf and it_form is not None:
        titulo = _titulo_pdf(it_form)
        anexos.append({"numero": str(it_form.n), "titulo": titulo, "articulo": it_form.art,
                       "docs": [{"nombre": limpiar_nombre(_sin_extension(formulario_pdf[0])) + ".pdf", "bytes": formulario_pdf[1], "tipo": "original", "titulo": "Formulario de solicitud"}]})
        nuevos[str(it_form.n)] = (f"{nd._limpiar_nombre(str(it_form.n))}. {nd._limpiar_nombre(titulo)}.pdf", nombre_someter(it_form))
    for it in plan.anexos:
        if it.n is None or it.clave in SIN_DOCUMENTO_REQUERIDO:
            continue
        docs = por_item.get(it.n, [])
        if not docs:
            continue
        if it.estado == nt.NA or (it.estado == nt.COND and it.aplica is False):
            res.avisos.append(f"El ítem {it.n} ({it.titulo}) no aplica en este trámite: sus documentos no se incluyeron.")
            continue
        if it.estado == nt.COND and it.aplica is None:
            res.avisos.append(f"El ítem {it.n} ({it.titulo}) está por definir: sus documentos no se incluyeron hasta saber si aplica.")
            continue
        lista = []
        for a in docs:
            datos = archivos.get(a.id)
            if datos is None:
                res.avisos.append(f"No tengo el archivo «{an[a.id].nombre}»: no se incluyó.")
                continue
            try:
                pdf = _a_pdf(an[a.id], datos)
            except Exception as e:                                       # noqa: BLE001
                res.avisos.append(f"No pude pasar «{an[a.id].nombre}» a PDF ({type(e).__name__}): no se incluyó.")
                continue
            tipo = "traduccion" if a.rol == "traduccion" else "original"
            lista.append({"nombre": re.sub(r"\.[A-Za-z0-9]{1,5}$", "", res.nombres.get(a.id, an[a.id].nombre)) + ".pdf", "bytes": pdf, "tipo": tipo,
                          "titulo": "" if tipo == "traduccion" else descripcion_doc(an[a.id], a)})
        if lista:
            titulo = _titulo_pdf(it)
            anexos.append({"numero": str(it.n), "titulo": titulo, "articulo": it.art, "docs": lista})
            nuevos[str(it.n)] = (f"{nd._limpiar_nombre(str(it.n))}. {nd._limpiar_nombre(titulo)}.pdf", nombre_someter(it))
    if not anexos:
        res.avisos.append("No hay documentos para armar el dossier.")
        return res
    r = nd.armar_dossier(anexos, encabezado or {}, posicion_folio=opc["posicion_folio"], contar_separadoras=opc["contar_separadoras"], tamano_hoja=opc["tamano_hoja"],
                         incluir_separadora_en_cortes=opc["incluir_separadora_en_cortes"], progreso=progreso)
    res.avisos += list(r.get("avisos", []))
    res.pdf, res.plan, res.total_folios, res.total_paginas, res.rangos_anexo = r["pdf"], r["plan"], r["total_folios"], r["total_paginas"], r["rangos_anexo"]
    for numero, (viejo, nuevo) in nuevos.items():
        if viejo in r["cortes"]:
            res.cortes[nuevo] = r["cortes"][viejo]
    for fila in res.plan:
        n = str(fila.get("Anexo"))
        if n in nuevos:
            fila["Archivo SOMETER"] = nuevos[n][1]
    for numero, (viejo, nuevo) in sorted(nuevos.items(), key=lambda kv: nd._num_orden(kv[0])):
        res.items.append({"Ítem": numero, "Archivo SOMETER": nuevo, "Folios": res.rangos_anexo.get(numero, ""), "Páginas": _n_paginas(res.cortes.get(nuevo, b""))})
    if res.plan:
        res.xlsx_plan = nd.plan_a_excel(res.plan, res.rangos_anexo, res.total_folios)
    return res


# =============================================================================================
#  Los ZIP (se descomprimen dentro de la carpeta del trámite)
# =============================================================================================
def nombre_formulario(producto: str, ext: str) -> str:
    p = limpiar_nombre(producto, 60) if str(producto or "").strip() else ""
    return f"1. FORMULARIO RSN{(' ' + p) if p else ''}.{ext}"


def zip_dossier(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_xlsx: Optional[Tuple[str, bytes]] = None,
                formulario_pdf: Optional[Tuple[str, bytes]] = None, producto: str = "", rotulo: str = "", someter: Optional[Resultado] = None) -> Tuple[bytes, List[str]]:
    """ZIP con la carpeta DOSSIER: los documentos con su nombre de Tree y las subcarpetas SOMETER, BORRADORES y VARIOS.
    Con `someter` (etapa 2) lleva además el dossier foliado, el plan de folios y la carpeta SOMETER llena."""
    avisos: List[str] = []
    nombres = someter.nombres if (someter and someter.nombres) else nombres_dossier(plan, asigs, an)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for c in CARPETAS_VACIAS:
            zf.writestr(f"{RAIZ}/{c}/", b"")
        for id_, nombre in nombres.items():
            if id_ in archivos:
                zf.writestr(f"{RAIZ}/{nombre}", archivos[id_])
            else:
                avisos.append(f"No tengo el archivo de «{nombre}»: no quedó en el ZIP.")
        if formulario_xlsx:
            zf.writestr(f"{RAIZ}/{nombre_formulario(producto, 'xlsx')}", formulario_xlsx[1])
        if formulario_pdf:
            zf.writestr(f"{RAIZ}/{nombre_formulario(producto, 'pdf')}", formulario_pdf[1])
        if someter is not None:
            rot = limpiar_nombre(rotulo or producto or "trámite", 60)
            if someter.pdf:
                zf.writestr(f"{RAIZ}/DOSSIER {rot} FOLIADO v1.pdf", someter.pdf)
            if someter.xlsx_plan:
                zf.writestr(f"{RAIZ}/Plan de folios {rot}.xlsx", someter.xlsx_plan)
            for nombre, datos in someter.cortes.items():
                zf.writestr(f"{RAIZ}/SOMETER/{nombre}", datos)
            for a in asigs:                                              # la cesión de tarifa va a SOMETER tal cual
                if a.incluir and a.clave == SIGLA_CESION and a.id in archivos and a.id in an:
                    try:
                        zf.writestr(f"{RAIZ}/SOMETER/0. CESION DE TARIFA.pdf", _a_pdf(an[a.id], archivos[a.id]))
                    except Exception as e:                               # noqa: BLE001
                        avisos.append(f"No pude pasar la cesión de tarifa a PDF ({type(e).__name__}).")
            if formulario_xlsx:
                zf.writestr(f"{RAIZ}/SOMETER/3. FORMULARIO UNICO.xlsx", formulario_xlsx[1])
    return buf.getvalue(), avisos


def zip_someter(someter: Resultado, asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_xlsx: Optional[Tuple[str, bytes]] = None) -> bytes:
    """Solo la carpeta SOMETER (los PDF por ítem + la cesión + el Excel del formulario), lista para subir a la Oficina Virtual."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nombre, datos in someter.cortes.items():
            zf.writestr(nombre, datos)
        for a in asigs:
            if a.incluir and a.clave == SIGLA_CESION and a.id in archivos and a.id in an:
                try:
                    zf.writestr("0. CESION DE TARIFA.pdf", _a_pdf(an[a.id], archivos[a.id]))
                except Exception:                                        # noqa: BLE001
                    pass
        if formulario_xlsx:
            zf.writestr("3. FORMULARIO UNICO.xlsx", formulario_xlsx[1])
    return buf.getvalue()

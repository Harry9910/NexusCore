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

import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, NamedTuple, Optional, Tuple

import nexus_cvl as ncv
import nexus_idioma as ni
import nexus_tramite as nt

REGLAS = {
    "armador": (
        "Reconoce cada archivo que subes por el numeral con que empieza su nombre («4. CVL …») o, si no lo tiene, por lo que dice adentro; lo ubica en su ítem del formulario y te pregunta cuando no está seguro.",
        "Arma la carpeta DOSSIER como la de Tree: los documentos sueltos con el nombre «numeral. DESCRIPCIÓN SUFIJO» (EN, ES, EN-ES…) y las subcarpetas SOMETER, BORRADORES y VARIOS, en un ZIP para descomprimir en la carpeta del trámite.",
        "No toca el formulario: solo copia tu Excel dentro del DOSSIER. El FOLIO, los datos y la firma los pones tú.",
        "En los registros nuevos de riesgo I y IIa el portal exige una declaración de que se poseen manuales de operación y mantenimiento en castellano y de su entrega al usuario: la reconoce, la pide como faltante "
        "(la prepara Tree con el membrete del cliente y la firma el representante legal) y la lleva suelta a SOMETER («0. DECLARACION DE MANUALES»), sin folio. En equipos biomédicos es el ítem 15.",
        "Si ya están todos los documentos y revisados y solo falta traducir, lo dice y te pide subir las traducciones (las haces tú).",
        "Qué es traducción de qué lo decide el CONTENIDO (el idioma del texto, las fechas, los números y los códigos que se conservan, y las páginas), nunca el nombre del archivo: una traducción puede llamarse «ES», «traducido», «scan_0042» o igual que el original. Toma el ítem y el nombre de su original.",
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
SIGLA_MANUALES = nt.SIGLA_DECL_MANUALES                           # «0. DECLARACIÓN DE MANUALES»: carta suelta que el portal pide al someter un registro nuevo de riesgo I y IIa; no se folia
NOMBRE_SOMETER_MANUALES = "0. DECLARACION DE MANUALES"
SUELTOS = (SIGLA_CESION, SIGLA_MANUALES)                          # documentos con «0.»: no son un ítem del formulario, van tal cual a SOMETER y no se folian
ITEM_ERL = 6                                                      # los documentos de exención de tarifa van primero dentro del PDF del ítem 6
MAX_PAGINAS_OCR = 3                                               # basta para saber el idioma de un escaneo


def hash_corto(datos: bytes) -> str:
    """El mismo identificador que usa la Mesa de trámite para un documento (así se cruzan sus veredictos)."""
    return hashlib.sha256(datos).hexdigest()[:16]


def id_base(id_: str) -> str:
    """El identificador del contenido: cuando el mismo archivo va en dos ítems, el segundo lleva «~2» al final para no confundirse con el primero."""
    return str(id_).split("~")[0]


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
    SIGLA_EXENCION: "EXENCIÓN DE TARIFA", SIGLA_CESION: "CESIÓN DE TARIFA", SIGLA_MANUALES: "DECLARACIÓN DE MANUALES",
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
             r"registro unico empresarial|business registration certificate", 0, 4),
            # un certificado de la cámara dice las tres cosas, y todas suman (la carta del contador y la cédula también dicen «microempresa» y «cédula de ciudadanía»)
            (r"existencia y representacion legal", 0, 2), (r"matricula mercantil", 0, 1.5), (r"camara de comercio", 0, 1.5)],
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
    SIGLA_EXENCION: [(r"carta del contador|contador publico|tarjeta profesional|cedula|exencion|microempresa|ley 2069|junta central de contadores|"
                      r"certific\w* (de )?ingresos|certific\w* (de )?microempresa", 4, 0),
                     (r"contador publico|tarjeta profesional|cedula de ciudadania|junta central de contadores|microempresa|ley 2069", 0, 4),
                     # marcas propias de la carta del contador: cada una suma (una cámara de comercio también dice «cédula de ciudadanía» y «microempresa», pero no estas)
                     (r"contador publico", 0, 1.5), (r"tarjeta profesional", 0, 1.5), (r"junta central de contadores", 0, 1.5), (r"ley 2069", 0, 1.5),
                     (r"certificacion de ingresos|certificado de ingresos|caracteristicas de la empresa", 0, 1.5)],
    SIGLA_CESION: [(r"cesion de tarifa|cesion tarifa", 6, 5)],
}
_REGLAS_C = {k: [(re.compile(p), wn, wt) for p, wn, wt in v] for k, v in _REGLAS.items()}

UMBRAL_ALTA, UMBRAL_MEDIA, MARGEN_ALTA, MARGEN_MEDIA = 6.0, 3.5, 3.0, 2.0
MAX_CARACTERES_CLASIFICACION = 9000


def subtipo_exencion(texto_norm: str, nombre_norm: str = "") -> str:
    """Cuál de los tres documentos de la exención parece ser (carta del contador, cédula o tarjeta profesional), o «».
    `texto_norm`: el nombre y las primeras páginas, normalizados; `nombre_norm`: solo el nombre del archivo, que manda cuando lo dice."""
    if re.search(r"antecedentes disciplinarios", texto_norm):          # el certificado de la Junta Central de Contadores no es la tarjeta: no se confunde con ella
        return ""
    # un archivo llamado «tarjeta profesional» o «cédula» es eso aunque su texto mencione otra cosa; el de «certificación de ingresos» o «contador» es la carta
    if nombre_norm:
        if re.search(r"tarjeta profesional|junta central", nombre_norm):
            return "tarjeta_profesional"
        if re.search(r"cedula", nombre_norm):
            return "cedula"
        if re.search(r"carta del contador|certific\w* (de )?(ingresos|microempresa|tamano|mipyme|clasificacion)|tamano (de la )?empresa|tamano empresarial|mipyme|contador", nombre_norm):
            return "carta_contador"
    # la carta del contador también nombra su tarjeta profesional y la Junta («Contador Público con Tarjeta Profesional No. …, inscrito ante la Junta Central de Contadores, CERTIFICO QUE…»):
    # si certifica algo de la empresa es la carta, no la tarjeta
    if re.search(r"\bcertifico\b|\bcertifica que\b|\bhago constar\b|\bhace constar\b|\bcertificamos\b|\bmanifiesto que\b|\bdeclaro que la informacion\b", texto_norm) \
            and re.search(r"contador|revisor fiscal", texto_norm) and re.search(r"ingresos|microempresa|sociedad|\bnit\b|empresa", texto_norm):
        return "carta_contador"
    # la certificación del tamaño de la empresa tiene marcas propias que ni la tarjeta ni la cédula traen (el decreto que clasifica a las empresas por su tamaño, «MIPYME»…)
    if re.search(r"decreto (no )?\.?\s*957|certificacion mipyme|tamano empresarial|tamano de (la )?empresa|clasificacion empresarial|clase de empresa", texto_norm) and re.search(r"contador|revisor fiscal", texto_norm):
        return "carta_contador"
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
    idioma_pag_es: int = -1                            # páginas con español y páginas con otro idioma (ver nexus_idioma.Idioma); -1: no se contó
    idioma_pag_otro: int = -1
    anclas: List[str] = field(default_factory=list)    # fechas, números y códigos del texto: lo que una traducción conserva (con ellos se emparejan original y traducción)

    @property
    def idioma(self) -> "ni.Idioma":
        return ni.Idioma(proporciones=dict(self.idioma_props), principal=self.idioma_principal, confiable=self.idioma_confiable,
                         por_pagina=list(self.idioma_por_pagina), n_paginas=self.n_paginas, fuente=self.idioma_fuente,
                         pag_es=self.idioma_pag_es, pag_otro=self.idioma_pag_otro)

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
    an.idioma_pag_es, an.idioma_pag_otro = i.pag_es, i.pag_otro


def separar_repetidos(entradas: List[Tuple[str, bytes]], existentes: Optional[List[Tuple[str, bytes]]] = None) -> Tuple[List[Tuple[str, bytes]], List[str]]:
    """De los archivos que llegan deja los que no repiten a otro ya cargado, y avisa de los que salta. Devuelve (los que entran, los avisos).
    Mismo contenido y mismo ítem (o el nombre no dice el ítem): es el mismo archivo otra vez, se salta.
    Mismo contenido pero el nombre lo pone en OTRO ítem: entra como documento aparte. El equipo usa un mismo estudio en dos ítems (p. ej. como «11. Método de esterilización»
    y como «13. Vida útil») y en el dossier ese estudio va dos veces, cada una con sus folios; saltarlo dejaba el segundo ítem sin documento."""
    vistos: Dict[str, List[Tuple[str, Optional[int]]]] = {}
    for nombre, datos in (existentes or []):                          # `datos` puede ser el contenido o, para no volver a leerlo del disco, su identificador (hash_corto)
        h = datos if isinstance(datos, str) else hash_corto(datos)
        vistos.setdefault(h, []).append((nombre, parsear_nombre(nombre).numeral))
    nuevos: List[Tuple[str, bytes]] = []
    avisos: List[str] = []
    for nombre, datos in entradas:
        h = hash_corto(datos)
        num = parsear_nombre(nombre).numeral
        previos = vistos.get(h, [])
        if previos:
            mismos = [p for p in previos if p[1] is None or num is None or p[1] == num]
            if mismos:
                avisos.append(f"«{nombre}» ya estaba (es el mismo archivo que «{mismos[0][0]}»): no lo repetí.")
                continue
            avisos.append(f"«{nombre}» es el mismo archivo que «{previos[0][0]}», pero su nombre lo pone en otro ítem (el {num}): lo tomé también como documento de ese ítem.")
        vistos.setdefault(h, []).append((nombre, num))
        nuevos.append((nombre, datos))
    return nuevos, avisos


def normalizar_pdfs(archivos: List[Tuple[str, bytes]]) -> Tuple[List[Tuple[str, bytes]], List[str]]:
    """Antes de leer los PDF: los que están mal armados por dentro (pypdf les cuenta menos páginas de las que tienen y los visores sí las ven) se reconstruyen, para que el
    análisis, el auditor y el dossier trabajen sobre todas las páginas. Devuelve ([(nombre, pdf)], avisos para la persona). Lo que no es PDF pasa igual."""
    import nexus_dossier as nd
    salida: List[Tuple[str, bytes]] = []
    avisos: List[str] = []
    for nombre, datos in archivos:
        if _extension(nombre) in EXT_PDF:
            datos, aviso = nd.reparar_paginas(datos, nombre)
            if aviso:
                avisos.append(aviso)
        salida.append((nombre, datos))
    return salida, avisos


def analizar_archivos(archivos: List[Tuple[str, bytes]], usar_ocr: bool = True, progreso=None, ids_usados=None) -> List[Analisis]:
    """Analiza varios archivos. El OCR de todos los escaneos corre a la vez (de a 2 páginas), no uno detrás de otro.
    Cada análisis lleva un identificador propio: el del contenido, o el del contenido con «~2», «~3»… si ese ya lo tiene otro archivo (de esta lista o de `ids_usados`)."""
    pendientes = []
    res: List[Analisis] = []
    usados = set(ids_usados or ())
    for k, (nombre, datos) in enumerate(archivos):
        id_ = hash_corto(datos)
        n_copia = 2
        while id_ in usados:
            id_ = f"{hash_corto(datos)}~{n_copia}"
            n_copia += 1
        usados.add(id_)
        an = Analisis(id=id_, nombre=nombre, ext=_extension(nombre), tamano=len(datos), nombre_parseado=parsear_nombre(nombre))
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
        an.anclas = extraer_anclas(info.paginas)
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
    conflicto: str = ""              # el número del nombre dice un ítem y el contenido claramente otro (se explica aquí para avisarle a la persona)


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


_RE_MAN_A = re.compile(r"\bmanuales? de operacion y mantenimiento\b")
_RE_MAN_IDIOMA = re.compile(r"\b(castellano|espanol)\b")
_RE_MAN_ENTREGA = re.compile(r"\b(entrega\w*|entregar\w*|suministr\w*)\b")
_RE_MAN_DECLARA = re.compile(r"\b(certifica\w*|declara\w*|garantiza\w*|posee\w*|afirma\w*|manifiesta\w*|se compromete\w*)\b")


def declara_manuales(an: Analisis) -> str:
    """¿Es la carta que declara que se poseen manuales de operación y mantenimiento en castellano y que se entregan al usuario (la que pide el portal en los registros
    nuevos de riesgo I y IIa)? «alta» · «media» · «» (no). Por su nombre («Declaración de importador (manuales)») o por lo que dice; un manual de usuario NO es esto:
    nunca se decide por la sola palabra «manual»."""
    nombre = _norm(_sin_extension(an.nombre))
    texto = _norm(an.texto or "")
    if re.search(r"\b(declaracion|declaration)\b", nombre) and re.search(r"\bmanuales?\b", nombre):
        return "alta"
    corto = 0 < an.n_paginas <= 3                                    # la carta es de una página; un manual tiene muchas
    if corto and _RE_MAN_A.search(texto) and _RE_MAN_IDIOMA.search(texto) and _RE_MAN_ENTREGA.search(texto) and re.search(r"\busuario", texto) and _RE_MAN_DECLARA.search(texto):
        return "alta"
    if re.search(r"\bimportador\b", nombre) and re.search(r"\bmanuales\b", nombre):
        return "media"
    if corto and _RE_MAN_A.search(texto) and re.search(r"\busuario", texto) and _RE_MAN_DECLARA.search(texto):
        return "media"
    return ""


def _otro_item_por_contenido(an: Analisis, plan: "nt.Plan", it: "nt.ItemAnexo") -> Optional[Tuple[str, float]]:
    """El número del nombre dice el ítem `it`, pero ni el nombre ni el texto traen nada de ese ítem y sí, con claridad, de otro: (sigla del otro, puntaje) o None.
    Solo cuando el ítem del número se puede reconocer por palabras (el formulario no) y no hay NINGUNA señal de él: un número bien puesto nunca se contradice."""
    if it.clave == "FORMULARIO" or sigla_canonica(it.clave) not in _REGLAS_C:
        return None
    p = puntuar(an, [i.clave for i in plan.anexos if i.n is not None and i.clave not in ("FORMULARIO", "PAGO")] + [SIGLA_EXENCION, SIGLA_CESION])
    if p.get(it.clave, 0) > 0 or not p:
        return None
    orden = sorted(p.items(), key=lambda kv: -kv[1])
    mejor, s1 = orden[0]
    s2 = orden[1][1] if len(orden) > 1 else 0.0
    if mejor != it.clave and s1 >= UMBRAL_MEDIA and s1 - s2 >= MARGEN_MEDIA:
        return mejor, s1
    return None


def reconocer(an: Analisis, plan: "nt.Plan") -> Sugerencia:
    """A qué ítem del plan pertenece el documento: primero el número de su nombre, después las palabras de su nombre y de sus primeras páginas.
    Si el número dice un ítem y el contenido —sin ninguna señal de ese ítem— dice claramente otro, el número se respeta y se avisa (`conflicto`); solo los documentos de la
    exención y de la cesión de tarifa, que no tienen numeral propio, van por su contenido: con el número del Poder o del pago se perderían."""
    por_n = {it.n: it for it in plan.anexos if it.n is not None}
    por_clave = {it.clave: it for it in plan.anexos}
    nom = an.nombre_parseado
    # 0a. declaración de manuales de operación y mantenimiento (la pide el portal): se reconoce por lo que es, no por el número de su nombre («15.» o «8.D» no la ubican bien).
    #     En equipos biomédicos es el ítem 15 («Declaración del importador»); en dispositivos médicos va suelta, sin folio.
    if SIGLA_MANUALES in por_clave or "DECL IMPORTADOR" in por_clave:
        seguro = declara_manuales(an)
        if seguro:
            aparte = f" El número de su nombre ({nom.numeral}) no cuenta: esta carta no es un ítem del formulario de dispositivos médicos." if (nom.numeral not in (None, 0) and SIGLA_MANUALES in por_clave) else ""
            if SIGLA_MANUALES in por_clave:
                return Sugerencia(SIGLA_MANUALES, seguro, "palabras", "Es la declaración de manuales de operación y mantenimiento en castellano: la pide el portal; va suelta a SOMETER "
                                  "(«0. DECLARACION DE MANUALES»), sin folio." + aparte)
            return Sugerencia("DECL IMPORTADOR", seguro, "palabras", "Es la declaración de manuales de operación y mantenimiento en castellano: en equipos biomédicos es el ítem 15 (declaración del importador).")
    # 0. cesión de tarifa (no es un ítem del formulario): el nombre lo dice, o empieza por «0.» y el contenido está de acuerdo
    if re.search(r"cesion (de )?tarifa", _norm(nom.original)):
        return Sugerencia(SIGLA_CESION, "alta", "numero", "Va a SOMETER tal cual («0. CESIÓN DE TARIFA»): no se folia.")
    obs = ""
    if nom.numeral == 0:
        # el «0.» es la costumbre de la cesión, pero en las carpetas también lo llevan los documentos del contador (la exención) o una carta suelta: se confirma con el contenido
        p0 = puntuar(an, [SIGLA_CESION, SIGLA_EXENCION])
        ces, exe = p0.get(SIGLA_CESION, 0.0), p0.get(SIGLA_EXENCION, 0.0)
        if ces >= UMBRAL_MEDIA and ces >= exe:
            return Sugerencia(SIGLA_CESION, "alta", "numero", "Va a SOMETER tal cual («0. CESIÓN DE TARIFA»): no se folia.")
        if exe >= UMBRAL_MEDIA and exe > ces:
            return Sugerencia(SIGLA_EXENCION, "alta" if (exe >= UMBRAL_ALTA and exe - ces >= MARGEN_ALTA) else "media", "palabras",
                              "El nombre empieza por 0, pero el contenido es de la exención de tarifa (va primero dentro del ítem 6).", puntajes=p0,
                              subtipo=subtipo_exencion(_norm(nom.original + " " + an.texto), _norm(nom.original)))
        if not (an.texto or "").strip():
            return Sugerencia(SIGLA_CESION, "media", "numero", "El nombre empieza por 0 (la cesión de tarifa), pero no pude leer el documento: confírmalo.")
        obs = "El nombre empieza por 0 (la cesión de tarifa), pero el contenido no habla de eso. "
    # 1. el número del nombre
    if nom.numeral is not None:
        it = por_n.get(nom.numeral)
        if it is not None:
            sug = Sugerencia(it.clave, "alta", "numero", f"El nombre empieza por {nom.numeral} («{it.titulo[:50]}»).")
            if nom.numeral == ITEM_ERL:                          # en el ítem 6 también van los tres documentos de la exención
                p = puntuar(an, [SIGLA_EXENCION, "ERL"])
                if p.get(SIGLA_EXENCION, 0) - p.get("ERL", 0) >= MARGEN_MEDIA and p.get(SIGLA_EXENCION, 0) >= UMBRAL_MEDIA:
                    sug.sigla, sug.subtipo = SIGLA_EXENCION, subtipo_exencion(_norm(nom.original + " " + an.texto), _norm(nom.original))
                    sug.razon = "Documento de la exención de tarifa (va primero dentro del ítem 6)."
            else:
                otro = _otro_item_por_contenido(an, plan, it)
                if otro is not None:
                    sigla, _pt = otro
                    it_otro = next((i for i in plan.anexos if i.clave == sigla), None)
                    destino = (f"{it_otro.n}. {it_otro.titulo[:40]}" if it_otro is not None and it_otro.n is not None
                               else ("la exención de tarifa" if sigla == SIGLA_EXENCION else "la cesión de tarifa"))
                    aviso = f"el nombre empieza por {nom.numeral} («{it.titulo[:40]}») pero el contenido parece de {destino}"
                    if sigla in (SIGLA_EXENCION, SIGLA_CESION):
                        # la exención y la cesión de tarifa no tienen numeral propio en el formulario: el que les ponga el equipo (2, 3…) es de costumbre, y con él se perderían
                        sug = Sugerencia(sigla, "media", "palabras", f"El nombre dice {nom.numeral} («{it.titulo[:40]}»), pero el contenido es de {destino}.",
                                         subtipo=subtipo_exencion(_norm(nom.original + " " + an.texto), _norm(nom.original)) if sigla == SIGLA_EXENCION else "", conflicto=aviso + ": lo puse ahí; revísalo.")
                    else:
                        sug.conflicto = aviso + ". Respeté tu número; si no es así, cámbialo en «✏️ Corregir un documento»."
            return sug
        obs = obs or f"El número {nom.numeral} del nombre no existe en el formulario de este trámite. "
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
        sig.subtipo = subtipo_exencion(_norm(nom.original + " " + an.texto), _norm(nom.original))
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
    par_razon: str = ""                # por qué se emparejó así (lo calcula `emparejar`; nunca por el nombre del archivo)
    no_traducir: Optional[bool] = None  # None = lo normal para ese ítem; True = decidido por la persona
    revisado: bool = False             # la persona lo revisó y sirve
    incluir: bool = True
    orden: int = 0                     # 0 = automático
    subtipo: str = ""                  # exención: carta_contador | cedula | tarjeta_profesional
    origen: str = ""                   # numero | palabras | manual
    confianza: str = ""                # alta | media | baja
    razon: str = ""
    conflicto: str = ""                # el número del nombre decía otro ítem que el contenido (ver `reconocer`)


def nueva_asignacion(an: Analisis, sug: Sugerencia) -> Asignacion:
    nom = an.nombre_parseado
    return Asignacion(id=an.id, clave=sug.sigla, letra=nom.letra, base="" if nombre_generico(nom.descripcion) else nom.descripcion,
                      subtipo=sug.subtipo, origen=sug.origen, confianza=sug.confianza, razon=sug.razon, conflicto=sug.conflicto)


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
# Qué es traducción de qué lo decide el CONTENIDO, nunca el nombre del archivo: la persona traduce en distintas plataformas y el archivo puede llamarse «ES»,
# «traducido», «scan_0042» o igual que el original. Lo que se compara: el idioma del texto, las fechas, los números y los códigos (que una traducción conserva
# tal cual) y el número de páginas (las traducciones de Tree conservan el diseño del original).
_RE_ANCLA = re.compile(r"[a-z0-9@][a-z0-9@_\-/.:,]*")
_OCR_CONFUSOS = str.maketrans({"o": "0", "l": "1", "i": "1"})       # lo que un OCR suele confundir dentro de un código
MAX_ANCLAS = 800
AUTO_MIN = 0.55          # parecido mínimo para reconocer SOLA a una traducción (si la persona no dijo que lo es)
AUTO_PAGINAS = 0.6       # y páginas parecidas (hasta 2 de diferencia en un documento corto)
DECLARADA_MIN = 0.25     # parecido mínimo para emparejar una traducción que la persona dijo que lo es
MARGEN = 0.08            # si dos originales se parecen casi igual, no se escoge: se pregunta
AUTO_EVIDENCIA = 3.0     # evidencia mínima (códigos iguales, contados con su peso) para reconocer SOLA a una traducción
DECLARADA_EVIDENCIA = 0.9  # y para emparejar una que la persona dijo que lo es (un solo código propio del documento ya cuenta)

_MESES = {
    "1": "enero ene january jan janvier gennaio janeiro januar", "2": "febrero feb february febrero fevrier febbraio fevereiro februar",
    "3": "marzo mar march mars marz marco", "4": "abril abr april apr avril aprile", "5": "mayo may mai maggio maio",
    "6": "junio jun june juin giugno junho juni", "7": "julio jul july juillet luglio julho juli", "8": "agosto ago august aug aout agosto",
    "9": "septiembre setiembre sep sept september septembre settembre setembro", "10": "octubre oct october octobre ottobre outubro oktober",
    "11": "noviembre nov november novembre novembro", "12": "diciembre dic december dec decembre dicembre dezembro dezember",
}
MES_NUM = {nombre: int(n) for n, nombres in _MESES.items() for nombre in nombres.split()}
_RE_FECHA_NUM = re.compile(r"(?<![0-9])(\d{1,4})[-/.](\d{1,2})[-/.](\d{1,4})(?![0-9])")
_RE_FECHA_CJK = re.compile(r"(\d{4})\s*[年년]\s*(\d{1,2})\s*[月월]\s*(\d{1,2})\s*[日일]")
_RE_FECHA_DMA = re.compile(r"(?<![0-9])(\d{1,2})\s*(?:st|nd|rd|th|o|º|°)?\.?\s*(?:de |del |of )?([a-z]{3,10})\.?,?\s*(?:de |del |of )?(\d{4})(?![0-9])")
_RE_FECHA_MDA = re.compile(r"(?<![a-z])([a-z]{3,10})\.?\s+(\d{1,2})\s*(?:st|nd|rd|th)?,?\s+(\d{4})(?![0-9])")


def _fecha(d: int, m: int, a: int) -> str:
    """La misma fecha escrita de cualquier modo («15/03/2026», «2026-03-15», «15 de marzo de 2026», «March 15, 2026», «2026年3月15日») da el mismo ancla."""
    if not (1 <= d <= 31 and 1 <= m <= 12 and 1900 <= a <= 2100):
        return ""
    return "fecha:" + "-".join(sorted((f"{d:02d}", f"{m:02d}", str(a))))


def _fechas(txt: str) -> Tuple[List[str], str]:
    """Las fechas del texto (ya en minúsculas y sin tildes) y el texto sin ellas."""
    res: List[str] = []

    def num(m):
        v = [m.group(1), m.group(2), m.group(3)]
        años = [x for x in v if len(x) == 4]
        otros = [x for x in v if len(x) <= 2]
        if len(años) == 1 and len(otros) == 2:
            f = _fecha(int(otros[0]), int(otros[1]), int(años[0]))
            f = f or _fecha(int(otros[1]), int(otros[0]), int(años[0]))
            if f:
                res.append(f)
                return " "
        return m.group(0)

    def dma(m):
        mes = MES_NUM.get(m.group(2))
        f = _fecha(int(m.group(1)), mes, int(m.group(3))) if mes else ""
        if f:
            res.append(f)
            return " "
        return m.group(0)

    def mda(m):
        mes = MES_NUM.get(m.group(1))
        f = _fecha(int(m.group(2)), mes, int(m.group(3))) if mes else ""
        if f:
            res.append(f)
            return " "
        return m.group(0)

    for rx, fn in ((_RE_FECHA_NUM, num), (_RE_FECHA_DMA, dma), (_RE_FECHA_MDA, mda)):
        txt = rx.sub(fn, txt)
    return res, txt


def _fechas_cjk(txt: str) -> Tuple[List[str], str]:
    """«2026年3月15日» y «2026년 3월 15일» (se miran antes de quitar tildes: el hangul se descompone al normalizarlo)."""
    res: List[str] = []

    def cjk(m):
        f = _fecha(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if f:
            res.append(f)
            return " "
        return m.group(0)

    return res, _RE_FECHA_CJK.sub(cjk, txt)


_UNIDADES = "nm|mm|cm|km|ms|hz|khz|mhz|ghz|mw|kw|w|mv|kv|v|ma|kg|mg|ml|mpa|kpa|bar|psi|db|dba|kj|j"
_RE_NUM_UNIDAD = re.compile(rf"(?<![a-z0-9.,])(\d{{1,3}}(?:[ \u00a0]\d{{3}})+(?:[.,]\d+)?|\d+(?:[.,]\d+)*)\s*({_UNIDADES})(?![a-z0-9])")


def _unir_unidades(txt: str) -> str:
    """Una medida es el mismo código escrita «1470nm», «1470 nm» o «1470\xa0\xa0nm» (los espacios duros que deja una traducción), y «1,5 W» = «1.5W»: sin esto, un
    informe técnico y su traducción casi no comparten códigos aunque tengan las mismas medidas."""
    return _RE_NUM_UNIDAD.sub(lambda m: re.sub(r"[.,\s]", "", m.group(1)) + m.group(2), txt)


def _es_año(tk: str) -> bool:
    return bool(re.fullmatch(r"(19|20)\d\d", tk))


def extraer_anclas(paginas: List[str], maximo: int = MAX_ANCLAS) -> List[str]:
    """Fechas, números y códigos del texto (referencias, lotes, certificados, correos, direcciones web): lo que una traducción conserva tal cual.
    Se compara sin tildes ni mayúsculas; una fecha vale igual escrita de cualquier modo; «1.234,56» = «1,234.56»; los años sueltos no cuentan (aparecen en todo);
    y las confusiones típicas del OCR (o/0, l/1, i/1) no cuentan como diferencia."""
    res = set()
    for pag in paginas or []:
        f_cjk, crudo = _fechas_cjk(str(pag or "").lower())
        fechas, txt = _fechas(_sin_tildes(crudo))
        txt = _unir_unidades(txt)
        res.update(f_cjk)
        res.update(fechas)
        for m in _RE_ANCLA.findall(txt):
            tk = m.strip("-_/.:,")
            if len(tk) < 4:
                continue
            if "@" in tk or tk.startswith("www."):
                res.add(tk)
                continue
            if not any(c.isdigit() for c in tk):
                continue
            if re.fullmatch(r"[0-9][0-9.,]*", tk):
                tk = re.sub(r"[.,]", "", tk)
                if len(tk) >= 4 and not _es_año(tk):
                    res.add(tk)
                continue
            res.add(tk.translate(_OCR_CONFUSOS))
            for parte in re.split(r"[-_/.:,]", tk):                  # códigos compuestos: sus partes largas también
                if len(parte) >= 4 and any(c.isdigit() for c in parte) and not _es_año(parte):
                    res.add(parte.translate(_OCR_CONFUSOS))
    return sorted(res)[:maximo]


def frecuencias_de_anclas(analisis: List["Analisis"]) -> Dict[str, int]:
    """En cuántos documentos del trámite aparece cada código o fecha. Lo que está en muchos documentos (el membrete del fabricante, números de normas, datos de
    la empresa) no identifica a ninguno: pesa menos al decidir qué es traducción de qué."""
    cuenta: Dict[str, int] = {}
    for x in analisis:
        for k in set(x.anclas):
            cuenta[k] = cuenta.get(k, 0) + 1
    return cuenta


def _peso_ancla(veces: int) -> float:
    """1 si lo tienen solo el original y su posible traducción; menos mientras más documentos lo comparten."""
    return 1.0 if veces <= 2 else 1.0 / (veces - 1)


def _parecido_paginas(po: int, pt: int) -> float:
    dp = abs(po - pt)
    mx = max(po, pt, 1)
    return max(0.0, 1.0 - 0.2 * dp) if mx <= 10 else max(0.0, 1.0 - 2.5 * dp / mx)


class Parecido(NamedTuple):
    puntaje: float      # 0–1
    iguales: int        # códigos y fechas iguales
    paginas: float      # parecido en páginas, 0–1
    evidencia: float    # los iguales, contados con su peso (los que están en muchos documentos valen menos)


def similitud(o: Analisis, t: Analisis, frecuencias: Optional[Dict[str, int]] = None) -> Parecido:
    """Qué tanto se parece una traducción `t` a un posible original `o`: la parte de lo que tiene el documento más corto que está en el otro (la traducción
    puede traer de más la constancia del traductor), con pocos iguales vale menos, y el número de páginas multiplica. Sin texto en alguno de los dos solo hay
    el número de páginas, que no alcanza para reconocer una traducción. `frecuencias`: en cuántos documentos del trámite está cada código (ver arriba)."""
    a, b = set(o.anclas), set(t.anclas)
    comun = a & b
    pag = _parecido_paginas(o.n_paginas, t.n_paginas)
    if not (a and b):
        return Parecido(0.45 * pag, 0, pag, 0.0)
    fr = frecuencias or {}
    peso = lambda k: _peso_ancla(fr.get(k, 2))
    ev = sum(peso(k) for k in comun)
    menor = min(sum(peso(k) for k in a), sum(peso(k) for k in b))
    cod = min(1.0, ev / menor) * min(1.0, ev / 4.0) if menor else 0.0
    return Parecido(cod * (0.5 + 0.5 * pag), len(comun), pag, ev)


SUGERIR_MIN, SUGERIR_COMUNES, SUGERIR_PAGINAS = 0.4, 6, 0.8      # un documento en español que se parece a uno en otro idioma del mismo ítem, pero no alcanza para darlo por traducción: se sugiere
CODIGOS_PROPIOS_TRADUCCION = 4                # códigos propios (de pocos documentos) que puede traer una traducción que el original no tiene
COBERTURA_MIN = 0.45          # dos documentos del MISMO ítem que comparten esta parte de sus códigos (y al menos COBERTURA_COMUNES) se parecen aunque todo sea común
COBERTURA_COMUNES = 6
_RE_NORMA = re.compile(r"[a-z]?\d{3,6}(?:-\d+){0,3}(?:[:.]\d{2,4})?(?:/a\d*(?::\d{3,4})?)?|a\d:\d{3,4}|\d:\d{3,4}")


def _es_norma(tk: str) -> bool:
    """«10993-1:2018», «f1980:2016», «a1:2012», «60601»: la cita de una norma (o un número corto). Está en todo documento que la menciona, así que no dice de qué
    documento se trata (y el OCR y la traducción la escriben distinto: «10993-1:2018», «10993-1: 2018»). Un lote, un certificado, una referencia o un correo no lo son."""
    return bool(_RE_NORMA.fullmatch(tk))


def _parecen_por_cobertura(o: Analisis, t: Analisis, frecuencias: Dict[str, int]) -> Tuple[bool, int, float]:
    """(vale, códigos iguales, parte de los códigos del documento con menos que está en el otro), SIN restarle valor a los que están en muchos documentos: un listado
    de normas o un certificado de análisis solo trae números que están en todo el trámite (las normas, el producto) y su traducción comparte casi todos.
    No vale si cada uno tiene tres o más códigos PROPIOS (de pocos documentos, que no son normas) que el otro no tiene: una traducción conserva los suyos."""
    a, b = set(o.anclas), set(t.anclas)
    if not (a and b):
        return False, 0, 0.0
    comun = len(a & b)
    cob = comun / min(len(a), len(b))
    if comun < COBERTURA_COMUNES or cob < COBERTURA_MIN:
        return False, comun, cob
    propios = lambda x: sum(1 for k in x if frecuencias.get(k, 2) <= 2 and not _es_norma(k))
    # una traducción conserva los códigos del original y a lo sumo agrega los suyos (la constancia del traductor: resolución, fecha, registro): con cuatro o más códigos
    # propios que el original no tiene, es otro documento que solo cita lo mismo (los códigos del producto)
    if propios(b - a) >= CODIGOS_PROPIOS_TRADUCCION:
        return False, comun, cob
    if propios(a - b) >= 3 and propios(b - a) >= 3:
        return False, comun, cob
    return True, comun, cob


def _item_de(plan: "nt.Plan", a: Asignacion) -> Optional["nt.ItemAnexo"]:
    clave = "ERL" if a.clave == SIGLA_EXENCION else a.clave
    for it in plan.anexos:
        if it.clave == clave and it.n is not None:
            return it
    return None


def claves_validas(plan: "nt.Plan") -> set:
    return {it.clave for it in plan.anexos if it.n is not None} | {SIGLA_EXENCION, SIGLA_CESION} | ({SIGLA_MANUALES} if any(it.clave == SIGLA_MANUALES for it in plan.anexos) else set())


def emparejar(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis]) -> List[str]:
    """Pone a cada traducción el original que traduce, mirando el contenido (nunca el nombre del archivo):
      · un documento que la persona subió como traducción se empareja con el original que más se le parece (códigos y fechas iguales, páginas; dentro del mismo
        ítem también cuenta que comparta la mayor parte de sus códigos aunque estén en muchos documentos, como en un listado de normas);
      · un documento en español que se parece mucho a uno en otro idioma del mismo ítem (y no lo dijo la persona) se reconoce como su traducción;
      · una traducción toma el ítem de su original (aunque su nombre no diga nada);
      · el par que más se parece se queda con su original (ese original ya no cuenta para las demás traducciones, y eso aclara las dudas que quedaban);
      · si aun así dos originales se le parecen casi igual, no se escoge: se avisa.
    Devuelve avisos. Lo que la persona fijó a mano (`rol_manual`, `par_manual`) no se toca."""
    avisos: List[str] = []
    for a in asigs:
        if not a.rol_manual:
            a.rol = "original"
        if not a.par_manual:
            a.par, a.par_razon = "", ""
    act = [a for a in asigs if a.incluir and a.id in an and a.clave not in SUELTOS and not an[a.id].es_excel]
    por_id = {a.id: a for a in act}

    def codigo(x: Asignacion) -> str:
        return idioma_de(an[x.id], x)[0]

    def extranjero(x: Asignacion) -> bool:                           # incluye «sin determinar»: puede tener su traducción
        return x.rol == "original" and not es_bilingue(an[x.id], x) and codigo(x) != "es"

    def en_espanol(x: Asignacion) -> bool:
        return codigo(x) == "es" and not es_bilingue(an[x.id], x)

    def numero_item(x: Asignacion) -> Optional[int]:
        it = _item_de(plan, x)
        return it.n if it else None

    def mismo_item(t: Asignacion, o: Asignacion) -> bool:           # un documento sin ítem puede ser de cualquiera
        nt_, no_ = numero_item(t), numero_item(o)
        return nt_ is None or no_ is None or nt_ == no_

    frecuencias = frecuencias_de_anclas([an[x.id] for x in act])

    def contradice(t: Asignacion, o: Asignacion) -> bool:
        """Los dos tienen texto de sobra y no comparten ningún código propio (a lo sumo el membrete u otros datos que están en muchos documentos)."""
        if len(an[o.id].anclas) < 6 or len(an[t.id].anclas) < 6:
            return False
        if _parecen_por_cobertura(an[o.id], an[t.id], frecuencias)[0]:      # un listado de normas solo trae códigos que están en todo el trámite
            return False
        return not any(frecuencias.get(k, 2) <= 3 for k in set(an[o.id].anclas) & set(an[t.id].anclas))

    def nombre(x: Asignacion) -> str:
        return an[x.id].nombre

    ocupados = {t.par for t in act if t.rol == "traduccion" and t.par_manual and t.par}      # originales que la persona ya emparejó
    originales = [o for o in act if extranjero(o)]
    declaradas = [t for t in act if t.rol_manual and t.rol == "traduccion" and not t.par_manual]
    posibles = [t for t in act if not t.rol_manual and t.rol == "original" and en_espanol(t)]

    # --- 1) los pares que mejor se parecen por contenido
    cand_de: Dict[str, List[Tuple[float, int, float, float, Asignacion, bool]]] = {}
    for t in declaradas + posibles:
        auto = t in posibles
        cands = []
        for o in originales:
            if o is t or o.id in ocupados:
                continue
            sc, comun, pag, ev = similitud(an[o.id], an[t.id], frecuencias)
            rescatado = False
            if (sc < DECLARADA_MIN or ev < DECLARADA_EVIDENCIA) and pag >= 0.8 and numero_item(t) is not None and numero_item(t) == numero_item(o):
                vale, n_comun, cob = _parecen_por_cobertura(an[o.id], an[t.id], frecuencias)       # solo cuando el parecido normal no alcanza
                if vale:
                    sc, ev = max(sc, (0.2 + 0.5 * cob) * (0.2 + 0.8 * pag)), max(ev, 0.5 * n_comun)
                    rescatado = True
            if auto:
                if sc < AUTO_MIN or ev < (AUTO_EVIDENCIA if t.clave else AUTO_EVIDENCIA + 1) or pag < AUTO_PAGINAS:
                    continue
                # solo dentro del mismo ítem; entre ítems distintos únicamente con un parecido muy claro y si el ítem de la traducción era una suposición
                if not mismo_item(t, o) and not (sc >= 0.7 and comun >= 5 and pag >= 0.8 and t.origen not in ("numero", "manual")):
                    continue
            else:
                if sc < DECLARADA_MIN:
                    continue
                if ev < DECLARADA_EVIDENCIA and not (max(an[o.id].n_paginas, an[t.id].n_paginas) >= 6 and pag >= 0.9):
                    continue                                        # sin un código propio en común, solo las páginas: únicamente vale en documentos largos
                if not mismo_item(t, o) and t.origen in ("numero", "manual"):
                    continue
            cands.append((sc, comun, pag, ev, o, rescatado))
        # lo rescatado por cobertura vale menos que lo que pasa por el parecido normal: sin esto, el informe de al lado (otro del mismo ítem y del mismo producto, que
        # comparte los mismos códigos) quedaba con un puntaje más alto que el original de verdad y las traducciones se cruzaban
        if any(not c[5] for c in cands):
            cands = [c for c in cands if not c[5]]
        # un documento sin texto (un escaneado sin leer) solo tiene sus páginas: no compite con uno que comparte códigos propios de sobra
        if any(c[1] >= 5 and c[3] >= AUTO_EVIDENCIA for c in cands):
            cands = [c for c in cands if c[1]]
        if cands:
            cands.sort(key=lambda c: (-c[0], nombre(c[4])))
            cand_de[t.id] = cands
    pendientes = [t for t in declaradas + posibles if t.id in cand_de]

    def empatados(t: Asignacion) -> list:
        """Los originales que se le parecen casi igual que el que más (descontando los que ya son de otra traducción)."""
        cands = cand_de[t.id]
        return [c for c in cands if cands[0][0] - c[0] < MARGEN and c[4].id not in ocupados]

    while True:                                                      # el par más claro se queda con su original: eso puede aclarar los demás
        elegibles = []
        for t in pendientes:
            if not t.par:
                e = empatados(t)
                if len(e) == 1:
                    elegibles.append((e[0][0], nombre(t), t, e[0]))
        if not elegibles:
            break
        _sc, _n, t, (sc, comun, pag, _ev, o, _resc) = min(elegibles, key=lambda e: (e[3][5], -e[0], e[1]))      # primero los pares del parecido normal, después los rescatados
        if comun:
            razon = f"tienen {comun} códigos o fechas iguales" + (f" y {an[t.id].n_paginas} páginas cada uno" if an[t.id].n_paginas == an[o.id].n_paginas
                                                                  else f" ({an[o.id].n_paginas} y {an[t.id].n_paginas} páginas)")
        else:
            razon = f"tienen casi las mismas páginas ({an[o.id].n_paginas} y {an[t.id].n_paginas})"
        t.rol, t.par, t.par_razon = "traduccion", o.id, razon
        ocupados.add(o.id)
    for t in pendientes:
        e = empatados(t) if not t.par else []
        if len(e) > 1:
            avisos.append(f"«{nombre(t)}» se parece casi igual a «{nombre(e[0][4])}» y a «{nombre(e[1][4])}»: dime de cuál es la traducción en «✏️ Corregir un documento».")
    # lo que se parece bastante, pero no alcanza para dar por hecho que es una traducción si la persona no lo dijo: se sugiere (nunca se empareja solo)
    for t in posibles:
        if t.par or t.rol != "original" or numero_item(t) is None:
            continue
        cercanos = []
        for o in originales:
            if o is t or o.id in ocupados or numero_item(o) != numero_item(t):
                continue
            sc, comun, pag, _ev = similitud(an[o.id], an[t.id], frecuencias)
            if sc >= SUGERIR_MIN and comun >= SUGERIR_COMUNES and pag >= SUGERIR_PAGINAS:
                cercanos.append((sc, comun, o))
        cercanos.sort(key=lambda c: (-c[0], nombre(c[2])))
        if cercanos and (len(cercanos) == 1 or cercanos[0][0] - cercanos[1][0] >= MARGEN):
            _sc, comun, o = cercanos[0]
            avisos.append(f"«{nombre(t)}» podría ser la traducción de «{nombre(o)}» (comparten {comun} códigos o fechas y casi las mismas páginas), pero no estoy seguro: "
                          "si lo es, márcalo como traducción en «✏️ Corregir un documento».")

    # --- 2) lo que la persona subió como traducción y no se pudo emparejar por el parecido: el único candidato de su ítem y, si no, el único de todo el trámite
    libres = [o for o in originales if o.id not in ocupados and necesita_traduccion(an[o.id], o) is not False]
    for t in [t for t in declaradas if not t.par]:
        lt = [o for o in libres if o.id not in ocupados and mismo_item(t, o) and numero_item(t) is not None and numero_item(o) is not None and not contradice(t, o)]
        if len(lt) == 1 and len([x for x in declaradas if not x.par and numero_item(x) == numero_item(t)]) == 1:
            t.par, t.par_razon = lt[0].id, "es el único documento de ese ítem que falta traducir"
            ocupados.add(lt[0].id)
    sin_par = [t for t in declaradas if not t.par]
    libres = [o for o in libres if o.id not in ocupados]
    if len(sin_par) == 1 and len(libres) == 1 and not contradice(sin_par[0], libres[0]) and (mismo_item(sin_par[0], libres[0]) or sin_par[0].origen not in ("numero", "manual")):
        sin_par[0].par, sin_par[0].par_razon = libres[0].id, "es el único documento que falta traducir"
        ocupados.add(libres[0].id)

    # --- 3) la traducción toma el ítem de su original (su nombre puede no decir nada)
    for t in act:
        if t.rol != "traduccion" or not t.par or t.par not in por_id:
            continue
        o = por_id[t.par]
        if t.clave == o.clave:
            continue
        if t.origen in ("numero", "manual") and t.clave:
            avisos.append(f"«{nombre(t)}» está en otro ítem que su original «{nombre(o)}»: revisa a cuál va.")
            continue
        t.clave, t.subtipo, t.origen, t.confianza = o.clave, o.subtipo, "par", "alta"
        t.razon = f"es la traducción de «{nombre(o)}»: va en su mismo ítem"
    return avisos


# --------------------------------------------------------------------------------------------- orden dentro de cada ítem
_ORDEN_EXENCION = ("carta_contador", "cedula", "tarjeta_profesional")


def _partes_letra(letra: str) -> tuple:
    """«1» < «2» < «10» < «A» < «B»: los números se ordenan como números («16.2» antes de «16.10»), no letra por letra."""
    return tuple((0, int(x), "") if x.isdigit() else (1, 0, x.upper()) for x in re.findall(r"\d+|[A-Za-z]+", str(letra or "")))


def _clave_orden(a: Asignacion, an: Analisis):
    """Orden de los documentos dentro de un ítem: la exención primero; después el orden que puso la persona; después, como se numeran en Tree: el documento que lleva
    solo el número del ítem («9.») va antes que los que llevan letra o subnúmero («9.1», «9.A», «9.B»); los que no traen número, al final."""
    sub = _ORDEN_EXENCION.index(a.subtipo) if a.subtipo in _ORDEN_EXENCION else 9
    if a.letra:
        grupo, letra = 1, _partes_letra(a.letra)
    elif getattr(getattr(an, "nombre_parseado", None), "numeral", None) is not None:
        grupo, letra = 0, ()
    else:
        grupo, letra = 2, ()
    return (0 if a.clave == SIGLA_EXENCION else 1, a.orden if a.orden > 0 else 10 ** 6, sub, grupo, letra, _norm(an.nombre))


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
    if cod == "es":
        return ""                                                   # un original en español no lleva sufijo (el «ES» es de las traducciones)
    if not cod:
        return nom.sufijo or ""
    if nom.sufijo and ni.codigo_de_sufijo(nom.sufijo) == cod:
        return nom.sufijo                                           # se respeta como lo escribió la persona («JA», «CN»…)
    return cod.upper()


def nombre_dossier(plan: "nt.Plan", an: Analisis, a: Asignacion, letra: str, descripcion: str = "") -> str:
    """«4. CVL FDA APOSTILLADO EN.pdf» · «9.A EVALUACIÓN DE DESEMPEÑO ES.pdf». `descripcion`: la de su original, para la traducción (el nombre del archivo de una
    traducción puede no decir nada: depende de la plataforma con que se tradujo)."""
    if a.clave in SUELTOS:
        num = "0"
    else:
        it = _item_de(plan, a)
        num = str(it.n) if it else "0"
    pref = f"{num}.{letra}" if letra else f"{num}."
    suf = sufijo_idioma(an, a)
    nombre = f"{pref} {descripcion or descripcion_doc(an, a)}" + (f" {suf}" if suf else "")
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
        por_id = {a.id: a for a in por_item[n]}
        for a in por_item[n]:
            o = por_id.get(a.par) if a.rol == "traduccion" else None
            res[a.id] = _unico(nombre_dossier(plan, an[a.id], a, letras.get(a.id, a.letra), descripcion_doc(an[o.id], o) if o else ""), usados)
    for a in asigs:                                                  # la cesión de tarifa y la declaración de manuales van sueltas, con su 0.
        if a.incluir and a.clave in SUELTOS and a.id in an:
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
                paginas_ex = sum(an[d.id].n_paginas for d in ex)
                # un solo PDF suele traer la carta, la cédula y la tarjeta escaneadas juntas: leyéndolo no se sabe, se avisa y el auditor mira las páginas
                junto = (f"; ojo: {'ese archivo tiene' if len(ex) == 1 else 'esos archivos tienen'} {paginas_ex} páginas, así que quizá la cédula y la tarjeta vengan dentro: si es así, "
                         "arma de todos modos como borrador y el auditor lo confirma") if ex and paginas_ex >= 4 else ""
                est.faltan.append({"n": it.n, "titulo": "Exención de tarifa por microempresa",
                                   "motivo": f"se necesitan 3 documentos (carta del contador, cédula y tarjeta profesional); hay {len(ex)}" +
                                             (f"; falta: {', '.join(faltan_tipos[:3 - len(ex)] if len(faltan_tipos) >= 3 - len(ex) else faltan_tipos)}" if len(ex) < 3 else "") + junto})
                extra = "Falta la exención de tarifa. "
        if not originales:
            ayuda = " ".join(x for x in (it.condicion, it.nota) if x)
            if any(d.rol == "traduccion" for d in docs):
                aclara = " (hay una traducción sin su original)"
            elif docs and all(d.clave == SIGLA_EXENCION for d in docs):    # en el ítem 6 solo están los documentos de la exención
                aclara = " (solo están los de la exención de tarifa: falta la cámara de comercio)"
            else:
                aclara = ""
            est.faltan.append({"n": it.n, "titulo": it.titulo, "motivo": "no hay ningún documento" + aclara, "ayuda": ayuda})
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

    # la declaración de manuales (suelta: la pide el portal en los registros nuevos de riesgo I y IIa; en equipos biomédicos es el ítem 15 y ya se revisó arriba)
    it_man = next((it for it in plan.anexos if it.clave == SIGLA_MANUALES), None)
    if it_man is not None:
        man = [d for d in activos if d.clave == SIGLA_MANUALES]
        fila = {"N": 0, "Ítem": it_man.titulo, "Documentos": len(man), "Estado": "", "Detalle": ""}
        if it_man.estado == nt.NA or (it_man.estado == nt.COND and it_man.aplica is False):
            fila["Estado"] = "⚠️ No aplica" if man else "➖ No aplica"
            fila["Detalle"] = it_man.condicion + (" Hay una declaración incluida: se entrega igual." if man else "")
        elif it_man.estado == nt.COND and it_man.aplica is None:
            est.por_definir.append({"n": None, "titulo": it_man.titulo, "condicion": it_man.condicion})
            fila["Estado"], fila["Detalle"] = "❓ Por definir", it_man.condicion
        elif not man:
            est.faltan.append({"n": None, "titulo": it_man.titulo, "motivo": "no hay ningún documento: la prepara Tree con el membrete del cliente y la firma el representante legal", "ayuda": it_man.nota})
            fila["Estado"], fila["Detalle"] = "❌ Falta", "No hay ningún documento. " + it_man.nota
        else:
            problemas = []
            for d in man:
                v = veredicto_de(d, veredictos)
                if v == NO_SIRVE:
                    est.no_sirven.append({"id": d.id, "n": None, "nombre": an[d.id].nombre})
                    problemas.append(f"«{_nombre_corto(an[d.id])}» NO SIRVE")
                elif exigir_revision and v != SIRVE:
                    est.por_revisar.append({"id": d.id, "n": None, "nombre": an[d.id].nombre, "veredicto": v or "sin revisar"})
                    problemas.append(f"«{_nombre_corto(an[d.id])}» sin revisar" if not v else f"«{_nombre_corto(an[d.id])}» por revisar")
            if len(man) > 1:
                problemas.append(f"hay {len(man)} declaraciones: a SOMETER solo debe ir la firmada")
            fila["Estado"], fila["Detalle"] = ("🟡 Pendiente", "; ".join(problemas)) if problemas else ("✅ Listo", "Va suelta a SOMETER, sin folio. Confirma que lleva la firma del representante legal (paso ②).")
        est.filas.append(fila)

    est.n_traducciones = sum(1 for a in activos if a.rol == "traduccion")
    est.n_originales = len(activos) - est.n_traducciones
    est.filas.sort(key=lambda f: f["N"])
    # --- el mensaje
    if est.faltan:
        est.codigo, est.titulo = "faltan", "Faltan documentos"
        est.mensaje = "Faltan: " + "; ".join(f"{(str(f['n']) + '. ') if f['n'] is not None else ''}{f['titulo']} ({f['motivo']})" for f in est.faltan)
    elif est.por_definir:
        est.codigo, est.titulo = "definir", "Falta definir qué aplica"
        est.mensaje = "Define si aplican: " + "; ".join(f"{(str(f['n']) + '. ') if f['n'] is not None else ''}{f['titulo']}" for f in est.por_definir)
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
        o = next((y for y in asigs if y.id == a.par and y.id in an), None) if a.rol == "traduccion" and a.par else None
        filas.append({
            "Archivo": x.nombre, "Ítem": (f"{it.n}. {it.titulo[:48]}" if it else ("0. Cesión de tarifa" if a.clave == SIGLA_CESION else "0. Declaración de manuales (suelta)" if a.clave == SIGLA_MANUALES else "— sin asignar —")),
            "Tipo": "Traducción" if a.rol == "traduccion" else "Original", "Idioma": etiqueta_idioma(x, a),
            "Se traduce": "—" if a.rol == "traduccion" else ("Sí" if nt_ else "No" if nt_ is False else "?"),
            "Revisión": veredicto_de(a, veredictos or {}) or "sin revisar", "Páginas": x.n_paginas, "Cómo quedará en el DOSSIER": nombres.get(a.id, ""),
            "Cómo lo reconocí": (f"traducción de «{an[o.id].nombre}»: {a.par_razon or 'elegido por ti'}" if o else f"{a.origen or '—'} ({a.confianza or '—'})")})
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


def entradas_someter(someter: Resultado, asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_xlsx: Optional[Tuple[str, bytes]] = None,
                     avisos: Optional[List[str]] = None) -> Iterator[Tuple[str, bytes]]:
    """Los archivos de la carpeta SOMETER, uno a uno: (nombre dentro de SOMETER, contenido). Un PDF por ítem, la cesión de tarifa tal cual y el Excel del formulario.
    Los usan el ZIP (en línea) y la carpeta del trámite (en el PC): así los nombres no pueden diferir entre uno y otro."""
    avisos = avisos if avisos is not None else []
    for nombre, datos in someter.cortes.items():
        yield nombre, datos
    for a in asigs:                                                      # la cesión de tarifa va a SOMETER tal cual
        if a.incluir and a.clave == SIGLA_CESION and a.id in archivos and a.id in an:
            try:
                cesion = _a_pdf(an[a.id], archivos[a.id])
            except Exception as e:                                       # noqa: BLE001
                avisos.append(f"No pude pasar la cesión de tarifa a PDF ({type(e).__name__}).")
                continue
            yield "0. CESION DE TARIFA.pdf", cesion
    usados_man = 0
    for a in asigs:                                                      # la declaración de manuales también va tal cual (suelta, sin folio); si hay más de una, cada una con su nombre
        if a.incluir and a.clave == SIGLA_MANUALES and a.id in archivos and a.id in an:
            try:
                carta = _a_pdf(an[a.id], archivos[a.id])
            except Exception as e:                                       # noqa: BLE001
                avisos.append(f"No pude pasar la declaración de manuales a PDF ({type(e).__name__}).")
                continue
            usados_man += 1
            yield (NOMBRE_SOMETER_MANUALES + (f" ({usados_man})" if usados_man > 1 else "") + ".pdf"), carta
    if usados_man > 1:
        avisos.append("Hay más de una declaración de manuales: a SOMETER solo debe ir la firmada. Quita la que no vaya.")
    if formulario_xlsx:
        yield "3. FORMULARIO UNICO.xlsx", formulario_xlsx[1]


def entradas_dossier(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_xlsx: Optional[Tuple[str, bytes]] = None,
                     formulario_pdf: Optional[Tuple[str, bytes]] = None, producto: str = "", rotulo: str = "", someter: Optional[Resultado] = None, version: int = 1,
                     plan_con_version: bool = False, con_documentos: bool = True, avisos: Optional[List[str]] = None) -> Iterator[Tuple[str, bytes]]:
    """Los archivos de la carpeta DOSSIER, uno a uno: (ruta dentro de DOSSIER, contenido); las carpetas vacías terminan en «/».
    Con `someter` (etapa 2) lleva además el dossier foliado, el plan de folios y la subcarpeta SOMETER llena.
    `con_documentos=False` omite los documentos y las copias del formulario (en el PC ya están en la carpeta del trámite y solo se escribe lo que genera el armado)."""
    avisos = avisos if avisos is not None else []
    nombres = someter.nombres if (someter and someter.nombres) else nombres_dossier(plan, asigs, an)
    for c in CARPETAS_VACIAS:
        yield f"{c}/", b""
    if con_documentos:
        for id_, nombre in nombres.items():
            if id_ in archivos:
                yield nombre, archivos[id_]
            else:
                avisos.append(f"No tengo el archivo de «{nombre}»: no quedó en el ZIP.")
        if formulario_xlsx:
            yield nombre_formulario(producto, "xlsx"), formulario_xlsx[1]
        if formulario_pdf:
            yield nombre_formulario(producto, "pdf"), formulario_pdf[1]
    if someter is not None:
        rot = limpiar_nombre(rotulo or producto or "trámite", 60)
        if someter.pdf:
            yield f"DOSSIER {rot} FOLIADO v{int(version)}.pdf", someter.pdf
        if someter.xlsx_plan:
            yield (f"Plan de folios {rot} v{int(version)}.xlsx" if plan_con_version else f"Plan de folios {rot}.xlsx"), someter.xlsx_plan
        for nombre, datos in entradas_someter(someter, asigs, an, archivos, formulario_xlsx, avisos):
            yield f"SOMETER/{nombre}", datos


def zip_dossier(plan: "nt.Plan", asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_xlsx: Optional[Tuple[str, bytes]] = None,
                formulario_pdf: Optional[Tuple[str, bytes]] = None, producto: str = "", rotulo: str = "", someter: Optional[Resultado] = None) -> Tuple[bytes, List[str]]:
    """ZIP con la carpeta DOSSIER: los documentos con su nombre de Tree y las subcarpetas SOMETER, BORRADORES y VARIOS.
    Con `someter` (etapa 2) lleva además el dossier foliado, el plan de folios y la carpeta SOMETER llena."""
    avisos: List[str] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nombre, datos in entradas_dossier(plan, asigs, an, archivos, formulario_xlsx, formulario_pdf, producto, rotulo, someter, avisos=avisos):
            zf.writestr(f"{RAIZ}/{nombre}", datos)
    return buf.getvalue(), avisos


def zip_someter(someter: Resultado, asigs: List[Asignacion], an: Dict[str, Analisis], archivos: Dict[str, bytes], formulario_xlsx: Optional[Tuple[str, bytes]] = None) -> bytes:
    """Solo la carpeta SOMETER (los PDF por ítem + la cesión + el Excel del formulario), lista para subir a la Oficina Virtual."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nombre, datos in entradas_someter(someter, asigs, an, archivos, formulario_xlsx):
            zf.writestr(nombre, datos)
    return buf.getvalue()

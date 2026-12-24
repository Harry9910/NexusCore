# -*- coding: utf-8 -*-
"""
nexus_agentes.py — El equipo de agentes de NexusCore (sin Streamlit): quién es cada uno, si está encendido y cómo le ha ido.

Organigrama (cada uno recibe lo que le pasa el de arriba):
    Tú (gerente general)
     └─ 🗂️ Mesa de trámite ......... «gerente de asuntos regulatorios»: qué hojas del FM007 y qué anexos aplican a cada trámite
         └─ ⚖️ Agente de riesgo .... según el riesgo, qué numerales corren (y cuáles no)
             └─ 📄 Agentes de documento ... uno por tipo de documento (hoy: CVL, Cámara de Comercio y CCAA); cada uno con sus parámetros
    Estándar Semántico:  🧪 siete revisores independientes del archivo de códigos (formato, coherencia, vocabulario, fuentes, GMDN, completitud, auditor)

Los interruptores se guardan en una hoja de Google («Agentes», solo se agregan filas: queda quién cambió qué y cuándo) y las corridas y
valoraciones («acertó», «falsa alarma», «se le pasó algo») en otra («AgentesLog»). Si la hoja no responde, todo sigue funcionando con
los valores por defecto y los cambios valen solo para esa sesión (se avisa).
"""
from __future__ import annotations

VERSION = "1.0"

import datetime
import time
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional, Tuple

G_GERENCIA, G_RIESGO, G_DOCUMENTO, G_DOSSIER, G_CALIDAD = "gerencia", "riesgo", "documento", "dossier", "calidad"
NOMBRE_GRUPO = {G_GERENCIA: "Gerencia", G_RIESGO: "Riesgo", G_DOCUMENTO: "Agentes de documento", G_DOSSIER: "Dossier y SOMETER", G_CALIDAD: "Revisores del Estándar Semántico"}
ORDEN_GRUPOS = (G_GERENCIA, G_RIESGO, G_DOCUMENTO, G_DOSSIER, G_CALIDAD)

ACTIVO, PLANEADO = "activo", "planeado"

# valoraciones que se pueden registrar sobre lo que hizo un agente
ACERTO, FALSA_ALARMA, OMISION = "acerto", "falsa_alarma", "omision"
ETIQUETA_RETRO = {ACERTO: "✅ Acertó", FALSA_ALARMA: "❌ Falsa alarma", OMISION: "⚠️ Se le pasó algo"}


@dataclass(frozen=True)
class Agente:
    clave: str
    nombre: str
    grupo: str
    resumen: str
    reglas: Tuple[str, ...] = ()
    recibe_de: Tuple[str, ...] = ()
    si_se_apaga: str = ""
    estado: str = ACTIVO          # activo (ya construido) | planeado (todavía no existe)
    fijo: bool = False            # no se puede apagar
    usa_ia: bool = False
    numerales: str = ""           # dónde aparece en el formulario («DM 4 · EB 4»)
    criterios_tree: str = ""      # criterio de Tree ya definido (para los que aún no se construyen)

    @property
    def construido(self) -> bool:
        return self.estado == ACTIVO


# =============================================================================================
#  El registro de agentes
# =============================================================================================
# Copia de respaldo de los revisores de nexus_calidad (solo se usa si ese módulo no se puede importar; el test la compara con el real)
_REVISORES_RESPALDO = (
    ("formato", "🔤 Formato", "UDI-DI y GMDN: caracteres, longitud, dígito de control GS1 y coherencia con la agencia emisora."),
    ("coherencia", "🧩 Coherencia", "Códigos repetidos dentro de un registro, referencias escritas distinto, alternos repetidos."),
    ("vocabulario", "📚 Vocabulario INVIMA", "Empaque, unidad, agencia y catálogo exactamente como en las listas desplegables de la plantilla."),
    ("fuentes", "🔬 Fuentes", "De dónde salió cada código y qué dijo la verificación cruzada con las bases públicas."),
    ("gmdn", "🧬 GMDN", "Código presente y vigente (si cargas tu lista GMDN) y definición para la unidad mínima de consumo."),
    ("completitud", "📋 Completitud", "Campos obligatorios de la plantilla en cada referencia."),
    ("auditor", "🧾 Auditor del archivo", "Relee el archivo generado y lo compara celda por celda con la tabla validada."),
)
CLAVES_REVISORES = ("formato", "coherencia", "vocabulario", "fuentes", "gmdn", "completitud")   # los que recibe nexus_calidad.revisar_tabla
CLAVE_AUDITOR = "auditor"

# Criterios de Tree que Harry ya definió para documentos que todavía no tienen su agente
CRITERIOS_TREE = {
    "PODER": "Solo hace falta si un tercero radica como apoderado; si Tree radica a nombre del cliente no aplica.",
    "PAGO": "Desde el 30 de noviembre de 2026 primero se somete y luego se paga (No. de consignación = N/A). El código de tarifa debe ser el mismo en la "
            "Oficina Virtual, en INFORMACIÓN BÁSICA (C33) y en la hoja del producto.",
    "ERL": "Basta la cámara de comercio cuando el titular del registro es colombiano; si es extranjero piden más. Con exención de tarifa por microempresa, "
           "antes de la cámara de comercio van la carta del contador, la cédula y la tarjeta profesional.",
    "ESTUDIOS TECNICOS": "El COA (certificado de análisis, numeral 9) se pide siempre.",
    "MET ESTERILIZACION": "Si aplica, carta del fabricante con el método; si no aplica, carta que diga que el producto no lo requiere y que cumplen los protocolos "
                          "de limpieza y desinfección (hay un modelo bilingüe en «5. DOCUMENTOS MODELO»).",
    "ETIQUETAS INSERTOS": "En el numeral 14 van solo las etiquetas; los insertos y manuales van en el numeral 8 (criterio de Tree, para dispositivos médicos y equipos biomédicos).",
}


def _rangos(nums) -> str:
    """{1,2,3,4,17,18} -> «1–4, 17, 18»."""
    xs = sorted(nums)
    partes, i = [], 0
    while i < len(xs):
        j = i
        while j + 1 < len(xs) and xs[j + 1] == xs[j] + 1:
            j += 1
        partes.append(str(xs[i]) if j == i else (f"{xs[i]}, {xs[j]}" if j == i + 1 else f"{xs[i]}–{xs[j]}"))
        i = j + 1
    return ", ".join(partes)


def _slug(sigla: str) -> str:
    return sigla.lower().replace(" ", "_")


def _reglas_riesgo() -> Tuple[str, ...]:
    import nexus_tramite as nt
    dm, eb = nt.NUMERALES["DM"], nt.NUMERALES["EB"]
    return (
        f"Dispositivo médico — riesgo I: numerales {_rangos(dm['I'])}; riesgo IIa: {_rangos(dm['IIA'])}; riesgo IIb y III: {_rangos(dm['IIB'])} (control previo).",
        f"Equipo biomédico — riesgo I: numerales {_rangos(eb['I'])}; riesgo IIa: {_rangos(eb['IIA'])}; riesgo IIb y III: {_rangos(eb['IIB'])} "
        "(permiso con control previo; los 21 a 23 solo para tecnología controlada).",
        "Decreto 3275 de 2009: si el fabricante está en un país de referencia (Canadá, Japón, Australia, UE o EE. UU.) el formato homologa los numerales "
        "9, 11 y 12 (riesgo I y IIa) y el 19 en dispositivos médicos IIb. En Tree el COA (numeral 9) se pide siempre.",
        "Lo que depende del riesgo y no se sabe queda «por confirmar»: no se supone.",
        "Avisa de la sigla del registro: equipo biomédico I/IIa lleva (DM) y el controlado (EBC) es de riesgo IIb/III; resonancia magnética = EBC riesgo IIa.",
    )


def _reglas_mesa() -> Tuple[str, ...]:
    return (
        "Elige la hoja del formulario FM007 según el trámite (los 13 de INFORMACIÓN BÁSICA 1.3) y deja a la vista solo esa y INFORMACIÓN BÁSICA.",
        "Nunca borra hojas: las oculta (así no se rompen listas ni fórmulas) y no toca las que el formato ya trae ocultas (PROGRAMACION y LISTAS DESPLEGABLES PC).",
        "En modificaciones activa los bloques según las letras elegidas; el documento que sirve a varios bloques se pide una sola vez.",
        "Da el código de tarifa (nunca el valor: los montos que trae el formato están desactualizados).",
        "Lo que depende de un dato que no se sabe queda «por confirmar»: nunca se supone.",
        "Los requisitos condicionales se muestran siempre con su condición, aunque no apliquen.",
        "No llena el formulario ni redacta correos si no se lo pides.",
    )


REGLAS_CVL = (
    "1. Lo expide una autoridad sanitaria (no una cámara de comercio, un gremio, el propio fabricante, un notario ni un tercero).",
    "2. Está apostillado. Si trae legalización consular en vez de apostille queda «por revisar»: decides tú.",
    "3. El apostille corresponde a la misma persona que firma el CVL. Si no coincide es lo más grave y va de primero.",
    "4. No lo firma un notario ni un tercero, ni trae intervención notarial.",
    "5. Está vigente a la fecha de revisión; si el documento no declara vigencia, vale 1 año desde la expedición (art. 44, Decreto 4725 de 2005).",
    "La IA solo lee y cita; el veredicto lo dan estas reglas. Si el PDF tiene texto, cada cita se busca literalmente en él.",
    "Lo que no se puede leer queda en «REVISAR»: nunca se supone. El idioma no cuenta (las traducciones se hacen al final).",
    "Opcional: comprueba que el CVL nombre el fabricante, el producto y las referencias del trámite (lo pide el formato).",
)

REGLAS_ERL = (
    "1. Es un certificado de existencia y representación legal (si es solo de matrícula mercantil queda «por revisar»).",
    "2. Lo expide la Cámara de Comercio de Colombia o, si la empresa es extranjera, la autoridad competente de su país. Nunca la propia empresa.",
    "3. Trae fecha de expedición, «sí o sí»: sin ella no sirve. Si la IA no la encuentra, el programa la busca también en el texto del PDF.",
    "4. Es reciente: las de Colombia valen hasta 60 días desde la expedición (es un parámetro: el código de verificación dura ese tiempo y el INVIMA la valida "
    "en el RUES); las de otro país valen 1 año si no declaran otra vigencia (art. 44, Decreto 4725 de 2005).",
    "5. Trae código de verificación (cámaras de Colombia).",
    "6. Si es de otro país, está apostillado.",
    "7. La empresa figura como activa (cancelada o disuelta no sirve; en liquidación queda «por revisar»).",
    "Opcional: la razón social y el NIT son los del trámite (el NIT se compara sin el dígito de verificación).",
    "Con titular colombiano basta la cámara de comercio; con titular extranjero piden además la prueba de existencia del titular y del fabricante, emitida en su país.",
    "La IA solo lee y cita; el veredicto lo dan estas reglas. Si el PDF tiene texto, cada cita se busca literalmente en él.",
    "Lo que no se puede leer queda en «REVISAR»: nunca se supone. El idioma no cuenta (las traducciones se hacen al final).",
)

REGLAS_CCAA = (
    "1. Es un CCAA (o un certificado de BPM / de condiciones técnico-sanitarias, que el anexo 7 también acepta).",
    "2. Lo expide el INVIMA. Si lo emite la propia empresa no sirve.",
    "3. Está vigente a la fecha de revisión. Con fecha de vencimiento se compara con ella; con «5 años contados a partir de la ejecutoria» se cuenta desde la "
    "expedición (la ejecutoria nunca es antes, así que es un piso seguro); si no dice nada, los certificados valen 5 años (Decreto 4725 de 2005, arts. 8–15). "
    "Un CCAA que venció por fecha escrita no sirve; si solo venció por conteo queda «por revisar», porque la ejecutoria no está en el PDF.",
    "Opcional: cubre la línea del trámite (dispositivos médicos, equipos biomédicos de tecnología no controlada o controlada). Si no la cubre queda «por revisar»: "
    "sirve solo si se aporta el radicado de la notificación de línea nueva al INVIMA.",
    "Opcional: las condiciones de almacenamiento (ambiente, refrigerado, congelado) sirven para el producto.",
    "Opcional: es de la empresa del trámite (razón social y NIT).",
    "Del CCAA solo se usa el director técnico en el formulario; la fecha y el radicado del CCAA se dejan en blanco.",
    "La IA solo lee y cita; el veredicto lo dan estas reglas. Si el PDF tiene texto, cada cita se busca literalmente en él.",
    "Lo que no se puede leer queda en «REVISAR»: nunca se supone. El idioma no cuenta (las traducciones se hacen al final).",
)


# Agentes de documento que viven en su propio módulo: (clave, siglas del formulario que cubre, módulo, nombre, resumen, qué pasa si se apaga).
# Solo figuran como construidos si su módulo se importa y trae sus reglas; si no, siguen como «planeados» y el resto del programa funciona igual.
_DOCUMENTOS = (
    ("aut_fabricante", ("AUT FABRICANTE",), "nexus_aut", "🤝 Autorización del fabricante",
     "Revisa la carta con que el fabricante autoriza al importador: quién la firma, a quién autoriza y para qué, su vigencia y que cubra el producto y las referencias del trámite.",
     "Las autorizaciones del fabricante se revisan a mano: el plan las sigue pidiendo, pero no hay revisión automática."),
    ("descripcion", ("DESCRIPCION DM", "DESCRIPCION EB"), "nexus_desc", "📘 Descripción del dispositivo — catálogo o inserto",
     "Revisa el catálogo (lo ideal) o el inserto o manual (en Tree van aquí, en el numeral 8; el 14 es solo de etiquetas): que sea del fabricante y del producto, "
     "que traiga todas las referencias del trámite y los datos que pide el formato.",
     "El catálogo o el inserto se revisa a mano: el plan lo sigue pidiendo, pero no hay revisión automática."),
    ("estudios_tecnicos", ("ESTUDIOS TECNICOS",), "nexus_anexos", "🧪 Estudios técnicos — COA y verificación/validación",
     "Revisa el certificado de análisis (COA, que se pide siempre) y el resumen de verificación y validación del diseño: parámetros con su especificación, resultados, conclusión, fecha y firma.",
     "El COA y los estudios técnicos se revisan a mano: el plan los sigue pidiendo, pero no hay revisión automática."),
    ("decl_conformidad", ("DECL CONFORMIDAD",), "nexus_anexos", "📜 Declaración de conformidad",
     "Revisa la declaración del fabricante: razón social y domicilio, producto, referencias, normas, fecha y firma. No reemplaza el CVL.",
     "Las declaraciones de conformidad se revisan a mano: el plan las sigue pidiendo, pero no hay revisión automática."),
    ("met_esterilizacion", ("MET ESTERILIZACION",), "nexus_anexos", "🧫 Método de esterilización",
     "Revisa el estudio de esterilización (método, norma y resultados; residuos de EO y ECH si es óxido de etileno) o la carta del fabricante si el producto no se vende estéril.",
     "El método de esterilización se revisa a mano: el plan lo sigue pidiendo, pero no hay revisión automática."),
    ("met_desecho", ("MET DESECHO",), "nexus_anexos", "♻️ Método de desecho",
     "Revisa el documento del fabricante (o la sección del inserto) con el método de desecho o disposición final.",
     "El método de desecho se revisa a mano: el plan lo sigue pidiendo, pero no hay revisión automática."),
    ("vida_util", ("VIDA UTIL",), "nexus_anexos", "⏳ Vida útil",
     "Revisa la carta del fabricante que declara la vida útil y el estudio de estabilidad que la sustenta (o la carta que dice que no aplica), y que coincida con la del producto.",
     "La vida útil se revisa a mano: el plan la sigue pidiendo, pero no hay revisión automática."),
    ("etiquetas", ("ETIQUETAS INSERTOS",), "nexus_etq", "🏷️ Etiquetas",
     "Revisa las etiquetas del fabricante, del importador y del acondicionador: datos completos y que coincidan con el trámite. Con unas pocas del fabricante basta; "
     "una por importador y una por acondicionador. Los insertos y manuales no van aquí: van en el numeral 8.",
     "Las etiquetas se revisan a mano: el plan las sigue pidiendo, pero no hay revisión automática."),
    ("info_cientifica", ("INFO CIENTIFICA",), "nexus_anexos", "🔬 Información científica",
     "Revisa la evaluación biológica (ISO 10993), las pruebas eléctricas y de compatibilidad electromagnética (IEC 60601) o la literatura indexada, según el producto.",
     "La información científica se revisa a mano: el plan la sigue pidiendo, pero no hay revisión automática."),
    ("analisis_riesgos", ("ANALISIS RIESGOS",), "nexus_anexos", "⚠️ Análisis de riesgos del fabricante",
     "Revisa que el análisis de riesgos (ISO 14971) traiga los riesgos de diseño y manufactura con sus causas, severidad, ocurrencia, detectabilidad y mitigación.",
     "El análisis de riesgos se revisa a mano: el plan lo sigue pidiendo, pero no hay revisión automática."),
    ("lista_normas", ("LISTA NORMAS",), "nexus_anexos", "📚 Lista de normas",
     "Revisa que el listado nombre las normas internacionales que cumple el producto.",
     "La lista de normas se revisa a mano: el plan la sigue pidiendo, pero no hay revisión automática."),
    ("hist_comercial", ("HIST COMERCIAL",), "nexus_anexos", "🌎 Historial comercial",
     "Revisa que el fabricante diga en qué países se vende el producto y si ha habido alertas sanitarias, con fecha y firma.",
     "El historial comercial se revisa a mano: el plan lo sigue pidiendo, pero no hay revisión automática."),
)


# Agentes del DOSSIER y del SOMETER (no leen un documento: arman, revisan idiomas y traducciones y auditan la carpeta final). Misma regla que los de documento:
# solo figuran como construidos si su módulo se importa y trae sus reglas. (clave, módulo, nombre, resumen, de quién recibe, qué pasa si se apaga)
_DOSSIER_AGENTES = (
    ("armador", "nexus_someter", "📁 Armador del DOSSIER y SOMETER",
     "Reconoce cada documento, arma la carpeta DOSSIER como la de Tree (en un ZIP), te pide las traducciones cuando solo faltan ellas y arma la carpeta SOMETER con un solo PDF por ítem.",
     ("mesa", "riesgo"), "La pantalla guiada no arma nada: el DOSSIER y el SOMETER se arman a mano o con las herramientas sueltas de «Creación de Dossier»."),
    ("traducciones", "nexus_trad", "🌐 Idiomas y traducción oficial",
     "Detecta el idioma de cada documento, empareja cada traducción con su original y revisa que la traducción del CVL sea oficial (constancia del traductor oficial, firma y sello).",
     ("armador",), "No se revisan los idiomas ni la traducción oficial: el auditor lo dice y no da ese punto por cumplido."),
    ("auditor_someter", "nexus_auditor", "🧾 Auditor de SOMETER",
     "Relee la carpeta SOMETER como se subiría a la Oficina Virtual: archivos, ítems, folios contra el formulario, idiomas y traducción oficial del CVL. Dice si está lista para radicar.",
     ("armador", "traducciones"), "SOMETER se entrega sin la auditoría final."),
)


def _reglas_modulo(modulo: str, clave: str) -> Tuple[str, ...]:
    """Las reglas que el propio módulo del agente declara (`REGLAS`, o un diccionario clave -> reglas). Vacío si el módulo no se puede importar."""
    try:
        import importlib
        r = getattr(importlib.import_module(modulo), "REGLAS", None)
        r = r.get(clave) if isinstance(r, dict) else r
        return tuple(str(x) for x in (r or ()))
    except Exception:                                                    # noqa: BLE001 — un módulo roto o sin subir no debe tumbar el panel
        return ()


def _numerales(vistos: Dict[str, dict], siglas: Tuple[str, ...]) -> str:
    nums: Dict[str, List[int]] = {"DM": [], "EB": []}
    for sg in siglas:
        for fam in nums:
            nums[fam] += vistos.get(sg, {}).get(fam, [])
    return " · ".join(f"{fam} {_rangos(nums[fam])}" for fam in ("DM", "EB") if nums[fam])


def _orden_formulario(vistos: Dict[str, dict], siglas: Tuple[str, ...]) -> int:
    """Dónde va en el formulario (número del dispositivo médico; si solo está en equipo biomédico, su número + 100): así los agentes salen en el orden del listado."""
    dm = [n for sg in siglas for n in vistos.get(sg, {}).get("DM", [])]
    eb = [n for sg in siglas for n in vistos.get(sg, {}).get("EB", [])]
    return min(dm) if dm else (100 + min(eb) if eb else 999)


def _revisores_calidad() -> List[Tuple[str, str, str]]:
    try:
        import nexus_calidad as nq
        return [(c, n, d) for c, n, d in nq.AGENTES]
    except Exception:                                                   # noqa: BLE001 — sin pandas o con un módulo roto el panel igual se muestra
        return list(_REVISORES_RESPALDO)


def _construir_registro() -> List[Agente]:
    from nexus_fm007_datos import DATOS
    ag: List[Agente] = [
        Agente("mesa", "🗂️ Mesa de trámite", G_GERENCIA,
               "Gerente de asuntos regulatorios: define qué hojas del formulario y qué anexos aplican a cada trámite, y activa a los demás.",
               _reglas_mesa(), (), "No se puede apagar: es la que organiza a todos los demás.", fijo=True),
        Agente("riesgo", "⚖️ Agente de riesgo", G_RIESGO,
               "Según el riesgo del producto, le dice a la mesa qué numerales corren y cuáles no.",
               _reglas_riesgo(), ("mesa",),
               "El plan deja de filtrar por riesgo: todo lo que depende de él aparece «por confirmar»."),
        Agente("cvl", "📜 CVL — Certificado de Venta Libre", G_DOCUMENTO,
               "Revisa un CVL con tus 5 criterios y dice SIRVE, NO SIRVE o REVISAR, solo con el porqué.",
               REGLAS_CVL, ("mesa", "riesgo"),
               "Los CVL se revisan a mano: el plan lo sigue pidiendo, pero no hay revisión automática.", usa_ia=True, numerales="DM 4 · EB 4"),
        Agente("erl", "🏛️ Cámara de Comercio — Existencia y Representación Legal", G_DOCUMENTO,
               "Revisa la cámara de comercio (o su equivalente en otro país): que traiga fecha de expedición, que sea reciente y que la empresa esté activa.",
               REGLAS_ERL, ("mesa", "riesgo"),
               "Las cámaras de comercio se revisan a mano: el plan las sigue pidiendo, pero no hay revisión automática.", usa_ia=True, numerales="DM 6 · EB 6"),
        Agente("ccaa", "🏭 CCAA — Capacidad de Almacenamiento y Acondicionamiento", G_DOCUMENTO,
               "Revisa el CCAA (o BPM / condiciones técnico-sanitarias): que lo expida el INVIMA, que esté vigente y, si lo dices, que cubra la línea del trámite.",
               REGLAS_CCAA, ("mesa", "riesgo"),
               "Los CCAA se revisan a mano: el plan los sigue pidiendo, pero no hay revisión automática.", usa_ia=True, numerales="DM 7 · EB 7"),
    ]
    # lo que dice el formulario de cada documento (para el numeral y el orden)
    vistos: Dict[str, dict] = {}
    for fam, clave in (("DM", "ANEXOS_DM"), ("EB", "ANEXOS_EB")):
        for a in DATOS[clave]:
            d = vistos.setdefault(a["sigla"], {"titulo": a["titulo"], "DM": [], "EB": []})
            d[fam].append(a["n"])
    # agentes de documento construidos: los tres primeros están aquí; los demás se agregan si su módulo se importa
    siglas_de: Dict[str, Tuple[str, ...]] = {"cvl": ("CVL",), "erl": ("ERL",), "ccaa": ("CCAA",)}
    docs = [a for a in ag if a.grupo == G_DOCUMENTO]
    ag = [a for a in ag if a.grupo != G_DOCUMENTO]
    for clave, siglas, modulo, nombre, resumen, si_apaga in _DOCUMENTOS:
        reglas = _reglas_modulo(modulo, clave)
        if not reglas:
            continue
        docs.append(Agente(clave, nombre, G_DOCUMENTO, resumen, reglas, ("mesa", "riesgo"), si_apaga, usa_ia=True, numerales=_numerales(vistos, siglas)))
        siglas_de[clave] = siglas
    docs.sort(key=lambda a: _orden_formulario(vistos, siglas_de[a.clave]))          # en el orden del listado del formulario
    ag.extend(docs)
    # documentos que todavía no tienen agente: salen de los anexos del propio formulario
    cubiertas = {sg for sgs in siglas_de.values() for sg in sgs}
    for sigla, d in vistos.items():
        if sigla in cubiertas:                                          # ya tiene su agente construido
            continue
        num = " · ".join(f"{fam} {_rangos(d[fam])}" for fam in ("DM", "EB") if d[fam])
        ag.append(Agente(_slug(sigla), f"📄 {d['titulo']}", G_DOCUMENTO, "Todavía no existe: se construye cuando definamos sus criterios.", (),
                         ("mesa", "riesgo"), "(Aún no existe.)", estado=PLANEADO, numerales=num, criterios_tree=CRITERIOS_TREE.get(sigla, "")))
    # agentes del DOSSIER y del SOMETER (van después de los de documento: arman con lo que ellos revisaron)
    for clave, modulo, nombre, resumen, recibe, si_apaga in _DOSSIER_AGENTES:
        reglas = _reglas_modulo(modulo, clave)
        if reglas:
            ag.append(Agente(clave, nombre, G_DOSSIER, resumen, reglas, recibe, si_apaga, usa_ia=False))
    for clave, nombre, desc in _revisores_calidad():
        ag.append(Agente(clave, nombre, G_CALIDAD, desc, (desc,), (),
                         "Este revisor no corre y sus hallazgos no aparecen en el informe." if clave != CLAVE_AUDITOR
                         else "El archivo se entrega sin releerlo contra la tabla validada."))
    return ag


_REGISTRO: Optional[List[Agente]] = None


def registro() -> List[Agente]:
    global _REGISTRO
    if _REGISTRO is None:
        _REGISTRO = _construir_registro()
    return list(_REGISTRO)


def agente(clave: str) -> Optional[Agente]:
    return next((a for a in registro() if a.clave == clave), None)


def agentes_de(grupo: str, solo_construidos: bool = False) -> List[Agente]:
    return [a for a in registro() if a.grupo == grupo and (a.construido or not solo_construidos)]


# =============================================================================================
#  Guardar interruptores y valoraciones
# =============================================================================================
def ahora_texto() -> str:
    """Hora de Colombia (UTC−5), ordenable como texto."""
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=-5)).strftime("%Y-%m-%d %H:%M:%S")


ENC_ESTADOS = ["Fecha", "Agente", "Activo", "Usuario"]
ENC_EVENTOS = ["Fecha", "Usuario", "Agente", "Tipo", "Id", "Resultado", "Detalle"]
HOJA_ESTADOS, HOJA_EVENTOS = "Agentes", "AgentesLog"


def clave_usuario(usuario) -> str:
    """Cómo se compara el nombre de un usuario (sin mayúsculas ni espacios de más)."""
    return str(usuario or "").strip().lower()


class Persistencia:
    """Dónde se guardan los interruptores y el historial. `aviso` dice algo cuando se está trabajando solo en memoria.
    Los interruptores son de cada usuario: cada quien enciende o apaga a los agentes para su propia cuenta."""
    aviso: str = ""

    def leer_estados(self, usuario: str = "") -> Dict[str, bool]:
        raise NotImplementedError

    def guardar_estado(self, clave: str, activo: bool, usuario: str) -> None:
        raise NotImplementedError

    def leer_apagados(self) -> List[dict]:
        """Para el administrador: lo que cada usuario tiene apagado hoy -> [{usuario, agente, fecha}]."""
        raise NotImplementedError

    def registrar(self, evento: dict) -> None:
        raise NotImplementedError

    def leer_eventos(self) -> List[dict]:
        raise NotImplementedError


class PersistenciaMemoria(Persistencia):
    def __init__(self):
        self._estados: Dict[str, Dict[str, Tuple[bool, str, str]]] = {}     # usuario -> agente -> (activo, fecha, nombre del usuario como lo escribió)
        self._eventos: List[dict] = []

    def leer_estados(self, usuario=""):
        return {k: v[0] for k, v in self._estados.get(clave_usuario(usuario), {}).items()}

    def guardar_estado(self, clave, activo, usuario):
        self._estados.setdefault(clave_usuario(usuario), {})[clave] = (bool(activo), ahora_texto(), str(usuario or ""))

    def leer_apagados(self):
        return [{"usuario": v[2], "agente": a, "fecha": v[1]} for u, d in self._estados.items() for a, v in d.items() if not v[0]]

    def registrar(self, evento):
        self._eventos.append(dict(evento))

    def leer_eventos(self):
        return [dict(e) for e in self._eventos]


class PersistenciaSheets(Persistencia):
    """Hojas de Google: `obtener_hoja(nombre, encabezados)` devuelve (y crea si falta) la hoja, como `_obtener_o_crear_hoja` de la app.
    Solo se agregan filas: el estado vigente de un agente para un usuario es SU fila más reciente (la columna «Usuario» dice de quién es)."""

    def __init__(self, obtener_hoja: Callable):
        self._obtener = obtener_hoja

    def _filas_estados(self):
        for f in self._obtener(HOJA_ESTADOS, ENC_ESTADOS).get_all_values()[1:]:
            f = list(f) + [""] * (4 - len(f))
            if f[1].strip():
                yield f

    def leer_estados(self, usuario=""):
        u = clave_usuario(usuario)
        est: Dict[str, bool] = {}
        for f in self._filas_estados():
            if clave_usuario(f[3]) == u:
                est[f[1].strip()] = f[2].strip().upper() == "TRUE"
        return est

    def guardar_estado(self, clave, activo, usuario):
        self._obtener(HOJA_ESTADOS, ENC_ESTADOS).append_row([ahora_texto(), clave, "TRUE" if activo else "FALSE", usuario or ""], value_input_option="RAW")

    def leer_apagados(self):
        ultimo: Dict[Tuple[str, str], Tuple[bool, str, str]] = {}
        for f in self._filas_estados():
            ultimo[(clave_usuario(f[3]), f[1].strip())] = (f[2].strip().upper() == "TRUE", f[0], f[3].strip())
        return [{"usuario": v[2], "agente": a, "fecha": v[1]} for (u, a), v in ultimo.items() if not v[0] and u]

    def registrar(self, e):
        self._obtener(HOJA_EVENTOS, ENC_EVENTOS).append_row(
            [e.get("fecha") or ahora_texto(), e.get("usuario", ""), e.get("agente", ""), e.get("tipo", ""), e.get("id", ""), e.get("resultado", ""),
             str(e.get("detalle", ""))[:300]], value_input_option="RAW")

    def leer_eventos(self):
        filas = self._obtener(HOJA_EVENTOS, ENC_EVENTOS).get_all_values()[1:]
        out = []
        for f in filas:
            f = list(f) + [""] * (7 - len(f))
            out.append({"fecha": f[0], "usuario": f[1], "agente": f[2], "tipo": f[3], "id": f[4], "resultado": f[5], "detalle": f[6]})
        return out


class PersistenciaConRespaldo(Persistencia):
    """Usa la hoja de Google y, si falla, sigue en memoria (y avisa). Lo que no se pudo guardar queda en cola y se guarda apenas la hoja responda.
    Tras un fallo no vuelve a llamar a la hoja durante `espera` segundos, para que una conexión caída no haga lenta toda la pantalla."""
    MAX_PENDIENTES = 300

    def __init__(self, principal: Persistencia, espera: float = 60.0, reloj: Callable[[], float] = time.time):
        self.principal, self.respaldo = principal, PersistenciaMemoria()
        self.espera, self._reloj, self._hasta = espera, reloj, 0.0
        self._pendientes: List[Tuple[Callable, tuple]] = []
        self._ultimo: Dict[str, Dict[str, bool]] = {}   # por usuario: últimos interruptores conocidos (de la hoja o cambiados en esta sesión)
        self.aviso = ""

    def _intentar(self, f, *a):
        if self._reloj() < self._hasta:
            return False, None
        try:
            while self._pendientes:                       # primero lo que quedó sin guardar
                g, args = self._pendientes[0]
                g(*args)
                self._pendientes.pop(0)
            r = f(*a)
            self.aviso = ""
            return True, r
        except Exception as e:                                            # noqa: BLE001 — cualquier falla de red o de permisos
            self._hasta = self._reloj() + self.espera
            self.aviso = (f"No pude hablar con la hoja de Google ({type(e).__name__}): los cambios valen solo para esta sesión "
                          "y se guardarán cuando la hoja responda.")
            return False, None

    def _encolar(self, f, *a):
        if len(self._pendientes) < self.MAX_PENDIENTES:
            self._pendientes.append((f, a))

    def leer_estados(self, usuario=""):
        u = clave_usuario(usuario)
        ok, r = self._intentar(self.principal.leer_estados, usuario)
        if ok:
            self._ultimo[u] = dict(r)
            return r
        return dict(self._ultimo.get(u, {}))

    def guardar_estado(self, clave, activo, usuario):
        self._ultimo.setdefault(clave_usuario(usuario), {})[clave] = bool(activo)
        ok, _ = self._intentar(self.principal.guardar_estado, clave, activo, usuario)
        if not ok:
            self._encolar(self.principal.guardar_estado, clave, activo, usuario)

    def leer_apagados(self):
        ok, r = self._intentar(self.principal.leer_apagados)
        return r if ok else []

    def registrar(self, evento):
        self.respaldo.registrar(evento)
        ok, _ = self._intentar(self.principal.registrar, evento)
        if not ok:
            self._encolar(self.principal.registrar, evento)

    def leer_eventos(self):
        ok, r = self._intentar(self.principal.leer_eventos)
        return r if ok else self.respaldo.leer_eventos()


def crear_persistencia(obtener_hoja: Optional[Callable] = None) -> Persistencia:
    return PersistenciaConRespaldo(PersistenciaSheets(obtener_hoja)) if obtener_hoja else PersistenciaMemoria()


# =============================================================================================
#  Estado dentro de la sesión (`ss` es st.session_state o cualquier diccionario)
# =============================================================================================
KEY_ESTADO, KEY_PERS, KEY_STATS = "_ag_estado", "_ag_pers", "_ag_stats"
TTL_ESTADOS = 300.0     # los interruptores se vuelven a leer de la hoja cada 5 minutos (por si el mismo usuario los cambió desde otro equipo)
TTL_STATS = 120.0


def preparar_sesion(ss, fabrica: Optional[Callable[[], Persistencia]] = None, reloj: Callable[[], float] = time.time, ttl: float = TTL_ESTADOS,
                    forzar: bool = False, usuario: str = "") -> Persistencia:
    """Crea (la primera vez) el acceso a la hoja y carga los interruptores guardados DE ESTE USUARIO. Si en la misma sesión entra otra persona,
    se cargan los de ella al instante (nunca se heredan los de quien estaba antes). Nunca lanza."""
    try:
        u = clave_usuario(usuario)
        pers = ss.get(KEY_PERS)
        if pers is None:
            pers = fabrica() if fabrica else PersistenciaMemoria()
            ss[KEY_PERS] = pers
        est = ss.get(KEY_ESTADO)
        otro_usuario = est is not None and est.get("u", "") != u
        if forzar or est is None or otro_usuario or reloj() - est["t"] > ttl:
            try:
                nuevos = pers.leer_estados(usuario)
            except Exception:                                             # noqa: BLE001
                nuevos = None
            previos = {} if (est is None or otro_usuario) else est["valores"]
            cambio = (nuevos is not None and nuevos != previos) or otro_usuario
            ss[KEY_ESTADO] = {"valores": nuevos if nuevos is not None else previos, "t": reloj(), "u": u,
                              "ver": (est["ver"] if est else 0) + (1 if cambio else 0)}
        return pers
    except Exception:                                                     # noqa: BLE001
        return PersistenciaMemoria()


def _asegurar(ss, usuario: str = "") -> None:
    """Garantiza que existan el acceso a la hoja y el diccionario de interruptores, sin leer nada de la hoja."""
    if ss.get(KEY_PERS) is None:
        ss[KEY_PERS] = PersistenciaMemoria()
    if ss.get(KEY_ESTADO) is None:
        ss[KEY_ESTADO] = {"valores": {}, "t": 0.0, "u": clave_usuario(usuario), "ver": 0}


def estados(ss) -> Dict[str, bool]:
    """Interruptor de cada agente PARA EL USUARIO ACTUAL: lo que guardó, o el valor por defecto (los construidos encendidos, los planeados apagados)."""
    guardado = (ss.get(KEY_ESTADO) or {}).get("valores", {})
    res = {}
    for a in registro():
        res[a.clave] = True if a.fijo else (bool(guardado.get(a.clave, True)) if a.construido else False)
    return res


def version_estados(ss) -> int:
    return (ss.get(KEY_ESTADO) or {}).get("ver", 0)


def activo(ss, clave: str) -> bool:
    return estados(ss).get(clave, False)


def cambiar_estado(ss, clave: str, valor: bool, usuario: str = "") -> bool:
    """Enciende o apaga un agente para `usuario` (cada persona maneja los suyos). Devuelve False si no se puede (no existe, es fijo o no está construido)."""
    a = agente(clave)
    if a is None or a.fijo or not a.construido:
        return False
    _asegurar(ss, usuario)
    cur = ss[KEY_ESTADO]
    ss[KEY_ESTADO] = {"valores": {**cur["valores"], clave: bool(valor)}, "t": cur["t"], "u": cur.get("u", clave_usuario(usuario)), "ver": cur["ver"] + 1}
    try:
        ss[KEY_PERS].guardar_estado(clave, bool(valor), usuario)
    except Exception:                                                     # noqa: BLE001 — guardar es un extra: la pantalla sigue
        pass
    ss.pop(KEY_STATS, None)
    return True


def apagados_por_usuario(ss) -> List[dict]:
    """Para el administrador: qué agentes tiene apagados cada usuario -> [{usuario, agente, fecha}] (vacío si no se puede leer)."""
    try:
        pers = ss.get(KEY_PERS)
        filas = pers.leer_apagados() if pers is not None else []
    except Exception:                                                     # noqa: BLE001
        return []
    vivos = {a.clave for a in registro() if a.construido and not a.fijo}
    return sorted((f for f in filas if f.get("agente") in vivos), key=lambda f: (clave_usuario(f.get("usuario")), f.get("agente", "")))


def aviso_persistencia(ss) -> str:
    return getattr(ss.get(KEY_PERS), "aviso", "") or ""


def calidad_activos(ss) -> Tuple[Optional[List[str]], bool]:
    """Para el Estándar Semántico: (revisores encendidos, o None si lo están todos; ¿el auditor está encendido?)."""
    try:
        est = estados(ss)
        act = [k for k in CLAVES_REVISORES if est.get(k, True)]
        return (None if len(act) == len(CLAVES_REVISORES) else act), bool(est.get(CLAVE_AUDITOR, True))
    except Exception:                                                     # noqa: BLE001 — ante cualquier duda corren todos
        return None, True


def construir_plan_con_agentes(ss, entrada):
    """El plan de la mesa respetando los interruptores. Devuelve (plan, avisos)."""
    import nexus_tramite as nt
    avisos: List[str] = []
    if not activo(ss, "riesgo") and entrada.riesgo:
        entrada = replace(entrada, riesgo="")
        avisos.append("El agente de riesgo está apagado: el plan no filtra por riesgo (lo que depende de él aparece «por confirmar»).")
    return nt.construir_plan(entrada), avisos


# ---- corridas y valoraciones -----------------------------------------------------------------
def registrar_corrida(ss, clave: str, resultado: str, detalle: str = "", usuario: str = "") -> str:
    """Anota que un agente trabajó (con su resultado). Devuelve el id de esa corrida, para valorarla después."""
    id_ = uuid.uuid4().hex[:10]
    try:
        _asegurar(ss)
        ss[KEY_PERS].registrar({"fecha": ahora_texto(), "usuario": usuario, "agente": clave, "tipo": "corrida", "id": id_, "resultado": resultado, "detalle": detalle})
        ss.pop(KEY_STATS, None)
    except Exception:                                                     # noqa: BLE001
        pass
    return id_


def registrar_retro(ss, clave: str, valoracion: str, id_corrida: str = "", detalle: str = "", usuario: str = "") -> bool:
    """«Acertó», «falsa alarma» o «se le pasó algo» sobre una corrida (o sobre el agente en general si no hay id). La última valoración de un id manda."""
    if valoracion not in ETIQUETA_RETRO:
        return False
    try:
        _asegurar(ss)
        ss[KEY_PERS].registrar({"fecha": ahora_texto(), "usuario": usuario, "agente": clave, "tipo": "retro", "id": id_corrida or uuid.uuid4().hex[:10],
                                "resultado": valoracion, "detalle": detalle})
        ss.pop(KEY_STATS, None)
        return True
    except Exception:                                                     # noqa: BLE001
        return False


def calcular_estadisticas(eventos: List[dict]) -> Dict[str, dict]:
    por: Dict[str, dict] = {}
    for e in eventos:
        a = por.setdefault(e.get("agente", ""), {"corridas": 0, "ultima": "", "veredictos": Counter(), "retro": {}})
        if e.get("tipo") == "corrida":
            a["corridas"] += 1
            a["ultima"] = max(a["ultima"], e.get("fecha", ""))
            a["veredictos"][e.get("resultado", "")] += 1
        elif e.get("tipo") == "retro":
            a["retro"][e.get("id") or f"_{len(a['retro'])}"] = e.get("resultado", "")      # la última valoración de cada id es la que vale
    for a in por.values():
        c = Counter(a["retro"].values())
        a["acerto"], a["falsa_alarma"], a["omision"] = c[ACERTO], c[FALSA_ALARMA], c[OMISION]
        total = a["acerto"] + a["falsa_alarma"] + a["omision"]
        a["valoradas"] = total
        a["pct_acierto"] = round(100 * a["acerto"] / total) if total else None
        a["veredictos"] = dict(a["veredictos"])
        del a["retro"]
    return por


def estadisticas(ss, forzar: bool = False, reloj: Callable[[], float] = time.time) -> Dict[str, dict]:
    """Corridas y valoraciones por agente (se lee la hoja de Google como mucho cada 2 minutos)."""
    cache = ss.get(KEY_STATS)
    if cache and not forzar and reloj() - cache["t"] < TTL_STATS:
        return cache["datos"]
    _asegurar(ss)
    try:
        datos = calcular_estadisticas(ss[KEY_PERS].leer_eventos())
    except Exception:                                                     # noqa: BLE001
        datos = cache["datos"] if cache else {}
    ss[KEY_STATS] = {"datos": datos, "t": reloj()}
    return datos

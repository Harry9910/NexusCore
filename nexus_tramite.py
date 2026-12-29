"""Mesa de trámite: el "gerente" (qué hojas y qué anexos aplican a cada trámite) y el agente de riesgo (qué se exige según riesgo,
origen, modalidad y condiciones), más el recorte del formulario FM007.

Todo sale del propio formato ASS-RSA-FM007 (ver nexus_fm007_datos.py) y de los criterios de Tree que Harry ha dado. No inventa
requisitos: cuando algo depende de un dato que no se sabe, lo deja como "condicional" y muestra la condición.

Este módulo no depende de Streamlit ni de la IA: es lógica pura y se prueba sola.
"""
from __future__ import annotations

import html
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from nexus_fm007_datos import DATOS

VERSION = "1.0"
FM007_CODIGO = DATOS["FM007"]["codigo"]
FM007_VERSION = DATOS["FM007"]["version"]
FM007_EMISION = DATOS["FM007"]["emision"]

# ---- nombres EXACTOS de las hojas (ojo: algunas llevan un espacio al final, tal como en el formato) ----
HOJA_INSTRUCTIVO = "INSTRUCTIVO"
HOJA_BASICA = "INFORMACIÓN BÁSICA "
HOJA_NOTIFICACION = "NOTIFICACIÓN ELECTRÓNICA"
HOJAS_OCULTAS_ORIGEN = ("LISTAS DESPLEGABLES PC", "PROGRAMACION")  # el formato las trae ocultas y nunca se tocan

OBL, COND, NA = "obligatorio", "condicional", "no aplica"
RIESGOS = ("I", "IIA", "IIB", "III")
ETIQUETA_RIESGO = {"I": "I", "IIA": "IIa", "IIB": "IIb", "III": "III"}

# Qué numerales pide el formato según el riesgo (nota "OTROS ELEMENTOS DE TRÁMITE", punto 1). Los tests lo cotejan con el texto del formato.
NUMERALES = {
    "DM": {"I": set(range(1, 15)) | {17, 18}, "IIA": set(range(1, 19)), "IIB": set(range(1, 21)), "III": set(range(1, 21))},
    "EB": {"I": set(range(1, 16)) | {18, 19}, "IIA": set(range(1, 20)), "IIB": set(range(1, 24)), "III": set(range(1, 24))},
}

TRAMITES: Dict[int, dict] = {n: dict(t) for n, t in DATOS["TRAMITES"].items()}
for _n, _t in TRAMITES.items():
    _t["id"] = _n
    _t["familia"] = {1: "DM", 2: "DM", 3: "EB", 4: "EB", 5: "MOD"}.get(_n, "OTRO")
    _t["renovacion"] = _n in (2, 4)
# nombres cortos para el selector (el formato los escribe largos y en mayúsculas)
NOMBRE_CORTO = {1: "Registro sanitario nuevo — Dispositivo médico", 2: "Renovación — Dispositivo médico",
                3: "Registro sanitario / permiso nuevo — Equipo biomédico", 4: "Renovación — Equipo biomédico",
                5: "Modificación automática", 6: "Agotamiento de existencias (art. 32)",
                7: "Equipo biomédico usado, repotenciado o reparado", 8: "Accesorios, partes y repuestos (VUCE)",
                9: "Certificación con registro sanitario (CVL) / alertas", 10: "Certificación sin registro sanitario",
                11: "Desglose de documentos", 12: "Pérdida de fuerza ejecutoria (CPFE)", 13: "Autorización art. 46"}
# los tres que más hace Harry van primero
TRAMITES_FRECUENTES = (5, 3, 1)
ORDEN_TRAMITES = list(TRAMITES_FRECUENTES) + [n for n in sorted(TRAMITES) if n not in TRAMITES_FRECUENTES]

MODALIDADES: List[str] = list(DATOS["MODALIDADES"])
MODALIDAD_DEFECTO = "IMPORTAR Y VENDER"


def es_importado(modalidad: str) -> bool:
    return str(modalidad or "").strip().upper().startswith("IMPORTAR")


# ======================================================================================================
#  Datos de entrada y de salida
# ======================================================================================================
@dataclass
class Entrada:
    tramite: int = 1
    producto: str = "DM"           # "DM" | "EB" (en modificaciones y trámites 7-8 no se deduce del trámite)
    riesgo: str = ""               # "" (sin definir) | I | IIA | IIB | III
    modalidad: str = MODALIDAD_DEFECTO
    titular: str = "no_se"         # nacional | extranjero | no_se
    radica: str = "no_se"          # tree (Tree radica a nombre del cliente) | apoderado (un tercero como apoderado) | no_se
    pais_referencia: str = "no_se"  # si | no | no_se  (fabricante en Canadá, Japón, Australia, UE o EE. UU.)
    esteril: str = "no_se"
    vida_util: str = "no_se"
    implantable: str = "no_se"
    exencion_micro: bool = False
    pyme: str = "no"               # no | pequeña | mediana
    letras: Tuple[str, ...] = ()   # modificaciones: códigos elegidos (A, Ñ2, P1, Y1...)
    dejar_instructivo: bool = False
    dejar_notificacion: bool = False


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", str(s or "")).strip()


def normalizar(e: Entrada) -> Entrada:
    """Deja la entrada en forma canónica (riesgo en mayúsculas, letras en orden, valores válidos)."""
    r = _norm(e.riesgo).upper().replace(" ", "")
    r = r if r in RIESGOS else ""
    prod = "EB" if _norm(e.producto).upper() == "EB" else "DM"
    if e.tramite in (1, 2):
        prod = "DM"
    elif e.tramite in (3, 4):
        prod = "EB"
    tri = lambda v: v if v in ("si", "no", "no_se") else "no_se"  # noqa: E731
    letras = tuple(dict.fromkeys(_norm(x).upper() for x in (e.letras or ()) if _norm(x)))
    return Entrada(
        tramite=int(e.tramite), producto=prod, riesgo=r,
        modalidad=_norm(e.modalidad) or MODALIDAD_DEFECTO,
        titular=e.titular if e.titular in ("nacional", "extranjero") else "no_se",
        radica=e.radica if e.radica in ("tree", "apoderado") else "no_se",
        pais_referencia=tri(e.pais_referencia), esteril=tri(e.esteril), vida_util=tri(e.vida_util), implantable=tri(e.implantable),
        exencion_micro=bool(e.exencion_micro), pyme=e.pyme if e.pyme in ("pequeña", "mediana") else "no",
        letras=letras, dejar_instructivo=bool(e.dejar_instructivo), dejar_notificacion=bool(e.dejar_notificacion))


@dataclass
class ItemAnexo:
    n: Optional[int]
    clave: str                       # sigla del documento (CVL, ERL, CCAA...) — la misma que usa "Creación de Dossier"
    titulo: str
    art: str = ""
    estado: str = OBL
    aplica: Optional[bool] = True    # solo si estado == COND: True (aplica), False (hoy no aplica), None (falta un dato)
    condicion: str = ""              # qué condición lo hace condicional / por qué no aplica
    nota: str = ""                   # criterio de Tree o aclaración útil
    criterio: str = ""               # texto literal del formato
    grupo: str = ""                  # bloque o sección (modificaciones, VUCE...)

    @property
    def se_pide(self) -> bool:
        """¿Hay que reunirlo? Obligatorio, o condicional que aplica o que no se sabe todavía."""
        return self.estado == OBL or (self.estado == COND and self.aplica is not False)


@dataclass
class Plan:
    entrada: Entrada
    titulo: str
    hoja: str
    control: str = ""
    hojas_visibles: List[str] = field(default_factory=list)
    hojas_ocultas: List[str] = field(default_factory=list)
    anexos: List[ItemAnexo] = field(default_factory=list)
    tarifa: Dict = field(default_factory=dict)
    alertas: List[str] = field(default_factory=list)
    faltan: List[str] = field(default_factory=list)       # datos que faltan para afinar el plan
    bloques: List[dict] = field(default_factory=list)     # modificaciones: bloques activados

    def a_pedir(self) -> List[ItemAnexo]:
        return [a for a in self.anexos if a.se_pide]

    def condicionales(self) -> List[ItemAnexo]:
        return [a for a in self.anexos if a.estado == COND]

    def consolidado(self) -> List[dict]:
        """Un renglón por documento distinto (útil en modificaciones, donde el mismo documento sirve a varios bloques)."""
        res: Dict[str, dict] = {}
        for a in self.anexos:
            if not a.se_pide:
                continue
            r = res.setdefault(a.clave, {"clave": a.clave, "titulo": a.titulo, "grupos": []})
            if a.grupo and a.grupo not in r["grupos"]:
                r["grupos"].append(a.grupo)
        return list(res.values())


# ======================================================================================================
#  Hojas del formulario
# ======================================================================================================
def nombres_hojas() -> List[str]:
    return [h["nombre"] for h in DATOS["HOJAS"]]


def hojas_del_tramite(e: Entrada) -> List[str]:
    """Hojas que deben quedar a la vista: INFORMACIÓN BÁSICA + la del trámite (+ las dos opcionales si se pidió)."""
    e = normalizar(e)
    vis = [HOJA_BASICA, TRAMITES[e.tramite]["hoja"]]
    if e.dejar_notificacion:
        vis.insert(1, HOJA_NOTIFICACION)
    if e.dejar_instructivo:
        vis.insert(0, HOJA_INSTRUCTIVO)
    return vis


def _orden_hojas(vis: List[str]) -> Tuple[List[str], List[str]]:
    todas = nombres_hojas()
    visibles = [h for h in todas if h in vis]
    ocultas = [h for h in todas if h not in vis and h not in HOJAS_OCULTAS_ORIGEN]
    return visibles, ocultas


# ======================================================================================================
#  Plan
# ======================================================================================================
def _texto(src: List[dict], n: int) -> str:
    for x in src:
        if x["n"] == n:
            return x["texto"]
    return ""


def _item_base(a: dict, texto: str) -> ItemAnexo:
    return ItemAnexo(n=a["n"], clave=a["sigla"], titulo=a["titulo"], art=a.get("art", ""), criterio=texto)


COND_RIESGO_DM = "Decreto 3275 de 2009: si el producto viene de un país de referencia (Canadá, Japón, Australia, UE o EE. UU.), el formato homologa este numeral."
NOTA_COA = "Criterio de Tree: el COA (certificado de análisis) se pide siempre."
SIGLA_DECL_MANUALES = "DECL MANUALES"
TEXTO_DECL_MANUALES = ("Declaración en la que se afirme que posee manuales de operación y mantenimiento en idioma castellano y la entrega de los mismos al usuario, "
                       "para el caso de equipos riesgo I y IIa.")
NOTA_DECL_MANUALES = ("Declaración de manuales de operación y mantenimiento en castellano y de su entrega al usuario. Criterio de Tree: el portal la pide como documento obligatorio "
                      "al someter un registro nuevo (PDF, máx. 10 MB). Va como carta con el membrete del cliente, lista solo para la firma del representante legal.")


def _items_producto(e: Entrada) -> Tuple[List[ItemAnexo], List[str]]:
    fam = "EB" if e.tramite in (3, 4) else "DM"
    renov = e.tramite in (2, 4)
    src = DATOS["ANEXOS_" + fam]
    src_t = DATOS["ANEXOS_RENOV_" + fam] if renov else src
    conjunto = NUMERALES[fam]
    importado = es_importado(e.modalidad)
    alertas: List[str] = []
    items: List[ItemAnexo] = []

    for a in src:
        n = a["n"]
        it = _item_base(a, _texto(src_t, n))
        s = a["sigla"]

        # ---- 1) ¿lo pide el formato para este riesgo? ----
        pide = [r for r in RIESGOS if n in conjunto[r]]
        if e.riesgo:
            if n not in conjunto[e.riesgo]:
                it.estado, it.aplica = NA, False
                it.condicion = f"El formato no lo pide para riesgo {ETIQUETA_RIESGO[e.riesgo]} (se pide en {', '.join(ETIQUETA_RIESGO[r] for r in pide)})."
        elif len(pide) < 4:
            it.estado, it.aplica = COND, None
            it.condicion = f"Se pide solo en riesgo {', '.join(ETIQUETA_RIESGO[r] for r in pide)}: falta elegir el riesgo."

        # ---- 2) condiciones propias de cada documento (solo si el riesgo no lo descartó) ----
        if it.estado != NA:
            if s == "PODER":
                it.estado = COND
                it.aplica = True if e.radica == "apoderado" else False if e.radica == "tree" else None
                it.condicion = "Solo si un tercero presenta la solicitud como apoderado. Si Tree Global Trading radica a nombre del cliente, no se pide."
            elif s in ("CVL", "AUT FABRICANTE", "HIST COMERCIAL"):
                if not importado:
                    it.estado, it.aplica = COND, False
                    it.condicion = "Solo para productos importados (la modalidad elegida es de fabricación nacional)."
                elif s == "CVL":
                    it.nota = "Revisión: criterios de Tree para CVL (autoridad sanitaria, apostilla del mismo firmante, sin notario, vigente)."
            elif s == "ERL":
                if e.titular == "nacional":
                    it.nota = "Titular colombiano: basta con el certificado de la cámara de comercio (RUES)."
                elif e.titular == "extranjero":
                    it.nota = "Titular extranjero: prueba de constitución, existencia y representación legal del titular y del fabricante, expedida por el organismo competente del país de origen."
                else:
                    it.nota = "Titular colombiano: basta con la cámara de comercio. Titular extranjero: se pide más (constitución y representación legal del titular y del fabricante, del país de origen)."
            elif s == "CCAA":
                it.nota = ("Importador: la línea del producto debe estar aprobada en su CCAA; si no, copia del radicado de notificación al Grupo Técnico. "
                           "Fabricante nacional: BPM o condiciones técnico-sanitarias de la línea. Uso propio (no de un solo uso): certificación de que no se comercializa.")
            elif s == "ESTUDIOS TECNICOS":
                it.nota = NOTA_COA
                if e.riesgo in ("", "I", "IIA", "IIB"):
                    it.condicion = COND_RIESGO_DM
            elif s == "MET ESTERILIZACION":
                it.nota = ("Si es estéril: método, norma y estudios (con óxido de etileno, residuos EO/ECH). Si no aplica: carta del fabricante que lo indique "
                           "(modelo en 5. DOCUMENTOS MODELO).")
                if e.riesgo in ("", "I", "IIA", "IIB"):
                    it.condicion = COND_RIESGO_DM
            elif s == "MET DESECHO":
                if e.riesgo in ("", "I", "IIA", "IIB"):
                    it.condicion = COND_RIESGO_DM
            elif s == "VIDA UTIL":
                it.estado, it.aplica = COND, True
                it.condicion = "Si declara vida útil: estudios de estabilidad. Si no la declara: carta aclaratoria del fabricante de que no aplica."
            elif s == "ETIQUETAS INSERTOS":
                it.nota = ("Criterio de Tree: en este numeral van solo las etiquetas; los insertos y manuales van en el numeral 8. Con unas 7 etiquetas del fabricante basta aunque "
                           "sean muchas referencias; una etiqueta por cada importador y una por cada acondicionador.")
            elif s in ("DESCRIPCION DM", "DESCRIPCION EB"):
                it.nota = ("Lo ideal es el catálogo (debe traer todas las referencias confirmadas en el CVL); el inserto o el manual también sirven (criterio de Tree: "
                           "los insertos y manuales van en este numeral).")
            elif s == "INFO CIENTIFICA":
                it.nota = "Biocompatibilidad (si hay contacto con el paciente) y, si es un producto activo, seguridad eléctrica y compatibilidad electromagnética."
                if renov:
                    it.estado, it.aplica = COND, None
                    it.condicion = ("Si la información científica del expediente no cambió, no se vuelve a anexar: el titular allega una declaración en ese sentido "
                                    "(parágrafo 2 del art. 32 del Decreto 4725; solo biocompatibilidad y seguridad eléctrica).")
            elif s == "ESTUDIOS CLINICOS":
                if e.riesgo in ("", "IIB"):
                    it.condicion = (it.condicion + " " if it.condicion else "") + "Riesgo IIb de país de referencia: el Decreto 3275 de 2009 homologa este numeral."
            elif s == "TARJETA IMPLANTABLE":
                it.estado = COND
                it.aplica = True if e.implantable == "si" else False if e.implantable == "no" else None
                it.condicion = "Solo si es un dispositivo implantable (permanece más de 30 días en el cuerpo) de riesgo IIb o III."
            elif s == "PAGO":
                it.nota = "Criterio de Tree: desde el 30-nov-2026 primero se somete y luego se paga (No. de consignación = N/A)."
            elif s == "DECL IMPORTADOR" and not renov:
                it.nota = NOTA_DECL_MANUALES + " En equipos biomédicos es el ítem 15 del formulario (va con folio)."
        items.append(it)

    # ---- declaración de manuales: en la hoja de dispositivos médicos el formulario no la trae, pero el portal la exige al someter (riesgo I y IIa) ----
    if fam == "DM" and not renov:
        man = ItemAnexo(n=None, clave=SIGLA_DECL_MANUALES, titulo="Declaración de manuales de operación y mantenimiento en castellano (la exige el portal)",
                        art="Art.18/ literal h", criterio=TEXTO_DECL_MANUALES,
                        nota=NOTA_DECL_MANUALES + " La hoja de dispositivos médicos del formulario no la trae: va suelta («0. DECLARACION DE MANUALES»), sin folio, y no cambia los folios del formulario.")
        if e.riesgo in ("I", "IIA"):
            man.estado, man.aplica = OBL, True
        elif e.riesgo:
            man.estado, man.aplica = NA, False
            man.condicion = "El portal la pide solo para equipos de riesgo I y IIa."
        else:
            man.estado, man.aplica = COND, None
            man.condicion = "Se pide solo en riesgo I y IIa: falta elegir el riesgo."
        items.append(man)

    # ---- exención de tarifa por microempresa (Ley 2069 de 2020) ----
    items.append(ItemAnexo(
        n=None, clave="EXENCION TARIFA", titulo="Documentos de exención de tarifa por microempresa (Ley 2069 de 2020)",
        estado=COND, aplica=bool(e.exencion_micro),
        condicion="Solo si el titular se acoge a la exención de pago.",
        nota="Se piden tres: carta del contador, fotocopia de la cédula y de la tarjeta profesional. En el dossier van primero estos y luego la cámara de comercio.",
        criterio="Para acogerse a la excepción de pago en las tarifas, debe anexar los documentos relacionados en la ruta: www.invima.gov.co / Oficina Virtual Invima - "
                 "Atención al Ciudadano / Enviar una nueva solicitud / Microempresarios (Ley 2069 de 2020)."))
    return items, alertas


def _tarifa_producto(e: Entrada) -> dict:
    fam = "EB" if e.tramite in (3, 4) else "DM"
    renov = e.tramite in (2, 4)
    T = DATOS["TARIFAS"]
    r = e.riesgo
    out: dict = {"tipo": "renovación" if renov else "nuevo", "notas": []}
    if not r:
        out["codigo"] = None
        out["notas"].append("Elige el riesgo para ver el código de tarifa.")
        return out
    out["codigo"] = T["renovacion" if renov else "nuevo"][fam][r]
    out["excepcion"] = T["excepcion_renovacion" if renov else "excepcion_nuevo"][fam].get(r)
    if out["excepcion"] is None:
        out["notas"].append("El formato no trae código de exención para este caso.")
    if not renov:
        grupo = "I/IIA" if r in ("I", "IIA") else "IIB/III"
        pyme = T["pyme_solo_nuevo"][fam].get(grupo)
        out["pyme"] = pyme
        if pyme is None:
            out["notas"].append("La tarifa diferenciada para pymes no aplica a este caso (en equipos biomédicos solo riesgo I y IIa).")
        out["notas"].append("La tarifa diferenciada para pymes solo aplica a registros nuevos (Decreto 1889 de 2021).")
    else:
        out["pyme"] = None
        out["notas"].append("En renovaciones no aplica la tarifa diferenciada para pymes (solo registros nuevos).")
    out["notas"].append("El valor en pesos sale del Manual Tarifario del año de radicación.")
    out["notas"].append("El código de la tasa debe ser el mismo en la Oficina Virtual, en INFORMACIÓN BÁSICA (celda C33) y en la hoja del producto.")
    return out


def _alertas_producto(e: Entrada) -> Tuple[str, List[str]]:
    fam = "EB" if e.tramite in (3, 4) else "DM"
    renov = e.tramite in (2, 4)
    al: List[str] = []
    if e.riesgo in ("I", "IIA"):
        control = "Registro sanitario automático con control posterior"
    elif e.riesgo in ("IIB", "III"):
        control = "Permiso de comercialización con control previo" if fam == "EB" else "Registro sanitario con control previo"
    else:
        control = "Depende del riesgo: I y IIa son automáticos con control posterior; IIb y III, con control previo"
    if fam == "EB":
        if e.riesgo in ("IIB", "III"):
            al.append("Equipo biomédico de tecnología controlada: el número lleva la sigla (EBC). Si el software es IIb o III no se aprueba como EBC sino como dispositivo médico (DM).")
        elif e.riesgo in ("I", "IIA"):
            al.append("En equipos biomédicos riesgo I y IIa la sigla del número de registro es (DM).")
        al.append("Resonancia magnética: se concede como permiso de comercialización (EBC) de riesgo IIa.")
    if renov and e.riesgo in ("I", "IIA", ""):
        al.append("Renovación de riesgo I y IIa: no se pueden hacer cambios; el formulario se diligencia tal como está aprobado el registro. Si hay que cambiar algo, primero una modificación.")
    if renov:
        al.append("En la renovación, el agotamiento de existencias se indica en el mismo acto administrativo; no hace falta otro trámite.")
    al.append("Los trámites automáticos citan textualmente lo diligenciado en el formulario: revísalo con cuidado, porque pasa tal cual al acto administrativo.")
    al.append("Documentos del exterior: apostilla (o consularización y legalización) según el art. 44 del Decreto 4725; la traducción oficial se hace al final, cuando ya están todos los documentos.")
    return control, al


# ---------------------------------------------------------------------------------------------------
#  Modificaciones
# ---------------------------------------------------------------------------------------------------
LETRAS_LEGALES = ("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M", "N", "Ñ1", "Ñ2", "Ñ3", "Ñ4", "Ñ5")
NOMBRE_CODIGO = {x["letra"]: x["descripcion"] for x in DATOS["MOD_LETRAS"]}
BLOQUES_MOD = {b["id"]: b for b in DATOS["MOD_BLOQUES"]}


def codigos_modificacion() -> List[dict]:
    """Opciones para el selector: cada código del formulario (A, B, ... Z3) con el bloque al que pertenece."""
    res = []
    for b in DATOS["MOD_BLOQUES"]:
        for c in b["codigos"]:
            res.append({"codigo": c, "bloque": b["id"], "tipo": b["tipo"], "titulo": b["titulo"]})
    return res


def _limpia_texto(t: str) -> str:
    t = re.sub(r"\s+", " ", t).strip(" ,;.")
    t = re.sub(r"^(y/o|y|o)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+,", ",", t)
    return t.strip(" ,;.")


def _etiquetas_codigos() -> Dict[str, str]:
    """Nombre legible de cada código de modificación, leído de la tabla de letras del propio formulario."""
    et: Dict[str, str] = {}
    rol = ""
    for x in DATOS["MOD_LETRAS"]:
        letra, desc = x["letra"], x["descripcion"]
        if letra in LETRAS_LEGALES:                       # A-D titular, E-I fabricante, J-N importador, Ñ1-Ñ5 acondicionador
            rol = (x["rol"] or rol).lower()
            et[letra] = f"{desc} ({rol})"
            continue
        partes = re.split(r"_+\s*([A-ZÑ]\d)", desc)     # «Adición ___P1 , Cambio ___P2 y/o Exclusión___P3.»
        if len(partes) < 3:
            et[letra] = _limpia_texto(desc)
            continue
        textos = [_limpia_texto(partes[i]) for i in range(0, len(partes) - 1, 2)]
        codigos = [partes[i] for i in range(1, len(partes), 2)]
        if ":" in textos[0]:
            prefijo, verbo = textos[0].rsplit(":", 1)
            etq = [f"{prefijo.strip()}: {verbo.strip().lower()}"] + [f"{prefijo.strip()}: {t.lower()}" for t in textos[1:]]
        else:
            etq = textos
        for c, e in zip(codigos, etq):
            et[c] = e
    return et


ETIQUETA_CODIGO = _etiquetas_codigos()
BLOQUES_MOD_POR_CODIGO = {c: b["titulo"] for b in DATOS["MOD_BLOQUES"] for c in b["codigos"]}


def etiqueta_codigo(codigo: str) -> str:
    """«B · Cambio de Razón social (titular)», «P3 · Presentación Comercial: exclusión»…"""
    return f"{codigo} · {ETIQUETA_CODIGO.get(codigo) or BLOQUES_MOD_POR_CODIGO.get(codigo, '')}".rstrip(" ·")


def codigos_en_orden() -> List[str]:
    """Todos los códigos de modificación en el orden del formulario (A, B, C... Ñ1... O1, O2, P1... Z3)."""
    orden = [x["letra"] for x in DATOS["MOD_LETRAS"]]
    cods = [c["codigo"] for c in codigos_modificacion()]
    return sorted(cods, key=lambda c: (orden.index(c if c in orden else re.sub(r"\d+$", "", c)), c))


def bloques_activados(letras) -> List[dict]:
    ls = set(letras)
    return [b for b in DATOS["MOD_BLOQUES"] if any(c in ls for c in b["codigos"])]


def _cond_doc_mod(bloque: str, sigla: str, titulo_fm: str, e: Entrada, ls: set) -> Tuple[str, Optional[bool], str]:
    """Condiciones propias de un documento dentro de un bloque de modificación (todas salen del texto del formato)."""
    imp = es_importado(e.modalidad)
    if bloque == "DGLÑ3":
        if sigla == "CCAA":
            return COND, bool(ls & {"L", "Ñ3"}), "Solo para cambio de domicilio del importador (L) o del acondicionador (Ñ3)."
        if sigla == "ETIQUETA STICKER":
            return COND, bool(ls & {"G", "L"}), "Fabricante (G): etiquetas con la nueva dirección. Importador (L): sticker con el nuevo domicilio. Titular y acondicionador no lo llevan."
    if bloque == "BFKÑ2" and sigla == "ETIQUETA STICKER":
        return COND, bool(ls & {"F", "K"}), "Fabricante (F): etiquetas con la nueva razón social. Importador (K): sticker. Titular y acondicionador no lo llevan."
    if bloque == "JMÑ1Ñ4" and sigla == "STICKER IMPORTADOR":
        return COND, bool(ls & {"J", "M"}), "Solo cuando se adiciona o cambia el importador (J, M); para acondicionador no."
    if bloque == "S" and sigla == "INSERTOS MANUALES":
        return COND, bool(ls & {"S1", "S2"}), "Solo para adición o cambio (S1, S2) y si aplica; en exclusión (S3) no."
    if bloque == "T":
        if sigla == "ESTUDIOS ESTABILIDAD":
            return COND, True if e.producto == "DM" else False, "Para dispositivos médicos."
        if sigla == "DECL FABR ESTABILIDAD":
            return COND, True if e.producto == "EB" else False, "Para equipos biomédicos."
    if bloque == "R" and sigla == "ESTUDIOS ESTABILIDAD":
        return COND, None, "Solo cuando la vida útil del dispositivo depende del empaque primario o secundario que se cambia."
    if bloque == "O" and sigla == "CVL DECL CONFORMIDAD":
        return COND, True, ("Cambio de nombre del producto (O1): CVL si es importado, o declaración de conformidad del fabricante nacional. "
                            "Cambio de nombre genérico (O2): solo la declaración de conformidad.")
    if bloque == "Y1" and sigla == "CVL":
        return COND, bool(imp), "Solo para productos importados."
    if bloque == "Q":
        return OBL, True, ""
    return OBL, True, ""


def _plan_modificaciones(e: Entrada) -> Plan:
    ls = set(e.letras)
    bl = bloques_activados(e.letras)
    p = Plan(entrada=e, titulo=NOMBRE_CORTO[5], hoja=TRAMITES[5]["hoja"], control="Modificación automática (sujeta a control posterior)")
    p.bloques = [{"id": b["id"], "titulo": b["titulo"], "codigos": b["codigos"], "tipo": b["tipo"], "tarifa": b["tarifa"]} for b in bl]
    gen = {1: ("FORMULARIO", "Formulario diligenciado en medio digital"), 2: ("PAGO", "Comprobante de pago"), 3: ("PODER", "Poder (si aplica)")}
    for g in DATOS["MOD_GENERALES"]:
        sig, tit = gen[g["n"]]
        it = ItemAnexo(n=g["n"], clave=sig, titulo=tit, criterio=g["texto"], grupo="Para todas las modificaciones")
        if sig == "PODER":
            it.estado = COND
            it.aplica = True if e.radica == "apoderado" else False if e.radica == "tree" else None
            it.condicion = "Solo si un tercero presenta la solicitud como apoderado. Si Tree Global Trading radica a nombre del cliente, no se pide."
        if sig == "PAGO":
            it.nota = "Criterio de Tree: desde el 30-nov-2026 primero se somete y luego se paga (No. de consignación = N/A)."
        p.anexos.append(it)
    if not ls:
        p.faltan.append("Elige al menos un código de modificación (A, B, ... Z3).")
    for b in bl:
        for d in b["docs"]:
            est, ap, cond = _cond_doc_mod(b["id"], d["sigla"], d["titulo_fm007"], e, ls)
            it = ItemAnexo(n=None, clave=d["sigla"], titulo=d["titulo"], estado=est, aplica=ap if est == COND else True, condicion=cond,
                           criterio=d["texto"], grupo=f"{'/'.join(c for c in b['codigos'] if c in ls) or b['codigos'][0]} · {b['titulo']}")
            if est == COND and ap is False:
                it.condicion = "Hoy no aplica con los códigos elegidos. " + cond
            p.anexos.append(it)
        if b["id"] == "Q" and e.producto == "DM":
            p.alertas.append("Sistemas y subsistemas (Q1, Q2) es solo para equipos biomédicos; elegiste dispositivo médico.")
    tipos = {b["tipo"] for b in bl}
    if tipos == {"legal", "tecnica"}:
        cod, exc = "4001-38", "90118"
        desc = "Modificación técnica y legal"
    elif tipos == {"legal"}:
        cod, exc, desc = "4001-36", "90116", "Modificación legal"
    elif tipos == {"tecnica"}:
        cod, exc, desc = "4001-37", "90117", "Modificación técnica"
    else:
        cod = exc = desc = None
    p.tarifa = {"tipo": desc, "codigo": cod, "excepcion": exc, "pyme": None,
                "notas": ["Legales: 4001-36 (exención 90116). Técnicas: 4001-37 (90117). Técnicas y legales juntas: 4001-38 (90118).",
                          "El código de la tasa debe ser el mismo en la Oficina Virtual, en INFORMACIÓN BÁSICA (celda C33) y en la hoja del producto."]}
    p.alertas += [
        "El Decreto 3275 de 2009 no aplica a ningún trámite de modificación.",
        "Si se adiciona un importador o acondicionador que ya estaba aprobado, hay que indicar a cuál corresponde (ej.: «Adición del Acondicionador B para el Importador A»).",
        "Documentos del exterior: apostilla (o consularización y legalización); sin vigencia declarada valen 1 año desde la expedición (art. 44 del Decreto 4725). La traducción oficial se hace al final.",
        "La solicitud debe estar acorde con el art. 2 del Decreto 582 de 2017.",
        "«Etiqueta original» es la copia de la etiqueta con la que se comercializará en Colombia; no hay que enviar la etiqueta física.",
    ]
    return p


# ---------------------------------------------------------------------------------------------------
#  Trámites con lista propia (6-13)
# ---------------------------------------------------------------------------------------------------
def _sigla_otros(txt: str, n: int) -> str:
    t = txt.lower()
    if "poder" in t[:40]:
        return "PODER"
    if "comprobante" in t[:30] or "comprobamte" in t[:30]:
        return "PAGO"
    if t.startswith("formulario") or "formulario de información básica" in t[:60]:
        return "FORMULARIO"
    if "existencia y representación legal" in t[:60] or t.startswith("empresas nacionales"):
        return "ERL"
    return "OTRO"


def _plan_otros(e: Entrada) -> Plan:
    t = TRAMITES[e.tramite]
    src = DATOS["OTROS_TRAMITES"][e.tramite]
    p = Plan(entrada=e, titulo=NOMBRE_CORTO[e.tramite], hoja=t["hoja"], control="")
    grupos = src.get("grupos") or {}
    en_grupo = {n: g for g, ns in grupos.items() for n in ns}

    def primera_linea(txt: str) -> str:
        l = txt.strip().split("\n")[0].strip()
        return l if len(l) <= 110 else l[:107].rstrip() + "…"

    def agregar(r: dict, grupo: str = ""):
        txt = r["texto"]
        sig = _sigla_otros(txt, r["n"])
        it = ItemAnexo(n=r["n"], clave=sig, titulo=r.get("titulo") or primera_linea(txt), art=r.get("art", ""), criterio=txt, grupo=grupo)
        low = txt.lower()
        if sig == "PODER" or "(si aplica)" in low[:80]:
            it.estado = COND
            it.aplica = True if e.radica == "apoderado" else False if e.radica == "tree" else None
            it.condicion = "Solo si un tercero presenta la solicitud como apoderado. Si Tree Global Trading radica a nombre del cliente, no se pide."
        elif e.tramite == 7 and r["n"] in (5, 6, 7):
            it.estado, it.aplica = COND, None
            it.condicion = {5: "Solo si el equipo es USADO de riesgo I o IIa.", 6: "Solo si el equipo es REPOTENCIADO (I a III).", 7: "Solo si el equipo es REPARADO (I a III)."}[r["n"]]
        elif e.tramite == 8 and r["n"] in en_grupo:
            it.estado, it.aplica = COND, None
            it.condicion = f"Según el estado del registro o permiso: {en_grupo[r['n']]} (y si es parte nueva, usada o repotenciada)."
        p.anexos.append(it)

    for r in src["requisitos"]:
        agregar(r, "Certificación con registro sanitario (CVL)" if e.tramite == 9 else "")
    for r in src.get("requisitos_alertas", []):
        agregar(r, "Certificación asociada a recall, alertas e informes de seguridad (solo titular o importador)")
    cods = [r["tarifa"] for r in src["requisitos"] + src.get("requisitos_alertas", []) if r.get("tarifa")]
    p.tarifa = {"tipo": NOMBRE_CORTO[e.tramite], "codigo": cods[0] if cods else None, "excepcion": None, "pyme": None, "otros": cods[1:],
                "notas": (["Este trámite no requiere pago (en datos de transacción bancaria se indica N/A)."] if e.tramite in (11, 12) else []) +
                         ["El valor en pesos sale del Manual Tarifario del año de radicación."]}
    if e.tramite == 7:
        p.alertas += ["No se autoriza equipo biomédico usado de clase IIb y III.", "Estas autorizaciones no se emiten para accesorios, partes o repuestos: solo para el equipo completo."]
    if e.tramite == 8:
        p.alertas += ["Para todas las solicitudes se aportan los puntos 1 y 2. No se autoriza partes o repuestos usados de clases IIb y III."]
    if e.tramite == 6:
        p.alertas += ["Hay que adjuntar el inventario con lotes o series, cantidades y fecha de vencimiento (archivo copiable)."]
    p.alertas.append("Documentos del exterior: apostilla (o consularización y legalización) según el art. 44 del Decreto 4725; la traducción oficial se hace al final.")
    return p


# ---------------------------------------------------------------------------------------------------
def construir_plan(entrada: Entrada) -> Plan:
    """El "gerente": convierte lo que se sabe del trámite en el plan (hojas, anexos con su condición, tarifa y alertas)."""
    e = normalizar(entrada)
    if e.tramite not in TRAMITES:
        raise ValueError(f"Trámite desconocido: {e.tramite}")
    if e.tramite in (1, 2, 3, 4):
        items, _ = _items_producto(e)
        control, alertas = _alertas_producto(e)
        p = Plan(entrada=e, titulo=NOMBRE_CORTO[e.tramite] + (f" · riesgo {ETIQUETA_RIESGO[e.riesgo]}" if e.riesgo else ""),
                 hoja=TRAMITES[e.tramite]["hoja"], control=control, anexos=items, alertas=alertas, tarifa=_tarifa_producto(e))
        if not e.riesgo:
            p.faltan.append("Falta elegir el riesgo: de él depende qué numerales pide el formato y qué tarifa se usa.")
        if e.radica == "no_se":
            p.faltan.append("Falta saber quién radica (Tree a nombre del cliente o un tercero como apoderado): de eso depende el poder.")
    elif e.tramite == 5:
        p = _plan_modificaciones(e)
    else:
        p = _plan_otros(e)
    vis, ocultas = _orden_hojas(hojas_del_tramite(e))
    p.hojas_visibles, p.hojas_ocultas = vis, ocultas
    return p


def plan_a_filas(p: Plan) -> List[dict]:
    """Filas para una tabla o un Excel (una por anexo)."""
    est = {OBL: "Obligatorio", NA: "No aplica"}
    filas = []
    for a in p.anexos:
        if a.estado == COND:
            e_txt = "Condicional — aplica" if a.aplica else "Condicional — hoy no aplica" if a.aplica is False else "Condicional — por confirmar"
        else:
            e_txt = est[a.estado]
        filas.append({"N°": a.n if a.n is not None else "", "Documento": a.titulo, "Sigla": a.clave, "Artículo": a.art, "Estado": e_txt,
                      "Condición": a.condicion, "Nota": a.nota, "Grupo": a.grupo})
    return filas


def plan_a_excel(p: Plan) -> bytes:
    """Plan en un Excel sencillo (resumen + anexos + hojas del formulario)."""
    import xlsxwriter
    bio = io.BytesIO()
    wb = xlsxwriter.Workbook(bio, {"in_memory": True})
    f_t = wb.add_format({"bold": True, "font_size": 14, "font_color": "#0b1d3a"})
    f_h = wb.add_format({"bold": True, "bg_color": "#0b1d3a", "font_color": "#ffffff", "border": 1, "text_wrap": True, "valign": "top"})
    f_c = wb.add_format({"text_wrap": True, "valign": "top", "border": 1})
    f_ok = wb.add_format({"text_wrap": True, "valign": "top", "border": 1, "bg_color": "#dcfce7"})
    f_cond = wb.add_format({"text_wrap": True, "valign": "top", "border": 1, "bg_color": "#fef9c3"})
    f_no = wb.add_format({"text_wrap": True, "valign": "top", "border": 1, "bg_color": "#f1f5f9", "font_color": "#64748b"})
    f_b = wb.add_format({"bold": True})
    f_w = wb.add_format({"text_wrap": True, "valign": "top"})
    ws = wb.add_worksheet("Plan")
    ws.write(0, 0, f"Plan del trámite — {p.titulo}", f_t)
    ws.write(1, 0, f"Formulario {FM007_CODIGO} v{FM007_VERSION} ({FM007_EMISION}) · hoja: {p.hoja.strip()}")
    ws.write(2, 0, p.control)
    t = p.tarifa or {}
    ws.write(3, 0, "Tarifa: " + (f"código {t['codigo']}" if t.get("codigo") else "—") + (f" · exención microempresa {t['excepcion']}" if t.get("excepcion") else ""))
    fila = 5
    cab = ["N°", "Documento", "Sigla", "Artículo", "Estado", "Condición", "Nota (criterio de Tree)", "Grupo"]
    for j, c in enumerate(cab):
        ws.write(fila, j, c, f_h)
    for k, r in enumerate(plan_a_filas(p), start=fila + 1):
        fmt = f_ok if r["Estado"] == "Obligatorio" else f_no if r["Estado"] in ("No aplica", "Condicional — hoy no aplica") else f_cond
        for j, c in enumerate(["N°", "Documento", "Sigla", "Artículo", "Estado", "Condición", "Nota", "Grupo"]):
            ws.write(k, j, r[c], fmt if j == 4 else f_c)
    for j, w in enumerate([5, 48, 18, 16, 24, 60, 60, 30]):
        ws.set_column(j, j, w)
    ws.freeze_panes(fila + 1, 0)
    ws2 = wb.add_worksheet("Hojas del formulario")
    ws2.write(0, 0, "Hojas que quedan a la vista", f_b)
    for i, h in enumerate(p.hojas_visibles, start=1):
        ws2.write(i, 0, h.strip())
    base = len(p.hojas_visibles) + 2
    ws2.write(base, 0, "Hojas que se ocultan", f_b)
    for i, h in enumerate(p.hojas_ocultas, start=base + 1):
        ws2.write(i, 0, h.strip())
    ws2.set_column(0, 0, 50)
    ws3 = wb.add_worksheet("Alertas")
    ws3.write(0, 0, "Alertas y notas del formato", f_b)
    for i, a in enumerate(p.alertas, start=1):
        ws3.write(i, 0, a, f_w)
    ws3.set_column(0, 0, 120)
    wb.close()
    return bio.getvalue()


# ======================================================================================================
#  FM007 recortado (a nivel de XML; solo OCULTA hojas, nunca las borra: así no se rompen listas ni fórmulas)
# ======================================================================================================
MAX_BYTES_FM007 = 40 * 1024 * 1024
_RE_SHEET = re.compile(r"<sheet\b[^>]*?/>")
_RE_ATTR = re.compile(r'([\w:]+)="([^"]*)"')
_RE_SHEETVIEW = re.compile(r"<sheetView\b[^>]*>")
_RE_WBVIEW = re.compile(r"<workbookView\b[^>]*?/>")


class ErrorFM007(ValueError):
    pass


def _leer_zip(b: bytes) -> zipfile.ZipFile:
    if not b or len(b) > MAX_BYTES_FM007:
        raise ErrorFM007("El archivo está vacío o es demasiado grande para ser el formulario FM007.")
    try:
        z = zipfile.ZipFile(io.BytesIO(b))
    except zipfile.BadZipFile as ex:
        raise ErrorFM007("El archivo no es un Excel (.xlsx) válido.") from ex
    if "xl/workbook.xml" not in z.namelist():
        raise ErrorFM007("El archivo no tiene la estructura de un libro de Excel.")
    if sum(i.file_size for i in z.infolist()) > 400 * 1024 * 1024:
        raise ErrorFM007("El archivo descomprimido es demasiado grande.")
    return z


def _hojas_xml(wb_xml: str, rels_xml: str) -> List[dict]:
    rels = {}
    for m in re.finditer(r"<Relationship\b[^>]*?>", rels_xml):
        a = dict(_RE_ATTR.findall(m.group(0)))
        if "Id" in a and "Target" in a:
            rels[a["Id"]] = a["Target"]
    hojas = []
    for i, m in enumerate(_RE_SHEET.finditer(wb_xml)):
        a = dict(_RE_ATTR.findall(m.group(0)))
        tgt = rels.get(a.get("r:id", ""), "")
        parte = ("xl/" + tgt.lstrip("/")) if not tgt.startswith("/xl/") else tgt.lstrip("/")
        hojas.append({"indice": i, "nombre": html.unescape(a.get("name", "")), "estado": a.get("state", "visible"), "parte": parte, "xml": m.group(0), "span": m.span()})
    return hojas


def analizar_fm007(b: bytes) -> dict:
    """Lee el formulario subido: versión, hojas y su estado. Avisa si no parece el FM007 o si es de otra versión."""
    z = _leer_zip(b)
    wb = z.read("xl/workbook.xml").decode("utf-8", "replace")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
    hojas = _hojas_xml(wb, rels)
    ss = z.read("xl/sharedStrings.xml").decode("utf-8", "replace") if "xl/sharedStrings.xml" in z.namelist() else ""
    ver = re.search(r"Versi[oó]n\s*:?\s*(\d+)", ss)
    cod = re.search(r"C[oó]digo\s*:?\s*(ASS-RSA-FM\d+)", ss)
    emi = re.search(r"Fecha de Emisi[oó]n\s*:?\s*(\d{4}-\d{2}-\d{2})", ss)
    nombres = [h["nombre"] for h in hojas]
    esperadas = nombres_hojas()
    faltan = [h for h in esperadas if h not in nombres]
    avisos = []
    if not cod or cod.group(1) != FM007_CODIGO:
        avisos.append("No parece el formato ASS-RSA-FM007: revisa que sea el archivo correcto.")
    if ver and ver.group(1) != FM007_VERSION:
        avisos.append(f"Es la versión {ver.group(1)} del formato; el catálogo de la app es de la versión {FM007_VERSION}. Revisa los anexos antes de someter.")
    if faltan:
        avisos.append("Faltan hojas que el catálogo espera: " + ", ".join(h.strip() for h in faltan))
    return {"codigo": cod.group(1) if cod else None, "version": ver.group(1) if ver else None, "emision": emi.group(1) if emi else None,
            "hojas": [{"nombre": h["nombre"], "estado": h["estado"]} for h in hojas], "avisos": avisos, "ok": not faltan and bool(cod)}


def _resolver(nombre: str, hojas: List[dict]) -> str:
    n = _norm(nombre)
    for h in hojas:
        if h["nombre"] == nombre:
            return h["nombre"]
    cand = [h["nombre"] for h in hojas if _norm(h["nombre"]) == n or _norm(h["nombre"]).strip() == n.strip()]
    if len(cand) == 1:
        return cand[0]
    raise ErrorFM007(f"No encuentro la hoja «{nombre.strip()}» en el archivo.")


def recortar_fm007(b: bytes, visibles: List[str], activa: Optional[str] = None) -> Tuple[bytes, dict]:
    """Devuelve una copia del FM007 con solo las hojas pedidas a la vista (las demás quedan ocultas, no borradas).

    - Las hojas que el formato ya trae ocultas (LISTAS DESPLEGABLES PC y PROGRAMACION) no se tocan.
    - Deja una sola hoja seleccionada y visible para que Excel abra donde corresponde (y no en modo "grupo de hojas").
    - Todo lo demás del archivo (estilos, controles, comentarios, validaciones, fórmulas) queda byte a byte igual.
    """
    z = _leer_zip(b)
    wb = z.read("xl/workbook.xml").decode("utf-8")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    hojas = _hojas_xml(wb, rels)
    if not hojas:
        raise ErrorFM007("El libro no tiene hojas.")
    quiere = {_resolver(v, hojas) for v in visibles}
    quiere -= set(HOJAS_OCULTAS_ORIGEN)
    if not quiere:
        raise ErrorFM007("Hay que dejar al menos una hoja a la vista.")
    estado_final = {}
    for h in hojas:
        if h["nombre"] in HOJAS_OCULTAS_ORIGEN:
            estado_final[h["nombre"]] = h["estado"] if h["estado"] != "visible" else "hidden"
        else:
            estado_final[h["nombre"]] = "visible" if h["nombre"] in quiere else "hidden"
    visibles_ord = [h for h in hojas if estado_final[h["nombre"]] == "visible"]
    act = _resolver(activa, hojas) if activa else (HOJA_BASICA if HOJA_BASICA in quiere else visibles_ord[0]["nombre"])
    if estado_final[act] != "visible":
        raise ErrorFM007("La hoja activa tiene que ser una de las que quedan a la vista.")
    idx_act = next(h["indice"] for h in hojas if h["nombre"] == act)
    idx_primera = visibles_ord[0]["indice"]

    # --- workbook.xml: estado de cada hoja + hoja activa + primera hoja de la barra ---
    nuevo = []
    ult = 0
    for h in hojas:
        ini, fin = h["span"]
        nuevo.append(wb[ult:ini])
        attrs = _RE_ATTR.findall(h["xml"])
        d = [(k, v) for k, v in attrs if k != "state"]
        if estado_final[h["nombre"]] != "visible":
            pos = next((i for i, (k, _) in enumerate(d) if k == "r:id"), len(d))
            d.insert(pos, ("state", estado_final[h["nombre"]]))
        nuevo.append("<sheet " + " ".join(f'{k}="{v}"' for k, v in d) + "/>")
        ult = fin
    nuevo.append(wb[ult:])
    wb2 = "".join(nuevo)

    def _bv(m):
        t = m.group(0)
        for atr, val in (("firstSheet", idx_primera), ("activeTab", idx_act)):
            if re.search(rf'\b{atr}="\d+"', t):
                t = re.sub(rf'\b{atr}="\d+"', f'{atr}="{val}"', t)
            else:
                t = t[:-2].rstrip() + f' {atr}="{val}"/>'
        return t
    wb2, n_bv = _RE_WBVIEW.subn(_bv, wb2, count=1)
    if n_bv == 0:  # el libro no traía bookViews: se agrega uno mínimo
        wb2 = wb2.replace("<sheets>", f'<bookViews><workbookView firstSheet="{idx_primera}" activeTab="{idx_act}"/></bookViews><sheets>', 1)

    # --- cada hoja: solo la activa lleva tabSelected ---
    cambios = {"xl/workbook.xml": wb2.encode("utf-8")}
    for h in hojas:
        parte = h["parte"]
        if parte not in z.namelist():
            raise ErrorFM007(f"Falta la parte {parte} del libro.")
        x = z.read(parte).decode("utf-8")
        m = _RE_SHEETVIEW.search(x)
        if not m:
            continue
        tag = m.group(0)
        tag2 = re.sub(r'\s+tabSelected="[01]"', "", tag)
        if h["nombre"] == act:
            tag2 = tag2.replace("<sheetView", '<sheetView tabSelected="1"', 1)
        if tag2 != tag:
            cambios[parte] = (x[:m.start()] + tag2 + x[m.end():]).encode("utf-8")

    # --- escribir el nuevo zip (mismo orden, mismas fechas, mismo método de compresión) ---
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for info in z.infolist():
            data = cambios.get(info.filename, None)
            if data is None:
                data = z.read(info.filename)
            zi = zipfile.ZipInfo(info.filename, info.date_time)
            zi.compress_type = info.compress_type
            zi.external_attr = info.external_attr
            zi.create_system = info.create_system
            zo.writestr(zi, data)
    res = out.getvalue()
    info = {"visibles": [h["nombre"] for h in visibles_ord], "ocultas": [h["nombre"] for h in hojas if estado_final[h["nombre"]] != "visible"],
            "activa": act, "partes_modificadas": sorted(cambios)}
    verificar_recorte(res, info["visibles"], act, info["partes_modificadas"])
    return res, info


def verificar_recorte(b: bytes, visibles: List[str], activa: str, partes: Optional[List[str]] = None) -> None:
    """Comprobaciones de que el archivo recortado quedó bien formado. Lanza ErrorFM007 si algo no cuadra."""
    from xml.dom import minidom
    import xml.etree.ElementTree as ET
    z = _leer_zip(b)
    if z.testzip() is not None:
        raise ErrorFM007("El archivo recortado quedó dañado.")
    wb = z.read("xl/workbook.xml").decode("utf-8")
    minidom.parseString(wb.encode("utf-8"))
    for parte in (partes or []):
        try:
            ET.fromstring(z.read(parte))
        except ET.ParseError as ex:
            raise ErrorFM007(f"La parte {parte} quedó mal formada: {ex}") from ex
    hojas = _hojas_xml(wb, z.read("xl/_rels/workbook.xml.rels").decode("utf-8"))
    vis = [h["nombre"] for h in hojas if h["estado"] == "visible"]
    if sorted(vis) != sorted(set(visibles) - set(HOJAS_OCULTAS_ORIGEN)):
        raise ErrorFM007(f"Las hojas a la vista no coinciden con lo pedido: {vis}")
    m = _RE_WBVIEW.search(wb)
    ac = int(re.search(r'activeTab="(\d+)"', m.group(0)).group(1)) if m and re.search(r'activeTab="(\d+)"', m.group(0)) else 0
    if hojas[ac]["nombre"] != activa or hojas[ac]["estado"] != "visible":
        raise ErrorFM007("La hoja activa quedó oculta o mal apuntada.")
    selec = []
    for h in hojas:
        x = z.read(h["parte"]).decode("utf-8")
        mm = _RE_SHEETVIEW.search(x)
        if mm and 'tabSelected="1"' in mm.group(0):
            selec.append(h["nombre"])
    if selec != [activa]:
        raise ErrorFM007(f"Debe haber exactamente una hoja seleccionada ({activa}); hay: {selec}")
    for h in hojas:
        if h["nombre"] in HOJAS_OCULTAS_ORIGEN and h["estado"] == "visible":
            raise ErrorFM007(f"La hoja «{h['nombre']}» tenía que seguir oculta.")

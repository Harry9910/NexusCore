# -*- coding: utf-8 -*-
"""
nexus_someter_ui.py — «📁 Creación de Dossier», paso a paso (Streamlit).

    render(ctx)    El recorrido que sigue Tree en cada registro nuevo, con tres agentes (Armador, Idiomas y traducción oficial, Auditor de SOMETER):
        ① Trámite        qué trámite es y qué se sabe del producto (el plan de documentos que pide el formulario)
        ② Documentos     subes todo lo que tienes; el Armador reconoce a qué ítem pertenece cada uno (también los escaneados, con OCR)
        ③ Estado         qué falta; cuando ya está todo y solo faltan las traducciones lo dice; baja la carpeta DOSSIER en un ZIP
        ④ Traducciones   subes las traducciones (las haces tú); se emparejan con su original y se revisa que la del CVL sea oficial
        ⑤ SOMETER        arma el DOSSIER foliado y la carpeta SOMETER (un PDF por ítem) en un ZIP
        ⑥ Auditor        relee SOMETER como lo recibiría la Oficina Virtual y dice si está listo para radicar

`ctx` (lo entrega app.py):
    usuario          nombre de quien trabaja
    tramite          1 = registro nuevo de dispositivo médico · 3 = registro/permiso nuevo de equipo biomédico
    mesa             el ctx de la Mesa de trámite (obtener_o_crear_hoja, es_admin…): sirve para cargar los interruptores de los agentes
    registrar_log    (opcional) función (usuario, texto, cantidad) que anota lo que se hizo

Nada de esto usa IA: reconocer, detectar idiomas, armar y auditar son reglas. No llena el formulario ni escribe en él (el FOLIO lo copias tú del plan de folios).

Modo PC (si la app corre en un PC con acceso a las carpetas: ver nexus_espacio.modo_pc): el trámite vive en una carpeta (NEXUSCORE → Registros → cliente → año → trámite). Lo que subes
se guarda tal cual en RECIBIDOS y se lee de ahí; DOSSIER se organiza solo con los nombres de Tree; «Armar» deja el dossier foliado y SOMETER en la carpeta, por versiones; al volver a
abrir el trámite sigue donde lo dejaste. En línea (la nube) nada de esto aplica y todo funciona como antes.
"""
from __future__ import annotations

VERSION = "1.0"

import hashlib
import io
import re
import time
import zipfile
from typing import Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

import nexus_agentes as na
import nexus_auditor as nau
import nexus_cvl as ncv
import nexus_espacio as ne
import nexus_espacio_ui as nue
import nexus_idioma as ni
import nexus_mesa_ui as mui
import nexus_someter as ns
import nexus_tramite as nt
import nexus_trad as ntr

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP_MIME = "application/zip"
PASOS = ["① Trámite", "② Documentos", "③ Estado y DOSSIER", "④ Traducciones", "⑤ SOMETER", "⑥ Auditor"]
ITEM_CVL = nau.ITEM_CVL
PESO_VEREDICTO = {ncv.NO_SIRVE: 3, ncv.REVISAR: 2, ncv.SIRVE: 1}
CLAVES_CON_TRADUCTOR_OFICIAL = {"CVL": True, "ERL": False, "PODER": False}      # clave del ítem -> ¿se exige constancia (NO SIRVE si falta)? o solo «por revisar»
MAX_OCR_TRADUCCION = 16
EXT_SUBIBLES = ("pdf", "jpg", "jpeg", "png", "xlsx", "xlsm")
CARPETAS_AJENAS = ("SOMETER", "BORRADORES", "VARIOS", "__MACOSX")        # de una carpeta DOSSIER en ZIP solo se toman los documentos sueltos
MAX_ZIP_MB = 600
MAX_ZIP_ARCHIVOS = 300

CSS = """<style>
.ns-banner{display:flex;align-items:center;gap:14px;border-radius:12px;padding:12px 16px;margin:6px 0 10px 0;border:1px solid}
.ns-banner .ico{font-size:30px;line-height:1}
.ns-banner b{font-size:16px}.ns-banner small{display:block;font-size:13px;margin-top:2px}
.ns-verde{background:#f0fdf4;border-color:#86efac;color:#14532d}
.ns-azul{background:#eff6ff;border-color:#93c5fd;color:#1e3a8a}
.ns-ambar{background:#fffbeb;border-color:#fcd34d;color:#78350f}
.ns-rojo{background:#fef2f2;border-color:#fca5a5;color:#7f1d1d}
.ns-hallazgo{border-left:4px solid #cbd5e1;padding:4px 10px;margin:6px 0;background:#f8fafc;border-radius:0 8px 8px 0}
.ns-hallazgo.mal{border-color:#dc2626;background:#fef2f2}.ns-hallazgo.rev{border-color:#f59e0b;background:#fffbeb}.ns-hallazgo.ok{border-color:#16a34a;background:#f0fdf4}
.ns-hallazgo b{font-size:14px}.ns-hallazgo small{display:block;color:#475569;font-size:13px}
</style>"""


# =============================================================================================
#  Estado de la pantalla
# =============================================================================================
def _S() -> dict:
    """Todo lo que se va juntando en el recorrido (vive en la sesión; los archivos no se guardan en ningún otro lado)."""
    ss = st.session_state
    S = ss.get("nsui")
    if not isinstance(S, dict):
        S = ss["nsui"] = {}
    for k, v in (("archivos", {}), ("an", {}), ("asigs", []), ("form_xlsx", None), ("form_pdf", None), ("up_n", 0), ("tr_n", 0), ("g", {}), ("textos", {}), ("firma", {}),
                 ("zip1", {}), ("someter", None), ("zip_full", b""), ("zip_someter", b""), ("auditoria", None), ("aud_n", 0), ("aud_imagenes", {}), ("aud_armada", False),
                 ("corrida_armador", ""), ("corrida_auditor", ""), ("png", {}), ("corridas_trad", []), ("res_trad", {}), ("firma_form", {}), ("veredictos_guardados", {}),
                 ("veredictos_vivos", {}), ("_form_subido", {}), ("firma_manuales", {})):
        S.setdefault(k, v)
    return S


def _p(fn, clave: str, defecto, *args, **kw):
    """Un widget cuyo valor sobrevive a ir a otra pantalla y volver (Streamlit borra el estado de los widgets que no se dibujan)."""
    ss = st.session_state
    g = _S()["g"]
    key = f"nsui_w_{clave}"
    if key not in ss:
        ss[key] = g.get(clave, defecto)
    v = fn(*args, key=key, **kw)
    g[clave] = v
    return v


def _esc(t) -> str:
    return mui._esc(t)


def _tabla(filas) -> "pd.DataFrame":
    """Un DataFrame para mostrar: las columnas que mezclan números y texto (por ejemplo, páginas con «—» donde no hay) pasan a texto, para que Streamlit no tenga que arreglarlas."""
    df = pd.DataFrame(filas)
    for c in df.columns:
        tipos = {type(v) for v in df[c] if v is not None}
        if len(tipos) > 1 and str in tipos:
            df[c] = df[c].map(lambda v: "" if v is None else str(v))
    return df


def _md(t) -> str:
    return str(t if t is not None else "").replace("$", "\\$")


def _banner(clase: str, icono: str, titulo: str, detalle: str = ""):
    st.markdown(f"<div class='ns-banner {clase}'><div class='ico'>{icono}</div><div><b>{_esc(titulo)}</b>" + (f"<small>{_esc(detalle)}</small>" if detalle else "") + "</div></div>",
                unsafe_allow_html=True)


def _exigir(S: dict) -> bool:
    """¿Se exige que cada documento esté revisado? Lo último que eligió la persona (el widget está en el paso ③ y se dibuja después de que se necesita)."""
    return bool(st.session_state.get("nsui_w_exigir", S["g"].get("exigir", True)))


def _firma_estado(S: dict, extra: str = "") -> str:
    """Un sello de lo que hay y cómo está asignado: si cambia, lo que se armó antes ya no vale."""
    h = hashlib.sha256()
    for a in S["asigs"]:
        h.update(repr((a.id, a.clave, a.letra, a.base, a.idioma, a.bilingue, a.rol, a.par, a.no_traducir, a.incluir, a.orden, a.subtipo)).encode("utf-8"))
    for k in ("form_xlsx", "form_pdf"):
        v = S.get(k)
        h.update(repr((k, v[0], ns.hash_corto(v[1])) if v else (k, None)).encode("utf-8"))
    h.update(extra.encode("utf-8"))
    return h.hexdigest()[:16]


def _veredictos(S: dict) -> Dict[str, str]:
    """Lo que dijeron los agentes de documento de la Mesa de trámite sobre estos mismos archivos (se reconocen por su contenido). Si hay varios, el peor."""
    ss = st.session_state
    por_contenido: Dict[str, List[str]] = {}                              # el mismo archivo puesto en dos ítems tiene dos identificadores, pero un solo contenido
    for i in S["an"]:
        por_contenido.setdefault(ns.id_base(i), []).append(i)
    res: Dict[str, str] = {}
    for k in list(ss.keys()):
        if not (isinstance(k, str) and k.startswith("mesa_")):
            continue
        v = ss.get(k)
        if not isinstance(v, dict):
            continue
        for h, reg in v.items():
            if h in por_contenido and isinstance(reg, dict) and reg.get("veredicto"):
                ver = str(reg["veredicto"]).upper()
                for i in por_contenido[h]:
                    if PESO_VEREDICTO.get(ver, 0) > PESO_VEREDICTO.get(res.get(i, ""), 0):
                        res[i] = ver
    if S.get("_carpeta"):                                               # modo PC: lo que dijeron antes (en otra sesión) sigue valiendo para el mismo contenido
        S["veredictos_vivos"] = dict(res)
        for i, v in (S.get("veredictos_guardados") or {}).items():
            if i in S["an"] and i not in res:
                res[i] = v
    return res


def _registrar(ctx: dict, texto: str, n: int = 0):
    f = ctx.get("registrar_log")
    if f:
        try:
            f(ctx.get("usuario", ""), texto, n)
        except Exception:                                                # noqa: BLE001 — el historial es un extra: nunca debe tumbar la pantalla
            pass


def _png_pagina(S: dict, pdf: bytes, n: int, clave: str = "") -> Optional[bytes]:
    """La página n (desde 1) de un PDF como PNG, para que la persona mire la firma y el sello."""
    k = f"{clave or ns.hash_corto(pdf)}|{n}"
    if k in S["png"]:
        return S["png"][k]
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(pdf)
        try:
            pag = doc[n - 1]
            ancho, alto = pag.get_size()
            img = pag.render(scale=min(2.0, 1400.0 / max(ancho, alto, 1.0))).to_pil().convert("RGB")
            pag.close()
        finally:
            try:
                doc.close()
            except Exception:                                            # noqa: BLE001
                pass
        out = io.BytesIO()
        img.save(out, format="PNG")
        S["png"][k] = out.getvalue()
        return S["png"][k]
    except Exception:                                                    # noqa: BLE001
        return None


# =============================================================================================
#  Opciones de ítem
# =============================================================================================
def _opciones_item(plan: "nt.Plan") -> List[Tuple[str, str, str]]:
    """(etiqueta, clave del ítem, subtipo) de cada lugar donde puede ir un documento."""
    ops: List[Tuple[str, str, str]] = [("— sin asignar —", "", "")]
    for it in plan.anexos:
        if it.n is None:
            continue
        txt = f"{it.n}. {it.titulo}"
        if it.clave == "FORMULARIO":
            txt += " (va aparte: el Excel y el PDF se suben arriba)"
        elif it.clave == "PAGO":
            txt += " (queda en el DOSSIER; no va en SOMETER)"
        elif it.estado == nt.NA or (it.estado == nt.COND and it.aplica is False):
            txt += " (no aplica hoy)"
        ops.append((txt[:96], it.clave, ""))
        if it.clave == "ERL":
            for k in ("carta_contador", "cedula", "tarjeta_profesional"):
                ops.append((f"{it.n}. Exención de tarifa — {ns.EXENCION_TIPOS[k]}", ns.SIGLA_EXENCION, k))
    ops.append(("0. Cesión de tarifa (va tal cual a SOMETER)", ns.SIGLA_CESION, ""))
    if any(it.clave == ns.SIGLA_MANUALES for it in plan.anexos):
        ops.append(("0. Declaración de manuales (suelta: la pide el portal; va tal cual a SOMETER)", ns.SIGLA_MANUALES, ""))
    return ops


def _indice_item(ops: List[Tuple[str, str, str]], a: "ns.Asignacion") -> int:
    for i, (_, clave, sub) in enumerate(ops):
        if clave == a.clave and (sub == (a.subtipo if a.clave == ns.SIGLA_EXENCION else "")):
            return i
    return 0


# =============================================================================================
#  Incorporar archivos
# =============================================================================================
def _actualizar(S: dict, plan: "nt.Plan"):
    """Vuelve a emparejar originales y traducciones por su contenido (respeta lo que la persona fijó a mano) y guarda los avisos."""
    S["avisos_par"] = ns.emparejar(plan, S["asigs"], S["an"])


def _extension(nombre: str) -> str:
    return nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""


def _archivos_de_zip(nombre: str, datos: bytes, avisos: List[str]) -> List[Tuple[str, bytes]]:
    """Los documentos sueltos de una carpeta DOSSIER subida en ZIP (PDF, imágenes y Excel). Se saltan SOMETER, BORRADORES y VARIOS, el dossier ya foliado y el plan de folios."""
    salida: List[Tuple[str, bytes]] = []
    try:
        z = zipfile.ZipFile(io.BytesIO(datos))
    except Exception:                                                    # noqa: BLE001
        avisos.append(f"No pude abrir «{nombre}» como ZIP.")
        return salida
    total, omitidos = 0, 0
    for info in z.infolist():
        if info.is_dir():
            continue
        partes = [p for p in info.filename.replace("\\", "/").split("/") if p]
        if not partes or any(p.upper() in CARPETAS_AJENAS for p in partes[:-1]):
            continue
        base = partes[-1]
        if base.startswith(".") or base.startswith("~$") or _extension(base) not in EXT_SUBIBLES:
            continue
        mayus = ns._sin_tildes(base).upper()
        if "FOLIADO" in mayus or mayus.startswith("PLAN DE FOLIOS") or mayus.startswith("PLAN_DE_FOLIOS"):
            continue
        total += info.file_size
        if total > MAX_ZIP_MB * 1024 * 1024 or len(salida) >= MAX_ZIP_ARCHIVOS:
            omitidos += 1
            continue
        try:
            salida.append((base, z.read(info)))
        except Exception:                                                # noqa: BLE001
            avisos.append(f"No pude leer «{base}» dentro de «{nombre}».")
    if omitidos:
        avisos.append(f"«{nombre}» trae demasiado (más de {MAX_ZIP_MB} MB o {MAX_ZIP_ARCHIVOS} archivos): dejé {omitidos} archivo(s) fuera. Súbelos aparte.")
    if not salida and not omitidos:
        avisos.append(f"«{nombre}» no trae documentos sueltos (PDF, fotos o Excel) fuera de SOMETER, BORRADORES y VARIOS.")
    return salida


def _es_excel_del_formulario(nombre: str) -> bool:
    n = ns._sin_tildes(nombre).upper()
    return any(k in n for k in ("FORMULARIO", "FM007", "FORMATO", "RSN"))


def _fijar_formulario(S: dict, tipo: str, nombre: str, datos: bytes, rel: Optional[str] = None) -> Tuple[str, bytes]:
    """El formulario como (nombre, contenido) para la pantalla. En el modo PC además queda en la carpeta del trámite: el que se sube, tal cual en RECIBIDOS y con una copia de
    trabajo en DOSSIER (que la persona puede editar en Excel: la pantalla la vuelve a leer)."""
    c = S.get("_carpeta")
    if not c:
        return (nombre, datos)
    producto = str(st.session_state.get("nsui_w_producto", S["g"].get("producto", "")) or "").strip()
    ne.fijar_formulario(c["tramite"], c["estado"], tipo, nombre, datos, rel=rel, producto=producto)
    S["_form_vistos"][tipo] = ne.firma_formulario(c["tramite"], c["estado"], tipo)
    return ne.leer_formulario(c["tramite"], c["estado"], tipo) or (nombre, datos)


def _subir_formulario(S: dict, tipo: str, f) -> None:
    """El Excel o el PDF del formulario que la persona subió en el cargador. En el modo PC solo se guarda una vez (el cargador conserva el archivo en cada vuelta)."""
    clave = "form_xlsx" if tipo == "xlsx" else "form_pdf"
    datos = f.getvalue()
    if not S.get("_carpeta"):
        S[clave] = (f.name, datos)
        return
    sello = (f.name, ns.hash_corto(datos))
    if S["_form_subido"].get(tipo) != sello:
        S["_form_subido"][tipo] = sello
        S[clave] = _fijar_formulario(S, tipo, f.name, datos)
        S["auditoria"] = None


def _incorporar(S: dict, plan: "nt.Plan", subidos, como: str) -> List[str]:
    """Lee los archivos nuevos y los suma al trámite. `como`: «documento» o «traduccion». Devuelve los avisos para la persona.
    Los ZIP (la carpeta DOSSIER) se abren y se toman sus documentos sueltos. En el modo PC lo subido se guarda tal cual en RECIBIDOS y se lee de ahí."""
    if S.get("_carpeta"):
        return _incorporar_en_carpeta(S, plan, subidos, como)
    avisos: List[str] = []
    entradas: List[Tuple[str, bytes, Optional[str], str]] = []
    for f in subidos:
        if _extension(f.name) == "zip":
            entradas.extend((n, d, None, como) for n, d in _archivos_de_zip(f.name, f.getvalue(), avisos))
        else:
            entradas.append((f.name, f.getvalue(), None, como))
    _procesar(S, plan, entradas, avisos)
    return avisos


def _incorporar_en_carpeta(S: dict, plan: "nt.Plan", subidos, como: str) -> List[str]:
    """Modo PC: lo que se sube se guarda tal cual en RECIBIDOS (las traducciones, en RECIBIDOS/TRADUCCIONES) y se lee igual que lo que la persona deja a mano en la carpeta."""
    c = S["_carpeta"]
    avisos: List[str] = []
    sub = ne.SUB_TRADUCCIONES if como == "traduccion" else ""
    for f in subidos:
        try:
            ne.guardar_subido(c["tramite"], c["estado"], f.name, f.getvalue(), sub=sub, avisos=avisos)
        except OSError as ex:
            avisos.append(f"No pude guardar «{f.name}» en la carpeta del trámite ({ex}). ¿Está llena, protegida o sin conexión?")
    return avisos + _leer_lo_nuevo(S, plan)


def _leer_lo_nuevo(S: dict, plan: "nt.Plan") -> List[str]:
    """Modo PC: lee lo que haya nuevo o cambiado en la carpeta del trámite (RECIBIDOS y lo suelto en DOSSIER). Los ZIP se abren en una subcarpeta de RECIBIDOS."""
    c = S["_carpeta"]
    t, estado = c["tramite"], c["estado"]
    avisos: List[str] = []
    nuevos = ne.detectar_nuevos(t, estado)
    zips = [x for x in nuevos if x["zip"]]
    for x in zips:
        ne.expandir_zip(t, estado, x["rel"], avisos)
    if zips:
        nuevos = ne.detectar_nuevos(t, estado)
    nuevos = [x for x in nuevos if not x["zip"]]
    previas: Dict[str, Optional["ns.Asignacion"]] = {}
    for x in nuevos:                                                    # uno que ya estaba y cambió de contenido: sale el anterior y se lee el nuevo
        viejo = (estado["recibidos"].get(x["rel"]) or {}).get("id") if x["cambio"] else ""
        if viejo and viejo in S["an"]:
            previas[x["rel"]] = next((a for a in S["asigs"] if a.id == viejo), None)
            _quitar(S, viejo)
            avisos.append(f"«{x['nombre']}» cambió en la carpeta: lo leí otra vez (su revisión se borra).")
    entradas: List[Tuple[str, bytes, Optional[str], str]] = []
    for x in nuevos:
        try:
            datos = ne.leer_archivo(t, x["rel"])
        except (OSError, ne.ErrorEspacio) as ex:
            avisos.append(f"No pude leer «{x['nombre']}» ({ex}). ¿Está abierto en otro programa? Cuando lo cierres, busca de nuevo.")
            continue
        entradas.append((x["nombre"], datos, x["rel"], "traduccion" if ne.es_traduccion_subida(x["rel"]) else "documento"))
    if entradas:
        _procesar(S, plan, entradas, avisos)
    for rel, previa in previas.items():                                # si la persona había corregido a mano a qué ítem iba, se conserva
        nuevo_id = (estado["recibidos"].get(rel) or {}).get("id")
        a = next((x for x in S["asigs"] if x.id == nuevo_id), None)
        if a is not None and previa is not None and previa.origen == "manual":
            for k in ("clave", "subtipo", "letra", "base", "rol", "rol_manual", "idioma", "bilingue", "no_traducir", "incluir"):
                setattr(a, k, getattr(previa, k))
            a.origen, a.confianza, a.razon = previa.origen, previa.confianza, previa.razon
    S["_nuevos"] = []
    c["escaneo"] = time.time()
    return avisos


def _restaurar(S: dict, plan: "nt.Plan", rel: str) -> List[str]:
    """Modo PC: vuelve a incluir un documento que se había quitado (su archivo sigue en RECIBIDOS)."""
    c = S["_carpeta"]
    reg = c["estado"]["recibidos"][rel]
    d = c["analisis"].get(reg.get("id"))
    if not d:                                                           # no quedó guardado lo que se leyó: se lee otra vez como si fuera nuevo
        c["estado"]["recibidos"].pop(rel, None)
        return _leer_lo_nuevo(S, plan)
    id_ = S["archivos"].restaurar(rel)
    an = ne.analisis_de_dict(d)
    S["an"][id_] = an
    S["asigs"].append(ns.nueva_asignacion(an, ns.reconocer(an, plan)))
    _actualizar(S, plan)
    return [f"«{an.nombre}» volvió al trámite."]


def _procesar(S: dict, plan: "nt.Plan", entradas, avisos: List[str]) -> None:
    """Lee los archivos y los suma al trámite. `entradas`: [(nombre, contenido, ruta dentro de la carpeta del trámite o None, «documento» | «traduccion»)]."""
    c = S.get("_carpeta")
    excels = [x for x in entradas if _extension(x[0]) in ns.EXT_EXCEL]
    if excels:
        del_formulario = [x for x in excels if _es_excel_del_formulario(x[0])] or (excels if len(excels) == 1 else [])
        if del_formulario:
            S["form_xlsx"] = _fijar_formulario(S, "xlsx", del_formulario[0][0], del_formulario[0][1], del_formulario[0][2])
            avisos.append(f"«{del_formulario[0][0]}» quedó como el Excel del formulario (no va a ningún ítem).")
        otros = [x for x in excels if not del_formulario or x[0] != del_formulario[0][0]]
        if otros:
            avisos.append("Dejé fuera estos Excel (no parecen el formulario): " + ", ".join(f"«{x[0]}»" for x in otros) + ". Si alguno es el formulario, súbelo en «📄 Formulario único».")
            if c:                                                       # visto: no se vuelve a avisar de él cada vez
                for nombre_o, datos_o, rel_o, _ in otros:
                    if rel_o:
                        ne.anotar_sin_id(c["estado"], rel_o, c["tramite"].abs(rel_o), "Excel que no es el formulario", ns.hash_corto(datos_o))
    docs = [x for x in entradas if _extension(x[0]) not in ns.EXT_EXCEL]
    admitidos, avisos_repetidos = ns.separar_repetidos([(x[0], x[1]) for x in docs], [(S["an"][i].nombre, ns.id_base(i)) for i in S["an"]])
    avisos.extend(avisos_repetidos)
    entran = []                                                         # los que entran, con de dónde vienen (los repetidos se anotan en la carpeta para no avisar otra vez)
    k = 0
    for x in docs:
        if k < len(admitidos) and admitidos[k][0] == x[0] and admitidos[k][1] is x[1]:
            entran.append(x)
            k += 1
        elif c and x[2]:
            ne.anotar_sin_id(c["estado"], x[2], c["tramite"].abs(x[2]), "repetido", ns.hash_corto(x[1]))
    crudos = [x[1] for x in entran]
    nuevos, avisos_pdf = ns.normalizar_pdfs([(x[0], x[1]) for x in entran])
    avisos.extend(avisos_pdf)
    if nuevos:
        barra = st.progress(0.0, text="Leyendo los documentos…")

        def avance(k, n, nombre):
            barra.progress(min(k / max(n, 1), 1.0) * 0.9, text=f"Leyendo {k} de {n}: {nombre}")

        with st.spinner("Leyendo los documentos (los escaneados se pasan por OCR para saber qué dicen)…"):
            analisis = ns.analizar_archivos(nuevos, usar_ocr=True, progreso=avance, ids_usados=set(S["an"]))
        barra.empty()
        for (nombre, datos), an, x, crudo in zip(nuevos, analisis, entran, crudos):
            rel, como_ = x[2], x[3]
            if an.error:
                avisos.append(f"«{nombre}» no se pudo leer: {an.error}")
                if c and rel:
                    ne.anotar_sin_id(c["estado"], rel, c["tramite"].abs(rel), f"no se pudo leer: {an.error}", ns.hash_corto(crudo))
                continue
            a = ns.nueva_asignacion(an, ns.reconocer(an, plan))
            if como_ == "traduccion":
                a.rol, a.rol_manual = "traduccion", True
            elif a.clave == "FORMULARIO" and an.ext in ns.EXT_PDF:
                S["form_pdf"] = _fijar_formulario(S, "pdf", nombre, datos, rel)
                avisos.append(f"«{nombre}» quedó como el formulario firmado (PDF): va como ítem 1 de SOMETER.")
                continue
            if c:
                S["archivos"].agregar(an.id, nombre, datos, crudo=crudo, rel=rel)
            else:
                S["archivos"][an.id] = datos
            S["an"][an.id] = an
            S["asigs"].append(a)
            if a.conflicto:
                avisos.append(f"«{nombre}»: {a.conflicto}")
            elif a.clave and a.confianza == "baja":
                avisos.append(f"«{nombre}»: no estoy seguro de a qué ítem va (lo puse en «{a.clave}»): revísalo.")
            elif not a.clave:
                avisos.append(f"«{nombre}»: no pude saber a qué ítem pertenece. Asígnalo en «✏️ Corregir un documento».")
    _actualizar(S, plan)


def _quitar(S: dict, id_: str):
    S["asigs"] = [a for a in S["asigs"] if a.id != id_]
    S["an"].pop(id_, None)
    S["archivos"].pop(id_, None)                                         # en el modo PC solo lo marca como quitado: el archivo sigue en RECIBIDOS
    S["textos"].pop(id_, None)
    S["firma"].pop(id_, None)
    for a in S["asigs"]:                                                  # una traducción cuyo original se quitó queda sin par
        if a.par == id_:
            a.par, a.par_manual = "", False


# =============================================================================================
#  ① Trámite
# =============================================================================================
def _paso_tramite(ctx: dict, tramite: int) -> Tuple["nt.Plan", dict]:
    ss = st.session_state
    es_dm = tramite == 1
    st.markdown(f"##### {nt.NOMBRE_CORTO[tramite]}")
    st.caption("Con esto la mesa y el agente de riesgo deciden qué documentos pide el formulario. Lo que no sepas déjalo en «No sé todavía»: queda «por confirmar» y no se supone.")
    c1, c2, c3 = st.columns(3)
    with c1:
        riesgo = _p(st.selectbox, "riesgo", "", "Riesgo del producto", options=["", "I", "IIA", "IIB", "III"], format_func=lambda x: "Aún no lo sé" if not x else nt.ETIQUETA_RIESGO[x])
    with c2:
        modalidad = _p(st.selectbox, "modalidad", nt.MODALIDAD_DEFECTO, "Modalidad del registro", options=nt.MODALIDADES,
                       help="Define si es un producto importado (CVL, autorización del fabricante, historial comercial) o de fabricación nacional.")
    with c3:
        titular = _p(st.selectbox, "titular", "no_se", "Titular del registro", options=["no_se", "nacional", "extranjero"],
                     format_func={"no_se": "No sé todavía", "nacional": "Colombiano", "extranjero": "Extranjero"}.get,
                     help="Con titular colombiano basta la cámara de comercio; con extranjero piden más.")
    c4, c5, c6 = st.columns(3)
    with c4:
        radica = _p(st.selectbox, "radica", "no_se", "¿Quién presenta la solicitud?", options=["no_se", "tree", "apoderado"],
                    format_func={"no_se": "No sé todavía", "tree": "Tree, a nombre del cliente", "apoderado": "Un tercero, como apoderado"}.get,
                    help="El poder solo se pide si un tercero presenta la solicitud como apoderado.")
    with c5:
        if es_dm:
            implantable = _p(st.selectbox, "implantable", "no_se", "¿Es un dispositivo implantable?", options=["no_se", "si", "no"], format_func=mui._TRI.get,
                             help="Permanece más de 30 días en el cuerpo. Si es riesgo IIb o III lleva tarjeta implantable.")
        else:
            implantable = "no_se"
    with c6:
        exencion = _p(st.checkbox, "exencion", False, "Exención de tarifa por microempresa (Ley 2069 de 2020)")
    entrada = nt.Entrada(tramite=tramite, riesgo=riesgo, modalidad=modalidad, titular=titular, radica=radica, implantable=implantable, exencion_micro=bool(exencion))
    plan, avisos = na.construir_plan_con_agentes(ss, entrada)
    for a in avisos:
        st.warning(a)
    for f in plan.faltan:
        st.warning(f)
    pide = [a for a in plan.anexos if a.n is not None and a.se_pide]
    st.markdown(f"<p style='color:#475569'>Hoja del formulario: <b>{_esc(plan.hoja.strip())}</b> · <b>{len(pide)}</b> ítems se piden"
                f" (los condicionales por confirmar cuentan aquí hasta que lo definas).</p>", unsafe_allow_html=True)
    with st.expander("📋 Ver los documentos que pide este trámite (con su condición)", expanded=False):
        st.markdown(mui._tabla_plan_html(plan, False), unsafe_allow_html=True)
    datos = mui._datos_tramite()
    return plan, datos


# =============================================================================================
#  ② Documentos
# =============================================================================================
def _cb_marcar(ids_key: str):
    ss = st.session_state
    S = _S()
    elegidos = set(ss.get(ids_key) or [])
    for a in S["asigs"]:
        if a.id in elegidos:
            a.revisado = True
    ss[ids_key] = []


def _cb_marcar_todos(veredictos: Dict[str, str]):
    S = _S()
    for a in S["asigs"]:
        if a.incluir and a.rol != "traduccion" and ns.veredicto_de(a, veredictos) != ncv.NO_SIRVE:
            a.revisado = True


def _panel_nuevos(S: dict, plan: "nt.Plan") -> None:
    """Modo PC: avisa si hay archivos nuevos (o que cambiaron) en la carpeta del trámite y los lee cuando la persona lo pide."""
    nue.buscar_nuevos(S)
    nuevos = S.get("_nuevos") or []
    if not nuevos:
        if nue.una_vez(S, "_buscado", False):
            st.success("No hay archivos nuevos: todo lo que hay en la carpeta ya lo leí.")
        return
    nombres = ", ".join(f"«{x['nombre']}»" for x in nuevos[:8]) + (f" y {len(nuevos) - 8} más" if len(nuevos) > 8 else "")
    cambiaron = sum(1 for x in nuevos if x["cambio"])
    st.info(f"📥 Hay **{len(nuevos)}** archivo(s) en la carpeta del trámite que todavía no leí" + (f" ({cambiaron} cambiaron de contenido)" if cambiaron else "") + f": {nombres}.")
    if st.button("📥 Leer lo nuevo", type="primary", key="nsui_btn_leer_nuevo", use_container_width=True):
        try:
            S["avisos_doc"] = _leer_lo_nuevo(S, plan)
        except Exception as e:                                           # noqa: BLE001
            S["avisos_doc"] = [f"No pude leer algún archivo ({type(e).__name__}: {e}). Inténtalo de nuevo."]
        S["_buscado"] = False
        st.rerun()


def _panel_quitados(S: dict, plan: "nt.Plan") -> None:
    """Modo PC: los documentos que se quitaron del trámite siguen en RECIBIDOS; aquí se pueden volver a incluir."""
    quitados = ne.retirados(S["_carpeta"]["estado"])
    if not quitados:
        return
    with st.expander(f"🗃️ Quitados del trámite ({len(quitados)})", expanded=False):
        st.caption("Quitar un documento no borra su archivo: sigue en RECIBIDOS. Su copia en DOSSIER pasa a BORRADORES.")
        for i, (rel, nombre) in enumerate(quitados):
            c1, c2 = st.columns([4, 1])
            c1.markdown(f"«{_md(nombre)}»")
            if c2.button("Volver a incluir", key=f"nsui_rest_{i}", use_container_width=True):
                S["avisos_doc"] = _restaurar(S, plan, rel)
                st.rerun()


def _docs_manuales(S: dict) -> List["ns.Asignacion"]:
    return [a for a in S["asigs"] if a.incluir and a.clave == ns.SIGLA_MANUALES and a.id in S["an"]]


def _sello_manuales(S: dict) -> str:
    """Identifica lo que se confirmó: si cambia el PDF de la declaración (otro archivo, otro contenido), la confirmación ya no vale."""
    return hashlib.sha256("|".join(sorted(a.id for a in _docs_manuales(S))).encode("utf-8")).hexdigest()[:16]


def _panel_manuales(ctx: dict, S: dict, plan: "nt.Plan") -> None:
    """La declaración de manuales de operación y mantenimiento en castellano: el portal la exige al someter un registro nuevo de riesgo I y IIa, aunque el formulario de
    dispositivos médicos no la pida. La prepara Tree con el membrete del cliente y la firma el representante legal; va suelta a SOMETER, sin folio."""
    it = next((i for i in plan.anexos if i.clave == ns.SIGLA_MANUALES), None)
    if it is None:
        return
    docs = _docs_manuales(S)
    pide = it.estado == nt.OBL or (it.estado == nt.COND and it.aplica is not False)
    if not pide and not docs:
        return
    marca = "✅" if docs else ("❌" if it.aplica else "❓")
    with st.expander(f"{marca} Declaración de manuales de operación y mantenimiento (la pide el portal al someter)", expanded=bool(pide and not docs)):
        st.caption(it.nota)
        if it.condicion:
            st.caption(it.condicion)
        if not docs:
            st.warning("Todavía no está. Cuando la tengas (la carta del cliente con su membrete, para la firma del representante legal), súbela arriba con los demás documentos: "
                       "la reconozco por lo que dice y la dejo suelta en SOMETER.")
            return
        for a in docs:
            st.markdown(f"- «{_md(S['an'][a.id].nombre)}» → se guarda en DOSSIER como «{_md(ns.nombres_dossier(plan, S['asigs'], S['an']).get(a.id, ''))}»")
        if len(docs) > 1:
            st.warning("Hay más de una declaración: a SOMETER solo debe ir la firmada. Quita la que no vaya en «✏️ Corregir un documento».")
        h = _sello_manuales(S)
        reg = S.get("firma_manuales") or {}
        actual = bool(reg.get("ok") and reg.get("hash") == h)
        conf = st.checkbox("Miré el PDF: lleva la firma del representante legal", value=actual, key=f"nsui_firma_manuales_{h}")
        if conf != actual:
            S["firma_manuales"] = {"ok": bool(conf), "quien": ctx.get("usuario", "") if conf else "", "hash": h}
            S["auditoria"] = None
            st.rerun()
        if not actual:
            st.caption("Sin esa confirmación el auditor deja la declaración «por revisar»: la firma es un dibujo y no se comprueba por el texto.")


def _confirmar_firmas_formulario(ctx: dict, S: dict) -> None:
    """La persona mira el PDF del formulario y confirma que lleva las firmas (las firmas son un dibujo: no se pueden comprobar por el texto)."""
    f = S["form_pdf"]
    h = ns.hash_corto(f[1])
    reg = S["firma_form"]
    actual = bool(reg.get("ok") and reg.get("hash") == h)
    if st.checkbox("👁️ Ver la última hoja del PDF (ahí van las firmas)", key="nsui_ver_firmas_form"):
        try:
            from pypdf import PdfReader
            n = len(PdfReader(io.BytesIO(f[1]), strict=False).pages)
        except Exception:                                                # noqa: BLE001
            n = 1
        png = _png_pagina(S, f[1], max(n, 1), f"formulario|{h}")
        if png:
            st.image(png, caption=f"{f[0]} — página {max(n, 1)}", use_container_width=True)
        else:
            st.caption("No pude dibujar la hoja: ábrela en el PDF.")
    conf = st.checkbox("Miré el PDF: lleva las firmas del director técnico y del representante legal o apoderado", value=actual, key=f"nsui_firma_form_{h}")
    if conf != actual:
        S["firma_form"] = {"ok": bool(conf), "quien": ctx.get("usuario", "") if conf else "", "hash": h}
        S["auditoria"] = None
        st.rerun()


def _paso_documentos(ctx: dict, S: dict, plan: "nt.Plan"):
    ss = st.session_state
    pc = bool(S.get("_carpeta"))
    st.markdown("<p style='color:#475569'>Sube <b>todo lo que tengas del trámite</b> (PDF o fotos; también escaneados). El Armador reconoce a qué ítem pertenece cada uno por el número "
                "con que empieza su nombre («4. CVL …») o por lo que dice adentro, detecta el idioma y te deja corregir lo que no tenga claro. "
                "El Excel del formulario también puede ir aquí, y si ya tienes la carpeta DOSSIER, súbela en un .zip."
                + (" <b>Lo que subes se guarda tal cual en la carpeta RECIBIDOS del trámite</b>; también puedes dejar los archivos allí a mano y pulsar «Leer lo nuevo».</p>" if pc else "</p>"),
                unsafe_allow_html=True)
    with st.container():                                                # cada grupo de avisos va en su propio bloque: si hoy hay tres y mañana ninguno, los desplegables de abajo no se cierran solos
        for av in nue.una_vez(S, "avisos_doc", []) or []:
            st.warning(av)
    if pc:
        with st.container():
            _panel_nuevos(S, plan)
    subidos = st.file_uploader("Documentos del trámite", type=["pdf", "jpg", "jpeg", "png", "xlsx", "xlsm", "zip"], accept_multiple_files=True, key=f"nsui_up_{S['up_n']}",
                               help="También puedes subir la carpeta DOSSIER entera en un .zip (por ejemplo, la que bajaste de aquí): se toman los documentos sueltos y se saltan SOMETER, BORRADORES y VARIOS.")
    if subidos:
        try:
            S["avisos_doc"] = _incorporar(S, plan, subidos, "documento")
        except Exception as e:                                           # noqa: BLE001
            S["avisos_doc"] = [f"No pude leer algún archivo ({type(e).__name__}: {e}). Súbelos de nuevo, de a pocos."]
        S["up_n"] += 1
        st.rerun()

    with st.expander("📄 Formulario único (ASS-RSA-FM007): el Excel para el DOSSIER y el PDF firmado para SOMETER", expanded=False):
        if pc:
            st.caption("No lo modifico. El Excel queda en la carpeta del trámite (DOSSIER) y lo vuelvo a leer cada vez: puedes abrirlo en Excel, llenar el FOLIO y guardar. "
                       "Si subes otro, el que había pasa a BORRADORES. El PDF va como ítem 1 de SOMETER. El FOLIO y la firma los pones tú.")
        else:
            st.caption("No lo modifico: el Excel se copia tal cual a la carpeta y el PDF va como ítem 1 de SOMETER. El FOLIO y la firma los pones tú.")
        f1, f2 = st.columns(2)
        with f1:
            x = st.file_uploader("Excel del formulario", type=["xlsx", "xlsm"], key="nsui_fx")
            if x is not None:
                _subir_formulario(S, "xlsx", x)
            st.caption(f"✅ {S['form_xlsx'][0]}" if S["form_xlsx"] else "Sin Excel todavía.")
        with f2:
            p = st.file_uploader("PDF del formulario (firmado)", type=["pdf"], key="nsui_fp")
            if p is not None:
                _subir_formulario(S, "pdf", p)
            st.caption(f"✅ {S['form_pdf'][0]}" if S["form_pdf"] else "Sin PDF todavía (sin él los folios no cuentan las páginas del formulario).")
        if S["form_pdf"]:
            _confirmar_firmas_formulario(ctx, S)

    with st.container():
        _panel_manuales(ctx, S, plan)

    _actualizar(S, plan)
    veredictos = _veredictos(S)
    if pc:
        with st.container():
            _panel_quitados(S, plan)
    if not S["asigs"]:
        st.info("👆 Sube los documentos para empezar.")
        return
    filas = ns.tabla_documentos(plan, S["asigs"], S["an"], veredictos)
    st.dataframe(_tabla(filas), hide_index=True, use_container_width=True)
    st.caption("«Revisión» sale de lo que dijeron los agentes de documento en la 🗂️ Mesa de trámite (si subes allí el mismo archivo) o de lo que marques aquí. "
               "«Cómo lo reconocí»: por el número del nombre o por palabras del contenido, con su confianza. Qué es traducción de qué lo decide el contenido "
               "(idioma, fechas, números y códigos que se conservan, páginas), nunca el nombre del archivo.")
    with st.container():
        for av in S.get("avisos_par") or []:
            st.info(av)

    # ---- revisión
    sin_marcar = [a for a in S["asigs"] if a.incluir and a.rol != "traduccion" and ns.veredicto_de(a, veredictos) not in (ncv.SIRVE, ncv.NO_SIRVE)]
    marcar = st.container()
    if sin_marcar:
        with marcar:
            with st.expander(f"✅ Marcar como revisados ({len(sin_marcar)} sin revisar)", expanded=False):
                st.caption("Revisados quiere decir que ya los miraste (con los agentes de la Mesa o a mano) y sirven. Un «NO SIRVE» de la Mesa no se tapa con esta marca.")
                validos = [a.id for a in sin_marcar]
                ss["nsui_marcar"] = [i for i in (ss.get("nsui_marcar") or []) if i in validos]
                st.multiselect("Documentos", validos, format_func=lambda i: S["an"][i].nombre, key="nsui_marcar")
                b1, b2 = st.columns(2)
                b1.button("✅ Marcar los elegidos", key="nsui_btn_marcar", on_click=_cb_marcar, args=("nsui_marcar",), use_container_width=True)
                b2.button("✅ Marcar todos como revisados", key="nsui_btn_marcar_todos", on_click=_cb_marcar_todos, args=(veredictos,), use_container_width=True)

    # ---- corregir uno
    with st.expander("✏️ Corregir un documento (ítem, idioma, si es traducción…)", expanded=False):
        ids = [a.id for a in S["asigs"]]
        sel = st.selectbox("Documento", ids, format_func=lambda i: S["an"][i].nombre, key="nsui_corr_sel")
        a = next((x for x in S["asigs"] if x.id == sel), None)
        if a is not None:
            _form_corregir(S, plan, a)


def _form_corregir(S: dict, plan: "nt.Plan", a: "ns.Asignacion"):
    an = S["an"][a.id]
    v = hashlib.sha256(repr((a.clave, a.subtipo, a.rol, a.par, a.idioma, a.bilingue, a.no_traducir, a.base, a.revisado, a.incluir)).encode("utf-8")).hexdigest()[:8]
    k = f"nsui_f_{a.id}_{v}"                  # si el documento cambia por otro lado (marcarlo revisado, emparejarlo…), el formulario se dibuja de nuevo con lo actual
    ops = _opciones_item(plan)
    etqs = [o[0] for o in ops]
    codigos = [("", "Automático (el que detecté)")] + [(c, n) for c, n in ni.NOMBRES.items()]
    originales = [x for x in S["asigs"] if x.id != a.id and x.rol != "traduccion"]
    st.caption(f"Detecté: **{ns.etiqueta_idioma(an, a)}** · {an.n_paginas} página(s) · cómo lo reconocí: {a.origen or '—'} ({a.confianza or '—'})" + (f" — {a.razon}" if a.razon else ""))
    with st.form(f"nsui_form_{a.id}_{v}"):
        item = st.selectbox("Ítem del formulario", etqs, index=_indice_item(ops, a), key=f"{k}_item")
        tipo = st.radio("Este archivo es", ["Un original", "La traducción al español de otro documento"], index=1 if a.rol == "traduccion" else 0, key=f"{k}_tipo")
        par_ops = ["— el que tú detectes —"] + [o.id for o in originales]
        par = st.selectbox("Si es una traducción: ¿de cuál documento?", par_ops, index=par_ops.index(a.par) if a.par in par_ops else 0,
                           format_func=lambda i: i if i.startswith("—") else S["an"][i].nombre, key=f"{k}_par")
        c1, c2 = st.columns(2)
        idioma = c1.selectbox("Idioma del documento", [c for c, _ in codigos], index=[c for c, _ in codigos].index(a.idioma) if a.idioma in [c for c, _ in codigos] else 0,
                              format_func=dict(codigos).get, key=f"{k}_idioma")
        bil_ops = ["auto", "si", "no"]
        bil = c2.selectbox("¿Trae el original y su español en el mismo archivo?", bil_ops, index=bil_ops.index({None: "auto", True: "si", False: "no"}[a.bilingue]),
                           format_func={"auto": "Lo decide el contenido", "si": "Sí (bilingüe)", "no": "No"}.get, key=f"{k}_bil")
        c3, c4 = st.columns(2)
        tr_ops = ["auto", "si", "no"]
        trad = c3.selectbox("¿Se traduce?", tr_ops, index=tr_ops.index({None: "auto", False: "si", True: "no"}[a.no_traducir]),
                            format_func={"auto": "Lo normal para este ítem", "si": "Sí, hay que traducirlo", "no": "No se traduce"}.get, key=f"{k}_trad")
        base = c4.text_input("Descripción en el nombre del archivo (vacío = la pongo yo)", value=a.base, key=f"{k}_base")
        c5, c6 = st.columns(2)
        revisado = c5.checkbox("Ya lo revisé y sirve", value=a.revisado, key=f"{k}_rev")
        incluir = c6.checkbox("Incluirlo en el trámite", value=a.incluir, key=f"{k}_inc")
        g1, g2 = st.columns(2)
        guardar = g1.form_submit_button("💾 Guardar cambios", use_container_width=True, type="primary")
        quitar = g2.form_submit_button("🗑️ Quitar este documento", use_container_width=True)
    if quitar:
        _quitar(S, a.id)
        st.rerun()
    if guardar:
        _, clave, sub = ops[etqs.index(item)]
        a.clave, a.subtipo = clave, sub
        a.origen, a.confianza, a.razon = "manual", "alta", "lo asignaste tú"
        a.rol, a.rol_manual = ("traduccion" if tipo.startswith("La traducción") else "original"), True
        a.par, a.par_manual = ("" if par.startswith("—") else par), not par.startswith("—")
        a.idioma = idioma
        a.bilingue = {"auto": None, "si": True, "no": False}[bil]
        a.no_traducir = {"auto": None, "si": False, "no": True}[trad]
        a.base = base.strip()
        a.revisado, a.incluir = bool(revisado), bool(incluir)
        if a.rol == "original":                                           # un original que se marcó a mano deja de ser «traducción»; vuelve a emparejarse solo
            a.rol_manual = False
        st.rerun()


# =============================================================================================
#  ③ Estado
# =============================================================================================
def _banner_estado(est: "ns.Estado", S: dict, prob: Optional[List[Tuple[str, str]]] = None):
    clase = {"listo": "ns-verde", "traducciones": "ns-azul", "pares": "ns-ambar", "idioma": "ns-ambar", "por_revisar": "ns-ambar", "definir": "ns-ambar",
             "sin_asignar": "ns-ambar", "no_sirven": "ns-rojo", "faltan": "ns-rojo"}.get(est.codigo, "ns-ambar")
    icono = {"listo": "✅", "traducciones": "🌐", "pares": "🔗", "idioma": "🔤", "por_revisar": "🔎", "definir": "❓", "sin_asignar": "🧩", "no_sirven": "⛔", "faltan": "📥"}.get(est.codigo, "ℹ️")
    if not S["asigs"]:
        _banner("ns-azul", "👋", "Empieza por el paso ①, luego sube los documentos en ②", "Cuando ya estén todos, te digo qué falta y, si solo faltan las traducciones, te las pido.")
        return
    if est.codigo == "listo" and prob:
        nombre, ver = prob[0]
        if ver == ntr.NO_SIRVE:
            _banner("ns-rojo", "⛔", "Está todo, pero la traducción del CVL no es oficial",
                    f"«{nombre}»: en el texto no aparece la constancia del traductor oficial (nombre, número de resolución o certificado, firma y sello). "
                    "Pídesela al traductor y súbela de nuevo en el paso ④.")
        else:
            _banner("ns-ambar", "✍️", "Está todo; falta confirmar la firma del traductor oficial en el CVL",
                    f"«{nombre}»: abre el paso ④, mira la hoja de la constancia y confirma que lleva la firma y el sello.")
        return
    detalle = est.mensaje
    if est.codigo == "traducciones":
        detalle += " Tradúcelas (mismo diseño que el original; la del CVL debe ser oficial) y súbelas en el paso ④."
    elif est.por_traducir:
        detalle += f" Después: faltará traducir {len(est.por_traducir)} documento(s)."
    _banner(clase, icono, est.titulo, detalle)


def _estado_en_carpeta(S: dict, plan: "nt.Plan", est: "ns.Estado", veredictos: Dict[str, str]) -> None:
    """Modo PC: la carpeta DOSSIER es la del trámite; no hace falta bajarla en un ZIP."""
    t = S["_carpeta"]["tramite"]
    st.markdown("##### 📁 La carpeta DOSSIER del trámite")
    st.caption("Está en la carpeta del trámite: cada documento con su nombre de Tree («4. CVL … EN.pdf») y las subcarpetas SOMETER, BORRADORES y VARIOS. Se organiza sola cuando "
               "cambias algo (se apaga arriba); lo que pongas tú a mano en DOSSIER no se renombra ni se mueve, y lo que ya no va pasa a BORRADORES, nunca a la papelera.")
    st.code(str(t.dossier), language=None)
    st.download_button("📥 Estado del trámite (Excel)", data=ns.estado_a_excel(plan, est, S["asigs"], S["an"], veredictos), file_name="Estado del tramite.xlsx", mime=XLSX_MIME,
                       key="nsui_dl_estado")


def _zip_dossier_en_linea(S: dict, plan: "nt.Plan", est: "ns.Estado", veredictos: Dict[str, str], producto: str) -> None:
    st.markdown("##### 📦 La carpeta DOSSIER (ZIP)")
    st.caption("Es la carpeta DOSSIER como la arma Tree: cada documento con su nombre («4. CVL … EN.pdf») y las subcarpetas SOMETER, BORRADORES y VARIOS. "
               "Descomprímela dentro de la carpeta del trámite y solo queda agregar lo que falte. Se puede bajar en cualquier momento, también con pendientes.")
    sig = _firma_estado(S, f"z1|{producto}|{plan.hoja}")
    z = S["zip1"]
    c1, c2 = st.columns(2)
    if c1.button("📦 Preparar la carpeta DOSSIER (ZIP)", type="primary", use_container_width=True, key="nsui_btn_zip1",
                 help="Junta los documentos que ya subiste con los nombres de Tree. Se arma al pulsar, no en cada cambio, para no gastar memoria."):
        with st.spinner("Armando la carpeta…"):
            datos_zip, avisos_zip = ns.zip_dossier(plan, S["asigs"], S["an"], S["archivos"], S["form_xlsx"], S["form_pdf"], producto=producto)
        z = S["zip1"] = {"sig": sig, "datos": datos_zip, "avisos": avisos_zip, "producto": producto}
    c2.download_button("📥 Estado del trámite (Excel)", data=ns.estado_a_excel(plan, est, S["asigs"], S["an"], veredictos), file_name="Estado del tramite.xlsx", mime=XLSX_MIME,
                       use_container_width=True, key="nsui_dl_estado")
    if z.get("datos"):
        for av in z["avisos"]:
            st.warning(av)
        if z["sig"] != sig:
            st.warning("Cambiaste algo después de preparar esta carpeta: vuelve a pulsar «Preparar» para que lleve lo último.")
        nombre_z = re.sub(r"[^A-Za-z0-9 ._-]+", "", z.get("producto") or "").strip()
        st.download_button("📥 Descargar la carpeta DOSSIER (.zip)", data=z["datos"], file_name=f"DOSSIER{(' ' + nombre_z) if nombre_z else ''}.zip", mime=ZIP_MIME,
                           use_container_width=True, key="nsui_dl_zip1")


def _paso_estado(ctx: dict, S: dict, plan: "nt.Plan", est: "ns.Estado", veredictos: Dict[str, str], datos: dict):
    if not S["asigs"]:
        st.info("Todavía no hay documentos: súbelos en el paso ②.")
        return
    _p(st.checkbox, "exigir", True, "Exigir que cada documento esté revisado (SIRVE) antes de dar el trámite por completo",
       help="Con esto activado, un documento sin revisar impide pasar a «listo». Los revisas con los agentes de la Mesa o los marcas en el paso ②.")
    k1, k2, k3 = st.columns(3)
    k1.metric("Documentos", est.n_documentos)
    k2.metric("Originales", est.n_originales)
    k3.metric("Traducciones", est.n_traducciones)
    if est.filas:
        st.dataframe(_tabla(est.filas), hide_index=True, use_container_width=True)
    etiquetas = (("faltan", "Falta el documento"), ("por_definir", "Falta definir si aplica"), ("sin_asignar", "Sin ítem"), ("no_sirven", "No sirve"), ("por_revisar", "Por revisar"),
                 ("sin_idioma", "Idioma sin determinar"), ("por_traducir", "Falta traducir"), ("traducciones_sin_par", "Traducción sin original"), ("no_aplican", "Hay documentos pero el ítem no aplica"))
    pendientes = [(t, getattr(est, k)) for k, t in etiquetas if getattr(est, k)]
    if pendientes:
        with st.expander(f"📝 Pendientes ({sum(len(v) for _, v in pendientes)})", expanded=est.codigo != "listo"):
            for t, lst in pendientes:
                st.markdown(f"**{t}**")
                for f in lst:
                    nombre = f.get("nombre") or f.get("titulo", "")
                    n = f.get("n")
                    extra = f.get("motivo") or f.get("condicion") or (f"{f['idioma']} · {f.get('paginas', '')} página(s)" if f.get("idioma") else "") or f.get("razon", "") or f.get("veredicto", "")
                    st.markdown(f"- {'Ítem ' + str(n) + ' · ' if n else ''}{_md(nombre)}" + (f" — {_md(extra)}" if extra else ""))
                    if f.get("ayuda"):
                        st.caption("↳ " + _md(f["ayuda"]))
    producto = (datos.get("producto") or "").strip()
    if S.get("_carpeta"):
        _estado_en_carpeta(S, plan, est, veredictos)
    else:
        _zip_dossier_en_linea(S, plan, est, veredictos, producto)
    st.caption("El formulario no se toca: su Excel se copia tal cual y el FOLIO lo llenas tú con el «Plan de folios» que sale en el paso ⑤.")
    try:
        import nexus_ui
        with st.expander("📌 Requisitos condicionales (revísalos aunque no apliquen)", expanded=False):
            con_numero = plan.entrada.tramite in (1, 2)                     # los números de la lista son los del formulario de dispositivos médicos; el de equipos biomédicos numera distinto
            for num, nombre, cond in nexus_ui.RECORDATORIOS_CONDICIONALES:
                etiqueta = "Tarifa · " if num == "tarifa" else "Portal · " if num == "manuales" else (f"Ítem {num} · " if con_numero and num.isdigit() else "")
                st.markdown(f"- **{etiqueta}{nombre}:** {cond}")
    except Exception:                                                    # noqa: BLE001
        pass


# =============================================================================================
#  ④ Traducciones
# =============================================================================================
def _texto_completo(S: dict, id_: str) -> dict:
    """El texto de cada página de un documento (con OCR si es un escaneo): {paginas, ocr}. Se guarda para no leerlo dos veces."""
    c = S["textos"].get(id_)
    if c is not None:
        return c
    an = S["an"][id_]
    pdf = ns._a_pdf(an, S["archivos"][id_])
    with st.spinner(f"Leyendo «{an.nombre}» (si es un escaneo, con OCR)…"):
        info = ncv.leer_pdf(pdf)
        if not info.error:
            trabajo = ns._ocr_muestra(pdf, info, MAX_OCR_TRADUCCION, extremos=True)
            if trabajo is not None:
                ncv.completar_ocr(info, trabajo)
    c = S["textos"][id_] = {"paginas": list(info.paginas), "ocr": [bool(info.es_ocr(i + 1)) for i in range(len(info.paginas))], "pdf": pdf, "error": info.error}
    return c


def _pares_a_revisar(S: dict, plan: "nt.Plan") -> List[Tuple["ns.Asignacion", "ns.Asignacion", "nt.ItemAnexo"]]:
    """(original, traducción, ítem) de los documentos que llevan traducción oficial: CVL (obligatoria) y, como «por revisar», el poder y la existencia y representación legal."""
    res = []
    for t in S["asigs"]:
        if t.rol != "traduccion" or not t.incluir or not t.par or t.par not in S["an"]:
            continue
        o = next((x for x in S["asigs"] if x.id == t.par), None)
        if o is None or not o.incluir:
            continue
        it = ns._item_de(plan, o)
        if it is not None and it.clave in CLAVES_CON_TRADUCTOR_OFICIAL:
            res.append((o, t, it))
    return res


def _resultado_trad(S: dict, o: "ns.Asignacion", t: "ns.Asignacion", it: "nt.ItemAnexo") -> "ntr.ResultadoTraduccion":
    exigente = CLAVES_CON_TRADUCTOR_OFICIAL.get(it.clave, False)
    firma = bool((S["firma"].get(t.id) or {}).get("ok"))
    k = (o.id, t.id, firma, exigente)
    if k in S["res_trad"]:
        return S["res_trad"][k]
    po, pt = _texto_completo(S, o.id), _texto_completo(S, t.id)
    an_o = S["an"][o.id]
    cod_o = sorted({c for c in an_o.idioma_por_pagina if c and c not in ("es", "?")}) or ([an_o.idioma_principal] if an_o.idioma_principal not in ("es", "?") else [])
    res = ntr.revisar_traduccion(pt["paginas"], po["paginas"], original_ocr=any(po["ocr"]), traduccion_ocr=any(pt["ocr"]), idiomas_original=cod_o,
                                 firma_digital=ntr.tiene_firma_digital(pt["pdf"]), firma_confirmada=firma, exigente=exigente)
    S["res_trad"][k] = res
    return res


def _problemas_cvl(S: dict, plan: "nt.Plan") -> List[Tuple[str, str]]:
    """Las traducciones del CVL que todavía no sirven: [(nombre del archivo, veredicto)]. Sin ellas el trámite no está listo: la del CVL debe ser oficial, con su firma y su sello."""
    if not na.activo(st.session_state, "traducciones"):
        return []
    res = []
    for o, t, it in _pares_a_revisar(S, plan):
        if it.clave == "CVL":
            r = _resultado_trad(S, o, t, it)
            if r.veredicto != ntr.SIRVE:
                res.append((S["an"][t.id].nombre, r.veredicto))
    return res


def _paso_traducciones(ctx: dict, S: dict, plan: "nt.Plan", est: "ns.Estado"):
    ss = st.session_state
    if not S["asigs"]:
        st.info("Primero sube los documentos en el paso ②.")
        return
    if est.por_traducir:
        if est.codigo == "traducciones":
            st.success("✅ Ya está todo lo demás: **solo faltan las traducciones.**")
        else:
            st.info("Estas traducciones faltan (hay otros pendientes en ③, pero ya puedes ir subiéndolas).")
        st.dataframe(_tabla([{"Ítem": f["n"], "Documento": f["nombre"], "Idioma": f["idioma"], "Páginas": f.get("paginas", "")} for f in est.por_traducir]),
                     hide_index=True, use_container_width=True)
        st.markdown("<p style='color:#475569'>Cada traducción lleva <b>el mismo diseño que el original</b> (misma información, mismo orden, solo en español; no se pone el original al lado). "
                    "La traducción del <b>CVL debe ser oficial</b>: con la constancia del traductor oficial (su nombre, el número de su resolución o certificado de idoneidad, firma y sello). "
                    "Súbelas como PDF: las pongo junto a su original en el DOSSIER y en SOMETER.</p>", unsafe_allow_html=True)
    else:
        st.info("No hay nada por traducir en este momento. Si algo está en otro idioma y no lo detecté, márcalo en «✏️ Corregir un documento» (paso ②); aquí puedes subir una traducción igualmente.")
    subidas = st.file_uploader("Traducciones al español (PDF o imagen)", type=["pdf", "jpg", "jpeg", "png"], accept_multiple_files=True, key=f"nsui_tr_{S['tr_n']}")
    if subidas:
        try:
            S["avisos_tr"] = _incorporar(S, plan, subidas, "traduccion")
        except Exception as e:                                           # noqa: BLE001
            S["avisos_tr"] = [f"No pude leer alguna traducción ({type(e).__name__}: {e}). Súbelas de nuevo, de a una."]
        S["tr_n"] += 1
        st.rerun()
    with st.container():
        for av in nue.una_vez(S, "avisos_tr", []) or []:
            st.warning(av)
    trads = [a for a in S["asigs"] if a.rol == "traduccion"]
    if not trads:
        return
    st.markdown("##### Traducciones subidas")
    filas = []
    for t in trads:
        o = next((x for x in S["asigs"] if x.id == t.par), None)
        it = ns._item_de(plan, t)
        filas.append({"Traducción": S["an"][t.id].nombre, "Ítem": f"{it.n}. {it.titulo[:40]}" if it else "— sin asignar —", "Traduce a": S["an"][o.id].nombre if o else "⚠️ sin original",
                      "Págs. original": S["an"][o.id].n_paginas if o else "", "Págs. traducción": S["an"][t.id].n_paginas, "Idioma": ns.etiqueta_idioma(S["an"][t.id], t),
                      "Por qué se emparejó": ("elegido por ti" if t.par_manual else t.par_razon) if o else ""})
    st.dataframe(_tabla(filas), hide_index=True, use_container_width=True)
    st.caption("Se emparejan por el contenido: códigos y fechas iguales y páginas (no por el nombre del archivo, que depende de la plataforma con que traduces).")
    for av in S.get("avisos_par") or []:
        st.info(av)
    sin_par = [t for t in trads if not t.par]
    if sin_par:
        st.warning("Hay traducciones sin original: " + "; ".join(S["an"][t.id].nombre for t in sin_par) + ". Dime de cuál es en «✏️ Corregir un documento» (paso ②).")

    # ---- la traducción oficial (CVL, poder, existencia y representación legal)
    if not na.activo(ss, "traducciones"):
        st.info("El agente «Idiomas y traducción oficial» está apagado en tu cuenta (lo enciendes en «🤖 Equipo de agentes»): no reviso si la traducción del CVL es oficial. El auditor lo dirá.")
        return
    pares = _pares_a_revisar(S, plan)
    if not pares:
        return
    st.markdown("##### 🌐 ¿Es una traducción oficial?")
    q = mui._quien("traducciones")
    st.caption((f"{q} revisa" if q else "Se revisa") + " que el texto de la traducción traiga la constancia del traductor oficial. "
               "La firma y el sello son un dibujo: no se pueden comprobar por el texto; los miras tú en la hoja que te muestro y lo confirmas.")
    for o, t, it in pares:
        _panel_traduccion(ctx, S, o, t, it)


def _panel_traduccion(ctx: dict, S: dict, o: "ns.Asignacion", t: "ns.Asignacion", it: "nt.ItemAnexo"):
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    etiqueta = {"CVL": "CVL", "ERL": "Existencia y representación legal", "PODER": "Poder"}.get(it.clave, it.titulo)
    with mui._caja():
        st.markdown(f"<div class='ag-fila'>{mui._cara('traducciones', 'reposo', 54)}<p><b>{_esc(etiqueta)}</b> — «{_esc(S['an'][t.id].nombre)}»</p></div>", unsafe_allow_html=True)
        with st.spinner("Leyendo la traducción y su original (si son escaneos, con OCR)…"):
            res = _resultado_trad(S, o, t, it)
        if (o.id, t.id) not in [tuple(x) for x in S["corridas_trad"]]:
            S["corridas_trad"].append((o.id, t.id))
            na.registrar_corrida(ss, "traducciones", res.veredicto, S["an"][t.id].nombre, ctx.get("usuario", ""))
        (st.success if res.veredicto == ntr.SIRVE else st.warning if res.veredicto == ntr.REVISAR else st.error)(
            {ntr.SIRVE: "SIRVE: cumple lo que se puede comprobar y confirmaste la firma y el sello.",
             ntr.REVISAR: "REVISAR: falta confirmar la firma y el sello (o hay algo por mirar).",
             ntr.NO_SIRVE: "NO SIRVE: en el texto no aparece la constancia del traductor oficial. Pídele al traductor la hoja con su constancia (nombre, resolución, firma y sello)."}[res.veredicto])
        icono = {ncv.OK: "✅", ncv.MAL: "⛔", ncv.REV: "🟡", ncv.NA: "➖"}
        st.dataframe(_tabla([{"Criterio": c.nombre, "Estado": f"{icono.get(c.estado, '')} {c.estado}", "Detalle": c.detalle} for c in res.criterios]), hide_index=True, use_container_width=True)
        pdf = S["textos"][t.id]["pdf"]
        paginas = res.paginas_a_mirar or [1]
        st.caption("Mira estas hojas de la traducción: ¿lleva la constancia del traductor oficial con su firma y su sello?")
        cols = st.columns(2)
        for i, p in enumerate(paginas[:2]):
            png = _png_pagina(S, pdf, p, f"{t.id}")
            if png:
                cols[i].image(png, caption=f"Traducción — página {p}", use_container_width=True)
            else:
                cols[i].caption(f"No pude dibujar la página {p}: ábrela en el PDF.")
        if it.clave == "CVL":
            actual = bool((S["firma"].get(t.id) or {}).get("ok"))
            conf = st.checkbox("Miré la hoja: lleva la firma y el sello del traductor oficial", value=actual, key=f"nsui_firma_{t.id}")
            if conf != actual:
                S["firma"][t.id] = {"ok": conf, "quien": usuario if conf else ""}
                S["auditoria"] = None
                st.rerun()


# =============================================================================================
#  ⑤ SOMETER
# =============================================================================================
def _entregar_en_carpeta(ctx: dict, S: dict, plan: "nt.Plan", res: "ns.Resultado", producto: str, rotulo: str, firma_arm: str, r: dict) -> None:
    """Modo PC: deja en la carpeta del trámite el dossier foliado, el plan de folios y SOMETER (con su número de versión; lo anterior pasa a BORRADORES). Completa `r`."""
    c = S["_carpeta"]
    t, estado = c["tramite"], c["estado"]
    version = ne.siguiente_version(estado)
    av: List[str] = []
    entradas = list(ns.entradas_dossier(plan, S["asigs"], S["an"], S["archivos"], S["form_xlsx"], S["form_pdf"], producto=producto, rotulo=rotulo or producto, someter=res,
                                        version=version, plan_con_version=True, con_documentos=False, avisos=av))
    r["avisos"] = list(r["avisos"]) + av
    r["version"], r["de_carpeta"] = version, True
    resumen = {k: v for k, v in r.items() if k != "plan_xlsx"}
    inf = ne.entregar(t, estado, entradas, version, {"sig": r["sig"], "sig_armado": firma_arm, "usuario": ctx.get("usuario", ""), "resumen": resumen})
    for rel, motivo in inf.fallos:
        r["avisos"].append(f"«{rel}»: {motivo}")
    ne.anotar(estado, f"SOMETER armado (v{version}): {producto or 'sin nombre'}", ctx.get("usuario", ""))
    ne.guardar_sesion(S, forzar=True)


def _paso_someter(ctx: dict, S: dict, plan: "nt.Plan", est: "ns.Estado", datos: dict, prob: Optional[List[Tuple[str, str]]] = None):
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    if not S["asigs"]:
        st.info("Primero sube los documentos en el paso ②.")
        return
    if not na.activo(ss, "armador"):
        st.info("El agente «Armador del DOSSIER y SOMETER» está apagado en tu cuenta (lo enciendes en «🤖 Equipo de agentes»).")
        return
    listo = est.codigo == "listo" and not prob
    if listo:
        st.success("✅ Todo listo: están todos los documentos, revisados y con su traducción.")
    elif est.codigo == "listo":
        st.error("Los documentos están completos, pero **la traducción del CVL todavía no sirve** (debe ser oficial: constancia del traductor con firma y sello). "
                 "Corrígelo en el paso ④. Puedes armar un borrador, pero el auditor dirá que no se puede radicar.")
    else:
        st.warning(f"Todavía hay pendientes: **{est.titulo}**. {est.mensaje}")
    borrador = False if listo else st.checkbox("Armar de todos modos, como borrador (el auditor marcará lo que falta)", value=False, key="nsui_borrador")
    importadores = [x.strip() for x in str(datos.get("importadores") or "").splitlines() if x.strip()]
    c1, c2, c3 = st.columns(3)
    sugerido = S["_carpeta"]["tramite"].producto_sugerido if S.get("_carpeta") else ""                 # en el PC, el nombre del trámite dice de qué producto es
    for clave, valor in (("producto", (datos.get("producto") or "").strip() or sugerido), ("importador", importadores[0].split("|")[0].strip() if importadores else "")):
        actual = str(ss.get(f"nsui_w_{clave}", S["g"].get(clave, "")) or "").strip()
        if valor and not actual:                                                       # lo que ya escribió la persona manda; si está vacío, se sugiere lo de «Datos del trámite»
            ss[f"nsui_w_{clave}"] = valor
    producto = _p(c1.text_input, "producto", "", "Producto o equipo", help="Sale en la hoja separadora y en el nombre del formulario.")
    solicitud = _p(c2.text_input, "solicitud", "", "Solicitud (opcional)", placeholder="Por ejemplo: Registro sanitario nuevo")
    importador = _p(c3.text_input, "importador", "", "Importador (opcional)")
    rotulo = _p(st.text_input, "rotulo", "", "Nombre del dossier foliado (opcional)", placeholder="Por ejemplo: ID3499", help="Va en el nombre «DOSSIER <nombre> FOLIADO v1.pdf».")
    with st.expander("⚙️ Opciones del folio (como en los dossier de Tree)", expanded=False):
        o1, o2, o3, o4 = st.columns(4)
        pos = _p(o1.selectbox, "pos", "Abajo a la derecha", "Posición del folio", options=["Abajo a la derecha", "Arriba a la derecha", "Arriba a la izquierda", "Abajo a la izquierda"])
        tam = _p(o2.selectbox, "tam", "Carta", "Tamaño de las separadoras", options=["Carta", "A4"])
        contar = _p(o3.checkbox, "contar", True, "Las separadoras cuentan como folio")
        sep_cortes = _p(o4.checkbox, "sepcortes", True, "Separadora en cada PDF de SOMETER")
    mapa_pos = {"Arriba a la derecha": "sup_der", "Abajo a la derecha": "inf_der", "Arriba a la izquierda": "sup_izq", "Abajo a la izquierda": "inf_izq"}
    pc = bool(S.get("_carpeta"))
    encabezado = {"producto": producto.strip(), "solicitud": solicitud.strip(), "importador": importador.strip()}
    opciones_folio = {"posicion_folio": mapa_pos[pos], "contar_separadoras": bool(contar), "tamano_hoja": tam.lower(), "incluir_separadora_en_cortes": bool(sep_cortes)}
    igual, ult, firma_arm = False, None, ""
    if pc:                                           # si nada cambió desde la última vez, no se arma otra versión (sería la misma con otro número)
        firma_arm = hashlib.sha256(repr((_firma_estado(S, f"s|{producto}|{plan.hoja}"), sorted(opciones_folio.items()), sorted(encabezado.items()), rotulo, bool(listo))).encode("utf-8")).hexdigest()[:16]
        ult = ne.ultima_entrega(S["_carpeta"]["estado"])
        igual = bool(ult and ult.get("sig_armado") == firma_arm and not ult.get("fallos") and ne.entrega_completa(S["_carpeta"]["tramite"], ult) and S.get("someter"))
    if st.button("🧱 Armar el DOSSIER foliado y la carpeta SOMETER", type="primary", use_container_width=True, key="nsui_btn_armar", disabled=not (listo or borrador)):
        if igual:
            st.info(f"Ya está armado así (versión {ult['n']}): no cambió nada desde entonces. Si editaste el formulario o algún documento, la pantalla lo avisa y ahí sí se arma otra versión.")
        else:
            barra = st.progress(0.0, text="Armando…")

            def avance(a, b, n):
                barra.progress(min(a / max(b, 1), 1.0) * 0.9, text=f"Foliando: {n}")

            with st.spinner("Foliando y armando los PDF…"):
                res = ns.armar_someter(plan, S["asigs"], S["an"], S["archivos"], S["form_pdf"], encabezado, opciones_folio, progreso=avance)
                r = {"sig": _firma_estado(S, f"s|{producto}|{plan.hoja}"), "items": res.items, "avisos": list(res.avisos), "total_folios": res.total_folios,
                     "total_paginas": res.total_paginas, "plan_xlsx": res.xlsx_plan, "producto": producto, "borrador": not listo, "n_cortes": len(res.cortes)}
                if pc:
                    _entregar_en_carpeta(ctx, S, plan, res, producto, rotulo, firma_arm, r)
                    zip_full = zip_s = b""
                else:
                    zip_full, av_z = ns.zip_dossier(plan, S["asigs"], S["an"], S["archivos"], S["form_xlsx"], S["form_pdf"], producto=producto, rotulo=rotulo or producto, someter=res)
                    zip_s = ns.zip_someter(res, S["asigs"], S["an"], S["archivos"], S["form_xlsx"])
                    r["avisos"] = list(res.avisos) + list(av_z)
            barra.empty()
            S["zip_full"], S["zip_someter"] = zip_full, zip_s
            S["someter"] = r
            S["auditoria"], S["aud_n"] = None, S["aud_n"] + 1
            S["corrida_armador"] = na.registrar_corrida(ss, "armador", "SOMETER armado" + ("" if listo else " (borrador)"), f"{producto} · {res.total_folios} folios", usuario)
            _registrar(ctx, f"Creación de Dossier guiada — SOMETER armado: {producto or 'sin nombre'} ({res.total_folios} folios, {len(res.cortes)} PDF)", res.total_folios)
            st.rerun()
    r = S.get("someter")
    if not r:
        return
    if r["sig"] != _firma_estado(S, f"s|{r['producto']}|{plan.hoja}"):
        st.warning("Cambiaste documentos o su asignación después de armar: esta carpeta ya no corresponde a lo que hay. **Vuelve a armarla** antes de bajarla o auditarla.")
    if r["borrador"]:
        st.warning("Esta carpeta se armó como **borrador** (había pendientes): el auditor marcará lo que falta.")
    for av in r["avisos"]:
        st.warning(av)
    k1, k2, k3 = st.columns(3)
    k1.metric("PDF en SOMETER", r["n_cortes"])
    k2.metric("Folios", r["total_folios"])
    k3.metric("Páginas del dossier", r["total_paginas"])
    st.dataframe(_tabla(r["items"]), hide_index=True, use_container_width=True)
    base = re.sub(r"[^A-Za-z0-9 ._-]+", "", r["producto"]).strip() or "tramite"
    if r.get("de_carpeta") and S.get("_carpeta"):
        t = S["_carpeta"]["tramite"]
        st.success(f"✅ Quedó en la carpeta del trámite (versión {r.get('version', '')}).")
        st.code(f"DOSSIER: {t.dossier}\nSOMETER: {t.someter}", language=None)
        st.caption("En DOSSIER están el dossier foliado y el plan de folios (con el número de versión en el nombre); en SOMETER, un PDF por ítem y el Excel del formulario. "
                   "Lo que cambió respecto a la versión anterior pasó a BORRADORES («… previo v1»): nada se borra.")
        if r.get("plan_xlsx"):
            st.download_button("📥 Plan de folios (Excel)", data=r["plan_xlsx"], file_name=f"Plan de folios {base}.xlsx", mime=XLSX_MIME, key="nsui_dl_plan")
    else:
        d1, d2, d3 = st.columns(3)
        d1.download_button("📥 Carpeta DOSSIER completa (.zip)", data=S["zip_full"], file_name=f"DOSSIER {base}.zip", mime=ZIP_MIME, use_container_width=True, key="nsui_dl_full",
                           help="Con los documentos (originales y traducciones), el dossier foliado, el plan de folios y la subcarpeta SOMETER. Descomprímela en la carpeta del trámite.")
        d2.download_button("📥 Solo SOMETER (.zip)", data=S["zip_someter"], file_name=f"SOMETER {base}.zip", mime=ZIP_MIME, use_container_width=True, key="nsui_dl_someter",
                           help="Un PDF por ítem y el Excel del formulario, para subir a la Oficina Virtual.")
        d3.download_button("📥 Plan de folios (Excel)", data=r["plan_xlsx"], file_name=f"Plan de folios {base}.xlsx", mime=XLSX_MIME, use_container_width=True, key="nsui_dl_plan")
    st.caption("La columna **FOLIO** del formulario la llenas tú con los rangos de esta tabla (no toqué el formulario). Siguiente: audita SOMETER en el paso ⑥.")
    if S["corrida_armador"]:
        with st.expander("¿El armado salió bien? Cuéntale al equipo"):
            mui._valoracion("armador", S["corrida_armador"], "armador", usuario, "Esto ayuda a afinar cómo reconoce y arma.")


# =============================================================================================
#  ⑥ Auditor
# =============================================================================================
def _carpeta_subida(subidos) -> Dict[str, bytes]:
    carpeta: Dict[str, bytes] = {}
    for f in subidos or []:
        datos = f.getvalue()
        if f.name.lower().endswith(".zip"):
            try:
                carpeta.update(nau.archivos_de_zip(datos))
            except Exception:                                            # noqa: BLE001
                st.error(f"No pude abrir el ZIP «{f.name}».")
        else:
            carpeta[f.name] = datos
    return carpeta


def _contexto_auditoria(S: dict, plan: "nt.Plan", datos: dict, veredictos: Dict[str, str], de_lo_armado: bool) -> dict:
    ss = st.session_state
    ctx: dict = {"referencias": datos.get("referencias") or "", "traducciones_activo": na.activo(ss, "traducciones")}
    if S["form_xlsx"]:
        ctx["formulario_xlsx"] = S["form_xlsx"][1]
    if de_lo_armado:
        reg = S.get("firma_form") or {}                                    # ¿la persona confirmó que el PDF del formulario lleva las firmas? (vale para ese PDF, no para otro)
        confirmada = bool(S["form_pdf"] and reg.get("ok") and reg.get("hash") == ns.hash_corto(S["form_pdf"][1]))
        ctx["formulario_firmas"] = confirmada
        ctx["formulario_firmas_por"] = str(reg.get("quien") or "") if confirmada else ""
        if _docs_manuales(S):                                               # lo mismo con la firma de la declaración de manuales (vale para ese archivo, no para otro)
            rm = S.get("firma_manuales") or {}
            ok_m = bool(rm.get("ok") and rm.get("hash") == _sello_manuales(S))
            ctx["manuales_firmada"] = ok_m
            ctx["manuales_firmada_por"] = str(rm.get("quien") or "") if ok_m else ""
        if _exigir(S):
            revs: Dict[int, List[dict]] = {}
            for n, docs in ns.docs_por_item(plan, S["asigs"], S["an"]).items():
                for d in docs:
                    if d.rol == "traduccion":
                        continue
                    it = ns._item_de(plan, d)
                    if it is None or it.clave in ns.SIN_DOCUMENTO_REQUERIDO:
                        continue
                    revs.setdefault(n, []).append({"nombre": S["an"][d.id].nombre, "veredicto": ns.veredicto_de(d, veredictos)})
            ctx["revisiones"] = revs
        ctx["sin_traducir_items"] = sorted({it.n for a in S["asigs"] if a.incluir and a.no_traducir is True and a.rol != "traduccion" for it in [ns._item_de(plan, a)] if it is not None})
        cvl_trads = [t for o, t, it in _pares_a_revisar(S, plan) if it.clave == "CVL"]
        confirmadas = [(S["firma"].get(t.id) or {}) for t in cvl_trads]
        if cvl_trads and all(c.get("ok") for c in confirmadas):
            ctx["firma_confirmada"] = True
            ctx["firma_confirmada_por"] = next((c.get("quien") for c in confirmadas if c.get("quien")), "")
    return ctx


def _paso_auditor(ctx: dict, S: dict, plan: "nt.Plan", datos: dict, veredictos: Dict[str, str]):
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    if not na.activo(ss, "auditor_someter"):
        st.info("El agente «Auditor de SOMETER» está apagado en tu cuenta (lo enciendes en «🤖 Equipo de agentes»).")
        return
    q = mui._quien("auditor_someter")
    st.markdown("<div class='ag-fila'>" + mui._cara("auditor_someter", "reposo", 64) + "<p>" + (f"{_esc(q)}, el auditor, " if q else "El auditor ")
                + "relee la carpeta SOMETER <b>tal como la recibiría la Oficina Virtual</b>: los archivos, los ítems, los folios contra la columna FOLIO del formulario, los idiomas y que la "
                "traducción del CVL sea oficial. Solo avisa: no cambia nada.</p></div>", unsafe_allow_html=True)
    pc = bool(S.get("_carpeta"))
    hay_armada = bool(S.get("someter")) and (ne.hay_someter(S["_carpeta"]["tramite"]) if pc else bool(S["zip_someter"]))
    opciones = ["La carpeta SOMETER del trámite (la que armé en el paso ⑤)" if pc else "La carpeta SOMETER que armé en el paso ⑤", "Otra carpeta SOMETER (la subo como ZIP o PDF)"]
    origen = st.radio("¿Qué auditamos?", opciones, index=0, horizontal=True, key="nsui_aud_origen", label_visibility="collapsed")
    carpeta: Dict[str, bytes] = {}
    de_lo_armado = origen == opciones[0]
    if de_lo_armado:
        if not hay_armada:
            st.info("Todavía no has armado SOMETER (paso ⑤). Puedes auditar una carpeta que ya tengas: elige la otra opción.")
        elif S["someter"]["sig"] != _firma_estado(S, f"s|{S['someter']['producto']}|{plan.hoja}"):
            st.warning("Cambiaste algo después de armar: vuelve a armar SOMETER (paso ⑤) para auditar lo que hay ahora.")
    else:
        subidos = st.file_uploader("ZIP de SOMETER, o los PDF y el Excel del formulario", type=["zip", "pdf", "xlsx", "xlsm"], accept_multiple_files=True, key="nsui_aud_up")
        carpeta = _carpeta_subida(subidos)
        if subidos:
            st.caption(f"{len(carpeta)} archivo(s) para auditar.")
    puede = (de_lo_armado and hay_armada) or (not de_lo_armado and bool(carpeta))
    if st.button("🧾 Auditar SOMETER", type="primary", use_container_width=True, key="nsui_btn_auditar", disabled=not puede):
        if de_lo_armado:
            carpeta = ne.leer_someter(S["_carpeta"]["tramite"]) if pc else nau.archivos_de_zip(S["zip_someter"])     # en el PC se lee lo que hay en el disco: también lo que se cambió a mano
        barra = st.progress(0.0, text="Revisando…")

        def avance(a, b, txt):
            barra.progress(min(a / max(b, 1), 1.0) * 0.95, text=txt)

        with st.spinner("Auditando la carpeta (los escaneados se pasan por OCR)…"):
            aud = nau.auditar(plan, carpeta, _contexto_auditoria(S, plan, datos, veredictos, de_lo_armado), usar_ocr=True, progreso=avance)
        barra.empty()
        imgs = {}
        for t in aud.traducciones:                                        # las hojas que hay que mirar, dibujadas ahora (después ya no se tiene la carpeta)
            pdf = carpeta.get(t["archivo"])
            if t["item"] != ITEM_CVL or not pdf:
                continue
            for p in (t.get("paginas_a_mirar") or [])[:2]:
                png = _png_pagina(S, pdf, p, f"aud{S['aud_n']}|{t['archivo']}")
                if png:
                    imgs[(t["archivo"], p)] = png
        S["aud_imagenes"], S["auditoria"], S["aud_n"], S["aud_armada"] = imgs, aud, S["aud_n"] + 1, de_lo_armado
        S["corrida_auditor"] = na.registrar_corrida(ss, "auditor_someter", aud.veredicto, f"{len(carpeta)} archivo(s)", usuario)
        _registrar(ctx, f"Creación de Dossier guiada — auditoría de SOMETER: {aud.veredicto}", len(carpeta))
        st.rerun()
    aud = S.get("auditoria")
    if aud is not None:
        _mostrar_auditoria(ctx, S, plan, aud)


def _mostrar_auditoria(ctx: dict, S: dict, plan: "nt.Plan", aud: "nau.Auditoria"):
    usuario = ctx.get("usuario", "")
    clase, icono = {nau.LISTO: ("ns-verde", "✅"), nau.REVISAR_ANTES: ("ns-ambar", "🟡"), nau.NO_RADICAR: ("ns-rojo", "⛔")}[aud.veredicto]
    c = aud.conteo()
    _banner(clase, icono, aud.veredicto, f"{c[nau.OK]} cumplen · {c[nau.MAL]} no cumplen · {c[nau.REV]} por revisar · {c[nau.NOTA]} notas")
    # ---- la traducción oficial del CVL: se muestran las hojas y la persona confirma
    cvl = [t for t in aud.traducciones if t["item"] == ITEM_CVL]
    if cvl:
        st.markdown("##### 🌐 Traducción oficial del CVL")
        for t in cvl:
            r = t["resultado"]
            (st.success if r.veredicto == ntr.SIRVE else st.warning if r.veredicto == ntr.REVISAR else st.error)(
                f"{t['nombre']}: {r.veredicto}" + ("" if t.get("pagina_constancia") else " — en el texto no aparece la constancia del traductor oficial"))
            pags = [p for p in (t.get("paginas_a_mirar") or [])[:2] if (t["archivo"], p) in S["aud_imagenes"]]
            if pags:
                cols = st.columns(2)
                for col, p in zip(cols, pags):
                    col.image(S["aud_imagenes"][(t["archivo"], p)], caption=f"{t['archivo']} — página {p}", use_container_width=True)
        hay_constancia = any(t.get("pagina_constancia") for t in cvl)
        actual = bool(aud.firma_confirmada)
        conf = st.checkbox("Miré la hoja de la constancia: lleva la firma y el sello del traductor oficial", value=actual, key=f"nsui_aud_firma_{S['aud_n']}",
                           disabled=not hay_constancia, help="Sin constancia del traductor oficial en el texto no se puede confirmar: hay que pedirla." if not hay_constancia else None)
        if conf != actual:
            nau.confirmar_firma(aud, conf, usuario)
            if S["aud_armada"]:                                            # lo armado aquí: que el paso ④ diga lo mismo
                for o, t, it in _pares_a_revisar(S, plan):
                    if it.clave == "CVL":
                        S["firma"][t.id] = {"ok": conf, "quien": usuario if conf else ""}
            st.rerun()
        if aud.firma_confirmada and aud.firma_confirmada_por:
            st.caption(f"Confirmado por {aud.firma_confirmada_por}.")
    # ---- hallazgos por grupo
    orden = {nau.MAL: 0, nau.REV: 1, nau.NOTA: 2, nau.OK: 3}
    clases = {nau.MAL: "mal", nau.REV: "rev", nau.OK: "ok", nau.NOTA: ""}
    for g, titulo in nau.GRUPOS.items():
        hs = sorted([h for h in aud.hallazgos if h.grupo == g], key=lambda h: (orden.get(h.estado, 9), h.item if h.item is not None else 99, h.codigo))
        if not hs:
            continue
        n_mal, n_rev = sum(h.estado == nau.MAL for h in hs), sum(h.estado == nau.REV for h in hs)
        with st.expander(f"{titulo} — {n_mal} ⛔ · {n_rev} 🟡 · {sum(h.estado == nau.OK for h in hs)} ✅", expanded=bool(n_mal or n_rev)):
            for h in hs:
                st.markdown(f"<div class='ns-hallazgo {clases.get(h.estado, '')}'><b>{nau.ICONO.get(h.estado, '')} {_esc(h.titulo)}</b>"
                            + (f"<small>{_esc(h.detalle)}</small>" if h.detalle else "") + (f"<small>👉 {_esc(h.como_arreglar)}</small>" if h.como_arreglar else "") + "</div>", unsafe_allow_html=True)
    with st.expander("📁 Archivos revisados", expanded=False):
        st.dataframe(_tabla(aud.archivos), hide_index=True, use_container_width=True)
    st.download_button("📥 Informe de la auditoría (Excel)", data=nau.auditoria_a_excel(aud), file_name="Auditoria SOMETER.xlsx", mime=XLSX_MIME, use_container_width=True, key=f"nsui_dl_aud_{S['aud_n']}")
    if S["corrida_auditor"]:
        with st.expander("¿La auditoría acertó? Cuéntale al equipo"):
            mui._valoracion("auditor_someter", S["corrida_auditor"], "auditor", usuario, "Esto ayuda a afinar lo que revisa el auditor.")


# =============================================================================================
#  La pantalla
# =============================================================================================
def _reiniciar() -> dict:
    """Modo PC: borra todo lo de la pantalla (y los valores de sus controles) para abrir otro trámite desde cero. Devuelve el estado nuevo."""
    ss = st.session_state
    for k in [k for k in ss.keys() if isinstance(k, str) and k.startswith("nsui_")]:
        del ss[k]
    ss["nsui"] = {}
    return _S()


def render(ctx: dict):
    ss = st.session_state
    st.markdown(mui.CSS + CSS, unsafe_allow_html=True)
    ctx_mesa = ctx.get("mesa") or ctx
    mui._preparar(ctx_mesa)
    tramite = int(ctx.get("tramite") or 1)
    if tramite not in (1, 3):
        st.info("La guía cubre por ahora el registro nuevo de dispositivos médicos y de equipos biomédicos.")
        return
    S = _S()
    S.pop("_vistos", None)
    q = mui._quien("armador")
    pc = nue.activo()
    paso_dossier = ("la carpeta <b>DOSSIER se organiza sola</b> con los nombres de Tree" if pc else "<b>bajas la carpeta DOSSIER en un ZIP</b> lista para descomprimir")
    st.markdown(f"<div class='ag-fila'>{mui._cara('armador', 'reposo', 72)}<p>El recorrido de Tree{(' con ' + _esc(q) + ', el armador') if q else ''}: <b>subes los documentos</b>"
                f"{' (quedan guardados en la carpeta del trámite)' if pc else ''}, te digo qué falta (y si solo faltan las traducciones, te las pido), {paso_dossier}, subes tus traducciones y armo "
                "<b>SOMETER con un solo PDF por ítem</b>; al final el auditor lo revisa como lo recibiría el INVIMA. Los agentes solo avisan: no llenan el formulario.</p></div>", unsafe_allow_html=True)
    if na.aviso_persistencia(ss):
        st.caption("⚠️ " + na.aviso_persistencia(ss))
    if pc and not nue.panel(ctx, S, _reiniciar):                         # modo PC: primero se elige el trámite (su carpeta); si no hay uno abierto, solo se ve el selector
        return
    if pc:
        ne.refrescar_formularios(S)                                      # el formulario se vuelve a leer del disco si la persona lo editó en Excel
    banner = st.container()
    tabs = st.tabs(PASOS)
    with tabs[0]:
        plan, datos = _paso_tramite(ctx, tramite)
    if not na.activo(ss, "armador"):
        with banner:
            st.info("El agente «Armador del DOSSIER y SOMETER» está apagado en tu cuenta: la pantalla guiada no arma nada. Enciéndelo en «🤖 Equipo de agentes» o usa las «Herramientas sueltas».")
        return
    with tabs[1]:
        _paso_documentos(ctx, S, plan)
    _actualizar(S, plan)
    veredictos = _veredictos(S)
    est = ns.estado_tramite(plan, S["asigs"], S["an"], veredictos, bool(S["form_xlsx"]), bool(S["form_pdf"]), _exigir(S))
    prob = _problemas_cvl(S, plan) if est.codigo == "listo" else []
    with banner:
        _banner_estado(est, S, prob)
    with tabs[2]:
        _paso_estado(ctx, S, plan, est, veredictos, datos)
    with tabs[3]:
        _paso_traducciones(ctx, S, plan, est)
    with tabs[4]:
        _paso_someter(ctx, S, plan, est, datos, prob)
    with tabs[5]:
        _paso_auditor(ctx, S, plan, datos, veredictos)
    if pc and S.get("_carpeta"):                                          # al final de la vuelta: organizar DOSSIER con los nombres de Tree y guardar lo que cambió
        try:
            deseados = ns.nombres_dossier(plan, S["asigs"], S["an"])
        except Exception as e:                                           # noqa: BLE001
            st.warning(f"No pude calcular los nombres de DOSSIER ({type(e).__name__}: {e}). Lo demás se guarda igual.")
            deseados = None
        nue.cierre(ctx, S, deseados)

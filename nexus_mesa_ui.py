# -*- coding: utf-8 -*-
"""
nexus_mesa_ui.py — Pantallas de NexusCore para la Mesa de trámite y el panel de agentes (Streamlit).

    render_mesa_tramite(ctx)    «🗂️ Mesa de trámite»: plan del trámite, FM007 recortado y revisión de documentos (un agente por tipo de documento, con los datos del trámite compartidos)
    render_panel_agentes(ctx)   «🤖 Equipo de agentes» (lo ven todos los usuarios y cada uno enciende o apaga los suyos): quién es cada agente, su cara y cómo les ha ido

`ctx` (lo entrega app.py; así este archivo no depende de nada de la app):
    usuario                  nombre de quien trabaja (para el historial)
    ia_leer                  función (system_prompt, mensaje, pdf_bytes) -> texto, que lee un PDF con la IA (Gemini)
    ia_leer_fuerte           (opcional) lo mismo con un modelo más fuerte: solo se usa cuando lo que leyó la IA no cuadra con el texto del PDF
    es_admin                 True si quien trabaja es el administrador (ve además qué tiene apagado cada usuario; encender o apagar agentes lo puede hacer cada quien)
    obtener_o_crear_hoja     función (nombre, encabezados) -> hoja de Google (para guardar interruptores e historial)

Las caras (nexus_rostros.py) son opcionales: si ese archivo no está, la pantalla funciona igual, sin dibujos.
"""
from __future__ import annotations

VERSION = "1.0"

import dataclasses
import hashlib
import html
import re
import time
import unicodedata
from pathlib import PurePath

import pandas as pd
import streamlit as st

import nexus_agentes as na
import nexus_cvl as ncv
import nexus_doc as nd
import nexus_refs as nr
import nexus_tramite as nt

CSS = """<style>
.mt-badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:700;white-space:nowrap}
.mt-ok{background:#dcfce7;color:#166534}.mt-cond{background:#fef9c3;color:#854d0e}.mt-no{background:#f1f5f9;color:#64748b}
.mt-mal{background:#fee2e2;color:#991b1b}.mt-info{background:#e0f2fe;color:#075985}
.mt-tabla{width:100%;border-collapse:collapse;font-size:14px;margin:6px 0 12px 0}
.mt-tabla th{background:#0b1d3a;color:#fff;text-align:left;padding:8px 10px;font-weight:600}
.mt-tabla td{border-bottom:1px solid #e2e8f0;padding:8px 10px;vertical-align:top}
.mt-tabla tr.mt-grupo td{background:#eff6ff;font-weight:700;color:#0b1d3a;border-bottom:1px solid #bfdbfe}
.mt-sigla{color:#64748b;font-size:12px;margin-left:6px}.mt-art{color:#64748b;font-size:12px}
.mt-nota{color:#334155;font-size:13px;margin-top:2px}.mt-cond-txt{color:#854d0e;font-size:13px;margin-top:2px}
.mt-tabla details{margin-top:4px;font-size:12px;color:#475569}.mt-tabla summary{cursor:pointer;color:#0369a1}
.mt-org{display:flex;flex-direction:column;align-items:center;gap:4px;margin:8px 0 14px 0}
.mt-org .nodo{border:2px solid #16a34a;background:#f0fdf4;border-radius:10px;padding:8px 16px;text-align:center;font-size:14px;min-width:260px;max-width:92%}
.mt-org .nodo.off{border-color:#cbd5e1;background:#f8fafc;color:#64748b}
.mt-org .nodo.persona{border-color:#0b1d3a;background:#eff6ff}
.mt-org .nodo small{display:block;color:#475569;font-size:12px}
.mt-org .flecha{color:#94a3b8;font-size:18px;line-height:14px}
.mt-org .fila{display:flex;gap:10px;flex-wrap:wrap;justify-content:center}
.mt-org .nodo.cara{display:flex;align-items:center;gap:10px;text-align:left;min-width:0}
.mt-org .nodo.cara .ntxt{display:block}
.ag-rostro{border-radius:50%;box-shadow:0 2px 8px rgba(15,23,42,.20);background:#fff;vertical-align:middle;flex:0 0 auto}
.ag-fila{display:flex;align-items:center;gap:14px;margin:2px 0 8px 0}.ag-fila p{margin:0;color:#475569}
.ag-chips{display:flex;flex-wrap:wrap;gap:8px 14px;margin:2px 0 10px 0}
.ag-chip{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:#334155;background:#f8fafc;border:1px solid #e2e8f0;border-radius:999px;padding:2px 12px 2px 3px}
.ag-chip.off{color:#94a3b8;background:#f1f5f9}
.ag-leyendo{display:flex;align-items:center;gap:14px;border:1px solid #bae6fd;background:#f0f9ff;border-radius:12px;padding:10px 14px;margin:6px 0}
.ag-leyendo .tx{font-size:14px;color:#0c4a6e}.ag-leyendo .tx small{display:block;color:#475569;font-size:12px}
.ag-leyendo .pun::after{content:"";animation:ag-puntos 1.4s steps(1,end) infinite}
@keyframes ag-puntos{0%{content:""}25%{content:"."}50%{content:".."}75%,100%{content:"..."}}
.ag-cab{display:flex;align-items:center;gap:12px}.ag-cab b{font-size:16px}
@media (prefers-reduced-motion:reduce){.ag-leyendo .pun::after{animation:none;content:"…"}}
</style>"""


def _esc(t) -> str:
    """Texto seguro para meter en HTML (y sin que Streamlit lo tome por una fórmula con «$»)."""
    return html.escape(str(t if t is not None else ""), quote=True).replace("$", "&#36;")


def _caja():
    try:
        return st.container(border=True)
    except TypeError:                                  # versiones viejas de Streamlit
        return st.container()


def _rostros():
    """El módulo de las caras, o None si no está (las caras son un adorno: nada depende de ellas)."""
    try:
        import nexus_rostros
        return nexus_rostros
    except Exception:                                  # noqa: BLE001
        return None


def _cara(clave: str, estado: str = "reposo", px: int = 56) -> str:
    """<img> con la cara del agente en ese estado («» si no hay módulo de caras o el agente no existe)."""
    nr = _rostros()
    if nr is None:
        return ""
    try:
        a = na.agente(clave)
        return nr.rostro_img(clave, estado, px, a.grupo)
    except Exception:                                  # noqa: BLE001
        return ""


def _quien(clave: str) -> str:
    """Cómo se llama el personaje del agente («Vera»), o «» si no hay caras."""
    nr = _rostros()
    if nr is None:
        return ""
    try:
        return nr.persona(clave, na.agente(clave).grupo).nombre
    except Exception:                                  # noqa: BLE001
        return ""


def _nombre_limpio(nombre: str) -> str:
    """El nombre del agente sin el emoji del principio (con cara, el emoji sobra)."""
    return re.sub(r"^[^\w]+", "", str(nombre or "")).strip()


def _estado_cara(veredicto: str) -> str:
    nr = _rostros()
    return nr.estado_de_veredicto(veredicto) if nr is not None else "reposo"


def _html_leyendo(clave: str, archivo: str, i: int, n: int) -> str:
    """El aviso «Vera está leyendo…» con su cara en modo lectura (se muestra mientras la IA lee)."""
    quien = _quien(clave) or "El agente"
    return (f'<div class="ag-leyendo">{_cara(clave, "leyendo", 64)}<div class="tx"><b>{_esc(quien)}</b> está leyendo <i>{_esc(archivo)}</i><span class="pun"></span>'
            f'<small>Documento {i + 1} de {n}. Si el PDF es un escaneo, también lo pasa por OCR; lo que no cuadra lo vuelve a mirar antes de opinar.</small></div></div>')


def _notas_lectura(lec: dict) -> list:
    """Frases cortas sobre cómo se leyó el PDF (escaneo/OCR) y si hubo segunda lectura con el modelo más fuerte."""
    notas = []
    modo, ocr, det = lec.get("modo"), lec.get("ocr") or "", lec.get("ocr_detalle") or ""
    if modo == "solo imagen (escaneado)":
        notas.append("El PDF es una imagen y no se pudo leer su texto: la IA lo leyó visualmente y no se pudo comprobar nada literal. Confirma lo importante mirando el documento."
                     + (f" ({det})" if ocr in ("no_disponible", "fallo") and det else ""))
    elif modo == "escaneado + OCR":
        notas.append(f"📷 El PDF es un escaneo: se leyó su texto con OCR ({lec.get('paginas_ocr') or '—'} pág.) y lo que citó la IA se comprobó contra ese texto. "
                     "El OCR puede equivocarse, por eso solo sirve para confirmar: nunca para decir «no sirve».")
    elif modo == "texto + OCR":
        notas.append(f"El PDF mezcla páginas con texto y páginas escaneadas; las {lec.get('paginas_ocr') or ''} escaneadas se leyeron con OCR (puede equivocarse: solo confirma).")
    if ocr == "parcial" and det:
        notas.append(f"OCR parcial: {det}")
    esc = lec.get("escalada")
    if esc == "resolvio":
        notas.append("🔎 Lo primero que leyó la IA no cuadraba con el texto del PDF; se volvió a leer con un modelo más fuerte y ahora sí cuadra.")
    elif esc == "mejoro":
        notas.append("🔎 Lo primero que leyó la IA no cuadraba con el texto del PDF; con un modelo más fuerte mejoró, pero aún queda algo por confirmar.")
    elif esc == "sin_cambio":
        notas.append("🔎 Lo que leyó la IA no cuadraba con el texto del PDF; se volvió a leer con un modelo más fuerte y siguió igual: confírmalo mirando el documento.")
    elif esc == "fallo":
        notas.append("🔎 Lo que leyó la IA no cuadraba con el texto del PDF y no se pudo hacer la segunda lectura con el modelo más fuerte: confírmalo mirando el documento.")
    return notas


def _slug_archivo(t: str, largo: int = 48) -> str:
    t = "".join(c for c in unicodedata.normalize("NFKD", str(t)) if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_")[:largo] or "tramite"


def _fabrica(ctx: dict):
    return lambda: na.crear_persistencia(ctx.get("obtener_o_crear_hoja"))


def _preparar(ctx: dict, forzar: bool = False):
    return na.preparar_sesion(st.session_state, _fabrica(ctx), forzar=forzar, usuario=ctx.get("usuario", ""))


def _valoracion(agente: str, id_corrida: str, clave: str, usuario: str, texto: str = "¿Qué tal salió?"):
    """Tres botones para valorar lo que hizo un agente; la valoración queda en el historial y alimenta «acertó / falsa alarma»."""
    ss = st.session_state
    previa = ss.get(f"_val_{clave}")
    st.caption(texto + (f"  ·  Registrado: **{na.ETIQUETA_RETRO[previa]}**" if previa else ""))
    cols = st.columns(3)
    for col, v in zip(cols, (na.ACERTO, na.FALSA_ALARMA, na.OMISION)):
        if col.button(na.ETIQUETA_RETRO[v], key=f"valorar_{clave}_{v}", use_container_width=True, type="primary" if previa == v else "secondary"):
            if na.registrar_retro(ss, agente, v, id_corrida, usuario=usuario):
                ss[f"_val_{clave}"] = v
                st.rerun()


# =============================================================================================
#  Mesa de trámite
# =============================================================================================
def render_mesa_tramite(ctx: dict):
    ss = st.session_state
    st.markdown(CSS, unsafe_allow_html=True)
    _preparar(ctx)
    quien = _quien("mesa")
    st.markdown(
        f"<div class='ag-fila'>{_cara('mesa', 'reposo', 72)}<p>Elige el trámite y la <b>mesa</b>{f' (con {_esc(quien)}, el gerente)' if quien else ''} te dice qué hojas del formulario FM007 se usan, "
        "qué documentos hay que reunir (con su condición, aunque hoy no apliquen), qué código de tarifa corresponde y qué alertas trae el formato. "
        "Los agentes <b>solo avisan</b>: no llenan el formulario ni mandan nada por su cuenta.</p></div>", unsafe_allow_html=True)
    est = na.estados(ss)
    equipo = [a for g in (na.G_GERENCIA, na.G_RIESGO, na.G_DOCUMENTO) for a in na.agentes_de(g, True)]
    if _rostros() is not None:
        st.markdown("<div class='ag-chips'>" + "".join(
            f"<span class='ag-chip{'' if est[a.clave] else ' off'}'>{_cara(a.clave, 'reposo' if est[a.clave] else 'apagado', 30)}{_esc(_quien(a.clave))}"
            f"<span style='color:#94a3b8'>· {_esc(_nombre_limpio(a.nombre).split(' — ')[0])}</span></span>" for a in equipo) + "</div>", unsafe_allow_html=True)
        st.caption("Equipo de hoy (en gris y dormido = lo apagaste tú en «🤖 Equipo de agentes»).")
    else:
        chips = [f"{'🟢' if est[a.clave] else '⚪'} {a.nombre}" for a in equipo]
        st.caption("Equipo de hoy: " + "  ·  ".join(chips) + "  (⚪ = lo apagaste tú)")
    if na.aviso_persistencia(ss):
        st.caption("⚠️ " + na.aviso_persistencia(ss))
    t1, t2, t3 = st.tabs(["🧭 Plan del trámite", "✂️ FM007 recortado", "🔎 Revisar un documento"])
    with t1:
        plan = _tab_plan(ctx)
    with t2:
        _tab_fm007(ctx, plan)
    with t3:
        _tab_documentos(ctx)


# ---- 1. plan --------------------------------------------------------------------------------
_TRI = {"no_se": "No sé todavía", "si": "Sí", "no": "No"}


def _campos_del_tramite(t: int) -> set:
    c = {"radica"}
    if t in (1, 2, 3, 4):
        c |= {"riesgo", "modalidad", "titular", "exencion"}
    if t in (1, 2):
        c |= {"implantable"}
    if t == 5:
        c |= {"producto", "modalidad", "letras"}
    return c


def _entrada_desde_pantalla(tramite: int) -> nt.Entrada:
    campos = _campos_del_tramite(tramite)
    v = {}
    cols = st.columns(3)
    widgets = []
    if "riesgo" in campos:
        widgets.append(("riesgo", lambda: st.selectbox("Riesgo del producto", ["", "I", "IIA", "IIB", "III"],
                                                       format_func=lambda x: "Aún no lo sé" if not x else nt.ETIQUETA_RIESGO[x], key="mesa_riesgo")))
    if "producto" in campos:
        widgets.append(("producto", lambda: st.radio("Tipo de producto", ["DM", "EB"], format_func=lambda x: "Dispositivo médico" if x == "DM" else "Equipo biomédico",
                                                    horizontal=True, key="mesa_producto")))
    if "modalidad" in campos:
        widgets.append(("modalidad", lambda: st.selectbox("Modalidad del registro", nt.MODALIDADES, index=nt.MODALIDADES.index(nt.MODALIDAD_DEFECTO),
                                                           key="mesa_modalidad", help="Define si es un producto importado (CVL, autorización del fabricante, historial comercial) o de fabricación nacional.")))
    if "titular" in campos:
        widgets.append(("titular", lambda: st.selectbox("Titular del registro", ["no_se", "nacional", "extranjero"],
                                                         format_func={"no_se": "No sé todavía", "nacional": "Colombiano", "extranjero": "Extranjero"}.get, key="mesa_titular",
                                                         help="Con titular colombiano basta la cámara de comercio; con extranjero piden más.")))
    if "radica" in campos:
        widgets.append(("radica", lambda: st.selectbox("¿Quién presenta la solicitud?", ["no_se", "tree", "apoderado"],
                                                        format_func={"no_se": "No sé todavía", "tree": "Tree, a nombre del cliente", "apoderado": "Un tercero, como apoderado"}.get,
                                                        key="mesa_radica", help="El poder solo se pide si un tercero presenta la solicitud como apoderado.")))
    if "implantable" in campos:
        widgets.append(("implantable", lambda: st.selectbox("¿Es un dispositivo implantable?", ["no_se", "si", "no"], format_func=_TRI.get, key="mesa_implantable",
                                                             help="Permanece más de 30 días en el cuerpo. Si es riesgo IIb o III lleva tarjeta implantable.")))
    for i, (k, f) in enumerate(widgets):
        with cols[i % 3]:
            v[k] = f()
    if "exencion" in campos:
        v["exencion_micro"] = st.checkbox("El titular se acoge a la exención de tarifa por microempresa (Ley 2069 de 2020)", key="mesa_exencion")
    if "letras" in campos:
        v["letras"] = tuple(st.multiselect("Códigos de la modificación (los del formulario, de la A a la Z3)", nt.codigos_en_orden(), format_func=nt.etiqueta_codigo,
                                           key="mesa_letras", placeholder="Elige uno o varios códigos…"))
    return nt.Entrada(tramite=tramite, **v)


def _badge_estado(a: nt.ItemAnexo) -> str:
    if a.estado == nt.OBL:
        return '<span class="mt-badge mt-ok">Obligatorio</span>'
    if a.estado == nt.NA:
        return '<span class="mt-badge mt-no">No aplica</span>'
    if a.aplica is True:
        return '<span class="mt-badge mt-cond">Condicional · aplica</span>'
    if a.aplica is False:
        return '<span class="mt-badge mt-no">Condicional · hoy no aplica</span>'
    return '<span class="mt-badge mt-info">Condicional · por confirmar</span>'


def _tabla_plan_html(p: nt.Plan, mostrar_na: bool) -> str:
    filas = []
    grupo_prev = None
    for a in p.anexos:
        if a.estado == nt.NA and not mostrar_na:
            continue
        if a.grupo and a.grupo != grupo_prev:
            filas.append(f'<tr class="mt-grupo"><td colspan="4">{_esc(a.grupo)}</td></tr>')
        grupo_prev = a.grupo or grupo_prev
        detalle = ""
        if a.condicion:
            etq = "Salvedad" if a.estado == nt.OBL else "Condición"
            detalle += f'<div class="mt-cond-txt"><b>{etq}:</b> {_esc(a.condicion)}</div>'
        if a.nota:
            detalle += f'<div class="mt-nota">{_esc(a.nota)}</div>'
        if a.criterio:
            detalle += f'<details><summary>Texto del formato</summary>{_esc(a.criterio).replace(chr(10), "<br>")}</details>'
        doc = f"<b>{_esc(a.titulo)}</b><span class=\"mt-sigla\">{_esc(a.clave)}</span>" + (f'<div class="mt-art">{_esc(a.art)}</div>' if a.art else "")
        filas.append(f"<tr><td>{_esc(a.n) if a.n is not None else ''}</td><td>{doc}</td><td>{_badge_estado(a)}</td><td>{detalle}</td></tr>")
    if not filas:
        return "<p style='color:#64748b'>No hay documentos para mostrar con lo elegido.</p>"
    return ('<table class="mt-tabla"><thead><tr><th style="width:44px">N°</th><th>Documento</th><th style="width:190px">Estado</th><th>Condición y criterio</th></tr></thead><tbody>'
            + "".join(filas) + "</tbody></table>")


def _tabla_consolidada_html(p: nt.Plan) -> str:
    filas = [f"<tr><td><b>{_esc(c['titulo'])}</b><span class=\"mt-sigla\">{_esc(c['clave'])}</span></td><td>{_esc(' · '.join(c['grupos']) or 'Todas')}</td></tr>"
             for c in p.consolidado()]
    return ('<table class="mt-tabla"><thead><tr><th>Documento (se reúne una sola vez)</th><th>Sirve para</th></tr></thead><tbody>' + "".join(filas) + "</tbody></table>")


def _tarifa_html(p: nt.Plan) -> str:
    t = p.tarifa or {}
    if not t.get("codigo"):
        return "<p style='color:#64748b'>" + _esc((t.get("notas") or ["Sin código de tarifa para este trámite."])[0]) + "</p>"
    partes = [f"<b>Código de la tasa:</b> {_esc(t['codigo'])}"]
    for o in t.get("otros") or []:
        partes.append(f"<b>Otro código:</b> {_esc(o)}")
    if t.get("excepcion"):
        partes.append(f"<b>Exención microempresa:</b> {_esc(t['excepcion'])}")
    if t.get("pyme"):
        pq = ", ".join(f"{k}% → {v}" for k, v in t["pyme"]["pequeña"].items())
        md = ", ".join(f"{k}% → {v}" for k, v in t["pyme"]["mediana"].items())
        partes.append(f"<b>Pyme</b> (solo registro nuevo): pequeña {_esc(pq)} · mediana {_esc(md)}")
    return "<p>" + " &nbsp;·&nbsp; ".join(partes) + "</p>"


def _tab_plan(ctx: dict) -> nt.Plan:
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    st.markdown("##### 1. ¿Qué trámite es?")
    tramite = st.selectbox("Trámite (numeración de INFORMACIÓN BÁSICA 1.3 del FM007)", nt.ORDEN_TRAMITES, format_func=lambda n: f"{n}. {nt.NOMBRE_CORTO[n]}", key="mesa_tramite",
                           label_visibility="collapsed")
    st.caption("Los tres que más se hacen (modificación, equipo biomédico y dispositivo médico nuevos) van primero.")
    st.markdown("##### 2. Lo que se sabe del producto")
    entrada = _entrada_desde_pantalla(tramite)
    plan, avisos = na.construir_plan_con_agentes(ss, entrada)
    for a in avisos:
        st.warning(a)

    st.markdown("---")
    st.markdown(f"#### 📋 {_esc(plan.titulo)}")
    st.markdown(f"<p style='color:#475569'>Hoja del formulario: <b>{_esc(plan.hoja.strip())}</b>"
                + (f" &nbsp;·&nbsp; {_esc(plan.control)}" if plan.control else "") + "</p>", unsafe_allow_html=True)
    for f in plan.faltan:
        st.warning(f)
    a_pedir = [a for a in plan.anexos if a.estado == nt.OBL]
    c_aplica = [a for a in plan.anexos if a.estado == nt.COND and a.aplica is True]
    c_conf = [a for a in plan.anexos if a.estado == nt.COND and a.aplica is None]
    c_no = [a for a in plan.anexos if a.estado == nt.COND and a.aplica is False]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Obligatorios", len(a_pedir))
    k2.metric("Condicionales que aplican", len(c_aplica))
    k3.metric("Por confirmar", len(c_conf))
    k4.metric("Hoy no aplican", len(c_no))

    consolidado = False
    if plan.bloques:
        st.markdown("**Bloques de la modificación:** " + " · ".join(f"{'/'.join(b['codigos'])} ({'legal' if b['tipo'] == 'legal' else 'técnica'})" for b in plan.bloques))
        consolidado = st.toggle("Ver como lista única de documentos (sin repetir los que sirven a varios bloques)", key="mesa_consolidado")
    mostrar_na = st.checkbox("Mostrar también lo que el formato no pide para este caso", key="mesa_mostrar_na")
    st.markdown(_tabla_consolidada_html(plan) if consolidado else _tabla_plan_html(plan, mostrar_na), unsafe_allow_html=True)

    st.markdown("##### 💲 Tarifa")
    st.markdown(_tarifa_html(plan), unsafe_allow_html=True)
    with st.expander("Notas de la tarifa", expanded=False):
        for n in (plan.tarifa or {}).get("notas", []):
            st.markdown(f"- {n}")
    if plan.alertas:
        with st.expander(f"⚠️ Alertas y notas del formato ({len(plan.alertas)})", expanded=True):
            for a in plan.alertas:
                st.markdown(f"- {a}")

    c1, c2 = st.columns([1, 2])
    with c1:
        nombre = f"Plan_{plan.entrada.tramite}_{_slug_archivo(nt.NOMBRE_CORTO[plan.entrada.tramite], 60)}.xlsx"
        st.download_button("📥 Descargar el plan (Excel)", data=nt.plan_a_excel(plan), file_name=nombre,
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key="mesa_dl_plan",
                           on_click=na.registrar_corrida, args=(ss, "mesa", "plan descargado", plan.titulo, usuario))
    with c2:
        st.caption("Los requisitos condicionales aparecen siempre con su condición, aunque hoy no apliquen. Lo que depende de un dato que falta queda «por confirmar».")
    with st.expander("¿El plan salió bien? Cuéntale al equipo"):
        _valoracion("mesa", "", "plan", usuario, "Esto ayuda a afinar las reglas de la mesa y del agente de riesgo.")
    return plan


# ---- 2. FM007 recortado -----------------------------------------------------------------------
def _tab_fm007(ctx: dict, plan: nt.Plan):
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    st.markdown(
        "<p style='color:#475569;'>Sube el <b>FM007 en blanco</b> (el Excel de INVIMA) y te devuelvo una copia en la que solo quedan a la vista "
        "<b>INFORMACIÓN BÁSICA</b> y la hoja de este trámite. Las demás hojas <b>se ocultan, no se borran</b> (así no se rompen listas ni fórmulas) y "
        "todo lo demás del archivo queda igual. Para volver a verlas: clic derecho en una pestaña → <i>Mostrar</i>.</p>", unsafe_allow_html=True)
    st.markdown(f"**Trámite del plan:** {_esc(plan.titulo)}", unsafe_allow_html=True)
    st.caption("Para cambiar de trámite, producto o códigos de modificación, vuelve a la pestaña «Plan del trámite»: aquí se usa lo que quedó elegido allá.")
    c1, c2 = st.columns(2)
    dejar_ins = c1.checkbox("Dejar a la vista el INSTRUCTIVO", key="mesa_dejar_ins")
    dejar_not = c2.checkbox("Dejar a la vista NOTIFICACIÓN ELECTRÓNICA", key="mesa_dejar_not",
                            help="INFORMACIÓN BÁSICA tiene un enlace «Ver condiciones» que apunta a esa hoja: si la ocultas, el enlace no lleva a ninguna parte.")
    plan2 = nt.construir_plan(dataclasses.replace(plan.entrada, dejar_instructivo=dejar_ins, dejar_notificacion=dejar_not))
    with st.expander(f"Hojas que quedarán a la vista ({len(plan2.hojas_visibles)}) y las que se ocultan ({len(plan2.hojas_ocultas)})"):
        st.markdown("**A la vista:** " + " · ".join(h.strip() for h in plan2.hojas_visibles))
        st.markdown("**Se ocultan:** " + " · ".join(h.strip() for h in plan2.hojas_ocultas))
        st.caption("PROGRAMACION y LISTAS DESPLEGABLES PC ya vienen ocultas en el formato y no se tocan.")
    f = st.file_uploader("FM007 en blanco (.xlsx)", type=["xlsx"], key="mesa_fm007_up")
    if f is None:
        st.info("Sube el formulario para generar la copia recortada.")
        return
    datos = f.getvalue()
    h = hashlib.sha256(datos).hexdigest()[:16]
    try:
        info = nt.analizar_fm007(datos)
    except nt.ErrorFM007 as e:
        st.error(f"No pude leer ese archivo: {e}")
        return
    st.caption(f"Formulario: {info['codigo'] or '—'} · versión {info['version'] or '—'} · emisión {info['emision'] or '—'} · {len(info['hojas'])} hojas")
    for a in info["avisos"]:
        st.warning(a)
    nombres = {x["nombre"] for x in info["hojas"]}
    faltan = [x for x in plan2.hojas_visibles if x not in nombres]
    if faltan:
        st.error("Este archivo no tiene la(s) hoja(s): " + ", ".join(x.strip() for x in faltan) + ". No se puede recortar.")
        return
    firma = (h, tuple(plan2.hojas_visibles))
    if st.button("✂️ Generar el FM007 recortado", key="mesa_fm007_go", type="primary", use_container_width=True):
        try:
            out, inf = nt.recortar_fm007(datos, plan2.hojas_visibles, nt.HOJA_BASICA)
        except nt.ErrorFM007 as e:
            st.error(f"No se pudo recortar: {e}")
            return
        base = PurePath(f.name).stem
        ss["mesa_fm007_out"] = {"firma": firma, "bytes": out, "info": inf,
                                "nombre": f"{base} - {plan.entrada.tramite}. {_slug_archivo(nt.NOMBRE_CORTO[plan.entrada.tramite], 60)}.xlsx"}
        na.registrar_corrida(ss, "mesa", "FM007 recortado", plan.titulo, usuario)
    out = ss.get("mesa_fm007_out")
    if not out:
        return
    if out["firma"] != firma:
        st.warning("Cambiaste el trámite, las opciones o el archivo desde que se generó la copia. Vuelve a generarla para que coincida.")
        return
    inf = out["info"]
    st.success(f"Listo: quedan a la vista {len(inf['visibles'])} hojas y {len(inf['ocultas'])} ocultas. El archivo abre en «{inf['activa'].strip()}».")
    st.download_button("📥 Descargar el FM007 recortado", data=out["bytes"], file_name=out["nombre"],
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key="mesa_dl_fm007")
    st.caption("Solo se cambió qué hojas se ven (y cuál abre primero). No se llenó ningún dato del formulario.")


# ---- 3. revisar un documento ---------------------------------------------------------------------
def _marca_ver(v, lec: dict | None = None) -> str:
    ocr = bool(lec and lec.get("paginas_ocr"))
    if v is True:
        return "✅ confirmado en el texto del PDF" + (" (con OCR)" if ocr else "")
    if v is False:
        return "⚠️ no se encontró en el texto del PDF"
    return "➖ no apareció en el texto del OCR (puede ser un error del OCR)" if ocr else "➖ no se pudo comprobar (imagen)"


def _modo_texto(lec: dict) -> str:
    return {"texto + imagen": "PDF con texto: lo que citó la IA se comprobó contra el texto del archivo",
            "solo imagen (escaneado)": "PDF escaneado: leído solo como imagen, no se pudo comprobar el texto",
            "escaneado + OCR": "PDF escaneado: se leyó con OCR y lo que citó la IA se comprobó contra ese texto",
            "texto + OCR": "PDF con texto y páginas escaneadas (leídas con OCR)"}.get(lec.get("modo"), "")


def _cabecera_resultado(clave: str, icono: str, nombre: str, veredicto: str):
    """Encabezado de la tarjeta de un documento revisado: la cara del agente (con la expresión del veredicto) y el nombre del archivo."""
    quien = _quien(clave)
    cara = _cara(clave, _estado_cara(veredicto), 56)
    if cara:
        st.markdown(f"<div class='ag-cab'>{cara}<div><b>{_esc(nombre)}</b><br><span style='color:#64748b;font-size:12px'>revisado por {_esc(quien)}</span></div></div>", unsafe_allow_html=True)
    else:
        st.markdown(f"**{icono} {_esc(nombre)}**", unsafe_allow_html=True)


def _si_no(v) -> str:
    return "Sí" if v is True else ("No" if v is False else "No se sabe")


_TR = "mesa_datos_tr"          # los datos del trámite viven aquí: los widgets sueltos se borran al cambiar de pantalla y esta copia no


def _campo_tramite(clave: str, etiqueta: str, alto: int = 0, ayuda: str = "", marcador: str = "") -> str:
    """Un cuadro de los datos del trámite. El valor se guarda aparte para que no se pierda al ir a otra pantalla y volver."""
    ss = st.session_state
    guardado = ss.setdefault(_TR, {})
    key = f"mesa_tr_{clave}"
    if key not in ss:
        ss[key] = guardado.get(clave, "")
    if alto:
        v = st.text_area(etiqueta, key=key, height=alto, help=ayuda or None, placeholder=marcador or None)
    else:
        v = st.text_input(etiqueta, key=key, help=ayuda or None, placeholder=marcador or None)
    guardado[clave] = v
    return v


def _quitar_no_estan():
    """Deja en la lista de referencias solo las que algún CVL revisado no descartó (guarda la lista anterior para poder deshacer)."""
    ss = st.session_state
    quitar = {ncv._alnum(x) for x in (ss.get("mesa_cvl_no_estan") or [])}
    if not quitar:
        return
    actuales = nr.parsear(ss.get("mesa_tr_refs", ""))
    ss["mesa_tr_refs_antes"] = ss.get("mesa_tr_refs", "")
    ss["mesa_tr_refs"] = "\n".join(x for x in actuales if ncv._alnum(x) not in quitar)
    ss.setdefault(_TR, {})["refs"] = ss["mesa_tr_refs"]


def _guardar_no_estan(lista: list):
    """Guarda qué referencias descartó el CVL y, si cambió, vuelve a dibujar la pantalla: el bloque de datos va arriba y ya se dibujó con la lista anterior."""
    ss = st.session_state
    if list(ss.get("mesa_cvl_no_estan") or []) != list(lista):
        ss["mesa_cvl_no_estan"] = list(lista)
        st.rerun()


def _deshacer_quitar():
    ss = st.session_state
    if "mesa_tr_refs_antes" in ss:
        ss["mesa_tr_refs"] = ss.pop("mesa_tr_refs_antes")
        ss.setdefault(_TR, {})["refs"] = ss["mesa_tr_refs"]


def _datos_tramite() -> dict:
    """El bloque único de «Datos del trámite» de todos los agentes de documento. Devuelve lo que la persona escribió, tal como lo reciben los agentes."""
    ss = st.session_state
    guardado = ss.setdefault(_TR, {})
    if "mesa_tr_abierto" not in ss:                      # abierto la primera vez; se decide una sola vez por sesión para que no se pliegue mientras la persona escribe
        ss["mesa_tr_abierto"] = not any(guardado.get(k) for k in ("fab", "prod", "refs"))
    with st.expander("📋 Datos del trámite: se escriben una sola vez y los usan todos los agentes (opcional)", expanded=bool(ss["mesa_tr_abierto"])):
        st.caption("Con esto cada agente comprueba que el documento sea del fabricante, del producto y de las referencias del trámite. Lo que dejes en blanco no se comprueba. "
                   "Las referencias son las que ampara el CVL: **todos los documentos se revisan contra ellas** (el catálogo debe traerlas todas; el certificado de análisis o la "
                   "declaración de otro modelo no necesariamente).")
        a, b = st.columns(2)
        with a:
            fab = _campo_tramite("fab", "Fabricante(s) del trámite (uno por línea)", alto=80)
        with b:
            prod = _campo_tramite("prod", "Producto (como lo llama el fabricante)", marcador="Por ejemplo: escáner intraoral")
            st.caption("El fabricante y el producto sirven para ver si el documento es de ellos.")
        refs = _campo_tramite("refs", "Referencias del trámite: una por línea, o separadas por comas", alto=120,
                              ayuda="Pega aquí las referencias que ya confirmaste en el CVL (pueden ser cientos).")
        st.caption(f"{len(nr.parsear(refs))} referencia(s)" if nr.parsear(refs) else "Sin referencias")
        c, d = st.columns(2)
        with c:
            imp = _campo_tramite("imp", "Importador(es): «Razón social | Dirección | NIT», uno por línea", alto=80,
                                 ayuda="La dirección es la que figura en el CCAA o la cámara de comercio. Sirve para la autorización del fabricante y las etiquetas.")
        with d:
            acond = _campo_tramite("acond", "Acondicionador(es): «Razón social | Dirección | NIT», uno por línea", alto=80,
                                   ayuda="Déjalo vacío si el producto no se acondiciona en Colombia.")
    datos = {"fabricantes": fab, "producto": prod, "referencias": refs, "importadores": imp, "acondicionadores": acond}
    e = nd.normalizar_esperado(datos)
    if any((e["fabricantes"], e["producto"], e["referencias"], e["importadores"], e["acondicionadores"])):
        partes = [f"{len(e['fabricantes'])} fabricante(s)" if e["fabricantes"] else "", f"producto «{e['producto']}»" if e["producto"] else "",
                  f"{len(e['referencias'])} referencia(s)" if e["referencias"] else "", f"{len(e['importadores'])} importador(es)" if e["importadores"] else "",
                  f"{len(e['acondicionadores'])} acondicionador(es)" if e["acondicionadores"] else ""]
        st.caption("Datos del trámite: " + " · ".join(x for x in partes if x))
    # lo que descartó el CVL revisado: se ofrece fuera del cuadro plegable, para que se vea
    en_lista = {ncv._alnum(x) for x in e["referencias"]}
    no_estan = [x for x in (ss.get("mesa_cvl_no_estan") or []) if ncv._alnum(x) in en_lista]
    if no_estan:
        q1, q2 = st.columns([5, 2])
        q1.warning(f"El CVL que revisaste no trae {len(no_estan)} de las referencias de la lista: {nr.listar(no_estan)}. Los demás documentos se revisan contra la lista tal como está.")
        q2.button(f"✂️ Quitar las {len(no_estan)} que el CVL revisado no trae", key="mesa_tr_quitar", on_click=_quitar_no_estan, use_container_width=True,
                  help="Solo quita las que el CVL descartó con certeza (no aparecen en su texto); las que no se pudieron comprobar se quedan. Se puede deshacer.")
    if "mesa_tr_refs_antes" in ss:
        st.button("↩️ Deshacer el recorte de referencias", key="mesa_tr_deshacer", on_click=_deshacer_quitar)
    return datos


def _esperado_cvl(datos: dict) -> dict | None:
    """Los datos del trámite como los usa el agente CVL (fabricante, producto y referencias)."""
    e = nd.normalizar_esperado(datos)
    cvl = {"fabricante": e["fabricantes"][0] if e["fabricantes"] else "", "fabricantes": e["fabricantes"], "producto": e["producto"], "referencias": e["referencias"]}
    return cvl if any(cvl.values()) else None


def _tab_documentos(ctx: dict):
    agentes = na.agentes_de(na.G_DOCUMENTO, solo_construidos=True)
    st.markdown(f"<p style='color:#475569;'>Cada tipo de documento tiene su propio agente, con sus propios criterios: hoy hay <b>{len(agentes)}</b> listos (elige uno abajo) y los demás "
                "se irán sumando de uno en uno. La IA solo <b>lee</b> el documento; si sirve o no lo deciden tus criterios.</p>", unsafe_allow_html=True)
    datos = _datos_tramite()
    clave = st.selectbox("Tipo de documento", [a.clave for a in agentes], format_func=lambda c: na.agente(c).nombre, key="mesa_doc_tipo")
    if clave == "cvl":
        _revisar_cvl(ctx, datos)
        return
    try:
        espec = nd.especificacion(clave)
    except ImportError as e:                                          # el módulo del agente no se subió a GitHub junto con los demás
        st.error(f"Falta subir a GitHub el archivo de este agente. Detalle: {e}")
        return
    if espec is None:
        st.info("Este agente todavía no tiene pantalla de revisión.")
        return
    _revisar_documento(ctx, espec, datos)


def _revisar_cvl(ctx: dict, datos: dict | None = None):
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    if not na.activo(ss, "cvl"):
        st.info("El agente CVL está apagado en tu cuenta (lo enciendes en «🤖 Equipo de agentes»). Mientras tanto, el CVL se revisa a mano con tus 5 criterios.")
        return
    with st.expander("📜 Los 5 criterios del CVL", expanded=False):
        for r in na.agente("cvl").reglas:
            st.markdown(f"- {r}")
    ia = ctx.get("ia_leer")
    if ia is None:
        st.warning("La lectura con IA no está configurada en esta instalación.")
        return
    fecha = st.date_input("Fecha de revisión (vigente a esa fecha)", value=ncv.hoy_bogota(), key="mesa_cvl_fecha",
                          help="Por defecto es hoy. Cámbiala si quieres saber si el CVL seguirá vigente el día que se radique.")
    esperado = _esperado_cvl(datos or {})

    archivos = st.file_uploader("CVL (PDF), con su apostille", type=["pdf"], accept_multiple_files=True, key="mesa_cvl_up")
    store = ss.setdefault("mesa_cvl", {})
    actuales, vistos = [], set()
    for f in archivos or []:
        data = f.getvalue()
        h = hashlib.sha256(data).hexdigest()[:16]
        if h not in vistos:                                  # el mismo PDF subido dos veces se revisa una sola vez
            vistos.add(h)
            actuales.append((h, f.name, data))
    pendientes = [x for x in actuales if x[0] not in store]
    if actuales and st.button(f"🔎 Revisar con el agente CVL ({len(pendientes)} nuevo(s))" if pendientes else "🔎 Todo revisado", key="mesa_cvl_go",
                              type="primary", use_container_width=True, disabled=not pendientes):
        barra = st.progress(0.0, text="Leyendo los CVL…")
        aviso = st.empty()
        for i, (h, nombre, data) in enumerate(pendientes):
            if i:
                time.sleep(1.5)                                # espacia las llamadas a la IA (límite de peticiones por minuto)
            barra.progress(i / len(pendientes), text=f"Leyendo {nombre}…")
            aviso.markdown(_html_leyendo("cvl", nombre, i, len(pendientes)), unsafe_allow_html=True)
            lec = ncv.leer_cvl(data, ia, ctx.get("ia_leer_fuerte"))
            res = ncv.evaluar_lectura(lec, fecha, esperado)
            id_ = na.registrar_corrida(ss, "cvl", res.veredicto, nombre, usuario)
            store[h] = {"nombre": nombre, "lectura": lec, "ediciones": {}, "confirmado": False, "id": id_}
        aviso.empty()
        barra.empty()
        st.rerun()
    if not actuales:
        st.info("Sube uno o varios CVL en PDF (con el apostille dentro del mismo archivo).")
        _guardar_no_estan([])
        return
    resultados = []
    for h, nombre, _ in actuales:
        reg = store.get(h)
        if reg is None:
            continue
        res = ncv.evaluar_lectura(reg["lectura"], fecha, esperado, reg["ediciones"], reg["confirmado"])
        reg["veredicto"] = res.veredicto                     # lo lee «Creación de Dossier» (paso guiado) para saber qué documentos ya sirven
        resultados.append((nombre, res))
        _mostrar_resultado(h, nombre, reg, res, fecha, esperado, usuario, ia)
    cobs = [x for _, r in resultados for x in r.cobertura if x["que"] == "Referencia"]
    esta = {ncv._alnum(x["buscado"]) for x in cobs if x["estado"] == ncv.OK}
    no_esta, vistas = [], set()
    for x in cobs:                                                       # descartadas con certeza por TODOS los CVL revisados (las dudosas no se tocan)
        k = ncv._alnum(x["buscado"])
        if x["estado"] == ncv.MAL and k not in esta and k not in vistas:
            vistas.add(k)
            no_esta.append(x["buscado"])
    _guardar_no_estan(no_esta)                                           # el bloque «Datos del trámite» ofrece quitarlas de la lista
    if resultados:
        if len(resultados) > 1:
            st.markdown("##### Resumen")
            st.dataframe(pd.DataFrame([{"Archivo": n, "Veredicto": f"{r.icono} {r.veredicto}",
                                        "Motivo": (" ".join(r.motivos) if r.veredicto == ncv.NO_SIRVE else (r.error or " ".join(r.por_confirmar)) if r.veredicto == ncv.REVISAR else "Cumple los 5 criterios.")}
                                       for n, r in resultados]), hide_index=True, use_container_width=True)
        st.download_button("📥 Descargar el informe (Excel)", data=ncv.informe_xlsx(resultados), file_name=f"Revision_CVL_{fecha.isoformat()}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key="mesa_cvl_dl")


# ---- 3b. revisar un documento con un agente descrito por su especificación (Cámara de Comercio, CCAA…) ----------------
def _md(t) -> str:
    """Texto para st.error / st.warning / st.markdown: sin que «$» se tome por una fórmula."""
    return str(t if t is not None else "").replace("$", "\\$")


def _indice(lista, valor) -> int:
    try:
        return list(lista).index(valor)
    except ValueError:
        return 0


def _widget_campo(c: nd.Campo, key: str, valor=None, usar_defecto: bool = True):
    """Dibuja un campo según su tipo y devuelve lo que la persona puso (o lo que ya había)."""
    v = c.defecto if (valor is None and usar_defecto) else valor
    ayuda = c.ayuda or None
    if c.tipo == "marca":
        return st.checkbox(c.etiqueta, value=bool(v), key=key, help=ayuda)
    if c.tipo == "entero":
        return int(st.number_input(c.etiqueta, min_value=c.minimo, max_value=c.maximo, value=min(c.maximo, max(c.minimo, int(v or 0))), step=1, key=key, help=ayuda))
    if c.tipo == "si_no":
        return st.selectbox(c.etiqueta, [None, True, False], index=_indice([None, True, False], v), format_func=_si_no, key=key, help=ayuda)
    if c.tipo == "opcion":
        valores = [x for x, _ in c.opciones]
        nombres = dict(c.opciones)
        return st.selectbox(c.etiqueta, valores, index=_indice(valores, v), format_func=lambda x: nombres.get(x, str(x)), key=key, help=ayuda)
    if c.tipo == "multi":
        valores = [x for x, _ in c.opciones]
        nombres = dict(c.opciones)
        return list(st.multiselect(c.etiqueta, valores, default=[x for x in (v or ()) if x in valores], format_func=lambda x: nombres.get(x, str(x)), key=key, help=ayuda))
    return st.text_input(c.etiqueta, value="" if v is None else str(v), key=key, help=ayuda)         # texto y fecha (la fecha se valida al aplicar)


def _revisar_documento(ctx: dict, espec: nd.Espec, compartido: dict | None = None):
    """`compartido`: los datos del trámite que se escribieron arriba (los campos «compartidos» del agente salen de ahí y no se piden otra vez)."""
    ss = st.session_state
    usuario = ctx.get("usuario", "")
    clave, ag = espec.clave, na.agente(espec.clave)
    if not na.activo(ss, clave):
        st.info(f"El agente «{ag.nombre}» está apagado en tu cuenta (lo enciendes en «🤖 Equipo de agentes»). Mientras tanto, este documento se revisa a mano con tus criterios.")
        return
    with st.expander(f"{espec.icono} Los criterios de este agente", expanded=False):
        for r in ag.reglas:
            st.markdown(f"- {_md(r)}")
    ia = ctx.get("ia_leer")
    if ia is None:
        st.warning("La lectura con IA no está configurada en esta instalación.")
        return
    propios = [c for c in espec.esperado if not (compartido is not None and c.compartido)]
    if espec.usa_fecha:
        c1, c2 = st.columns([1, 2])
        fecha = c1.date_input(espec.fecha_etiqueta, value=nd.hoy_bogota(), key=f"doc_{clave}_fecha", help=espec.fecha_ayuda or None)
    else:
        c2, fecha = st.container(), nd.hoy_bogota()
    params, esperado = espec.params_por_defecto(), dict(compartido or {})
    if espec.params or propios:
        with c2, st.expander("Parámetros y datos propios de este agente (opcional)"):
            if espec.params:
                st.markdown("**Parámetros del agente**")
                for campo in espec.params:
                    params[campo.clave] = _widget_campo(campo, f"doc_{clave}_p_{campo.clave}")
            if propios:
                st.markdown("**Datos del trámite que solo usa este agente**")
                cols = st.columns(2)
                for i, campo in enumerate(propios):
                    with cols[i % 2]:
                        esperado[campo.clave] = _widget_campo(campo, f"doc_{clave}_e_{campo.clave}")

    archivos = st.file_uploader(espec.archivo_etiqueta, type=["pdf"], accept_multiple_files=True, key=f"doc_{clave}_up")
    store = ss.setdefault(f"mesa_{clave}", {})
    actuales, vistos = [], set()
    for f in archivos or []:
        data = f.getvalue()
        h = hashlib.sha256(data).hexdigest()[:16]
        if h not in vistos:                                  # el mismo PDF subido dos veces se revisa una sola vez
            vistos.add(h)
            actuales.append((h, f.name, data))
    pendientes = [x for x in actuales if x[0] not in store]
    if actuales and st.button(f"🔎 Revisar con el agente ({len(pendientes)} nuevo(s))" if pendientes else "🔎 Todo revisado", key=f"doc_{clave}_go",
                              type="primary", use_container_width=True, disabled=not pendientes):
        barra = st.progress(0.0, text="Leyendo los documentos…")
        aviso = st.empty()
        for i, (h, nombre, data) in enumerate(pendientes):
            if i:
                time.sleep(1.5)                                # espacia las llamadas a la IA (límite de peticiones por minuto)
            barra.progress(i / len(pendientes), text=f"Leyendo {nombre}…")
            aviso.markdown(_html_leyendo(clave, nombre, i, len(pendientes)), unsafe_allow_html=True)
            lec = nd.leer(espec, data, ia, ctx.get("ia_leer_fuerte"))
            res = nd.evaluar_lectura(espec, lec, fecha, esperado, params)
            id_ = na.registrar_corrida(ss, clave, res.veredicto, nombre, usuario)
            store[h] = {"nombre": nombre, "lectura": lec, "ediciones": {}, "confirmado": False, "id": id_}
        aviso.empty()
        barra.empty()
        st.rerun()
    if not actuales:
        st.info("Sube uno o varios documentos en PDF.")
        return
    resultados = []
    for h, nombre, _ in actuales:
        reg = store.get(h)
        if reg is None:
            continue
        res = nd.evaluar_lectura(espec, reg["lectura"], fecha, esperado, params, reg["ediciones"], reg["confirmado"])
        reg["veredicto"] = res.veredicto                     # lo lee «Creación de Dossier» (paso guiado) para saber qué documentos ya sirven
        resultados.append((nombre, res))
        _mostrar_resultado_doc(espec, h, nombre, reg, res, usuario)
    if resultados:
        if len(resultados) > 1:
            st.markdown("##### Resumen")
            st.dataframe(pd.DataFrame([{"Archivo": n, "Veredicto": f"{r.icono} {r.veredicto}",
                                        "Motivo": (" ".join(r.motivos) if r.veredicto == nd.NO_SIRVE else (r.error or " ".join(r.por_confirmar)) if r.veredicto == nd.REVISAR
                                                   else f"Cumple los {r.n_aplican} criterios que aplican.")} for n, r in resultados]), hide_index=True, use_container_width=True)
        conjunto = _resumen_conjunto(espec, resultados, esperado)
        st.download_button("📥 Descargar el informe (Excel)", data=nd.informe_xlsx(espec, resultados, conjunto), file_name=f"Revision_{espec.slug}_{fecha.isoformat()}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key=f"doc_{clave}_dl")


def _resumen_conjunto(espec: nd.Espec, resultados: list, esperado: dict) -> list:
    """Lo que cubren, juntos, todos los documentos revisados de este anexo (p. ej. las referencias del trámite que aparecen entre todos). Se muestra y se devuelve."""
    if not espec.resumen_conjunto or not resultados:
        return []
    try:
        lineas = list(espec.resumen_conjunto(resultados, esperado))
    except Exception as e:                                           # noqa: BLE001 — el resumen es un extra: si falla, la revisión de cada documento sigue
        st.caption(f"No pude armar el resumen de todos los documentos juntos ({type(e).__name__}).")
        return []
    if lineas:
        st.markdown("##### Todos los documentos juntos")
        for est_, txt in lineas:
            st.markdown(f"{nd.ICONO_ESTADO.get(est_, '•')} {_md(txt)}")
    return lineas


def _mostrar_resultado_doc(espec: nd.Espec, h: str, nombre: str, reg: dict, res: nd.ResultadoDoc, usuario: str):
    clave = espec.clave
    with _caja():
        _cabecera_resultado(clave, espec.icono, nombre, res.veredicto if not res.error else nd.REVISAR)
        if res.error:
            st.warning(f"🟡 REVISAR — {_md(res.error)}")
        elif res.veredicto == nd.SIRVE:
            st.success(f"✅ **SIRVE** — cumple los {res.n_aplican} criterios que aplican.")
        elif res.veredicto == nd.NO_SIRVE:
            st.error("⛔ **NO SIRVE**\n\n" + "\n".join(f"- {_md(m)}" for m in res.motivos))
            if res.por_confirmar:
                st.caption(_md("Además, por confirmar: " + " ".join(res.por_confirmar)))
        else:
            st.warning("🟡 **REVISAR**\n\n" + "\n".join(f"- {_md(m)}" for m in res.por_confirmar))
        if res.avisos and not res.error:
            st.info("\n".join(f"- {_md(a)}" for a in res.avisos))
        for nota in _notas_lectura(res.lectura):
            st.caption(_md(nota))
        if res.lectura.get("corregido"):
            st.caption("✏️ Evaluado con datos corregidos o confirmados por ti.")
        if not res.error:
            with st.expander("Ver los criterios y lo que leyó la IA"):
                st.dataframe(pd.DataFrame([{"N°": x.n, "Criterio": x.nombre, "Resultado": f"{nd.ICONO_ESTADO[x.estado]} {x.estado}", "Detalle": x.detalle, "Pág.": str(x.pagina or "")}
                                           for x in res.criterios]), hide_index=True, use_container_width=True)
                if espec.datos_tabla:
                    st.dataframe(pd.DataFrame([{"Dato": a, "Lo que leyó": b, "Comprobación": _marca_ver(res.verificacion.get(k), res.lectura) if k else ""}
                                               for a, b, k in espec.datos_tabla(res)]), hide_index=True, use_container_width=True)
                if res.cobertura:
                    st.dataframe(pd.DataFrame([{"Lo que busca el trámite": x["que"], "Valor": x["buscado"], "En el documento": f"{nd.ICONO_ESTADO[x['estado']]} {x['detalle']}"}
                                               for x in res.cobertura]), hide_index=True, use_container_width=True)
                if res.lectura:
                    st.caption(f"Páginas: {res.lectura.get('n_paginas', '—')}" + (f" · {_modo_texto(res.lectura)}" if _modo_texto(res.lectura) else ""))
            _form_correccion_doc(espec, h, reg, res)
        b1, b2 = st.columns([1, 3])
        if b1.button("🔄 Volver a leer", key=f"doc_{clave}_releer_{h}", help="Vuelve a pedirle la lectura a la IA (descarta las correcciones)."):
            st.session_state[f"mesa_{clave}"].pop(h, None)
            st.rerun()
        with b2:
            _valoracion(clave, reg.get("id") or "", f"{clave}_{h}", usuario, "¿Qué tal salió esta revisión?")


def _form_correccion_doc(espec: nd.Espec, h: str, reg: dict, res: nd.ResultadoDoc):
    clave, c, base = espec.clave, res.campos, reg["lectura"].campos
    with st.expander("✏️ Corregir lo que leyó la IA (se vuelve a evaluar sin gastar otra lectura)"):
        with st.form(f"doc_form_{clave}_{h}"):
            valores = {}
            cols = st.columns(2)
            for i, campo in enumerate(espec.correccion):
                with cols[i % 2]:
                    valores[campo.clave] = _widget_campo(campo, f"doc_{clave}_c_{h}_{campo.clave}", c.get(campo.clave), usar_defecto=False)
            conf = st.checkbox("Revisé el documento y todo lo que leyó la IA está bien", value=reg["confirmado"], key=f"doc_{clave}_conf_{h}")
            if st.form_submit_button("Aplicar y volver a evaluar", use_container_width=True):
                nuevos = {}
                for campo in espec.correccion:
                    v = valores[campo.clave]
                    if campo.tipo == "fecha":
                        t = (v or "").strip()
                        f = nd.parse_fecha(t)
                        if t and not f:
                            st.error("Escribe las fechas completas como AAAA-MM-DD (por ejemplo 2026-06-15).")
                            return
                        v = f.isoformat() if f else None
                    elif campo.tipo == "entero":
                        v = int(v) or None
                    elif campo.tipo == "texto":
                        v = (v or "").strip()
                    elif campo.tipo == "multi":
                        v = list(v or [])
                    nuevos[campo.clave] = v
                reg["ediciones"] = {k: v for k, v in nuevos.items() if v != base.get(k) and not (v in ("", None) and base.get(k) in ("", None))}
                reg["confirmado"] = bool(conf)
                st.rerun()


def _mostrar_resultado(h: str, nombre: str, reg: dict, res: ncv.ResultadoCVL, fecha, esperado, usuario: str, ia):
    with _caja():
        _cabecera_resultado("cvl", "📜", nombre, res.veredicto if not res.error else ncv.REVISAR)
        if res.error:
            st.warning(f"🟡 REVISAR — {res.error}")
        elif res.veredicto == ncv.SIRVE:
            st.success("✅ **SIRVE** — cumple los 5 criterios.")
        elif res.veredicto == ncv.NO_SIRVE:
            st.error("⛔ **NO SIRVE**\n\n" + "\n".join(f"- {'**Lo más grave:** ' if (res.grave and i == 0) else ''}{m}" for i, m in enumerate(res.motivos)))
            if res.por_confirmar:
                st.caption("Además, por confirmar: " + " ".join(res.por_confirmar))
        else:
            st.warning("🟡 **REVISAR**\n\n" + "\n".join(f"- {m}" for m in res.por_confirmar))
        for nota in _notas_lectura(res.lectura):
            st.caption(nota)
        if res.lectura.get("corregido"):
            st.caption("✏️ Evaluado con datos corregidos o confirmados por ti.")
        if not res.error:
            with st.expander("Ver los 5 criterios y lo que leyó la IA"):
                st.dataframe(pd.DataFrame([{"N°": x.n, "Criterio": x.nombre, "Resultado": f"{ncv.ICONO_ESTADO[x.estado]} {x.estado}", "Detalle": x.detalle, "Pág.": str(x.pagina or "")}
                                           for x in res.criterios]), hide_index=True, use_container_width=True)
                c = res.campos
                datos = [("Quién lo expide", f"{c.get('emisor_nombre') or '—'} ({ncv.ETIQUETA_TIPO.get(c.get('emisor_tipo'), '—')})", res.verificacion.get("emisor")),
                         ("Quién lo firma", f"{c.get('firmante_nombre') or '—'}" + (f", {c['firmante_cargo']}" if c.get("firmante_cargo") else ""), res.verificacion.get("firmante_nombre")),
                         ("Fecha de expedición", ncv.valor_legible(c.get("expedicion_fecha")), res.verificacion.get("expedicion")),
                         ("Vigencia", ("declara: " + (c.get("vigencia_vence") or (f"{c['vigencia_meses']} meses" if c.get("vigencia_meses") else c.get("vigencia_texto") or "sin fecha")))
                          if c.get("vigencia_declarada") else ("no declara (1 año desde la expedición)" if c.get("vigencia_declarada") is False else "no se sabe"), res.verificacion.get("vigencia")),
                         ("Apostille", (f"persona certificada: {c.get('apostille_persona') or '—'}" + (f" · {c['apostille_autoridad']}" if c.get("apostille_autoridad") else "")) if c.get("apostille_presente")
                          else _si_no(c.get("apostille_presente")), res.verificacion.get("apostille_persona")),
                         ("Fabricantes · productos", f"{ncv.valor_legible(c.get('fabricantes'))} · {ncv.valor_legible(c.get('productos'))}", None),
                         ("Referencias", ncv.valor_legible(c.get("referencias")), None)]
                if c.get("carta_presente"):                                                  # carta del Ministerio / agencia que respalda el CVL (p. ej. el «Certificate of Authorization» coreano)
                    datos.insert(5, ("Carta de respaldo", f"pág. {c.get('carta_pagina') or '—'} · {c.get('carta_entidad') or '—'} · la firma: {c.get('carta_firmante') or '—'}"
                                     + (f", {c['carta_cargo']}" if c.get("carta_cargo") else ""), res.verificacion.get("carta_firmante")))
                st.dataframe(pd.DataFrame([{"Dato": a, "Lo que leyó": b, "Comprobación": _marca_ver(v, res.lectura) if v is not None or a in ("Quién lo expide", "Quién lo firma", "Carta de respaldo") else ""} for a, b, v in datos]),
                             hide_index=True, use_container_width=True)
                if res.cobertura:
                    st.dataframe(pd.DataFrame([{"Lo que busca el trámite": x["que"], "Valor": x["buscado"], "En el CVL": f"{ncv.ICONO_ESTADO[x['estado']]} {x['detalle']}"} for x in res.cobertura]),
                                 hide_index=True, use_container_width=True)
                if res.lectura:
                    st.caption(f"Páginas: {res.lectura.get('n_paginas', '—')}" + (f" · {_modo_texto(res.lectura)}" if _modo_texto(res.lectura) else ""))
            _form_correccion(h, reg, res)
        b1, b2 = st.columns([1, 3])
        if b1.button("🔄 Volver a leer", key=f"cvl_releer_{h}", help="Vuelve a pedirle la lectura a la IA (descarta las correcciones)."):
            st.session_state["mesa_cvl"].pop(h, None)
            st.rerun()
        with b2:
            _valoracion("cvl", reg.get("id") or "", f"cvl_{h}", usuario, "¿Qué tal salió esta revisión?")


def _form_correccion(h: str, reg: dict, res: ncv.ResultadoCVL):
    c = res.campos
    base = reg["lectura"].campos
    opciones_tri = [None, True, False]
    with st.expander("✏️ Corregir lo que leyó la IA (se vuelve a evaluar sin gastar otra lectura)"):
        with st.form(f"cvl_form_{h}"):
            a, b = st.columns(2)
            emisor = a.text_input("Quién lo expide", c.get("emisor_nombre", ""))
            tipo = b.selectbox("Tipo de emisor", list(ncv.TIPOS_EMISOR), index=list(ncv.TIPOS_EMISOR).index(c.get("emisor_tipo", "no_determinable")), format_func=ncv.ETIQUETA_TIPO.get)
            a, b, d = st.columns(3)
            firmante = a.text_input("Quién firma el CVL", c.get("firmante_nombre", ""))
            cargo = b.text_input("Cargo del firmante", c.get("firmante_cargo", ""))
            rol = d.selectbox("Rol del firmante", list(ncv.ROLES_FIRMANTE), index=list(ncv.ROLES_FIRMANTE).index(c.get("firmante_rol", "no_determinable")), format_func=ncv.ETIQUETA_ROL.get)
            a, b, d, e = st.columns(4)
            exp = a.text_input("Fecha de expedición (AAAA-MM-DD)", c.get("expedicion_fecha") or "")
            vdecl = b.selectbox("¿Declara vigencia?", opciones_tri, index=opciones_tri.index(c.get("vigencia_declarada")), format_func=_si_no)
            vvence = d.text_input("Vence (AAAA-MM-DD)", c.get("vigencia_vence") or "")
            vmeses = e.number_input("Duración (meses)", min_value=0, max_value=240, value=int(c.get("vigencia_meses") or 0), step=1)
            a, b, d, e = st.columns(4)
            apo = a.selectbox("¿Trae apostille?", opciones_tri, index=opciones_tri.index(c.get("apostille_presente")), format_func=_si_no)
            persona = b.text_input("Persona que certifica el apostille", c.get("apostille_persona", ""))
            cons = d.selectbox("¿Legalización consular?", opciones_tri, index=opciones_tri.index(c.get("consular_presente")), format_func=_si_no)
            nota = e.selectbox("¿Intervención de notario?", opciones_tri, index=opciones_tri.index(c.get("notarial_presente")), format_func=_si_no)
            conf = st.checkbox("Revisé el documento y todo lo que leyó la IA está bien", value=reg["confirmado"])
            if st.form_submit_button("Aplicar y volver a evaluar", use_container_width=True):
                fe, fv = ncv.parse_fecha(exp), ncv.parse_fecha(vvence)
                if (exp.strip() and not fe) or (vvence.strip() and not fv):
                    st.error("Escribe las fechas completas como AAAA-MM-DD (por ejemplo 2026-06-15).")
                    return
                nuevos = {"emisor_nombre": emisor.strip(), "emisor_tipo": tipo, "firmante_nombre": firmante.strip(), "firmante_cargo": cargo.strip(), "firmante_rol": rol,
                          "expedicion_fecha": fe.isoformat() if fe else None, "vigencia_declarada": vdecl, "vigencia_vence": fv.isoformat() if fv else None,
                          "vigencia_meses": int(vmeses) or None, "apostille_presente": apo, "apostille_persona": persona.strip(), "consular_presente": cons, "notarial_presente": nota}
                reg["ediciones"] = {k: v for k, v in nuevos.items() if v != base.get(k) and not (v in ("", None) and base.get(k) in ("", None))}
                reg["confirmado"] = bool(conf)
                st.rerun()


# =============================================================================================
#  Equipo de agentes (lo ven todos; cada usuario enciende o apaga los suyos)
# =============================================================================================
def _titulo_agente(a: na.Agente, corto: bool = True) -> str:
    """«Vera · CVL»: el nombre del personaje y la tarea del agente (sin emoji)."""
    n = _nombre_limpio(a.nombre)
    if corto:
        n = n.split(" — ")[0]
    q = _quien(a.clave)
    return f"{q} · {n}" if q else a.nombre


def _organigrama_html(est: dict) -> str:
    def nodo(a, extra=""):
        on = est.get(a.clave, True)
        cara = _cara(a.clave, "reposo" if on else "apagado", 46)
        if cara:
            return f'<div class="nodo cara {"" if on else "off"}">{cara}<div class="ntxt"><b>{_esc(_titulo_agente(a))}</b>{extra}</div></div>'
        return f'<div class="nodo {"" if on else "off"}">{_esc(a.nombre)}{extra}</div>'
    mesa, riesgo = na.agente("mesa"), na.agente("riesgo")
    docs = na.agentes_de(na.G_DOCUMENTO)
    construidos = [a for a in docs if a.construido]
    n_plan = len(docs) - len(construidos)
    dossier = na.agentes_de(na.G_DOSSIER, True)
    calidad = na.agentes_de(na.G_CALIDAD)
    flecha = '<div class="flecha">▼</div>'
    html_ = ('<div class="mt-org">'
             '<div class="nodo persona"><b>Tú</b><small>gerente general</small></div>' + flecha +
             nodo(mesa, "<small>gerente de asuntos regulatorios · elige hojas y anexos de cada trámite</small>") + flecha +
             nodo(riesgo, "<small>según el riesgo, qué numerales corren</small>") + flecha +
             '<div class="fila">' + "".join(nodo(a) for a in construidos) +
             f'<div class="nodo off">📄 {n_plan} documentos más<small>por construir, de uno en uno</small></div></div>'
             + (flecha + '<div class="nodo persona" style="border-style:dashed"><b>Dossier y SOMETER</b><small>arman la carpeta, revisan idiomas y traducciones y auditan lo que se radica</small></div>' + flecha +
                '<div class="fila">' + "".join(nodo(a) for a in dossier) + '</div>' if dossier else "") +
             '<div style="height:10px"></div>'
             '<div class="nodo persona" style="border-style:dashed"><b>Estándar Semántico</b><small>equipo aparte de revisores del archivo de códigos</small></div>' + flecha +
             '<div class="fila">' + "".join(nodo(a) for a in calidad) + '</div></div>')
    return html_


def _al_cambiar_interruptor(clave: str, key: str, usuario: str):
    na.cambiar_estado(st.session_state, clave, bool(st.session_state.get(key)), usuario)


def _linea_estadisticas(s: dict | None) -> str:
    if not s or not (s.get("corridas") or s.get("valoradas")):
        return "Sin corridas ni valoraciones todavía."
    partes = [f"Corridas: **{s['corridas']}**"]
    if s.get("ultima"):
        partes.append(f"última: {s['ultima']}")
    if s.get("valoradas"):
        partes.append(f"✅ acertó {s['acerto']} · ❌ falsa alarma {s['falsa_alarma']} · ⚠️ se le pasó algo {s['omision']}")
        partes.append(f"acierto: **{s['pct_acierto']} %**")
    else:
        partes.append("aún sin valoraciones")
    return " · ".join(partes)


def _tarjeta_agente(a: na.Agente, est: dict, ver: int, stats: dict, usuario: str):
    on = bool(est[a.clave])
    with _caja():
        cara = _cara(a.clave, "reposo" if on else "apagado", 72)
        if cara:
            c0, c1, c2 = st.columns([1.3, 6, 2])
            c0.markdown(cara, unsafe_allow_html=True)
        else:
            c1, c2 = st.columns([6, 1.5])
        with c1:
            insignia = "🔒 siempre encendido" if a.fijo else ("🟢 encendido" if on else "⚪ apagado")
            st.markdown(f"**{_esc(_titulo_agente(a, corto=False))}** &nbsp; <span class='mt-badge {'mt-ok' if on else 'mt-no'}'>{insignia}</span>"
                        + (" &nbsp; <span class='mt-badge mt-info'>usa IA</span>" if a.usa_ia else ""), unsafe_allow_html=True)
            st.caption(a.resumen)
        with c2:
            if a.fijo:
                st.caption("No se apaga")
            else:
                k = f"ag_tg_{a.clave}_{ver}"
                st.toggle("Encendido", value=on, key=k, on_change=_al_cambiar_interruptor, args=(a.clave, k, usuario))
        st.caption(_linea_estadisticas(stats.get(a.clave)))
        with st.expander("Cómo trabaja"):
            if a.recibe_de:
                st.markdown("**Recibe de:** " + " → ".join(_titulo_agente(na.agente(d)) for d in a.recibe_de))
            if a.numerales:
                st.markdown(f"**Dónde aparece en el formulario:** {a.numerales}")
            for r in a.reglas:
                st.markdown(f"- {_md(r)}")
            if a.si_se_apaga:
                st.markdown(f"**Si lo apagas:** {_md(a.si_se_apaga)}")


def _tabla_apagados_por_usuario(ss) -> "pd.DataFrame":
    filas = []
    for f in na.apagados_por_usuario(ss):
        a = na.agente(f["agente"])
        filas.append({"Usuario": f["usuario"], "Agente apagado": _nombre_limpio(a.nombre) if a else f["agente"], "Desde": f["fecha"]})
    return pd.DataFrame(filas, columns=["Usuario", "Agente apagado", "Desde"])


def render_panel_agentes(ctx: dict):
    ss = st.session_state
    st.markdown(CSS, unsafe_allow_html=True)
    usuario = ctx.get("usuario", "")
    es_admin = bool(ctx.get("es_admin"))
    _preparar(ctx)
    st.markdown("<p style='color:#475569;'>Este es el equipo que trabaja en cada trámite: cada agente tiene su nombre, su cara y una sola tarea, y "
                "<b>solo avisa</b>: ninguno cambia datos por su cuenta. "
                "<b>Cada persona enciende o apaga los agentes para su propia cuenta</b>: lo que apagues tú no cambia lo que revisan ni lo que ven los demás. "
                "Tus cambios se guardan en la hoja de Google (con tu usuario y la hora) y te acompañan en cualquier equipo donde entres.</p>", unsafe_allow_html=True)
    if na.aviso_persistencia(ss):
        st.warning(na.aviso_persistencia(ss))
    if st.button("🔄 Actualizar interruptores y estadísticas", key="ag_refrescar"):
        _preparar(ctx, forzar=True)
        na.estadisticas(ss, forzar=True)
        st.rerun()
    est, ver, stats = na.estados(ss), na.version_estados(ss), na.estadisticas(ss)
    apagados = [a for a in na.registro() if a.construido and not a.fijo and not est.get(a.clave, True)]
    if apagados:
        st.warning("⏸ Tienes apagado: " + ", ".join(_nombre_limpio(a.nombre) for a in apagados)
                   + ". Mientras estén apagados no revisan tus trámites y los resultados lo dicen (nunca aparece un ✅ de algo que no corrió).")
    st.markdown(_organigrama_html(est), unsafe_allow_html=True)
    descripciones = {na.G_GERENCIA: "Define qué hojas y qué anexos aplican a cada trámite.", na.G_RIESGO: "Según el riesgo, decide qué numerales corren.",
                     na.G_DOCUMENTO: "Uno por tipo de documento, cada uno con sus parámetros.",
                     na.G_DOSSIER: "Arman la carpeta DOSSIER y la carpeta SOMETER, revisan idiomas y traducciones y auditan lo que se radica.", na.G_CALIDAD: "Siete revisores independientes del archivo de códigos (Estándar Semántico)."}
    for g in na.ORDEN_GRUPOS:
        ags = na.agentes_de(g, solo_construidos=True)
        st.markdown(f"##### {na.NOMBRE_GRUPO[g]}")
        st.caption(descripciones[g])
        for a in ags:
            _tarjeta_agente(a, est, ver, stats, usuario)
    if es_admin:
        with st.expander("👥 Qué tiene apagado cada persona (solo lo ve el administrador)"):
            tabla = _tabla_apagados_por_usuario(ss)
            if tabla.empty:
                st.caption("Nadie tiene agentes apagados.")
            else:
                st.dataframe(tabla, hide_index=True, use_container_width=True)
                st.caption("Cada quien maneja los suyos desde «🤖 Equipo de agentes»; los cambios quedan en la hoja «Agentes» de Google con usuario y hora.")
    por_construir = [a for a in na.registro() if not a.construido]
    with st.expander(f"🛠️ Documentos que todavía no tienen agente ({len(por_construir)})"):
        st.caption("Salen de los anexos del formulario. Cuando definamos los criterios de uno, se construye y aparece arriba con su cara y su interruptor. "
                   "«Criterio de Tree» es lo que ya me has dicho de ese documento.")
        st.dataframe(pd.DataFrame([{"Documento": a.nombre.replace("📄 ", ""), "Numeral": a.numerales, "Criterio de Tree ya definido": a.criterios_tree or "—"} for a in por_construir]),
                     hide_index=True, use_container_width=True)

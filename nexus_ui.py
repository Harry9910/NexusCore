# -*- coding: utf-8 -*-
"""
nexus_ui.py — Pantallas de Streamlit de NexusCore para Estándar Semántico y Dossier:
  render_tab_codigos(ctx)      -> «🧭 Flujo guiado» de Estándar Semántico: referencias → códigos UDI-DI/GMDN → atributos →
                                  verificación → control de calidad (equipo de revisores) → archivos listos para INVIMA
  render_diagnostico(ctx)      -> «🩺 Diagnóstico»: qué está configurado y qué falta (sin mostrar ningún secreto)
  render_dossier_foliado(ctx)  -> sección «Armar dossier foliado» de Creación de Dossier (DM)

app.py solo pasa un diccionario `ctx` con las funciones que ya tiene (IA, lectura de PDF, EUDAMED…), así
este archivo no depende de app.py y se puede cambiar o actualizar sin tocarlo.
"""
from __future__ import annotations

import datetime
import hashlib
import io
import re
import time
import zipfile

import pandas as pd
import streamlit as st

VERSION = "2.0"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP_MIME = "application/zip"


def _ahora() -> str:
    return datetime.datetime.now().strftime("%Y%m%d_%H%M")


def _barra(texto_inicial: str):
    caja = st.empty()
    barra = st.progress(0.0, text=texto_inicial)

    def actualizar(i, total, texto=""):
        barra.progress(min(1.0, i / max(total, 1)), text=f"{texto_inicial} {i}/{total} {texto}".strip())

    def cerrar():
        barra.empty()
        caja.empty()

    return actualizar, cerrar


def _firma(df) -> str:
    """Huella de la tabla: sirve para saber si cambió desde que se corrió la revisión de calidad."""
    try:
        return hashlib.md5(df.to_csv(index=False).encode("utf-8")).hexdigest()
    except Exception:
        return ""


def _entregable(ss, clave: str, firma: str, generar):
    """Los botones de descarga necesitan los bytes en cada pantalla, y armar los Excel con miles de filas tarda unos segundos:
    se generan una sola vez y se vuelven a generar solo si cambió lo que los alimenta (`firma`)."""
    guardado = ss.get("cod_entregables") or {}
    if clave in guardado and guardado[clave][0] == firma:
        return guardado[clave][1]
    datos = generar()
    guardado[clave] = (firma, datos)
    ss["cod_entregables"] = guardado
    return datos


def _exp_de_nombre(nombre: str) -> str:
    """Expediente de 8 dígitos dentro del nombre de un archivo (p. ej. «Adicionar_informacion_20028541_…»)."""
    m = re.search(r"(?<!\d)(\d{8})(?!\d)", nombre)
    return m.group(1) if m else ""


def _opciones(lista, valores_actuales):
    """Opciones de una lista desplegable + valores que ya están en la tabla (para que se vean y se puedan corregir)."""
    extra = sorted({str(v) for v in valores_actuales if str(v).strip() and str(v) not in lista})
    return [""] + list(lista) + extra


# =========================================================================================
# ESTÁNDAR SEMÁNTICO — FLUJO GUIADO
# =========================================================================================
def _poner_tabla(df, limpiar_rev=False):
    ss = st.session_state
    ss["cod_tabla"] = df
    ss["cod_base"] = df
    ss["cod_ver"] += 1
    if limpiar_rev:
        ss["cod_rev"] = None


def _listas_vigentes():
    import nexus_invima as ni
    info = st.session_state.get("cod_plantilla_info") or {}
    return {**ni.LISTAS_V42, **(info.get("listas") or {})}


def _paso_entrada(ctx, ns):
    ss = st.session_state
    cons = ss.get("rs_consolidado")
    hay_cons = bool(cons and cons[0] is not None and not cons[0].empty)
    if ss["cod_tabla"] is None and hay_cons:
        _poner_tabla(ns.tabla_codigos_desde_consolidado(cons[0], ss.get("rs_lista")))
    st.markdown("##### 📌 0. Referencias de partida")
    if hay_cons:
        c1, c2 = st.columns([3, 2])
        with c1:
            n_t = 0 if ss["cod_tabla"] is None else len(ss["cod_tabla"])
            st.caption(f"Consolidado de Registros Sanitarios: **{len(cons[0])}** referencia(s) · tabla de trabajo: **{n_t}** fila(s).")
        with c2:
            if st.button("🔄 Actualizar desde el consolidado (conserva lo ya trabajado)", key="cod_btn_recargar", use_container_width=True):
                _poner_tabla(ns.tabla_codigos_desde_consolidado(cons[0], ss.get("rs_lista"), previa=ss["cod_tabla"]))
                st.rerun()
    else:
        st.caption("No hay un consolidado de Registros Sanitarios en esta sesión. Puedes trabajar desde un Excel de referencias o desde "
                   "archivos de INVIMA que ya hiciste (más abajo), o armar primero el consolidado en ✅ Registros Sanitarios.")
    vacia = ss["cod_tabla"] is None or ss["cod_tabla"].empty
    with st.expander("📄 Cargar referencias desde un Excel, o traer archivos de INVIMA ya diligenciados", expanded=vacia):
        st.markdown("**Excel o CSV con referencias** — las columnas se reconocen por su nombre, en cualquier orden "
                    "(Registro, Referencia, Descripción, UDI-DI, Agencia, GMDN, Envase, Contenido, Unidad…).")
        f = st.file_uploader("Excel (.xlsx) o CSV de referencias", type=["xlsx", "csv"], key="cod_up_refs", help="Si tu archivo es .xls, ábrelo en Excel y guárdalo como .xlsx.")
        c = st.columns(4)
        cli = c[0].text_input("Cliente (si el archivo no lo trae)", key="cod_in_cli")
        reg = c[1].text_input("Registro sanitario", key="cod_in_reg", placeholder="2024DM-0012345")
        exp = c[2].text_input("Expediente", key="cod_in_exp")
        fab = c[3].text_input("Fabricante", key="cod_in_fab")
        if f and st.button("➕ Agregar a la tabla", key="cod_btn_add_excel", use_container_width=True):
            try:
                if f.name.lower().endswith(".csv"):
                    hojas = {"CSV": pd.read_csv(f, dtype=str, keep_default_na=False)}
                else:
                    hojas = pd.read_excel(f, dtype=str, sheet_name=None, keep_default_na=False)
            except Exception as e:
                st.error(f"No pude abrir «{f.name}»: {e}")
                hojas = {}
            elegido = next((d for d in hojas.values() if "Referencia" in ns.detectar_columnas_tabla(d)), None)
            if hojas and elegido is None:
                st.error("Ninguna hoja tiene una columna de referencias (p. ej. «Referencia», «Modelo», «Catálogo»).")
            elif elegido is not None:
                nuevo, mapa, avisos = ns.tabla_desde_excel(elegido, cli, ns.clave_registro(reg) or reg, exp, fab)
                _poner_avisos(ss, avisos[:20])          # se muestran junto al resultado (st.warning + st.rerun() los borraba al instante)
                ss["cod_tabla"], n_new, n_comp = ns.fusionar_tablas(ss["cod_tabla"], nuevo)
                _poner_tabla(ss["cod_tabla"])
                ss["cod_msg"] = (f"✅ «{f.name}»: {n_new} referencia(s) agregada(s), {n_comp} completada(s). Columnas reconocidas: "
                                 + ", ".join(f"{k} ← «{v}»" for k, v in mapa.items()) + ".")
                st.rerun()
        st.markdown("---")
        st.markdown("**Archivos de INVIMA ya diligenciados** (plantilla v4.x o «Adicionar información») — para revisarlos, corregirlos o regenerarlos.")
        fs = st.file_uploader("Archivos .xlsx de INVIMA", type=["xlsx"], accept_multiple_files=True, key="cod_up_inv")
        if fs:
            meta = pd.DataFrame([{"Archivo": x.name, "Cliente": "", "Registro": ns.registro_desde_nombre(x.name),
                                  "Expediente": _exp_de_nombre(x.name), "Fabricante": ""} for x in fs])
            st.caption("Los archivos de INVIMA no dicen a qué registro ni cliente pertenecen: confírmalo aquí (se tomó del nombre del archivo cuando se pudo).")
            meta_ed = st.data_editor(meta, key="cod_meta_inv_" + hashlib.md5("|".join(x.name for x in fs).encode()).hexdigest()[:8],
                                     hide_index=True, use_container_width=True, disabled=["Archivo"])
            if st.button("➕ Traer a la tabla", key="cod_btn_add_inv", use_container_width=True):
                items = [(x.name, x.getvalue(), str(m["Cliente"] or ""), str(m["Registro"] or ""), str(m["Expediente"] or ""), str(m["Fabricante"] or ""))
                         for x, (_, m) in zip(fs, meta_ed.iterrows())]
                nuevo, avisos = ns.tabla_desde_archivos_invima(items)
                _poner_avisos(ss, list(avisos))
                if nuevo.empty:
                    st.error("No se pudo leer ninguna referencia de los archivos.")
                else:
                    ss["cod_tabla"], n_new, n_comp = ns.fusionar_tablas(ss["cod_tabla"], nuevo)
                    _poner_tabla(ss["cod_tabla"])
                    ss["cod_msg"] = f"✅ Archivos INVIMA: {n_new} referencia(s) agregada(s), {n_comp} completada(s)."
                    st.rerun()


def _poner_avisos(ss, lista):
    """Guarda los avisos de la acción que acaba de correr para mostrarlos junto a su mensaje (un st.warning seguido de st.rerun() se borraba al instante)."""
    ss["cod_avisos"] = list(lista or [])
    ss["cod_avisos_msg"] = None


def _paso_buscar(ctx, ns, nc):
    ss = st.session_state
    st.markdown("##### 🔎 1. Buscar en bases internacionales")
    tabla = ss["cod_tabla"]
    clientes = sorted({c for c in tabla["Cliente"].tolist() if c.strip()})
    colA, colB = st.columns([2, 3])
    with colA:
        alcance = st.selectbox("Alcance de la búsqueda", ["Todas las referencias sin código"] + [f"Solo cliente: {c}" for c in clientes],
                               key="cod_alcance")
    with colB:
        f1, f2, f3 = st.columns(3)
        usar_fda = f1.checkbox("FDA · GUDID", value=True, key="cod_src_fda",
                               help="Base UDI de EE. UU. (AccessGUDID / openFDA). Rápida: ~100 referencias en 10–20 s.")
        usar_nmpa = f2.checkbox("China · NMPA", value=False, key="cod_src_nmpa",
                                help="Base UDI de China. Busca por modelo/especificación o número de catálogo. Más lenta (1 consulta cada ~2 s).")
        hay_eud = bool(ctx.get("eudamed_fn"))
        usar_eud = f3.checkbox("UE · EUDAMED", value=False, key="cod_src_eud", disabled=not hay_eud,
                               help="Lenta: abre Chromium y consulta referencia por referencia (la misma de la pestaña Extracción masiva)."
                               if hay_eud else "No disponible en esta sesión.")
    st.caption("Se llena solo lo que coincide con la MISMA referencia y una empresa afín al fabricante del registro (confianza ALTA). "
               "Todo lo demás queda en la lista de candidatos para que tú decidas.")
    sin_fab = int((tabla["Fabricante"].str.strip() == "").sum())
    if sin_fab:
        st.info(f"ℹ️ {sin_fab} fila(s) no tienen **fabricante** (sale de la columna «Razon Social fabricante» de Registros Sanitarios, o escríbelo en la "
                "tabla de trabajo de abajo). Sin fabricante no se llena nada automáticamente: los resultados quedan como candidatos para que tú decidas.")

    if st.button("🚀 Buscar códigos", key="cod_btn_buscar", type="primary", use_container_width=True):
        df = ss["cod_tabla"].copy()
        if alcance.startswith("Solo cliente: "):
            mask = df["Cliente"] == alcance.replace("Solo cliente: ", "", 1)
        else:
            mask = pd.Series(True, index=df.index)
        sub = df[mask]
        if sub.empty:
            st.warning("No hay filas en ese alcance.")
        elif not (usar_fda or usar_nmpa or usar_eud):
            st.warning("Marca al menos una fuente.")
        else:
            upd, cerrar = _barra("Buscando códigos…")
            fuentes_ext = {}
            if usar_eud and ctx.get("eudamed_fn"):
                fuentes_ext["UE · EUDAMED"] = ctx["eudamed_fn"]
            try:
                key_fda = str(st.secrets.get("openfda_api_key", "")).strip() or None
            except Exception:
                key_fda = None
            with st.spinner("Consultando bases… (puede tardar según las fuentes elegidas)"):
                sub_nuevo, df_rev, resumen = ns.buscar_para_tabla(
                    sub, usar_fda=usar_fda, usar_nmpa=usar_nmpa, fuentes_externas=fuentes_ext or None,
                    openfda_api_key=key_fda, progreso=lambda a, b: upd(a, b))
            cerrar()
            _poner_avisos(ss, nc.tomar_avisos())  # p. ej. llave de openFDA inválida: se muestran junto al resultado
            df.loc[sub_nuevo.index, sub_nuevo.columns] = sub_nuevo
            ss["cod_rev"] = df_rev if not df_rev.empty else None
            _poner_tabla(df)
            ss["cod_msg"] = (f"✅ Se llenaron **{resumen['auto']}** código(s) con confianza ALTA · "
                             f"**{resumen['revisar']}** referencia(s) con candidatos para revisar · "
                             f"{resumen['sin_resultados']} sin resultados"
                             + (f" · ⚠ {resumen['error']} con error de consulta (repite la búsqueda)" if resumen["error"] else "")
                             + (f" · {resumen['ya_tenian']} ya tenían código y no se tocaron" if resumen["ya_tenian"] else "") + ".")
            if ctx.get("registrar_log"):
                try:
                    ctx["registrar_log"](ctx.get("usuario", ""), f"Estándar semántico — búsqueda de códigos ({resumen['consultadas']} referencias)", resumen["auto"])
                except Exception:
                    pass
            st.rerun()
    if ss.get("cod_avisos"):
        if ss.get("cod_avisos_msg") is None:            # primera vez que se muestran: quedan atados al mensaje de esta acción
            ss["cod_avisos_msg"] = ss.get("cod_msg", "")
        if ss["cod_avisos_msg"] == ss.get("cod_msg", ""):   # otra acción cambió el mensaje → los avisos viejos ya no se muestran
            for _aviso in ss["cod_avisos"]:
                st.warning("⚠️ " + _aviso)
    if ss.get("cod_msg"):
        st.success(ss["cod_msg"])
        st.caption("«Sin resultados» NO significa que el código no exista: una base solo conoce lo que se registró en ella "
                   "(p. ej. un producto europeo suele estar en EUDAMED y no en la base de EE. UU.).")


def _paso_candidatos(ns):
    ss = st.session_state
    rev = ss.get("cod_rev")
    if rev is None or rev.empty:
        return
    with st.expander(f"👀 Candidatos para revisar ({len(rev)} opciones)", expanded=True):
        st.caption("Marca **Usar** en el candidato correcto (uno por referencia) y aplica. Revisa «Empresa en la fuente» y «Coincidencia»: "
                   "una referencia numérica corta puede existir en muchas empresas.")
        rev_ed = st.data_editor(
            rev, key=f"cod_rev_editor_{len(rev)}", hide_index=True, use_container_width=True, height=min(420, 38 + 35 * len(rev)),
            disabled=[c for c in rev.columns if c != "Usar"],
            column_config={"Usar": st.column_config.CheckboxColumn("Usar"), "fila": None,
                           "Enlace": st.column_config.LinkColumn("Verificar", display_text="abrir")})
        cA, cB = st.columns(2)
        sobre = cB.checkbox("Reemplazar si la fila ya tiene UDI-DI", value=False, key="cod_sobre")
        if cA.button("✔️ Aplicar los marcados", key="cod_btn_aplicar", use_container_width=True):
            df2, n, avisos = ns.aplicar_candidatos_marcados(ss["cod_tabla"], rev_ed, sobrescribir=sobre)
            _poner_avisos(ss, list(avisos))
            if n:
                usados = set(rev_ed[rev_ed["Usar"] == True]["fila"].astype(int))  # noqa: E712
                ss["cod_rev"] = rev_ed[~rev_ed["fila"].astype(int).isin(usados)].assign(Usar=False)
                if ss["cod_rev"].empty:
                    ss["cod_rev"] = None
                _poner_tabla(df2)
                ss["cod_msg"] = f"✅ Se aplicaron {n} candidato(s) elegidos por ti."
                st.rerun()
            elif not avisos:
                st.info("No marcaste ningún candidato.")


def _paso_codigos_existentes(ctx, ns):
    ss = st.session_state
    with st.expander("📎 Usar códigos que ya tengo (Excel del cliente o documentos del fabricante)", expanded=False):
        st.caption("Sirve para el libro de «faltantes» que te devuelve el cliente ya completado, o para catálogos/listas UDI del fabricante. "
                   "Lo que entre aquí también se puede **verificar** contra las bases (paso 3).")
        subs = st.file_uploader("Excel/CSV del cliente", type=["xlsx", "csv"], accept_multiple_files=True, key="cod_up_excel")
        if subs and st.button("📥 Leer códigos de los archivos", key="cod_btn_leer_excel", use_container_width=True):
            total_n, df_t, av_all, usadas = 0, ss["cod_tabla"].copy(), [], []
            for f in subs:
                try:
                    raw = pd.read_csv(f, dtype=object) if f.name.lower().endswith(".csv") else pd.read_excel(f, dtype=object)
                except Exception as e:
                    av_all.append(f"No pude abrir «{f.name}»: {e}")
                    continue
                cols = ns.detectar_columnas_codigos(raw)
                if not cols["ref"] or not cols["di"]:
                    av_all.append(f"«{f.name}»: no encontré columnas de referencia y de UDI-DI (encabezados: {', '.join(map(str, raw.columns))[:150]}).")
                    continue
                enc, avisos = ns.codigos_desde_tabla(raw, cols["ref"], cols["di"], cols["agencia"], cols["gmdn"], f.name)
                av_all.extend(f"{f.name} · {a}" for a in avisos[:15])
                df_t, n = ns.aplicar_codigos_de_documentos(df_t, enc)
                total_n += n
                usadas.append(f"«{f.name}»: referencia ← «{cols['ref']}», UDI-DI ← «{cols['di']}» ({n} aplicados)")
            _poner_tabla(df_t)
            _poner_avisos(ss, av_all)
            ss["cod_msg"] = f"✅ Se aplicaron {total_n} código(s) desde los archivos del cliente. " + " · ".join(usadas)
            st.rerun()
        if ctx.get("buscar_en_documento"):
            st.markdown("**Catálogos / dossier técnico del fabricante (PDF)** — la IA localiza cada referencia y copia el código que esté junto a ella.")
            pdfs = st.file_uploader("PDF del fabricante", type=["pdf"], accept_multiple_files=True, key="cod_up_pdf")
            if pdfs and st.button("🔍 Buscar los códigos dentro de los PDF", key="cod_btn_pdf", use_container_width=True):
                faltan = ss["cod_tabla"][ss["cod_tabla"]["UDI-DI"].str.strip() == ""]
                refs = list(dict.fromkeys(faltan["Referencia"].tolist()))
                if not refs:
                    st.info("Todas las referencias ya tienen UDI-DI.")
                else:
                    encontrados, estado, av_pdf = {}, st.empty(), []
                    for k, f in enumerate(pdfs):
                        estado.info(f"⏳ Leyendo {k + 1}/{len(pdfs)}: {f.name}")
                        try:
                            b = f.read()
                            txt = ctx["extraer_texto_pdf"](b)
                            pdf_b = b if (len(txt) < 200 or not ctx["texto_confiable"](txt)) else None
                            res_doc, adv = ctx["buscar_en_documento"](txt, refs, pdf_bytes=pdf_b)
                            av_pdf.extend(f"«{f.name}»: {a}" for a in adv)
                            for r in res_doc:
                                ref, cod = str(r.get("referencia", "")).strip(), str(r.get("codigo_udi_di", "")).strip()
                                if ref and r.get("encontrado") and cod and ref not in encontrados:
                                    encontrados[ref] = {"Codigo_UDI_DI": cod, "Agencia_Emisora": str(r.get("agencia_emisora", "")).strip(),
                                                        "Documento_Fuente": f.name}
                        except Exception as e:
                            av_pdf.append(f"No pude procesar «{f.name}»: {e}")
                        time.sleep(1.0)
                    estado.empty()
                    df_t, n = ns.aplicar_codigos_de_documentos(ss["cod_tabla"], encontrados)
                    _poner_avisos(ss, av_pdf)
                    _poner_tabla(df_t)
                    ss["cod_msg"] = f"✅ Se tomaron {n} código(s) de los PDF (cada uno con su documento de origen)."
                    st.rerun()


_COLS_PRINCIPAL = ["Cliente", "Registro", "Referencia", "Descripcion", "Fabricante", "UDI-DI", "Agencia", "GMDN", "Estado GMDN",
                   "Origen del código", "Confianza", "Verificación", "Alertas", "Enlace", "Observación"]
_EDIT_PRINCIPAL = ["Descripcion", "Fabricante", "UDI-DI", "Agencia", "GMDN", "Origen del código", "Observación"]
_COLS_ATRIB = ["Registro", "Referencia", "ENVASE", "CONTENIDO", "UNIDAD DE MEDIDA", "UDI-DI alterno 1", "Agencia alterno 1",
               "UDI-DI alterno 2", "Agencia alterno 2", "UDI-DI alterno 3", "Agencia alterno 3", "Cond. almacenamiento",
               "Cond. empaque", "Descripción unidad mínima", "Catálogo unidad mínima", "Otra ¿cuál?"]
_EDIT_ATRIB = _COLS_ATRIB[2:]


def fusionar_ediciones(base, ed1, ed2):
    """Une lo que el usuario editó en las dos tablas (principal y atributos) con la tabla de trabajo.
    Si cambia un UDI-DI a mano, la verificación anterior deja de valer; si cambia un GMDN, su estado queda «sin verificar»."""
    ed = base.copy()
    for c in _EDIT_PRINCIPAL:
        ed[c] = ed1[c]
    for c in _EDIT_ATRIB:
        ed[c] = ed2[c]
    ed = ed.fillna("").astype(str)
    for i in ed.index:
        if i in base.index and ed.at[i, "UDI-DI"].strip() != str(base.at[i, "UDI-DI"]).strip():
            if ed.at[i, "UDI-DI"].strip():
                ed.at[i, "Origen del código"], ed.at[i, "Confianza"] = "Ingresado a mano", "MANUAL"
            ed.at[i, "Verificación"] = ""          # el código cambió: la verificación anterior ya no vale
        if i in base.index and ed.at[i, "GMDN"].strip() != str(base.at[i, "GMDN"]).strip():
            ed.at[i, "Estado GMDN"] = "(sin verificar)" if ed.at[i, "GMDN"].strip() else ""
    return ed


def _panel_vocabulario(ns, tabla, listas):
    """Valores que no están en las listas de INVIMA (p. ej. «Caja», «Unidades», «Empaque(s)»): se corrigen por valor, no fila por fila."""
    ss = st.session_state
    cc = st.column_config
    pend = ns.vocabulario_pendiente(tabla, listas)
    if pend.empty:
        return
    total = int(pend["Filas"].sum())
    with st.expander(f"🔤 Corregir vocabulario: {len(pend)} valor(es) distinto(s) que INVIMA no acepta ({total} celdas)", expanded=True):
        st.caption("INVIMA solo acepta los valores exactos de sus listas desplegables. Aquí corriges **cada valor una sola vez** y se cambia en todas las filas. "
                   "Las equivalencias «seguras» solo cambian plural, mayúsculas o tildes (p. ej. «Caja» → «Caja(s)»); el resto lo decides tú.")
        seg = pend[pend["Segura"]]
        if not seg.empty and st.button(f"✅ Aplicar las {len(seg)} equivalencias seguras ({int(seg['Filas'].sum())} celdas)", key="cod_btn_vocab_seguras",
                                       use_container_width=True):
            df2, n = ns.aplicar_reemplazos_vocabulario(ss["cod_tabla"], [(r["Campo"], r["Valor actual"], r["Sugerencia"]) for _, r in seg.iterrows()])
            _poner_tabla(df2)
            ss["cod_msg"] = f"✅ Se corrigieron {n} celda(s) con equivalencias seguras."
            st.rerun()
        resto = pend[~pend["Segura"]]
        elegidos = []
        for campo, g in resto.groupby("Campo", sort=False):
            clave = g["clave"].iloc[0]
            st.markdown(f"**{campo}** — elige el valor oficial para cada uno:")
            vista = g[["Valor actual", "Filas", "Sugerencia"]].rename(columns={"Sugerencia": "Parecido (revisar)"}).assign(**{"Reemplazar por": ""}).reset_index(drop=True)
            ed_v = st.data_editor(vista, key=f"cod_vocab_{clave}_{ss['cod_ver']}", hide_index=True, use_container_width=True,
                                  disabled=["Valor actual", "Filas", "Parecido (revisar)"],
                                  column_config={"Reemplazar por": cc.SelectboxColumn("Reemplazar por", options=[""] + list(listas.get(clave, [])))})
            elegidos += [(campo, r["Valor actual"], r["Reemplazar por"]) for _, r in ed_v.iterrows() if str(r["Reemplazar por"] or "").strip()]
        if len(resto) and st.button(f"✔️ Aplicar los {len(elegidos)} reemplazo(s) elegidos", key="cod_btn_vocab_elegidos", use_container_width=True,
                                    disabled=not elegidos):
            df2, n = ns.aplicar_reemplazos_vocabulario(ss["cod_tabla"], elegidos)
            _poner_tabla(df2)
            ss["cod_msg"] = f"✅ Se corrigieron {n} celda(s) con los reemplazos que elegiste."
            st.rerun()


def _paso_tabla(ctx, ns):
    import nexus_invima as ni
    ss = st.session_state
    listas = _listas_vigentes()
    st.markdown("##### 🧾 2. Tabla de trabajo")
    st.caption("Puedes escribir o corregir **descripción, fabricante, UDI-DI, agencia y GMDN** a mano. "
               "Si una referencia no tiene código válido, déjala vacía: aparecerá en «faltantes». Los demás datos de la plantilla de INVIMA "
               "(presentación comercial, códigos alternos, unidad mínima) están en el cuadro de abajo.")
    base = ss["cod_base"]
    cc = st.column_config
    ed1 = st.data_editor(
        base[_COLS_PRINCIPAL], key=f"cod_editor_{ss['cod_ver']}", hide_index=True, use_container_width=True, num_rows="fixed", height=440,
        disabled=[c for c in _COLS_PRINCIPAL if c not in _EDIT_PRINCIPAL],
        column_config={"Enlace": cc.LinkColumn("Verificar", display_text="abrir"),
                       "UDI-DI": cc.TextColumn("UDI-DI", help="Se guarda como texto (no pierde ceros)."),
                       "GMDN": cc.TextColumn("GMDN"),
                       "Origen del código": cc.TextColumn("Origen del código", help="De dónde salió el código. Si lo confirmaste con la etiqueta o un documento del fabricante, "
                                                                                     "escribe «Documento del fabricante: …»."),
                       "Agencia": cc.SelectboxColumn("Agencia", options=_opciones(listas.get("ag", ni.AGENCIAS), base["Agencia"]))})

    sin_ag = ns.filas_sin_agencia(ss["cod_tabla"])
    if sin_ag:
        if st.button(f"🏷️ Completar la «Agencia» de {len(sin_ag)} fila(s) según el formato del código", key="cod_btn_agencia",
                     help="GS1 = solo dígitos (8, 12, 13 o 14); HIBCC = empieza con «+»; ICCBBA = empieza con «=» o «&». Solo llena celdas vacías, no toca el código "
                          "y deja un aviso para que lo confirmes con el documento del fabricante."):
            df2, n = ns.completar_agencia_por_formato(ss["cod_tabla"])
            _poner_tabla(df2)
            ss["cod_msg"] = f"✅ Se completó la agencia de {n} fila(s) según el formato del código (queda un aviso en «Alertas» para confirmarla)."
            st.rerun()

    # ---------- atributos de la plantilla INVIMA
    with st.expander("🧾 Atributos de la plantilla de INVIMA: presentación comercial, códigos alternos, unidad mínima de consumo", expanded=False):
        st.caption("Estos datos salen tal cual en la hoja «Atributos». **Empaque, unidad y catálogo son listas de INVIMA**: el valor debe ser exactamente uno de la lista.")
        reg_op = ["Todos los registros"] + sorted({r for r in base["Registro"].tolist() if r.strip()})
        a1, a2, a3, a4, a5 = st.columns([1.2, 1.2, 1, 1.4, 1.2])
        v_emp = a1.selectbox("Empaque", [""] + list(listas.get("empaque", ni.CONTENEDORES)), key="cod_ap_emp")
        v_con = a2.text_input("Contenido", key="cod_ap_con", placeholder="1")
        v_uni = a3.selectbox("Unidad de medida", [""] + list(listas.get("unidad", ni.UNIDADES_MEDIDA)), key="cod_ap_uni")
        v_cat = a4.selectbox("Catálogo unidad mínima", [""] + list(listas.get("catalogo", ni.CATALOGO)), key="cod_ap_cat")
        v_reg = a5.selectbox("Aplicar a", reg_op, key="cod_ap_reg")
        if st.button("✍️ Aplicar a las celdas vacías", key="cod_btn_aplicar_valores", use_container_width=True,
                     help="Solo llena celdas que estén vacías; nunca pisa lo que ya escribiste. Lo decides tú: la app no supone la presentación comercial."):
            mask = None if v_reg.startswith("Todos") else (base["Registro"] == v_reg)
            vals = {"ENVASE": v_emp, "CONTENIDO": v_con.strip(), "UNIDAD DE MEDIDA": v_uni, "Catálogo unidad mínima": v_cat}
            df2, n = ns.aplicar_a_vacios(ss["cod_tabla"], vals, mask)
            if n:
                _poner_tabla(df2)
                ss["cod_msg"] = f"✅ Se llenaron {n} celda(s) vacía(s) con los valores que elegiste."
                st.rerun()
            else:
                st.info("No hay celdas vacías por llenar con esos valores (o no elegiste ninguno).")
        g1, g2 = st.columns([3, 2])
        with g1:
            up_g = st.file_uploader("Mi lista de códigos GMDN (Excel con código, nombre, definición y estado) — opcional",
                                    type=["xlsx"], key="cod_up_gmdn",
                                    help="Ejemplo: «Codigos y definiciones GMDN.xlsx». Solo se usa en esta sesión (no se guarda). Permite validar que el código "
                                         "exista y esté activo, y completar la descripción de unidad mínima con la definición en español.")
            if up_g is not None and ss.get("gmdn_ref_nombre") != up_g.name:
                try:
                    ss["gmdn_ref"] = ns.cargar_lista_gmdn(up_g.getvalue())
                    ss["gmdn_ref_nombre"] = up_g.name
                except Exception as e:
                    st.error(f"No pude leer la lista GMDN: {e}")
            if ss.get("gmdn_ref"):
                st.caption(f"✅ Lista GMDN cargada: **{len(ss['gmdn_ref'])}** códigos ({ss.get('gmdn_ref_nombre', '')}).")
        with g2:
            st.write("")
            if st.button("🧬 Completar con mi lista GMDN", key="cod_btn_gmdn_desc", use_container_width=True, disabled=not ss.get("gmdn_ref"),
                         help="Pone la definición GMDN en «Descripción unidad mínima» (solo si está vacía) y el estado del código."):
                df2, n = ns.completar_desc_min(ss["cod_tabla"], ss["gmdn_ref"])
                df2, n2 = ns.estado_gmdn_desde_lista(df2, ss["gmdn_ref"])
                _poner_tabla(df2)
                ss["cod_msg"] = f"✅ {n} descripción(es) de unidad mínima completadas y {n2} estado(s) GMDN actualizados desde tu lista."
                st.rerun()
        ed2 = st.data_editor(
            base[_COLS_ATRIB], key=f"cod_editor_atrib_{ss['cod_ver']}", hide_index=True, use_container_width=True, num_rows="fixed", height=360,
            disabled=["Registro", "Referencia"],
            column_config={
                "ENVASE": cc.SelectboxColumn("Empaque", options=_opciones(listas.get("empaque", ni.CONTENEDORES), base["ENVASE"])),
                "UNIDAD DE MEDIDA": cc.SelectboxColumn("Unidad de medida", options=_opciones(listas.get("unidad", ni.UNIDADES_MEDIDA), base["UNIDAD DE MEDIDA"])),
                "CONTENIDO": cc.TextColumn("Contenido"),
                "Agencia alterno 1": cc.SelectboxColumn(options=_opciones(listas.get("ag1", ni.AGENCIAS), base["Agencia alterno 1"])),
                "Agencia alterno 2": cc.SelectboxColumn(options=_opciones(listas.get("ag2", ni.AGENCIAS), base["Agencia alterno 2"])),
                "Agencia alterno 3": cc.SelectboxColumn(options=_opciones(listas.get("ag3", ni.AGENCIAS), base["Agencia alterno 3"])),
                "Cond. empaque": cc.SelectboxColumn("Cond. empaque", options=_opciones(listas.get("cond_emp", ni.COND_EMPAQUE), base["Cond. empaque"])),
                "Catálogo unidad mínima": cc.SelectboxColumn("Catálogo unidad mínima", options=_opciones(listas.get("catalogo", ni.CATALOGO), base["Catálogo unidad mínima"])),
                "UDI-DI alterno 1": cc.TextColumn(), "UDI-DI alterno 2": cc.TextColumn(), "UDI-DI alterno 3": cc.TextColumn(),
            })

    ed = fusionar_ediciones(base, ed1, ed2)
    ss["cod_tabla"] = ed
    _panel_vocabulario(ns, ed, listas)
    m = ns.resumen_cobertura(ed)
    if not m.empty:
        t_ref, t_di, t_gm = int(m["Referencias"].sum()), int(m["Con UDI-DI"].sum()), int(m["Con GMDN"].sum())
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Referencias", t_ref)
        k2.metric("Con UDI-DI", f"{t_di}", f"{round(100 * t_di / max(t_ref, 1))} %")
        k3.metric("Con GMDN", t_gm)
        k4.metric("Sin UDI-DI", t_ref - t_di)
        with st.expander("Cobertura por registro"):
            st.dataframe(m, hide_index=True, use_container_width=True)


def _paso_verificar(ns):
    ss = st.session_state
    st.markdown("##### 🛡️ 3. Verificar los códigos que ya tengo")
    st.caption("Cruza cada UDI-DI con GUDID (FDA) y NMPA (China): confirma que existe **y que pertenece a esa misma referencia**, "
               "avisa si el dígito de control GS1 no cuadra y si se repite dentro de un mismo registro. No cambia ningún código.")
    ver_nmpa = st.checkbox("Consultar también la base de China (NMPA) para todos los códigos (más lento)", value=False, key="cod_ver_nmpa",
                           help="Por defecto NMPA solo se consulta cuando el prefijo GS1 del código apunta a China (690–699).")
    if st.button("🛡️ Verificar los códigos de la tabla", key="cod_btn_verificar", use_container_width=True):
        if (ss["cod_tabla"]["UDI-DI"].str.strip() == "").all():
            st.info("Todavía no hay códigos en la tabla.")
        else:
            upd, cerrar = _barra("Verificando…")
            with st.spinner("Contrastando con las bases…"):
                df_v, n = ns.verificar_codigos_tabla(ss["cod_tabla"], progreso=lambda a, b: upd(a, b),
                                                     usar_nmpa=True if ver_nmpa else "auto")
            cerrar()
            _poner_tabla(df_v)
            ss["cod_msg"] = f"✅ Se verificaron {n} código(s). Revisa la columna «Verificación» y «Alertas»."
            st.rerun()


def _preparar_agentes(ctx: dict):
    """Carga los interruptores del panel de agentes (si ese módulo no está o falla, todos los revisores siguen encendidos)."""
    try:
        import nexus_agentes as na
        na.preparar_sesion(st.session_state, lambda: na.crear_persistencia(ctx.get("obtener_o_crear_hoja")), usuario=ctx.get("usuario", ""))
    except Exception:
        pass


def _equipo_calidad():
    """Qué corre hoy según el panel de agentes: (lista para revisar_tabla o None si corren todos, ¿auditor encendido?, claves apagadas).
    Ante cualquier duda corre todo: apagar un control es siempre una decisión explícita de quien trabaja (cada usuario maneja los suyos)."""
    try:
        import nexus_agentes as na
        activos, auditor = na.calidad_activos(st.session_state)
        apagados = tuple(k for k in na.CLAVES_REVISORES if activos is not None and k not in activos)
        return activos, bool(auditor), apagados + (() if auditor else ("auditor",))
    except Exception:
        return None, True, ()


def _aviso_apagados(apagados, donde: str):
    """Avisa qué revisores no corrieron: sin esto, «Listo para cargar» parecería querer decir más de lo que dice."""
    if not apagados:
        return
    import nexus_calidad as nq
    nombres = ", ".join(nq.NOMBRE_AGENTE.get(k, k) for k in apagados)
    st.warning(f"⏸ Tienes controles apagados en «🤖 Equipo de agentes» ({nombres}). {donde}")


def _caras_equipo(estados: dict) -> str:
    """Fila con la cara de cada revisor. `estados`: {clave: «reposo»/«leyendo»/«ok»/«revisar»/«mal»/«apagado»}.
    Es un adorno: si falta nexus_rostros (o cualquier otra cosa falla) devuelve «» y la pantalla sigue igual."""
    try:
        import html as _html
        import nexus_agentes as na
        import nexus_calidad as nq
        import nexus_rostros as nr
        trozos = []
        for clave, _nombre, _desc in nq.AGENTES:
            a = na.agente(clave)
            quien = nr.persona(clave, a.grupo).nombre
            rol = _html.escape(a.nombre.split(" ", 1)[-1] if a.nombre[:1] and not a.nombre[:1].isalnum() else a.nombre)
            trozos.append(f"<div style='text-align:center;width:104px'>{nr.rostro_img(clave, estados.get(clave, 'reposo'), 68, a.grupo)}"
                          f"<div style='font-size:13px;font-weight:700;color:#0b1d3a;margin-top:2px'>{_html.escape(quien)}</div>"
                          f"<div style='font-size:11px;color:#64748b;line-height:13px'>{rol}</div></div>")
        return "<div style='display:flex;flex-wrap:wrap;gap:10px 16px;justify-content:center;margin:6px 0 10px 0'>" + "".join(trozos) + "</div>"
    except Exception:
        return ""


def _paso_calidad():
    import nexus_calidad as nq
    ss = st.session_state
    agentes, _auditor, apagados = _equipo_calidad()
    st.markdown("##### 🧪 4. Control de calidad — equipo de revisores")
    vacios = nq.campos_vacios(ss["cod_tabla"])
    if not vacios.empty:
        with st.expander(f"📋 Campos obligatorios vacíos ({len(vacios)} campo(s)): qué completar de golpe", expanded=False):
            st.dataframe(vacios, hide_index=True, use_container_width=True)
            st.caption("Usa el cuadro «Atributos de la plantilla» (aplicar a las celdas vacías) para empaque, contenido, unidad y catálogo; "
                       "la descripción de unidad mínima sale de tu lista GMDN; el GMDN y el UDI-DI salen de la búsqueda o los escribes tú.")
    st.caption("Siete revisores independientes miran la tabla desde ángulos distintos antes de que algo salga hacia INVIMA: "
               + " · ".join(n for _, n, _ in nq.AGENTES) + ". Ninguno cambia un código; solo avisan.")
    _aviso_apagados(apagados, "Lo que ellos revisan no se mirará en esta revisión.")
    zona_caras = st.empty()
    if st.button("🧪 Ejecutar el equipo de revisores", key="cod_btn_qc", use_container_width=True, type="primary"):
        zona_caras.markdown(_caras_equipo({c: ("apagado" if c in apagados else "leyendo") for c, _n, _d in nq.AGENTES}), unsafe_allow_html=True)
        with st.spinner("Los revisores están trabajando…"):
            ss["cod_h"] = nq.revisar_tabla(ss["cod_tabla"], listas=_listas_vigentes(), gmdn_ref=ss.get("gmdn_ref") or None, agentes=agentes)
            ss["cod_h_firma"] = _firma(ss["cod_tabla"])
            ss["cod_h_apagados"] = apagados
    h = ss.get("cod_h")
    if h is None:
        st.info("Todavía no se ha ejecutado la revisión. Se corre sola al generar los archivos, pero conviene verla antes.")
        return
    if ss.get("cod_h_firma") != _firma(ss["cod_tabla"]):
        st.warning("La tabla cambió después de la última revisión: vuelve a ejecutarla para ver el estado real.")
    apagados_h = tuple(ss.get("cod_h_apagados", ()))
    if apagados_h != apagados:
        st.warning("Cambió qué controles tienes encendidos desde la última revisión: vuelve a ejecutarla para ver el estado real.")
    equipo = nq.conteo_por_agente(h, apagados=apagados_h)
    resumen = nq.resumen_por_registro(ss["cod_tabla"], h)
    n_err = int(equipo["Errores"].sum())
    n_adv = int(equipo["Advertencias"].sum())
    if apagados_h:
        st.caption("«Listo para cargar» significa solo que los controles que estuvieron encendidos no encontraron errores.")
    por_nombre = {n: c for c, n, _ in nq.AGENTES}
    semaforo = {"⛔": "mal", "⚠️": "revisar", "✅": "ok", "⏸ apagado": "apagado"}
    zona_caras.markdown(_caras_equipo({por_nombre.get(f["Agente"], ""): semaforo.get(str(f["Semáforo"]).strip(), "reposo") for _, f in equipo.iterrows()}), unsafe_allow_html=True)
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Registros listos", f"{int((resumen['Estado'].str.startswith('✅')).sum())} / {len(resumen)}")
    k2.metric("Errores", n_err)
    k3.metric("Advertencias", n_adv)
    k4.metric("Informativos", int(equipo["Info"].sum()))
    st.dataframe(equipo[["Agente", "Semáforo", "Errores", "Advertencias", "Info", "Qué revisa"]], hide_index=True, use_container_width=True)
    st.dataframe(resumen, hide_index=True, use_container_width=True)
    if h.empty:
        st.success("✅ Ningún revisor encontró nada que corregir.")
        return
    with st.expander(f"📋 Hallazgos ({len(h)})", expanded=n_err > 0):
        f1, f2, f3 = st.columns(3)
        sev = f1.multiselect("Gravedad", ["⛔ ERROR", "⚠️ ADVERTENCIA", "ℹ️ INFO"], default=["⛔ ERROR", "⚠️ ADVERTENCIA"], key="cod_f_sev")
        ags = f2.multiselect("Revisor", sorted(h["Agente"].unique()), default=[], key="cod_f_ag")
        regs = f3.multiselect("Registro", sorted(h["Registro"].unique()), default=[], key="cod_f_reg")
        v = h[h["Severidad"].isin(sev)]
        if ags:
            v = v[v["Agente"].isin(ags)]
        if regs:
            v = v[v["Registro"].isin(regs)]
        st.dataframe(v.drop(columns=["fila"]), hide_index=True, use_container_width=True, height=min(520, 40 + 36 * max(len(v), 1)))
        st.caption("Se ordenan por gravedad. «Qué hacer» dice cómo corregirlo; los códigos nunca se corrigen solos.")


def _paso_entregables(ctx, ns, nc):
    import nexus_calidad as nq
    import nexus_invima as ni
    ss = st.session_state
    agentes, auditor, apagados = _equipo_calidad()
    clientes = sorted({c for c in ss["cod_tabla"]["Cliente"].tolist() if c.strip()})
    st.markdown("##### 📥 5. Entregables")
    with st.container(border=True):
        st.markdown("**📦 Archivos para INVIMA — plantilla de atributos, uno por registro sanitario**")
        modo = st.radio("Plantilla a usar", ["Base incluida (equivalente a la v4.2)", "La oficial que descargué de INVIMA (recomendado si cambió)"],
                        key="cod_pl_modo", horizontal=True)
        plantilla = None
        if modo.startswith("La oficial"):
            up = st.file_uploader("Plantilla .xlsx de INVIMA (en blanco o con ejemplos: se borran los datos que traiga)", type=["xlsx"], key="cod_up_plantilla")
            if up is not None:
                info = ni.analizar_plantilla(up.getvalue())
                if info["ok"]:
                    plantilla = up.getvalue()
                    ss["cod_plantilla_info"] = info
                    st.success(f"✅ Plantilla reconocida: hoja «{info['hoja']}», encabezados en la fila {info['fila_encabezado']}, cabe hasta "
                               f"{info['ultima_fila'] - info['primera_fila'] + 1} filas; listas desplegables leídas: "
                               + (", ".join(ni.ENCABEZADO[c] for c in info["listas"]) or "ninguna") + ".")
                    for a in info["avisos"]:
                        st.warning(a)
                    if info.get("especifica"):
                        esp = info["especifica"]
                        st.info(f"📌 Esta plantilla es de un expediente específico («Adicionar información»): **expediente {esp['expediente'] or '—'}**, "
                                f"**registro {esp['registro'] or '—'}**. Solo se llenará el registro que le corresponde; los demás necesitan su propia plantilla de INVIMA. "
                                f"El título de la hoja dice: «{info['titulo'][:220]}» — verifica que siga siendo correcto para las filas que vas a enviar.")
                else:
                    ss["cod_plantilla_info"] = None
                    for e in info["errores"]:
                        st.error(e)
            else:
                ss["cod_plantilla_info"] = None
                st.info("Sube la plantilla para usarla; mientras tanto se usa la base incluida.")
        else:
            ss["cod_plantilla_info"] = None
        solo_cod = st.checkbox("Incluir solo las referencias que ya tienen UDI-DI", value=False, key="cod_solo_cod",
                               help="Por defecto van todas las referencias; las que no tienen código se marcan en la revisión (y van al libro de faltantes).")
        _aviso_apagados(apagados, "Los archivos se generan igual, pero sin esas revisiones.")
        if st.button("📦 Generar los archivos de INVIMA", key="cod_btn_zip", use_container_width=True, type="primary"):
            if modo.startswith("La oficial") and plantilla is None:
                st.error("Sube primero la plantilla oficial (o elige la base incluida).")
            else:
                cerrar = None
                try:
                    upd, cerrar = _barra("Generando archivos…")
                    with st.spinner("Revisando y generando…"):
                        h = nq.revisar_tabla(ss["cod_tabla"], listas=_listas_vigentes(), gmdn_ref=ss.get("gmdn_ref") or None, agentes=agentes)
                        ss["cod_h"], ss["cod_h_firma"], ss["cod_h_apagados"] = h, _firma(ss["cod_tabla"]), apagados
                        archivos, resumen, aud = ns.archivos_invima(ss["cod_tabla"], plantilla=plantilla, solo_con_codigo=solo_cod, hallazgos=h,
                                                                    progreso=lambda a, b: upd(a, b), auditar=auditor)
                    cerrar()
                    if not archivos:
                        ss["cod_zip"] = None
                        if resumen is not None and not resumen.empty:
                            st.error("No se generó ningún archivo. Esto es lo que pasó con cada registro:")
                            st.dataframe(resumen[["Cliente", "Registro", "Auditoría del archivo"]], hide_index=True, use_container_width=True)
                        else:
                            st.warning("No hay filas para generar (revisa que la tabla tenga registro y, si marcaste la casilla, UDI-DI).")
                    else:
                        ss["cod_zip"] = {"zip": ni.empaquetar_zip(archivos), "resumen": resumen, "aud": aud,
                                         "nombre": f"archivos_INVIMA_{_ahora()}.zip", "n": len(archivos), "firma": _firma(ss["cod_tabla"]),
                                         "auditor": auditor, "apagados": apagados}
                        if ctx.get("registrar_log"):
                            try:
                                ctx["registrar_log"](ctx.get("usuario", ""), f"Estándar semántico — archivos INVIMA ({len(archivos)} registros)", len(archivos))
                            except Exception:
                                pass
                except Exception as e:
                    st.error(f"No pude generar los archivos: {e}")
                finally:
                    if cerrar:
                        cerrar()
        z = ss.get("cod_zip")
        if z:
            if z.get("firma") != _firma(ss["cod_tabla"]):
                st.warning("⚠️ La tabla cambió después de generar estos archivos: el zip de abajo ya no la refleja. Genéralos de nuevo antes de cargarlos.")
            st.dataframe(z["resumen"], hide_index=True, use_container_width=True)
            if not z["aud"].empty:
                st.error("⛔ El auditor encontró diferencias entre la tabla y el archivo generado. NO los cargues; genera de nuevo o avísame.")
                st.dataframe(z["aud"].drop(columns=["fila"], errors="ignore"), hide_index=True, use_container_width=True)
            elif z.get("auditor", True):
                st.success("✅ El auditor releyó cada archivo con dos lectores distintos y todo coincide con la tabla.")
            else:
                st.warning("⏸ El auditor estaba apagado: estos archivos NO se releyeron contra la tabla. Revísalos tú antes de cargarlos a INVIMA.")
            if z.get("apagados") and not (z["apagados"] == ("auditor",)):
                st.warning("Al generar estos archivos había revisores apagados: «Listo para cargar» no cuenta lo que ellos miraban.")
            if z["resumen"]["Archivo"].astype(str).str.startswith("—").any():
                st.warning("Hay registro(s) SIN archivo (están en la tabla con «— (no generado)»): mira el motivo en «Auditoría del archivo».")
            if (z["resumen"]["Borrador"] == "Sí").any():
                st.warning("Los archivos marcados «_BORRADOR» tienen errores pendientes en la revisión de calidad (paso 4): corrígelos antes de cargarlos a INVIMA.")
            st.download_button(f"📥 {z['nombre']} ({z['n']} archivo(s))", data=z["zip"], file_name=z["nombre"], mime=ZIP_MIME,
                               key="cod_dl_zip", use_container_width=True)
            st.caption("Dentro del zip hay una carpeta por cliente y, dentro, «INVIMA <registro>» con su plantilla — como organizas tu Drive.")

    st.markdown("**Otros entregables**")
    d1, d2, d3, d4 = st.columns(4)
    with d1:
        if st.button("📗 Libro de estándar semántico (formato anterior)", key="cod_btn_libro", use_container_width=True,
                     help="Usa el libro que generaste en Registros Sanitarios (con DATOS EMPRESA) y le llena la hoja DATOS DE LAS REFERENCIAS. "
                          "Si no has generado ninguno, usa la plantilla en blanco."):
            gen = ss.get("rs_libro_generado")
            base_bytes = gen[0] if gen else ctx["bytes_plantilla"]()
            nombre = gen[1] if gen else "1._DATOS_PARA_ESTANDAR_SEMANTICO.xlsx"
            try:
                datos, n = ns.llenar_hoja_referencias(base_bytes, ss["cod_tabla"])
                ss["cod_libro"] = (datos, re.sub(r"\.xlsx$", "", nombre) + f"_REFERENCIAS_{_ahora()}.xlsx", n, bool(gen))
            except Exception as e:
                st.error(f"No pude llenar el libro: {e}")
        lib = ss.get("cod_libro")
        if lib:
            st.download_button(f"📥 {lib[1]}", data=lib[0], file_name=lib[1], mime=XLSX_MIME, key="cod_dl_libro", use_container_width=True)
            st.caption(f"{lib[2]} fila(s) en DATOS DE LAS REFERENCIAS" + ("" if lib[3] else " · ⚠ sin la hoja DATOS EMPRESA (genera primero el libro en Registros Sanitarios)."))
    with d2:
        cli_sel = st.selectbox("Faltantes de…", ["Todos los clientes"] + clientes, key="cod_sel_faltantes", label_visibility="collapsed")
        _cli_falt = None if cli_sel.startswith("Todos") else cli_sel
        st.download_button("📥 Libro de faltantes (para el cliente)",
                           data=_entregable(ss, "faltantes", f"{_firma(ss['cod_tabla'])}|{_cli_falt}",
                                            lambda: ns.libro_faltantes(ss["cod_tabla"], _cli_falt)),
                           file_name=f"faltantes_{_ahora()}.xlsx", mime=XLSX_MIME, key="cod_dl_falt", use_container_width=True)
    with d3:
        _rev = ss.get("cod_rev")
        st.download_button("📥 Reporte con evidencias",
                           data=_entregable(ss, "evidencias", f"{_firma(ss['cod_tabla'])}|{_firma(_rev) if _rev is not None else ''}",
                                            lambda: ns.reporte_evidencias(ss["cod_tabla"], _rev)),
                           file_name=f"codigos_evidencias_{_ahora()}.xlsx", mime=XLSX_MIME, key="cod_dl_rep", use_container_width=True)
    with d4:
        h = ss.get("cod_h")
        if h is not None:
            st.download_button("📥 Informe de calidad",
                               data=_entregable(ss, "informe_qc", f"{_firma(ss['cod_tabla'])}|{_firma(h)}",
                                                lambda: nq.informe_xlsx(h, nq.resumen_por_registro(ss["cod_tabla"], h), nq.conteo_por_agente(h))),
                               file_name=f"informe_calidad_{_ahora()}.xlsx", mime=XLSX_MIME, key="cod_dl_qc", use_container_width=True)
        else:
            st.button("📥 Informe de calidad", disabled=True, key="cod_dl_qc_off", use_container_width=True, help="Ejecuta primero el equipo de revisores (paso 4).")

    with st.expander("🔗 Dónde verificar a mano lo que no se puede consultar aquí"):
        for e in nc.enlaces_verificacion():
            st.markdown(f"- **[{e['fuente']}]({e['url']})** — {e['para']}")
        st.caption("Para códigos GMDN, la fuente oficial es GMDN Agency (tiene usuario de solo consulta): ahí se confirma que el código esté activo.")


def render_tab_codigos(ctx: dict):
    """Flujo guiado de Estándar Semántico."""
    import nexus_codigos as nc
    import nexus_semantico as ns
    ss = st.session_state
    for k, v in (("cod_base", None), ("cod_tabla", None), ("cod_ver", 0), ("cod_rev", None), ("cod_msg", ""), ("cod_libro", None),
                 ("cod_h", None), ("cod_h_firma", ""), ("cod_zip", None), ("gmdn_ref", {}), ("cod_plantilla_info", None)):
        ss.setdefault(k, v)
    _preparar_agentes(ctx)
    st.markdown(
        "<p style='color:#475569;'>Busca los <b>UDI-DI</b> y los <b>GMDN</b> de las referencias, completa los atributos que pide INVIMA y arma "
        "<b>un archivo de la plantilla por cada registro sanitario</b>, revisado por un equipo de controles automáticos. "
        "<b>Regla de oro:</b> nunca se deduce ni se corrige un código — solo entra lo que una fuente o un documento dice, "
        "y queda anotado de dónde salió.</p>", unsafe_allow_html=True)
    with st.expander("📖 Guía rápida: cómo se usa y qué revisa cada control", expanded=False):
        st.markdown(
            "**Orden de trabajo**\n"
            "1. **Referencias**: salen del consolidado de ✅ Registros Sanitarios, de un Excel, o de archivos de INVIMA que ya hiciste.\n"
            "2. **Buscar** en GUDID (EE. UU.), NMPA (China) y EUDAMED (UE). Solo se llena solo lo que coincide con la *misma* referencia y una empresa afín al fabricante; lo demás queda como candidato para que decidas.\n"
            "3. **Tabla de trabajo**: corriges o completas a mano; la presentación comercial y la unidad mínima de consumo van en el cuadro de atributos.\n"
            "4. **Verificar**: confirma que cada UDI-DI existe y es de esa referencia.\n"
            "5. **Equipo de revisores**: formato, coherencia, vocabulario de INVIMA, fuentes, GMDN, completitud y un auditor que relee el archivo ya generado.\n"
            "6. **Entregables**: un zip con una carpeta por cliente y registro. Si el registro tiene errores pendientes, el archivo sale marcado `_BORRADOR`.\n\n"
            "**Reglas que la app respeta**\n"
            "- Un UDI-DI jamás se deduce ni se «corrige» (ni por secuencia ni por dígito de control): puede ser de otro producto. Si no existe, queda en *faltantes* y se crea en GS1.\n"
            "- El mismo UDI-DI puede repetirse entre registros distintos, pero **no dentro de un mismo registro**.\n"
            "- «Sin resultados» no significa que el código no exista: cada base solo conoce lo que se registró en ella.\n"
            "- Los documentos no tienen que estar en español para servir; las traducciones se hacen al final.\n"
            "- Condicional: si la solicitud la presenta un tercero y no el titular, INVIMA pide **poder**; si el fabricante no tiene UDI-DI, debe crearlo en GS1."
        )
    _paso_entrada(ctx, ns)
    if ss["cod_tabla"] is None or ss["cod_tabla"].empty:
        st.info("Carga referencias para empezar: desde el consolidado de ✅ Registros Sanitarios, desde un Excel o desde archivos de INVIMA ya hechos.")
        return
    _paso_buscar(ctx, ns, nc)
    _paso_candidatos(ns)
    _paso_codigos_existentes(ctx, ns)
    _paso_tabla(ctx, ns)
    _paso_verificar(ns)
    _paso_calidad()
    _paso_entregables(ctx, ns, nc)


# =========================================================================================
# DIAGNÓSTICO
# =========================================================================================
def _estado(ok, texto_ok="✅ listo", texto_no="⛔ falta"):
    return texto_ok if ok else texto_no


def _hay_gemini(ctx, hay) -> bool:
    """¿Hay llave de Gemini? Se pregunta a la misma función que usa la app para leerla (así el diagnóstico no puede contradecirla)."""
    f = ctx.get("obtener_key_gemini")
    if f:
        try:
            return bool(str(f() or "").strip())
        except Exception:
            return False
    return hay("gemini", "api_key") or hay("GEMINI_API_KEY")


# ---------------------------------------------------------------------------------------------
#  Prueba de los modelos de Gemini que leen documentos (con la llave real de quien la corre)
# ---------------------------------------------------------------------------------------------
PRUEBA_GEMINI_ESPERADO = {"numero": "CVL-2026-07421", "fecha_iso": "2026-03-14", "firmante": "María Pérez Suárez", "vigencia_declarada": False}
PRUEBA_GEMINI_SISTEMA = ("Eres un lector de documentos. Devuelve SOLO un objeto JSON con las claves pedidas. "
                         "Copia los datos tal como están escritos en el documento. Si algo no aparece escrito, no lo inventes.")
PRUEBA_GEMINI_PEDIDO = ('Del documento adjunto devuelve este JSON: {"numero": <número de documento, tal cual>, "fecha_iso": <fecha de expedición como AAAA-MM-DD>, '
                        '"firmante": <nombre completo de quien firma, con sus tildes>, "vigencia_declarada": <true solo si el documento dice por cuánto tiempo vale; '
                        "si no lo dice, false>}")


def pdf_prueba_gemini() -> bytes:
    """Un PDF de una página con datos conocidos (de él se sabe qué debe leer cada modelo). Está hecho a mano, sin librerías externas."""
    import nexus_dossier as nd
    L = nd._Lienzo()
    L.texto(60, 740, "CERTIFICADO DE PRUEBA NEXUSCORE", 18, "F2")
    L.texto(60, 700, "Document number: CVL-2026-07421", 13)
    L.texto(60, 676, "Issued on March 14, 2026, in Bogotá, Colombia.", 13)
    L.texto(60, 652, "Signed by: María Pérez Suárez, Technical Director", 13)
    L.texto(60, 600, "Este documento es solo una prueba del sistema.", 11, "F3")
    return nd._pdf_raw([(612.0, 792.0, L.bytes())])


def _norm_txt(t) -> str:
    import unicodedata
    return re.sub(r"\s+", " ", "".join(c for c in unicodedata.normalize("NFKD", str(t or "")) if not unicodedata.combining(c))).strip().casefold()


def evaluar_lectura_prueba(texto: str) -> str:
    """Compara lo que devolvió un modelo con lo esperado. «✅ …», «⚠️ …» (responde pero algo no cuadra) o «⛔ …» (no sirve para leer)."""
    import json
    try:
        d = json.loads(texto)
        if not isinstance(d, dict):
            raise ValueError("no es un objeto")
    except Exception:
        return f"⚠️ Responde, pero no en JSON válido: «{str(texto)[:70]}»"
    mal = []
    for k, esperado in PRUEBA_GEMINI_ESPERADO.items():
        v = d.get(k)
        if isinstance(esperado, bool):
            if v is not esperado:
                mal.append(f"{k}: dijo {v!r}, debía ser {esperado!r}")
        elif _norm_txt(v) != _norm_txt(esperado):
            mal.append(f"{k}: leyó «{v}», debía ser «{esperado}»")
        elif str(v).strip() != esperado:
            mal.append(f"{k}: perdió las tildes o mayúsculas («{v}»)")
    if not mal:
        return "✅ Lee bien: número, fecha, nombre con tildes y no inventa lo que no está"
    graves = [m for m in mal if "tildes" not in m]
    return ("⛔ " if graves else "⚠️ ") + "; ".join(mal)


def probar_modelos_gemini(llamar, modelos, reloj=time.time) -> list:
    """Una consulta a cada modelo con la MISMA configuración con la que leen documentos (PDF adjunto, JSON garantizado, «pensar» poco, sin esperar cupo).
    `llamar` es la función de Gemini de la app; `modelos` es [(papel, modelo)]. Nunca incluye la llave: solo el motivo del error."""
    pdf = pdf_prueba_gemini()
    filas = []
    for papel, modelo in modelos:
        t = reloj()
        try:
            texto = llamar(PRUEBA_GEMINI_SISTEMA, [{"role": "user", "content": PRUEBA_GEMINI_PEDIDO}], modelo=modelo, max_tokens=16384, pdf_bytes=pdf,
                           timeout=90, json_mode=True, thinking_budget=2048, esperar_cupo=False)
            estado = evaluar_lectura_prueba(texto)
        except Exception as e:                                            # noqa: BLE001 — cada modelo se informa por separado
            msg = re.sub(r"\s+", " ", str(e))
            if "404" in msg or "not found" in msg.lower() or "no longer available" in msg.lower():
                msg = "El modelo no existe o no está disponible para tu llave (404). " + msg[:120]
            elif "429" in msg or "límite de uso" in msg:
                msg = "Sin cupo por ahora (429): el programa pasaría al siguiente modelo. " + msg[:100]
            elif "403" in msg or "API key" in msg:
                msg = "La llave no tiene permiso o no es válida (403/400). " + msg[:120]
            estado = "⛔ " + msg[:260]
        filas.append({"Papel": papel, "Modelo": modelo, "Resultado": estado, "Tiempo": f"{reloj() - t:.1f} s"})
    return filas


def render_diagnostico(ctx: dict):
    """Pantalla de salud del sistema. Nunca muestra el valor de un secreto, solo si existe y si tiene pinta de válido."""
    import importlib
    import platform
    import shutil
    import sys
    import nexus_codigos as nc
    ss = st.session_state
    st.markdown("<p style='color:#475569;'>Revisa en un vistazo si todo lo que necesita Estándar Semántico está bien configurado. "
                "No muestra ningún secreto: solo si existe y si parece válido.</p>", unsafe_allow_html=True)

    st.markdown("##### 🧩 Archivos de la aplicación")
    filas = []
    for mod in ("nexus_codigos", "nexus_semantico", "nexus_invima", "nexus_calidad", "nexus_dossier", "nexus_ui",
                "nexus_fm007_datos", "nexus_tramite", "nexus_cvl", "nexus_ocr", "nexus_cruce", "nexus_doc", "nexus_erl", "nexus_ccaa",
                "nexus_agentes", "nexus_rostros", "nexus_mesa_ui"):
        try:
            m = importlib.import_module(mod)
            filas.append({"Archivo": mod + ".py", "Estado": "✅ cargado", "Versión": getattr(m, "VERSION", getattr(m, "VERSION_MOTOR", "—"))})
        except Exception as e:
            filas.append({"Archivo": mod + ".py", "Estado": f"⛔ {type(e).__name__}: {str(e)[:80]}", "Versión": "—"})
    st.dataframe(pd.DataFrame(filas), hide_index=True, use_container_width=True)
    if any(f["Estado"].startswith("⛔") for f in filas):
        st.error("Falta subir a GitHub alguno de los archivos de arriba (junto a app.py) o tiene un error.")

    st.markdown("##### 🔐 Secrets (solo se ve si existen)")

    def hay(*ruta):
        try:
            v = st.secrets
            for k in ruta:
                v = v[k]
            return bool(str(v).strip()) if not hasattr(v, "keys") else True
        except Exception:
            return False
    k_fda = ""
    try:
        k_fda = str(st.secrets.get("openfda_api_key", "")).strip()
    except Exception:
        pass
    valida = nc.llave_openfda_valida(k_fda) if k_fda else None
    sec = [
        {"Secret": "gcp (cuenta de servicio de Google · Sheets/usuarios)", "Estado": _estado(hay("gcp"), "✅ presente", "⛔ falta"), "Para qué": "Iniciar sesión y registrar historial"},
        {"Secret": "gemini.api_key", "Estado": _estado(_hay_gemini(ctx, hay), "✅ presente", "⛔ falta"), "Para qué": "Lectura de documentos con IA"},
        {"Secret": "openfda_api_key", "Estado": ("➖ no hay (se usa sin llave: 1.000 consultas/día)" if not k_fda else
                                                  ("✅ formato válido" if valida else "⚠️ NO parece una llave real (se ignora; bórrala o pon la verdadera)")),
         "Para qué": "Subir el límite de consultas a openFDA (opcional)"},
        {"Secret": "socrata_app_token", "Estado": _estado(hay("socrata_app_token"), "✅ presente", "➖ no hay (opcional)"), "Para qué": "Consultas a datos.gov.co (opcional)"},
    ]
    st.dataframe(pd.DataFrame(sec), hide_index=True, use_container_width=True)
    if hay("oauth_drive") or hay("drive"):
        st.caption("ℹ️ Tu Secrets todavía tiene `oauth_drive` o `drive`: eran de Documentación Post-Venta, que ya no está en esta app. Puedes borrarlos.")

    st.markdown("##### 🖥️ Programas y paquetes")
    pk = []
    for nombre, ver in (("Python", platform.python_version()), ("Streamlit", getattr(st, "__version__", "?")), ("pandas", pd.__version__)):
        pk.append({"Componente": nombre, "Estado": f"✅ {ver}"})
    for mod in ("openpyxl", "xlsxwriter", "requests", "bs4", "selenium", "pypdf", "gspread"):
        try:
            m = importlib.import_module(mod)
            pk.append({"Componente": mod, "Estado": f"✅ {getattr(m, '__version__', 'instalado')}"})
        except Exception:
            pk.append({"Componente": mod, "Estado": "⛔ no instalado (revisa requirements.txt)"})
    navegador = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    driver = shutil.which("chromedriver") or shutil.which("chromium.chromedriver")
    pk.append({"Componente": "Chromium (EUDAMED)", "Estado": "✅ " + navegador if navegador else "⛔ no está (revisa packages.txt: chromium)"})
    pk.append({"Componente": "chromedriver (EUDAMED)", "Estado": "✅ " + driver if driver else "⛔ no está (revisa packages.txt: chromium-driver)"})
    st.dataframe(pd.DataFrame(pk), hide_index=True, use_container_width=True)
    st.caption(f"Python {sys.version.split()[0]} · {platform.system()}")

    st.markdown("##### 🌐 Conexiones")
    st.caption("Cada prueba hace una sola consulta liviana.")
    if st.button("🔌 Probar las conexiones", key="diag_btn_probar", use_container_width=True):
        import requests
        res = []

        def probar(nombre, fn):
            t = time.time()
            try:
                ok, detalle = fn()
            except Exception as e:
                ok, detalle = False, f"{type(e).__name__}: {nc.sin_secretos(e)[:120]}"
            res.append({"Servicio": nombre, "Estado": ("✅ " if ok else "⛔ ") + detalle, "Tiempo": f"{time.time() - t:.1f} s"})

        def p_openfda():
            params = {"limit": 1}
            if valida:
                params["api_key"] = k_fda
            r = requests.get(nc.URL_OPENFDA_UDI, params=params, timeout=15, headers={"User-Agent": nc._UA})
            resto = r.headers.get("X-RateLimit-Remaining")
            if r.status_code == 200:
                return True, "responde" + (f" · te quedan {resto} consultas hoy" if resto else "")
            if r.status_code == 403:
                return False, "403: la llave de openFDA es inválida (quítala de Secrets o pon la real)"
            if r.status_code == 429:
                return False, ("429: se alcanzó el límite de consultas de openFDA (sin llave: 240 por minuto y 1.000 por día por conexión). "
                               "Espera un minuto, o pon una llave gratuita en Secrets (openfda_api_key) para subir el límite a 120.000 por día")
            return False, f"HTTP {r.status_code}"

        def p_gudid():
            r = requests.get(nc.URL_GUDID_LOOKUP, params={"di": "00000000000000"}, timeout=15, headers={"User-Agent": nc._UA})
            return r.status_code < 500, f"responde (HTTP {r.status_code})"

        def p_nmpa():
            r = requests.get(nc.URL_NMPA_HOME, timeout=15, headers={"User-Agent": nc._UA})
            return r.status_code < 500, f"responde (HTTP {r.status_code})"

        def p_gemini():
            if not ctx.get("gemini"):
                return False, "no disponible en esta sesión"
            t = ctx["gemini"]("Responde solo con la palabra OK.", [{"role": "user", "content": "ping"}], max_tokens=20, timeout=25)
            return bool(str(t).strip()), "responde"

        def p_sheets():
            if not ctx.get("cliente_gspread"):
                return False, "no disponible en esta sesión"
            c = ctx["cliente_gspread"]()
            return c is not None, "credenciales válidas"

        probar("openFDA (UDI)", p_openfda)
        probar("AccessGUDID (NIH)", p_gudid)
        probar("NMPA (China)", p_nmpa)
        probar("Gemini (IA)", p_gemini)
        probar("Google Sheets", p_sheets)
        ss["diag_res"] = res
    if ss.get("diag_res"):
        st.dataframe(pd.DataFrame(ss["diag_res"]), hide_index=True, use_container_width=True)

    if ctx.get("gemini") and ctx.get("modelos_gemini"):
        st.markdown("##### 🧪 Modelos de Gemini que leen los documentos")
        st.caption("Cada modelo lee un PDF de prueba con datos conocidos (un número, una fecha en inglés, un nombre con tildes y algo que NO está escrito) y se compara con lo esperado. "
                   "Son pocas consultas pequeñas. Muestra si el modelo existe en tu cuenta, si responde en JSON y si lee bien; nunca muestra tu llave.")
        if st.button("🧪 Probar los modelos de Gemini", key="diag_btn_modelos", use_container_width=True):
            with st.spinner("Probando cada modelo con un PDF de prueba…"):
                ss["diag_modelos"] = probar_modelos_gemini(ctx["gemini"], list(ctx["modelos_gemini"]()))
        if ss.get("diag_modelos"):
            st.dataframe(pd.DataFrame(ss["diag_modelos"]), hide_index=True, use_container_width=True)
            if all(f["Resultado"].startswith("⛔") for f in ss["diag_modelos"]):
                st.error("Ningún modelo pudo leer el PDF de prueba: los agentes de documento devolverán «REVISAR» (nunca «SIRVE») hasta que se arregle. "
                         "Revisa la llave en Secrets o los nombres de los modelos.")
            elif any(f["Resultado"].startswith("⛔") for f in ss["diag_modelos"]):
                st.warning("Algún modelo falló: el programa salta automáticamente al siguiente de la lista. Puedes cambiar los nombres en Secrets "
                           "(`[gemini] modelos = \"a, b\"` y `modelo_fuerte = \"c\"`).")
            else:
                st.success("Todos los modelos leyeron bien el PDF de prueba.")
    st.caption("Los sitios de Corea (MFDS), GMDN Agency y datos.gov.co pueden bloquear servidores en la nube; para esos se dan los enlaces de consulta manual.")


# =========================================================================================
# DOSSIER FOLIADO
# =========================================================================================
TITULO_ANEXO_1 = "Formulario de solicitud (ASS-RSA-FM007)"

# Requisitos condicionales: SIEMPRE se muestran, con su condición, aunque no apliquen al caso.
RECORDATORIOS_CONDICIONALES = [
    ("2", "Poder", "Solo si la solicitud la presenta un tercero como apoderado. NO se pide cuando Tree Global Trading hace el trámite a nombre del cliente."),
    ("6", "Existencia y representación legal", "Titular colombiano: basta la cámara de comercio (RUES). Titular extranjero: prueba de constitución/existencia del titular y del fabricante."),
    ("7", "CCAA / BPM", "La fecha y el número de radicado del CCAA no se diligencian en el formulario; del CCAA solo se usa el director técnico."),
    ("9", "Estudios técnicos / COA", "El certificado de análisis (COA) se solicita siempre."),
    ("11", "Método de esterilización", "Si es estéril: método, norma y estudios. Si no aplica: carta del fabricante que lo diga (modelo bilingüe de Tree en «5. DOCUMENTOS MODELO»)."),
    ("13", "Vida útil", "Solo si el producto declara vida útil (estéril o no): estudios de estabilidad. La carta sola es únicamente cuando no aplica declararla."),
    ("14", "Etiquetas", "Aquí van solo las etiquetas; los insertos y manuales se incluyen en el numeral 8."),
    ("19", "Estudios clínicos", "Solo riesgo IIb y III."),
    ("20", "Tarjeta implantable", "Solo IIb/III implantables (permanecen ≥ 30 días en el cuerpo)."),
    ("tarifa", "Exención de tarifa por microempresa", "Solo si el titular la usa: carta del contador, fotocopia de la cédula y tarjeta profesional (3 documentos)."),
    ("manuales", "Declaración de manuales de operación y mantenimiento en castellano", "Registro nuevo de riesgo I y IIa: el portal la exige al someter (PDF, máx. 10 MB) aunque el formulario de "
     "dispositivos médicos no la pida; en equipos biomédicos es el ítem 15. Carta del cliente con su membrete, lista para la firma del representante legal; va suelta a SOMETER, sin folio."),
]


def _opciones_anexo(checklist):
    ops = {"": "— sin asignar (no se incluye) —", "1": f"1 — {TITULO_ANEXO_1}"}
    for it in checklist:
        ops[str(it["item"])] = f"{it['item']} — {it['titulo']}"
    return ops


def render_dossier_foliado(ctx: dict):
    """ctx: checklist (CHECKLIST_DM), resultados (clasificación IA o None), bytes_por_archivo (dict o None),
    equipo (str), riesgo (str), registrar_log, usuario."""
    import nexus_dossier as nd
    ss = st.session_state
    checklist = ctx["checklist"]
    opciones = _opciones_anexo(checklist)
    inv_opc = {v: k for k, v in opciones.items()}
    resultados = ctx.get("resultados") or []
    bytes_prev = dict(ctx.get("bytes_por_archivo") or {})
    riesgo = ctx.get("riesgo", "")

    st.markdown("---")
    st.markdown("### 🧱 Armar dossier foliado")
    st.caption("Ordena los documentos por anexo, crea la **hoja separadora** de cada uno (con su rango de folios), estampa el **folio** en "
               "cada página, agrega **marcadores** (anexo → documento) y corta **un PDF por anexo** para la carpeta SOMETER. "
               "Todo con los documentos que tú subes: no se inventa nada.")

    extra = st.file_uploader("Agregar más PDF (formulario, traducciones, documentos que la IA no clasificó…)", type=["pdf"],
                             accept_multiple_files=True, key="dos_up_extra")
    archivos = dict(bytes_prev)
    for f in extra or []:
        archivos[f.name] = f.getvalue() if hasattr(f, "getvalue") else f.read()
    if not archivos:
        st.info("Sube los PDF arriba (o clasifícalos primero con la IA) para armar el dossier.")
        return

    # ---------- tabla de asignación
    clasif = {r.get("Archivo_Original"): r for r in resultados}
    sig = (tuple(sorted((n, len(b)) for n, b in archivos.items())),
           tuple(sorted((str(r.get("Archivo_Original")), str(r.get("Item"))) for r in resultados)))
    if ss.get("dos_sig") != sig:
        filas = []
        for k, (nombre, b) in enumerate(archivos.items()):
            r = clasif.get(nombre, {})
            item = r.get("Item")
            anexo = str(item) if isinstance(item, int) else ""
            try:
                from pypdf import PdfReader
                n_pag = len(PdfReader(io.BytesIO(b), strict=False).pages)
            except Exception:
                n_pag = 0
            filas.append({"Incluir": bool(anexo), "Archivo": nombre, "Anexo": opciones.get(anexo, opciones[""]),
                          "Tipo": "Traducción al español" if nd.detectar_tipo_por_nombre(nombre) == "traduccion" else "Original",
                          "Orden": k + 1, "Título en la separadora (opcional)": "", "Páginas": n_pag})
        ss["dos_tabla"] = pd.DataFrame(filas)
        ss["dos_sig"] = sig
        ss["dos_ver"] = ss.get("dos_ver", 0) + 1
        ss["dos_resultado"] = None

    st.markdown("##### 1. ¿A qué anexo va cada documento?")
    st.caption("La IA ya propuso el anexo de los que clasificó; corrígelo si hace falta. El **orden** manda dentro de cada anexo "
               "(pon el original antes de su traducción). Los que dejes sin anexo no se incluyen.")
    ed = st.data_editor(
        ss["dos_tabla"], key=f"dos_editor_{ss['dos_ver']}", hide_index=True, use_container_width=True, num_rows="fixed",
        disabled=["Archivo", "Páginas"],
        column_config={
            "Incluir": st.column_config.CheckboxColumn("Incluir"),
            "Anexo": st.column_config.SelectboxColumn("Anexo", options=list(opciones.values()), width="large"),
            "Tipo": st.column_config.SelectboxColumn("Tipo", options=["Original", "Traducción al español"]),
            "Orden": st.column_config.NumberColumn("Orden", min_value=1, step=1),
        })

    # ---------- datos de la separadora
    st.markdown("##### 2. Datos de la hoja separadora")
    c1, c2, c3 = st.columns([2, 3, 2])
    producto = c1.text_input("Producto", value=ctx.get("equipo", ""), key="dos_producto")
    solicitud = c2.text_input("Tipo de solicitud", value=f"Solicitud de registro sanitario nuevo · Dispositivo médico · Riesgo {riesgo}".strip(" ·"),
                              key="dos_solicitud")
    importador = c3.text_input("Importador / titular", value="", key="dos_importador")
    o1, o2, o3, o4 = st.columns(4)
    pos = o1.selectbox("Posición del folio", ["Arriba a la derecha", "Abajo a la derecha", "Arriba a la izquierda", "Abajo a la izquierda"], index=1, key="dos_pos",
                       help="Como en los dossier de Tree: el número solo, en un recuadro, abajo a la derecha.")
    tam = o2.selectbox("Tamaño de las separadoras", ["Carta", "A4"], key="dos_tam")
    contar_sep = o3.checkbox("Las separadoras cuentan como folio", value=True, key="dos_contar_sep",
                             help="Así quedan los dossier de Tree: la separadora lleva folio y entra en el rango del anexo («Folios de este anexo: 135 – 136»).")
    sep_en_cortes = o4.checkbox("Incluir separadora en cada PDF de SOMETER", value=True, key="dos_sep_cortes",
                                help="Como en las carpetas SOMETER de Tree: cada PDF empieza con su hoja separadora.")
    mapa_pos = {"Arriba a la derecha": "sup_der", "Abajo a la derecha": "inf_der", "Arriba a la izquierda": "sup_izq", "Abajo a la izquierda": "inf_izq"}

    # ---------- armar
    if st.button("🧱 Armar dossier", key="dos_btn_armar", type="primary", use_container_width=True):
        anexos = {}
        for _, f in ed.iterrows():
            num = inv_opc.get(f["Anexo"], "")
            if not f["Incluir"] or not num:
                continue
            it = next((x for x in checklist if str(x["item"]) == num), None)
            titulo = it["titulo"] if it else TITULO_ANEXO_1
            art = it["articulo"] if it else ""
            a = anexos.setdefault(num, {"numero": num, "titulo": titulo, "articulo": art, "docs": []})
            a["docs"].append({"nombre": f["Archivo"], "bytes": archivos[f["Archivo"]], "orden": int(f["Orden"]),
                              "tipo": "traduccion" if str(f["Tipo"]).startswith("Traducción") else "original",
                              "titulo": str(f["Título en la separadora (opcional)"] or "").strip()})
        for a in anexos.values():
            a["docs"].sort(key=lambda d: d["orden"])
        if not anexos:
            st.warning("No hay documentos marcados con anexo.")
        else:
            upd, cerrar = _barra("Armando…")
            with st.spinner("Foliando y armando el PDF…"):
                res = nd.armar_dossier(
                    list(anexos.values()),
                    {"producto": producto.strip(), "solicitud": solicitud.strip(), "importador": importador.strip()},
                    posicion_folio=mapa_pos[pos], contar_separadoras=contar_sep, tamano_hoja=tam.lower(),
                    incluir_separadora_en_cortes=sep_en_cortes, progreso=lambda a, b, n: upd(a, b, n))
            cerrar()
            res["xlsx_plan"] = nd.plan_a_excel(res["plan"], res["rangos_anexo"], res["total_folios"]) if res["plan"] else b""
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
                for nombre, b in res["cortes"].items():
                    zf.writestr(nombre, b)
                if res["xlsx_plan"]:
                    zf.writestr("Plan_de_folios.xlsx", res["xlsx_plan"])
            res["zip_somter"] = zbuf.getvalue()
            res.pop("cortes", None)  # ya están dentro del zip; no se guardan dos veces en memoria
            res["anexos_usados"] = sorted(anexos.keys(), key=lambda x: nd._num_orden(x))
            ss["dos_resultado"] = res
            if ctx.get("registrar_log"):
                try:
                    ctx["registrar_log"](ctx.get("usuario", ""), f"Dossier foliado — {producto} ({res['total_folios']} folios)", res["total_folios"])
                except Exception:
                    pass

    res = ss.get("dos_resultado")
    if res and res.get("pdf"):
        for av in res["avisos"]:
            st.warning(av)
        k1, k2, k3 = st.columns(3)
        k1.metric("Anexos", len(res["rangos_anexo"]))
        k2.metric("Folios", res["total_folios"])
        k3.metric("Páginas del PDF", res["total_paginas"])
        st.dataframe(pd.DataFrame(res["plan"]).drop(columns=["Título del anexo"], errors="ignore"), hide_index=True, use_container_width=True)
        nombre_base = re.sub(r'[\\/:*?"<>|]+', " ", producto).strip() or "dossier"
        d1, d2, d3 = st.columns(3)
        d1.download_button("📥 Dossier foliado (PDF)", data=res["pdf"], file_name=f"DOSSIER {nombre_base} (foliado).pdf", mime="application/pdf",
                           key="dos_dl_pdf", use_container_width=True)
        d2.download_button("📥 Carpeta SOMETER (.zip)", data=res["zip_somter"], file_name=f"SOMETER {nombre_base}.zip", mime="application/zip",
                           key="dos_dl_zip", use_container_width=True)
        d3.download_button("📥 Plan de folios (Excel)", data=res["xlsx_plan"], file_name=f"Plan de folios {nombre_base}.xlsx", mime=XLSX_MIME,
                           key="dos_dl_plan", use_container_width=True)
        st.caption("El rango de la columna **FOLIO del formulario** es el de la hoja «Folios por anexo» del plan: coincide con las separadoras, "
                   "los marcadores y los PDF de SOMETER.")

        # cobertura del checklist
        usados = set(res.get("anexos_usados", []))
        aplicables = [it for it in checklist if riesgo in it["riesgos"]]
        faltan = [it for it in aplicables if str(it["item"]) not in usados]
        if faltan:
            st.warning("Anexos del checklist de este riesgo que NO quedaron en el dossier: " +
                       "; ".join(f"{it['item']}. {it['titulo']}" for it in faltan))

    with st.expander("📌 Requisitos condicionales (revísalos aunque no apliquen)", expanded=False):
        for num, nombre, cond in RECORDATORIOS_CONDICIONALES:
            st.markdown(f"- **{('Anexo ' + num) if num.isdigit() else ('Tarifa' if num == 'tarifa' else 'Portal')} · {nombre}:** {cond}")

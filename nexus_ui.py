# -*- coding: utf-8 -*-
"""
nexus_ui.py — Pantallas de Streamlit para las funciones nuevas de NexusCore:
  render_tab_codigos(ctx)      -> pestaña «4️⃣ Códigos UDI-DI y GMDN» del módulo Registros Sanitarios
  render_dossier_foliado(ctx)  -> sección «Armar dossier foliado» de Creación de Dossier (DM)

app.py solo pasa un diccionario `ctx` con las funciones que ya tiene (IA, lectura de PDF, EUDAMED…), así
este archivo no depende de app.py y se puede cambiar o actualizar sin tocarlo.
"""
from __future__ import annotations

import datetime
import io
import re
import time
import zipfile

import pandas as pd
import streamlit as st

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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


# =========================================================================================
# PESTAÑA 4 — CÓDIGOS UDI-DI Y GMDN
# =========================================================================================
def render_tab_codigos(ctx: dict):
    import nexus_codigos as nc
    import nexus_semantico as ns
    ss = st.session_state
    ss.setdefault("cod_base", None)     # tabla que alimenta el editor
    ss.setdefault("cod_tabla", None)    # tabla vigente (con lo que editaste)
    ss.setdefault("cod_ver", 0)
    ss.setdefault("cod_rev", None)
    ss.setdefault("cod_msg", "")
    ss.setdefault("cod_libro", None)

    st.markdown(
        "<p style='color:#475569;'>Busca los <b>UDI-DI</b> y los <b>GMDN</b> de las referencias que ya quedaron en el consolidado, "
        "en bases públicas internacionales, y arma la hoja <b>DATOS DE LAS REFERENCIAS</b> del libro de estándar semántico. "
        "<b>Regla de oro:</b> nunca se deduce ni se corrige un código — solo entra lo que una fuente o un documento dice, "
        "y queda anotado de dónde salió.</p>", unsafe_allow_html=True)

    cons = ss.get("rs_consolidado")
    if not cons or cons[0] is None or cons[0].empty:
        st.info("Primero construye el consolidado de referencias en la pestaña **3️⃣ Consolidado de referencias**. "
                "Aquí solo se trabajan referencias respaldadas por resolución o consulta pública.")
        return
    df_cons = cons[0]

    # ---------- 1. cargar / actualizar la tabla desde el consolidado
    if ss["cod_tabla"] is None:
        ss["cod_tabla"] = ns.tabla_codigos_desde_consolidado(df_cons, ss.get("rs_lista"))
        ss["cod_base"] = ss["cod_tabla"]
        ss["cod_ver"] += 1
    c1, c2 = st.columns([3, 2])
    with c1:
        st.caption(f"Consolidado: **{len(df_cons)}** referencia(s) · tabla de trabajo: **{len(ss['cod_tabla'])}** fila(s).")
    with c2:
        if st.button("🔄 Actualizar desde el consolidado (conserva lo ya trabajado)", key="cod_btn_recargar", use_container_width=True):
            ss["cod_tabla"] = ns.tabla_codigos_desde_consolidado(df_cons, ss.get("rs_lista"), previa=ss["cod_tabla"])
            ss["cod_base"] = ss["cod_tabla"]
            ss["cod_ver"] += 1
            st.rerun()

    def _poner_tabla(df, limpiar_rev=False):
        ss["cod_tabla"] = df
        ss["cod_base"] = df
        ss["cod_ver"] += 1
        if limpiar_rev:
            ss["cod_rev"] = None

    # ---------- 2. búsqueda en bases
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
                               help="Lenta: abre Chromium y consulta referencia por referencia (la misma que usas en Extracción Masiva)."
                               if hay_eud else "No disponible en esta sesión.")
    st.caption("Se llena solo lo que coincide con la MISMA referencia y una empresa afín al fabricante del registro (confianza ALTA). "
               "Todo lo demás queda en la lista de candidatos para que tú decidas.")
    sin_fab = int((tabla["Fabricante"].str.strip() == "").sum())
    if sin_fab:
        st.info(f"ℹ️ {sin_fab} fila(s) no tienen **fabricante** (sale de la columna «Razon Social fabricante» de la pestaña 1; también puedes "
                "escribirlo en la tabla de trabajo de abajo). Sin fabricante no se llena nada automáticamente: los resultados quedan como "
                "candidatos para que tú decidas.")

    if st.button("🚀 Buscar códigos", key="cod_btn_buscar", type="primary", use_container_width=True):
        df = ss["cod_tabla"].copy()
        if alcance.startswith("Solo cliente: "):
            cli = alcance.replace("Solo cliente: ", "", 1)
            mask = df["Cliente"] == cli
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
            key_fda = None
            try:
                key_fda = str(st.secrets.get("openfda_api_key", "")).strip() or None
            except Exception:
                key_fda = None
            with st.spinner("Consultando bases… (puede tardar según las fuentes elegidas)"):
                sub_nuevo, df_rev, resumen = ns.buscar_para_tabla(
                    sub, usar_fda=usar_fda, usar_nmpa=usar_nmpa, fuentes_externas=fuentes_ext or None,
                    openfda_api_key=key_fda, progreso=lambda a, b: upd(a, b))
            cerrar()
            df.loc[sub_nuevo.index, sub_nuevo.columns] = sub_nuevo
            # los índices de la tabla de revisión son los de `df`, no los del subconjunto: ya vienen globales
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
    if ss.get("cod_msg"):
        st.success(ss["cod_msg"])
        st.caption("«Sin resultados» NO significa que el código no exista: una base solo conoce lo que se registró en ella "
                   "(p. ej. un producto europeo suele estar en EUDAMED y no en la base de EE. UU.).")

    # ---------- 3. candidatos para revisar
    rev = ss.get("cod_rev")
    if rev is not None and not rev.empty:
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
                for a in avisos:
                    st.warning(a)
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

    # ---------- 4. códigos que ya trae el cliente / el fabricante
    with st.expander("📎 Usar códigos que ya tengo (Excel del cliente o documentos del fabricante)", expanded=False):
        st.caption("Sirve para el libro de «faltantes» que te devuelve el cliente ya completado, o para catálogos/listas UDI del fabricante. "
                   "Lo que entre aquí también se puede **verificar** contra las bases (paso 3).")
        subs = st.file_uploader("Excel/CSV del cliente", type=["xlsx", "xls", "csv"], accept_multiple_files=True, key="cod_up_excel")
        if subs and st.button("📥 Leer códigos de los archivos", key="cod_btn_leer_excel", use_container_width=True):
            total_n, df_t = 0, ss["cod_tabla"].copy()
            for f in subs:
                try:
                    raw = pd.read_csv(f, dtype=object) if f.name.lower().endswith(".csv") else pd.read_excel(f, dtype=object)
                except Exception as e:
                    st.warning(f"No pude abrir «{f.name}»: {e}")
                    continue
                cols = ns.detectar_columnas_codigos(raw)
                if not cols["ref"] or not cols["di"]:
                    st.warning(f"«{f.name}»: no encontré columnas de referencia y de UDI-DI (encabezados: {', '.join(map(str, raw.columns))[:150]}).")
                    continue
                enc, avisos = ns.codigos_desde_tabla(raw, cols["ref"], cols["di"], cols["agencia"], cols["gmdn"], f.name)
                for a in avisos[:15]:
                    st.warning(f"{f.name} · {a}")
                df_t, n = ns.aplicar_codigos_de_documentos(df_t, enc)
                total_n += n
                st.write(f"«{f.name}»: columnas usadas → referencia: **{cols['ref']}**, UDI-DI: **{cols['di']}**; códigos aplicados: **{n}**.")
            _poner_tabla(df_t)
            ss["cod_msg"] = f"✅ Se aplicaron {total_n} código(s) desde los archivos del cliente."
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
                    encontrados, estado = {}, st.empty()
                    for k, f in enumerate(pdfs):
                        estado.info(f"⏳ Leyendo {k + 1}/{len(pdfs)}: {f.name}")
                        try:
                            b = f.read()
                            txt = ctx["extraer_texto_pdf"](b)
                            pdf_b = b if (len(txt) < 200 or not ctx["texto_confiable"](txt)) else None
                            res_doc, adv = ctx["buscar_en_documento"](txt, refs, pdf_bytes=pdf_b)
                            for a in adv:
                                st.warning(f"«{f.name}»: {a}")
                            for r in res_doc:
                                ref, cod = str(r.get("referencia", "")).strip(), str(r.get("codigo_udi_di", "")).strip()
                                if ref and r.get("encontrado") and cod and ref not in encontrados:
                                    encontrados[ref] = {"Codigo_UDI_DI": cod, "Agencia_Emisora": str(r.get("agencia_emisora", "")).strip(),
                                                        "Documento_Fuente": f.name}
                        except Exception as e:
                            st.warning(f"No pude procesar «{f.name}»: {e}")
                        time.sleep(1.0)
                    estado.empty()
                    df_t, n = ns.aplicar_codigos_de_documentos(ss["cod_tabla"], encontrados)
                    _poner_tabla(df_t)
                    ss["cod_msg"] = f"✅ Se tomaron {n} código(s) de los PDF (cada uno con su documento de origen)."
                    st.rerun()

    # ---------- 5. tabla de trabajo
    st.markdown("##### 🧾 2. Tabla de trabajo")
    st.caption("Puedes escribir o corregir **UDI-DI, Agencia, GMDN, Envase, Contenido y Unidad** a mano. "
               "Si una referencia no tiene código válido, déjala vacía: aparecerá en «faltantes».")
    base = ss["cod_base"]
    ed = st.data_editor(
        base, key=f"cod_editor_{ss['cod_ver']}", hide_index=True, use_container_width=True, num_rows="fixed", height=480,
        disabled=["Cliente", "Expediente", "Registro", "Riesgo", "Referencia", "Descripcion", "Origen del código", "Confianza",
                  "Verificación", "Alertas", "Enlace", "Estado GMDN"],
        column_config={"Enlace": st.column_config.LinkColumn("Verificar", display_text="abrir"),
                       "UDI-DI": st.column_config.TextColumn("UDI-DI", help="Se guarda como texto (no pierde ceros)."),
                       "GMDN": st.column_config.TextColumn("GMDN")})
    ed = ed.fillna("").astype(str)
    for i in ed.index:
        if i in base.index and ed.at[i, "UDI-DI"].strip() != str(base.at[i, "UDI-DI"]).strip() and ed.at[i, "UDI-DI"].strip():
            ed.at[i, "Origen del código"], ed.at[i, "Confianza"] = "Ingresado a mano", "MANUAL"
        if i in base.index and ed.at[i, "GMDN"].strip() != str(base.at[i, "GMDN"]).strip():
            ed.at[i, "Estado GMDN"] = "(sin verificar)" if ed.at[i, "GMDN"].strip() else ""
    ss["cod_tabla"] = ed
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

    # ---------- 6. verificación cruzada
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

    # ---------- 7. descargas
    st.markdown("##### 📥 4. Entregables")
    d1, d2, d3 = st.columns(3)
    with d1:
        if st.button("📗 Generar libro de estándar semántico", key="cod_btn_libro", use_container_width=True,
                     help="Usa el libro que generaste en la pestaña 1 (con DATOS EMPRESA) y le llena la hoja DATOS DE LAS REFERENCIAS. "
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
            st.caption(f"{lib[2]} fila(s) en DATOS DE LAS REFERENCIAS" + ("" if lib[3] else " · ⚠ sin la hoja DATOS EMPRESA (genera primero el libro en la pestaña 1)."))
    with d2:
        cli_sel = st.selectbox("Faltantes de…", ["Todos los clientes"] + clientes, key="cod_sel_faltantes", label_visibility="collapsed")
        st.download_button("📥 Libro de faltantes (para el cliente)",
                           data=ns.libro_faltantes(ss["cod_tabla"], None if cli_sel.startswith("Todos") else cli_sel),
                           file_name=f"faltantes_{_ahora()}.xlsx", mime=XLSX_MIME, key="cod_dl_falt", use_container_width=True)
    with d3:
        st.download_button("📥 Reporte con evidencias", data=ns.reporte_evidencias(ss["cod_tabla"], ss.get("cod_rev")),
                           file_name=f"codigos_evidencias_{_ahora()}.xlsx", mime=XLSX_MIME, key="cod_dl_rep", use_container_width=True)

    with st.expander("🔗 Dónde verificar a mano lo que no se puede consultar aquí"):
        for e in nc.enlaces_verificacion():
            st.markdown(f"- **[{e['fuente']}]({e['url']})** — {e['para']}")
        st.caption("Para códigos GMDN, la fuente oficial es GMDN Agency (tiene usuario de solo consulta): ahí se confirma que el código esté activo.")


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
    pos = o1.selectbox("Posición del folio", ["Arriba a la derecha", "Abajo a la derecha", "Arriba a la izquierda", "Abajo a la izquierda"], key="dos_pos",
                       help="La foliación formal se hace en la esquina superior derecha.")
    tam = o2.selectbox("Tamaño de las separadoras", ["Carta", "A4"], key="dos_tam")
    contar_sep = o3.checkbox("Las separadoras cuentan como folio", value=False, key="dos_contar_sep",
                             help="Por defecto solo se foliaron las páginas de los documentos.")
    sep_en_cortes = o4.checkbox("Incluir separadora en cada PDF de SOMETER", value=False, key="dos_sep_cortes")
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
            st.markdown(f"- **{('Anexo ' + num) if num.isdigit() else 'Tarifa'} · {nombre}:** {cond}")

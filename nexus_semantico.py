# -*- coding: utf-8 -*-
"""
nexus_semantico.py — Lógica (sin Streamlit) para el estándar semántico de NexusCore:
  - tabla de referencias + códigos a partir del consolidado,
  - aplicación de resultados del motor de códigos (nexus_codigos) con las reglas de Harry,
  - verificación cruzada de códigos que ya se tienen,
  - llenado de la hoja «DATOS DE LAS REFERENCIAS» de la plantilla,
  - libro de «faltantes» para el cliente y reporte de evidencias.

Reglas de Harry que se respetan aquí:
  * Solo referencias respaldadas por resolución o consulta pública (vienen del consolidado).
  * NUNCA se deduce ni corrige un UDI-DI. Un código solo entra si (a) una fuente pública lo devolvió para
    esa misma referencia y empresa afín (confianza ALTA), (b) viene de un documento del fabricante, o
    (c) Harry lo escribió/aceptó a mano. Todo queda con su fuente.
  * Si una referencia no tiene código válido es porque aún no existe: aparece en «faltantes».
  * Dentro de un mismo registro no se repite un UDI-DI (se avisa); en varios registros sí puede repetirse.
"""
from __future__ import annotations

import io
import re
from typing import Dict, List, Optional

import pandas as pd

import nexus_codigos as nc

# Columnas de la tabla editable (las tres primeras identifican; las de código son las que se llenan)
COLS_CODIGOS = [
    "Cliente", "Expediente", "Registro", "Riesgo", "Fabricante", "Referencia", "Descripcion",
    "ENVASE", "CONTENIDO", "UNIDAD DE MEDIDA",
    "UDI-DI", "Agencia", "GMDN", "Estado GMDN",
    "Origen del código", "Confianza", "Verificación", "Alertas", "Enlace", "Observación",
]

_RE_REG = re.compile(r"(\d{4})\s*([A-Z]{2,4})\s*[-–]?\s*(\d{3,8})", re.IGNORECASE)


def clave_registro(texto) -> str:
    """'INVIMA 2018DM-0018225' -> '2018DM-0018225' (misma lógica que usa el módulo de registros)."""
    t = str(texto or "").upper().replace("INVIMA", " ")
    m = _RE_REG.search(t)
    return f"{m.group(1)}{m.group(2).upper()}-{m.group(3).zfill(7)}" if m else ""


def _exp(v) -> str:
    t = str(v or "").strip()
    if re.fullmatch(r"\d+\.0", t):
        t = t[:-2]
    return t if re.fullmatch(r"\d{5,9}", t) else ""


def _s(v) -> str:
    t = "" if v is None else str(v).strip()
    return "" if t.lower() in ("nan", "none") else t


# ----------------------------------------------------------------------------------------
# 1) Tabla base desde el consolidado
# ----------------------------------------------------------------------------------------
def _fabricantes_por_registro(df_lista: Optional[pd.DataFrame]) -> Dict[str, dict]:
    """{clave|EXPxxxx: {"fabricantes": [...], "riesgo": str}} leyendo la tabla del módulo 1."""
    salida: Dict[str, dict] = {}
    if df_lista is None or df_lista.empty:
        return salida
    for _, f in df_lista.iterrows():
        clave = clave_registro(f.get("Registro_Sanitario", ""))
        exp = _exp(f.get("Expediente", ""))
        llaves = [k for k in (clave, ("EXP" + exp) if exp else "") if k]
        if not llaves:
            continue
        # En la tabla del módulo 1 cada fila es un registro × un fabricante («Razon Social fabricante»);
        # la columna «Rol» es la modalidad del registro (no el rol de esa empresa), así que no se usa para filtrar.
        nombre = _s(f.get("Razon Social fabricante", ""))
        for k in llaves:
            e = salida.setdefault(k, {"fabricantes": [], "riesgo": ""})
            if nombre and nombre not in e["fabricantes"]:
                e["fabricantes"].append(nombre)
            if _s(f.get("Riesgo", "")) and not e["riesgo"]:
                e["riesgo"] = _s(f.get("Riesgo", ""))
    return salida


def tabla_codigos_desde_consolidado(df_cons: pd.DataFrame, df_lista: Optional[pd.DataFrame] = None,
                                    previa: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Una fila por (registro, referencia) del consolidado. Si hay una tabla `previa`, conserva lo ya trabajado
    (códigos, envase, observaciones…) para las mismas (registro, referencia); las referencias nuevas se agregan."""
    if df_cons is None or df_cons.empty:
        return pd.DataFrame(columns=COLS_CODIGOS)
    info = _fabricantes_por_registro(df_lista)
    filas = []
    for _, f in df_cons.iterrows():
        reg = _s(f.get("Registro_Sanitario"))
        clave = clave_registro(reg)
        exp = _exp(f.get("Expediente"))
        meta = info.get(clave) or info.get("EXP" + exp) or {}
        filas.append({
            "Cliente": _s(f.get("Cliente")), "Expediente": exp, "Registro": reg,
            "Riesgo": meta.get("riesgo", ""), "Fabricante": " | ".join(meta.get("fabricantes", [])),
            "Referencia": _s(f.get("Referencia")), "Descripcion": _s(f.get("Descripcion")),
        })
    base = pd.DataFrame(filas).reindex(columns=COLS_CODIGOS).fillna("")
    base = base[base["Referencia"] != ""].drop_duplicates(subset=["Registro", "Referencia"]).reset_index(drop=True)
    if previa is not None and not previa.empty:
        p = previa.reindex(columns=COLS_CODIGOS).fillna("")
        idx = {(r["Registro"], nc.clave_ref(r["Referencia"])): i for i, r in p.iterrows()}
        for i, r in base.iterrows():
            j = idx.get((r["Registro"], nc.clave_ref(r["Referencia"])))
            if j is not None:
                for c in COLS_CODIGOS:
                    if c in ("Cliente", "Expediente", "Registro", "Referencia"):
                        continue
                    if _s(p.at[j, c]):
                        base.at[i, c] = p.at[j, c]
    return base.astype(str)


# ----------------------------------------------------------------------------------------
# 2) Búsqueda en bases + reglas de aplicación
# ----------------------------------------------------------------------------------------
def buscar_para_tabla(df: pd.DataFrame, usar_fda=True, usar_nmpa=False, fuentes_externas=None,
                      openfda_api_key=None, solo_sin_codigo=True, progreso=None, empresa_china=None):
    """Busca por registro (cada uno con su(s) fabricante(s)). Devuelve (df_actualizado, df_revision, resumen).
    - Se AUTO-LLENA solo cuando el motor dice 'encontrado' y la confianza es ALTA (misma referencia y empresa afín).
    - Todo lo demás va a `df_revision` (candidatos para que Harry decida) — nunca se llena solo."""
    df = df.reindex(columns=COLS_CODIGOS).fillna("").astype(str).copy()
    revision: List[dict] = []
    resumen = {"auto": 0, "revisar": 0, "sin_resultados": 0, "error": 0, "ya_tenian": 0, "consultadas": 0}
    grupos = df.groupby(["Registro", "Fabricante"], sort=False)
    total = len(df)
    hechas = 0
    for (registro, fabricantes), sub in grupos:
        pend = sub if not solo_sin_codigo else sub[sub["UDI-DI"].str.strip() == ""]
        resumen["ya_tenian"] += len(sub) - len(pend)
        if pend.empty:
            hechas += len(sub)
            continue
        nombres = [x.strip() for x in fabricantes.split("|") if x.strip()] or None
        refs = pend["Referencia"].tolist()
        res = nc.buscar_codigos(refs, fabricante=nombres, usar_fda=usar_fda, usar_nmpa=usar_nmpa,
                                empresa_china=empresa_china, fuentes_externas=fuentes_externas,
                                openfda_api_key=openfda_api_key)
        resumen["consultadas"] += len(set(refs))
        for i, fila in pend.iterrows():
            r = res.get(fila["Referencia"].strip())
            if not r:
                continue
            m = r["mejor"]
            if r["estado"] == "encontrado" and m and m["confianza"] == "ALTA":
                _poner_codigo(df, i, m, origen=f"{m['fuente']} (automático, confianza ALTA)")
                resumen["auto"] += 1
            elif r["estado"] in ("encontrado", "revisar"):
                resumen["revisar"] += 1
                for c in r["candidatos"][:8]:
                    revision.append(_fila_revision(df.loc[i], i, c))
            elif r["estado"] == "error":
                resumen["error"] += 1
                df.at[i, "Observación"] = _unir(df.at[i, "Observación"], "Error de consulta: " + "; ".join(r["errores"])[:160])
            else:
                resumen["sin_resultados"] += 1
        hechas += len(sub)
        if progreso:
            progreso(min(hechas, total), total)
    cols_rev = ["Usar", "fila", "Cliente", "Registro", "Referencia", "Fuente", "UDI-DI", "Tipo DI", "Agencia", "GMDN",
                "Estado GMDN", "Referencia en la fuente", "Empresa en la fuente", "Coincidencia", "Confianza",
                "Estado comercial", "Alertas", "Nota", "Enlace"]
    df_rev = pd.DataFrame(revision, columns=cols_rev) if revision else pd.DataFrame(columns=cols_rev)
    return df, df_rev, resumen


def _unir(a, b):
    a, b = _s(a), _s(b)
    return b if not a else (a if not b or b in a else f"{a} | {b}")


def _poner_codigo(df, i, c: dict, origen: str):
    df.at[i, "UDI-DI"] = c["udi_di"]
    df.at[i, "Agencia"] = c.get("agencia") or nc.agencia_probable(c["udi_di"])
    if c.get("gmdn_codigo"):
        df.at[i, "GMDN"] = c["gmdn_codigo"]
        df.at[i, "Estado GMDN"] = c.get("gmdn_estado", "")
    df.at[i, "Origen del código"] = origen
    df.at[i, "Confianza"] = c.get("confianza", "")
    df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], c.get("alertas", ""))
    df.at[i, "Enlace"] = c.get("url", "")
    if c.get("cantidad_envase") and c.get("tipo_di") == "Package":
        df.at[i, "Observación"] = _unir(df.at[i, "Observación"], f"DI de caja ({c['cantidad_envase']} u.)")


def _fila_revision(fila, i, c: dict) -> dict:
    return {
        "Usar": False, "fila": int(i), "Cliente": fila["Cliente"], "Registro": fila["Registro"], "Referencia": fila["Referencia"],
        "Fuente": c["fuente"], "UDI-DI": c["udi_di"], "Tipo DI": c["tipo_di"], "Agencia": c["agencia"],
        "GMDN": c["gmdn_codigo"], "Estado GMDN": c["gmdn_estado"], "Referencia en la fuente": c["referencia_fuente"],
        "Empresa en la fuente": c["fabricante_fuente"], "Coincidencia": c["coincidencia_ref"], "Confianza": c["confianza"],
        "Estado comercial": c["estado_comercial"], "Alertas": c["alertas"], "Nota": c["nota"], "Enlace": c["url"],
    }


def aplicar_candidatos_marcados(df: pd.DataFrame, df_rev: pd.DataFrame, sobrescribir=False):
    """Aplica a la tabla los candidatos que Harry marcó con «Usar». Un solo candidato por fila de la tabla
    (si marca varios para la misma referencia se usa el primero y se avisa). Devuelve (df, n_aplicados, avisos)."""
    df = df.copy()
    avisos, n, vistos = [], 0, set()
    if df_rev is None or df_rev.empty:
        return df, 0, avisos
    for _, r in df_rev[df_rev["Usar"] == True].iterrows():  # noqa: E712
        i = int(r["fila"])
        if i in vistos:
            avisos.append(f"{r['Referencia']}: marcaste más de un candidato; se usó solo el primero.")
            continue
        if _s(df.at[i, "UDI-DI"]) and not sobrescribir:
            avisos.append(f"{r['Referencia']}: ya tenía un UDI-DI y no se cambió.")
            continue
        vistos.add(i)
        cand = {"udi_di": r["UDI-DI"], "agencia": r["Agencia"], "gmdn_codigo": r["GMDN"], "gmdn_estado": r["Estado GMDN"],
                "confianza": r["Confianza"], "alertas": r["Alertas"], "url": r["Enlace"], "tipo_di": r["Tipo DI"],
                "cantidad_envase": ""}
        _poner_codigo(df, i, cand, origen=f"{r['Fuente']} (elegido por ti)")
        n += 1
    return df, n, avisos


# ----------------------------------------------------------------------------------------
# 3) Verificación cruzada de códigos que ya se tienen
# ----------------------------------------------------------------------------------------
def verificar_codigos_tabla(df: pd.DataFrame, progreso=None, usar_nmpa="auto"):
    """Para cada fila con UDI-DI, lo contrasta con GUDID/NMPA. Escribe en «Verificación» y suma alertas.
    Además avisa si dentro de un mismo registro se repite un UDI-DI (en registros distintos sí puede repetirse)."""
    df = df.copy()
    n = 0
    con_codigo = [i for i in df.index if _s(df.at[i, "UDI-DI"])]
    for k, i in enumerate(con_codigo, 1):
        di = _s(df.at[i, "UDI-DI"])
        fab = [x.strip() for x in df.at[i, "Fabricante"].split("|") if x.strip()] or None
        v = nc.verificar_di(di, df.at[i, "Referencia"], fab, consultar_nmpa_tambien=usar_nmpa)
        df.at[i, "Verificación"] = {
            "CONFIRMADO": "✅ Confirmado", "REFERENCIA_DISTINTA": "⛔ Pertenece a OTRA referencia",
            "EMPRESA_DISTINTA": "⚠️ Empresa distinta", "NO_ENCONTRADO": "➖ No está en GUDID/NMPA (no concluyente)",
            "ERROR": "🔌 Error de consulta (repetir)",
        }.get(v["veredicto"], v["veredicto"]) + f" — {v['detalle']}"[:170]
        if v["alertas"]:
            df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], " ".join(v["alertas"]))
        x = v.get("datos") or {}
        if v["veredicto"] in ("CONFIRMADO", "EMPRESA_DISTINTA") and x:
            if not _s(df.at[i, "GMDN"]) and x.get("gmdn_codigo"):
                df.at[i, "GMDN"], df.at[i, "Estado GMDN"] = x["gmdn_codigo"], x.get("gmdn_estado", "")
            if not _s(df.at[i, "Agencia"]) and x.get("agencia"):
                df.at[i, "Agencia"] = x["agencia"]
            if not _s(df.at[i, "Enlace"]) and x.get("url"):
                df.at[i, "Enlace"] = x["url"]
        n += 1
        if progreso:
            progreso(k, len(con_codigo))
    df = marcar_duplicados_en_registro(df)
    return df, n


def marcar_duplicados_en_registro(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    con = df[df["UDI-DI"].str.strip() != ""]
    for (reg, di), g in con.groupby(["Registro", "UDI-DI"]):
        if len(g) > 1:
            refs = ", ".join(g["Referencia"].tolist())
            for i in g.index:
                df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], f"UDI-DI repetido dentro del mismo registro ({refs}): no debe repetirse.")
    return df


def aplicar_codigos_de_documentos(df: pd.DataFrame, encontrados: Dict[str, dict], sobrescribir=False):
    """`encontrados` = {referencia: {"Codigo_UDI_DI","Agencia_Emisora","Contexto","Documento_Fuente"}} (lo que devuelve
    la búsqueda en documentos de la app). Solo entra lo que el documento DICE; nada se completa ni se corrige."""
    df = df.copy()
    n = 0
    por_clave = {nc.clave_ref(k): v for k, v in encontrados.items()}
    for i in df.index:
        if _s(df.at[i, "UDI-DI"]) and not sobrescribir:
            continue
        e = por_clave.get(nc.clave_ref(df.at[i, "Referencia"]))
        if e and _s(e.get("Codigo_UDI_DI")):
            df.at[i, "UDI-DI"] = _s(e["Codigo_UDI_DI"])
            df.at[i, "Agencia"] = _s(e.get("Agencia_Emisora")) or nc.agencia_probable(e["Codigo_UDI_DI"])
            if _s(e.get("GMDN")) and not _s(df.at[i, "GMDN"]):
                df.at[i, "GMDN"] = _s(e["GMDN"])
            fuente = _s(e.get("Documento_Fuente"))
            df.at[i, "Origen del código"] = fuente if fuente.lower().startswith("archivo del cliente") else f"Documento del fabricante: {fuente}"
            df.at[i, "Confianza"] = "DOCUMENTO"
            if _s(e.get("Alerta")):
                df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], e["Alerta"])
            n += 1
    return df, n


# ----------------------------------------------------------------------------------------
# Códigos que devuelve el cliente/fabricante en un Excel (p. ej. el libro de «faltantes» ya completado)
# ----------------------------------------------------------------------------------------
_PAT_REF = re.compile(r"(referencia|\bref\b|catalog|cat[aá]logo|part ?n|modelo|model|sku|c[oó]digo (de )?(producto|art[ií]culo)|item)", re.I)
_PAT_DI = re.compile(r"(udi|gtin|\bdi\b|\bean\b|c[oó]digo de barras|barcode)", re.I)
_PAT_AG = re.compile(r"(agencia|issuing|emisor)", re.I)
_PAT_GM = re.compile(r"gmdn", re.I)


def detectar_columnas_codigos(df_excel: pd.DataFrame) -> Dict[str, Optional[str]]:
    cols = [str(c) for c in df_excel.columns]

    def primera(pat, excluir=()):
        return next((c for c in cols if pat.search(c) and c not in excluir), None)

    di = primera(_PAT_DI)
    ref = primera(_PAT_REF, excluir=(di,) if di else ())
    return {"ref": ref, "di": di, "agencia": primera(_PAT_AG), "gmdn": primera(_PAT_GM)}


def codigos_desde_tabla(df_excel: pd.DataFrame, col_ref: str, col_di: str, col_agencia: Optional[str] = None,
                        col_gmdn: Optional[str] = None, nombre_archivo: str = "") -> tuple:
    """Devuelve ({referencia: {...}}, [avisos]). Solo toma lo que el archivo DICE. Si un código llegó como número
    (Excel pudo quitarle ceros a la izquierda o pasarlo a notación científica) NO se corrige: se deja tal cual y se avisa."""
    salida, avisos = {}, []
    for _, f in df_excel.iterrows():
        ref = _s(f.get(col_ref))
        crudo = f.get(col_di)
        if not ref or crudo is None or _s(crudo) == "":
            continue
        alerta = ""
        if isinstance(crudo, float):
            txt = f"{int(crudo)}" if crudo == int(crudo) else _s(crudo)
            alerta = "El archivo trae el código como NÚMERO: Excel pudo quitarle ceros a la izquierda; confirmar con el cliente (no se corrigió)."
        elif isinstance(crudo, int):
            txt, alerta = str(crudo), "El archivo trae el código como NÚMERO: Excel pudo quitarle ceros a la izquierda; confirmar con el cliente (no se corrigió)."
        else:
            txt = _s(crudo)
            if re.search(r"\d[eE]\+\d", txt):
                avisos.append(f"{ref}: el código viene en notación científica (Excel truncó dígitos): NO se usó; pídelo de nuevo al cliente.")
                continue
        txt = re.sub(r"\s+", "", txt)
        salida[ref] = {"Codigo_UDI_DI": txt, "Agencia_Emisora": _s(f.get(col_agencia)) if col_agencia else "",
                       "GMDN": re.sub(r"\D", "", _s(f.get(col_gmdn))) if col_gmdn else "",
                       "Documento_Fuente": f"Archivo del cliente: {nombre_archivo}" if nombre_archivo else "Archivo del cliente",
                       "Alerta": alerta}
        if alerta:
            avisos.append(f"{ref}: {alerta}")
    return salida, avisos


# ----------------------------------------------------------------------------------------
# 4) Resumen de cobertura
# ----------------------------------------------------------------------------------------
def resumen_cobertura(df: pd.DataFrame) -> pd.DataFrame:
    """Por registro: referencias, con UDI-DI, con GMDN, sin código."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["Cliente", "Registro", "Referencias", "Con UDI-DI", "Con GMDN", "Sin UDI-DI", "% con UDI-DI"])
    filas = []
    for (cli, reg), g in df.groupby(["Cliente", "Registro"], sort=False):
        con = int((g["UDI-DI"].str.strip() != "").sum())
        filas.append({"Cliente": cli, "Registro": reg, "Referencias": len(g), "Con UDI-DI": con,
                      "Con GMDN": int((g["GMDN"].str.strip() != "").sum()), "Sin UDI-DI": len(g) - con,
                      "% con UDI-DI": round(100 * con / len(g)) if len(g) else 0})
    return pd.DataFrame(filas)


# ----------------------------------------------------------------------------------------
# 5) Hoja «DATOS DE LAS REFERENCIAS» de la plantilla oficial
# ----------------------------------------------------------------------------------------
_COLS_HOJA = ["EXPEDIENTE", "REGISTRO SANITARIO", "RIESGO", "REFERENCIAS", "DESCRIPCION DE LA REFERENCIA", "ENVASE",
              "CONTENIDO", "UNIDAD DE MEDIDA", "CODIGO UDI-DI", "AGENCIA EMISORA DE CODIGO", "CODIGO GMDN",
              "CONDICION ESPECIAL DE ALMACENAMIENTO", "CONDICION ESPECIAL DE EMPAQUE",
              "DESCRIPCION UNIDAD MINIMA DE CONSUMO", "CATALOGO UNIDAD MINIMA", "OTRA ¿Cuál?"]


def _riesgo_est(r):
    t = _s(r).upper()
    return {"IIA": "IIa", "IIB": "IIb"}.get(t, t)


def llenar_hoja_referencias(bytes_libro: bytes, df: pd.DataFrame, solo_con_codigo=False):
    """Escribe las referencias en la hoja «DATOS DE LAS REFERENCIAS» (desde la fila 2) conservando el resto del libro.
    UDI-DI y GMDN se escriben como TEXTO (para que Excel no los convierta en notación científica).
    Devuelve (bytes, n_filas)."""
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment
    wb = load_workbook(io.BytesIO(bytes_libro))
    nombre = next((n for n in wb.sheetnames if n.strip().upper() == "DATOS DE LAS REFERENCIAS"), None)
    if nombre is None:
        raise RuntimeError("El libro no tiene una hoja llamada 'DATOS DE LAS REFERENCIAS'.")
    ws = wb[nombre]
    cols = {}
    for c in ws[1]:
        if c.value:
            cols[str(c.value).strip().upper()] = c.column
    faltan = [h for h in _COLS_HOJA if h.upper() not in cols]
    if faltan:
        raise RuntimeError("La hoja no tiene las columnas esperadas: " + ", ".join(faltan))
    # limpia filas de datos previas (solo valores) para no duplicar si se vuelve a generar
    for fila in ws.iter_rows(min_row=2, max_row=max(ws.max_row, 2)):
        for c in fila:
            c.value = None
    datos = df if not solo_con_codigo else df[df["UDI-DI"].str.strip() != ""]
    r = 2
    for _, f in datos.iterrows():
        vals = {
            "EXPEDIENTE": _s(f["Expediente"]), "REGISTRO SANITARIO": _s(f["Registro"]), "RIESGO": _riesgo_est(f["Riesgo"]),
            "REFERENCIAS": _s(f["Referencia"]), "DESCRIPCION DE LA REFERENCIA": _s(f["Descripcion"]),
            "ENVASE": _s(f["ENVASE"]), "CONTENIDO": _s(f["CONTENIDO"]), "UNIDAD DE MEDIDA": _s(f["UNIDAD DE MEDIDA"]),
            "CODIGO UDI-DI": _s(f["UDI-DI"]), "AGENCIA EMISORA DE CODIGO": _s(f["Agencia"]), "CODIGO GMDN": _s(f["GMDN"]),
        }
        for h, v in vals.items():
            c = ws.cell(row=r, column=cols[h.upper()])
            # expediente y contenido son cantidades/identificadores numéricos: como número (igual que en DATOS EMPRESA);
            # códigos y referencias SIEMPRE como texto para que Excel no les quite ceros ni los pase a notación científica
            if h in ("EXPEDIENTE", "CONTENIDO") and re.fullmatch(r"[1-9]\d*", v or ""):
                c.value = int(v)
            else:
                c.value = v if v != "" else None
                if h in ("CODIGO UDI-DI", "CODIGO GMDN", "REFERENCIAS", "EXPEDIENTE", "CONTENIDO"):
                    c.number_format = "@"
            if h == "DESCRIPCION DE LA REFERENCIA":
                c.alignment = Alignment(wrap_text=True, vertical="top")
        r += 1
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), r - 2


# ----------------------------------------------------------------------------------------
# 6) Libro de «faltantes» para el cliente y reporte de evidencias
# ----------------------------------------------------------------------------------------
def libro_faltantes(df: pd.DataFrame, por_cliente: Optional[str] = None) -> bytes:
    """Excel para enviar al cliente/fabricante: referencias SIN UDI-DI, con columnas en blanco para que las complete.
    Hoja 1 «FALTANTES» (con descripción), hoja 2 «SOLO REFERENCIAS» (una columna, lista para pegar en otra búsqueda)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
    d = df[df["UDI-DI"].str.strip() == ""].copy()
    if por_cliente:
        d = d[d["Cliente"] == por_cliente]
    wb = Workbook()
    ws = wb.active
    ws.title = "FALTANTES"
    enc = ["Registro sanitario", "Referencia", "Descripción", "UDI-DI (completar)", "Agencia emisora (GS1 / HIBCC / ICCBBA)",
           "GMDN (completar)", "Envase", "Contenido", "Unidad de medida", "Observaciones del cliente"]
    ws.append(enc)
    borde = Border(*(Side(style="thin", color="BBBBBB"),) * 4)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        c.border = borde
    for _, f in d.iterrows():
        ws.append([_s(f["Registro"]), _s(f["Referencia"]), _s(f["Descripcion"]), "", "", "", _s(f["ENVASE"]),
                   _s(f["CONTENIDO"]), _s(f["UNIDAD DE MEDIDA"]), ""])
    for col, w in zip("ABCDEFGHIJ", (24, 22, 48, 22, 22, 16, 12, 12, 16, 34)):
        ws.column_dimensions[col].width = w
    for fila in ws.iter_rows(min_row=2):
        for c in fila:
            c.border = borde
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if c.column in (2, 4, 6):
                c.number_format = "@"
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 34
    ws2 = wb.create_sheet("SOLO REFERENCIAS")
    for ref in dict.fromkeys(d["Referencia"].tolist()):
        ws2.append([ref])
    ws2.column_dimensions["A"].width = 28
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def reporte_evidencias(df: pd.DataFrame, df_rev: Optional[pd.DataFrame] = None) -> bytes:
    """Excel de trabajo con todo: tabla final, candidatos revisados, cobertura por registro y las fuentes usadas."""
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        df.to_excel(xw, sheet_name="Códigos", index=False)
        resumen_cobertura(df).to_excel(xw, sheet_name="Cobertura por registro", index=False)
        if df_rev is not None and not df_rev.empty:
            df_rev.drop(columns=["Usar"], errors="ignore").to_excel(xw, sheet_name="Candidatos a revisar", index=False)
        pd.DataFrame(nc.enlaces_verificacion()).to_excel(xw, sheet_name="Fuentes y enlaces", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ancho = max(len(str(c.value)) if c.value is not None else 0 for c in col[:60])
                ws.column_dimensions[col[0].column_letter].width = min(max(ancho + 2, 10), 55)
            for c in ws["A"]:
                pass
        # códigos como texto
        ws = xw.book["Códigos"]
        cabeza = [c.value for c in ws[1]]
        for nombre in ("UDI-DI", "GMDN", "Referencia", "Expediente"):
            if nombre in cabeza:
                col = cabeza.index(nombre) + 1
                for fila in range(2, ws.max_row + 1):
                    ws.cell(row=fila, column=col).number_format = "@"
    return out.getvalue()

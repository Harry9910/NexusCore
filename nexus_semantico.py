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

VERSION = "2.0"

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
    "UDI-DI alterno 1", "Agencia alterno 1", "UDI-DI alterno 2", "Agencia alterno 2", "UDI-DI alterno 3", "Agencia alterno 3",
    "Cond. almacenamiento", "Cond. empaque", "Descripción unidad mínima", "Catálogo unidad mínima", "Otra ¿cuál?",
    "Origen del código", "Confianza", "Verificación", "Alertas", "Enlace", "Observación",
]

# Campo canónico de la plantilla de INVIMA (v4.x) -> columna de la tabla de trabajo
MAPA_TABLA = {
    "ref": "Referencia", "desc": "Descripcion", "empaque": "ENVASE", "contenido": "CONTENIDO", "unidad": "UNIDAD DE MEDIDA",
    "di": "UDI-DI", "ag": "Agencia", "di1": "UDI-DI alterno 1", "ag1": "Agencia alterno 1", "di2": "UDI-DI alterno 2",
    "ag2": "Agencia alterno 2", "di3": "UDI-DI alterno 3", "ag3": "Agencia alterno 3", "gmdn": "GMDN",
    "alm": "Cond. almacenamiento", "cond_emp": "Cond. empaque", "desc_min": "Descripción unidad mínima",
    "catalogo": "Catálogo unidad mínima", "otra": "Otra ¿cuál?",
}

_RE_REG = re.compile(r"(\d{4})\s*([A-Z]{2,4})\s*[-–]?\s*(\d{3,8})", re.IGNORECASE)


def clave_registro(texto) -> str:
    """'INVIMA 2018DM-0018225' -> '2018DM-0018225' (misma lógica que usa el módulo de registros)."""
    t = str(texto or "").upper().replace("INVIMA", " ")
    m = _RE_REG.search(t)
    return f"{m.group(1)}{m.group(2).upper()}-{m.group(3).zfill(7)}" if m else ""


def clave_grupo_registro(reg) -> str:
    """Identidad de un registro para AGRUPAR filas y archivos: «INVIMA 2024DM-0012345» y «2024DM-0012345» son el mismo registro.
    Si el texto no tiene la forma de un registro sanitario, se compara tal cual (sin mayúsculas ni espacios sobrantes)."""
    return clave_registro(reg) or str(reg or "").strip().upper()


def _clave_exacta(ref) -> str:
    """Identidad EXACTA de una referencia para cruzar tablas (sin espacios sobrantes ni diferencia de mayúsculas).
    nc.clave_ref es BORROSA (quita guiones y espacios) y junta productos distintos —p. ej. «7080-35-03R» y «708-035-03R»—:
    usarla como identidad pasaba el UDI-DI de un producto a la fila del otro."""
    return re.sub(r"\s+", " ", str(ref or "")).strip().casefold()


def _clave_reg(reg) -> str:
    """Un registro escrito «INVIMA 2024DM-0012345» o «2024DM-0012345» es el mismo registro."""
    return clave_registro(reg) or str(reg or "").strip().upper()


def _exp(v) -> str:
    t = str(v or "").strip()
    if re.fullmatch(r"\d+\.0", t):
        t = t[:-2]
    return t if re.fullmatch(r"\d{5,9}", t) else ""


def _s(v) -> str:
    t = "" if v is None else str(v).strip()
    return "" if t.lower() in ("nan", "none") else t


def es_codigo_udi(valor) -> bool:
    """¿La celda UDI-DI trae un CÓDIGO (y no una nota)? En 18.800 filas reales de libros anteriores, 3.920 de 14.025 celdas «con código»
    (28 %) eran notas: 'without GTIN code', '#N/A', 'SIN CONFIRMAR', 'NO TIENE CODIGO ASIGNADO', 'NO REPORTAR'…
    Usa la misma clasificación del motor (nc.clasificar_di). NO valida ni corrige: solo separa códigos de notas."""
    return nc.clasificar_di(valor)[0] == "codigo"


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
        idx: Dict[tuple, list] = {}
        for i, r in p.iterrows():
            idx.setdefault((_clave_reg(r["Registro"]), _clave_exacta(r["Referencia"])), []).append(i)
        vistos, extra = set(), []
        for i, r in base.iterrows():
            k = (_clave_reg(r["Registro"]), _clave_exacta(r["Referencia"]))
            js = idx.get(k)
            if not js:
                continue
            vistos.add(k)
            for c in COLS_CODIGOS:
                if c in ("Cliente", "Expediente", "Registro", "Referencia"):
                    continue
                if _s(p.at[js[0], c]):
                    base.at[i, c] = p.at[js[0], c]
            extra += [p.loc[j].to_dict() for j in js[1:]]          # otras presentaciones (más UDI-DI) de la misma referencia
        for k, js in idx.items():                                    # filas trabajadas que no vienen del consolidado (Excel, archivos INVIMA)
            if k not in vistos:
                extra += [p.loc[j].to_dict() for j in js]
        if extra:
            base = pd.concat([base, pd.DataFrame(extra).reindex(columns=COLS_CODIGOS)], ignore_index=True)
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
        pend = sub if not solo_sin_codigo else sub[~sub["UDI-DI"].map(es_codigo_udi)]   # PARCHE 5: una nota no es un código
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


def _agencia_de_lista(valor) -> str:
    """La agencia que propone una base o el formato del código, escrita como la lista de INVIMA. «Desconocida» (formato no reconocido) o una
    agencia que la lista no tiene se deja VACÍA: es mejor que la persona la complete a escribir algo que la plantilla rechaza."""
    import nexus_invima as ni
    v = _s(valor)
    return {_norm_agencia(x): x for x in ni.AGENCIAS}.get(_norm_agencia(v), "") if v else ""


def _poner_codigo(df, i, c: dict, origen: str):
    df.at[i, "UDI-DI"] = c["udi_di"]
    df.at[i, "Agencia"] = _agencia_de_lista(c.get("agencia")) or _agencia_de_lista(nc.agencia_probable(c["udi_di"]))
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
    con_codigo = [i for i in df.index if es_codigo_udi(df.at[i, "UDI-DI"])]   # PARCHE 5: no consultar notas como si fueran DI
    for k, i in enumerate(con_codigo, 1):
        di = _s(df.at[i, "UDI-DI"])
        fab = [x.strip() for x in df.at[i, "Fabricante"].split("|") if x.strip()] or None
        v = nc.verificar_di(di, df.at[i, "Referencia"], fab, consultar_nmpa_tambien=usar_nmpa)
        df.at[i, "Verificación"] = {
            "CONFIRMADO": "✅ Confirmado", "REFERENCIA_DISTINTA": "⛔ Pertenece a OTRA referencia",
            "EMPRESA_DISTINTA": "⚠️ Empresa distinta", "NO_ENCONTRADO": "➖ No está en GUDID/NMPA (no concluyente)",
            "ERROR": "🔌 Error de consulta (repetir)",
            "REFERENCIA_PARCIAL": "🟡 Existe; la referencia solo coincide en parte (revisar)",
            "SIN_REFERENCIA_EN_FUENTE": "➖ Existe en GUDID sin referencia (no comparable)",
        }.get(v["veredicto"], v["veredicto"]) + f" — {v['detalle']}"[:170]
        if v["alertas"]:
            df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], " ".join(v["alertas"]))
        x = v.get("datos") or {}
        if v["veredicto"] in ("CONFIRMADO", "EMPRESA_DISTINTA") and x:
            if not _s(df.at[i, "GMDN"]) and x.get("gmdn_codigo"):
                df.at[i, "GMDN"], df.at[i, "Estado GMDN"] = x["gmdn_codigo"], x.get("gmdn_estado", "")
            elif x.get("gmdn_codigo") and re.sub(r"\D", "", _s(df.at[i, "GMDN"])) not in ("", re.sub(r"\D", "", str(x["gmdn_codigo"]))):
                df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], f"GMDN de la tabla ({_s(df.at[i, 'GMDN'])}) distinto del que GUDID tiene para este DI "
                                                                 f"({x['gmdn_codigo']}, {str(x.get('gmdn_termino', ''))[:40]}). No se cambió.")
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
    con = df[df["UDI-DI"].map(es_codigo_udi)]   # PARCHE 5: las notas ('#N/A', 'SIN CONFIRMAR'...) no cuentan como DI repetido
    for (reg, di), g in con.groupby(["Registro", "UDI-DI"]):
        # PARCHE 5: la MISMA referencia repetida en varias filas (presentaciones) no es el error; sí lo es un DI compartido por referencias DISTINTAS
        if len({nc.clave_ref(r) for r in g["Referencia"]}) > 1:
            refs = ", ".join(g["Referencia"].tolist())
            for i in g.index:
                df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], f"UDI-DI repetido dentro del mismo registro ({refs}): no debe repetirse.")
    return df


def aplicar_codigos_de_documentos(df: pd.DataFrame, encontrados: Dict[str, dict], sobrescribir=False):
    """`encontrados` = {referencia: {"Codigo_UDI_DI","Agencia_Emisora","Contexto","Documento_Fuente"}} (lo que devuelve
    la búsqueda en documentos de la app). Solo entra lo que el documento DICE; nada se completa ni se corrige."""
    df = df.copy()
    n = 0
    por_exacta = {_clave_exacta(k): v for k, v in encontrados.items()}
    por_borrosa: Dict[str, list] = {}
    for k, v in encontrados.items():
        por_borrosa.setdefault(nc.clave_ref(k), []).append(v)
    en_tabla: Dict[tuple, set] = {}                                  # referencias distintas de un registro que comparten clave borrosa
    for i in df.index:
        en_tabla.setdefault((_clave_reg(df.at[i, "Registro"]), nc.clave_ref(df.at[i, "Referencia"])), set()).add(_clave_exacta(df.at[i, "Referencia"]))
    for i in df.index:
        if _s(df.at[i, "UDI-DI"]) and not sobrescribir:
            continue
        e = por_exacta.get(_clave_exacta(df.at[i, "Referencia"]))
        if e is None:
            cb = nc.clave_ref(df.at[i, "Referencia"])
            cands = por_borrosa.get(cb, [])
            if len(cands) == 1 and len(en_tabla.get((_clave_reg(df.at[i, "Registro"]), cb), ())) == 1:
                e = cands[0]                                         # «AB 001» del documento = «AB-001» de la tabla, sin ambigüedad
        if e and _s(e.get("Codigo_UDI_DI")):
            df.at[i, "UDI-DI"] = _s(e["Codigo_UDI_DI"])
            df.at[i, "Agencia"] = _agencia_de_lista(e.get("Agencia_Emisora")) or _agencia_de_lista(nc.agencia_probable(e["Codigo_UDI_DI"]))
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
        if not es_codigo_udi(txt):
            avisos.append(f"{ref}: la celda UDI-DI dice «{txt[:40]}» (no es un código): se ignoró.")   # PARCHE 5
            continue
        txt = re.sub(r"\s+", "", txt)
        if ref in salida and salida[ref]["Codigo_UDI_DI"] != txt:
            # PARCHE 5: antes la última fila pisaba en silencio a las anteriores (1.520 DI perdidos en los datos reales)
            salida[ref].setdefault("Otros_UDI_DI", []).append(txt)
            avisos.append(f"{ref}: el archivo trae más de un UDI-DI para esta referencia; se dejó el primero y el resto va en 'Otros_UDI_DI'.")
            continue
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
                if isinstance(c.value, str) and c.value.startswith("="):
                    c.data_type = "s"                                  # «=/A999…» (ICCBBA) es un código, no una fórmula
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
            if c.data_type == "f":
                c.data_type = "s"                                      # una referencia que empieza por «=» es texto, no fórmula
            c.border = borde
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if c.column in (2, 4, 6):
                c.number_format = "@"
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 34
    ws2 = wb.create_sheet("SOLO REFERENCIAS")
    for ref in dict.fromkeys(d["Referencia"].tolist()):
        ws2.append([ref])
        if str(ref).startswith("="):
            ws2.cell(row=ws2.max_row, column=1).data_type = "s"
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
                for c in col:
                    if c.data_type == "f":
                        c.data_type = "s"                              # un texto que empieza por «=» (p. ej. UDI-DI ICCBBA) no es una fórmula
        # códigos como texto
        ws = xw.book["Códigos"]
        cabeza = [c.value for c in ws[1]]
        for nombre in ("UDI-DI", "GMDN", "Referencia", "Expediente"):
            if nombre in cabeza:
                col = cabeza.index(nombre) + 1
                for fila in range(2, ws.max_row + 1):
                    ws.cell(row=fila, column=col).number_format = "@"
    return out.getvalue()


# ----------------------------------------------------------------------------------------
# 7) Entradas alternativas a la tabla de trabajo (Excel de referencias, archivos INVIMA ya diligenciados)
# ----------------------------------------------------------------------------------------
_SINONIMOS_TABLA = [
    # (columna de la tabla, patrón sobre el encabezado normalizado) — el orden importa: el primero que coincide gana
    ("Expediente", r"^(numero de )?expediente( invima)?$|^exp$"),
    ("Registro", r"registro( sanitario)?|invima registro|^reg$"),
    ("Cliente", r"^(cliente|titular|razon social titular|empresa)$"),
    ("Fabricante", r"fabricante|manufacturer|razon social fabricante"),
    ("Riesgo", r"^riesgo|^clase( de riesgo)?$"),
    ("UDI-DI alterno 1", r"udi di alterno 1"), ("UDI-DI alterno 2", r"udi di alterno 2"), ("UDI-DI alterno 3", r"udi di alterno 3"),
    ("Agencia alterno 1", r"agencia.*alterno 1"), ("Agencia alterno 2", r"agencia.*alterno 2"), ("Agencia alterno 3", r"agencia.*alterno 3"),
    ("UDI-DI", r"udi|gtin|^di$|^ean$|codigo de barras"),
    ("Agencia", r"agencia|issuing|emisor"),
    ("GMDN", r"gmdn"),
    ("Descripción unidad mínima", r"descripcion unidad minima"),
    ("Catálogo unidad mínima", r"catalogo unidad minima"),
    ("Cond. almacenamiento", r"almacenamiento"),
    ("Cond. empaque", r"condicion especial de empaque"),
    ("Otra ¿cuál?", r"^otra"),
    ("Descripcion", r"descripci"),
    ("ENVASE", r"^(envase|empaque|contenedor)$"),
    ("CONTENIDO", r"^(contenido|cantidad)$"),
    ("UNIDAD DE MEDIDA", r"unidad de medida|^unidad$"),
    ("Referencia", r"referencia|^ref$|modelo|catalog|^sku$|part ?(n|number)|codigo (de )?(producto|articulo)|^item$"),
]


def detectar_columnas_tabla(df_excel: pd.DataFrame) -> Dict[str, str]:
    """{columna de la tabla de trabajo: encabezado del Excel}, por nombres de columna (nunca por posición)."""
    import nexus_invima as ni
    usadas, salida = set(), {}
    for destino, patron in _SINONIMOS_TABLA:
        rx = re.compile(patron)
        for c in df_excel.columns:
            if c in usadas:
                continue
            if rx.search(ni.norm(c)):
                salida[destino] = c
                usadas.add(c)
                break
    return salida


def tabla_desde_excel(df_excel: pd.DataFrame, cliente: str = "", registro: str = "", expediente: str = "",
                      fabricante: str = "") -> tuple:
    """Convierte un Excel de referencias (cualquier orden de columnas) en la tabla de trabajo.
    Los valores de `cliente`, `registro`, `expediente` y `fabricante` se usan donde el archivo no los trae.
    Devuelve (tabla, columnas_detectadas, avisos). Los códigos se leen como TEXTO (no se corrigen)."""
    mapa = detectar_columnas_tabla(df_excel)
    avisos: List[str] = []
    if "Referencia" not in mapa:
        return pd.DataFrame(columns=COLS_CODIGOS), mapa, ["No encontré una columna de referencias (p. ej. «Referencia», «Modelo», «Catálogo»)."]
    filas = []
    textos: Dict[str, int] = {}
    for _, f in df_excel.iterrows():
        ref = _s(f.get(mapa["Referencia"]))
        if not ref:
            continue
        fila = {c: _s(f.get(col)) for c, col in mapa.items()}
        for c, v in (("Cliente", cliente), ("Registro", registro), ("Expediente", expediente), ("Fabricante", fabricante)):
            if not fila.get(c):
                fila[c] = v
        fila["Expediente"] = _exp(fila.get("Expediente")) or _s(fila.get("Expediente"))
        for c in ("UDI-DI", "UDI-DI alterno 1", "UDI-DI alterno 2", "UDI-DI alterno 3"):
            v = fila.get(c, "")
            if re.search(r"\d[eE]\+\d", v):
                avisos.append(f"{ref}: el código «{v}» viene en notación científica (Excel truncó dígitos): se dejó vacío; pídelo de nuevo al cliente.")
                fila[c] = ""
            elif re.fullmatch(r"\d+\.0+", v):
                avisos.append(f"{ref}: el código «{v}» viene como número decimal; pudo perder ceros a la izquierda. Se dejó tal cual (no se corrige) "
                              "y el control de calidad lo marcará como error hasta que lo confirmes con el cliente.")
            elif v:
                _texto_en_vez_de_codigo(fila, c, v, textos)
        if fila.get("GMDN"):
            fila["GMDN"] = re.sub(r"\.0+$", "", fila["GMDN"])
        _nota_en_gmdn_o_agencia(fila, textos)
        if fila.get("UDI-DI") and not fila.get("Origen del código"):
            fila["Origen del código"], fila["Confianza"] = "Archivo cargado", "ARCHIVO"
        filas.append(fila)
    if textos:
        top = ", ".join(f"«{k}» ×{n}" for k, n in sorted(textos.items(), key=lambda x: -x[1])[:4])
        avisos.insert(0, f"{sum(textos.values())} celda(s) de código, GMDN o agencia traían TEXTO en vez del dato ({top}). No son datos válidos: se dejaron vacías "
                         "(esas referencias quedan como faltantes) y el texto original se conservó en «Observación».")
    t = pd.DataFrame(filas).reindex(columns=COLS_CODIGOS).fillna("").astype(str)
    return t.reset_index(drop=True), mapa, avisos


def _texto_en_vez_de_codigo(fila: dict, campo: str, valor: str, textos: Dict[str, int]) -> None:
    """Si la celda del código trae texto («without GTIN code», «SIN CONFIRMAR», «#N/A»…) la deja vacía y guarda el texto en «Observación»."""
    clase, _t = nc.clasificar_di(valor)
    if clase in ("placeholder", "error_excel"):
        textos[valor.strip()[:60]] = textos.get(valor.strip()[:60], 0) + 1
        nota = f"En «{campo}» el archivo decía: {valor.strip()[:80]}"
        fila["Observación"] = (fila.get("Observación", "") + " | " if fila.get("Observación") else "") + nota
        fila[campo] = ""


def _norm_agencia(v: str) -> str:
    return re.sub(r"[\s\-_.]+", "", (v or "").casefold())


def _nota_en_gmdn_o_agencia(fila: dict, textos: Dict[str, int]) -> None:
    """GMDN y Agencia también traen notas en los libros reales («No encontrado», «Producto descontinuado por fábrica», «No se esta comercializando
    actualmente», un código pegado en la columna equivocada…). Una nota NO es un código GMDN ni una agencia: se deja la celda vacía y el texto
    se conserva en «Observación». Un GMDN escrito con puntos o ceros de más («12345.0») no es nota; una agencia escrita distinto de la lista
    (p. ej. «Gs-1») solo se acomoda a la forma oficial si es la misma palabra."""
    g = fila.get("GMDN", "")
    if g and not re.fullmatch(r"\d+", g):
        textos[g.strip()[:60]] = textos.get(g.strip()[:60], 0) + 1
        nota = f"En «GMDN» el archivo decía: {g.strip()[:80]}"
        fila["Observación"] = (fila.get("Observación", "") + " | " if fila.get("Observación") else "") + nota
        fila["GMDN"] = ""
    a = fila.get("Agencia", "")
    if a:
        import nexus_invima as ni
        oficial = {_norm_agencia(x): x for x in ni.AGENCIAS}.get(_norm_agencia(a))
        if oficial:
            fila["Agencia"] = oficial
        elif re.search(r"\s", a.strip()) or a.strip().startswith("#") or not re.search(r"[A-Za-z]", a):
            textos[a.strip()[:60]] = textos.get(a.strip()[:60], 0) + 1
            nota = f"En «Agencia» el archivo decía: {a.strip()[:80]}"
            fila["Observación"] = (fila.get("Observación", "") + " | " if fila.get("Observación") else "") + nota
            fila["Agencia"] = ""


def tabla_desde_archivos_invima(items: list) -> tuple:
    """`items` = [(nombre_archivo, bytes, cliente, registro, expediente, fabricante)] con archivos de INVIMA ya diligenciados
    (plantilla v4.x, «Adicionar información»…). Devuelve (tabla, avisos). Todo se lee como texto; nada se corrige."""
    import nexus_invima as ni
    filas, avisos = [], []
    for nombre, b, cliente, registro, expediente, fabricante in items:
        rows, info = ni.leer_filas(b)
        if not info["ok"]:
            avisos.append(f"{nombre}: " + "; ".join(info["errores"]))
            continue
        for r in rows:
            fila = {MAPA_TABLA[c]: r.get(c, "") for c in ni.CLAVES}
            fila.update({"Cliente": cliente, "Registro": registro, "Expediente": _exp(expediente) or expediente, "Fabricante": fabricante})
            if fila.get("UDI-DI"):
                fila["Origen del código"], fila["Confianza"] = f"Archivo INVIMA: {nombre}", "ARCHIVO"
            filas.append(fila)
    t = pd.DataFrame(filas).reindex(columns=COLS_CODIGOS).fillna("").astype(str) if filas else pd.DataFrame(columns=COLS_CODIGOS)
    return t.reset_index(drop=True), avisos


def registro_desde_nombre(nombre: str) -> str:
    """'plantilla_v4_INVIMA_2026DM-0033662.xlsx' -> '2026DM-0033662' (si el nombre lo trae)."""
    return clave_registro(nombre.replace("_", " "))


# ----------------------------------------------------------------------------------------
# 8) Lista GMDN propia (p. ej. «Codigos y definiciones GMDN.xlsx») y relleno de atributos
# ----------------------------------------------------------------------------------------
def cargar_lista_gmdn(b: bytes) -> dict:
    """Lee un Excel con códigos GMDN -> {codigo: {"nombre","definicion","estado"}}. Detecta las columnas por su nombre.
    La lista vive solo en la sesión (no se guarda en ningún sitio)."""
    import nexus_invima as ni
    libro = pd.read_excel(io.BytesIO(b), sheet_name=None, dtype=str)
    salida: dict = {}
    for _, df in libro.items():
        cols = {ni.norm(c): c for c in df.columns}
        c_cod = next((c for k, c in cols.items() if "gmdn" in k and ("codigo" in k or k == "gmdn")), None) or \
            next((c for k, c in cols.items() if k in ("codigo", "code", "gmdn code")), None)
        if not c_cod:
            continue
        c_nom = next((c for k, c in cols.items() if any(x in k for x in ("nombre", "termino", "generico", "name", "term"))), None)
        c_def = next((c for k, c in cols.items() if "definici" in k or "definition" in k), None)
        c_est = next((c for k, c in cols.items() if "estado" in k or "status" in k), None)
        for _, f in df.iterrows():
            cod = re.sub(r"\.0+$", "", _s(f.get(c_cod)))
            if re.fullmatch(r"\d{4,6}", cod):
                salida[cod] = {"nombre": _s(f.get(c_nom)) if c_nom else "", "definicion": _s(f.get(c_def)) if c_def else "",
                               "estado": _s(f.get(c_est)) if c_est else ""}
    return salida


def completar_desc_min(df: pd.DataFrame, gmdn_ref: dict, solo_vacias: bool = True) -> tuple:
    """Pone en «Descripción unidad mínima» la definición GMDN en español cuando la fila tiene GMDN y la celda está vacía.
    Acción explícita de la persona (no se hace sola). Devuelve (df, n)."""
    df = df.copy()
    n = 0
    for i in df.index:
        g = _s(df.at[i, "GMDN"])
        e = gmdn_ref.get(g)
        if e and e.get("definicion") and (not solo_vacias or not _s(df.at[i, "Descripción unidad mínima"])):
            df.at[i, "Descripción unidad mínima"] = e["definicion"]
            n += 1
    return df, n


def aplicar_a_vacios(df: pd.DataFrame, valores: Dict[str, str], mascara: Optional[pd.Series] = None) -> tuple:
    """Pone `valores` ({columna: valor}) SOLO en las celdas vacías de las filas de `mascara` (todas si es None).
    Para presentaciones comerciales y catálogo que la persona decide aplicar a varias filas. Devuelve (df, n_celdas)."""
    df = df.copy()
    idx = df.index if mascara is None else df.index[mascara]
    n = 0
    for c, v in valores.items():
        if c not in df.columns or v == "":
            continue
        for i in idx:
            if not _s(df.at[i, c]):
                df.at[i, c] = v
                n += 1
    return df, n


def filas_sin_agencia(df: pd.DataFrame) -> list:
    """Índices de las filas con un código UDI-DI real y la agencia emisora vacía, cuando el FORMATO del código permite saber cuál es
    (GS1 = solo dígitos de 8, 12, 13 o 14; HIBCC = empieza con «+»; ICCBBA = empieza con «=» o «&»). Un código con otro formato no se toca."""
    out = []
    for i in df.index:
        di = _s(df.at[i, "UDI-DI"])
        if di and not _s(df.at[i, "Agencia"]) and es_codigo_udi(di) and nc.agencia_probable(di) in ("GS1", "HIBCC", "ICCBBA"):
            out.append(i)
    return out


def completar_agencia_por_formato(df: pd.DataFrame) -> tuple:
    """Llena la «Agencia» SOLO en las celdas vacías, según el formato del código (ver `filas_sin_agencia`). No toca el UDI-DI y deja un aviso
    en «Alertas» para que la persona confirme con el documento del fabricante (en los datos reales coincidió con GUDID en 383 de 387 casos;
    falla con HIBCC escrito sin «+», que por eso se deja vacío). Devuelve (df, n_filas)."""
    df = df.copy()
    idx = filas_sin_agencia(df)
    for i in idx:
        ag = nc.agencia_probable(_s(df.at[i, "UDI-DI"]))
        df.at[i, "Agencia"] = ag
        df.at[i, "Alertas"] = _unir(df.at[i, "Alertas"], f"Agencia «{ag}» deducida del formato del código; confírmala con el documento del fabricante.")
    return df, len(idx)


# ----------------------------------------------------------------------------------------
# 9) Archivos INVIMA (uno por registro) con auditoría
# ----------------------------------------------------------------------------------------
def _grupos_por_registro(df: pd.DataFrame) -> list:
    """[((cliente, registro), filas)] con un grupo por registro REAL: si la misma tabla lo trae escrito de dos maneras
    («INVIMA 2024DM-0012345» y «2024DM-0012345») sale un solo archivo. Se muestra la primera grafía que aparece."""
    claves = df["Registro"].map(clave_grupo_registro)
    grupos = []
    for (cli, _k), g in df.groupby([df["Cliente"], claves], sort=False):
        reg = next((str(x) for x in g["Registro"].tolist() if str(x or "").strip()), "")
        grupos.append(((cli, reg), g))
    return grupos


def archivos_invima(df: pd.DataFrame, plantilla: Optional[bytes] = None, solo_con_codigo: bool = False,
                    hallazgos=None, progreso=None, auditar: bool = True) -> tuple:
    """Genera un .xlsx de la plantilla de INVIMA por cada (cliente, registro) de la tabla y audita cada archivo releyéndolo.
    Devuelve ({ruta_en_zip: bytes}, DataFrame resumen, DataFrame de hallazgos del auditor).
    `hallazgos`: resultado de la revisión de calidad; si un registro tiene errores el archivo se marca como _BORRADOR.
    `progreso(i, total)`: función opcional para mostrar el avance (cada registro puede tardar unos segundos con la plantilla oficial).
    `auditar`: False cuando el administrador apagó al auditor; el archivo se genera igual, pero no se relee y el resumen lo dice."""
    import nexus_calidad as nq
    import nexus_invima as ni
    info_pl = ni.analizar_plantilla(plantilla) if plantilla else None
    if info_pl is not None and not info_pl["ok"]:
        raise ValueError("La plantilla subida no se reconoce: " + "; ".join(info_pl["errores"]))
    listas = {**ni.LISTAS_V42, **(info_pl["listas"] if info_pl else {})}
    archivos: Dict[str, bytes] = {}
    resumen, auditoria = [], []
    grupos = _grupos_por_registro(df)
    esp = info_pl["especifica"] if info_pl else None     # plantilla «Adicionar información»: pertenece a UN expediente/registro
    if esp:
        def _es_de_la_plantilla(reg, g):
            exps = {_exp(x) for x in g["Expediente"].tolist()} - {""}
            return bool((esp["expediente"] and esp["expediente"] in exps) or (esp["registro"] and clave_registro(reg) == esp["registro"]))
        propios = [(k, g) for k, g in grupos if _es_de_la_plantilla(k[1], g)]
        if not propios:
            raise ValueError(f"La plantilla subida es del expediente {esp['expediente'] or '—'} (registro {esp['registro'] or '—'}) y "
                             "ninguna fila de la tabla pertenece a él. Sube la plantilla del expediente que quieres llenar.")
        for (cli, reg), g in grupos:
            if (cli, reg) not in {k for k, _ in propios}:
                resumen.append({"Cliente": cli, "Registro": reg, "Archivo": "— (no generado)", "Filas": len(g), "Borrador": "—",
                                "Auditoría del archivo": f"⏭ La plantilla subida es del expediente {esp['expediente'] or esp['registro']}; "
                                                         "este registro necesita su propia plantilla de INVIMA.",
                                "Tamaño (KB)": 0})
        grupos = propios
    for n_g, ((cli, reg), g) in enumerate(grupos, 1):
        if progreso:
            try:
                progreso(n_g - 1, len(grupos))
            except Exception:
                pass
        g = g if not solo_con_codigo else g[g["UDI-DI"].astype(str).str.strip() != ""]
        if g.empty:
            continue
        filas = [{c: _s(r.get(col)) for c, col in MAPA_TABLA.items()} for _, r in g.iterrows()]
        borrador = bool(hallazgos is not None and nq.hay_errores(hallazgos, registro=reg, cliente=cli))
        try:
            datos = ni.llenar_plantilla(plantilla, filas, listas if plantilla else None)
        except Exception as e:                       # un registro con problema no detiene a los demás
            resumen.append({"Cliente": cli, "Registro": reg, "Archivo": "— (no generado)", "Filas": len(filas), "Borrador": "—",
                            "Auditoría del archivo": f"⛔ No se generó: {e}", "Tamaño (KB)": 0})
            continue
        exp_g = sorted({_exp(x) for x in g["Expediente"].tolist()} - {""})
        ruta = ni.ruta_en_zip(cli, reg or "SIN REGISTRO", borrador, exp_g[0] if len(exp_g) == 1 else "", adicion=bool(esp))
        base_ruta, k = ruta, 2
        while ruta in archivos:                      # nombres repetidos: no se pisa ningún archivo
            ruta = base_ruta.replace(".xlsx", f"_{k}.xlsx")
            k += 1
        archivos[ruta] = datos
        if auditar:
            aud = nq.auditar_archivo(filas, datos, registro=reg, cliente=cli, listas=listas)
            auditoria += aud
            n_err = sum(1 for a in aud if a["Severidad"] == nq.ERROR)
            texto_aud = "✅ Coincide con la tabla" if not n_err else f"⛔ {n_err} diferencia(s)"
        else:
            texto_aud = "⏸ Auditor apagado: el archivo no se releyó contra la tabla"
        resumen.append({"Cliente": cli, "Registro": reg, "Archivo": ruta, "Filas": len(filas), "Borrador": "Sí" if borrador else "No",
                        "Auditoría del archivo": texto_aud,
                        "Tamaño (KB)": round(len(datos) / 1024)})
    h = pd.DataFrame(auditoria, columns=nq.COLS_HALLAZGOS)
    if not h.empty:
        h["Severidad"] = h["Severidad"].map(lambda s: f"{nq.ICONO[s]} {s}")
    return archivos, pd.DataFrame(resumen), h


_COLUMNAS_LISTA = {"empaque": "ENVASE", "unidad": "UNIDAD DE MEDIDA", "ag": "Agencia", "ag1": "Agencia alterno 1", "ag2": "Agencia alterno 2",
                   "ag3": "Agencia alterno 3", "cond_emp": "Cond. empaque", "catalogo": "Catálogo unidad mínima"}


def _singular_vocab(t: str) -> str:
    """'Unidades' / 'Unidad(es)' / 'UNIDAD' -> 'unidad';  'CAJAS(S)' / 'Caja(s)' -> 'caja'  (solo para comparar vocabulario)."""
    import nexus_invima as ni
    k = ni._clave_vocab(t)
    k = re.sub(r"\((?:e?s)\)", "", k).strip()
    for suf in ("es", "s"):
        if len(k) > 4 and k.endswith(suf):
            return k[: -len(suf)]
    return k


def equivalencia_segura(valor: str, lista: List[str]) -> Optional[str]:
    """Valor oficial de la lista cuando `valor` solo se diferencia en mayúsculas, tildes, espacios o plural «(s)»/«(es)»
    (p. ej. «Caja» -> «Caja(s)», «Unidades» -> «Unidad(es)»). Si hay duda (dos opciones o ninguna) devuelve None: no se adivina."""
    import nexus_invima as ni
    oficial = ni.valor_de_lista(valor, lista)
    if oficial is not None:
        return oficial
    base = _singular_vocab(valor)
    if not base:
        return None
    candidatos = [x for x in lista if _singular_vocab(x) == base]
    return candidatos[0] if len(candidatos) == 1 else None


def vocabulario_pendiente(df: pd.DataFrame, listas: Optional[Dict[str, List[str]]] = None) -> pd.DataFrame:
    """Valores de la tabla que NO están en las listas desplegables de INVIMA (después de la ortografía oficial automática).
    Columnas: clave, Campo, Valor actual, Filas, Sugerencia, Segura (la sugerencia solo cambia plural/mayúsculas/tildes)."""
    import nexus_invima as ni
    listas = {**ni.LISTAS_V42, **(listas or {})}
    filas = []
    for clave, col in _COLUMNAS_LISTA.items():
        if col not in df.columns or clave not in listas:
            continue
        lista = listas[clave]
        cuenta: Dict[str, int] = {}
        for v in df[col].tolist():
            v = _s(v)
            if v and ni.valor_de_lista(v, lista) is None:
                cuenta[v] = cuenta.get(v, 0) + 1
        for v, n in sorted(cuenta.items(), key=lambda x: -x[1]):
            segura = equivalencia_segura(v, lista)
            sug = segura or (ni.sugerir_de_lista(v, lista) or [""])[0]
            filas.append({"clave": clave, "Campo": col, "Valor actual": v, "Filas": n, "Sugerencia": sug, "Segura": bool(segura)})
    return pd.DataFrame(filas, columns=["clave", "Campo", "Valor actual", "Filas", "Sugerencia", "Segura"])


def aplicar_reemplazos_vocabulario(df: pd.DataFrame, reemplazos: List[tuple]) -> tuple:
    """`reemplazos` = [(columna, valor_actual, valor_nuevo)]. Cambia SOLO las celdas con ese valor exacto. Devuelve (df, celdas_cambiadas)."""
    df = df.copy()
    n = 0
    for col, viejo, nuevo in reemplazos:
        if col not in df.columns or not _s(nuevo) or viejo == nuevo:
            continue
        m = df[col].astype(str).str.strip() == _s(viejo)
        n += int(m.sum())
        df.loc[m, col] = nuevo
    return df, n


def fusionar_tablas(actual: Optional[pd.DataFrame], nuevo: pd.DataFrame) -> tuple:
    """Suma `nuevo` a la tabla de trabajo. La identidad de una fila es (registro, referencia EXACTA): una fila que ya existe solo
    recibe lo que le falte (nunca se pisa lo ya trabajado) y solo si tiene el mismo UDI-DI o aún no tiene ninguno; si la misma
    referencia llega con OTRO UDI-DI es otra presentación y se agrega como fila nueva. Los registros se comparan sin la palabra
    «INVIMA». Devuelve (tabla, n_agregadas, n_completadas)."""
    nuevo = nuevo.reindex(columns=COLS_CODIGOS).fillna("").astype(str)
    if actual is None or actual.empty:
        return nuevo.reset_index(drop=True), len(nuevo), 0
    filas = actual.reindex(columns=COLS_CODIGOS).fillna("").astype(str).to_dict("records")
    idx: Dict[tuple, list] = {}
    grafia: Dict[str, str] = {}                                      # cómo está escrito cada registro en la tabla actual
    for i, r in enumerate(filas):
        idx.setdefault((_clave_reg(r["Registro"]), _clave_exacta(r["Referencia"])), []).append(i)
        grafia.setdefault(_clave_reg(r["Registro"]), r["Registro"])
    n_agregadas = completadas = 0
    for r in nuevo.to_dict("records"):
        k = (_clave_reg(r["Registro"]), _clave_exacta(r["Referencia"]))
        di = _s(r["UDI-DI"])
        destino = next((i for i in idx.get(k, []) if not di or not _s(filas[i]["UDI-DI"]) or _s(filas[i]["UDI-DI"]) == di), None)
        if destino is not None:
            tocada = False
            for c in COLS_CODIGOS:
                if not _s(filas[destino][c]) and _s(r[c]):
                    filas[destino][c] = r[c]
                    tocada = True
            completadas += int(tocada)
        else:
            r["Registro"] = grafia.get(k[0], r["Registro"])          # un solo modo de escribir cada registro: un archivo por registro
            filas.append(r)
            idx.setdefault(k, []).append(len(filas) - 1)
            n_agregadas += 1
    return pd.DataFrame(filas, columns=COLS_CODIGOS).astype(str).reset_index(drop=True), n_agregadas, completadas


def estado_gmdn_desde_lista(df: pd.DataFrame, gmdn_ref: dict) -> tuple:
    """Pone «Estado GMDN» según la lista propia cuando la fila tiene GMDN y la lista lo conoce. Devuelve (df, n)."""
    df = df.copy()
    n = 0
    for i in df.index:
        e = gmdn_ref.get(_s(df.at[i, "GMDN"]))
        if e and e.get("estado") and _s(df.at[i, "Estado GMDN"]) != e["estado"]:
            df.at[i, "Estado GMDN"] = e["estado"]
            n += 1
    return df, n

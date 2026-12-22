import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import requests
import urllib.parse
from bs4 import BeautifulSoup
import datetime
import os
import time
import io
import base64
import shutil
import re
import json
from pypdf import PdfReader, PdfWriter
import uuid
import unicodedata
import difflib
import zipfile
import mimetypes
import gspread
from oauth2client.service_account import ServiceAccountCredentials
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException

# ==========================================================
# MÓDULOS NUEVOS (archivos aparte, junto a app.py):
#   nexus_codigos.py  — búsqueda/verificación de UDI-DI y GMDN en bases internacionales
#   nexus_semantico.py — lógica del estándar semántico (tabla de códigos, hoja de referencias, faltantes)
#   nexus_dossier.py  — dossier foliado (separadoras, folios, marcadores, SOMETER)
#   nexus_ui.py       — las pantallas de Streamlit de lo anterior
# Se importan dentro de cada pantalla: si falta un archivo, la app sigue funcionando y solo avisa.
# ==========================================================
try:
    import nexus_codigos as _nxc
except Exception:
    _nxc = None

# ==========================================================
# CONFIGURACIÓN GLOBAL
# ==========================================================
SCOPE = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
SHEET_ID = "1SSAS4NLafR3p8K3nIlBoHp0AKklO5JNfWwQbSfNdbGU"
ADMIN_USER = "admin"

COLUMNAS_USUARIOS = ["usuario", "contraseña", "nombre", "fecha_nacimiento"]

# ==========================================================
# FUNCIONES DE CONEXIÓN Y AUTENTICACIÓN
# ==========================================================

def _obtener_credenciales_google():
    """Construye las credenciales de la cuenta de servicio. Se separó de
    get_gspread_client() para poder reutilizar las mismas credenciales con
    la API de Google Drive (Documentación Post-Venta) sin duplicar código."""
    creds_dict = dict(st.secrets["gcp"])
    creds_dict["private_key"] = creds_dict["private_key"].replace("\\n", "\n")
    return ServiceAccountCredentials.from_json_keyfile_dict(creds_dict, SCOPE)


def get_gspread_client():
    return gspread.authorize(_obtener_credenciales_google())


def asegurar_columnas_usuarios(sheet_users):
    try:
        encabezados = sheet_users.row_values(1)
    except Exception:
        encabezados = []
    for idx, nombre_columna in enumerate(COLUMNAS_USUARIOS, start=1):
        if idx > len(encabezados):
            sheet_users.update_cell(1, idx, nombre_columna)


def _obtener_hoja_usuarios():
    client = get_gspread_client()
    doc = client.open_by_key(SHEET_ID)
    sheet_users = doc.worksheet("Usuarios")
    asegurar_columnas_usuarios(sheet_users)
    return sheet_users


def validar_usuario(usuario, password):
    try:
        sheet_users = _obtener_hoja_usuarios()
        datos_usuarios = sheet_users.get_all_records(numericise_ignore=['all'])
        for fila in datos_usuarios:
            usuario_db = str(fila.get('usuario', '')).strip()
            pass_db = str(fila.get('contraseña', '')).strip()
            if usuario_db == usuario.strip() and pass_db == password.strip():
                return True
        return False
    except Exception as e:
        st.error(f"Error técnico de conexión: {e}")
        return False


def obtener_logs():
    try:
        client = get_gspread_client()
        doc = client.open_by_key(SHEET_ID)
        sheet_logs = doc.worksheet("Logs")
        datos = sheet_logs.get_all_values()
        if len(datos) <= 1:
            return pd.DataFrame(columns=["Fecha", "Usuario", "Búsqueda", "Resultados"])
        df = pd.DataFrame(datos[1:], columns=["Fecha", "Usuario", "Búsqueda", "Resultados"])
        df["Fecha"] = pd.to_datetime(df["Fecha"], errors="coerce")
        df = df.sort_values("Fecha", ascending=False).reset_index(drop=True)
        return df
    except Exception as e:
        st.error(f"Error al obtener historiales: {e}")
        return pd.DataFrame(columns=["Fecha", "Usuario", "Búsqueda", "Resultados"])


def registrar_log(usuario, busqueda, cantidad_resultados):
    try:
        client = get_gspread_client()
        doc = client.open_by_key(SHEET_ID)
        sheet_logs = doc.worksheet("Logs")
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sheet_logs.append_row([timestamp, usuario, busqueda, cantidad_resultados], value_input_option='RAW')
    except Exception as e:
        st.error(f"Error al guardar log: {e}")


# ==========================================================
# VALIDACIÓN DE REGISTROS SANITARIOS (datos abiertos del INVIMA)
# ----------------------------------------------------------
# Fuente: datos.gov.co (Socrata), publicados por el INVIMA.
#   - y4qt-w6tk : Registros sanitarios de dispositivos médicos y otras
#                 tecnologías (estado, vencimiento, titular, riesgo, roles).
#   - ui32-p9f2 : RS y NSO vigentes y vencidos (respaldo cuando un registro
#                 no aparece en el listado principal).
# Es una API pública y gratuita: no requiere llaves. Si algún día hay
# bloqueos por exceso de consultas, se puede agregar un "app token" gratuito
# en los Secrets como  socrata_app_token = "..."  (opcional).
# ==========================================================
URL_DATOS_INVIMA_PRINCIPAL = "https://www.datos.gov.co/resource/y4qt-w6tk.json"
URL_DATOS_INVIMA_ALTERNO = "https://www.datos.gov.co/resource/ui32-p9f2.json"
URL_META_INVIMA_PRINCIPAL = "https://www.datos.gov.co/api/views/y4qt-w6tk.json"

# Registro sanitario: año + tipo + consecutivo (+ revisión opcional).
# Ej.: "INVIMA 2020DM-0005644-R1", "2018DM-0017757", "2019EBC-0001234".
_RE_REGISTRO_SANITARIO = re.compile(
    r"(\d{4})\s*([A-Z]{2,4})\s*[-–]?\s*(\d{3,8})(?:\s*[-–]?\s*R\s*(\d+))?",
    re.IGNORECASE
)


def _parsear_registro_sanitario(texto):
    """Devuelve (clave_base, revision). clave_base = 'AAAATIPO-0000000' o None."""
    if texto is None:
        return None, 0
    t = str(texto).upper().replace("INVIMA", " ")
    m = _RE_REGISTRO_SANITARIO.search(t)
    if not m:
        return None, 0
    anio, tipo, num, rev = m.groups()
    return f"{anio}{tipo}-{num.zfill(7)}", (int(rev) if rev else 0)


def _limpiar_expediente(valor):
    """Un expediente es un número de 5 a 9 dígitos. Devuelve '' si no lo es."""
    if valor is None:
        return ""
    t = str(valor).strip()
    if t.lower() in ("nan", "none", ""):
        return ""
    if re.fullmatch(r"\d+\.0", t):
        t = t[:-2]
    return t if re.fullmatch(r"\d{5,9}", t) else ""


def _sql_literal(texto):
    return "'" + str(texto).replace("'", "''") + "'"


def _token_socrata():
    try:
        return str(st.secrets.get("socrata_app_token", "")).strip()
    except Exception:
        return ""


def _consultar_socrata(url, where, limite=50000):
    """GET a la API de datos.gov.co con reintentos. Devuelve lista de dicts."""
    headers = {"Accept": "application/json", "User-Agent": "NexusCore/1.0"}
    tok = _token_socrata()
    if tok:
        headers["X-App-Token"] = tok
    params = {"$where": where, "$limit": limite}
    ultimo_error = None
    for intento in range(3):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                ultimo_error = f"HTTP {r.status_code}"
                time.sleep(2 * (intento + 1))
                continue
            raise RuntimeError(f"datos.gov.co respondió {r.status_code}: {r.text[:200]}")
        except requests.RequestException as e:
            ultimo_error = str(e)
            time.sleep(2 * (intento + 1))
    raise RuntimeError(f"No se pudo consultar datos.gov.co ({ultimo_error}).")


@st.cache_data(ttl=3600, show_spinner=False)
def _fecha_actualizacion_datos_invima():
    """Fecha en que el INVIMA actualizó por última vez el listado (texto) o ''."""
    try:
        r = requests.get(URL_META_INVIMA_PRINCIPAL, timeout=20,
                         headers={"User-Agent": "NexusCore/1.0"})
        if r.status_code == 200:
            ts = r.json().get("rowsUpdatedAt")
            if ts:
                return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d")
    except Exception:
        pass
    return ""


def _fecha_iso_corta(valor):
    if not valor:
        return ""
    t = str(valor).strip()[:10]
    try:
        datetime.date.fromisoformat(t)
        return t
    except Exception:
        return ""


def _normalizar_registro_invima(r):
    """Unifica los nombres de campo de los dos conjuntos de datos."""
    rs = r.get("registro_sanitario") or r.get("rsynso") or ""
    clave, rev = _parsear_registro_sanitario(rs)
    return {
        "expediente": str(r.get("expediente", "") or "").strip(),
        "registro": str(rs).strip(),
        "clave": clave,
        "revision": rev,
        "estado": str(r.get("estado_registro") or r.get("estadoregistro") or "").strip(),
        "vencimiento": _fecha_iso_corta(r.get("fecha_vencimiento") or r.get("fechavencimiento")),
        "grupo": str(r.get("grupo", "") or "").strip(),
        # ojo: en el conjunto principal el campo se llama "prodcuto" (error del INVIMA)
        "producto": str(r.get("prodcuto") or r.get("producto") or "").strip(),
        "marca": str(r.get("marca", "") or "").strip(),
        "riesgo": str(r.get("nivel_riesgo") or r.get("nivelriesgo") or "").strip(),
        "modalidad": str(r.get("modalidad", "") or "").strip(),
        "titular": str(r.get("titular", "") or "").strip(),
        "pais_titular": str(r.get("pais_titular", "") or "").strip(),
        "nombre_rol": str(r.get("nombre_rol") or r.get("nombrerol") or "").strip(),
        "pais_rol": str(r.get("pais_rol", "") or "").strip(),
        "rol": str(r.get("rol", "") or "").strip(),
    }


def _agrupar_registros_invima(filas_norm, fuente):
    """Una fila por (expediente, registro) con los roles agregados."""
    grupos = {}
    for f in filas_norm:
        k = (f["expediente"], f["registro"])
        g = grupos.get(k)
        if g is None:
            g = {c: f[c] for c in (
                "expediente", "registro", "clave", "revision", "estado", "vencimiento",
                "grupo", "producto", "marca", "riesgo", "modalidad", "titular", "pais_titular"
            )}
            g["fabricantes"] = set()
            g["fab_paises"] = {}
            g["importadores"] = set()
            g["otros_roles"] = set()
            g["fuente"] = fuente
            grupos[k] = g
        rol = (f["rol"] or "").upper()
        nom = f["nombre_rol"]
        if not nom:
            continue
        if "FABRIC" in rol:
            g["fabricantes"].add(nom)
            if f.get("pais_rol"):
                g["fab_paises"][nom] = f["pais_rol"]
        elif "IMPORT" in rol:
            g["importadores"].add(nom)
        elif rol:
            g["otros_roles"].add(f"{rol.title()}: {nom}")
    return list(grupos.values())


def _consultar_por_claves_y_expedientes(url, campo_registro, claves, expedientes, avisar=None):
    """Busca por registro (LIKE) y por expediente (IN) en lotes. Devuelve filas crudas."""
    crudas = []
    claves = sorted(set(claves))
    expedientes = sorted(set(expedientes))
    TAM_CLAVES, TAM_EXPS = 10, 60
    for i in range(0, len(claves), TAM_CLAVES):
        lote = claves[i:i + TAM_CLAVES]
        where = " OR ".join(f"upper({campo_registro}) like {_sql_literal('%' + c + '%')}" for c in lote)
        crudas.extend(_consultar_socrata(url, where))
        if avisar:
            avisar(f"Consultando registros {min(i + TAM_CLAVES, len(claves))}/{len(claves)}…")
    for i in range(0, len(expedientes), TAM_EXPS):
        lote = expedientes[i:i + TAM_EXPS]
        try:
            where = "expediente in (" + ",".join(_sql_literal(e) for e in lote) + ")"
            crudas.extend(_consultar_socrata(url, where))
        except RuntimeError as e:
            # Si la columna fuera numérica, Socrata rechaza los textos: reintenta sin comillas.
            if "400" not in str(e):
                raise
            where = "expediente in (" + ",".join(lote) + ")"
            crudas.extend(_consultar_socrata(url, where))
        if avisar:
            avisar(f"Consultando expedientes {min(i + TAM_EXPS, len(expedientes))}/{len(expedientes)}…")
    return crudas


def _normalizar_nombre_empresa(texto):
    t = unicodedata.normalize("NFKD", str(texto or "").upper())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^A-Z0-9 ]", " ", t)
    palabras = [p for p in t.split() if p not in (
        "S", "A", "SA", "SAS", "LTDA", "LIMITADA", "CIA", "Y", "DE", "DEL", "LA", "EL", "EN", "C", "I", "E", "U", "SUCURSAL", "COLOMBIA"
    )]
    return " ".join(palabras)


def _titular_coincide(esperado, encontrado):
    a = _normalizar_nombre_empresa(esperado)
    b = _normalizar_nombre_empresa(encontrado)
    if not a or not b:
        return ""
    if a == b or a in b or b in a:
        return "Coincide"
    if difflib.SequenceMatcher(None, a, b).ratio() >= 0.85:
        return "Coincide"
    return "Distinto"


def _clasificar_vigencia(estado, vencimiento_iso, hoy, umbral_urgente=90, umbral_proximo=180):
    """Devuelve (etiqueta_alerta, dias_para_vencer|None)."""
    dias = None
    if vencimiento_iso:
        try:
            dias = (datetime.date.fromisoformat(vencimiento_iso) - hoy).days
        except Exception:
            dias = None
    est = (estado or "").strip().lower()
    if not est and dias is None:
        return "⚪ Sin datos", None
    if "cancel" in est:
        return "🔴 Cancelado", dias
    if est.startswith("vencido"):
        return "🔴 Vencido", dias
    if est.startswith("vigente") or not est:
        if dias is not None and dias < 0:
            return "🔴 Vencido (fecha pasada)", dias
        if dias is not None and dias <= umbral_urgente:
            return f"🟠 Vence en ≤{umbral_urgente} días", dias
        if dias is not None and dias <= umbral_proximo:
            return f"🟡 Vence en ≤{umbral_proximo} días", dias
        return "🟢 Vigente", dias
    return f"🔵 {estado}", dias


COLUMNAS_VALIDACION_RS = [
    "Cliente", "Registro_Consultado", "Expediente_Consultado", "Alerta", "Estado_INVIMA",
    "Fecha_Vencimiento", "Dias_Para_Vencer", "Registro_INVIMA", "Expediente_INVIMA",
    "Titular_INVIMA", "Titular_Esperado", "Titular_Coincide", "Producto", "Marca",
    "Nivel_Riesgo", "Grupo", "Modalidad", "Fabricantes", "Importadores", "Fuente", "Observaciones"
]


def validar_registros_invima(entradas, umbral_urgente=90, umbral_proximo=180, avisar=None):
    """
    entradas: lista de dicts con claves Cliente, Registro, Expediente, Titular_Esperado.
    Devuelve una lista de dicts con COLUMNAS_VALIDACION_RS.
    """
    hoy = datetime.date.today()
    prep = []
    for e in entradas:
        reg_txt = str(e.get("Registro", "") or "").strip()
        exp_txt = str(e.get("Expediente", "") or "").strip()
        clave, rev = _parsear_registro_sanitario(reg_txt)
        exp = _limpiar_expediente(exp_txt) or ("" if clave else _limpiar_expediente(reg_txt))
        prep.append({**e, "_clave": clave, "_rev": rev, "_exp": exp,
                     "_reg_txt": reg_txt, "_exp_txt": exp_txt})

    claves = [p["_clave"] for p in prep if p["_clave"]]
    exps = [p["_exp"] for p in prep if p["_exp"]]

    if avisar:
        avisar("Consultando el listado oficial del INVIMA…")
    grupos = _agrupar_registros_invima(
        [_normalizar_registro_invima(r) for r in _consultar_por_claves_y_expedientes(
            URL_DATOS_INVIMA_PRINCIPAL, "registro_sanitario", claves, exps, avisar)],
        "Listado DM y otras tecnologías"
    )

    def _buscar(grupos_lista, p):
        if p["_clave"]:
            cands = [g for g in grupos_lista if g["clave"] == p["_clave"]]
            if cands:
                return cands
        if p["_exp"]:
            return [g for g in grupos_lista if g["expediente"] == p["_exp"]]
        return []

    # Respaldo: lo que no apareció en el listado principal se busca en el alterno.
    faltantes = [p for p in prep if (p["_clave"] or p["_exp"]) and not _buscar(grupos, p)]
    grupos_alt = []
    if faltantes:
        if avisar:
            avisar(f"{len(faltantes)} sin resultado en el listado principal; revisando el listado alterno…")
        try:
            grupos_alt = _agrupar_registros_invima(
                [_normalizar_registro_invima(r) for r in _consultar_por_claves_y_expedientes(
                    URL_DATOS_INVIMA_ALTERNO, "rsynso",
                    [p["_clave"] for p in faltantes if p["_clave"]],
                    [p["_exp"] for p in faltantes if p["_exp"]], avisar)],
                "Listado RS y NSO"
            )
        except Exception:
            grupos_alt = []

    salida = []
    for p in prep:
        fila = {c: "" for c in COLUMNAS_VALIDACION_RS}
        fila["Dias_Para_Vencer"] = None
        fila["Cliente"] = p.get("Cliente", "")
        fila["Registro_Consultado"] = p["_reg_txt"]
        fila["Expediente_Consultado"] = p["_exp_txt"]
        fila["Titular_Esperado"] = p.get("Titular_Esperado", "") or ""

        if not p["_clave"] and not p["_exp"]:
            fila["Alerta"] = "⚪ Sin datos"
            fila["Observaciones"] = "No se pudo interpretar el registro sanitario ni el expediente (formato esperado: INVIMA 2020DM-0005644 o un expediente numérico)."
            salida.append(fila)
            continue

        cands = _buscar(grupos, p) or _buscar(grupos_alt, p)
        if not cands:
            fila["Alerta"] = "⚪ No encontrado"
            fila["Observaciones"] = (
                "No aparece en los listados abiertos del INVIMA. Puede estar mal digitado, "
                "ser muy reciente (el listado se actualiza periódicamente) o ser de otro grupo "
                "(p. ej. reactivos in vitro). Verifícalo en la consulta oficial del INVIMA."
            )
            salida.append(fila)
            continue

        # Elige la revisión más reciente; si empatan, la de mayor vencimiento.
        cands.sort(key=lambda g: (g["revision"], g["vencimiento"]), reverse=True)
        g = cands[0]
        obs = []
        revisiones = sorted({c["registro"] for c in cands})
        if len(revisiones) > 1:
            obs.append("Hay varias revisiones/registros con esa clave: " + "; ".join(revisiones) +
                       ". Se muestra la más reciente.")
        if p["_clave"] and p["_rev"] > 0 and g["revision"] > p["_rev"]:
            obs.append(f"Existe una revisión más reciente que la consultada (R{g['revision']}).")
        if p["_clave"] and p["_exp"] and g["expediente"] and g["expediente"] != p["_exp"]:
            obs.append(f"El expediente consultado ({p['_exp']}) no coincide con el del registro ({g['expediente']}).")

        alerta, dias = _clasificar_vigencia(g["estado"], g["vencimiento"], hoy, umbral_urgente, umbral_proximo)
        coincide = _titular_coincide(fila["Titular_Esperado"], g["titular"]) if fila["Titular_Esperado"] else ""
        if coincide == "Distinto":
            obs.append("El titular en INVIMA es diferente al esperado: puede haber cesión o error de digitación.")

        fila.update({
            "Alerta": alerta,
            "Estado_INVIMA": g["estado"],
            "Fecha_Vencimiento": g["vencimiento"],
            "Dias_Para_Vencer": dias,
            "Registro_INVIMA": g["registro"],
            "Expediente_INVIMA": g["expediente"],
            "Titular_INVIMA": g["titular"],
            "Titular_Coincide": coincide,
            "Producto": g["producto"],
            "Marca": g["marca"],
            "Nivel_Riesgo": g["riesgo"],
            "Grupo": g["grupo"],
            "Modalidad": g["modalidad"],
            "Fabricantes": "; ".join(sorted(g["fabricantes"])),
            "Importadores": "; ".join(sorted(g["importadores"])),
            "Fuente": g["fuente"],
            "Observaciones": " ".join(obs),
        })
        salida.append(fila)
    return salida


COLUMNAS_PORTAFOLIO_RS = [
    "Busqueda", "Titular_INVIMA", "Registro_INVIMA", "Expediente", "Alerta", "Estado_INVIMA",
    "Fecha_Vencimiento", "Dias_Para_Vencer", "Nivel_Riesgo", "Grupo", "Producto", "Marca",
    "Modalidad", "Fabricantes", "Importadores"
]


def buscar_portafolio_por_titular(palabras, solo_vigentes=False, umbral_urgente=90, umbral_proximo=180, avisar=None):
    """
    Trae todos los registros cuyo titular contiene cada palabra clave.
    Devuelve (lista_de_dicts_portafolio, lista_de_dicts_titulares_encontrados).
    """
    hoy = datetime.date.today()
    filas, titulares = [], []
    for idx, palabra in enumerate(palabras, start=1):
        p = str(palabra).strip().upper()
        if len(p) < 3:
            continue
        if avisar:
            avisar(f"Buscando titular '{p}' ({idx}/{len(palabras)})…")
        where = f"upper(titular) like {_sql_literal('%' + p + '%')}"
        grupos = _agrupar_registros_invima(
            [_normalizar_registro_invima(r) for r in _consultar_socrata(URL_DATOS_INVIMA_PRINCIPAL, where)],
            "Listado DM y otras tecnologías"
        )
        conteo = {}
        for g in grupos:
            alerta, dias = _clasificar_vigencia(g["estado"], g["vencimiento"], hoy, umbral_urgente, umbral_proximo)
            es_vigente = alerta.startswith(("🟢", "🟠", "🟡"))
            conteo.setdefault(g["titular"], {"total": 0, "vigentes": 0})
            conteo[g["titular"]]["total"] += 1
            conteo[g["titular"]]["vigentes"] += 1 if es_vigente else 0
            if solo_vigentes and not es_vigente:
                continue
            filas.append({
                "Busqueda": palabra, "Titular_INVIMA": g["titular"], "Registro_INVIMA": g["registro"],
                "Expediente": g["expediente"], "Alerta": alerta, "Estado_INVIMA": g["estado"],
                "Fecha_Vencimiento": g["vencimiento"], "Dias_Para_Vencer": dias,
                "Nivel_Riesgo": g["riesgo"], "Grupo": g["grupo"], "Producto": g["producto"],
                "Marca": g["marca"], "Modalidad": g["modalidad"],
                "Fabricantes": "; ".join(sorted(g["fabricantes"])),
                "Importadores": "; ".join(sorted(g["importadores"])),
            })
        if not conteo:
            titulares.append({"Busqueda": palabra, "Titular_INVIMA": "(sin coincidencias)",
                              "Registros": 0, "Vigentes": 0})
        for nombre, c in sorted(conteo.items()):
            titulares.append({"Busqueda": palabra, "Titular_INVIMA": nombre,
                              "Registros": c["total"], "Vigentes": c["vigentes"]})
    return filas, titulares


def _excel_validacion_rs(hojas):
    """hojas: dict nombre -> DataFrame. Devuelve bytes de un .xlsx con colores en 'Alerta'."""
    from openpyxl.styles import PatternFill, Font, Alignment
    from openpyxl.utils import get_column_letter
    colores = {"🟢": "C6EFCE", "🟡": "FFF2CC", "🟠": "FCE4D6", "🔴": "F8CBAD", "⚪": "E7E6E6", "🔵": "DDEBF7"}
    salida = io.BytesIO()
    with pd.ExcelWriter(salida, engine="openpyxl") as writer:
        for nombre, df in hojas.items():
            df.to_excel(writer, index=False, sheet_name=nombre[:31])
            ws = writer.sheets[nombre[:31]]
            ws.freeze_panes = "A2"
            for celda in ws[1]:
                celda.font = Font(bold=True, color="FFFFFF")
                celda.fill = PatternFill("solid", fgColor="0B1D3A")
                celda.alignment = Alignment(vertical="center", wrap_text=True)
            for i, col in enumerate(df.columns, start=1):
                largo = max([len(str(col))] + [len(str(v)) for v in df[col].head(200).tolist()])
                ws.column_dimensions[get_column_letter(i)].width = min(max(12, largo + 2), 60)
            if "Alerta" in df.columns:
                col_alerta = list(df.columns).index("Alerta") + 1
                for fila in range(2, len(df) + 2):
                    celda = ws.cell(row=fila, column=col_alerta)
                    emoji = str(celda.value or "")[:1]
                    if emoji in colores:
                        celda.fill = PatternFill("solid", fgColor=colores[emoji])
    return salida.getvalue()


def _detectar_columna_rs(df, claves_substring=(), claves_exactas=()):
    for c in df.columns:
        n = unicodedata.normalize("NFKD", str(c).lower())
        n = "".join(ch for ch in n if not unicodedata.combining(ch)).strip().replace("_", " ")
        if n in claves_exactas or any(k in n for k in claves_substring):
            return c
    return None


# ==========================================================
# LECTURA DE RESOLUCIONES Y CONSULTAS EN LÍNEA DE REGISTROS SANITARIOS
# ----------------------------------------------------------
# Dos tipos de documento:
#   1) Resolución del INVIMA (PDF): trae encabezado en campos fijos y, en
#      OBSERVACIONES, la tabla "CÓDIGO O MODELO | DESCRIPCIÓN" de lo que ampara.
#   2) Consulta en línea (PDF impreso de la consulta pública): refleja el
#      estado ACTUAL del registro (ya con las modificaciones), pero la lista
#      de referencias sale como texto corrido, sin columnas.
# Se lee primero de forma local (gratis y rápida) y solo se usa Gemini cuando
# hace falta: pareo del texto corrido, tablas no estándar o PDFs escaneados.
# ==========================================================
_MESES_ES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12
}


def _unir_caracteres_sueltos(texto):
    """En la consulta impresa, algunos campos (expediente, registro, fechas) salen un
    carácter por línea. Esta función une esas rachas en una sola línea."""
    salida, racha = [], []
    for linea in texto.split("\n"):
        if len(linea.strip()) == 1:
            racha.append(linea.strip())
        else:
            if racha:
                salida.append("".join(racha))
                racha = []
            salida.append(linea)
    if racha:
        salida.append("".join(racha))
    return "\n".join(salida)


def _norm_espacios(t):
    return re.sub(r"\s+", " ", str(t or "")).strip()


def _clave_referencia(t):
    """Clave para comparar referencias: mayúsculas, sin tildes y sin espacios/puntuación sobrantes."""
    t = unicodedata.normalize("NFKD", str(t or "").upper())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]", "", t)


def _extraer_texto_paginas(reader, layout=False):
    paginas = []
    for pg in reader.pages:
        try:
            if layout:
                paginas.append(pg.extract_text(extraction_mode="layout") or "")
            else:
                paginas.append(pg.extract_text() or "")
        except Exception:
            paginas.append("")
    return paginas


def _tipo_documento_registro(texto):
    t = texto.upper()
    if "CONSULTAS PUBLICAS" in t.replace("Ú", "U") or "DATOS GENERALES DEL PRODUCTO" in t:
        return "Consulta en línea"
    if "RESOLUCI" in t and ("REGISTRO SANITARIO" in t):
        return "Resolución"
    return "No reconocido"


def _parsear_fecha_resolucion(texto):
    m = re.search(r"RESOLUCI[ÓO]N\s*(?:No\.?|N[°º]\.?)?\s*(\d{6,12})\s*DE\s*(\d{1,2})\s*de\s*([A-Za-zñÑ]+)\s*de\s*(\d{4})",
                  texto, re.IGNORECASE)
    if not m:
        return "", ""
    numero, dia, mes, anio = m.groups()
    mes_n = _MESES_ES.get(mes.lower())
    if not mes_n:
        return numero, ""
    try:
        return numero, datetime.date(int(anio), mes_n, int(dia)).isoformat()
    except Exception:
        return numero, ""


def _campo_resolucion(texto, etiqueta_regex):
    m = re.search(etiqueta_regex + r"\s*:?\s*(.+)", texto, re.IGNORECASE)
    return _norm_espacios(m.group(1)) if m else ""


def _encabezado_resolucion(texto_plano):
    numero, fecha = _parsear_fecha_resolucion(texto_plano)
    reg_txt = _campo_resolucion(texto_plano, r"REGISTRO\s+SANITARIO\s+N[O°º]\.?")
    clave, _ = _parsear_registro_sanitario(reg_txt or texto_plano)
    m_exp = re.search(r"EXPEDIENTE\s+N[O°º]\.?\s*:?\s*(\d{5,9})", texto_plano, re.IGNORECASE)
    m_tram = re.search(r"Por\s+la\s+cual\s+(?:se\s+)?(.+)", texto_plano, re.IGNORECASE)
    titular = _campo_resolucion(texto_plano, r"TITULAR\(ES\)")
    titular = re.split(r"\s+CON\s+DOMICILIO", titular, flags=re.IGNORECASE)[0]
    return {
        "resolucion_no": numero,
        "fecha_resolucion": fecha,
        "registro_texto": reg_txt,
        "clave": clave,
        "expediente": m_exp.group(1) if m_exp else "",
        "tramite": _norm_espacios(m_tram.group(1)) if m_tram else "",
        "titular": titular,
        "modalidad": _campo_resolucion(texto_plano, r"TIPO\s+DE\s+REGISTRO"),
        "fabricantes": _fabricantes_de_resolucion(texto_plano),
        "producto": _campo_resolucion(texto_plano, r"PRODUCTO"),
        "marca": _campo_resolucion(texto_plano, r"MARCA"),
        "riesgo": _campo_resolucion(texto_plano, r"RIESGO"),
        "estado": "",
        "vencimiento": "",
    }


_RE_ENCABEZADO_TABLA_REF = re.compile(
    r"(C[ÓÒO]DIGO|REFERENCIA|MODELO|CAT[ÁA]LOGO).*(DESCRIP)", re.IGNORECASE)
_RE_FIN_TABLA = re.compile(
    r"^\s*(VIDA\s+UTIL|EXPEDIENTE|RADICACI|FECHA\s+DE|ART[IÍ]CULO|PRESENTACI[ÓO]N|USOS|MARCA|RIESGO|"
    r"TITULAR|FABRICANTE|IMPORTADOR|ACONDICIONADOR|SISTEMAS|SUBSISTEMAS|EQUIPO\s+BIOMEDICO|TIPO\s+DE\s+REGISTRO)\b",
    re.IGNORECASE)


def _extraer_referencias_layout(paginas_layout):
    """Lee la tabla 'CÓDIGO O MODELO | DESCRIPCIÓN' de una resolución usando el texto en modo
    'layout' (conserva las columnas). Devuelve lista de (codigo, descripcion). Vacía si no halla tabla."""
    filas = []
    en_tabla = False
    pos_desc = None
    for idx_pagina, texto_pagina in enumerate(paginas_layout):
        lineas = texto_pagina.split("\n")
        inicio = 0
        if idx_pagina > 0:
            # saltar el membrete repetido en cada página (termina en 'ley 962 de 2005')
            for i, l in enumerate(lineas[:20]):
                if re.search(r"ley\s*962\s*de\s*2005", l, re.IGNORECASE):
                    inicio = i + 1
                    break
        for linea in lineas[inicio:]:
            if not linea.strip():
                continue
            if re.search(r"P[áa]gina\s+\d+\s+de\s+\d+", linea, re.IGNORECASE):
                continue
            if _RE_ENCABEZADO_TABLA_REF.search(linea):
                m = re.search(r"DESCRIP", linea, re.IGNORECASE)
                pos_desc = m.start()
                en_tabla = True
                continue
            if not en_tabla:
                continue
            if _RE_FIN_TABLA.match(linea):
                en_tabla = False
                continue
            corte = max(pos_desc - 4, 0)
            izq = _norm_espacios(linea[:corte])
            der = _norm_espacios(linea[corte:])
            if not izq and not der:
                continue
            if izq and der:
                filas.append([izq, der])
            elif izq:
                # línea sin descripción: continuación del código anterior si ese ya tenía descripción
                if filas and filas[-1][1]:
                    filas[-1][0] = _norm_espacios(filas[-1][0] + " " + izq)
                else:
                    filas.append([izq, ""])
            else:
                if filas:
                    filas[-1][1] = _norm_espacios(filas[-1][1] + " " + der)
    return [(c, d) for c, d in filas if c]


def _bloque_observaciones_consulta(texto_unido):
    m = re.search(r"Observaciones\s*\n(.*?)\n\s*Marcas\b", texto_unido, re.DOTALL)
    if not m:
        m = re.search(r"Observaciones\s*\n(.*?)\n\s*Datos\s+de\s+Inter", texto_unido, re.DOTALL)
    return _norm_espacios(m.group(1)) if m else ""


def _encabezado_consulta(texto_plano):
    unido = _unir_caracteres_sueltos(texto_plano)
    clave, _ = _parsear_registro_sanitario(unido)
    m_exp = re.search(r"Expediente\s*Sanitario\s*\n?\s*(\d{5,9})", unido)
    m_venc = re.search(r"Vencimiento\s*\n?\s*(\d{4})/(\d{2})/(\d{2})", unido)
    m_estado = re.search(r"Estado\s*Registro\s*([A-Za-zÁÉÍÓÚáéíóú]+)", unido)
    m_prod = re.search(r"Nombre\s*producto\s+(.+)", unido)
    m_marca = re.search(r"Marcas\s+(.+)", unido)
    m_riesgo = re.search(r"Riesgo\s+(I{1,3}[abAB]?|IV)\b", unido)
    m_modal = re.search(r"Modalidad\s*([A-Za-zÁÉÍÓÚ ,]+?)\s*Estado\s*Registro", unido)
    estado = m_estado.group(1) if m_estado else ""
    estado = re.sub(r"(?i)^(vigente|vencido|cancelado)(.*)$", lambda m: m.group(1).capitalize(), estado)
    return {
        "resolucion_no": "", "fecha_resolucion": "", "tramite": "",
        "registro_texto": ("INVIMA " + clave) if clave else "",
        "clave": clave,
        "expediente": m_exp.group(1) if m_exp else "",
        "titular": "",
        "producto": _norm_espacios(m_prod.group(1)) if m_prod else "",
        "marca": _norm_espacios(m_marca.group(1)) if m_marca else "",
        "riesgo": m_riesgo.group(1).upper() if m_riesgo else "",
        "estado": estado,
        "vencimiento": f"{m_venc.group(1)}-{m_venc.group(2)}-{m_venc.group(3)}" if m_venc else "",
        "modalidad": _modalidad_desde_texto_pegado(m_modal.group(1)) if m_modal else "",
    }, _bloque_observaciones_consulta(unido)


# ----------------------------------------------------------
# Tabla "Roles por Producto" de la consulta en línea (rol, nombre, dirección, país…)
# El PDF de la consulta parte las celdas por el ancho de la columna (a veces a mitad de palabra:
# "AUDITDAT / A A/S", "DINAMARC / A"), así que se leen por columnas (modo layout) y se rearman.
# ----------------------------------------------------------
_PAISES_ES = [
    "ALEMANIA", "ARABIA SAUDITA", "ARGENTINA", "AUSTRALIA", "AUSTRIA", "BELGICA", "BOLIVIA", "BRASIL", "BULGARIA",
    "CANADA", "CHILE", "CHINA", "CHIPRE", "COLOMBIA", "COREA", "COREA DEL SUR", "REPUBLICA DE COREA", "COSTA RICA",
    "CROACIA", "CUBA", "DINAMARCA", "ECUADOR", "EGIPTO", "EL SALVADOR", "EMIRATOS ARABES UNIDOS", "ESLOVAQUIA",
    "ESLOVENIA", "ESPAÑA", "ESTADOS UNIDOS", "ESTADOS UNIDOS DE AMERICA", "ESTONIA", "FILIPINAS", "FINLANDIA", "FRANCIA",
    "GRECIA", "GUATEMALA", "HOLANDA", "PAISES BAJOS", "HONDURAS", "HONG KONG", "HUNGRIA", "INDIA", "INDONESIA", "IRAN",
    "IRLANDA", "ISLANDIA", "ISRAEL", "ITALIA", "JAPON", "JORDANIA", "LETONIA", "LITUANIA", "LUXEMBURGO", "MALASIA",
    "MALTA", "MARRUECOS", "MEXICO", "NICARAGUA", "NORUEGA", "NUEVA ZELANDA", "PAKISTAN", "PANAMA", "PARAGUAY", "PERU",
    "POLONIA", "PORTUGAL", "PUERTO RICO", "REINO UNIDO", "GRAN BRETAÑA", "REPUBLICA CHECA", "REPUBLICA DOMINICANA",
    "RUMANIA", "RUSIA", "SERBIA", "SINGAPUR", "SIRIA", "SUDAFRICA", "SUECIA", "SUIZA", "TAILANDIA", "TAIWAN",
    "TURQUIA", "UCRANIA", "URUGUAY", "VENEZUELA", "VIETNAM",
]
_ROLES_PRODUCTO = [
    "FABRICANTE", "IMPORTADOR", "TITULAR", "ACONDICIONADOR", "ENVASADOR", "COMERCIALIZADOR", "DISTRIBUIDOR",
    "ENSAMBLADOR", "EXPORTADOR", "REPRESENTANTE LEGAL", "ALMACENADOR", "REEMPACADOR", "MAQUILADOR",
]
_SUFIJOS_EMPRESA = {"SAS", "S.A.S", "S.A.S.", "SA", "S.A", "S.A.", "LTDA", "LTDA.", "LTD", "LTD.", "LIMITED", "INC", "INC.",
                    "GMBH", "CO", "CO.", "CORP", "CORP.", "AG", "BV", "B.V.", "AB", "A/S", "SRL", "S.R.L.", "SPA", "S.P.A.",
                    "LLC", "PLC", "OY", "KG", "KK", "SL", "S.L.", "SARL", "NV", "PTE", "PVT", "LLP", "CIA", "Y", "E", "&", "DE"}
_PALABRAS_COMPLETAS = {"COLOMBIA", "MEDICAL", "COMPANY", "SYSTEMS", "DEVICES", "TECHNOLOGY", "INDUSTRIES",
                       "HEALTHCARE", "INTERNATIONAL", "CORPORATION", "SCIENTIFIC", "PHARMA", "BIOMEDICAL"}


def _squash_texto(t):
    t = unicodedata.normalize("NFKD", str(t or "").upper())
    return re.sub(r"[^A-Z0-9]", "", "".join(ch for ch in t if not unicodedata.combining(ch)))


def _unir_trozos_celda(trozos, ancho):
    """Une las líneas de una celda partida por el ancho de la columna. Si la línea llena el ancho, se asume que
    la palabra se cortó (se pega sin espacio), salvo que lo siguiente sea un sufijo de empresa o lo anterior una palabra completa."""
    trozos = [t.strip() for t in trozos if t and t.strip()]
    if not trozos:
        return ""
    salida = trozos[0]
    for ant, sig in zip(trozos, trozos[1:]):
        primero = sig.split()[0].upper()
        ultima = ant.split()[-1].upper()
        if len(ant) >= ancho and primero not in _SUFIJOS_EMPRESA and ultima not in _PALABRAS_COMPLETAS:
            salida += sig
        else:
            salida += " " + sig
    return salida


def _roles_desde_consulta(paginas_layout):
    """Devuelve una lista de dicts {rol, nombre, direccion, pais, depto, ciudad} de la tabla 'Roles por Producto'."""
    lineas = []
    for p in paginas_layout:
        lineas += str(p).split("\n")
    i0 = next((i for i, l in enumerate(lineas) if re.search(r"Roles\s*por\s*Producto", l)), None)
    if i0 is None:
        return []
    fin = next((i for i in range(i0 + 1, len(lineas)) if re.search(r"Im\s*prim\s*ir", lineas[i])), len(lineas))
    bloque = [l.rstrip() for l in lineas[i0 + 1:fin]
              if "://" not in l and not re.search(r"Sistema\s*d\s*e\s*Tramites", l)]
    h = next((i for i, l in enumerate(bloque) if re.search(r"Direcci", l)), None)
    if h is None:
        return []
    # bloque del encabezado: desde la primera línea con texto antes de 'Direccion' hasta la línea en blanco siguiente
    ini = h
    while ini > 0 and bloque[ini - 1].strip():
        ini -= 1
    fin_h = h
    while fin_h + 1 < len(bloque) and bloque[fin_h + 1].strip():
        fin_h += 1
    encab = bloque[ini:fin_h + 1]
    patrones = [("rol", r"\bRol\b"), ("nombre", r"Nom"), ("direccion", r"Direcci"), ("pais", r"Pa[ií]s"),
                ("depto", r"Depto"), ("ciudad", r"Ciudad"), ("email", r"Em\s*ail")]
    inicios = {}
    for nombre_c, pat in patrones:
        pos = [m.start() for l in encab for m in [re.search(pat, l)] if m]
        if pos:
            inicios[nombre_c] = min(pos)
    if not {"rol", "nombre", "direccion", "pais"} <= set(inicios):
        return []
    orden = sorted(inicios.items(), key=lambda kv: kv[1])
    limites = [(n, max(0, p - 2), (orden[k + 1][1] - 2) if k + 1 < len(orden) else 10 ** 6) for k, (n, p) in enumerate(orden)]
    datos = bloque[fin_h + 1:]
    grupos, actual = [], []
    for l in datos:
        if l.strip():
            actual.append(l)
        elif actual:
            grupos.append(actual)
            actual = []
    if actual:
        grupos.append(actual)
    filas = []
    for g in grupos:
        celdas = {n: [] for n, _, _ in limites}
        for l in g:
            for n, a, b in limites:
                trozo = l[a:b].strip()
                if trozo:
                    celdas[n].append(trozo)
        if not celdas["rol"] and not celdas["nombre"]:
            continue
        filas.append(celdas)
    if not filas:
        return []
    anchos = {n: max([len(t) for f in filas for t in f[n]] or [0]) for n, _, _ in limites}
    roles = []
    for f in filas:
        rol_sq = _squash_texto("".join(f["rol"]))
        rol = next((r for r in _ROLES_PRODUCTO if _squash_texto(r) == rol_sq), None) \
            or _unir_trozos_celda(f["rol"], anchos["rol"]).upper()
        pais_sq = _squash_texto("".join(f["pais"]))
        pais = next((p for p in _PAISES_ES if _squash_texto(p) == pais_sq), None) \
            or _unir_trozos_celda(f["pais"], anchos["pais"]).upper()
        roles.append({
            "rol": rol,
            "nombre": _unir_trozos_celda(f["nombre"], anchos["nombre"]).upper(),
            "direccion": _unir_trozos_celda(f["direccion"], anchos["direccion"]),
            "pais": pais,
            "depto": _unir_trozos_celda(f.get("depto", []), anchos.get("depto", 0)).upper(),
            "ciudad": _unir_trozos_celda(f.get("ciudad", []), anchos.get("ciudad", 0)).upper(),
        })
    return roles


_MODALIDAD_VERBOS = ["IMPORTAR", "FABRICAR", "ENVASAR", "ENSAMBLAR", "EXPORTAR", "VENDER", "ACONDICIONAR", "ALMACENAR",
                     "COMERCIALIZAR", "DISTRIBUIR", "REEMPACAR", "MAQUILAR", "ELABORAR"]


def _modalidad_desde_texto_pegado(txt):
    """'IMPORTARYVENDER' -> 'IMPORTAR Y VENDER' (la consulta en línea pierde los espacios de ese campo)."""
    sq = _squash_texto(txt)
    verbos = re.findall("|".join(_MODALIDAD_VERBOS), sq)
    if not verbos:
        return ""
    if len(verbos) == 1:
        return verbos[0]
    return ", ".join(verbos[:-1]) + " Y " + verbos[-1]



def _trocear_texto(texto, tam=5000, solape=300):
    texto = texto.strip()
    if len(texto) <= tam:
        return [texto] if texto else []
    trozos, i = [], 0
    while i < len(texto):
        fin = min(i + tam, len(texto))
        if fin < len(texto):
            corte = texto.rfind(" ", i + tam - 400, fin)
            fin = corte if corte > i else fin
        trozos.append(texto[i:fin])
        if fin >= len(texto):
            break
        i = max(fin - solape, i + 1)
    return trozos


def _parsear_jsonl_tolerante(texto):
    """Cada línea es un objeto JSON. Ignora las líneas rotas (p. ej. la última si se cortó)."""
    objetos = []
    for linea in str(texto or "").splitlines():
        linea = linea.strip().strip(",")
        if linea.startswith("```") or not linea.startswith("{"):
            continue
        try:
            objetos.append(json.loads(linea))
        except Exception:
            continue
    return objetos


_PROMPT_PARES_REFERENCIAS = (
    "Eres un extractor de datos de registros sanitarios de dispositivos médicos del INVIMA (Colombia). "
    "Recibirás el texto de la sección OBSERVACIONES, que lista las referencias que ampara el registro. "
    "Cada elemento es un par: CÓDIGO O MODELO (referencia) y su DESCRIPCIÓN. El texto puede venir corrido, "
    "sin separadores entre pares; usa el sentido común (la descripción suele repetir o ampliar el nombre del "
    "código) para decidir dónde termina un par y empieza el siguiente. Reglas: (1) conserva el texto EXACTO, "
    "sin traducir, corregir ni inventar; (2) ignora la frase introductoria ('EL PRESENTE REGISTRO SANITARIO "
    "AMPARA...') y el encabezado 'CÓDIGO O MODELO / DESCRIPCIÓN'; (3) si un código no tiene descripción, deja "
    "d vacío; (4) si el texto empieza o termina cortado a mitad de un par, omite ese par incompleto; "
    "(5) responde SOLO con líneas JSON, una por par, con este formato exacto: "
    "{\"c\": \"codigo o modelo\", \"d\": \"descripcion\"} — sin texto adicional, sin ```."
)


def _gemini_pares_desde_texto(texto_bloque, avisar=None, ejemplos=None):
    """Separa en pares (código, descripción) un texto corrido. Devuelve (pares, advertencia)."""
    pares, vistos = [], set()
    trozos = _trocear_texto(texto_bloque)
    texto_ejemplos = ""
    if ejemplos:
        texto_ejemplos = (
            "Ejemplos de pares de este mismo registro tomados de resoluciones anteriores (SOLO para que veas cómo "
            "se escriben; el resultado debe salir ÚNICAMENTE del texto dado, que puede traer referencias nuevas, "
            "cambiadas o menos que las del ejemplo):\n"
            + "\n".join(f"- c: {c} | d: {d}" for c, d in ejemplos[:15]) + "\n\n"
        )
    for n, trozo in enumerate(trozos, start=1):
        if avisar:
            avisar(f"Separando referencias con IA ({n}/{len(trozos)})…")
        respuesta = _llamar_gemini_api(
            _PROMPT_PARES_REFERENCIAS,
            [{"role": "user", "content": texto_ejemplos + "Texto:\n" + trozo}],
            max_tokens=8000, timeout=90
        )
        for o in _parsear_jsonl_tolerante(respuesta):
            c, d = _norm_espacios(o.get("c")), _norm_espacios(o.get("d"))
            if not c:
                continue
            k = (_clave_referencia(c), _clave_referencia(d))
            if k in vistos:
                continue
            vistos.add(k)
            pares.append((c, d))
        if n < len(trozos):
            time.sleep(3.5)
    return pares


_PROMPT_LECTURA_PDF_REGISTRO = (
    "Eres un extractor de datos de documentos del INVIMA (Colombia) sobre registros sanitarios de dispositivos "
    "médicos. Recibirás algunas páginas de una resolución escaneada o de difícil lectura. Responde SOLO con líneas "
    "JSON (una por línea, sin ``` ni texto extra). Si en estas páginas aparece el encabezado, emite UNA línea: "
    "{\"tipo\":\"encabezado\",\"resolucion_no\":\"\",\"fecha\":\"AAAA-MM-DD\",\"registro\":\"INVIMA 2018DM-0018225\","
    "\"expediente\":\"\",\"tramite\":\"\",\"titular\":\"\",\"producto\":\"\",\"marca\":\"\",\"riesgo\":\"\"} "
    "(deja \"\" lo que no aparezca). Luego emite UNA línea por cada referencia de la tabla 'CÓDIGO O MODELO / "
    "DESCRIPCIÓN' (o lista de referencias/modelos/accesorios que ampara el registro): "
    "{\"tipo\":\"ref\",\"c\":\"codigo o modelo\",\"d\":\"descripcion\"}. Conserva el texto EXACTO; no inventes; "
    "si una celda ocupa varias líneas, únelas en una sola; si no hay descripción, d es \"\"."
)


def _gemini_leer_pdf_registro(pdf_bytes, paginas_por_lote=2, avisar=None):
    """Para PDFs escaneados: manda las páginas por lotes a Gemini. Devuelve (encabezado_dict, pares)."""
    lector = PdfReader(io.BytesIO(pdf_bytes))
    total = len(lector.pages)
    encabezado, pares, vistos = {}, [], set()
    lotes = list(range(0, total, paginas_por_lote))
    for n, ini in enumerate(lotes, start=1):
        if avisar:
            avisar(f"Leyendo páginas {ini + 1}-{min(ini + paginas_por_lote, total)} de {total} con IA…")
        escritor = PdfWriter()
        for i in range(ini, min(ini + paginas_por_lote, total)):
            escritor.add_page(lector.pages[i])
        buf = io.BytesIO()
        escritor.write(buf)
        respuesta = _llamar_gemini_api(
            _PROMPT_LECTURA_PDF_REGISTRO,
            [{"role": "user", "content": "Extrae los datos de estas páginas."}],
            max_tokens=8000, pdf_bytes=buf.getvalue(), timeout=120
        )
        for o in _parsear_jsonl_tolerante(respuesta):
            if o.get("tipo") == "encabezado" and not encabezado:
                encabezado = o
            elif o.get("tipo") == "ref":
                c, d = _norm_espacios(o.get("c")), _norm_espacios(o.get("d"))
                k = (_clave_referencia(c), _clave_referencia(d))
                if c and k not in vistos:
                    vistos.add(k)
                    pares.append((c, d))
        if n < len(lotes):
            time.sleep(3.5)
    return encabezado, pares


def es_consulta_en_linea(pdf_bytes):
    """Chequeo rápido (primera página) para leer primero las resoluciones y después las consultas."""
    try:
        t = PdfReader(io.BytesIO(pdf_bytes)).pages[0].extract_text() or ""
        return _tipo_documento_registro(t) == "Consulta en línea"
    except Exception:
        return False


def leer_documento_registro(nombre, pdf_bytes, avisar=None, docs_previos=None):
    """Lee UN pdf (resolución o consulta en línea). Devuelve un dict con encabezado + referencias."""
    doc = {
        "archivo": nombre, "tipo": "No reconocido", "clave": None, "registro_texto": "", "expediente": "",
        "resolucion_no": "", "fecha_resolucion": "", "tramite": "", "titular": "", "producto": "",
        "marca": "", "riesgo": "", "estado": "", "vencimiento": "", "modalidad": "", "fabricantes": [],
        "roles": [], "referencias": [], "formato": "", "advertencias": [], "texto_observaciones": "",
    }
    try:
        lector = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as e:
        doc["advertencias"].append(f"No se pudo abrir el PDF: {e}")
        return doc

    paginas = _extraer_texto_paginas(lector, layout=False)
    texto = "\n".join(paginas)
    escaneado = len(texto.strip()) < 200 or not _texto_pdf_es_confiable(texto)

    if escaneado:
        doc["tipo"] = "Resolución (escaneada)"
        try:
            enc, pares = _gemini_leer_pdf_registro(pdf_bytes, avisar=avisar)
        except Exception as e:
            doc["advertencias"].append(f"PDF escaneado y no se pudo leer con IA: {e}")
            return doc
        clave, _ = _parsear_registro_sanitario(enc.get("registro") or "")
        doc.update({
            "clave": clave, "registro_texto": enc.get("registro", ""), "expediente": _limpiar_expediente(enc.get("expediente")),
            "resolucion_no": enc.get("resolucion_no", ""), "fecha_resolucion": enc.get("fecha", ""),
            "tramite": enc.get("tramite", ""), "titular": enc.get("titular", ""), "producto": enc.get("producto", ""),
            "marca": enc.get("marca", ""), "riesgo": enc.get("riesgo", ""),
            "referencias": pares, "formato": "IA sobre PDF escaneado (revisar)",
        })
        if not clave:
            clave2, _ = _parsear_registro_sanitario(nombre)
            doc["clave"] = clave2
            if clave2:
                doc["advertencias"].append("El registro se tomó del nombre del archivo.")
        if not pares:
            doc["advertencias"].append("No se encontraron referencias en el documento.")
        return doc

    tipo = _tipo_documento_registro(texto)
    doc["tipo"] = tipo
    if tipo == "Consulta en línea":
        enc, bloque = _encabezado_consulta(texto)
        doc.update({k: v for k, v in enc.items()})
        doc["texto_observaciones"] = bloque
        try:
            doc["roles"] = _roles_desde_consulta(_extraer_texto_paginas(lector, layout=True))
        except Exception:
            doc["roles"] = []
        doc["fabricantes"] = [(r["nombre"], r["pais"]) for r in doc["roles"] if r["rol"] == "FABRICANTE" and r["nombre"]]
        doc["titular"] = next((r["nombre"] for r in doc["roles"] if r["rol"] == "TITULAR"), "") or doc.get("titular", "")
        if not doc["roles"]:
            doc["advertencias"].append("No pude leer la tabla 'Roles por Producto' (fabricante y país); complétalos a mano.")
        if not bloque:
            doc["advertencias"].append("No se encontró la sección 'Observaciones' con las referencias.")
        else:
            try:
                ejemplos = []
                for dp in (docs_previos or []):
                    if dp.get("clave") and dp.get("clave") == doc["clave"] and dp["tipo"] != "Consulta en línea":
                        ejemplos.extend(dp["referencias"])
                pares = _gemini_pares_desde_texto(bloque, avisar=avisar, ejemplos=ejemplos)
                doc["referencias"] = pares
                doc["formato"] = "Texto corrido separado con IA (revisar)"
            except Exception as e:
                doc["referencias"] = [(bloque, "")]
                doc["formato"] = "Sin separar (IA no disponible)"
                doc["advertencias"].append(
                    f"No se pudo separar el texto con IA ({e}). Quedó todo el texto en una sola fila para que lo revises."
                )
    elif tipo == "Resolución":
        doc.update(_encabezado_resolucion(texto))
        try:
            paginas_layout = _extraer_texto_paginas(lector, layout=True)
            pares = _extraer_referencias_layout(paginas_layout)
        except Exception:
            pares = []
        if pares:
            doc["referencias"] = pares
            doc["formato"] = "Tabla de la resolución"
        else:
            # Tabla no estándar: se manda la sección OBSERVACIONES (o todo el texto) a la IA.
            m = re.search(r"OBSERVACIONES\s*:?(.*?)(?:VIDA\s+UTIL\s*:|EXPEDIENTE\s+N[O°º]|$)", texto, re.DOTALL | re.IGNORECASE)
            bloque = _norm_espacios(m.group(1)) if m else ""
            doc["texto_observaciones"] = bloque
            if bloque:
                try:
                    doc["referencias"] = _gemini_pares_desde_texto(bloque, avisar=avisar)
                    doc["formato"] = "Texto separado con IA (revisar)"
                except Exception as e:
                    doc["advertencias"].append(f"No se pudo leer la lista de referencias con IA: {e}")
            if not doc["referencias"]:
                doc["advertencias"].append(
                    "No se halló una lista de referencias en esta resolución (puede ser una resolución que no las trae, "
                    "como una renovación o un cambio de titular)."
                )
    else:
        doc["advertencias"].append("No parece una resolución ni una consulta en línea del INVIMA.")

    if not doc["clave"]:
        clave2, _ = _parsear_registro_sanitario(nombre)
        if clave2:
            doc["clave"] = clave2
            doc["advertencias"].append("El registro se tomó del nombre del archivo.")
        else:
            doc["advertencias"].append("No se pudo identificar el número de registro sanitario del documento.")
    return doc


def construir_consolidado_referencias(registros_df, docs, validacion_df=None):
    """
    registros_df: DataFrame con Cliente, Registro_Sanitario, Expediente (lista del cliente).
    docs: lista de dicts devueltos por leer_documento_registro.
    validacion_df: (opcional) resultado de validar_registros_invima para traer titular/estado.
    Devuelve (df_consolidado, df_control, dict_hojas_por_archivo).
    """
    # Índice de la lista de clientes por clave
    lista = {}
    if registros_df is not None and not registros_df.empty:
        for _, f in registros_df.iterrows():
            clave, _ = _parsear_registro_sanitario(f.get("Registro_Sanitario", ""))
            exp = _limpiar_expediente(f.get("Expediente", ""))
            k = clave or ("EXP" + exp if exp else None)
            if k:
                lista[k] = {"Cliente": f.get("Cliente", ""), "Registro": f.get("Registro_Sanitario", ""), "Expediente": exp}
    val_por_clave = {}
    if validacion_df is not None and not validacion_df.empty:
        for _, f in validacion_df.iterrows():
            clave, _ = _parsear_registro_sanitario(f.get("Registro_INVIMA") or f.get("Registro_Consultado"))
            if clave:
                val_por_clave[clave] = f

    # Si un documento no trae clave pero sí expediente que coincide con la lista, se usa ese registro.
    por_exp = {v["Expediente"]: k for k, v in lista.items() if v["Expediente"] and not k.startswith("EXP")}
    for d in docs:
        if not d.get("clave") and d.get("expediente") in por_exp:
            d["clave"] = por_exp[d["expediente"]]

    claves = list(dict.fromkeys([d["clave"] for d in docs if d.get("clave")] + [k for k in lista if not k.startswith("EXP")]))
    filas, control, hojas = [], [], {}
    usados = set()

    for clave in claves:
        docs_reg = [d for d in docs if d.get("clave") == clave]
        info = lista.get(clave, {})
        val = val_por_clave.get(clave)
        consultas = [d for d in docs_reg if d["tipo"] == "Consulta en línea"]
        resoluciones = sorted([d for d in docs_reg if d["tipo"] != "Consulta en línea"],
                              key=lambda d: (d.get("fecha_resolucion") or "", d.get("resolucion_no") or ""))
        consulta = consultas[-1] if consultas else None
        cliente = info.get("Cliente", "") or ""
        exp = info.get("Expediente", "") or next((d["expediente"] for d in docs_reg if d.get("expediente")), "")
        titular = (val["Titular_INVIMA"] if val is not None else "") or next((d["titular"] for d in docs_reg if d.get("titular")), "")
        producto = next((d["producto"] for d in ([consulta] if consulta else []) + resoluciones[::-1] if d and d.get("producto")), "")
        marca = next((d["marca"] for d in ([consulta] if consulta else []) + resoluciones[::-1] if d and d.get("marca")), "")
        estado = (consulta["estado"] if consulta else "") or (val["Estado_INVIMA"] if val is not None else "")
        venc = (consulta["vencimiento"] if consulta else "") or (val["Fecha_Vencimiento"] if val is not None else "")
        reg_txt = "INVIMA " + clave

        if not docs_reg:
            control.append({"Cliente": cliente, "Registro_Sanitario": reg_txt, "Expediente": exp,
                            "Documentos": 0, "Consulta_en_linea": "No", "Resoluciones": 0, "Referencias": 0,
                            "Situacion": "⚠️ Sin documentos: sube las resoluciones o la consulta en línea"})
            continue

        # Referencias consolidadas (por clave de referencia)
        consolidado = {}
        orden = ([("Resolución", r) for r in resoluciones] + ([("Consulta en línea", consulta)] if consulta else []))
        for _, d in orden:
            etiqueta = (f"Res. {d['resolucion_no']}" if d["tipo"] != "Consulta en línea" and d.get("resolucion_no")
                        else ("Consulta en línea" if d["tipo"] == "Consulta en línea" else d["archivo"]))
            for cod, desc in d["referencias"]:
                k = _clave_referencia(cod)
                if not k:
                    continue
                e = consolidado.setdefault(k, {"codigo": cod, "descripcion": desc, "fuentes": [], "formatos": set(),
                                               "en_consulta": False, "en_resoluciones": False, "descs": set()})
                if desc and not e["descripcion"]:
                    e["descripcion"] = desc
                if desc:
                    e["descs"].add(_clave_referencia(desc))
                if etiqueta not in e["fuentes"]:
                    e["fuentes"].append(etiqueta)
                e["formatos"].add(d["formato"])
                if d["tipo"] == "Consulta en línea":
                    e["en_consulta"] = True
                else:
                    e["en_resoluciones"] = True

        hay_consulta = consulta is not None and not str(consulta["formato"]).startswith("Sin separar")
        for k, e in consolidado.items():
            if hay_consulta and e["en_consulta"]:
                amparo = "✅ Vigente (consulta en línea)"
            elif hay_consulta and e["en_resoluciones"]:
                amparo = "⚠️ Solo en resoluciones: no aparece en la consulta actual (posible exclusión)"
            else:
                amparo = "📄 Según resoluciones (verificar modificaciones posteriores)"
            notas = []
            if len(e["descs"]) > 1:
                notas.append("La descripción difiere entre documentos.")
            if e["en_consulta"] and any("Sin separar" in x for x in e["formatos"]):
                notas.append("Texto de la consulta sin separar: revisar y dividir a mano.")
            filas.append({
                "Cliente": cliente, "Registro_Sanitario": reg_txt, "Expediente": exp, "Titular": titular,
                "Producto": producto, "Marca": marca, "Estado_Registro": estado, "Fecha_Vencimiento": venc,
                "Referencia": e["codigo"], "Descripcion": e["descripcion"], "Amparo": amparo,
                "Fuentes": "; ".join(e["fuentes"]), "Formato_Origen": "; ".join(sorted(x for x in e["formatos"] if x)),
                "Notas": " ".join(notas),
            })

        # Hojas por archivo
        for d in docs_reg:
            base = (f"{clave.split('-')[-1]} Consulta" if d["tipo"] == "Consulta en línea"
                    else f"{clave.split('-')[-1]} Res {str(d.get('resolucion_no') or '')[-6:] or 'x'}")
            nombre_hoja, n = base[:31], 2
            while nombre_hoja in usados:
                nombre_hoja = f"{base[:27]} ({n})"
                n += 1
            usados.add(nombre_hoja)
            hojas[nombre_hoja] = pd.DataFrame([{
                "Registro_Sanitario": reg_txt, "Archivo": d["archivo"], "Tipo_Documento": d["tipo"],
                "Resolucion": d.get("resolucion_no", ""), "Fecha_Resolucion": d.get("fecha_resolucion", ""),
                "Referencia": c, "Descripcion": ds, "Formato_Origen": d["formato"],
            } for c, ds in d["referencias"]], columns=["Registro_Sanitario", "Archivo", "Tipo_Documento", "Resolucion",
                                                        "Fecha_Resolucion", "Referencia", "Descripcion", "Formato_Origen"])

        control.append({
            "Cliente": cliente, "Registro_Sanitario": reg_txt, "Expediente": exp,
            "Documentos": len(docs_reg), "Consulta_en_linea": "Sí" if consulta is not None else "No",
            "Resoluciones": len(resoluciones), "Referencias": len(consolidado),
            "Situacion": ("✅ Con consulta en línea (estado actual)" if hay_consulta
                          else ("⚠️ Consulta cargada pero sin separar (IA no disponible): revisa su hoja y divídela a mano"
                                if consulta is not None
                                else "📄 Solo resoluciones: sube la consulta en línea para confirmar el estado actual")),
        })

    columnas = ["Cliente", "Registro_Sanitario", "Expediente", "Titular", "Producto", "Marca", "Estado_Registro",
                "Fecha_Vencimiento", "Referencia", "Descripcion", "Amparo", "Fuentes", "Formato_Origen", "Notas"]
    return pd.DataFrame(filas, columns=columnas), pd.DataFrame(control), hojas


# ==========================================================
# PLANTILLA DE ESTÁNDAR SEMÁNTICO (libro "DATOS PARA ESTÁNDAR SEMÁNTICO" por cliente)
# ----------------------------------------------------------
# Llena la tabla grande de la hoja "DATOS EMPRESA" (desde la fila bajo el encabezado
# "Expediente | Registro sanitario | Riesgo | ...") con una fila por registro y
# fabricante. Fuentes: listado abierto del INVIMA (estado actual) y, si falta algo,
# las resoluciones leídas. Quedan vacías las columnas que se llenan a mano:
# Estado, Referencias, Reportadas, Plantilla, MODALIDAD y TAX ID.
# ==========================================================
COLUMNAS_PLANTILLA_SEMANTICO = [
    "Expediente", "Registro sanitario", "Riesgo", "Estado", "Referencias", "Reportadas", "Rol",
    "Plantilla", "Nombre producto", "Razon Social fabricante", "Pais", "MODALIDAD", "TAX ID"
]


def _riesgo_estandar(r):
    t = str(r or "").strip().upper()
    return {"IIA": "IIa", "IIB": "IIb"}.get(t, t)


def _dividir_marcas(texto):
    """'AUDITDATA - ENTOMED' -> ['AUDITDATA', 'ENTOMED']. Separa por ' - ', ';', ',' o ' / '."""
    t = _norm_espacios(texto)
    if not t:
        return []
    partes = re.split(r"\s+[-–—]\s+|\s*;\s*|\s*,\s*|\s+/\s+", t)
    vistas, salida = set(), []
    for p in partes:
        p = p.strip()
        if p and p.upper() not in vistas:
            vistas.add(p.upper())
            salida.append(p)
    return salida


def _fabricantes_de_resolucion(texto):
    """Lee 'FABRICANTE(S): NOMBRE CON DOMICILIO EN PAÍS' de una resolución. Devuelve [(nombre, pais)]."""
    m = re.search(
        r"FABRICANTE\(S\)\s*:?\s*(.*?)(?=\n\s*(?:IMPORTADOR|ACONDICIONADOR|ENVASADOR|EQUIPO|RIESGO|SISTEMAS|USOS|PRESENTACI)[A-ZÁÉÍÓÚ\(\)]*\s*:|$)",
        texto, re.DOTALL | re.IGNORECASE)
    if not m:
        return []
    bloque = _norm_espacios(m.group(1))
    entradas = re.split(r"\s*;\s*|\s*,\s*(?=[^,]*?\s+CON\s+DOMICILIO)", bloque)
    salida = []
    for e in entradas:
        mm = re.match(r"(.+?)\s+CON\s+DOMICILIO\s+EN\s+(.+)$", e.strip(), re.IGNORECASE)
        if mm:
            salida.append((mm.group(1).strip(), mm.group(2).strip().rstrip(".")))
        elif e.strip():
            salida.append((e.strip(), ""))
    return salida


def construir_filas_plantilla(lista_df, docs, cliente_sel="Todos", avisar=None, incluir_docs_sin_lista=True):
    """Arma las filas de la tabla 'DATOS EMPRESA'. Devuelve (DataFrame, [avisos])."""
    avisos = []
    items, vistos = [], set()
    if lista_df is not None and not lista_df.empty:
        for _, f in lista_df.iterrows():
            cli = str(f.get("Cliente", "") or "").strip()
            if cliente_sel != "Todos" and cli != cliente_sel:
                continue
            reg_txt = str(f.get("Registro_Sanitario", "") or "").strip()
            clave, _r = _parsear_registro_sanitario(reg_txt)
            exp = _limpiar_expediente(f.get("Expediente", "")) or ("" if clave else _limpiar_expediente(reg_txt))
            k = clave or ("EXP" + exp)
            if k in vistos or k == "EXP":
                continue
            vistos.add(k)
            items.append({"cliente": cli, "clave": clave, "exp": exp, "reg_txt": reg_txt if clave else ""})
    if cliente_sel == "Todos" and incluir_docs_sin_lista:
        for d in docs:
            if d.get("clave") and d["clave"] not in vistos:
                vistos.add(d["clave"])
                items.append({"cliente": "", "clave": d["clave"], "exp": d.get("expediente", ""), "reg_txt": ""})
    if not items:
        return pd.DataFrame(columns=COLUMNAS_PLANTILLA_SEMANTICO), ["No hay registros para llenar la plantilla."]

    # Datos actuales del INVIMA (listado abierto)
    grupos = []
    try:
        if avisar:
            avisar("Consultando el listado oficial del INVIMA…")
        grupos = _agrupar_registros_invima(
            [_normalizar_registro_invima(r) for r in _consultar_por_claves_y_expedientes(
                URL_DATOS_INVIMA_PRINCIPAL, "registro_sanitario",
                [i["clave"] for i in items if i["clave"]], [i["exp"] for i in items if i["exp"]], avisar)],
            "Listado abierto INVIMA"
        )
        # Los que no aparecen en el listado principal se buscan en el alterno (RS y NSO)
        faltan_alt = [i for i in items if not any(
            (i["clave"] and g["clave"] == i["clave"]) or ((not i["clave"]) and g["expediente"] == i["exp"]) for g in grupos)]
        if faltan_alt:
            if avisar:
                avisar(f"{len(faltan_alt)} registro(s) no están en el listado principal; revisando el alterno…")
            grupos += _agrupar_registros_invima(
                [_normalizar_registro_invima(r) for r in _consultar_por_claves_y_expedientes(
                    URL_DATOS_INVIMA_ALTERNO, "rsynso",
                    [i["clave"] for i in faltan_alt if i["clave"]], [i["exp"] for i in faltan_alt if i["exp"]])],
                "Listado abierto INVIMA (RS y NSO)"
            )
    except Exception as e:
        avisos.append(f"No se pudo consultar el listado abierto del INVIMA ({e}). Se usaron solo los documentos subidos.")

    filas = []
    for it in items:
        if it["clave"]:
            cands = [g for g in grupos if g["clave"] == it["clave"]]
        else:
            cands = [g for g in grupos if g["expediente"] == it["exp"]]
        cands.sort(key=lambda g: (g["revision"], g["vencimiento"]), reverse=True)
        g = cands[0] if cands else None
        clave = it["clave"] or (g["clave"] if g else None)
        if not clave and it["exp"]:
            clave = next((d["clave"] for d in docs if d.get("clave") and d.get("expediente") == it["exp"]), None)
        docs_reg = [d for d in docs if (clave and d.get("clave") == clave) or (it["exp"] and d.get("expediente") == it["exp"])]
        resols = sorted([d for d in docs_reg if d["tipo"] != "Consulta en línea"],
                        key=lambda d: (d.get("fecha_resolucion") or "", d.get("resolucion_no") or ""))
        res = resols[-1] if resols else None
        consulta = next((d for d in docs_reg if d["tipo"] == "Consulta en línea"), None)
        etiqueta = (it["reg_txt"] or (("INVIMA " + clave) if clave else it["exp"]))

        if g is None and not docs_reg:
            avisos.append(f"{etiqueta}: no se halló en el listado del INVIMA ni hay documentos; la fila queda con lo mínimo.")

        def _pref(*vals):
            return next((v for v in vals if v), "")

        exp = _pref(it["exp"], g["expediente"] if g else "", res["expediente"] if res else "",
                    consulta["expediente"] if consulta else "")
        riesgo = _riesgo_estandar(_pref(g["riesgo"] if g else "", consulta["riesgo"] if consulta else "",
                                        res["riesgo"] if res else ""))
        rol = _pref(g["modalidad"] if g else "", res.get("modalidad", "") if res else "",
                    consulta.get("modalidad", "") if consulta else "").upper()
        producto = _pref(g["producto"] if g else "", consulta["producto"] if consulta else "",
                         res["producto"] if res else "")
        marcas = _dividir_marcas(_pref(g["marca"] if g else "", consulta["marca"] if consulta else "",
                                       res["marca"] if res else ""))
        if g is not None:
            fuente = "Listado abierto INVIMA"
            fabs = [(n, (g["fab_paises"].get(n) or "")) for n in sorted(g["fabricantes"])]
        else:
            fuente, fabs = "", []
        fabs_docs = list(res.get("fabricantes", [])) if res else []
        fabs_docs_consulta = list(consulta.get("fabricantes", [])) if consulta else []
        if fabs:
            pais_docs = {}
            for n_d, p_d in fabs_docs + fabs_docs_consulta:
                if p_d:
                    pais_docs.setdefault(_clave_referencia(n_d), p_d)
            fabs = [(n, p or pais_docs.get(_clave_referencia(n), "")) for n, p in fabs]
        if not fabs and (fabs_docs or fabs_docs_consulta):
            if fabs_docs:
                fabs = fabs_docs
                fuente = "Resolución " + str(res.get("resolucion_no", ""))
                if any(" - " in p for _, p in fabs):
                    avisos.append(f"{etiqueta}: el domicilio del fabricante trae ciudad - departamento; revisa la columna País.")
            else:
                fabs = fabs_docs_consulta
                fuente = "Consulta en línea"
            # si la otra fuente trae el nombre bien escrito (la consulta parte las palabras), se prefiere ese nombre
            if fabs_docs and fabs_docs_consulta:
                paises_c = {_clave_referencia(n): p for n, p in fabs_docs_consulta}
                fabs = [(n, p or paises_c.get(_clave_referencia(n), "")) for n, p in fabs]
        if not fabs:
            fabs = [("", "")]
            avisos.append(f"{etiqueta}: no se encontró el fabricante; complétalo a mano.")
        if len(fabs) > 1:
            avisos.append(f"{etiqueta}: tiene {len(fabs)} fabricantes; se creó una fila por cada uno.")
        if len(marcas) > 6:
            avisos.append(f"{etiqueta}: tiene {len(marcas)} marcas y la plantilla trae 6 columnas; las demás se omitieron: {', '.join(marcas[6:])}.")
        if g is not None and g["estado"] and not g["estado"].lower().startswith("vigente"):
            avisos.append(f"{etiqueta}: en el INVIMA figura como '{g['estado']}'.")

        if any(n and not p for n, p in fabs):
            avisos.append(f"{etiqueta}: el país del fabricante no está en el listado abierto; sube la resolución o complétalo a mano.")
        for nombre_fab, pais in fabs:
            fila = {c: "" for c in COLUMNAS_PLANTILLA_SEMANTICO}
            fila.update({
                "Expediente": exp, "Registro sanitario": etiqueta if it["reg_txt"] else (("INVIMA " + clave) if clave else etiqueta),
                "Riesgo": riesgo, "Rol": rol, "Nombre producto": producto.upper(),
                "Razon Social fabricante": nombre_fab.upper(), "Pais": str(pais).upper(),
            })
            for n, mk in enumerate(marcas[:6], start=1):
                fila[f"MARCA {n}"] = mk.upper()
            fila["_Cliente"] = it["cliente"]
            fila["_Titular"] = _pref(consulta.get("titular", "") if consulta else "", res.get("titular", "") if res else "",
                                     g["titular"] if g else "").strip().upper()
            fila["_Fuente"] = fuente
            filas.append(fila)
    columnas = COLUMNAS_PLANTILLA_SEMANTICO + [f"MARCA {n}" for n in range(1, 7)] + ["_Cliente", "_Titular", "_Fuente"]
    return pd.DataFrame(filas, columns=columnas), avisos


def llenar_plantilla_semantico(bytes_plantilla, df_filas):
    """Escribe las filas en 'DATOS EMPRESA' conservando el resto del libro. Devuelve (bytes, n_escritas, omitidas)."""
    from openpyxl import load_workbook
    from copy import copy
    df_filas = df_filas.rename(columns={"Registro_Sanitario": "Registro sanitario"})
    wb = load_workbook(io.BytesIO(bytes_plantilla))
    nombre_hoja = next((n for n in wb.sheetnames if n.strip().upper() == "DATOS EMPRESA"), None)
    if nombre_hoja is None:
        raise RuntimeError("El libro no tiene una hoja llamada 'DATOS EMPRESA'.")
    ws = wb[nombre_hoja]

    # Fila de encabezados: la que tiene 'Expediente' y 'Registro sanitario'
    fila_enc = None
    for r in range(1, 80):
        a = str(ws.cell(r, 1).value or "").strip().lower()
        b = str(ws.cell(r, 2).value or "").strip().lower()
        if a == "expediente" and b.startswith("registro"):
            fila_enc = r
            break
    if fila_enc is None:
        raise RuntimeError("No encontré la fila de encabezados (Expediente | Registro sanitario | …) en 'DATOS EMPRESA'.")
    columnas = {}
    for c in range(1, ws.max_column + 1):
        v = str(ws.cell(fila_enc, c).value or "").strip().upper()
        if v:
            columnas[v] = c

    # Colores de la leyenda (REPORTADO, SIN REPORTAR…): se copian a la celda Estado
    colores_estado = {}
    for r in range(1, fila_enc):
        for c in range(2, ws.max_column + 1):
            v = str(ws.cell(r, c).value or "").strip().upper()
            if v in ESTADOS_PLANTILLA_RS:
                # el color suele estar en la celda de al lado (a la izquierda del texto de la leyenda)
                if c > 1 and ws.cell(r, c - 1).fill.patternType == "solid":
                    colores_estado[v] = copy(ws.cell(r, c - 1).fill)

    # Registros que ya están en la plantilla (para no duplicar)
    existentes = set()
    ultima = fila_enc
    for r in range(fila_enc + 1, ws.max_row + 1):
        exp_v = str(ws.cell(r, columnas["EXPEDIENTE"]).value or "").strip()
        reg_v = str(ws.cell(r, columnas["REGISTRO SANITARIO"]).value or "").strip()
        if exp_v or reg_v:
            ultima = r
            clave, _r = _parsear_registro_sanitario(reg_v)
            fab_v = str(ws.cell(r, columnas.get("RAZON SOCIAL FABRICANTE", 1)).value or "").strip().upper()
            existentes.add(((clave or exp_v), fab_v))

    fila_modelo = fila_enc + 1
    siguiente = ultima + 1
    escritas, omitidas = 0, []
    for _, f in df_filas.iterrows():
        clave, _r = _parsear_registro_sanitario(f.get("Registro sanitario", ""))
        llave = ((clave or str(f.get("Expediente", "")).strip()), str(f.get("Razon Social fabricante", "")).strip().upper())
        if llave in existentes:
            omitidas.append(f"{f.get('Registro sanitario', '')} — {f.get('Razon Social fabricante', '')}")
            continue
        existentes.add(llave)
        # estilo: copiar el de la fila modelo si la fila nueva queda fuera del área ya formateada
        if siguiente > ws.max_row or ws.cell(siguiente, 1).has_style is False:
            for c in range(1, max(columnas.values()) + 1):
                origen, destino = ws.cell(fila_modelo, c), ws.cell(siguiente, c)
                if origen.has_style:
                    destino._style = copy(origen._style)
        for nombre_col, c in columnas.items():
            clave_df = next((k for k in df_filas.columns if k.upper() == nombre_col), None)
            if clave_df is None or clave_df.startswith("_"):
                continue
            valor = f.get(clave_df, "")
            if valor in ("", None) or (isinstance(valor, float) and pd.isna(valor)):
                continue
            if clave_df == "Expediente" and re.fullmatch(r"\d{5,9}", str(valor).strip()):
                valor = int(str(valor).strip())
            ws.cell(siguiente, c).value = valor
            if clave_df == "Estado" and str(valor).strip().upper() in colores_estado:
                ws.cell(siguiente, c).fill = copy(colores_estado[str(valor).strip().upper()])
        siguiente += 1
        escritas += 1
    salida = io.BytesIO()
    wb.save(salida)
    return salida.getvalue(), escritas, omitidas


# Plantilla en blanco del libro "DATOS PARA ESTÁNDAR SEMÁNTICO" (la que usa Harry para cada cliente),
# incluida en el código para poder descargarla ya llena sin tener que subirla cada vez.
_PLANTILLA_ESTANDAR_SEMANTICO_B64 = (
    "UEsDBBQABgAIAAAAIQC+0BxCsAEAAOEHAAATAAgCW0NvbnRlbnRfVHlwZXNdLnhtbCCiBAIooAACAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADMVclOwzAQvS"
    "PxD5GvqHEpEkKoKQeWI1S0fIAbTxuriW15pqX9eybuAkKhpaIILokTe95749m6N4uqTOYQ0DibifO0LRKwudPGTjLxMnxoXYkESVmtSmchE0tA"
    "cdM7PekOlx4wYWuLmSiI/LWUmBdQKUydB8s7YxcqRfwZJtKrfKomIDvt9qXMnSWw1KIaQ/S6dzBWs5KS+wX/XikZGSuS29W5mioTyvvS5IpYqJ"
    "xb/Ymk5cZjk4N2+axi6BR9AKWxAKCqTH0wzBgGQMSOoZCNnAFKPIx07VXKllEYFsbjGbv+BUO987VXa7snDkcwGpK+CvSoKvZdLkr56sJ05Nw0"
    "3Q1y6NXEK0orZexG9w7+eBhlfJ0fWUjtXwQ+UEfnn+i4+CMd3swd3SouPfm+5Ioy1tS1cuwwNXHsiVijwmfIXdD4e/LWBHu0EXcskPH5cykRZg"
    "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"
    "AAAUABQArQUAAABHAAAAAA=="
)


def _bytes_plantilla_estandar_semantico():
    return base64.b64decode(_PLANTILLA_ESTANDAR_SEMANTICO_B64)


COLUMNAS_TABLA_RS = (
    ["Cliente", "Expediente", "Registro_Sanitario", "Riesgo", "Estado", "Referencias", "Reportadas", "Rol",
     "Plantilla", "Nombre producto", "Razon Social fabricante", "Pais", "MODALIDAD", "TAX ID"]
    + [f"MARCA {n}" for n in range(1, 7)]
)
ESTADOS_PLANTILLA_RS = ["REPORTADO", "CAMBIOS A TENER EN CUENTA", "SIN REPORTAR", "PROBLEMA DE REPORTE"]


def _tabla_rs_vacia():
    return pd.DataFrame(columns=COLUMNAS_TABLA_RS)


def _normalizar_tabla_rs(df):
    """Asegura que la tabla tenga exactamente las columnas esperadas (todas como texto)."""
    return df.reindex(columns=COLUMNAS_TABLA_RS).fillna("").astype(str).reset_index(drop=True)


def _clave_fila_rs(registro, expediente):
    clave, _r = _parsear_registro_sanitario(registro)
    if clave:
        return clave
    exp = _limpiar_expediente(expediente)
    return ("EXP" + exp) if exp else ""


def leer_tabla_rs_desde_excel(archivo, cliente_por_defecto=""):
    """Lee un Excel con registros. Acepta (a) el libro de la plantilla (hoja DATOS EMPRESA) o
    (b) una tabla simple con encabezados. Devuelve una lista de dicts con las columnas de la tabla."""
    nombre = getattr(archivo, "name", "")
    if nombre.lower().endswith(".csv"):
        df_in = pd.read_csv(archivo, dtype=str, keep_default_na=False, sep=None, engine="python")
    else:
        xls = pd.ExcelFile(archivo)
        hoja = next((h for h in xls.sheet_names if h.strip().upper() == "DATOS EMPRESA"), None)
        if hoja is not None:
            crudo = xls.parse(hoja, header=None, dtype=str, keep_default_na=False)
            fila_enc = None
            for i in range(min(len(crudo), 80)):
                if str(crudo.iat[i, 0]).strip().lower() == "expediente" and str(crudo.iat[i, 1]).strip().lower().startswith("registro"):
                    fila_enc = i
                    break
            if fila_enc is None:
                raise RuntimeError("En la hoja 'DATOS EMPRESA' no encontré la fila de encabezados (Expediente | Registro sanitario | …).")
            df_in = crudo.iloc[fila_enc + 1:].copy()
            df_in.columns = [str(c).strip() for c in crudo.iloc[fila_enc].tolist()]
        else:
            df_in = xls.parse(xls.sheet_names[0], dtype=str, keep_default_na=False)

    def _n(x):
        t = unicodedata.normalize("NFKD", str(x).lower())
        return re.sub(r"[^a-z0-9]", "", "".join(ch for ch in t if not unicodedata.combining(ch)))

    destino = {_n(c): c for c in COLUMNAS_TABLA_RS}
    destino[_n("Registro sanitario")] = "Registro_Sanitario"
    mapa = {c: destino[_n(c)] for c in df_in.columns if _n(c) in destino}
    # alias razonables cuando el archivo no usa los nombres de la plantilla
    if "Registro_Sanitario" not in mapa.values():
        col = _detectar_columna_rs(df_in, ("registro", "invima"), ("rs", "r s"))
        if col is not None:
            mapa[col] = "Registro_Sanitario"
    if "Cliente" not in mapa.values():
        col = _detectar_columna_rs(df_in, ("cliente", "empresa", "razon social cliente", "titular"))
        if col is not None and col not in mapa:
            mapa[col] = "Cliente"
    if "Registro_Sanitario" not in mapa.values() and "Expediente" not in mapa.values():
        raise RuntimeError("No encontré una columna de registro sanitario ni de expediente. Revisa los encabezados.")
    filas = []
    for _, f in df_in.iterrows():
        fila = {c: "" for c in COLUMNAS_TABLA_RS}
        for col_in, col_dest in mapa.items():
            fila[col_dest] = str(f[col_in]).strip() if str(f[col_in]).strip().lower() not in ("nan", "none") else ""
        if not fila["Cliente"]:
            fila["Cliente"] = cliente_por_defecto
        if fila["Registro_Sanitario"] or fila["Expediente"]:
            filas.append(fila)
    return filas


_CAMPOS_AUTOCOMPLETAR_RS = ["Riesgo", "Rol", "Nombre producto", "Razon Social fabricante", "Pais"] + [f"MARCA {n}" for n in range(1, 7)]


def completar_tabla_desde_invima(df, docs, avisar=None):
    """Rellena SOLO las celdas vacías de la tabla con datos del INVIMA (y de las resoluciones leídas).
    Si un registro tiene varios fabricantes, agrega una fila por cada fabricante que falte.
    Devuelve (df_nuevo, avisos, n_filas_tocadas)."""
    base = _normalizar_tabla_rs(df)
    auto, avisos = construir_filas_plantilla(base, docs, "Todos", avisar=avisar, incluir_docs_sin_lista=False)
    auto = auto.fillna("")
    auto_por_clave = {}
    for _, a in auto.iterrows():
        a = a.to_dict()
        a["Registro_Sanitario"] = a.get("Registro sanitario", "")
        for k in {_clave_fila_rs(a["Registro_Sanitario"], a.get("Expediente", "")), "EXP" + _limpiar_expediente(a.get("Expediente", ""))}:
            auto_por_clave.setdefault(k, []).append(a)

    claves_filas = [_clave_fila_rs(r["Registro_Sanitario"], r["Expediente"]) for _, r in base.iterrows()]
    ultima_fila_de = {k: i for i, k in enumerate(claves_filas) if k}
    fabs_usados = {}
    salida, tocadas = [], 0
    for i, (_, r) in enumerate(base.iterrows()):
        fila = r.to_dict()
        if fila["Registro_Sanitario"].strip() and _parsear_registro_sanitario(fila["Registro_Sanitario"])[0] \
                and "INVIMA" not in fila["Registro_Sanitario"].upper():
            fila["Registro_Sanitario"] = "INVIMA " + fila["Registro_Sanitario"].strip()
        k = claves_filas[i]
        autos = auto_por_clave.get(k, []) if k else []
        if autos:
            fab_fila = fila["Razon Social fabricante"].strip().upper()
            if fab_fila:
                a_match = next((a for a in autos if a["Razon Social fabricante"] == fab_fila), None)
            else:
                libres = [a for a in autos if a["Razon Social fabricante"] not in fabs_usados.get(k, set())]
                a_match = libres[0] if libres else autos[0]
            referencia = a_match or autos[0]
            cambio = False
            for campo in _CAMPOS_AUTOCOMPLETAR_RS:
                if fila[campo] == "":
                    fuente = a_match if campo in ("Razon Social fabricante", "Pais") else referencia
                    if fuente and str(fuente.get(campo, "")).strip():
                        fila[campo] = str(fuente[campo]).strip()
                        cambio = True
            if not fila["Cliente"].strip() and str(referencia.get("_Titular", "")).strip():
                fila["Cliente"] = str(referencia["_Titular"]).strip(); cambio = True
            if not fila["Expediente"] and referencia.get("Expediente"):
                fila["Expediente"] = str(referencia["Expediente"]); cambio = True
            if not fila["Registro_Sanitario"] and referencia.get("Registro_Sanitario"):
                fila["Registro_Sanitario"] = referencia["Registro_Sanitario"]; cambio = True
            tocadas += 1 if cambio else 0
            if fila["Razon Social fabricante"]:
                fabs_usados.setdefault(k, set()).add(fila["Razon Social fabricante"].strip().upper())
        salida.append(fila)
        if k and ultima_fila_de.get(k) == i:
            for a in auto_por_clave.get(k, []):
                nombre_fab = a["Razon Social fabricante"]
                if nombre_fab and nombre_fab not in fabs_usados.get(k, set()):
                    nueva = {c: "" for c in COLUMNAS_TABLA_RS}
                    for campo in ["Expediente", "Registro_Sanitario"] + _CAMPOS_AUTOCOMPLETAR_RS:
                        nueva[campo] = str(a.get(campo, "") or "")
                    nueva["Cliente"] = fila["Cliente"]
                    salida.append(nueva)
                    fabs_usados.setdefault(k, set()).add(nombre_fab)
                    tocadas += 1
    return pd.DataFrame(salida, columns=COLUMNAS_TABLA_RS), avisos, tocadas


# ==========================================================
# VALIDAR LA TABLA / LIBRO CONTRA LOS DOCUMENTOS (resoluciones, consulta en línea, listado INVIMA)
# ==========================================================
def leer_referencias_libro(archivo):
    """Lee la hoja 'DATOS DE LAS REFERENCIAS' de un libro de la plantilla. Devuelve DataFrame
    con Expediente, Registro, Referencia, Descripcion (vacío si la hoja no existe o no tiene filas)."""
    columnas = ["Expediente", "Registro", "Referencia", "Descripcion"]
    try:
        xls = pd.ExcelFile(archivo)
        hoja = next((h for h in xls.sheet_names if "REFERENCIAS" in h.upper() and "DATOS" in h.upper()), None)
        if hoja is None:
            return pd.DataFrame(columns=columnas)
        df = xls.parse(hoja, dtype=str, keep_default_na=False)
    except Exception:
        return pd.DataFrame(columns=columnas)

    def _n(x):
        t = unicodedata.normalize("NFKD", str(x).upper())
        return re.sub(r"[^A-Z0-9]", "", "".join(ch for ch in t if not unicodedata.combining(ch)))

    cols = {_n(c): c for c in df.columns}
    c_exp, c_reg = cols.get("EXPEDIENTE"), cols.get("REGISTROSANITARIO")
    c_ref, c_desc = cols.get("REFERENCIAS"), cols.get("DESCRIPCIONDELAREFERENCIA")
    if c_ref is None:
        return pd.DataFrame(columns=columnas)
    salida = pd.DataFrame({
        "Expediente": df[c_exp] if c_exp else "",
        "Registro": df[c_reg] if c_reg else "",
        "Referencia": df[c_ref],
        "Descripcion": df[c_desc] if c_desc else "",
    })
    salida = salida.apply(lambda s: s.astype(str).str.strip())
    return salida[salida["Referencia"] != ""].reset_index(drop=True)


def _coincide_texto(a, b):
    ka, kb = _clave_referencia(a), _clave_referencia(b)
    return bool(ka and kb and (ka == kb or ka in kb or kb in ka))


def validar_tabla_contra_documentos(tabla_df, docs, refs_libro_df=None, avisar=None):
    """Compara lo que hay en la tabla con lo que dicen los documentos y el listado del INVIMA.
    Devuelve (df_campos, df_referencias, avisos)."""
    avisos = []
    tabla = _normalizar_tabla_rs(tabla_df)
    filas = [(i, r) for i, r in tabla.iterrows() if _clave_fila_rs(r["Registro_Sanitario"], r["Expediente"])]
    if not filas:
        return pd.DataFrame(), pd.DataFrame(), ["La tabla no tiene registros."]

    claves = [_parsear_registro_sanitario(r["Registro_Sanitario"])[0] for _, r in filas]
    claves = [c for c in claves if c]
    exps = [_limpiar_expediente(r["Expediente"]) for _, r in filas if _limpiar_expediente(r["Expediente"])]
    grupos = []
    try:
        if avisar:
            avisar("Consultando el listado oficial del INVIMA…")
        grupos = _agrupar_registros_invima(
            [_normalizar_registro_invima(x) for x in _consultar_por_claves_y_expedientes(
                URL_DATOS_INVIMA_PRINCIPAL, "registro_sanitario", claves, exps)], "Listado DM")
        grupos += _agrupar_registros_invima(
            [_normalizar_registro_invima(x) for x in _consultar_por_claves_y_expedientes(
                URL_DATOS_INVIMA_ALTERNO, "rsynso", claves, exps)], "Listado RS y NSO")
    except Exception as e:
        avisos.append(f"No se pudo consultar el listado del INVIMA ({e}); se comparó solo con los documentos.")

    resultados = []

    def _agregar(r, campo, en_tabla, en_docs, fuente, resultado):
        resultados.append({
            "Cliente": r["Cliente"], "Registro": r["Registro_Sanitario"], "Expediente": r["Expediente"],
            "Campo": campo, "En_tabla": en_tabla, "En_documentos": en_docs, "Fuente": fuente, "Resultado": resultado,
        })

    def _comparar_texto(r, campo, valor_tabla, candidatos):
        """candidatos: lista de (fuente, valor). Compara contra todos los que traen dato."""
        con_dato = [(f, v) for f, v in candidatos if str(v or "").strip()]
        if not con_dato:
            if str(valor_tabla).strip():
                _agregar(r, campo, valor_tabla, "", "", "➖ Sin dato en los documentos")
            return
        fuentes_ok = [f for f, v in con_dato if _coincide_texto(valor_tabla, v)]
        todo = " | ".join(f"{v} ({f})" for f, v in con_dato)
        if not str(valor_tabla).strip():
            _agregar(r, campo, "", con_dato[0][1], con_dato[0][0], "❌ Falta en la tabla")
        elif fuentes_ok:
            _agregar(r, campo, valor_tabla, con_dato[0][1], ", ".join(fuentes_ok), "✅ Coincide")
        else:
            _agregar(r, campo, valor_tabla, todo, con_dato[0][0], "⚠️ Difiere")

    for _, r in filas:
        clave = _clave_fila_rs(r["Registro_Sanitario"], r["Expediente"])
        exp = _limpiar_expediente(r["Expediente"])
        g_list = [g for g in grupos if (clave and g["clave"] == clave) or (exp and g["expediente"] == exp)]
        g_list.sort(key=lambda g: (g["fuente"] != "Listado DM", -g["revision"]))
        g = g_list[0] if g_list else None
        docs_reg = [d for d in docs if (clave and d.get("clave") == clave) or (exp and d.get("expediente") == exp)]
        resols = sorted([d for d in docs_reg if d["tipo"] != "Consulta en línea"],
                        key=lambda d: (d.get("fecha_resolucion") or "", d.get("resolucion_no") or ""))
        res = resols[-1] if resols else None
        consulta = next((d for d in docs_reg if d["tipo"] == "Consulta en línea"), None)
        if g is None and not docs_reg:
            _agregar(r, "(registro)", "", "", "", "⚪ Sin documentos ni datos del INVIMA para comparar")
            continue

        def cands(campo_doc, campo_g=None, transformar=lambda x: x):
            lista = []
            if consulta:
                lista.append(("Consulta en línea", transformar(consulta.get(campo_doc, ""))))
            if res:
                lista.append((f"Resolución {res.get('resolucion_no', '')}", transformar(res.get(campo_doc, ""))))
            if g is not None and campo_g:
                lista.append((g["fuente"], transformar(g.get(campo_g, ""))))
            return lista

        _comparar_texto(r, "Expediente", r["Expediente"], cands("expediente", "expediente"))
        _comparar_texto(r, "Riesgo", _riesgo_estandar(r["Riesgo"]), cands("riesgo", "riesgo", _riesgo_estandar))
        _comparar_texto(r, "Rol (modalidad)", r["Rol"], cands("modalidad", "modalidad"))
        _comparar_texto(r, "Nombre producto", r["Nombre producto"], cands("producto", "producto"))

        # Fabricante y país de ESTA fila
        fabs_docs = []   # (fuente, nombre, pais)
        if res:
            fabs_docs += [(f"Resolución {res.get('resolucion_no', '')}", n, p) for n, p in res.get("fabricantes", [])]
        if consulta:
            fabs_docs += [("Consulta en línea", n, p) for n, p in consulta.get("fabricantes", [])]
        if g is not None:
            fabs_docs += [(g["fuente"], n, g["fab_paises"].get(n, "")) for n in sorted(g["fabricantes"])]
        fab_tabla = r["Razon Social fabricante"]
        if fabs_docs:
            if not fab_tabla.strip():
                _agregar(r, "Fabricante", "", "; ".join(sorted({n for _, n, _ in fabs_docs})), fabs_docs[0][0], "❌ Falta en la tabla")
            else:
                hallados = [(f, n, p) for f, n, p in fabs_docs if _coincide_texto(fab_tabla, n)]
                if hallados:
                    _agregar(r, "Fabricante", fab_tabla, hallados[0][1], ", ".join(sorted({f for f, _, _ in hallados})), "✅ Coincide")
                    paises = [(f, p) for f, n, p in hallados if p]
                    if paises:
                        _comparar_texto(r, "País del fabricante", r["Pais"], paises)
                else:
                    _agregar(r, "Fabricante", fab_tabla, "; ".join(sorted({n for _, n, _ in fabs_docs})), fabs_docs[0][0], "⚠️ Difiere")
        elif fab_tabla.strip():
            _agregar(r, "Fabricante", fab_tabla, "", "", "➖ Sin dato en los documentos")

        # Marcas
        marcas_tabla = [r[f"MARCA {n}"].strip() for n in range(1, 7) if r[f"MARCA {n}"].strip()]
        marcas_doc, fuente_m = [], ""
        for f_, texto_m in (("Consulta en línea", consulta.get("marca", "") if consulta else ""),
                            (f"Resolución {res.get('resolucion_no', '')}" if res else "", res.get("marca", "") if res else ""),
                            (g["fuente"] if g else "", g.get("marca", "") if g else "")):
            if texto_m:
                marcas_doc, fuente_m = _dividir_marcas(texto_m), f_
                break
        if marcas_doc:
            k_t = {_clave_referencia(m): m for m in marcas_tabla}
            k_d = {_clave_referencia(m): m for m in marcas_doc}
            faltan = [m for k, m in k_d.items() if k not in k_t]
            sobran = [m for k, m in k_t.items() if k not in k_d]
            if not faltan and not sobran:
                _agregar(r, "Marcas", "; ".join(marcas_tabla), "; ".join(marcas_doc), fuente_m, "✅ Coincide")
            else:
                detalle = []
                if faltan:
                    detalle.append("faltan en la tabla: " + ", ".join(faltan))
                if sobran:
                    detalle.append("en la tabla pero no en el documento: " + ", ".join(sobran))
                _agregar(r, "Marcas", "; ".join(marcas_tabla), "; ".join(marcas_doc), fuente_m,
                         ("❌ " if faltan else "⚠️ ") + "; ".join(detalle))
        elif marcas_tabla:
            _agregar(r, "Marcas", "; ".join(marcas_tabla), "", "", "➖ Sin dato en los documentos")

    # Fabricantes de los documentos que no tienen fila en la tabla
    for clave in dict.fromkeys(_clave_fila_rs(r["Registro_Sanitario"], r["Expediente"]) for _, r in filas):
        filas_k = [r for _, r in filas if _clave_fila_rs(r["Registro_Sanitario"], r["Expediente"]) == clave]
        exp_k = _limpiar_expediente(filas_k[0]["Expediente"])
        docs_reg = [d for d in docs if (clave and d.get("clave") == clave) or (exp_k and d.get("expediente") == exp_k)]
        resols = sorted([d for d in docs_reg if d["tipo"] != "Consulta en línea"],
                        key=lambda d: (d.get("fecha_resolucion") or ""))
        nombres_doc = {}
        if resols:
            for n, _p in resols[-1].get("fabricantes", []):
                nombres_doc[_clave_referencia(n)] = n
        for g in grupos:
            if (clave and g["clave"] == clave) or (exp_k and g["expediente"] == exp_k):
                for n in g["fabricantes"]:
                    nombres_doc.setdefault(_clave_referencia(n), n)
        consulta_k = next((d for d in docs_reg if d["tipo"] == "Consulta en línea"), None)
        if consulta_k:
            for n, _p in consulta_k.get("fabricantes", []):
                nombres_doc.setdefault(_clave_referencia(n), n)
        for k, n in nombres_doc.items():
            if not any(_coincide_texto(r["Razon Social fabricante"], n) for r in filas_k):
                _agregar(filas_k[0], "Fabricante sin fila", "", n, "Documentos", "❌ Falta una fila para este fabricante")

    df_campos = pd.DataFrame(resultados, columns=["Cliente", "Registro", "Expediente", "Campo", "En_tabla", "En_documentos", "Fuente", "Resultado"])

    # Referencias del libro vs amparadas
    df_refs = pd.DataFrame()
    if refs_libro_df is not None and not refs_libro_df.empty:
        df_cons, _ctl, _h = construir_consolidado_referencias(tabla, docs, None)
        amparadas = {}
        for _, a in df_cons.iterrows():
            if "sin separar" in str(a.get("Formato_Origen", "")).lower() or "sin separar" in str(a.get("Notas", "")).lower():
                continue   # texto corrido de la consulta que no se pudo separar: no sirve para comparar
            k, _r = _parsear_registro_sanitario(a["Registro_Sanitario"])
            amparadas.setdefault(k, []).append((a["Referencia"], a["Descripcion"], a["Amparo"]))
        filas_refs, vistas_por_reg = [], {}
        for _, rl in refs_libro_df.iterrows():
            k, _r = _parsear_registro_sanitario(rl["Registro"])
            if not k:
                exp_l = _limpiar_expediente(rl["Expediente"])
                k = next((_parsear_registro_sanitario(t["Registro_Sanitario"])[0] for _, t in tabla.iterrows()
                          if exp_l and _limpiar_expediente(t["Expediente"]) == exp_l and _parsear_registro_sanitario(t["Registro_Sanitario"])[0]), None)
            lista_a = amparadas.get(k, [])
            if not lista_a:
                filas_refs.append({"Registro": rl["Registro"] or rl["Expediente"], "Referencia_en_libro": rl["Referencia"],
                                   "Coincide_con_documento": "", "Resultado": "⚪ No hay documentos de este registro para comparar"})
                continue
            m = next(((c, d, am) for c, d, am in lista_a
                      if _coincide_texto(rl["Referencia"], c) or _coincide_texto(rl["Referencia"], f"{c} {d}")), None)
            vistas_por_reg.setdefault(k, set())
            if m:
                vistas_por_reg[k].add(_clave_referencia(m[0]))
                filas_refs.append({"Registro": rl["Registro"], "Referencia_en_libro": rl["Referencia"],
                                   "Coincide_con_documento": m[0], "Resultado": ("✅ Amparada" if m[2].startswith("✅") else
                                                 ("📄 Amparada según resoluciones (verificar modificaciones)" if m[2].startswith("📄")
                                                  else "⚠️ Solo en resoluciones antiguas: no está en la consulta actual"))})
            else:
                filas_refs.append({"Registro": rl["Registro"], "Referencia_en_libro": rl["Referencia"],
                                   "Coincide_con_documento": "", "Resultado": "⚠️ No aparece en los documentos (posible referencia no amparada)"})
        for k, lista_a in amparadas.items():
            if k not in vistas_por_reg:
                continue
            for c, d, am in lista_a:
                if _clave_referencia(c) not in vistas_por_reg[k]:
                    filas_refs.append({"Registro": "INVIMA " + k, "Referencia_en_libro": "", "Coincide_con_documento": c,
                                       "Resultado": "❌ Amparada por el documento pero falta en el libro"})
        df_refs = pd.DataFrame(filas_refs, columns=["Registro", "Referencia_en_libro", "Coincide_con_documento", "Resultado"])
    return df_campos, df_refs, avisos


def obtener_usuarios():
    try:
        sheet_users = _obtener_hoja_usuarios()
        datos = sheet_users.get_all_records(numericise_ignore=['all'])
        return datos, sheet_users
    except Exception as e:
        st.error(f"Error al obtener usuarios: {e}")
        return [], None


def obtener_perfil(usuario):
    datos, _ = obtener_usuarios()
    for fila in datos:
        if str(fila.get('usuario', '')).strip().lower() == usuario.strip().lower():
            return fila
    return None


def agregar_usuario(nuevo_usuario, nueva_password, nombre=""):
    try:
        sheet_users = _obtener_hoja_usuarios()
        datos = sheet_users.get_all_records(numericise_ignore=['all'])
        for fila in datos:
            if str(fila.get('usuario', '')).strip().lower() == nuevo_usuario.strip().lower():
                return False, "El usuario ya existe."
        sheet_users.append_row(
            [nuevo_usuario.strip(), str(nueva_password).strip(), nombre.strip(), ""],
            value_input_option='RAW'
        )
        return True, "Usuario creado correctamente."
    except Exception as e:
        return False, f"Error: {e}"


def eliminar_usuario(usuario_a_eliminar):
    try:
        if usuario_a_eliminar.strip().lower() == ADMIN_USER.lower():
            return False, "No se puede eliminar al administrador."
        sheet_users = _obtener_hoja_usuarios()
        datos = sheet_users.get_all_values()
        for i, fila in enumerate(datos):
            if len(fila) > 0 and str(fila[0]).strip().lower() == usuario_a_eliminar.strip().lower():
                sheet_users.delete_rows(i + 1)
                return True, f"Usuario '{usuario_a_eliminar}' eliminado."
        return False, "Usuario no encontrado."
    except Exception as e:
        return False, f"Error: {e}"


def actualizar_perfil(usuario_objetivo, nuevo_nombre=None, nueva_fecha=None, nueva_password=None):
    try:
        sheet_users = _obtener_hoja_usuarios()
        datos = sheet_users.get_all_values()
        for i, fila in enumerate(datos):
            if len(fila) > 0 and str(fila[0]).strip().lower() == usuario_objetivo.strip().lower():
                fila_idx = i + 1
                if nueva_password:
                    sheet_users.update(f"B{fila_idx}", [[str(nueva_password).strip()]], value_input_option='RAW')
                if nuevo_nombre is not None:
                    sheet_users.update(f"C{fila_idx}", [[str(nuevo_nombre).strip()]], value_input_option='RAW')
                if nueva_fecha is not None:
                    sheet_users.update(f"D{fila_idx}", [[str(nueva_fecha).strip()]], value_input_option='RAW')
                return True, "Datos actualizados correctamente."
        return False, "Usuario no encontrado."
    except Exception as e:
        return False, f"Error: {e}"


def parsear_fecha(valor):
    if not valor:
        return None
    texto = str(valor).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    return None

# ==========================================================
# FUNCIONES AUXILIARES DE IMAGEN
# ==========================================================

def obtener_base64_imagen(ruta_archivo):
    if os.path.exists(ruta_archivo):
        with open(ruta_archivo, "rb") as image_file:
            return base64.b64encode(image_file.read()).decode()
    return ""

def buscar_logo(nombre_base):
    for ext in [".png", ".jpg", ".jpeg"]:
        ruta = nombre_base + ext
        if os.path.exists(ruta):
            return obtener_base64_imagen(ruta)
    return ""

# ==========================================================
# GOOGLE DRIVE — DOCUMENTACIÓN POST-VENTA
# ==========================================================
# Reutiliza la misma cuenta de servicio que ya se usa para Google Sheets
# (el scope de Drive ya estaba incluido en SCOPE desde el principio).
# Se trabaja con la API REST de Drive directamente vía 'requests', igual
# que con Gemini, para no agregar dependencias nuevas.
#
# Estructura que se replica en Drive:
#   Carpeta raíz (la que tú compartiste, [drive] folder_id en Secrets)
#     └── Fabricante
#           └── Equipo
#                 └── Referencia
#                       └── (los archivos de esa referencia)

def _obtener_id_carpeta_raiz_postventa():
    """Lee el ID de la carpeta raíz desde Secrets. Si por error se pegó la
    URL completa de Drive (ej: '.../folders/ABC123?usp=drive_link') en vez
    del ID solo, lo extrae automáticamente en vez de fallar."""
    try:
        valor = st.secrets["drive"]["folder_id"]
    except Exception:
        return None
    if not valor:
        return None
    valor = valor.strip()
    coincidencia = re.search(r"/folders/([a-zA-Z0-9_-]+)", valor)
    if coincidencia:
        return coincidencia.group(1)
    # Si viene con parámetros tipo '?usp=drive_link' pegados al ID solo
    return valor.split("?")[0].strip("/")


def _obtener_token_drive():
    """Obtiene un token de acceso a Drive usando OAuth con la cuenta del
    USUARIO (no la cuenta de servicio). Esto es necesario porque las
    cuentas de servicio gratuitas de Google NO tienen cuota de
    almacenamiento propia y no pueden crear archivos con contenido real
    (ni subiéndolos de cero ni copiándolos) — solo pueden leer/listar.
    El token se renueva en cada llamada a partir del 'refresh_token'
    guardado en Secrets, que no caduca salvo que se revoque el acceso
    manualmente desde la cuenta de Google."""
    try:
        client_id = st.secrets["oauth_drive"]["client_id"]
        client_secret = st.secrets["oauth_drive"]["client_secret"]
        refresh_token = st.secrets["oauth_drive"]["refresh_token"]
    except Exception:
        raise RuntimeError(
            "No hay credenciales OAuth de Drive configuradas. Agrega en "
            "Settings → Secrets de Streamlit Cloud:\n\n"
            "[oauth_drive]\nclient_id = \"...\"\nclient_secret = \"...\"\n"
            "refresh_token = \"...\"\n\n"
            "(se consiguen siguiendo la guía paso a paso que te compartí)."
        )
    respuesta = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if respuesta.status_code != 200:
        # Google normalmente manda el motivo real en el cuerpo de la
        # respuesta (ej. 'invalid_grant' = el refresh_token ya no sirve,
        # expiró o fue revocado) -- antes esto se perdía y solo se veía
        # '400 Bad Request', sin decir POR QUÉ.
        try:
            detalle = respuesta.json()
            motivo = detalle.get("error", "desconocido")
            descripcion = detalle.get("error_description", "")
        except Exception:
            motivo, descripcion = "desconocido", respuesta.text[:200]

        if motivo == "invalid_grant":
            raise RuntimeError(
                "El acceso a tu Google Drive personal ya no es válido "
                f"(Google dice: '{descripcion or 'invalid_grant'}'). Esto pasa normalmente por una de estas "
                "razones:\n\n"
                "1. Si el proyecto de Google Cloud donde creaste estas credenciales sigue en modo "
                "'Testing' (no publicado/verificado), Google expira el refresh_token automáticamente "
                "a los 7 días, sin importar si lo usas seguido -- esta es la causa más común.\n"
                "2. Revocaste el acceso manualmente desde tu cuenta de Google (myaccount.google.com → "
                "Seguridad → Acceso de terceros a tu cuenta).\n"
                "3. Cambiaste la contraseña de esa cuenta de Google recientemente.\n\n"
                "La solución es la misma en los tres casos: hay que generar un refresh_token nuevo "
                "siguiendo la guía de autorización y actualizarlo en Settings → Secrets de Streamlit "
                "Cloud. Si el proyecto sigue en 'Testing', esto habrá que repetirlo cada ~7 días hasta "
                "que publiques el proyecto de Google Cloud (o lo dejes en Testing pero sabiendo que "
                "hay que renovar el token periódicamente)."
            )
        raise RuntimeError(
            f"No se pudo renovar el acceso a Google Drive (Google respondió: '{motivo}' -- "
            f"{descripcion or respuesta.text[:200]})."
        )
    return respuesta.json()["access_token"]


def _drive_listar_hijos(token, parent_id):
    """Devuelve un diccionario {nombre: {'id':..., 'mimeType':...}} con los
    hijos directos (carpetas y archivos) de una carpeta de Drive."""
    resultados = {}
    page_token = None
    while True:
        params = {
            "q": f"'{parent_id}' in parents and trashed = false",
            "fields": "nextPageToken, files(id, name, mimeType)",
            "pageSize": 1000,
        }
        if page_token:
            params["pageToken"] = page_token
        respuesta = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=30,
        )
        respuesta.raise_for_status()
        datos = respuesta.json()
        for f in datos.get("files", []):
            resultados[f["name"]] = {"id": f["id"], "mimeType": f["mimeType"]}
        page_token = datos.get("nextPageToken")
        if not page_token:
            break
    return resultados


def _drive_crear_carpeta(token, nombre, parent_id):
    respuesta = requests.post(
        "https://www.googleapis.com/drive/v3/files?fields=id,name",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"name": nombre, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]},
        timeout=30,
    )
    respuesta.raise_for_status()
    return respuesta.json()["id"]


def _drive_obtener_o_crear_carpeta(token, nombre, parent_id, cache_hijos=None):
    """Busca una subcarpeta por nombre dentro de parent_id; si no existe,
    la crea. 'cache_hijos' (opcional) evita listar Drive repetidamente
    cuando se procesan muchas referencias del mismo fabricante/equipo."""
    hijos = cache_hijos if cache_hijos is not None else _drive_listar_hijos(token, parent_id)
    existente = hijos.get(nombre)
    if existente and existente["mimeType"] == "application/vnd.google-apps.folder":
        return existente["id"], False  # False = ya existía
    nuevo_id = _drive_crear_carpeta(token, nombre, parent_id)
    if cache_hijos is not None:
        cache_hijos[nombre] = {"id": nuevo_id, "mimeType": "application/vnd.google-apps.folder"}
    return nuevo_id, True  # True = se creó ahora


def _drive_subir_archivo(token, nombre, contenido_bytes, mimetype, parent_id):
    """Sube un archivo a Drive usando 'multipart upload' construido a mano
    (multipart/related), siguiendo el formato exacto que pide la API de
    Drive — los multipart automáticos de 'requests' usan un Content-Type
    distinto (multipart/form-data) que la API de Drive no garantiza
    aceptar, así que se arma el cuerpo manualmente para evitar sorpresas."""
    boundary = uuid.uuid4().hex
    metadata = json.dumps({"name": nombre, "parents": [parent_id]})
    cuerpo = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{metadata}\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: {mimetype}\r\n\r\n"
    ).encode("utf-8") + contenido_bytes + f"\r\n--{boundary}--".encode("utf-8")

    respuesta = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        data=cuerpo,
        timeout=120,
    )
    respuesta.raise_for_status()
    return respuesta.json()


def _procesar_zip_postventa(bytes_zip, token, carpeta_raiz_id):
    """Recorre el .zip subido (Fabricante/Equipo/Referencia/archivo) y:
    - Crea en Drive las carpetas que falten (Fabricante > Equipo > Referencia)
    - Sube los archivos que no existan todavía en esa referencia
    - Los archivos sueltos en la raíz del .zip (que no pertenecen a ningún
      fabricante) se guardan en una carpeta 'DOCUMENTOS GENERALES'.
    - NO sobrescribe ni renombra archivos que ya existan: los reporta como
      'conflicto pendiente' para que el usuario decida qué hacer.
    Devuelve una lista de filas (una por archivo procesado) con su estado."""
    filas = []
    cache_carpetas_fabricante = _drive_listar_hijos(token, carpeta_raiz_id)
    cache_carpetas_equipo = {}   # clave: id de carpeta fabricante -> dict hijos
    cache_carpetas_referencia = {}  # clave: id de carpeta equipo -> dict hijos
    cache_archivos_referencia = {}  # clave: id de carpeta referencia -> dict hijos
    id_carpeta_generales = None  # se crea/obtiene solo si hace falta

    with zipfile.ZipFile(io.BytesIO(bytes_zip)) as zf:
        nombres = [n for n in zf.namelist() if not n.endswith("/")]

        for nombre_entrada in nombres:
            ruta = nombre_entrada.strip("/")
            partes = ruta.split("/")

            # ── Archivo suelto en la raíz (no pertenece a ningún fabricante) ──
            if len(partes) == 1:
                nombre_archivo = partes[0]
                if not nombre_archivo:
                    continue
                if id_carpeta_generales is None:
                    id_carpeta_generales, _ = _drive_obtener_o_crear_carpeta(
                        token, "DOCUMENTOS GENERALES", carpeta_raiz_id, cache_carpetas_fabricante
                    )
                    cache_archivos_referencia[id_carpeta_generales] = _drive_listar_hijos(token, id_carpeta_generales)
                archivos_generales = cache_archivos_referencia[id_carpeta_generales]

                if nombre_archivo in archivos_generales:
                    filas.append({
                        "Fabricante": "(general)", "Equipo": "-", "Referencia": "-",
                        "Archivo": nombre_archivo, "Estado": "🟡 CONFLICTO: ya existe (no se subió, pendiente de decisión)"
                    })
                    continue
                try:
                    contenido = zf.read(nombre_entrada)
                    mimetype = mimetypes.guess_type(nombre_archivo)[0] or "application/octet-stream"
                    _drive_subir_archivo(token, nombre_archivo, contenido, mimetype, id_carpeta_generales)
                    archivos_generales[nombre_archivo] = {"id": "nuevo", "mimeType": mimetype}
                    filas.append({
                        "Fabricante": "(general)", "Equipo": "-", "Referencia": "-",
                        "Archivo": nombre_archivo, "Estado": "✅ Subido a DOCUMENTOS GENERALES"
                    })
                except Exception as e:
                    filas.append({
                        "Fabricante": "(general)", "Equipo": "-", "Referencia": "-",
                        "Archivo": nombre_archivo, "Estado": f"❌ Error: {e}"
                    })
                continue

            if len(partes) == 4:
                fabricante, equipo, referencia, nombre_archivo = partes
            elif len(partes) == 3:
                # Equipo sin subcarpeta de referencia: se usa el mismo nombre
                # del equipo como referencia, para mantener siempre 4 niveles
                # consistentes dentro de Drive (Fabricante/Equipo/Equipo/archivo).
                fabricante, equipo, nombre_archivo = partes
                referencia = equipo
            else:
                filas.append({
                    "Fabricante": "?", "Equipo": "?", "Referencia": "?",
                    "Archivo": ruta, "Estado": f"⚠ Ignorado (se esperaban 1, 3 o 4 niveles, tiene {len(partes)})"
                })
                continue

            if not nombre_archivo:
                continue

            # Carpeta del fabricante
            id_fabricante, _ = _drive_obtener_o_crear_carpeta(
                token, fabricante, carpeta_raiz_id, cache_carpetas_fabricante
            )

            # Carpeta del equipo
            if id_fabricante not in cache_carpetas_equipo:
                cache_carpetas_equipo[id_fabricante] = _drive_listar_hijos(token, id_fabricante)
            id_equipo, _ = _drive_obtener_o_crear_carpeta(
                token, equipo, id_fabricante, cache_carpetas_equipo[id_fabricante]
            )

            # Carpeta de la referencia
            if id_equipo not in cache_carpetas_referencia:
                cache_carpetas_referencia[id_equipo] = _drive_listar_hijos(token, id_equipo)
            id_referencia, _ = _drive_obtener_o_crear_carpeta(
                token, referencia, id_equipo, cache_carpetas_referencia[id_equipo]
            )

            # Archivos ya existentes en esa referencia
            if id_referencia not in cache_archivos_referencia:
                cache_archivos_referencia[id_referencia] = _drive_listar_hijos(token, id_referencia)
            archivos_existentes = cache_archivos_referencia[id_referencia]

            if nombre_archivo in archivos_existentes:
                filas.append({
                    "Fabricante": fabricante, "Equipo": equipo, "Referencia": referencia,
                    "Archivo": nombre_archivo, "Estado": "🟡 CONFLICTO: ya existe (no se subió, pendiente de decisión)"
                })
                continue

            try:
                contenido = zf.read(nombre_entrada)
                mimetype = mimetypes.guess_type(nombre_archivo)[0] or "application/octet-stream"
                _drive_subir_archivo(token, nombre_archivo, contenido, mimetype, id_referencia)
                archivos_existentes[nombre_archivo] = {"id": "nuevo", "mimeType": mimetype}
                filas.append({
                    "Fabricante": fabricante, "Equipo": equipo, "Referencia": referencia,
                    "Archivo": nombre_archivo, "Estado": "✅ Subido"
                })
            except Exception as e:
                filas.append({
                    "Fabricante": fabricante, "Equipo": equipo, "Referencia": referencia,
                    "Archivo": nombre_archivo, "Estado": f"❌ Error: {e}"
                })

    return filas


# ==========================================================
# PROCESAMIENTO DE REMISIONES → CARPETAS FINALES POST-VENTA
# ==========================================================
# Flujo: PDF de remisión -> texto -> IA extrae pedido/remisión/cliente y
# los equipos de la tabla -> IA cruza cada equipo con el árbol de carpetas
# (Fabricante/Equipo/Referencia) ya existente en Drive -> se copian esos
# documentos (sin moverlos del original) dentro de una carpeta nueva por
# cliente, en 'CARPETA FINAL POST-VENTA'.

NOMBRE_CARPETA_FINAL_POSTVENTA = "CARPETA FINAL POST-VENTA"
NOMBRE_CARPETA_GENERALES = "DOCUMENTOS GENERALES"


def _texto_pdf_es_confiable(texto, umbral_basura=0.12, umbral_tokens_basura=0.30):
    """Heurística para detectar texto de PDF corrupto/ilegible -- no basta
    con mirar la CANTIDAD de texto extraído, porque un documento puede sacar
    cientos de miles de caracteres y aun así ser en su mayoría basura
    ilegible en vez de texto real. Esto pasa cuando el PDF usa una fuente
    incrustada sin un mapa de caracteres (ToUnicode CMap) válido: las
    librerías de extracción sacan 'glifos' crudos en vez de letras reales.

    Se combinan dos señales, porque una sola no alcanza:
    1. Caracteres claramente inválidos (símbolo de reemplazo  , Área de Uso
       Privado de Unicode, caracteres de control) -- detecta el caso típico.
    2. Proporción de 'palabras' (separadas por espacio) que no tienen NI UNA
       letra o número -- detecta el caso visto en la práctica, donde el
       glifo mal mapeado cae en un carácter de puntuación VÁLIDO pero sin
       sentido (comillas, guiones, asteriscos sueltos), que el primer
       criterio no detecta porque técnicamente son caracteres normales.

    Si CUALQUIERA de los dos criterios indica basura, se considera no
    confiable (se trata igual que un documento sin texto extraíble: se
    manda a Gemini Vision en vez de intentar buscar en un texto ilegible)."""
    if not texto:
        return False
    sospechosos = sum(
        1 for ch in texto
        if ch == "\ufffd"
        or (0xE000 <= ord(ch) <= 0xF8FF)   # Área de Uso Privado (glifos sin mapear)
        or (ord(ch) < 32 and ch not in "\n\r\t")
    )
    if (sospechosos / len(texto)) >= umbral_basura:
        return False

    tokens = texto.split()
    if not tokens:
        return False
    tokens_sin_alfanumerico = sum(1 for t in tokens if not any(c.isalnum() for c in t))
    if (tokens_sin_alfanumerico / len(tokens)) >= umbral_tokens_basura:
        return False

    return True


def _extraer_texto_pdf(bytes_pdf):
    """Extrae el texto de un PDF de remisión. Si el PDF es una imagen
    escaneada sin texto seleccionable, el resultado vendrá vacío o muy
    corto (eso se detecta más adelante para avisar en vez de fallar).

    IMPORTANTE: cada página se procesa en su propio try/except. Antes, si
    UNA sola página fallaba (ej. una fuente/encoding rara en un documento
    grande), la excepción tumbaba la extracción del documento COMPLETO y se
    perdía el texto de todas las demás páginas que sí se habían leído bien
    -- eso hacía que documentos con texto real se trataran como 'escaneados'
    de forma inconsistente entre corridas."""
    try:
        lector = PdfReader(io.BytesIO(bytes_pdf))
    except Exception:
        return ""
    textos_paginas = []
    for pagina in lector.pages:
        try:
            textos_paginas.append(pagina.extract_text() or "")
        except Exception:
            continue  # se pierde solo ESA página, no el documento entero
    return "\n".join(textos_paginas).strip()


def _mensaje_error_drive(e):
    """Extrae el mensaje de error real que devuelve la API de Drive
    (viene en el cuerpo de la respuesta como JSON), en vez de solo el
    genérico '404 Client Error' / '403 Client Error' que da 'requests'."""
    respuesta = getattr(e, "response", None)
    if respuesta is not None:
        try:
            datos_error = respuesta.json()
            return datos_error.get("error", {}).get("message", respuesta.text[:200])
        except Exception:
            return (respuesta.text or str(e))[:200]
    return str(e)


def _drive_descargar_archivo(token, file_id):
    """Descarga el contenido (bytes) de un archivo de Drive. Se usa en vez
    de 'files.copy' (que falla porque las cuentas de servicio no tienen
    cuota propia: ver _mensaje_error_drive más abajo) — descargando y
    subiendo de nuevo el archivo (como una subida normal) sí funciona,
    porque ese consumo de cuota se atribuye al dueño de la carpeta
    destino, no a la cuenta de servicio."""
    respuesta = requests.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
        headers={"Authorization": f"Bearer {token}"},
        timeout=120,
    )
    respuesta.raise_for_status()
    return respuesta.content


def _drive_listar_archivos_de_carpeta(token, folder_id):
    """Como _drive_listar_hijos, pero se queda solo con los archivos
    (descarta subcarpetas)."""
    hijos = _drive_listar_hijos(token, folder_id)
    return {n: i for n, i in hijos.items() if i["mimeType"] != "application/vnd.google-apps.folder"}


def _construir_arbol_referencias_drive(token, carpeta_raiz_id):
    """Recorre todo el árbol Fabricante > Equipo > [Referencia] ya
    organizado en Drive y devuelve una lista plana de combinaciones
    encontradas, cada una con el id de la carpeta donde están sus
    documentos (la de Referencia, o la del Equipo si no tiene
    subcarpetas de referencia — mismo criterio usado al subir)."""
    arbol = []
    fabricantes = _drive_listar_hijos(token, carpeta_raiz_id)
    for nombre_fab, info_fab in fabricantes.items():
        if info_fab["mimeType"] != "application/vnd.google-apps.folder":
            continue
        if nombre_fab in (NOMBRE_CARPETA_GENERALES, NOMBRE_CARPETA_FINAL_POSTVENTA):
            continue
        equipos = _drive_listar_hijos(token, info_fab["id"])
        for nombre_equipo, info_equipo in equipos.items():
            if info_equipo["mimeType"] != "application/vnd.google-apps.folder":
                continue
            hijos_equipo = _drive_listar_hijos(token, info_equipo["id"])
            subcarpetas = {
                n: i for n, i in hijos_equipo.items()
                if i["mimeType"] == "application/vnd.google-apps.folder"
            }
            if subcarpetas:
                for nombre_ref, info_ref in subcarpetas.items():
                    arbol.append({
                        "fabricante": nombre_fab, "equipo": nombre_equipo,
                        "referencia": nombre_ref, "folder_id": info_ref["id"]
                    })
            else:
                arbol.append({
                    "fabricante": nombre_fab, "equipo": nombre_equipo,
                    "referencia": nombre_equipo, "folder_id": info_equipo["id"]
                })
    return arbol


def _analizar_remision_con_ia(texto_pdf, arbol_referencias, pdf_bytes=None):
    """Le pide a Gemini que extraiga pedido/remisión/cliente y la lista de
    equipos de la tabla, y que cruce cada equipo con la lista de carpetas
    (Fabricante/Equipo/Referencia) que ya existen en Drive. Devuelve un
    dict ya parseado desde el JSON de la respuesta.

    Si 'pdf_bytes' viene informado (remisión escaneada, sin texto
    extraíble), se adjunta el PDF directamente para que Gemini lo lea
    como imagen."""
    lista_candidatos = "\n".join(
        f"{e['fabricante']} | {e['equipo']} | {e['referencia']}" for e in arbol_referencias
    )
    system_prompt = (
        "Eres un asistente que extrae información de documentos de remisión/entrega "
        "en español, y la cruza con una lista de carpetas de documentación técnica "
        "ya organizadas por Fabricante, Equipo y Referencia.\n\n"
        "El documento puede venir como texto extraído de un PDF (el orden de las "
        "líneas puede salir un poco desordenado por la extracción automática), o "
        "como el archivo PDF adjunto directamente (cuando es una remisión "
        "escaneada, en cuyo caso debes leerla visualmente como si fuera una "
        "imagen). Interpreta el contenido de todas formas.\n\n"
        "Identifica cada línea de la tabla que corresponda a un EQUIPO/DISPOSITIVO "
        "MÉDICO real (ignora líneas de garantías, mantenimientos, servicios, fletes, "
        "descuentos u otros conceptos que no sean un equipo físico).\n\n"
        "Para cada equipo identificado, busca en la siguiente lista de combinaciones "
        "(Fabricante | Equipo | Referencia) cuál es la que mejor corresponde a la "
        "descripción de ese equipo en la remisión (la descripción puede no coincidir "
        "exactamente en palabras; usa tu criterio semántico, por ejemplo 'MONITOR DE "
        "SIGNOS VITALES UMEC 100' corresponde a Equipo='MONITORES DE SIGNOS' y "
        "Referencia='UMEC 100'). Si no encuentras ninguna coincidencia razonablemente "
        "confiable, indícalo como sin coincidencia en vez de adivinar.\n\n"
        f"LISTA DE COMBINACIONES EXISTENTES EN DRIVE:\n{lista_candidatos}\n\n"
        "Responde ÚNICAMENTE con un JSON con este formato exacto, sin texto adicional, "
        "sin comentarios y sin marcado markdown (sin ```):\n"
        '{"numero_pedido": "", "numero_remision": "", "cliente": "", "items": '
        '[{"descripcion_original": "", "fabricante": "", "equipo": "", "referencia": "", '
        '"coincidencia": "alta|baja|sin_coincidencia"}]}\n'
        "Si algún campo no se encuentra en el documento, usa cadena vacía. Si "
        "'coincidencia' es 'sin_coincidencia', deja fabricante/equipo/referencia vacíos."
    )
    mensaje_usuario = texto_pdf[:15000] if texto_pdf else (
        "(Esta remisión no tiene texto extraíble por métodos normales — "
        "probablemente está escaneada como imagen. Léela directamente del "
        "archivo PDF adjunto.)"
    )
    respuesta_texto = _llamar_gemini_api(
        system_prompt=system_prompt,
        mensajes=[{"role": "user", "content": mensaje_usuario}],
        modelo=MODELO_IA_CALIDAD,
        max_tokens=1500,
        pdf_bytes=pdf_bytes,
    )
    texto_json = respuesta_texto.strip()
    if texto_json.startswith("```"):
        texto_json = texto_json.strip("`")
        if texto_json.lower().startswith("json"):
            texto_json = texto_json[4:]
    inicio = texto_json.find("{")
    fin = texto_json.rfind("}")
    if inicio != -1 and fin != -1:
        texto_json = texto_json[inicio:fin + 1]
    return json.loads(texto_json)


def _localizar_referencias_en_texto(texto, referencias, ventana=280):
    """Busca cada referencia como substring dentro del TEXTO COMPLETO del
    documento (sin truncar), de forma insensible a mayúsculas y a
    espacios/guiones/guiones bajos/barras (el texto extraído de un PDF a
    veces trae la referencia con formato distinto: 'A101 02 221 0004' vs
    'A101-02-221-0004' vs 'A101022210004').

    Devuelve un dict: referencia -> fragmento de contexto alrededor de la
    coincidencia (o None si no se encontró ni siquiera de forma flexible)."""
    if not texto:
        return {r: None for r in referencias}

    texto_lower = texto.lower()

    # Versión "compacta": solo caracteres alfanuméricos, en minúsculas,
    # guardando el índice ORIGINAL de cada uno -- así se puede encontrar la
    # referencia sin importar cómo esté espaciada/formateada, y aun así
    # recuperar el fragmento de contexto con el texto y espaciado originales.
    indices_originales = []
    caracteres_compactos = []
    for i, ch in enumerate(texto_lower):
        if ch.isalnum():
            caracteres_compactos.append(ch)
            indices_originales.append(i)
    texto_compacto = "".join(caracteres_compactos)

    resultado = {}
    for ref in referencias:
        ref_compacta = "".join(ch for ch in ref.lower() if ch.isalnum())
        if not ref_compacta:
            resultado[ref] = None
            continue
        pos = texto_compacto.find(ref_compacta)
        if pos == -1:
            resultado[ref] = None
            continue
        pos_ini_original = indices_originales[pos]
        pos_fin_original = indices_originales[pos + len(ref_compacta) - 1]
        inicio_ctx = max(0, pos_ini_original - ventana)
        fin_ctx = min(len(texto), pos_fin_original + ventana)
        resultado[ref] = " ".join(texto[inicio_ctx:fin_ctx].split())
    return resultado


def _extraer_codigos_de_contextos(pares_ref_contexto):
    """Segundo paso: dado un lote de (referencia, fragmento de contexto ya
    localizado), le pide a Gemini SOLO que extraiga el código UDI-DI y la
    agencia emisora de ese fragmento puntual -- no tiene que buscar nada,
    solo interpretar un texto corto. Esto es mucho más liviano y confiable
    que mandarle el documento completo: menos tokens, menos posibilidad de
    alucinar, y sin riesgo de que la respuesta se corte a la mitad.

    Devuelve una lista de dicts: [{"referencia": "", "codigo_udi_di": "",
    "agencia_emisora": ""}, ...]. Lanza excepción si la llamada falla (el
    llamador decide qué hacer con eso)."""
    bloques = "\n\n".join(
        f'Referencia: "{ref}"\nContexto: "{ctx}"' for ref, ctx in pares_ref_contexto
    )
    system_prompt = (
        "Eres un asistente que extrae códigos UDI-DI (Identificador Único de "
        "Dispositivo médico) de fragmentos cortos de texto ya localizados en "
        "un documento técnico (catálogo, certificado, ficha de producto).\n\n"
        "Para cada fragmento, ya se confirmó que la referencia SÍ aparece ahí "
        "-- tu única tarea es identificar, DENTRO de ese mismo fragmento, un "
        "código UDI-DI (normalmente numérico o alfanumérico, a veces "
        "precedido por '(01)', 'UDI-DI', 'GTIN', 'DI', o similar) y la "
        "agencia emisora si se puede determinar (GS1, HIBCC, ICCBBA), "
        "normalmente junto al código, separada por '/', o inferible por el "
        "formato del código (los códigos GS1 suelen ser numéricos de 12-14 "
        "dígitos).\n\n"
        "MUY IMPORTANTE: el código UDI-DI NUNCA es igual a la referencia/"
        "número de catálogo que se buscó -- son datos distintos. Si el "
        "único número que ves en el fragmento es la referencia misma "
        "repetida, o no hay ningún código UDI-DI real y distinto en el "
        "fragmento, deja 'codigo_udi_di' vacío en vez de inventar o repetir "
        "la referencia. Nunca inventes un código ni una agencia que no "
        "estén literalmente en el texto.\n\n"
        f"FRAGMENTOS A REVISAR:\n\n{bloques}\n\n"
        "Responde ÚNICAMENTE con un JSON con este formato exacto, sin texto "
        "adicional, sin comentarios y sin marcado markdown (sin ```):\n"
        '{"resultados": [{"referencia": "", "codigo_udi_di": "", '
        '"agencia_emisora": ""}]}\n'
        "Incluye SIEMPRE una entrada por cada referencia de la lista, en el "
        "mismo orden."
    )
    respuesta_texto = _llamar_gemini_api(
        system_prompt=system_prompt,
        mensajes=[{"role": "user", "content": "Extrae los códigos según las instrucciones."}],
        modelo=MODELO_IA_CALIDAD,
        max_tokens=4000,
    )
    texto_json = respuesta_texto.strip()
    if texto_json.startswith("```"):
        texto_json = texto_json.strip("`")
        if texto_json.lower().startswith("json"):
            texto_json = texto_json[4:]
    inicio = texto_json.find("{")
    fin = texto_json.rfind("}")
    if inicio != -1 and fin != -1:
        texto_json = texto_json[inicio:fin + 1]
    datos = json.loads(texto_json)
    return datos.get("resultados", [])


def _buscar_codigos_udi_en_documento(texto_pdf, referencias, pdf_bytes=None, avisar_progreso=None):
    """Busca, dentro de un documento (dossier técnico, certificado, ficha de
    producto, etc.), cada referencia de una lista y extrae el código UDI-DI
    y la agencia emisora (GS1, HIBCC, ICCBBA, etc.) si aparecen cerca.

    DISEÑO EN DOS PASOS (julio 2026 — reemplaza el enfoque anterior de
    mandarle todo el documento a Gemini de una sola vez):
    1. Búsqueda LOCAL en Python sobre el texto COMPLETO del documento (sin
       truncar) para encontrar dónde aparece cada referencia. Antes, el
       texto se truncaba a los primeros 30.000 caracteres antes de
       mandarlo a Gemini -- en documentos largos (catálogos de cientos de
       líneas) eso dejaba fuera casi todo el contenido, y referencias que
       sí estaban en el documento salían como "no encontrado" solo porque
       aparecían más adelante del corte.
    2. Para las referencias que SÍ se encontraron localmente, se le pide a
       Gemini (en lotes chicos, con solo el fragmento de contexto de cada
       una) que identifique el código UDI-DI y la agencia -- una tarea
       mucho más liviana y confiable que buscar en el documento completo.

    Si el documento no tiene texto extraíble (escaneado sin OCR: 'texto_pdf'
    viene vacío/muy corto y 'pdf_bytes' viene informado), se usa como
    respaldo el enfoque anterior -- mandarle el PDF completo a Gemini como
    imagen, en lotes. Ese camino usa un lote MÁS GRANDE que el de texto: cada
    llamada reenvía el PDF completo (puede pesar varios MB) como adjunto, así
    que menos lotes = menos reenvíos redundantes del mismo archivo pesado.

    'avisar_progreso', si se pasa, es una función que se llama con un texto
    corto antes de cada lote (ej. para mostrar "lote 2/6" en pantalla) --
    sin esto, una corrida larga en el camino de PDF escaneado (que puede
    tardar varios minutos por los reintentos de cuota) se ve como si
    estuviera congelada, sin ninguna señal de que sigue trabajando.

    Devuelve (resultados, advertencias):
      - resultados: lista de dicts [{"referencia": "", "encontrado": bool,
        "codigo_udi_di": "", "agencia_emisora": "", "contexto": ""}, ...]
      - advertencias: lista de strings describiendo cualquier lote que haya
        fallado (para que el usuario lo vea, en vez de que se pierda en
        silencio como pasaba antes)."""
    TAMAÑO_LOTE = 30
    TAMAÑO_LOTE_ESCANEADO = 60  # lotes más grandes: menos reenvíos del PDF pesado
    resultados = []
    advertencias = []

    if texto_pdf and len(texto_pdf) >= 200 and _texto_pdf_es_confiable(texto_pdf):
        # Camino normal: documento con texto extraíble.
        contextos = _localizar_referencias_en_texto(texto_pdf, referencias)
        refs_encontradas = [r for r in referencias if contextos.get(r)]
        refs_no_encontradas = [r for r in referencias if not contextos.get(r)]

        total_lotes = max(1, -(-len(refs_encontradas) // TAMAÑO_LOTE))  # división hacia arriba
        for i in range(0, len(refs_encontradas), TAMAÑO_LOTE):
            numero_lote = i // TAMAÑO_LOTE + 1
            if avisar_progreso:
                avisar_progreso(f"leyendo texto ya localizado — lote {numero_lote}/{total_lotes}")
            lote = refs_encontradas[i:i + TAMAÑO_LOTE]
            pares = [(r, contextos[r]) for r in lote]
            try:
                extraidos = _extraer_codigos_de_contextos(pares)
                extraidos_por_ref = {str(e.get("referencia", "")).strip(): e for e in extraidos}
                for r in lote:
                    e = extraidos_por_ref.get(r, {})
                    codigo = str(e.get("codigo_udi_di", "")).strip()
                    # Filtro anti-alucinación: si Gemini devolvió la
                    # referencia misma como si fuera el código UDI-DI (visto
                    # en pruebas reales), se descarta -- es un dato inválido,
                    # no un código real encontrado en el documento.
                    ref_compacta = "".join(ch for ch in r.lower() if ch.isalnum())
                    codigo_compacto = "".join(ch for ch in codigo.lower() if ch.isalnum())
                    if codigo_compacto and codigo_compacto == ref_compacta:
                        codigo = ""
                    resultados.append({
                        "referencia": r,
                        "encontrado": True,
                        "codigo_udi_di": codigo,
                        "agencia_emisora": str(e.get("agencia_emisora", "")).strip(),
                        "contexto": contextos[r][:150],
                    })
            except Exception as e:
                advertencias.append(
                    f"No se pudo extraer códigos de {len(lote)} referencia(s) ya localizadas "
                    f"en el texto (fallo en lote {numero_lote}): {_mensaje_error_limpio(e)}"
                )
                # Aun si Gemini falla, ya sabemos que la referencia SÍ está en
                # el documento (búsqueda local) -- se reporta como encontrada
                # con el contexto crudo, para que el usuario lo lea a mano en
                # vez de perder ese dato por completo.
                for r in lote:
                    resultados.append({
                        "referencia": r, "encontrado": True,
                        "codigo_udi_di": "", "agencia_emisora": "",
                        "contexto": contextos[r][:150],
                    })
            if i + TAMAÑO_LOTE < len(refs_encontradas):
                time.sleep(3.5)  # 20 peticiones/min gratis en Gemini = 1 cada 3s; se deja margen

        for r in refs_no_encontradas:
            resultados.append({
                "referencia": r, "encontrado": False,
                "codigo_udi_di": "", "agencia_emisora": "", "contexto": "",
            })

    else:
        # Respaldo: documento escaneado sin texto extraíble -- Gemini lee el
        # PDF directamente como imagen, en lotes MÁS GRANDES que el camino de
        # texto (ver nota arriba sobre por qué).
        total_lotes = max(1, -(-len(referencias) // TAMAÑO_LOTE_ESCANEADO))
        for i in range(0, len(referencias), TAMAÑO_LOTE_ESCANEADO):
            numero_lote = i // TAMAÑO_LOTE_ESCANEADO + 1
            if avisar_progreso:
                avisar_progreso(
                    f"leyendo PDF como imagen (más lento) — lote {numero_lote}/{total_lotes}, "
                    "puede tardar por el límite de cuota gratuita de Gemini"
                )
            lote = referencias[i:i + TAMAÑO_LOTE_ESCANEADO]
            lista_refs = "\n".join(f"- {r}" for r in lote)
            system_prompt = (
                "Eres un asistente que revisa un documento técnico de dispositivos "
                "médicos (adjunto como imagen/PDF escaneado) buscando códigos UDI-DI "
                "(Identificador Único de Dispositivo).\n\n"
                "Se te da una lista de referencias/números de catálogo a buscar. Para "
                "CADA una, revisa si aparece en el documento. Si aparece, busca cerca "
                "un código UDI-DI (numérico o alfanumérico, a veces precedido por "
                "'(01)', 'UDI-DI', 'GTIN', 'DI') junto con la agencia emisora si se "
                "puede determinar (GS1, HIBCC, ICCBBA).\n\n"
                "El código UDI-DI NUNCA es igual a la referencia buscada. NUNCA "
                "inventes un código ni una agencia que no estén realmente en el "
                "documento.\n\n"
                f"LISTA DE REFERENCIAS A BUSCAR:\n{lista_refs}\n\n"
                "Responde ÚNICAMENTE con un JSON con este formato exacto, sin texto "
                "adicional ni marcado markdown:\n"
                '{"resultados": [{"referencia": "", "encontrado": true, "codigo_udi_di": "", '
                '"agencia_emisora": "", "contexto": ""}]}\n'
                "El campo 'contexto' debe ser una cita corta (máx. 100 caracteres). "
                "Incluye SIEMPRE una entrada por cada referencia, en el mismo orden."
            )
            try:
                respuesta_texto = _llamar_gemini_api(
                    system_prompt=system_prompt,
                    mensajes=[{"role": "user", "content": (
                        "(Este documento no tiene texto extraíble -- probablemente "
                        "está escaneado como imagen. Léelo directamente del archivo "
                        "PDF adjunto.)"
                    )}],
                    modelo=MODELO_IA_CALIDAD,
                    max_tokens=7000,
                    pdf_bytes=pdf_bytes,
                )
                texto_json = respuesta_texto.strip()
                if texto_json.startswith("```"):
                    texto_json = texto_json.strip("`")
                    if texto_json.lower().startswith("json"):
                        texto_json = texto_json[4:]
                inicio = texto_json.find("{")
                fin = texto_json.rfind("}")
                if inicio != -1 and fin != -1:
                    texto_json = texto_json[inicio:fin + 1]
                datos = json.loads(texto_json)
                resultados.extend(datos.get("resultados", []))
            except Exception as e:
                advertencias.append(
                    f"No se pudo leer el documento escaneado para {len(lote)} "
                    f"referencia(s) (lote {numero_lote}): {_mensaje_error_limpio(e)}"
                )
            if i + TAMAÑO_LOTE_ESCANEADO < len(referencias):
                time.sleep(3.5)  # mismo margen que arriba, respaldo con Gemini Vision

    return resultados, advertencias


# ==========================================================
# CREACIÓN DE DOSSIER — (DM) DISPOSITIVOS MÉDICOS
# ==========================================================
# Checklist tomado de la pestaña "(DM)DISPOSITIVOS MÉDICOS" del formato
# ASS-RSA-FM007 v.17 (filas ~63-100), basado en el Decreto 4725 de 2005.
# 'riesgos' indica para qué clasificación de riesgo aplica cada ítem,
# según la nota "OTROS ELEMENTOS DE TRÁMITE" del mismo formato:
#   Riesgo I:        ítems 1-14, 17, 18
#   Riesgo IIa:      ítems 1-18
#   Riesgo IIb y III: todos los ítems (1-20)
# NOTA: el ítem 1 (Formulario debidamente diligenciado en medio digital) se
# omite a propósito — se refiere al mismo formulario ASS-RSA-FM007 que ya
# es la base de esta herramienta, así que no hace falta pedirlo como PDF
# aparte. Los demás ítems conservan su número original del Excel.
CHECKLIST_DM = [
    {"item": 2,  "articulo": "Art.19 lit. b", "titulo": "Poder (si aplica)",
     "sigla": "PODER",
     "descripcion": "SOLO APLICA si la solicitud la presenta un tercero como apoderado (no se pide cuando Tree Global Trading hace el trámite a nombre del cliente). Poder para tramitar el registro sanitario, cuando la solicitud sea presentada por un apoderado. Puede ser especial (nombre del poderdante, nombre del abogado titulado, trámites para los que está facultado) o general (escritura pública o certificado de existencia y representación legal). Si fue otorgado en el extranjero debe estar consularizado/legalizado o apostillado.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 3,  "articulo": "",              "titulo": "Comprobante de pago",
     "sigla": "PAGO",
     "descripcion": "Debe corresponder al concepto del trámite por la tarifa legal correspondiente.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 4,  "articulo": "Art.29 lit. b", "titulo": "Certificado de Venta Libre — CVL (productos importados)",
     "sigla": "CVL",
     "descripcion": "Criterios de revisión: (1) expedido por la autoridad sanitaria competente del país de origen o de referencia (Canadá, Japón, Australia, Unión Europea o EE.UU.); (2) apostillado o consularizado; (3) el apostille debe corresponder a la MISMA persona que firma el CVL (si no coincide es lo más grave de la revisión); (4) nunca firmado por un notario ni por un tercero; (5) vigente (1 año desde la expedición si no declara otra vigencia). Debe indicar el fabricante y el nombre del dispositivo con sus referencias. La traducción oficial se hace al final: que no esté en español no es motivo de incumplimiento.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 5,  "articulo": "Art.29 lit. d", "titulo": "Autorización del fabricante (productos importados)",
     "sigla": "AUT FABRICANTE",
     "descripcion": "Debe indicar el nombre e domicilio del importador, los roles/actividades que desempeñará, y estar firmada y autorizada por el titular del registro sanitario y/o permiso de comercialización.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 6,  "articulo": "Art.29 lit. c", "titulo": "Existencia y Representación Legal",
     "sigla": "ERL",
     "descripcion": "Empresas nacionales: se valida en RUES (rues.org.co). Empresas extranjeras: prueba de constitución, existencia y representación legal del titular y del fabricante, expedida por el organismo competente del país de origen.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 7,  "articulo": "Art.18 lit. b", "titulo": "Certificado de Capacidad de Almacenamiento (CCAA) o BPM / Condiciones Técnico Sanitarias",
     "sigla": "CCAA",
     "descripcion": "Fabricantes nacionales: indicar fecha y número de radicado del CCAA/BPM/Condiciones Técnico Sanitarias. Producto importado para uso propio: certificación de que no se comercializará. Producto importado para comercializar: la línea debe estar aprobada dentro del CCAA vigente del importador.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 8,  "articulo": "Art.18 lit. c", "titulo": "Descripción del dispositivo médico",
     "sigla": "DESCRIPCION DM",
     "descripcion": "Debe contener indicaciones, contraindicaciones, advertencias, componentes principales, accesorios, relación con pacientes, todo en español, y la presentación comercial (unidades/contenido por empaque).",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 9,  "articulo": "Art.18 lit. d", "titulo": "Estudios técnicos y comprobaciones analíticas",
     "sigla": "ESTUDIOS TECNICOS",
     "descripcion": "Resumen de los documentos de verificación y validación del diseño (pruebas durante fabricación), y certificado de análisis del producto terminado con especificaciones y rangos de aceptación.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 10, "articulo": "Art.18 lit. i", "titulo": "Declaración de conformidad emitida por el fabricante",
     "sigla": "DECL CONFORMIDAD",
     "descripcion": "Emitida por el fabricante: razón social y domicilio, nombre del producto, referencias/códigos/modelos, y normas empleadas en diseño y fabricación. No reemplaza el CVL.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 11, "articulo": "Art.18 lit. e", "titulo": "Método de esterilización",
     "sigla": "MET ESTERILIZACION",
     "descripcion": "Indicar el o los métodos empleados, procedimiento, norma de referencia y estudios/resultados/conclusiones. Si usa óxido de etileno, adjuntar estudio de residuos (EO/ECH). Debe coincidir con inserto y etiqueta.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 12, "articulo": "Art.18 lit. f", "titulo": "Método de desecho o disposición final",
     "sigla": "MET DESECHO",
     "descripcion": "Documento emitido por el fabricante describiendo el método de desecho/disposición final, junto con el inserto donde se especifique.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 13, "articulo": "Art.18 lit. d", "titulo": "Vida útil (cuando aplique)",
     "sigla": "VIDA UTIL",
     "descripcion": "Estudios de estabilidad (esterilidad, envejecimiento natural/acelerado o almacenamiento) que validen la vida útil declarada, con resumen del método, verificación, validación y conclusión.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 14, "articulo": "Art.18 lit. g", "titulo": "Artes originales de etiquetas e insertos",
     "sigla": "ETIQUETAS INSERTOS",
     "descripcion": "Etiquetas originales del fabricante (nombre/referencia, fabricante, símbolos de seguridad), sticker del importador (producto, modelo/referencias, importador, número de registro sanitario), e inserto (IFU) en castellano con uso, presentación comercial, precauciones, disposición final, limpieza/desinfección/esterilización, almacenamiento.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 15, "articulo": "Art.18 lit. j", "titulo": "Información científica que respalde la seguridad (riesgo IIa, IIb, III)",
     "sigla": "INFO CIENTIFICA",
     "descripcion": "Pruebas de evaluación biológica (citotoxicidad, toxicidad sistémica, pirogenicidad, sensibilización, irritación, genotoxicidad, alergenicidad, hemocompatibilidad, carcinogenicidad) para productos en contacto con el paciente. Para dispositivos activos: pruebas eléctricas y de compatibilidad electromagnética (ej. normas IEC).",
     "riesgos": ["IIA", "IIB", "III"]},
    {"item": 16, "articulo": "Art.18 lit. j", "titulo": "Análisis de riesgos emitido por el fabricante (clase IIa, IIb, III)",
     "sigla": "ANALISIS RIESGOS",
     "descripcion": "Riesgos detectados en diseño y manufactura: causas, severidad, ocurrencia, detectabilidad, soluciones de mitigación (ej. norma ISO 14971).",
     "riesgos": ["IIA", "IIB", "III"]},
    {"item": 17, "articulo": "Art.18 lit. j", "titulo": "Lista de normas empleadas",
     "sigla": "LISTA NORMAS",
     "descripcion": "Listado de las normas de referencia internacional aplicadas total o parcialmente.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 18, "articulo": "Art.29 lit. a", "titulo": "Historial comercial del dispositivo médico (productos importados)",
     "sigla": "HIST COMERCIAL",
     "descripcion": "Países en los que se vende el dispositivo, indicando si ha presentado alertas sanitarias asociadas, expedido por el fabricante.",
     "riesgos": ["I", "IIA", "IIB", "III"]},
    {"item": 19, "articulo": "Art.18 lit. k", "titulo": "Estudios clínicos (clase IIb, III)",
     "sigla": "ESTUDIOS CLINICOS",
     "descripcion": "Realizados en pacientes para demostrar seguridad y efectividad, o estudios publicados de tecnologías similares/equivalentes.",
     "riesgos": ["IIB", "III"]},
    {"item": 20, "articulo": "Art.40",         "titulo": "Tarjeta implantable",
     "sigla": "TARJETA IMPLANTABLE",
     "descripcion": "Arte con nombre y modelo del dispositivo, lote, serie, dirección del fabricante, institución donde se implantó, fecha e identificación del paciente. Aplica para implantables que duran más de 30 días en el cuerpo, riesgo IIb y III.",
     "riesgos": ["IIB", "III"]},
]


def _obtener_items_aplicables_dm(riesgo):
    """Filtra el checklist según la clasificación de riesgo elegida."""
    return [it for it in CHECKLIST_DM if riesgo in it["riesgos"]]


def _analizar_documento_dossier_dm(texto_pdf, items_aplicables, pdf_bytes=None):
    """Le pide a Gemini que determine a cuál ítem del checklist corresponde
    un documento (por su contenido), y si parece cumplir lo que exige ese
    ítem o si encuentra algo claramente mal/faltante. Devuelve un dict ya
    parseado desde el JSON de la respuesta.

    Si 'pdf_bytes' viene informado (PDF escaneado, sin texto extraíble),
    se le adjunta el archivo directamente a Gemini para que lo lea como
    imagen, en vez de descartarlo."""
    lista_items = "\n".join(
        f"{it['item']}. {it['titulo']} ({it['articulo']}): {it['descripcion']}"
        for it in items_aplicables
    )
    system_prompt = (
        "Eres un experto en trámites regulatorios del INVIMA (Colombia) para "
        "dispositivos médicos, con base en el Decreto 4725 de 2005 y el Formato "
        "Único ASS-RSA-FM007.\n\n"
        "Te doy una lista de documentos requeridos para este trámite (número de "
        "ítem, título y los requisitos exactos que debe cumplir cada uno), y un "
        "documento que el usuario subió — puede venir como texto extraído de un "
        "PDF (el orden de las líneas puede salir un poco desordenado por la "
        "extracción automática), o como el archivo PDF adjunto directamente "
        "(cuando es un documento escaneado, en cuyo caso debes leerlo "
        "visualmente como si fuera una imagen).\n\n"
        "1. Determina a cuál ítem de la lista corresponde este documento, según "
        "su CONTENIDO (no el nombre del archivo). Si no corresponde claramente a "
        "ninguno, indica null.\n"
        "2. Evalúa si el documento, según lo que se puede leer, CUMPLE lo exigido "
        "para ese ítem (fechas de vigencia, firmas, datos exigidos, etc., en la "
        "medida en que el contenido lo permita determinar). Si encuentras algo que "
        "claramente falta o está mal (ej: vigencia vencida, falta firma o sello, "
        "no menciona un dato exigido), indícalo en el comentario.\n"
        "3. Si el contenido es muy corto, está en blanco, o no se puede "
        "interpretar bien (incluso como imagen), dilo en el comentario y usa "
        "conforme='no_determinable'.\n"
        "4. IDIOMA: que el documento no esté en español NO es un incumplimiento (las "
        "traducciones se hacen al final, cuando ya están todos los documentos); no lo "
        "menciones como observación. Lo que importa es que el documento esté y esté bien.\n"
        "5. SÉ CONCISO Y AL GRANO: si el documento sirve, el comentario es solo 'Cumple.' "
        "(o una frase corta si hay algo útil que anotar); si NO sirve, di únicamente por qué, "
        "en una o dos frases. No agregues explicaciones de más.\n\n"
        f"LISTA DE DOCUMENTOS REQUERIDOS PARA ESTE TRÁMITE:\n{lista_items}\n\n"
        "Responde ÚNICAMENTE con un JSON con este formato exacto, sin texto "
        "adicional, sin comentarios y sin marcado markdown (sin ```):\n"
        '{"item": numero_o_null, "confianza": "alta|media|baja", '
        '"conforme": true_o_false_o_"no_determinable", "comentario": "breve, en español, máximo 2 líneas"}'
    )
    mensaje_usuario = texto_pdf[:15000] if texto_pdf else (
        "(Este documento no tiene texto extraíble por métodos normales — "
        "probablemente está escaneado como imagen. Léelo directamente del "
        "archivo PDF adjunto.)"
    )
    respuesta_texto = _llamar_gemini_api(
        system_prompt=system_prompt,
        mensajes=[{"role": "user", "content": mensaje_usuario}],
        modelo=MODELO_IA_CALIDAD,
        max_tokens=500,
        pdf_bytes=pdf_bytes,
    )
    texto_json = respuesta_texto.strip()
    if texto_json.startswith("```"):
        texto_json = texto_json.strip("`")
        if texto_json.lower().startswith("json"):
            texto_json = texto_json[4:]
    inicio = texto_json.find("{")
    fin = texto_json.rfind("}")
    if inicio != -1 and fin != -1:
        texto_json = texto_json[inicio:fin + 1]
    return json.loads(texto_json)


def _procesar_documentos_dossier_dm(archivos_con_bytes, items_aplicables, callback_progreso=None,
                                     segundos_pausa=1.5):
    """Analiza cada PDF, lo asigna al ítem del checklist que mejor le
    corresponde, y arma: (1) una tabla de resultados por archivo, (2) un
    resumen de cobertura del checklist completo (qué falta), y (3) los
    nombres finales sugeridos ('{item}. {SIGLA}.pdf'), manejando duplicados
    cuando dos archivos caen en el mismo ítem.

    'archivos_con_bytes' es una lista de tuplas (nombre, bytes) — así se
    puede llamar tanto con archivos recién subidos como con archivos ya
    leídos en memoria (por ejemplo, al reintentar solo los que fallaron
    por límite de cuota de Gemini, sin tener que volver a subirlos).

    'segundos_pausa' espacía las llamadas a Gemini entre un documento y
    el siguiente, para reducir el riesgo de chocar con el límite de
    peticiones por minuto de la cuota gratuita."""
    resultados_archivos = []  # uno por PDF subido
    asignaciones_por_item = {}  # item -> lista de nombres finales ya usados (para numerar duplicados)
    archivos_para_zip = []  # (nombre_final, bytes)

    total = len(archivos_con_bytes)
    for idx, (nombre_archivo, bytes_pdf) in enumerate(archivos_con_bytes):
        if callback_progreso:
            callback_progreso(idx, total, nombre_archivo)
        if idx > 0 and segundos_pausa:
            time.sleep(segundos_pausa)

        try:
            texto_pdf = _extraer_texto_pdf(bytes_pdf)
            if len(texto_pdf) < 30:
                # Probablemente escaneado: en vez de descartarlo, se le manda
                # el PDF directo a Gemini para que lo lea como imagen.
                analisis = _analizar_documento_dossier_dm("", items_aplicables, pdf_bytes=bytes_pdf)
            else:
                analisis = _analizar_documento_dossier_dm(texto_pdf, items_aplicables)
        except Exception as e:
            resultados_archivos.append({
                "Archivo_Original": nombre_archivo, "Item": "-", "Documento": "-",
                "Conforme": "-", "Comentario": f"❌ Error analizando con IA: {e}",
                "Nombre_Final": None
            })
            continue

        item_num = analisis.get("item")
        conforme = analisis.get("conforme")
        comentario = (analisis.get("comentario") or "").strip()

        item_info = next((it for it in items_aplicables if it["item"] == item_num), None)

        if item_info is None:
            resultados_archivos.append({
                "Archivo_Original": nombre_archivo, "Item": "-", "Documento": "Sin clasificar",
                "Conforme": "-", "Comentario": comentario or "No se identificó a qué ítem del checklist corresponde.",
                "Nombre_Final": None
            })
            archivos_para_zip.append((f"SIN CLASIFICAR - {nombre_archivo}", bytes_pdf))
            continue

        # Nombre final, manejando duplicados (dos archivos para el mismo ítem)
        base_nombre = f"{item_info['item']}. {item_info['sigla']}"
        usados = asignaciones_por_item.setdefault(item_info["item"], [])
        if not usados:
            nombre_final = base_nombre
        else:
            nombre_final = f"{base_nombre} ({len(usados) + 1})"
        usados.append(nombre_final)

        if conforme is True:
            estado_conforme = "✅ Conforme"
        elif conforme is False:
            estado_conforme = "⚠ Con observación"
        else:
            estado_conforme = "❓ No determinable"

        resultados_archivos.append({
            "Archivo_Original": nombre_archivo, "Item": item_info["item"], "Documento": item_info["titulo"],
            "Conforme": estado_conforme, "Comentario": comentario or "-",
            "Nombre_Final": f"{nombre_final}.pdf"
        })
        archivos_para_zip.append((f"{nombre_final}.pdf", bytes_pdf))

    # Resumen de cobertura: qué ítems del checklist aplicable quedaron cubiertos
    items_cubiertos = set(asignaciones_por_item.keys())
    resumen_cobertura = []
    for it in items_aplicables:
        cubierto = it["item"] in items_cubiertos
        resumen_cobertura.append({
            "Item": it["item"], "Documento": it["titulo"], "Sigla": it["sigla"],
            "Estado": "✅ Subido" if cubierto else "❌ FALTA"
        })

    return resultados_archivos, resumen_cobertura, archivos_para_zip


# ==========================================================
# CREACIÓN DE DOSSIER — MODIFICACIONES AUTOMÁTICAS
# ==========================================================
# Estructura tomada de la pestaña "MODIFICACIONES AUTOMATICAS" del formato
# ASS-RSA-FM007 v.17 (filas 13-189). A diferencia de (DM), aquí no hay una
# numeración única 1-20: cada código (o grupo de códigos que comparten
# requisitos) tiene su propio bloque de documentos. El ítem "Formulario
# debidamente diligenciado" (aplica a todas las modificaciones) se omite
# por la misma razón que en (DM). Los otros 2 documentos universales
# (Comprobante de pago, Poder si aplica) sí se mantienen.

CODIGOS_MOD_LEGAL = [
    ("TITULAR",         [("A", "Cambio"), ("B", "Cambio de Razón Social"), ("C", "Adición"), ("D", "Cambio de Domicilio")]),
    ("FABRICANTE",      [("E", "Cambio"), ("F", "Cambio de Razón Social"), ("G", "Cambio de Domicilio"), ("H", "Adición"), ("I", "Exclusión")]),
    ("IMPORTADOR",      [("J", "Cambio"), ("K", "Cambio de Razón Social"), ("L", "Cambio de Domicilio"), ("M", "Adición"), ("N", "Exclusión")]),
    ("ACONDICIONADOR",  [("Ñ1", "Cambio"), ("Ñ2", "Cambio de Razón Social"), ("Ñ3", "Cambio de Domicilio"), ("Ñ4", "Adición"), ("Ñ5", "Exclusión")]),
]

CODIGOS_MOD_TECNICO = [
    ("O1", "Cambio del Nombre del Producto"),
    ("O2", "Cambio de Nombre Genérico"),
    ("P1", "Presentación Comercial — Adición"),
    ("P2", "Presentación Comercial — Cambio"),
    ("P3", "Presentación Comercial — Exclusión"),
    ("Q1", "Sistemas y Subsistemas — Adición"),
    ("Q2", "Sistemas y Subsistemas — Exclusión"),
    ("R1", "Material de Envase — Adición"),
    ("R2", "Material de Envase — Cambio"),
    ("R3", "Material de Envase — Exclusión"),
    ("S1", "Etiquetas/Insertos/Stickers — Adición"),
    ("S2", "Etiquetas/Insertos/Stickers — Cambio"),
    ("S3", "Etiquetas/Insertos/Stickers — Exclusión"),
    ("T1", "Vida Útil — Adición"),
    ("T2", "Vida Útil — Cambio"),
    ("T3", "Vida Útil — Exclusión"),
    ("U1", "Marca — Adición"),
    ("U2", "Marca — Cambio"),
    ("U3", "Marca — Exclusión"),
    ("V",  "Cambio de la Modalidad"),
    ("W1", "Indicaciones de Uso — Adición"),
    ("W2", "Indicaciones de Uso — Cambio"),
    ("W3", "Indicaciones de Uso — Exclusión"),
    ("X",  "Cambio de la Clasificación de Riesgo"),
    ("Y1", "Adición de Referencias"),
    ("Y2", "Exclusión de Referencias"),
    ("Z1", "Observaciones/Advertencias — Adición"),
    ("Z2", "Observaciones/Advertencias — Cambio"),
    ("Z3", "Observaciones/Advertencias — Exclusión"),
]

DOCS_UNIVERSALES_MOD = [
    {"sigla": "PAGO",  "documento": "Comprobante de pago",
     "descripcion": "Comprobante de pago por concepto del trámite en original por la tarifa legal correspondiente."},
    {"sigla": "PODER", "documento": "Poder (si aplica)",
     "descripcion": "Si la solicitud es presentada por un apoderado: poder especial (poderdante, abogado, trámites facultados) o general (escritura pública o certificado de existencia/representación legal). Si fue otorgado en el extranjero debe estar consularizado/legalizado o apostillado."},
]

BLOQUES_MOD = {
    "A": {"titulo": "Cambio de Titular", "codigos": ["A"], "documentos": [
        {"sigla": "CESION", "documento": "Documento de Cesión",
         "descripcion": "Debe indicar (conjunta o separadamente) la intención de transferir y aceptar la cesión. Solo el titular del registro puede cederlo. Debe identificar plenamente el registro (número, expediente, nombre del producto, marca) y estar firmado por el representante legal del cedente y del cesionario."},
        {"sigla": "AUT FABRICANTE", "documento": "Autorización del Fabricante o su Autorizado",
         "descripcion": "Documento expedido por el fabricante o su autorizado, estableciendo la relación entre el cesionario y el fabricante responsable."},
        {"sigla": "ERL", "documento": "Existencia y Representación Legal",
         "descripcion": "Nacionales: validar en RUES (rues.org.co). Extranjeras: documento de autoridad competente del país de origen (no vale uno emitido por el mismo titular/fabricante)."},
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "En el ítem 2.2: señalar la letra del motivo, qué figura actualmente en el registro, y cómo debe quedar en la resolución."},
    ]},
    "BFKÑ2": {"titulo": "Cambio de Razón Social (Titular/Fabricante/Importador/Acondicionador)", "codigos": ["B", "F", "K", "Ñ2"], "documentos": [
        {"sigla": "ERL", "documento": "Existencia y Representación Legal",
         "descripcion": "Nacionales: validar cambio de razón social en RUES. Extranjeras: documento de autoridad competente del país de origen, o en su defecto CVL que refleje el nuevo nombre, acompañado de declaración del fabricante."},
        {"sigla": "ETIQUETA STICKER", "documento": "Etiqueta del Fabricante y/o Sticker del Importador",
         "descripcion": "Evidenciar el cambio de razón social en las etiquetas del fabricante, o en el sticker del importador (nombre, domicilio, número de registro). No se aceptan etiquetas con cambios distintos a los ya autorizados."},
    ]},
    "C": {"titulo": "Adición de Titular", "codigos": ["C"], "documentos": [
        {"sigla": "CESION", "documento": "Documento de Cesión",
         "descripcion": "Mismos requisitos que para Cambio de Titular: intención de transferir/aceptar, identificación plena del registro, firmado por representantes legales de cedente y cesionario."},
        {"sigla": "AUT FABRICANTE", "documento": "Autorización del Fabricante o su Autorizado",
         "descripcion": "Documento expedido por el fabricante o su autorizado, estableciendo la relación entre el cesionario y el fabricante responsable."},
        {"sigla": "ERL", "documento": "Existencia y Representación Legal",
         "descripcion": "Nacionales: validar en RUES. Extranjeras: documento de autoridad competente del país de origen."},
    ]},
    "DGLÑ3": {"titulo": "Cambio de Domicilio (Titular/Fabricante/Importador/Acondicionador)", "codigos": ["D", "G", "L", "Ñ3"], "documentos": [
        {"sigla": "ERL", "documento": "Existencia y Representación Legal",
         "descripcion": "Nacionales: validar cambio de domicilio en RUES. Extranjeras: documento de autoridad competente, o CVL con el nuevo domicilio acompañado de declaración del fabricante/titular."},
        {"sigla": "ETIQUETA STICKER", "documento": "Etiqueta del Fabricante y/o Sticker del Importador",
         "descripcion": "Evidenciar la nueva dirección en las etiquetas (fabricante) o rótulo/sticker (importador)."},
        {"sigla": "CCAA", "documento": "Certificado de Capacidad de Almacenamiento y/o Acondicionamiento",
         "descripcion": "Para cambio de domicilio de importador y acondicionador. Debe estar vigente; se valida con las bases de la Dirección de Dispositivos Médicos."},
    ]},
    "E": {"titulo": "Cambio de Fabricante", "codigos": ["E"], "documentos": [
        {"sigla": "CERT FABRICANTE", "documento": "Certificación del Fabricante",
         "descripcion": "Indicar el nombre del producto, precisar que mantiene sus características autorizadas, y estar rotulado y firmado por el fabricante."},
        {"sigla": "BPM SGC", "documento": "Certificación del Sistema de Gestión de Calidad / BPM o equivalente",
         "descripcion": "Nacionales: validar en RUES / bases de Certificaciones. Extranjeras: certificado de calidad (ISO 13485, ISO 9001, etc.) de autoridad competente, no emitido por el mismo titular/fabricante."},
        {"sigla": "CVL", "documento": "Certificado de Venta Libre",
         "descripcion": "Expedido por entidad competente, indicando el fabricante a cambiar y el producto con referencias/modelos autorizados. Vigencia 1 año si no se declara otra. Consularizado/legalizado o apostillado, con traducción oficial."},
        {"sigla": "ETIQUETA FABRICANTE", "documento": "Etiqueta del Fabricante",
         "descripcion": "Tal como provienen del país de origen: nombre y domicilio del fabricante, nombre del producto con referencias/modelos autorizados."},
        {"sigla": "INSERTOS", "documento": "Insertos Originales",
         "descripcion": "Nombre del producto, indicaciones, contraindicaciones y advertencias autorizadas; idioma original y castellano; información del fabricante con domicilio."},
        {"sigla": "REL COMERCIAL FABR", "documento": "Documento de relación comercial entre el fabricante autorizado y el nuevo",
         "descripcion": "Nacionales: contrato de maquila entre ambos fabricantes. Extranjeras: contrato de maquila, certificado de casa matriz (filiales/subsidiarias), o CVL que consigne fabricante legal y planta."},
    ]},
    "H": {"titulo": "Adición de Fabricante", "codigos": ["H"], "documentos": [
        {"sigla": "ERL", "documento": "Existencia y Representación Legal",
         "descripcion": "Nacionales: validar en RUES. Extranjeras: documento de autoridad competente del país de origen."},
        {"sigla": "BPM SGC", "documento": "Certificación del Sistema de Gestión de Calidad / BPM o equivalente",
         "descripcion": "Nacionales: validar en bases de Certificaciones. Extranjeras: certificado de calidad (ISO 13485, ISO 9001, etc.) de autoridad competente."},
        {"sigla": "CERT FABRICANTE", "documento": "Certificación del Fabricante",
         "descripcion": "Indicar el nombre del producto, precisar que mantiene sus características autorizadas, y estar rotulado y firmado por el fabricante."},
        {"sigla": "CVL", "documento": "Certificado de Venta Libre",
         "descripcion": "Expedido por entidad competente, indicando el fabricante y producto con referencias/modelos autorizados. Vigencia 1 año si no declara otra, consularizado/legalizado/apostillado con traducción."},
        {"sigla": "ETIQUETA FABRICANTE", "documento": "Etiqueta del Fabricante",
         "descripcion": "Tal como provienen del país de origen, con nombre/domicilio del fabricante y producto con referencias/modelos autorizados."},
        {"sigla": "REL COMERCIAL FABR", "documento": "Documento de relación comercial entre el fabricante autorizado y el nuevo a adicionar",
         "descripcion": "Nacionales: contrato de maquila. Extranjeras: contrato de maquila, certificado de casa matriz, o CVL que consigne fabricante legal y planta."},
    ]},
    "INÑ5": {"titulo": "Exclusión de Fabricante/Importador/Acondicionador", "codigos": ["I", "N", "Ñ5"], "documentos": [
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "En el ítem 2.2: señalar la letra del motivo, qué figura actualmente en el registro, y cómo debe quedar en la resolución."},
    ]},
    "JMÑ1Ñ4": {"titulo": "Adición o Cambio de Importador/Acondicionador", "codigos": ["J", "M", "Ñ1", "Ñ4"], "documentos": [
        {"sigla": "AUT TITULAR", "documento": "Autorización del Titular",
         "descripcion": "Indicar nombre y domicilio del importador, roles/actividades que desempeñará, firmada y autorizada por el titular del registro/permiso."},
        {"sigla": "ERL", "documento": "Existencia y Representación Legal",
         "descripcion": "Nacionales: validar en RUES."},
        {"sigla": "CCAA", "documento": "Certificado de Capacidad de Almacenamiento y/o Acondicionamiento",
         "descripcion": "Debe estar vigente, validado con las bases de la Dirección de Dispositivos Médicos."},
        {"sigla": "STICKER IMPORTADOR", "documento": "Sticker o Rótulo Importador",
         "descripcion": "Datos del nuevo importador con domicilio, nombre del producto, modelo/referencias, número de registro/permiso. No puede tapar información del fabricante."},
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente, y cómo debe quedar en la resolución. Diligenciar dirección/domicilio completo del importador y acondicionador."},
    ]},
    "O": {"titulo": "Cambio del Nombre del Producto / Nombre Genérico", "codigos": ["O1", "O2"], "documentos": [
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, el nombre actual autorizado, y cómo debe quedar en la resolución. Aclarar si el cambio es de nombre del producto o nombre genérico."},
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Carta del titular evidenciando la justificación del cambio de nombre del producto."},
        {"sigla": "CVL DECL CONFORMIDAD", "documento": "Certificado de Venta Libre y Declaración de Conformidad",
         "descripcion": "Importados: el nombre debe coincidir con el CVL o la Declaración de Conformidad del fabricante. Nacionales: Declaración de Conformidad del Fabricante Nacional. CVL: expedido por entidad competente, vigencia 1 año si no declara otra, consularizado/legalizado/apostillado con traducción."},
        {"sigla": "INSERTOS", "documento": "Insertos Originales",
         "descripcion": "Nuevo nombre del producto, indicaciones, contraindicaciones y advertencias autorizadas; idioma original y castellano; información del fabricante con domicilio."},
        {"sigla": "ETIQUETAS STICKER", "documento": "Etiquetas y/o Sticker",
         "descripcion": "Etiquetas del fabricante y sticker del importador con el nuevo nombre, manteniendo las demás condiciones autorizadas."},
    ]},
    "P": {"titulo": "Presentación Comercial (Adición/Cambio/Exclusión)", "codigos": ["P1", "P2", "P3"], "documentos": [
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente, y la cantidad con unidades como se comercializa (caja por unidad, blíster, set, etc.). Si incluye muestras gratis, especificarlo."},
        {"sigla": "INSERTOS", "documento": "Insertos Originales",
         "descripcion": "Nombre del producto con sus presentaciones comerciales, indicaciones/contraindicaciones/advertencias autorizadas, idioma original y castellano, información del fabricante."},
        {"sigla": "ETIQUETA ORIGINAL", "documento": "Etiqueta Original",
         "descripcion": "Etiquetas del fabricante con las nuevas presentaciones comerciales, manteniendo las demás condiciones autorizadas."},
    ]},
    "Q": {"titulo": "Sistemas y Subsistemas (partes de Equipos Biomédicos)", "codigos": ["Q1", "Q2"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Motivo de la adición de sistemas/subsistemas, precisando diferencias entre lo autorizado y lo que se quiere adicionar."},
        {"sigla": "CATALOGOS", "documento": "Catálogos",
         "descripcion": "Deben relacionar los subsistemas (partes) a adicionar, indicando el folio donde se evidencian."},
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente, y cómo debe quedar en la resolución."},
    ]},
    "R": {"titulo": "Material de Envase Primario/Secundario/Empaque", "codigos": ["R1", "R2", "R3"], "documentos": [
        {"sigla": "ESTUDIOS TECNICOS", "documento": "Estudios Técnicos",
         "descripcion": "Emitidos por el fabricante, justificando el cambio de envase y garantizando integridad del producto: parámetros, especificaciones y rangos de aceptabilidad (certificado de análisis o informe de pruebas)."},
        {"sigla": "ESTUDIOS ESTABILIDAD", "documento": "Estudios de Estabilidad",
         "descripcion": "Si la vida útil depende del empaque que se cambia: estudios que demuestren la vida útil aprobada dentro del nuevo empaque (metodología, resultados, conclusiones)."},
        {"sigla": "ESPEC TECNICAS", "documento": "Especificaciones Técnicas",
         "descripcion": "Documento del fabricante con las especificaciones de los nuevos materiales de envase, o declaración certificando dichas especificaciones."},
        {"sigla": "ETIQUETA ORIGINAL", "documento": "Etiqueta Original",
         "descripcion": "Etiquetas del fabricante con el nuevo material de envase primario/secundario o empaque."},
    ]},
    "S": {"titulo": "Etiquetas, Stickers e Insertos (Adición/Cambio/Exclusión)", "codigos": ["S1", "S2", "S3"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Justificación descriptiva del cambio, adición y/o exclusión de etiquetas, stickers o insertos."},
        {"sigla": "INSERTOS MANUALES", "documento": "Insertos o Manuales",
         "descripcion": "Para adición o cambio: inserto/manual donde se evidencien los cambios (si aplica)."},
        {"sigla": "ETIQUETA STICKER", "documento": "Etiqueta o Sticker",
         "descripcion": "Debe evidenciar lo descrito en el documento justificativo."},
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente, y descripción de los cambios (no citar folios ni incluir imágenes)."},
    ]},
    "T": {"titulo": "Vida Útil (Adición/Cambio/Exclusión)", "codigos": ["T1", "T2", "T3"], "documentos": [
        {"sigla": "ESTUDIOS ESTABILIDAD", "documento": "Estudios de Estabilidad (Dispositivos Médicos)",
         "descripcion": "Estudios que validen la vida útil atribuida: resumen del método, verificación, validación y resultado final."},
        {"sigla": "DECL FABR ESTABILIDAD", "documento": "Declaración del Fabricante y Estudios de Estabilidad (Equipos Biomédicos)",
         "descripcion": "Estudios de estabilidad que validen la vida útil; si no se puede sustentar, declaración del fabricante certificando la vida útil del equipo (también aplica a accesorios/DM estériles usados con el equipo)."},
    ]},
    "U": {"titulo": "Marca (Adición/Cambio/Exclusión)", "codigos": ["U1", "U2", "U3"], "documentos": [
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente, y cómo debe quedar en la resolución."},
        {"sigla": "ETIQUETA ORIGINAL", "documento": "Etiqueta Original",
         "descripcion": "Etiquetas originales donde se evidencie el cambio o adición de marca."},
    ]},
    "V": {"titulo": "Cambio de la Modalidad del Registro Sanitario", "codigos": ["V"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Justificación del cambio de modalidad. Solo se permite cambiar de 'importar y vender' a 'importar, empacar y vender'; para otras modalidades se requiere registro/permiso nuevo."},
        {"sigla": "CCAA CONDICIONES", "documento": "Certificado de Capacidad de Almacenamiento/Acondicionamiento o Condiciones Sanitarias",
         "descripcion": "Validado con las bases del Instituto; aportar el radicado del documento."},
    ]},
    "W": {"titulo": "Indicaciones de Uso (Adición/Cambio/Exclusión)", "codigos": ["W1", "W2", "W3"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Justificación de la adición, cambio o exclusión de indicaciones de uso. No puede afectar diseño/seguridad ya autorizados (de lo contrario se requiere registro nuevo)."},
        {"sigla": "INSERTO MANUALES", "documento": "Inserto o Manuales",
         "descripcion": "El uso debe estar acorde con el inserto/manual de los modelos/referencias aprobadas."},
        {"sigla": "ETIQUETA ORIGINAL", "documento": "Etiqueta Original",
         "descripcion": "Si la indicación de uso está en las etiquetas, deben actualizarse también."},
    ]},
    "X": {"titulo": "Cambio de la Clasificación de Riesgo", "codigos": ["X"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Justificación del cambio de clasificación de riesgo, expedida por el titular del registro/permiso."},
        {"sigla": "DOC TECNICOS", "documento": "Documentos Técnicos",
         "descripcion": "DM riesgo I→IIA: información científica de seguridad (evaluación biológica) y análisis de riesgos del fabricante. DM IIA→IIB/III: estudios clínicos. EB I→IIA: pruebas eléctricas/compatibilidad electromagnética, evaluación biológica de accesorios en contacto con paciente, análisis de riesgos. EB IIA→IIB/III: estudios clínicos, certificado de estándares de calidad, datos de la IPS donde se instalará, declaración del fabricante/representante (no en experimentación, usos, soporte de insumos/mantenimiento 5 años, capacitación, manuales en español)."},
        {"sigla": "ETIQUETA INSERTO", "documento": "Etiqueta Original e Inserto",
         "descripcion": "Para EB que cambian de IIA a IIB/III: sticker del importador indicando Permiso de Comercialización y nomenclatura EBC."},
    ]},
    "Y1": {"titulo": "Adición de Referencias y/o Modelos", "codigos": ["Y1"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Justificación de la adición de referencias, destacando diferencias con las ya registradas, manteniendo misma indicación de uso y principio de funcionamiento."},
        {"sigla": "CVL", "documento": "Certificado de Venta Libre",
         "descripcion": "Importados: debe evidenciar las nuevas referencias/modelos, nombre del producto, fabricante. Vigencia 1 año si no declara otra, consularizado/legalizado/apostillado con traducción."},
        {"sigla": "DECL CONFORMIDAD", "documento": "Declaración de Conformidad",
         "descripcion": "DM: si el CVL solo declara familias, declaración del fabricante indicando que las subfamilias coinciden con las referencias a adicionar. EB: declaración de cumplimiento de normas internacionales con el nombre del equipo y modelos/referencias a adicionar."},
        {"sigla": "CATALOGOS", "documento": "Catálogos",
         "descripcion": "Deben contener las referencias/modelos a adicionar, con la misma indicación de uso autorizada."},
        {"sigla": "ESTUDIOS TECNICOS", "documento": "Estudios Técnicos y Comprobaciones Analíticas",
         "descripcion": "Certificado de análisis del producto terminado (especificaciones, rangos de aceptación) o resumen de verificación/validación del diseño, para las referencias a adicionar."},
        {"sigla": "ETIQUETA INSERTO", "documento": "Etiqueta Original e Inserto",
         "descripcion": "Etiquetas del fabricante con nombre del producto, referencias/modelos, fabricante, para las referencias que se desean adicionar."},
    ]},
    "Y2": {"titulo": "Exclusión de Referencias y/o Modelos", "codigos": ["Y2"], "documentos": [
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente en el registro, y cómo debe quedar en la resolución."},
    ]},
    "Z": {"titulo": "Observaciones, Advertencias, Contraindicaciones y Precauciones", "codigos": ["Z1", "Z2", "Z3"], "documentos": [
        {"sigla": "DOC JUSTIFICATIVO", "documento": "Documento Justificativo",
         "descripcion": "Justificación de la adición de observaciones/advertencias, destacando diferencias con lo ya registrado."},
        {"sigla": "DILIG FORMULARIO", "documento": "Diligenciamiento del Formulario",
         "descripcion": "Señalar la letra del motivo, qué figura actualmente, y cómo debe quedar en la resolución."},
        {"sigla": "ETIQUETA INSERTO", "documento": "Etiqueta Original e Inserto",
         "descripcion": "De las observaciones/advertencias a adicionar. No aplica para exclusión."},
    ]},
}


def _obtener_bloques_desde_codigos(codigos_elegidos):
    """Dado un conjunto de códigos elegidos por el usuario (ej: ['Y1','H']),
    devuelve la lista de bloques únicos que se activan (un código puede
    pertenecer a un bloque compartido con otros, ej. 'B' activa el mismo
    bloque que 'F','K','Ñ2')."""
    bloques_activados = []
    ids_ya_incluidos = set()
    for bloque_id, info in BLOQUES_MOD.items():
        if any(c in codigos_elegidos for c in info["codigos"]) and bloque_id not in ids_ya_incluidos:
            bloques_activados.append({"bloque_id": bloque_id, **info})
            ids_ya_incluidos.add(bloque_id)
    return bloques_activados


def _analizar_documento_modificacion(texto_pdf, candidatos, pdf_bytes=None):
    """Análogo a _analizar_documento_dossier_dm pero para Modificaciones
    Automáticas, donde los candidatos vienen identificados por un id
    compuesto (bloque + documento) en vez de un número de ítem único.

    Si 'pdf_bytes' viene informado (PDF escaneado, sin texto extraíble),
    se adjunta el archivo directamente para que Gemini lo lea como imagen."""
    lista_candidatos = "\n".join(
        f"{c['id']}. [{c['bloque_titulo']}] {c['documento']}: {c['descripcion']}" for c in candidatos
    )
    system_prompt = (
        "Eres un experto en trámites regulatorios del INVIMA (Colombia) para "
        "modificaciones automáticas de registros sanitarios de dispositivos "
        "médicos, con base en el Decreto 4725 de 2005 y el Formato Único "
        "ASS-RSA-FM007.\n\n"
        "Te doy una lista de documentos requeridos (con un identificador único, "
        "el bloque/tipo de modificación al que pertenecen, y los requisitos "
        "exactos que deben cumplir), y un documento que el usuario subió — puede "
        "venir como texto extraído de un PDF (el orden de las líneas puede salir "
        "desordenado por la extracción automática), o como el archivo PDF "
        "adjunto directamente (cuando está escaneado, en cuyo caso debes leerlo "
        "visualmente como si fuera una imagen).\n\n"
        "1. Determina a cuál identificador de la lista corresponde este documento, "
        "según su CONTENIDO (no el nombre del archivo). Si no corresponde "
        "claramente a ninguno, indica null.\n"
        "2. Evalúa si el documento CUMPLE lo exigido para ese ítem (vigencias, "
        "firmas, datos exigidos, etc., en la medida en que el contenido lo "
        "permita determinar). Si encuentras algo claramente mal o faltante, "
        "indícalo.\n"
        "3. Si el contenido es muy corto, está en blanco, o no se puede "
        "interpretar bien (incluso como imagen), dilo y usa "
        "conforme='no_determinable'.\n\n"
        f"LISTA DE DOCUMENTOS REQUERIDOS:\n{lista_candidatos}\n\n"
        "Responde ÚNICAMENTE con un JSON con este formato exacto, sin texto "
        "adicional, sin comentarios y sin marcado markdown (sin ```):\n"
        '{"id": "id_o_null", "confianza": "alta|media|baja", '
        '"conforme": true_o_false_o_"no_determinable", "comentario": "explicación breve en español, máximo 3 líneas"}'
    )
    mensaje_usuario = texto_pdf[:15000] if texto_pdf else (
        "(Este documento no tiene texto extraíble por métodos normales — "
        "probablemente está escaneado como imagen. Léelo directamente del "
        "archivo PDF adjunto.)"
    )
    respuesta_texto = _llamar_gemini_api(
        system_prompt=system_prompt,
        mensajes=[{"role": "user", "content": mensaje_usuario}],
        modelo=MODELO_IA_CALIDAD,
        max_tokens=500,
        pdf_bytes=pdf_bytes,
    )
    texto_json = respuesta_texto.strip()
    if texto_json.startswith("```"):
        texto_json = texto_json.strip("`")
        if texto_json.lower().startswith("json"):
            texto_json = texto_json[4:]
    inicio = texto_json.find("{")
    fin = texto_json.rfind("}")
    if inicio != -1 and fin != -1:
        texto_json = texto_json[inicio:fin + 1]
    return json.loads(texto_json)


def _procesar_documentos_modificacion(archivos_con_bytes, bloques_activados, callback_progreso=None,
                                       segundos_pausa=1.5):
    """Analiza cada PDF y lo asigna al documento que mejor le corresponde,
    entre TODOS los documentos de los bloques activados más los 2
    documentos universales (Pago, Poder). Organiza el resultado en
    carpetas por código dentro del .zip final.

    'archivos_con_bytes' es una lista de tuplas (nombre, bytes) — permite
    reintentar solo los archivos que fallaron por límite de cuota de
    Gemini sin tener que volver a subirlos. 'segundos_pausa' espacía las
    llamadas a Gemini para reducir el riesgo de chocar con el límite de
    peticiones por minuto."""
    candidatos = []
    for bloque in bloques_activados:
        nombre_carpeta_bloque = f"{'-'.join(bloque['codigos'])} {bloque['titulo']}"
        for idx_doc, doc in enumerate(bloque["documentos"]):
            candidatos.append({
                "id": f"{bloque['bloque_id']}::{idx_doc}",
                "bloque_id": bloque["bloque_id"], "bloque_titulo": bloque["titulo"],
                "carpeta": nombre_carpeta_bloque,
                "documento": doc["documento"], "sigla": doc["sigla"], "descripcion": doc["descripcion"],
            })
    for idx_doc, doc in enumerate(DOCS_UNIVERSALES_MOD):
        candidatos.append({
            "id": f"UNIVERSAL::{idx_doc}",
            "bloque_id": "UNIVERSAL", "bloque_titulo": "Documentos para todas las modificaciones",
            "carpeta": "DOCUMENTOS GENERALES",
            "documento": doc["documento"], "sigla": doc["sigla"], "descripcion": doc["descripcion"],
        })

    resultados_archivos = []
    asignaciones_por_id = {}
    archivos_para_zip = []

    total = len(archivos_con_bytes)
    for idx, (nombre_archivo, bytes_pdf) in enumerate(archivos_con_bytes):
        if callback_progreso:
            callback_progreso(idx, total, nombre_archivo)
        if idx > 0 and segundos_pausa:
            time.sleep(segundos_pausa)

        try:
            texto_pdf = _extraer_texto_pdf(bytes_pdf)
            if len(texto_pdf) < 30:
                # Probablemente escaneado: se manda el PDF directo a Gemini
                # para que lo lea como imagen, en vez de descartarlo.
                analisis = _analizar_documento_modificacion("", candidatos, pdf_bytes=bytes_pdf)
            else:
                analisis = _analizar_documento_modificacion(texto_pdf, candidatos)
        except Exception as e:
            resultados_archivos.append({
                "Archivo_Original": nombre_archivo, "Bloque": "-", "Documento": "-",
                "Conforme": "-", "Comentario": f"❌ Error analizando con IA: {e}",
                "Nombre_Final": None
            })
            continue

        id_match = analisis.get("id")
        conforme = analisis.get("conforme")
        comentario = (analisis.get("comentario") or "").strip()
        candidato_info = next((c for c in candidatos if c["id"] == id_match), None)

        if candidato_info is None:
            resultados_archivos.append({
                "Archivo_Original": nombre_archivo, "Bloque": "-", "Documento": "Sin clasificar",
                "Conforme": "-", "Comentario": comentario or "No se identificó a qué documento corresponde.",
                "Nombre_Final": f"SIN CLASIFICAR - {nombre_archivo}"
            })
            archivos_para_zip.append((f"SIN CLASIFICAR - {nombre_archivo}", bytes_pdf))
            continue

        base_nombre = f"{candidato_info['carpeta']}/{candidato_info['sigla']}"
        usados = asignaciones_por_id.setdefault(id_match, [])
        nombre_final = base_nombre if not usados else f"{base_nombre} ({len(usados) + 1})"
        usados.append(nombre_final)

        if conforme is True:
            estado_conforme = "✅ Conforme"
        elif conforme is False:
            estado_conforme = "⚠ Con observación"
        else:
            estado_conforme = "❓ No determinable"

        resultados_archivos.append({
            "Archivo_Original": nombre_archivo, "Bloque": candidato_info["bloque_titulo"],
            "Documento": candidato_info["documento"], "Conforme": estado_conforme, "Comentario": comentario or "-",
            "Nombre_Final": f"{nombre_final}.pdf"
        })
        archivos_para_zip.append((f"{nombre_final}.pdf", bytes_pdf))

    ids_cubiertos = set(asignaciones_por_id.keys())
    resumen_cobertura = []
    for c in candidatos:
        resumen_cobertura.append({
            "Carpeta": c["carpeta"], "Documento": c["documento"], "Sigla": c["sigla"],
            "Estado": "✅ Subido" if c["id"] in ids_cubiertos else "❌ FALTA"
        })

    return resultados_archivos, resumen_cobertura, archivos_para_zip


def _recalcular_cobertura_modificacion(resultados, bloques_activados):
    """Recalcula la tabla de cobertura del checklist a partir de una lista
    de resultados (por ejemplo, después de fusionar un reintento de los
    archivos que fallaron), sin necesidad de volver a llamar a la IA."""
    cubiertos = set(
        (r.get("Bloque"), r.get("Documento")) for r in resultados
        if r.get("Documento") and r.get("Documento") not in ("-", "Sin clasificar")
    )
    resumen = []
    for bloque in bloques_activados:
        carpeta = f"{'-'.join(bloque['codigos'])} {bloque['titulo']}"
        for doc in bloque["documentos"]:
            clave = (bloque["titulo"], doc["documento"])
            resumen.append({
                "Carpeta": carpeta, "Documento": doc["documento"], "Sigla": doc["sigla"],
                "Estado": "✅ Subido" if clave in cubiertos else "❌ FALTA"
            })
    for doc in DOCS_UNIVERSALES_MOD:
        clave = ("Documentos para todas las modificaciones", doc["documento"])
        resumen.append({
            "Carpeta": "DOCUMENTOS GENERALES", "Documento": doc["documento"], "Sigla": doc["sigla"],
            "Estado": "✅ Subido" if clave in cubiertos else "❌ FALTA"
        })
    return resumen


def _recalcular_cobertura_dm(resultados, items_aplicables):
    """Análogo a _recalcular_cobertura_modificacion pero para (DM), donde
    la cobertura se identifica por número de ítem en vez de (bloque,
    documento)."""
    items_cubiertos = set(
        r.get("Item") for r in resultados
        if r.get("Item") not in (None, "-") and r.get("Documento") not in (None, "-", "Sin clasificar")
    )
    resumen = []
    for it in items_aplicables:
        resumen.append({
            "Item": it["item"], "Documento": it["titulo"], "Sigla": it["sigla"],
            "Estado": "✅ Subido" if it["item"] in items_cubiertos else "❌ FALTA"
        })
    return resumen


def _construir_zip_desde_resultados(resultados, bytes_por_archivo):
    """Reconstruye la lista de (nombre_final, bytes) a partir de una lista
    de resultados ya fusionada (original + reintentos), usando el campo
    'Nombre_Final' de cada fila y los bytes originales cacheados por
    nombre de archivo. Evita tener que hacer cirugía manual sobre listas
    de tuplas al fusionar un reintento con los resultados anteriores."""
    archivos_zip = []
    for r in resultados:
        nombre_final = r.get("Nombre_Final")
        nombre_original = r.get("Archivo_Original")
        if nombre_final and nombre_original in bytes_por_archivo:
            archivos_zip.append((nombre_final, bytes_por_archivo[nombre_original]))
    return archivos_zip


def _analizar_zip_remisiones(bytes_zip, token, carpeta_raiz_id, callback_progreso=None):
    """FASE 1: analiza el .zip de remisiones con IA y arma la lista de
    'grupos' (remisión + equipo encontrado, con sus archivos disponibles
    en Drive), SIN COPIAR nada todavía. El usuario revisa y marca/desmarca
    qué archivos quiere antes de confirmar la copia real (ver
    _ejecutar_copia_seleccionada más abajo). 'callback_progreso(indice,
    total, nombre_archivo)' se llama antes de procesar cada PDF."""
    grupos = []
    informativas = []  # casos sin coincidencia, sin texto, o con error (no requieren selección)

    arbol_referencias = _construir_arbol_referencias_drive(token, carpeta_raiz_id)
    if not arbol_referencias:
        return {"grupos": [], "informativas": [{
            "Remision": "-", "Cliente": "-", "Equipo": "-", "Referencia": "-",
            "Estado": "⚠ No se encontró ningún equipo documentado en Drive todavía. "
                      "Sube primero la documentación de los fabricantes."
        }]}

    with zipfile.ZipFile(io.BytesIO(bytes_zip)) as zf:
        nombres_pdf = [n for n in zf.namelist() if n.lower().endswith(".pdf") and not n.endswith("/")]
        total = len(nombres_pdf)

        for idx, nombre_entrada in enumerate(nombres_pdf):
            nombre_archivo_pdf = nombre_entrada.split("/")[-1]
            if callback_progreso:
                callback_progreso(idx, total, nombre_archivo_pdf)

            try:
                bytes_pdf = zf.read(nombre_entrada)
                texto_pdf = _extraer_texto_pdf(bytes_pdf)
                if len(texto_pdf) < 30:
                    # Probablemente escaneada: se manda el PDF directo a
                    # Gemini para que lo lea como imagen, en vez de descartarla.
                    analisis = _analizar_remision_con_ia("", arbol_referencias, pdf_bytes=bytes_pdf)
                else:
                    analisis = _analizar_remision_con_ia(texto_pdf, arbol_referencias)
            except Exception as e:
                informativas.append({
                    "Remision": nombre_archivo_pdf, "Cliente": "-", "Equipo": "-", "Referencia": "-",
                    "Estado": f"❌ Error analizando con IA: {e}"
                })
                continue

            numero_pedido = (analisis.get("numero_pedido") or "").strip()
            numero_remision = (analisis.get("numero_remision") or "").strip()
            cliente = (analisis.get("cliente") or "").strip()
            items = analisis.get("items") or []

            nombre_carpeta_cliente = " ".join(p for p in [numero_pedido, numero_remision, cliente] if p)
            if not nombre_carpeta_cliente:
                nombre_carpeta_cliente = nombre_archivo_pdf

            if not items:
                informativas.append({
                    "Remision": nombre_archivo_pdf, "Cliente": cliente or "-",
                    "Equipo": "-", "Referencia": "-",
                    "Estado": "⚠ No se identificaron equipos en la tabla de esta remisión"
                })
                continue

            for idx_item, item in enumerate(items):
                descripcion = (item.get("descripcion_original") or "").strip()
                fabricante_m = (item.get("fabricante") or "").strip()
                equipo_m = (item.get("equipo") or "").strip()
                referencia_m = (item.get("referencia") or "").strip()
                coincidencia = (item.get("coincidencia") or "").strip().lower()

                if coincidencia == "sin_coincidencia" or not equipo_m or not referencia_m:
                    informativas.append({
                        "Remision": nombre_archivo_pdf, "Cliente": cliente or "-",
                        "Equipo": descripcion or "-", "Referencia": "-",
                        "Estado": "🟠 PENDIENTE: no se encontró carpeta de Drive correspondiente"
                    })
                    continue

                entrada_arbol = next(
                    (e for e in arbol_referencias
                     if e["equipo"].strip().lower() == equipo_m.lower()
                     and e["referencia"].strip().lower() == referencia_m.lower()
                     and (not fabricante_m or e["fabricante"].lower() == fabricante_m.lower())),
                    None
                )
                if entrada_arbol is None:
                    informativas.append({
                        "Remision": nombre_archivo_pdf, "Cliente": cliente or "-",
                        "Equipo": descripcion or f"{equipo_m} {referencia_m}", "Referencia": referencia_m,
                        "Estado": "🟠 PENDIENTE: la IA sugirió una carpeta que no coincide exactamente"
                    })
                    continue

                archivos_origen = _drive_listar_archivos_de_carpeta(token, entrada_arbol["folder_id"])
                if not archivos_origen:
                    informativas.append({
                        "Remision": nombre_archivo_pdf, "Cliente": cliente or "-",
                        "Equipo": equipo_m, "Referencia": referencia_m,
                        "Estado": "🟠 PENDIENTE: la carpeta de ese equipo no tiene archivos"
                    })
                    continue

                grupos.append({
                    "id_grupo": f"{idx}_{idx_item}",
                    "remision": nombre_archivo_pdf,
                    "cliente": cliente or "-",
                    "nombre_carpeta_cliente": nombre_carpeta_cliente,
                    "equipo": equipo_m,
                    "referencia": referencia_m,
                    "archivos_disponibles": [
                        {"nombre": nombre, "id": info["id"], "mimeType": info.get("mimeType", "")}
                        for nombre, info in archivos_origen.items()
                    ],
                })

    return {"grupos": grupos, "informativas": informativas}


def _ejecutar_copia_seleccionada(token, carpeta_raiz_id, grupos, obtener_seleccion_archivo):
    """FASE 2: ya con la selección de archivos confirmada por el usuario
    ('obtener_seleccion_archivo(id_grupo, id_archivo) -> bool'), crea las
    carpetas que falten y copia (descarga + sube) solo los archivos que
    quedaron marcados."""
    filas = []
    id_carpeta_final, _ = _drive_obtener_o_crear_carpeta(
        token, NOMBRE_CARPETA_FINAL_POSTVENTA, carpeta_raiz_id
    )
    cache_carpetas_cliente = {}

    for grupo in grupos:
        archivos_seleccionados = [
            a for a in grupo["archivos_disponibles"]
            if obtener_seleccion_archivo(grupo["id_grupo"], a["id"])
        ]
        if not archivos_seleccionados:
            filas.append({
                "Remision": grupo["remision"], "Cliente": grupo["cliente"],
                "Equipo": grupo["equipo"], "Referencia": grupo["referencia"],
                "Estado": "⏭ Omitido (no se seleccionó ningún archivo de este equipo)"
            })
            continue

        nombre_carpeta_cliente = grupo["nombre_carpeta_cliente"]
        if nombre_carpeta_cliente not in cache_carpetas_cliente:
            id_cliente, _ = _drive_obtener_o_crear_carpeta(token, nombre_carpeta_cliente, id_carpeta_final)
            cache_carpetas_cliente[nombre_carpeta_cliente] = id_cliente
        id_carpeta_cliente = cache_carpetas_cliente[nombre_carpeta_cliente]

        nombre_subcarpeta_equipo = f"{grupo['equipo']} - {grupo['referencia']}"
        id_subcarpeta_equipo, _ = _drive_obtener_o_crear_carpeta(
            token, nombre_subcarpeta_equipo, id_carpeta_cliente
        )

        copiados = 0
        errores_copia = []
        for archivo in archivos_seleccionados:
            try:
                contenido = _drive_descargar_archivo(token, archivo["id"])
                mimetype = archivo.get("mimeType") or mimetypes.guess_type(archivo["nombre"])[0] or "application/octet-stream"
                _drive_subir_archivo(token, archivo["nombre"], contenido, mimetype, id_subcarpeta_equipo)
                copiados += 1
            except Exception as e:
                errores_copia.append(f"{archivo['nombre']}: {_mensaje_error_drive(e)}")

        if copiados == 0 and errores_copia:
            estado_fila = f"❌ No se pudo copiar ningún archivo. Detalle: {errores_copia[0]}"
        else:
            estado_fila = (
                f"✅ {copiados}/{len(archivos_seleccionados)} documento(s) copiado(s) a "
                f"'{NOMBRE_CARPETA_FINAL_POSTVENTA}/{nombre_carpeta_cliente}/{nombre_subcarpeta_equipo}'"
            )
            if errores_copia:
                estado_fila += f" (⚠ {len(errores_copia)} fallaron: {errores_copia[0]})"

        filas.append({
            "Remision": grupo["remision"], "Cliente": grupo["cliente"],
            "Equipo": grupo["equipo"], "Referencia": grupo["referencia"],
            "Estado": estado_fila
        })

    return filas


# ==========================================================
# ACCESSGUDID — FUNCIÓN DE BÚSQUEDA POR REFERENCIA (extraída
# para poder paralelizarla con ThreadPoolExecutor y así acelerar
# la extracción masiva sin perder ninguna lógica existente)
# ==========================================================

def _procesar_detalle_accessgudid(href, ref, session, headers, company_names_filtro, reintentos=2):
    """Descarga y procesa la ficha de detalle de UN dispositivo. Devuelve:
    - un dict con los datos, si tuvo éxito
    - el string 'FILTRADO_FABRICANTE' si no coincide con el filtro de fabricante
    - None si falló técnicamente incluso después de reintentar — así un
      corte de red puntual no se confunde con 'filtrado' ni con 'no existe'."""
    intentos_totales = reintentos + 1
    for intento in range(intentos_totales):
        try:
            res = session.get(f"https://accessgudid.nlm.nih.gov{href}", headers=headers, timeout=25)
            if res.status_code != 200:
                if intento < intentos_totales - 1:
                    time.sleep(3 * (intento + 1))
                    continue
                return None
            soup2 = BeautifulSoup(res.text, 'html.parser')
            texto = soup2.get_text()
            # El aviso del NIH ("Executive Order 14434…") trae un número de 5 dígitos que no debe confundirse con un código GMDN.
            texto = re.sub(r"(?i)Executive\s+Order\s+\d+", " ", texto)
            lineas = [l.strip() for l in texto.split('\n') if l.strip()]

            company = "No encontrado"
            for i2, l in enumerate(lineas):
                if "Company Name" in l:
                    company = lineas[i2+1] if l.replace(":", "").strip() == "Company Name" and i2+1 < len(lineas) else l.replace("Company Name", "").replace(":", "").strip()
                    break
            company = " ".join(company.split()).strip() or "No encontrado"
            if company_names_filtro and not any(n in company.upper() for n in company_names_filtro):
                return "FILTRADO_FABRICANTE"

            gmdn_code = "No encontrado"
            # Primero se busca el código justo después de la etiqueta "GMDN Term Code"; si no está, el método anterior.
            m_code = re.search(r"GMDN\s*Term\s*Code\D{0,400}?\b(\d{5})\b", texto, re.IGNORECASE | re.DOTALL)
            if m_code:
                gmdn_code = m_code.group(1)
            else:
                for p in texto.replace(':', ' ').replace('(', ' ').replace(')', ' ').split():
                    if p.isdigit() and len(p) == 5:
                        gmdn_code = p
                        break

            gmdn_def, gmdn_status = "No encontrado", "No encontrado"
            for i2, l in enumerate(lineas):
                if "GMDN Term Definition" in l:
                    candidatos = [
                        x.replace("[?]", "").strip() for x in lineas[i2:]
                        if x.replace("[?]", "").strip() and not any(
                            h in x for h in ["GMDN Term Code", "GMDN Term Name",
                            "GMDN Term Definition", "GMDN Term Status", "Implantable?"]
                        ) and not (x.strip().isdigit() and len(x.strip()) == 5)
                    ]
                    if len(candidatos) >= 2:
                        gmdn_def, gmdn_status = candidatos[1], candidatos[2] if len(candidatos) > 2 else candidatos[1]
                    elif len(candidatos) == 1:
                        gmdn_def = candidatos[0]
                    break

            diccionario_estados = {"active": "Activo", "obsolete": "Obsoleto", "no encontrado": "No encontrado"}
            gmdn_status = diccionario_estados.get(gmdn_status.lower(), gmdn_status)

            # NOTA: la traducción con IA ya NO se hace aquí. Se hace después,
            # una sola vez para todas las definiciones únicas encontradas, para
            # no saturar el límite de peticiones por minuto de Gemini.
            if gmdn_def and gmdn_def.lower() != "no encontrado":
                gmdn_def = gmdn_def.replace('"', '').replace("'", "")

            issuing = "No encontrado"
            for i2, l in enumerate(lineas):
                if "Issuing Agency" in l:
                    issuing = lineas[i2+1] if l.replace(":", "").strip() == "Issuing Agency" and i2+1 < len(lineas) else l.replace("Issuing Agency", "").replace(":", "").strip()
                    break
            issuing = " ".join(issuing.split()).strip() or "No encontrado"

            return {
                "Referencia_Original": ref,
                "Primary_DI_Number": href.split('/')[-1].strip(),
                "Nombre_Empresa_FDA": company,
                "Codigo_GMDN": gmdn_code,
                "Definicion_GMDN": " ".join(str(gmdn_def).split()).strip(),
                "Estado_GMDN": " ".join(str(gmdn_status).split()).strip(),
                "Issuing_Agency": issuing
            }
        except Exception:
            if intento < intentos_totales - 1:
                time.sleep(3 * (intento + 1))
                continue
            return None
    return None


def _buscar_referencia_accessgudid(ref, session, headers, company_names_filtro, limite_resultados=15):
    """Busca una referencia en AccessGUDID y devuelve la lista de filas
    encontradas (puede ser más de un dispositivo, o una sola fila que
    indica POR QUÉ no hubo resultados: 'No encontrado' (de verdad no hay
    coincidencias), 'Filtrado por fabricante' (sí hay dispositivo pero no
    pasa tu filtro) o 'Error de red' (falló la conexión — no significa
    que no exista, conviene reintentar esa referencia). 'Referencia_Original'
    SIEMPRE conserva el valor real, nunca se sobrescribe con un estado.

    Si una referencia tiene más dispositivos que 'limite_resultados' (ej:
    una referencia muy genérica con cientos de coincidencias, igual que
    puede pasar en Eudamed), solo se procesan los primeros y se avisa
    cuántos quedaron sin procesar."""
    url_busqueda = f"https://accessgudid.nlm.nih.gov/devices/search?query={urllib.parse.quote(ref)}"
    try:
        response = session.get(url_busqueda, headers=headers, timeout=20)
        if response.status_code == 429:
            time.sleep(8)
            response = session.get(url_busqueda, headers=headers, timeout=20)
        if response.status_code != 200:
            # Dos reintentos más ante un fallo puntual del servidor de
            # búsqueda, antes de darlo por error de red definitivo.
            time.sleep(3)
            response = session.get(url_busqueda, headers=headers, timeout=20)
        if response.status_code != 200:
            time.sleep(5)
            response = session.get(url_busqueda, headers=headers, timeout=20)

        if response.status_code != 200:
            return [{
                "Referencia_Original": ref, "Primary_DI_Number": "Error de red (reintentar)",
                "Nombre_Empresa_FDA": "Error de red", "Codigo_GMDN": "Error de red",
                "Definicion_GMDN": "Error de red", "Estado_GMDN": "Error de red",
                "Issuing_Agency": "Error de red"
            }]

        soup = BeautifulSoup(response.text, 'html.parser')
        enlaces_todos = list(dict.fromkeys([
            a['href'] for a in soup.find_all('a', href=True)
            if '/devices/' in a['href'] and 'search' not in a['href']
        ]))

        if not enlaces_todos:
            return [{
                "Referencia_Original": ref, "Primary_DI_Number": "No encontrado",
                "Nombre_Empresa_FDA": "No encontrado", "Codigo_GMDN": "No encontrado",
                "Definicion_GMDN": "No encontrado", "Estado_GMDN": "No encontrado",
                "Issuing_Agency": "No encontrado"
            }]

        enlaces = enlaces_todos[:limite_resultados]
        cantidad_sin_procesar = len(enlaces_todos) - len(enlaces)

        coincidencias = []
        hubo_filtrado = False
        hubo_error_tecnico = False
        with ThreadPoolExecutor(max_workers=min(1, len(enlaces))) as executor_detalle:
            futuros_detalle = [
                executor_detalle.submit(_procesar_detalle_accessgudid, href, ref, session, headers, company_names_filtro)
                for href in enlaces
            ]
            for futuro_detalle in futuros_detalle:
                resultado = futuro_detalle.result()
                if resultado is None:
                    hubo_error_tecnico = True
                elif resultado == "FILTRADO_FABRICANTE":
                    hubo_filtrado = True
                else:
                    coincidencias.append(resultado)

        if cantidad_sin_procesar > 0 and (coincidencias or not (hubo_error_tecnico or hubo_filtrado)):
            coincidencias.append({
                "Referencia_Original": ref,
                "Primary_DI_Number": f"⚠ {cantidad_sin_procesar} resultado(s) más sin procesar",
                "Nombre_Empresa_FDA": f"(de {len(enlaces_todos)} encontrados, solo se procesaron {len(enlaces)})",
                "Codigo_GMDN": "-", "Definicion_GMDN": "Sube el límite en 'Configuración general' si necesitas todos",
                "Estado_GMDN": "-", "Issuing_Agency": "-"
            })

        if coincidencias:
            return coincidencias

        if hubo_error_tecnico:
            # Si ALGÚN detalle falló técnicamente, no se puede afirmar con
            # certeza que no había coincidencias — se marca para reintentar,
            # en vez de decir 'no encontrado' o 'filtrado' sin estar seguros.
            return [{
                "Referencia_Original": ref, "Primary_DI_Number": "Error de red (reintentar)",
                "Nombre_Empresa_FDA": "Error de red", "Codigo_GMDN": "Error de red",
                "Definicion_GMDN": "Error de red", "Estado_GMDN": "Error de red",
                "Issuing_Agency": "Error de red"
            }]
        if hubo_filtrado:
            return [{
                "Referencia_Original": ref, "Primary_DI_Number": "Filtrado por fabricante",
                "Nombre_Empresa_FDA": "No coincide con el filtro", "Codigo_GMDN": "-",
                "Definicion_GMDN": "-", "Estado_GMDN": "-", "Issuing_Agency": "-"
            }]
        return [{
            "Referencia_Original": ref, "Primary_DI_Number": "No encontrado",
            "Nombre_Empresa_FDA": "No encontrado", "Codigo_GMDN": "No encontrado",
            "Definicion_GMDN": "No encontrado", "Estado_GMDN": "No encontrado",
            "Issuing_Agency": "No encontrado"
        }]
    except Exception:
        return [{
            "Referencia_Original": ref, "Primary_DI_Number": "Error de red (reintentar)",
            "Nombre_Empresa_FDA": "Error de red", "Codigo_GMDN": "Error de red",
            "Definicion_GMDN": "Error de red", "Estado_GMDN": "Error de red",
            "Issuing_Agency": "Error de red"
        }]


# ==========================================================
# FUNCIONES EUDAMED — VERSIÓN OPTIMIZADA
# ==========================================================

URL_EUDAMED_HOME = "https://ec.europa.eu/tools/eudamed/eudamed"
LIMITE_RESULTADOS_POR_REFERENCIA_EUDAMED = 15


def _clic_js(driver, elemento):
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", elemento)
    driver.execute_script("arguments[0].click();", elemento)


def _aceptar_cookies_eudamed(driver, espera=6):
    try:
        boton_cookies = WebDriverWait(driver, espera).until(
            EC.element_to_be_clickable((
                By.XPATH,
                "//button[normalize-space(text())='Accept all cookies'] "
                "| //button[normalize-space(text())='Accept only essential cookies'] "
                "| //button[contains(normalize-space(text()),'Accept')]"
            ))
        )
        _clic_js(driver, boton_cookies)
        try:
            WebDriverWait(driver, 6).until(
                EC.invisibility_of_element_located((
                    By.XPATH, "//*[contains(text(),'This site uses cookies')]"
                ))
            )
        except Exception:
            time.sleep(1.5)
    except Exception:
        pass


def _crear_driver_eudamed():
    opciones = webdriver.ChromeOptions()
    opciones.add_argument("--headless=new")
    opciones.add_argument("--no-sandbox")
    opciones.add_argument("--disable-dev-shm-usage")
    opciones.add_argument("--disable-gpu")
    opciones.add_argument("--window-size=1440,1000")
    opciones.add_argument("--lang=en-US")
    opciones.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    # OPTIMIZACIÓN DE VELOCIDAD:
    # - 'eager': Selenium considera la página "cargada" en cuanto el HTML
    #   está listo, sin esperar a que terminen de cargar imágenes/CSS/fuentes
    #   de terceros — en un sitio pesado como Eudamed esto ahorra varios
    #   segundos por navegación.
    # - Bloquear imágenes: no las necesitamos para leer texto, y cada una
    #   que no se descarga es tiempo de red que se ahorra.
    opciones.page_load_strategy = "eager"
    opciones.add_experimental_option(
        "prefs",
        {
            "profile.managed_default_content_settings.images": 2,
            "profile.default_content_setting_values.notifications": 2,
        },
    )

    ruta_navegador = (
        shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    )
    if ruta_navegador:
        opciones.binary_location = ruta_navegador

    ruta_driver = shutil.which("chromedriver")
    try:
        if ruta_driver:
            servicio = Service(executable_path=ruta_driver)
            driver = webdriver.Chrome(service=servicio, options=opciones)
        else:
            driver = webdriver.Chrome(options=opciones)
    except Exception as e:
        raise RuntimeError(
            "No se pudo iniciar Chromium para Eudamed.\n"
            f"— Chromium detectado en: {ruta_navegador or 'NO ENCONTRADO'}\n"
            f"— Chromedriver detectado en: {ruta_driver or 'NO ENCONTRADO'}\n"
            f"— Error original de Selenium: {type(e).__name__}: {e}\n"
            "Verifica que el archivo 'packages.txt' del repositorio incluya las líneas "
            "'chromium' y 'chromium-driver', y que 'selenium' esté en requirements.txt."
        ) from e

    driver.set_page_load_timeout(45)
    return driver


def _esperar(driver, segundos=20):
    return WebDriverWait(driver, segundos)


def _poner_status_all_eudamed(driver):
    try:
        etiqueta_status = driver.find_element(By.XPATH, "//label[normalize-space(text())='Status']")
        contenedor = etiqueta_status.find_element(By.XPATH, "./..")
        control = contenedor.find_element(
            By.XPATH,
            ".//*[self::div or self::span or self::button]"
            "[contains(@class,'dropdown') or contains(@class,'select') or @role='combobox']"
        )
        _clic_js(driver, control)
        opcion_all = _esperar(driver, 8).until(
            EC.presence_of_element_located((
                By.XPATH,
                "//li[normalize-space(text())='All'] | //*[@role='option'][normalize-space(text())='All']"
            ))
        )
        _clic_js(driver, opcion_all)
        time.sleep(0.4)
        return True
    except Exception:
        return False


def _iniciar_busqueda_eudamed(driver, referencia, primera_vez):
    if primera_vez:
        driver.get(URL_EUDAMED_HOME)
        _aceptar_cookies_eudamed(driver)
        enlace_devices = _esperar(driver, 30).until(
            EC.element_to_be_clickable((
                By.XPATH,
                "//a[normalize-space(text())='Devices, Systems, Procedure packs'] "
                "| //*[normalize-space(text())='Devices, Systems, Procedure packs']"
            ))
        )
        _clic_js(driver, enlace_devices)
    else:
        try:
            enlace_nueva = _esperar(driver, 12).until(
                EC.element_to_be_clickable((By.XPATH, "//*[normalize-space(text())='New search']"))
            )
            _clic_js(driver, enlace_nueva)
        except TimeoutException:
            driver.get(URL_EUDAMED_HOME)
            _aceptar_cookies_eudamed(driver, espera=3)
            enlace_devices = _esperar(driver, 30).until(
                EC.element_to_be_clickable((
                    By.XPATH,
                    "//a[normalize-space(text())='Devices, Systems, Procedure packs'] "
                    "| //*[normalize-space(text())='Devices, Systems, Procedure packs']"
                ))
            )
            _clic_js(driver, enlace_devices)

    _esperar(driver, 25).until(
        EC.presence_of_element_located((
            By.XPATH, "//label[contains(., 'Reference') and contains(., 'Catalogue')]"
        ))
    )

    _aceptar_cookies_eudamed(driver, espera=2)
    _poner_status_all_eudamed(driver)

    campo_ref = _esperar(driver, 12).until(
        EC.element_to_be_clickable((
            By.XPATH,
            "//label[contains(., 'Reference') and contains(., 'Catalogue')]/following::input[1]"
        ))
    )
    campo_ref.clear()
    campo_ref.send_keys(referencia)

    boton_buscar = _esperar(driver, 10).until(
        EC.element_to_be_clickable((
            By.XPATH,
            "//label[contains(., 'Reference') and contains(., 'Catalogue')]"
            "/following::button[normalize-space(.)='Search'][1] "
            "| //label[contains(., 'Reference') and contains(., 'Catalogue')]"
            "/following::button[.//*[normalize-space(text())='Search']][1]"
        ))
    )
    _clic_js(driver, boton_buscar)

    _esperar(driver, 25).until(
        EC.any_of(
            EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'records found')]")),
            EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'No record')]")),
            EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'0 records')]")),
        )
    )


def _contar_resultados_eudamed(driver):
    try:
        texto = driver.find_element(By.XPATH, "//*[contains(text(),'records found')]").text
        digitos = "".join(ch for ch in texto.split()[0] if ch.isdigit())
        return int(digitos) if digitos else 0
    except Exception:
        return 0


def _mensaje_error_limpio(e):
    texto = str(e).split("Stacktrace:")[0].strip()
    return texto if texto else type(e).__name__


def _valor_celda_es_plausible(texto, etiqueta):
    """Filtro de seguridad: el último xpath de _obtener_valor_celda_detalle usa
    contains() y puede terminar agarrando la fila equivocada de la tabla si la
    etiqueta buscada aparece como título de sección en vez de como celda real.
    Un valor 'encontrado' que en realidad es texto de OTRO campo (versión,
    legislación aplicable, fecha de actualización, etc.) es peor que
    'No encontrado' porque pasa desapercibido. Se rechaza si es demasiado
    largo o contiene frases que delatan que es el bloque equivocado."""
    if len(texto) > 120:
        return False
    frases_de_otro_campo = [
        "applicable legislation", "last update date", "directive",
        "version 1", "version 2", "(current)", "go back to the list",
        "eudamed id:",
    ]
    texto_low = texto.lower()
    return not any(frase in texto_low for frase in frases_de_otro_campo)


def _obtener_valor_celda_detalle(driver, etiqueta):
    xpaths = [
        f"//tr[td[normalize-space(text())='{etiqueta}']]/td[2]",
        f"//tr[td[normalize-space(.)='{etiqueta}']]/td[last()]",
        f"//tr[th[normalize-space(text())='{etiqueta}']]/td[1]",
        f"//dt[normalize-space(text())='{etiqueta}']/following-sibling::dd[1]",
        f"//*[normalize-space(text())='{etiqueta}']/following-sibling::*[1]",
        f"//*[normalize-space(text())='{etiqueta}']/parent::*/following-sibling::*[1]",
        f"//*[contains(normalize-space(text()),'{etiqueta}')]/ancestor::tr[1]/td[last()]",
    ]
    for xp in xpaths:
        try:
            elementos = driver.find_elements(By.XPATH, xp)
            for el in elementos:
                texto = el.text.strip()
                if texto and texto != etiqueta and _valor_celda_es_plausible(texto, etiqueta):
                    return texto
        except Exception:
            continue
    return "No encontrado"


def _ir_a_seccion_eudamed_rapido(driver, nombre_seccion):
    xpaths = [
        f"//a[normalize-space(text())='{nombre_seccion}']",
        f"//li[contains(normalize-space(.),'{nombre_seccion}')]//a",
        f"//a[contains(normalize-space(text()),'{nombre_seccion}')]",
        f"//*[@role='tab'][contains(normalize-space(.),'{nombre_seccion}')]",
    ]
    for xp in xpaths:
        try:
            el = WebDriverWait(driver, 5).until(EC.element_to_be_clickable((By.XPATH, xp)))
            _clic_js(driver, el)
            time.sleep(0.6)
            return
        except Exception:
            continue
    raise TimeoutException(f"Sección '{nombre_seccion}' no encontrada")


def _extraer_todo_del_detalle(driver):
    # Campo confirmado (julio 2026, vía captura de Debug_Texto_Detalle):
    # "UDI-DI code / Issuing entity", con valor combinado "CODIGO / AGENCIA"
    # (p.ej. "16944425861857 / GS1"). Se intenta primero en la vista
    # principal por si ya está visible ahí.
    codigo_udi = "No encontrado"
    agencia    = "No encontrado"
    nombre     = "No encontrado"
    fabricante = "No encontrado"

    def _intentar_campo_combinado():
        """Busca 'UDI-DI code / Issuing entity' y, si no aparece (registros
        migrados de MDD que a veces solo tienen 'EUDAMED DI code / Issuing
        entity'), esa variante como respaldo. Devuelve (codigo, agencia) o
        (None, None) si no se encontró ninguna."""
        for etiqueta_combinada in ["UDI-DI code / Issuing entity", "EUDAMED DI code / Issuing entity"]:
            combinado = _obtener_valor_celda_detalle(driver, etiqueta_combinada)
            if combinado != "No encontrado" and "/" in combinado:
                partes = [p.strip() for p in combinado.split("/")]
                return partes[0], partes[-1]
            elif combinado != "No encontrado":
                return combinado, None
        return None, None

    cod, ag = _intentar_campo_combinado()
    if cod:
        codigo_udi = cod
    if ag:
        agencia = ag

    for etiqueta in ["Device name", "Trade/proprietary name", "Trade name",
                     "Commercial name", "Device trade name", "Name"]:
        val = _obtener_valor_celda_detalle(driver, etiqueta)
        if val != "No encontrado":
            nombre = val
            break

    for etiqueta in ["Organisation name", "Manufacturer name", "Company name",
                     "Actor name", "Legal manufacturer", "Name"]:
        val = _obtener_valor_celda_detalle(driver, etiqueta)
        if val != "No encontrado" and val != nombre:
            fabricante = val
            break

    # El campo real vive en la pestaña "UDI-DI details" (dispositivos MDR
    # estándar) -- confirmado por captura de pantalla del usuario en julio
    # 2026. Registros migrados de MDD (p.ej. System/Procedure Packs) usan en
    # cambio "EUDAMED DI details" o "Basic UDI-DI details". Se prueban en
    # orden hasta que una navegación funcione.
    if codigo_udi == "No encontrado" or agencia == "No encontrado" or nombre == "No encontrado":
        navego = False
        for nombre_pestaña in ["UDI-DI details", "Basic UDI-DI details", "EUDAMED DI details", "Basic UDI-DI"]:
            try:
                _ir_a_seccion_eudamed_rapido(driver, nombre_pestaña)
                navego = True
                break
            except Exception:
                continue

        if navego:
            if codigo_udi == "No encontrado" or agencia == "No encontrado":
                cod, ag = _intentar_campo_combinado()
                if cod and codigo_udi == "No encontrado":
                    codigo_udi = cod
                if ag and agencia == "No encontrado":
                    agencia = ag

            if codigo_udi == "No encontrado":
                for etiqueta in ["UDI-DI code", "Basic UDI-DI", "UDI-DI", "Primary DI", "Basic UDI-DI code",
                                  "EUDAMED DI details", "EUDAMED DI"]:
                    val = _obtener_valor_celda_detalle(driver, etiqueta)
                    if val != "No encontrado":
                        codigo_udi = val
                        break

            if agencia == "No encontrado":
                for etiqueta in ["Issuing entity", "Issuing entity code", "Issuing Agency", "Issuing Entity"]:
                    val = _obtener_valor_celda_detalle(driver, etiqueta)
                    if val != "No encontrado":
                        agencia = val
                        break

            if nombre == "No encontrado":
                for etiqueta in ["Device name", "Trade/proprietary name", "Trade name", "Name"]:
                    val = _obtener_valor_celda_detalle(driver, etiqueta)
                    if val != "No encontrado":
                        nombre = val
                        break

    if fabricante == "No encontrado":
        for nombre_pestaña in ["Manufacturer details", "Manufacturer"]:
            try:
                _ir_a_seccion_eudamed_rapido(driver, nombre_pestaña)
                for etiqueta in ["Organisation name", "Manufacturer name", "Company name", "Name"]:
                    val = _obtener_valor_celda_detalle(driver, etiqueta)
                    if val != "No encontrado" and val != nombre:
                        fabricante = val
                        break
                break
            except Exception:
                continue

    if agencia == "No encontrado":
        for etiqueta in ["Issuing entity code", "Issuing Agency", "Issuing Entity"]:
            val = _obtener_valor_celda_detalle(driver, etiqueta)
            if val != "No encontrado":
                agencia = val
                break

    if codigo_udi == "No encontrado":
        cod, ag = _intentar_campo_combinado()
        if cod:
            codigo_udi = cod
            if ag and agencia == "No encontrado":
                agencia = ag

    # Referencia/número de catálogo que Eudamed tiene registrado para este
    # resultado específico. Se usa para detectar variantes: al buscar
    # "CLS2525" pueden salir varios resultados cuya referencia real es
    # "CLS2525", "CLS2525B", "CLS2525C", etc. -- distintos empaques/tamaños
    # del mismo producto base, no duplicados. Vive en la misma pestaña que
    # el código UDI-DI (UDI-DI details / Device details), así que ya
    # deberíamos estar ahí si se navegó antes.
    referencia_catalogo = "No encontrado"
    for etiqueta in ["Reference / Catalogue number", "Reference/Catalogue number", "Catalogue number", "Reference number"]:
        val = _obtener_valor_celda_detalle(driver, etiqueta)
        if val != "No encontrado":
            referencia_catalogo = val
            break

    # DIAGNÓSTICO: si después de todos los intentos (vista principal +
    # pestaña "Basic UDI-DI") todavía no se encuentran, se captura un
    # fragmento del texto crudo de la página actual. Esto NO se descarta:
    # se devuelve para que, si el problema persiste, se pueda ver
    # exactamente qué etiquetas usa Eudamed en este momento y ajustar la
    # búsqueda con precisión en vez de adivinar a ciegas.
    texto_diagnostico = None
    if codigo_udi == "No encontrado" or agencia == "No encontrado":
        try:
            texto_crudo = driver.find_element(By.TAG_NAME, "body").text
            texto_limpio = " ".join(texto_crudo.split())
            # Se amplía de nuevo: la sección "Device details" es larga y el
            # campo real "UDI-DI code / Issuing entity" (con la agencia tipo
            # GS1/HIBCC/ICCBBA) vive más abajo, después de campos como
            # "Storage and handling conditions" que ya agotaban los 3000
            # caracteres anteriores.
            texto_diagnostico = texto_limpio[:6000]
        except Exception:
            texto_diagnostico = None

    return codigo_udi, agencia, nombre, fabricante, texto_diagnostico, referencia_catalogo


def _nota_variacion_referencia(referencia_buscada, referencia_encontrada):
    """Compara la referencia que se buscó contra el 'Reference / Catalogue
    number' real que Eudamed tiene para ese resultado. Si no coinciden
    exactamente (p.ej. buscaste 'CLS2525' y Eudamed muestra 'CLS2525B'),
    devuelve una nota para que el usuario revise si es una variante
    relacionada (mismo producto, distinto empaque/tamaño) o si no aplica.
    Devuelve '' si coinciden exactamente o si no se pudo leer la referencia
    de Eudamed (no hay suficiente información para comparar)."""
    if referencia_encontrada in ("No encontrado", "", None):
        return ""
    ref_buscada_norm = str(referencia_buscada).strip().upper()
    ref_encontrada_norm = str(referencia_encontrada).strip().upper()
    if ref_buscada_norm == ref_encontrada_norm:
        return ""
    return (f"⚠ Posible variación: buscaste '{referencia_buscada}', Eudamed muestra "
            f"'{referencia_encontrada}' — revisar si aplica")


def _procesar_referencia_eudamed(driver, referencia, primera_vez, limite_resultados=LIMITE_RESULTADOS_POR_REFERENCIA_EUDAMED):
    try:
        _iniciar_busqueda_eudamed(driver, referencia, primera_vez)
    except TimeoutException as e:
        raise RuntimeError(
            f"Tiempo de espera agotado iniciando la búsqueda de '{referencia}': "
            f"{_mensaje_error_limpio(e)}"
        ) from e

    total = _contar_resultados_eudamed(driver)
    if total == 0:
        return [{
            "Referencia_Original": referencia,
            "Codigo_UDI_DI":       "Sin resultados",
            "Agencia_Emisora":     "Sin resultados",
            "Nombre_Dispositivo":  "Sin resultados",
            "Fabricante":          "Sin resultados",
        }]

    cantidad_a_procesar = min(total, limite_resultados)
    filas_resultado = []

    for indice in range(cantidad_a_procesar):
        try:
            filas_tabla = WebDriverWait(driver, 10).until(
                EC.presence_of_all_elements_located((By.XPATH, "//table//tbody/tr"))
            )
            if indice >= len(filas_tabla):
                break

            try:
                celda_ver = filas_tabla[indice].find_element(
                    By.XPATH,
                    ".//td[last()]//button | .//td[last()]//a"
                    " | .//button[contains(normalize-space(.),'View')]"
                    " | .//a[contains(normalize-space(.),'View')]"
                )
            except Exception:
                celda_ver = filas_tabla[indice]

            _clic_js(driver, celda_ver)

            WebDriverWait(driver, 12).until(
                EC.any_of(
                    EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'UDI-DI')]")),
                    EC.presence_of_element_located((By.XPATH, "//table")),
                )
            )
            _aceptar_cookies_eudamed(driver, espera=2)
            time.sleep(0.35)

            codigo_udi, agencia, nombre_dispositivo, fabricante, texto_diagnostico, referencia_catalogo = _extraer_todo_del_detalle(driver)

            fila_eudamed = {
                "Referencia_Original": referencia,
                "Codigo_UDI_DI":       codigo_udi,
                "Agencia_Emisora":     agencia,
                "Nombre_Dispositivo":  nombre_dispositivo,
                "Fabricante":          fabricante,
                "Referencia_Eudamed":  referencia_catalogo,
            }
            # Marca cuando la referencia que Eudamed tiene registrada no
            # coincide exactamente con lo que se buscó (p.ej. CLS2525 vs
            # CLS2525B) -- puede ser una variante relacionada (mismo
            # producto, otro empaque/tamaño) o puede no aplicar; queda a
            # criterio de quien revisa el Excel.
            nota_variacion = _nota_variacion_referencia(referencia, referencia_catalogo)
            if nota_variacion:
                fila_eudamed["Nota_Revision"] = nota_variacion
            # Columna opcional: solo aparece cuando codigo_udi/agencia
            # siguieron sin encontrarse después de todos los intentos. Si
            # esto sigue pasando tras el fix, este texto dice exactamente
            # qué etiquetas está usando Eudamed ahora mismo.
            if texto_diagnostico:
                fila_eudamed["Debug_Texto_Detalle"] = texto_diagnostico
            filas_resultado.append(fila_eudamed)

            try:
                driver.back()
                WebDriverWait(driver, 8).until(
                    EC.presence_of_element_located((By.XPATH, "//table//tbody/tr"))
                )
            except Exception:
                try:
                    _iniciar_busqueda_eudamed(driver, referencia, primera_vez=False)
                except Exception:
                    break

        except Exception as e:
            filas_resultado.append({
                "Referencia_Original": referencia,
                "Codigo_UDI_DI":       "Error",
                "Agencia_Emisora":     "Error",
                "Nombre_Dispositivo":  "Error",
                "Fabricante":          f"Error: {_mensaje_error_limpio(e)}",
            })
            try:
                driver.back()
                time.sleep(0.4)
            except Exception:
                pass
            try:
                _iniciar_busqueda_eudamed(driver, referencia, primera_vez=False)
            except Exception:
                break

    if total > cantidad_a_procesar:
        filas_resultado.append({
            "Referencia_Original": referencia,
            "Codigo_UDI_DI":       f"⚠ {total - cantidad_a_procesar} resultados más sin procesar",
            "Agencia_Emisora":     f"(de {total} encontrados, solo se procesaron {cantidad_a_procesar})",
            "Nombre_Dispositivo":  "Sube el límite en 'Configuración' si necesitas todos",
            "Fabricante":          "",
        })

    # Si dentro de esta misma búsqueda salió la MISMA referencia de Eudamed
    # repetida en más de una fila pero con Codigo_UDI_DI distintos entre
    # sí, es una señal de que algo no cuadra (¿versión duplicada?, ¿error
    # de lectura?) y conviene que el usuario lo revise a mano.
    referencias_vistas = {}
    for fila in filas_resultado:
        ref_eu = fila.get("Referencia_Eudamed")
        cod = fila.get("Codigo_UDI_DI")
        if ref_eu and ref_eu != "No encontrado" and cod:
            referencias_vistas.setdefault(ref_eu, set()).add(cod)

    for fila in filas_resultado:
        ref_eu = fila.get("Referencia_Eudamed")
        if ref_eu and len(referencias_vistas.get(ref_eu, set())) > 1:
            nota_extra = (f"⚠ La referencia '{ref_eu}' aparece repetida en esta búsqueda "
                          f"con distintos Codigo_UDI_DI — revisar")
            if fila.get("Nota_Revision"):
                fila["Nota_Revision"] += " | " + nota_extra
            else:
                fila["Nota_Revision"] = nota_extra

    return filas_resultado


# ==========================================================
# ADAPTADOR EUDAMED PARA EL MOTOR DE CÓDIGOS (nexus_codigos.py)
# Reutiliza el scraper de arriba (el mismo de Extracción Masiva) y devuelve los resultados
# en el formato del motor: un candidato por UDI-DI, con coincidencia de referencia y afinidad
# del fabricante calculadas por el motor. No inventa nada: solo lo que EUDAMED muestra.
# ==========================================================
def _agencia_normalizada_eudamed(valor):
    v = str(valor or "").upper()
    for nombre in ("GS1", "HIBCC", "ICCBBA"):
        if nombre in v:
            return nombre
    return ""


def _eudamed_para_codigos(refs, fabricante):
    if _nxc is None:
        return {}
    salida = {}
    try:
        driver = _crear_driver_eudamed()
    except Exception as e:
        return {r: _nxc.resultado_fuente("error", [], f"No se pudo iniciar Chromium: {str(e)[:140]}") for r in refs}
    primera = True
    try:
        for ref in refs:
            try:
                filas = _procesar_referencia_eudamed(driver, ref, primera)
                primera = False
            except Exception as e:
                salida[ref] = _nxc.resultado_fuente("error", [], _mensaje_error_limpio(e))
                try:
                    driver.quit()
                except Exception:
                    pass
                try:
                    driver = _crear_driver_eudamed()
                    primera = True
                except Exception as e2:
                    for r in refs:
                        salida.setdefault(r, _nxc.resultado_fuente("error", [], f"Chromium dejó de responder: {str(e2)[:100]}"))
                    return salida
                continue
            cands, hubo_error = [], False
            for f in filas:
                di = str(f.get("Codigo_UDI_DI", "")).strip()
                if di == "Error":
                    hubo_error = True
                    continue
                if di in ("", "Sin resultados", "No encontrado") or di.startswith("⚠"):
                    continue
                cands.append(_nxc.crear_candidato(
                    ref, "UE · EUDAMED", di, _agencia_normalizada_eudamed(f.get("Agencia_Emisora")),
                    str(f.get("Referencia_Eudamed", "") or "").replace("No encontrado", ""),
                    str(f.get("Fabricante", "") or ""), str(f.get("Nombre_Dispositivo", "") or ""), fabricante,
                    url="https://ec.europa.eu/tools/eudamed/#/screen/search-device",
                    nota=str(f.get("Nota_Revision", "") or "")))
            salida[ref] = _nxc.resultado_fuente("ok" if cands else ("error" if hubo_error else "sin_resultados"), cands,
                                                "Error leyendo el detalle en EUDAMED" if (hubo_error and not cands) else "")
    finally:
        try:
            driver.quit()
        except Exception:
            pass
    return salida


# ==========================================================
# FUNCIONES DE IA (GEMINI) — más robustas: reintentan también
# ante errores de red (no solo 503/429), avisan si la respuesta
# viene vacía por el filtro de seguridad de Gemini, y usan más
# tokens de margen para que las respuestas no queden a la mitad.
# ==========================================================

MODELO_IA_RAPIDO  = "gemini-2.5-flash"
MODELO_IA_CALIDAD = "gemini-2.5-flash"


def _obtener_api_key_gemini():
    try:
        return st.secrets["gemini"]["api_key"]
    except Exception:
        try:
            return st.secrets["GEMINI_API_KEY"]
        except Exception:
            return None


def _llamar_gemini_api(system_prompt, mensajes, modelo=MODELO_IA_CALIDAD, max_tokens=900, pdf_bytes=None, timeout=45, temperatura=0.0):
    """Llama a la API de Gemini. Reintenta automáticamente ante:
    - Errores de red/timeout (problemas de conexión transitorios)
    - 503 (modelo saturado) y 429 (límite de tasa)
    Y revisa explícitamente el motivo de finalización de la respuesta,
    para poder avisar con un mensaje claro si Gemini bloqueó la
    respuesta por su filtro de seguridad en vez de devolver texto vacío
    sin explicación (una de las causas de 'preguntas que fallan').

    Si se pasa 'pdf_bytes', se adjunta el PDF directamente como archivo al
    último mensaje (Gemini puede 'leer' PDFs escaneados como imagen, sin
    necesidad de instalar un motor de OCR aparte) — útil cuando la
    extracción de texto normal no encuentra nada (PDF escaneado)."""
    api_key = _obtener_api_key_gemini()
    if not api_key:
        raise RuntimeError(
            "No hay una API key de Gemini configurada. Consíguela gratis en "
            "https://aistudio.google.com/apikey y agrégala en Settings → "
            "Secrets de Streamlit Cloud, así:\n"
            "[gemini]\napi_key = \"tu-clave-aqui\""
        )

    contenidos = [
        {
            "role": "model" if m["role"] == "assistant" else "user",
            "parts": [{"text": m["content"]}],
        }
        for m in mensajes
    ]
    if pdf_bytes is not None and contenidos:
        b64_pdf = base64.b64encode(pdf_bytes).decode("utf-8")
        contenidos[-1]["parts"].insert(0, {
            "inline_data": {"mime_type": "application/pdf", "data": b64_pdf}
        })

    cuerpo = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contenidos,
        "generationConfig": {
            "maxOutputTokens": max_tokens,
            "temperature": temperatura,  # 0 = determinista: el mismo documento da la misma lectura
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
    headers = {"x-goog-api-key": api_key, "content-type": "application/json"}

    intentos = 4
    ultimo_error = None
    respuesta = None
    for intento in range(intentos):
        try:
            respuesta = requests.post(url, headers=headers, json=cuerpo, timeout=timeout)
        except requests.exceptions.RequestException as e:
            ultimo_error = e
            if intento < intentos - 1:
                time.sleep(2 * (intento + 1))
                continue
            raise RuntimeError(f"Error de red llamando a Gemini: {e}") from e

        if respuesta.status_code == 200:
            break
        if respuesta.status_code == 429 and intento < intentos - 1:
            # El error 429 de Gemini normalmente trae un 'retryDelay' exacto
            # (ej. 'Please retry in 34.79s' o un campo estructurado
            # RetryInfo) -- se usa ESE tiempo en vez de una espera fija corta,
            # porque el límite gratuito es por minuto y una espera fija de
            # pocos segundos casi nunca alcanza a que se libere cupo.
            espera = 20  # respaldo si no se puede leer el tiempo sugerido
            try:
                cuerpo_error = respuesta.json().get("error", {})
                for detalle in cuerpo_error.get("details", []):
                    if detalle.get("@type", "").endswith("RetryInfo") and detalle.get("retryDelay"):
                        espera = float(str(detalle["retryDelay"]).rstrip("s"))
                        break
                else:
                    m = re.search(r"retry in ([\d.]+)s", cuerpo_error.get("message", ""), re.IGNORECASE)
                    if m:
                        espera = float(m.group(1))
            except Exception:
                pass
            time.sleep(min(espera, 65) + 1)  # +1s de margen; tope de 65s por intento
            continue
        if respuesta.status_code == 503 and intento < intentos - 1:
            time.sleep(3 * (intento + 1))
            continue
        break

    if respuesta is None:
        raise RuntimeError(f"No se pudo contactar a Gemini: {ultimo_error}")

    if respuesta.status_code != 200:
        mensaje_limpio = respuesta.text[:300]
        try:
            mensaje_limpio = respuesta.json().get("error", {}).get("message", mensaje_limpio)
        except Exception:
            pass
        if respuesta.status_code == 429:
            raise RuntimeError(
                "Se alcanzó el límite de uso gratuito de Gemini por ahora (pasa al analizar "
                "muchos documentos seguidos, sobre todo si son pesados). Espera unos minutos "
                f"y reintenta solo los pendientes. Detalle: {mensaje_limpio}"
            )
        raise RuntimeError(
            f"Error de la API de Gemini (código {respuesta.status_code}): {mensaje_limpio}"
        )

    datos = respuesta.json()
    candidatos = datos.get("candidates") or []
    if not candidatos:
        razon_bloqueo = (datos.get("promptFeedback") or {}).get("blockReason", "desconocida")
        raise RuntimeError(
            f"Gemini no devolvió respuesta (motivo: {razon_bloqueo}). "
            "Intenta reformular la pregunta."
        )

    finish_reason = candidatos[0].get("finishReason", "")
    partes = candidatos[0].get("content", {}).get("parts", [])
    texto = "".join(p.get("text", "") for p in partes).strip()

    if not texto and finish_reason == "SAFETY":
        raise RuntimeError("Gemini bloqueó esta respuesta por su filtro de seguridad.")
    if not texto and finish_reason == "MAX_TOKENS":
        raise RuntimeError("La respuesta quedó incompleta por límite de tokens. Intenta de nuevo.")

    return texto


def _obtener_o_crear_hoja(nombre_hoja, encabezados):
    client = get_gspread_client()
    doc = client.open_by_key(SHEET_ID)
    try:
        hoja = doc.worksheet(nombre_hoja)
    except Exception:
        hoja = doc.add_worksheet(title=nombre_hoja, rows=2000, cols=len(encabezados) + 2)
        hoja.append_row(encabezados, value_input_option='RAW')
    return hoja


# ==========================================================
# SEMÁFORO DE USO DE EUDAMED — evita que dos personas corran la
# extracción de Eudamed (la más pesada, abre un navegador completo) al
# mismo tiempo y saturen la memoria del servidor compartido. Se guarda
# en una fila fija de una hoja de Google Sheets, visible para todos los
# usuarios de la app sin importar en qué sesión estén.
# ==========================================================
NOMBRE_HOJA_ESTADO_EUDAMED = "EstadoEudamed"
LIMITE_MINUTOS_LOCK_EUDAMED = 20  # si lleva más de esto "en uso", se considera abandonado (ej: sesión cerrada a la fuerza)


def _obtener_estado_eudamed():
    """Devuelve (en_uso, usuario, hora_inicio). Si algo falla al leer
    (ej: problema de red puntual), se devuelve 'no en uso' para no
    bloquear a nadie por un error de lectura."""
    try:
        hoja = _obtener_o_crear_hoja(NOMBRE_HOJA_ESTADO_EUDAMED, ["En_Uso", "Usuario", "Hora_Inicio"])
        valores = hoja.get_all_values()
        if len(valores) < 2:
            return False, None, None
        fila = valores[1]
        en_uso = (fila[0].strip().upper() == "TRUE") if len(fila) > 0 and fila[0] else False
        usuario = fila[1] if len(fila) > 1 and fila[1] else None
        hora_texto = fila[2] if len(fila) > 2 and fila[2] else None
        hora_inicio = None
        if hora_texto:
            try:
                hora_inicio = datetime.datetime.strptime(hora_texto, "%Y-%m-%d %H:%M:%S")
            except Exception:
                hora_inicio = None
        if en_uso and hora_inicio:
            minutos_transcurridos = (datetime.datetime.now() - hora_inicio).total_seconds() / 60
            if minutos_transcurridos > LIMITE_MINUTOS_LOCK_EUDAMED:
                return False, None, None  # se considera abandonado, no bloquea
        return en_uso, usuario, hora_inicio
    except Exception:
        return False, None, None


def _marcar_estado_eudamed(en_uso, usuario=""):
    """Actualiza el semáforo. Si falla (ej: problema de red puntual), no
    interrumpe el flujo principal de la extracción por esto."""
    try:
        hoja = _obtener_o_crear_hoja(NOMBRE_HOJA_ESTADO_EUDAMED, ["En_Uso", "Usuario", "Hora_Inicio"])
        if en_uso:
            hora_texto = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            hoja.update("A2:C2", [["TRUE", usuario, hora_texto]])
        else:
            hoja.update("A2:C2", [["FALSE", "", ""]])
    except Exception:
        pass


# ==========================================================
# PESTAÑAS POR CORRIDA + LIMPIEZA AUTOMÁTICA A 72 HORAS
# ==========================================================
# Cada corrida de extracción masiva (AccessGudid, Eudamed) guarda sus
# resultados en una pestaña PROPIA (no en una compartida que crece para
# siempre), nombrada con la fecha y la cantidad de referencias. Una hoja
# de registro aparte ("RegistroPestañasResultados") guarda quién la creó
# y cuándo, para poder: (1) borrar automáticamente lo que ya pasó las 72
# horas, y (2) avisarle al usuario dueño, al iniciar sesión, si algo suyo
# está por eliminarse.
LIMITE_HORAS_RETENCION = 72
NOMBRE_HOJA_REGISTRO_PESTANAS = "RegistroPestañasResultados"
ENCABEZADOS_REGISTRO_PESTANAS = ["NombrePestaña", "Usuario", "FechaCreacion", "Tipo", "TotalReferencias"]


def _generar_nombre_pestana_resultado(prefijo, total_referencias):
    """Genera un nombre de pestaña único por corrida, con fecha/hora y
    cantidad de referencias — ej: 'AccessGudid_2026-06-22_1430_62590refs'.
    Se sanea para respetar los límites de nombre de Google Sheets (100
    caracteres, sin / \\ ? * [ ] :)."""
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    nombre = f"{prefijo}_{timestamp}_{total_referencias}refs"
    for caracter in ['/', '\\', '?', '*', '[', ']', ':']:
        nombre = nombre.replace(caracter, '-')
    return nombre[:100]


def _registrar_pestana_resultado(nombre_pestana, usuario, tipo, total_referencias):
    """Anota en el registro central que se creó una pestaña de resultados
    nueva, para poder limpiarla más adelante y avisar a su dueño antes de
    que se elimine."""
    try:
        hoja_registro = _obtener_o_crear_hoja(NOMBRE_HOJA_REGISTRO_PESTANAS, ENCABEZADOS_REGISTRO_PESTANAS)
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        hoja_registro.append_row(
            [nombre_pestana, usuario, timestamp, tipo, total_referencias], value_input_option='RAW'
        )
    except Exception:
        pass


def _ejecutar_limpieza_pestanas_resultado():
    """Revisa el registro de pestañas de resultados y elimina (la pestaña
    real + su fila de registro) las que ya superaron las 72 horas. Se
    llama al iniciar una corrida nueva y al iniciar sesión — nunca debe
    interrumpir el flujo principal de la app si algo falla."""
    try:
        hoja_registro = _obtener_o_crear_hoja(NOMBRE_HOJA_REGISTRO_PESTANAS, ENCABEZADOS_REGISTRO_PESTANAS)
        registros = hoja_registro.get_all_records()
        if not registros:
            return
        ahora = datetime.datetime.now()
        client = get_gspread_client()
        doc = client.open_by_key(SHEET_ID)

        registros_que_sobreviven = []
        for fila in registros:
            try:
                fecha_creacion = datetime.datetime.strptime(str(fila.get("FechaCreacion", "")), "%Y-%m-%d %H:%M:%S")
                horas_transcurridas = (ahora - fecha_creacion).total_seconds() / 3600
            except Exception:
                registros_que_sobreviven.append(fila)  # fecha rara: se conserva por seguridad
                continue

            if horas_transcurridas >= LIMITE_HORAS_RETENCION:
                try:
                    hoja_a_borrar = doc.worksheet(fila.get("NombrePestaña", ""))
                    doc.del_worksheet(hoja_a_borrar)
                except Exception:
                    pass  # ya no existía esa pestaña; igual se quita del registro
            else:
                registros_que_sobreviven.append(fila)

        if len(registros_que_sobreviven) != len(registros):
            hoja_registro.clear()
            hoja_registro.append_row(ENCABEZADOS_REGISTRO_PESTANAS, value_input_option='RAW')
            if registros_que_sobreviven:
                hoja_registro.append_rows(
                    [[f.get(c, "") for c in ENCABEZADOS_REGISTRO_PESTANAS] for f in registros_que_sobreviven],
                    value_input_option='RAW'
                )
    except Exception:
        pass


def _obtener_avisos_eliminacion_pendiente(usuario):
    """Devuelve los resultados DEL USUARIO ACTUAL que están a 12 horas o
    menos de cumplir las 72h de retención, para avisarle al iniciar
    sesión (si quedan ≤12h aparece el aviso; si vuelve a entrar cuando ya
    queden ≤5h, lo ve de nuevo con el tiempo actualizado)."""
    avisos = []
    try:
        hoja_registro = _obtener_o_crear_hoja(NOMBRE_HOJA_REGISTRO_PESTANAS, ENCABEZADOS_REGISTRO_PESTANAS)
        registros = hoja_registro.get_all_records()
        ahora = datetime.datetime.now()
        for fila in registros:
            if str(fila.get("Usuario", "")) != usuario:
                continue
            try:
                fecha_creacion = datetime.datetime.strptime(str(fila.get("FechaCreacion", "")), "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            horas_transcurridas = (ahora - fecha_creacion).total_seconds() / 3600
            horas_restantes = LIMITE_HORAS_RETENCION - horas_transcurridas
            if 0 < horas_restantes <= 12:
                avisos.append({
                    "nombre": fila.get("NombrePestaña", ""), "tipo": fila.get("Tipo", ""),
                    "horas_restantes": round(horas_restantes, 1)
                })
    except Exception:
        pass
    return avisos


def _limpiar_logs_antiguos():
    """Borra del historial (Logs) las filas de más de 72 horas. A
    diferencia de AccessGudid/Eudamed, aquí no se crea una pestaña nueva
    por cada acción (serían cientos) — se limpia por fila dentro de la
    misma pestaña de Logs."""
    try:
        hoja_logs = _obtener_o_crear_hoja("Logs", ["Fecha", "Usuario", "Búsqueda", "Resultados"])
        valores = hoja_logs.get_all_values()
        if len(valores) < 2:
            return
        encabezado, filas = valores[0], valores[1:]
        ahora = datetime.datetime.now()
        filas_recientes = []
        for fila in filas:
            try:
                fecha_fila = datetime.datetime.strptime(fila[0], "%Y-%m-%d %H:%M:%S")
                if (ahora - fecha_fila).total_seconds() / 3600 < LIMITE_HORAS_RETENCION:
                    filas_recientes.append(fila)
            except Exception:
                filas_recientes.append(fila)  # fecha no reconocida: se conserva por seguridad
        if len(filas_recientes) != len(filas):
            hoja_logs.clear()
            hoja_logs.append_row(encabezado, value_input_option='RAW')
            if filas_recientes:
                hoja_logs.append_rows(filas_recientes, value_input_option='RAW')
    except Exception:
        pass


def guardar_resultados_accessgudid(usuario, filas, nombre_hoja="ResultadosAccessGudid"):
    if not filas:
        return
    try:
        encabezados = ["Fecha", "Usuario", "Referencia_Original", "Primary_DI_Number",
                       "Nombre_Empresa_FDA", "Codigo_GMDN", "Definicion_GMDN",
                       "Estado_GMDN", "Issuing_Agency"]
        hoja = _obtener_o_crear_hoja(nombre_hoja, encabezados)
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        filas_excel = [
            [timestamp, usuario,
             f.get("Referencia_Original", ""), f.get("Primary_DI_Number", ""),
             f.get("Nombre_Empresa_FDA", ""), f.get("Codigo_GMDN", ""),
             f.get("Definicion_GMDN", ""), f.get("Estado_GMDN", ""),
             f.get("Issuing_Agency", "")]
            for f in filas
        ]
        hoja.append_rows(filas_excel, value_input_option='RAW')
    except Exception as e:
        st.warning(f"No se pudieron guardar los resultados en el histórico de Google Sheets: {e}")


def _guardar_checkpoint_gudid_en_segundo_plano(usuario, filas, nombre_hoja):
    """Guarda un checkpoint de AccessGudid en un HILO APARTE, para que el
    bucle principal de la extracción nunca se quede esperando a que
    Google Sheets termine de escribir las filas. Esa espera bloqueante
    (sobre todo si Sheets responde lento) es la sospechosa principal de
    que la corrida se 'corte' justo en los checkpoints (cada 500).

    OJO: dentro de este hilo NUNCA se debe llamar a st.* (st.warning,
    st.write, etc.) — Streamlit no es seguro de usar fuera del hilo
    principal del script, así que cualquier error aquí se ignora en
    silencio en vez de mostrarse en pantalla."""
    def _tarea():
        try:
            encabezados = ["Fecha", "Usuario", "Referencia_Original", "Primary_DI_Number",
                           "Nombre_Empresa_FDA", "Codigo_GMDN", "Definicion_GMDN",
                           "Estado_GMDN", "Issuing_Agency"]
            hoja = _obtener_o_crear_hoja(nombre_hoja, encabezados)
            timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            filas_excel = [
                [timestamp, usuario,
                 f.get("Referencia_Original", ""), f.get("Primary_DI_Number", ""),
                 f.get("Nombre_Empresa_FDA", ""), f.get("Codigo_GMDN", ""),
                 f.get("Definicion_GMDN", ""), f.get("Estado_GMDN", ""),
                 f.get("Issuing_Agency", "")]
                for f in filas
            ]
            hoja.append_rows(filas_excel, value_input_option='RAW')
        except Exception:
            pass  # se ignora en silencio — no es seguro llamar st.warning desde este hilo

    hilo = threading.Thread(target=_tarea, daemon=True)
    hilo.start()


def guardar_resultados_eudamed(usuario, filas, nombre_hoja="ResultadosEudamed"):
    if not filas:
        return
    try:
        encabezados = ["Fecha", "Usuario", "Referencia_Original", "Codigo_UDI_DI",
                       "Agencia_Emisora", "Nombre_Dispositivo", "Fabricante",
                       "Referencia_Eudamed", "Nota_Revision", "Debug_Texto_Detalle"]
        hoja = _obtener_o_crear_hoja(nombre_hoja, encabezados)
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        filas_excel = [
            [timestamp, usuario,
             f.get("Referencia_Original", ""), f.get("Codigo_UDI_DI", ""),
             f.get("Agencia_Emisora", ""), f.get("Nombre_Dispositivo", ""),
             f.get("Fabricante", ""), f.get("Referencia_Eudamed", ""),
             f.get("Nota_Revision", ""), f.get("Debug_Texto_Detalle", "")]
            for f in filas
        ]
        hoja.append_rows(filas_excel, value_input_option='RAW')
    except Exception as e:
        st.warning(f"No se pudieron guardar los resultados en el histórico de Google Sheets: {e}")


# ==========================================================
# KEEP-ALIVE — evita que la pestaña/sesión se quede "dormida" si
# el usuario deja el PC sin tocar nada mientras corre una extracción.
# ==========================================================
# Streamlit Cloud puede cerrar el WebSocket de una sesión si el
# NAVEGADOR deja de mandarle señales de actividad por mucho tiempo
# (pestaña en segundo plano, PC en reposo, etc.). Esto NO lo controla
# tu código de Python -- es la infraestructura del hosting. Lo único
# que SÍ podemos controlar desde aquí es que el propio NAVEGADOR nunca
# deje de estar "activo": este pequeño bloque de HTML/JS se inyecta en
# cada pantalla y manda un "ping" invisible cada 20 segundos, lo que
# mantiene el WebSocket con tráfico constante y reduce mucho el riesgo
# de que se considere inactivo y se cierre solo.
#
# IMPORTANTE -- esto NO sustituye los checkpoints de guardado: si pese a
# todo el contenedor llega a reiniciarse (por ejemplo, por un despliegue
# nuevo o un límite duro de Streamlit Cloud), el keep-alive no puede
# evitarlo. Por eso el guardado en Sheets ahora es síncrono y frecuente
# (ver INTERVALO_GUARDADO_GUDID más abajo): así nunca se pierde más de
# un puñado de referencias, sin importar qué tan tarde se note el corte.
def _inyectar_keep_alive():
    st.markdown(
        """
        <script>
        (function () {
            if (window._nexuscoreKeepAliveActivo) { return; }
            window._nexuscoreKeepAliveActivo = true;
            setInterval(function () {
                try {
                    document.dispatchEvent(new Event('visibilitychange'));
                    window.dispatchEvent(new Event('focus'));
                } catch (e) {}
            }, 20000);
        })();
        </script>
        """,
        unsafe_allow_html=True
    )


def _boton_activar_notificaciones():
    """Botón que pide permiso al navegador para mostrar notificaciones de
    escritorio (las mismas que usan Gmail/Slack/etc.) -- solo hace falta
    activarlo una vez; el navegador recuerda el permiso para las próximas
    visitas. Necesario porque los navegadores exigen un clic real del
    usuario para mostrar el cuadro de 'permitir notificaciones', no se
    puede pedir automáticamente al cargar la página.

    IMPORTANTE: usa components.html (un iframe real) en vez de st.markdown,
    porque st.markdown NO ejecuta las etiquetas <script> que inyecta -- los
    navegadores ignoran por seguridad cualquier <script> insertado como
    texto/HTML plano, sin importar el framework. Un iframe sí ejecuta
    JavaScript normalmente porque es un documento aparte, no texto insertado.

    Además, opera sobre 'window.parent' (la página real de NexusCore) en vez
    de sobre el propio iframe del componente -- el permiso de notificaciones
    tiene que quedar asociado al sitio real, no al iframe interno donde vive
    este botón."""
    components.html(
        """
        <button id="nx-btn-notif" style="
            background:#0b1d3a; color:white; border:none; border-radius:8px;
            padding:8px 16px; cursor:pointer; font-size:14px;
        ">🔔 Activar notificaciones del navegador</button>
        <script>
        (function () {
            var win = window.parent || window;
            var btn = document.getElementById('nx-btn-notif');
            if (!btn) { return; }

            function reflejarEstado() {
                if (typeof win.Notification === 'undefined') {
                    btn.innerText = '⚠ Tu navegador no soporta notificaciones';
                    btn.disabled = true;
                } else if (win.Notification.permission === 'granted') {
                    btn.innerText = '🔔 Notificaciones activadas ✔';
                } else if (win.Notification.permission === 'denied') {
                    btn.innerText = '⚠ Bloqueadas — revisa la configuración de notificaciones del sitio';
                }
            }
            try { reflejarEstado(); } catch (e) {}

            btn.addEventListener('click', function () {
                try {
                    if (typeof win.Notification === 'undefined') { return; }
                    if (win.Notification.permission === 'denied') {
                        btn.innerText = '⚠ Bloqueadas — revisa la configuración de notificaciones del sitio';
                        return;
                    }
                    win.Notification.requestPermission().then(function (perm) {
                        reflejarEstado();
                        if (perm === 'granted') {
                            new win.Notification('NexusCore', {body: 'Te voy a avisar aquí cuando termine una extracción larga.'});
                        }
                    });
                } catch (e) {
                    btn.innerText = '⚠ No se pudo activar (' + e.message + ')';
                }
            });
        })();
        </script>
        """,
        height=45,
    )


def _disparar_notificacion_navegador(titulo, cuerpo):
    """Muestra una notificación de escritorio si el usuario ya dio el
    permiso (con el botón de arriba) -- si no lo dio, no hace nada (los
    navegadores no dejan pedir permiso fuera de un clic real, así que no
    se puede forzar en este punto). También cambia el título de la pestaña
    del navegador como respaldo (eso SÍ es visible de inmediato en la barra
    de pestañas, incluso sin haber activado el permiso de notificaciones).

    Útil para procesos largos (Eudamed, AccessGudid, búsqueda en
    documentos): así el usuario puede cambiar de pestaña y se entera cuando
    termina, en vez de tener que quedarse revisando la pantalla."""
    titulo_seguro = json.dumps(titulo)
    cuerpo_seguro = json.dumps(cuerpo)
    components.html(
        f"""
        <script>
        (function () {{
            var win = window.parent || window;
            try {{
                if (typeof win.Notification !== 'undefined' && win.Notification.permission === 'granted') {{
                    new win.Notification({titulo_seguro}, {{body: {cuerpo_seguro}}});
                }}
            }} catch (e) {{}}
            try {{
                win.document.title = '✅ ' + {titulo_seguro};
            }} catch (e) {{}}
        }})();
        </script>
        """,
        height=0,
    )


# ==========================================================
# CONFIGURACIÓN DE LA PÁGINA
# ==========================================================
st.set_page_config(
    page_title="NexusCore", page_icon="🔬", layout="wide",
    initial_sidebar_state="expanded"
)

b64_gudid   = buscar_logo("logo_gudid")
b64_invima  = buscar_logo("logo_invima")
b64_eudamed = buscar_logo("logo_eudamed")
b64_gmdn    = buscar_logo("logo_gmdn")
b64_fda     = buscar_logo("logo_fda")

# ==========================================================
# INICIALIZACIÓN DE SESSION STATE
# ==========================================================
if "autenticado"             not in st.session_state: st.session_state["autenticado"]             = False
if "usuario_guardado"        not in st.session_state: st.session_state["usuario_guardado"]        = ""
if "usuario_activo_real"     not in st.session_state: st.session_state["usuario_activo_real"]     = ""
if "seccion_activa"          not in st.session_state: st.session_state["seccion_activa"]          = "Inicio"
if "lista_filtros_company"   not in st.session_state: st.session_state["lista_filtros_company"]   = [""]
if "mostrar_modal_perfil"    not in st.session_state: st.session_state["mostrar_modal_perfil"]    = False
if "eudamed_iniciar"         not in st.session_state: st.session_state["eudamed_iniciar"]         = False
if "eudamed_archivo_bytes"   not in st.session_state: st.session_state["eudamed_archivo_bytes"]   = None
if "eudamed_archivo_nombre"  not in st.session_state: st.session_state["eudamed_archivo_nombre"]  = ""

# ==========================================================
# CSS GLOBAL (LOGIN + INTERIOR)
# ==========================================================
CSS_GLOBAL = """
<style>
[data-testid="stSidebar"] {
    display: flex !important;
    visibility: visible !important;
    transform: none !important;
    min-width: 260px !important;
    width: 260px !important;
    margin-left: 0px !important;
    position: relative !important;
    background-color: #0b1d3a !important;
    border-right: 1px solid #061122 !important;
}
[data-testid="stSidebar"][aria-expanded="false"] {
    min-width: 260px !important;
    width: 260px !important;
    margin-left: 0px !important;
}
[data-testid="collapsedControl"],
[data-testid="stSidebarCollapsedControl"] {
    display: flex !important;
    visibility: visible !important;
}
[data-testid="stSidebar"] *:not(button):not(button *) {
    color: #ffffff !important;
}
[data-testid="stSidebar"] input,
[data-testid="stSidebar"] textarea {
    color: #1e293b !important;
    background-color: #ffffff !important;
}
[data-testid="stSidebar"] input::placeholder,
[data-testid="stSidebar"] textarea::placeholder {
    color: #94a3b8 !important;
}
[data-testid="stSidebar"] [data-baseweb="base-input"],
[data-testid="stSidebar"] [data-baseweb="base-input"] > div {
    background-color: #ffffff !important;
}
[data-testid="stSidebar"] [data-testid="stExpander"] {
    background-color: #f8fafc !important;
    border-radius: 8px !important;
    border: 1px solid rgba(255,255,255,0.15) !important;
}
[data-testid="stSidebar"] [data-testid="stExpander"] *:not(button):not(button *):not(input):not(textarea) {
    color: #1e293b !important;
}
[data-testid="stSidebar"] button {
    background-color: #1a365d !important;
    color: #ffffff !important;
    border: 1px solid #2a4d7c !important;
    border-radius: 6px !important;
    font-weight: 600 !important;
}
[data-testid="stSidebar"] button:hover { background-color: #2a4d7c !important; }
[data-testid="stSidebar"] button p,
[data-testid="stSidebar"] button span { color: #ffffff !important; }

.sidebar-header {
    text-align: center; padding: 15px 10px; margin-bottom: 20px;
    color: #ffffff; font-size: 19px; font-weight: 700;
    border-bottom: 1px solid rgba(255,255,255,0.15);
}

.stApp { background-color: #f0f4f8 !important; }
section.main { background-color: #f0f4f8 !important; }

footer, #MainMenu, [data-testid="stToolbar"] {
    visibility: hidden !important; display: none !important;
}
header[data-testid="stHeader"] {
    background-color: transparent !important;
    height: 3rem !important;
    box-shadow: none !important;
}

section.main p, section.main span, section.main label,
section.main h1, section.main h2, section.main h3,
section.main h4, section.main h5, section.main h6 {
    color: #1e293b !important;
}

.stButton > button,
.stDownloadButton > button,
section.main button {
    background-color: #1a365d !important;
    color: #ffffff !important;
    border: none !important;
    border-radius: 7px !important;
    font-weight: 600 !important;
}
.stButton > button:hover,
.stDownloadButton > button:hover,
section.main button:hover { background-color: #2a4d7c !important; color: #ffffff !important; }
.stButton > button:active, section.main button:active { background-color: #0b1d3a !important; color: #ffffff !important; }
.stButton > button:focus, section.main button:focus { background-color: #1a365d !important; color: #ffffff !important; }
.stButton > button:disabled, section.main button:disabled {
    background-color: #94a3b8 !important; color: #e2e8f0 !important; opacity: 0.7 !important;
}
section.main button p, section.main button span,
.stButton > button p, .stButton > button span { color: #ffffff !important; }

section.main input[type="text"],
section.main input[type="password"],
section.main input[type="number"] {
    background-color: #ffffff !important; color: #1e293b !important;
    border: 1.5px solid #cbd5e1 !important; border-radius: 7px !important;
}
section.main [data-baseweb="base-input"],
section.main [data-baseweb="input"] > div {
    background-color: #ffffff !important; border-color: #cbd5e1 !important;
}
div[data-baseweb="base-input"] { background-color: white !important; }
div[data-baseweb="base-input"] > div { background-color: white !important; }
div[data-baseweb="base-input"] input { background-color: white !important; color: #1e293b !important; }
section.main input::placeholder { color: #94a3b8 !important; }
section.main label { color: #374151 !important; }

div[data-baseweb="select"] > div:first-child {
    background-color: white !important; border-color: #cbd5e1 !important;
}
div[data-baseweb="select"] div { background-color: white !important; color: #1e293b !important; }
div[data-baseweb="select"] span { color: #1e293b !important; }
[data-baseweb="select"] svg { fill: #374151 !important; }

[data-testid="stDateInput"] > div,
[data-testid="stDateInput"] > div > div,
[data-testid="stDateInput"] input {
    background-color: #ffffff !important; color: #1e293b !important; border-color: #cbd5e1 !important;
}

[data-baseweb="popover"] div, [data-baseweb="menu"] ul,
ul[role="listbox"] { background-color: white !important; }
li[role="option"] { background-color: white !important; color: #1e293b !important; }
li[role="option"]:hover { background-color: #eff6ff !important; }

section.main [data-baseweb="base-input"] button,
section.main [data-baseweb="input"] button {
    background-color: #1a365d !important; border: none !important;
    width: 42px !important; min-width: 42px !important; height: 100% !important;
    padding: 0 !important; margin: 0 !important; border-radius: 0 !important;
    display: flex !important; align-items: center !important; justify-content: center !important;
}
section.main [data-baseweb="base-input"] button svg,
section.main [data-baseweb="input"] button svg { fill: #ffffff !important; width: 17px !important; height: 17px !important; }
section.main [data-baseweb="base-input"] button:hover,
section.main [data-baseweb="input"] button:hover { background-color: #2a4d7c !important; }

div[data-testid="stFileUploadDropzone"] {
    background-color: #eef2ff !important;
    border: 2px dashed #1a365d !important; border-radius: 8px !important;
}
div[data-testid="stFileUploadDropzone"] > div { background-color: #eef2ff !important; }
div[data-testid="stFileUploadDropzone"] * { color: #374151 !important; }
div[data-testid="stFileUploadDropzone"] button {
    background-color: #1a365d !important; color: white !important;
    border-radius: 6px !important; border: none !important;
}
div[data-testid="stFileUploadDropzone"] button * { color: white !important; }

[data-testid="stMetric"] {
    background-color: #ffffff !important; border-radius: 10px !important;
    padding: 14px 18px !important; border: 1px solid #dce4f5 !important;
    box-shadow: 0 1px 4px rgba(0,0,0,0.06) !important;
}
[data-testid="stMetricLabel"] p { color: #374151 !important; }
[data-testid="stMetricValue"] { color: #0b1d3a !important; }

.prog-wrap {
    width: 100%; background-color: #e2e8f0; border: 2px solid #1e40af;
    border-radius: 8px; padding: 3px; height: 30px; overflow: hidden; margin: 14px 0;
}
.prog-bar {
    height: 100%; border-radius: 5px;
    background-image: repeating-linear-gradient(-45deg, #1e40af, #1e40af 12px, #e2e8f0 12px, #e2e8f0 18px);
    transition: width 0.2s ease-in-out;
}

.header-box {
    background-color: #ffffff !important;
    padding: 12px 24px; border-radius: 10px;
    box-shadow: 0px 2px 8px rgba(0,0,0,0.07);
    margin-bottom: 22px;
    display: flex; justify-content: space-between; align-items: center; gap: 12px;
}
.header-titulo { color: #0b1d3a !important; font-size: 20px; font-weight: 700; margin: 0; }
.header-right { display: flex; align-items: center; gap: 10px; }
.user-pill {
    font-size: 13px; color: #0b1d3a !important;
    background-color: #eff6ff !important;
    padding: 7px 15px; border-radius: 20px;
    border: 1px solid #bfdbfe !important; font-weight: 500;
    white-space: nowrap; display: inline-flex; align-items: center; gap: 6px;
}
.badge-admin {
    font-size: 10px; color: #ffffff !important;
    background-color: #dc2626 !important;
    padding: 2px 8px; border-radius: 10px;
    font-weight: 700; letter-spacing: 0.4px;
}
.btn-perfil-header > button,
.btn-inicio-header > button {
    background-color: #0b1d3a !important;
    color: #ffffff !important;
    border: 2px solid #2a4d7c !important;
    border-radius: 20px !important;
    font-size: 13px !important;
    font-weight: 600 !important;
    padding: 6px 16px !important;
    white-space: nowrap !important;
}
.btn-perfil-header > button:hover,
.btn-inicio-header > button:hover { background-color: #1a365d !important; }
.btn-perfil-header > button p,
.btn-perfil-header > button span,
.btn-inicio-header > button p,
.btn-inicio-header > button span { color: #ffffff !important; }

.card-azul {
    background-color: #ffffff !important; padding: 22px; border-radius: 12px;
    box-shadow: 0 3px 10px rgba(0,0,0,0.06); border-left: 5px solid #0b1d3a; margin-bottom: 16px;
}
.card-azul h4 { color: #0b1d3a !important; font-size: 15px !important; font-weight: 700 !important; margin: 0 0 6px 0 !important; }
.card-azul p  { color: #475569 !important; font-size: 13px !important; margin: 0 !important; }

.card-roja {
    background-color: #fff5f5 !important; padding: 22px; border-radius: 12px;
    box-shadow: 0 3px 10px rgba(0,0,0,0.06); border-left: 5px solid #dc2626; margin-bottom: 16px;
}
.card-roja h4 { color: #991b1b !important; font-size: 15px !important; font-weight: 700 !important; margin: 0 0 6px 0 !important; }
.card-roja p  { color: #475569 !important; font-size: 13px !important; margin: 0 !important; }

.admin-card {
    background-color: #ffffff !important; border-radius: 12px !important;
    padding: 22px !important; box-shadow: 0 3px 10px rgba(0,0,0,0.07) !important;
    border-top: 4px solid #dc2626 !important; margin-bottom: 20px !important;
}
.admin-card-title { color: #991b1b !important; font-size: 15px !important; font-weight: 700 !important; margin: 0 0 16px 0 !important; display: block; }

.perfil-card {
    background-color: #ffffff !important; border-radius: 12px !important;
    padding: 22px !important; box-shadow: 0 3px 10px rgba(0,0,0,0.07) !important;
    border-top: 4px solid #0b1d3a !important; margin-bottom: 20px !important;
}
.perfil-card-title { color: #0b1d3a !important; font-size: 15px !important; font-weight: 700 !important; margin: 0 0 16px 0 !important; display: block; }

.tabla-usr {
    width: 100%; border-collapse: collapse; border-radius: 8px;
    overflow: hidden; border: 1px solid #e2e8f0; margin-top: 8px;
}
.tabla-usr th {
    background-color: #0b1d3a !important; color: #ffffff !important;
    padding: 10px 14px; font-size: 13px; text-align: left;
}
.tabla-usr td {
    padding: 9px 14px; font-size: 13px; color: #1e293b !important;
    border-bottom: 1px solid #e2e8f0; background-color: #ffffff !important;
}
.tabla-usr tr:last-child td { border-bottom: none; }
.tabla-usr tr:hover td { background-color: #eff6ff !important; }
.meta-txt { color: #64748b !important; font-size: 12px; margin-top: 8px; }

.footer-box {
    margin-top: 50px; padding: 22px 0;
    border-top: 1px solid #e2e8f0; text-align: center; font-size: 13px;
}
.footer-box p, .footer-box a, .footer-box span { color: #64748b !important; }
.footer-links { display: flex; justify-content: center; gap: 28px; margin-bottom: 8px; flex-wrap: wrap; }
.footer-links a { color: #0b1d3a !important; text-decoration: none; font-weight: 500; }

.col-extraccion-titulo {
    background-color: #ffffff !important; padding: 14px 18px; border-radius: 10px 10px 0 0;
    border-bottom: 3px solid #1a365d; margin-bottom: 14px; font-weight: 700; font-size: 16px;
    color: #0b1d3a !important; display:flex; align-items:center; gap:8px;
}
.col-extraccion-titulo.eudamed { border-bottom-color: #0e7490; }

@media (max-width: 768px) {
    .header-box { flex-direction: column !important; gap: 8px !important; padding: 12px !important; text-align: center !important; }
    .header-right { flex-wrap: wrap; justify-content: center; }
    .header-titulo { font-size: 15px !important; }
    .user-pill { font-size: 11px !important; }
    .card-azul, .card-roja, .admin-card, .perfil-card { padding: 14px !important; }
    [data-testid="stSidebar"] { min-width: 220px !important; width: 220px !important; }
}

::-webkit-scrollbar { width: 5px; height: 5px; }
::-webkit-scrollbar-thumb { background: #cbd5e1; border-radius: 3px; }
</style>
"""

CSS_LOGIN = """
<style>
.stApp {
    background-image: linear-gradient(rgba(15,32,67,0.65), rgba(15,32,67,0.85)),
                      url('https://images.unsplash.com/photo-1576091160399-112ba8d25d1d?q=80&w=2070');
    background-size: cover; background-position: center; background-attachment: fixed;
}
header, footer, #MainMenu {
    visibility: hidden !important; display: none !important;
}
[data-testid="stSidebar"] {
    background-color: #0b1d3a !important;
}
[data-testid="stSidebar"] * { visibility: hidden !important; }
div[data-testid="stForm"] {
    background-color: #ffffff !important; border-radius: 16px !important;
    padding: 40px 36px !important; box-shadow: 0px 12px 40px rgba(0,0,0,0.35) !important;
    max-width: 480px !important; margin: 0 auto !important;
}
div[data-testid="stForm"] label,
div[data-testid="stForm"] p,
div[data-testid="stForm"] span:not([data-baseweb]) { color: #1a1a2e !important; }
div[data-testid="stForm"] input {
    background-color: #f8fafc !important; color: #1a1a2e !important;
    border: 1.5px solid #cbd5e1 !important; border-radius: 8px !important;
}
div[data-testid="stForm"] input::placeholder { color: #94a3b8 !important; }
div[data-testid="stForm"] [data-baseweb="base-input"] {
    border-radius: 8px !important; overflow: hidden !important;
    background-color: #f8fafc !important; border: 1.5px solid #cbd5e1 !important;
}
div[data-testid="stForm"] [data-baseweb="base-input"] > div { background-color: transparent !important; }
div[data-testid="stForm"] div[data-testid="stFormSubmitButton"] button,
div[data-testid="stForm"] div[data-testid="stFormSubmitButton"] button p,
div[data-testid="stForm"] div[data-testid="stFormSubmitButton"] button span {
    background-color: #1a365d !important; color: #ffffff !important; font-weight: 700 !important;
}
div[data-testid="stForm"] div[data-testid="stFormSubmitButton"] button:hover { background-color: #2a4d7c !important; }
div[data-testid="stForm"] [data-baseweb="checkbox"] p,
div[data-testid="stForm"] [data-baseweb="checkbox"] label { color: #374151 !important; }
div[data-testid="stPasswordInput"] button {
    background-color: #1a365d !important; border: none !important;
    width: 42px !important; height: 100% !important; padding: 0 !important; margin: 0 !important;
    display: flex !important; align-items: center !important; justify-content: center !important;
}
div[data-testid="stPasswordInput"] button svg,
div[data-testid="stPasswordInput"] button svg path { fill: #ffffff !important; stroke: #ffffff !important; }
div[data-testid="stPasswordInput"] button:hover { background-color: #2a4d7c !important; }

.contenedor-logos-principales {
    display: flex; justify-content: center; align-items: center;
    gap: 20px; margin-bottom: 24px; height: 70px;
}
.logo-header-invima { height: 72px !important; width: auto !important; object-fit: contain; }
.logo-header-fda    { height: 46px !important; width: auto !important; object-fit: contain; }
.barra-sep { width: 3px; height: 55px; background-color: #00b4d8; border-radius: 2px; }
.login-title  { color: #0b1d3a !important; font-size: 22px; font-weight: 700; text-align: center; margin-bottom: 4px; }
.login-desc   { color: #64748b !important; font-size: 13px; text-align: center; margin-bottom: 20px; }
.soporte-inferior { border-top: 1px solid #e2e8f0; margin-top: 28px; padding-top: 20px; }
.soporte-titulo { font-size: 11px; font-weight: 700; color: #94a3b8 !important; margin-bottom: 16px; text-transform: uppercase; letter-spacing: 0.5px; }
.fila-logos { display: flex; justify-content: space-around; align-items: center; flex-wrap: wrap; gap: 10px; }
.logo-gudid   { height: 126px !important; width: auto !important; object-fit: contain; max-width: 220px !important; }
.logo-eudamed { height: 126px !important; width: auto !important; object-fit: contain; max-width: 220px !important; }
.logo-gmdn    { height: 63px  !important; width: auto !important; object-fit: contain; max-width: 220px !important; }
@media (max-width: 768px) {
    div[data-testid="stForm"] { padding: 24px 16px !important; margin: 0 6px !important; }
    .logo-header-invima { height: 48px !important; }
    .logo-header-fda    { height: 30px !important; }
    .login-title { font-size: 18px !important; }
    .fila-logos { gap: 8px !important; }
    .logo-gudid, .logo-eudamed { height: 80px !important; }
    .logo-gmdn { height: 42px !important; }
}
</style>
"""

# ==========================================================
# PANTALLA DE LOGIN
# ==========================================================
if not st.session_state["autenticado"]:
    st.markdown(CSS_LOGIN, unsafe_allow_html=True)
    st.markdown("<br><br>", unsafe_allow_html=True)
    _, col_centro, _ = st.columns([1, 1.4, 1])

    with col_centro:
        with st.form("formulario_login", clear_on_submit=False):
            html_cab = '<div class="contenedor-logos-principales">'
            if b64_invima: html_cab += f'<img class="logo-header-invima" src="data:image/png;base64,{b64_invima}">'
            html_cab += '<div class="barra-sep"></div>'
            if b64_fda:    html_cab += f'<img class="logo-header-fda" src="data:image/png;base64,{b64_fda}">'
            html_cab += '</div>'
            st.markdown(html_cab, unsafe_allow_html=True)

            st.markdown("<div class='login-title'>NexusCore</div>", unsafe_allow_html=True)
            st.markdown("<div class='login-desc'>Gestión Automatizada de Dispositivos Médicos</div>", unsafe_allow_html=True)

            usuario    = st.text_input("Nombre de usuario", value=st.session_state["usuario_guardado"], placeholder="Introduzca su usuario").strip()
            contraseña = st.text_input("Contraseña", type="password", placeholder="Introduzca su contraseña")
            recordar   = st.checkbox("Recordar mi usuario en este equipo", value=(st.session_state["usuario_guardado"] != ""))
            boton_ingresar = st.form_submit_button("Acceder", use_container_width=True)

            html_sop = '<div class="soporte-inferior"><div class="soporte-titulo">Bases de datos vinculadas</div><div class="fila-logos">'
            if b64_gudid:   html_sop += f'<img class="logo-gudid"   src="data:image/png;base64,{b64_gudid}">'
            if b64_eudamed: html_sop += f'<img class="logo-eudamed" src="data:image/png;base64,{b64_eudamed}">'
            if b64_gmdn:    html_sop += f'<img class="logo-gmdn"    src="data:image/png;base64,{b64_gmdn}">'
            html_sop += '</div></div>'
            st.markdown(html_sop, unsafe_allow_html=True)

            if boton_ingresar:
                if not usuario or not contraseña:
                    st.warning("Por favor complete todos los campos.")
                elif validar_usuario(usuario, contraseña):
                    st.session_state["autenticado"]         = True
                    st.session_state["usuario_activo_real"] = usuario
                    st.session_state["usuario_guardado"]    = usuario if recordar else ""
                    st.session_state["_transicion_login"]   = True
                    st.success("✔ Credenciales válidas. Accediendo...")
                    time.sleep(0.5)
                    st.rerun()
                else:
                    st.error("❌ Usuario o contraseña incorrectos.")
    st.stop()

# ==========================================================
# INTERFAZ INTERNA (usuario autenticado)
# ==========================================================
else:
    st.markdown(CSS_GLOBAL, unsafe_allow_html=True)

    # KEEP-ALIVE: se inyecta en TODAS las pantallas internas, no solo en
    # Extracción Masiva, así la sesión se mantiene activa sin importar en
    # qué pestaña de la app esté el usuario mientras espera.
    _inyectar_keep_alive()

    # NOTA IMPORTANTE SOBRE EL CIERRE DE SESIÓN:
    # st.session_state["autenticado"] SOLO se pone en False en un único
    # lugar de todo el archivo: el botón "🚪 Cerrar Sesión" del sidebar
    # (lo ves más abajo). No hay ningún timeout, expiración por tiempo,
    # ni lógica de inactividad en este código que cierre la sesión por su
    # cuenta -- así que, de parte de la APP, la sesión nunca se cierra
    # sola. Si alguna vez ves que "se salió solo", la causa está en la
    # infraestructura de Streamlit Cloud (reinicio de contenedor), no en
    # esta lógica.

    # Pantalla de carga breve que tapa el parpadeo de la transición justo
    # después de iniciar sesión (mientras el sidebar y el contenido
    # principal terminan de armarse). Solo se muestra UNA vez, justo
    # después del login. Se guarda en una variable local (no se consume
    # con 'pop' todavía) porque se va a usar dos veces: una para tapar el
    # contenido principal, y otra más abajo para tapar también el sidebar
    # por separado (son contenedores distintos en el HTML de Streamlit;
    # un solo overlay puede quedar "atrapado" dentro de uno de los dos).
    mostrar_transicion_login = st.session_state.get("_transicion_login", False)
    st.session_state["_transicion_login"] = False

    def _html_overlay_transicion(id_html):
        return f"""
            <style>
            @keyframes fadeOutOverlayLogin {{
                0%   {{ opacity: 1; }}
                85%  {{ opacity: 1; }}
                100% {{ opacity: 0; visibility: hidden; }}
            }}
            @keyframes spinOverlayLogin {{ to {{ transform: rotate(360deg); }} }}
            #{id_html} {{
                position: fixed !important; top: 0 !important; left: 0 !important;
                width: 100vw !important; height: 100vh !important;
                z-index: 2147483647 !important;
                background-color: #0b1d3a;
                display: flex; align-items: center; justify-content: center;
                flex-direction: column;
                animation: fadeOutOverlayLogin 3.2s ease forwards;
            }}
            #{id_html} .spinner-login {{
                width: 42px; height: 42px;
                border: 4px solid rgba(255,255,255,0.25);
                border-top-color: #ffffff;
                border-radius: 50%;
                animation: spinOverlayLogin 0.8s linear infinite;
                margin-bottom: 16px;
            }}
            </style>
            <div id="{id_html}">
                <div class="spinner-login"></div>
                <div style="color:#ffffff;font-size:15px;font-weight:600;letter-spacing:0.3px;">
                    Cargando tu sesión...
                </div>
            </div>
        """

    if mostrar_transicion_login:
        st.markdown(_html_overlay_transicion("overlay-transicion-login-main"), unsafe_allow_html=True)

    es_admin = st.session_state["usuario_activo_real"].strip().lower() == ADMIN_USER.lower()
    usuario_sesion = st.session_state["usuario_activo_real"]

    _perfil_sesion = obtener_perfil(usuario_sesion)
    nombre_visible_sesion = (
        (_perfil_sesion.get("nombre", "") if _perfil_sesion else "") or usuario_sesion
    ).strip() or usuario_sesion

    # Al iniciar sesión (una sola vez por sesión, no en cada rerun): se
    # limpian los logs de más de 72h, y se avisa si algo del propio
    # usuario está a 12h o menos de eliminarse.
    if not st.session_state.get("_avisos_72h_revisados"):
        st.session_state["_avisos_72h_revisados"] = True
        _limpiar_logs_antiguos()
        avisos_72h = _obtener_avisos_eliminacion_pendiente(usuario_sesion)
        for aviso in avisos_72h:
            st.warning(
                f"⏳ Tu resultado **'{aviso['nombre']}'** ({aviso['tipo']}) se eliminará en "
                f"~{aviso['horas_restantes']}h (las pestañas de resultados se borran solas a las 72h "
                "de antigüedad). Descárgalo en Excel antes si todavía lo necesitas."
            )

    # ── SIDEBAR ──────────────────────────────────────────
    with st.sidebar:
        if mostrar_transicion_login:
            st.markdown(_html_overlay_transicion("overlay-transicion-login-sidebar"), unsafe_allow_html=True)
        st.markdown('<div class="sidebar-header">⚙️ Opciones del Sistema</div>', unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#94a3b8;font-size:10px;text-transform:uppercase;"
            "font-weight:700;margin:0 0 10px 5px;letter-spacing:0.5px;'>Navegación</p>",
            unsafe_allow_html=True
        )

        nav_items = [
            ("🏠 Menú Principal",       "Inicio"),
            ("🚀 Extracción Masiva",     "ExtraccionMasiva"),
            ("✅ Registros Sanitarios", "ValidacionRS"),
            ("📄 Documentación Post-Venta", "DocumentacionPostVenta"),
            ("🔢 Codificación",          "Codificacion"),
            ("📁 Creación de Dossier",   "CreacionDossier"),
            ("📋 Historiales y Reportes", "Historiales"),
        ]
        for label, seccion in nav_items:
            if st.button(label, key=f"nav_{seccion}", use_container_width=True):
                st.session_state["seccion_activa"] = seccion
                st.rerun()
            st.markdown("<div style='margin-top:8px'></div>", unsafe_allow_html=True)

        if es_admin:
            st.markdown(
                "<hr style='border-color:rgba(255,255,255,0.15);margin:16px 0 10px;'>",
                unsafe_allow_html=True
            )
            st.markdown(
                "<p style='color:#fca5a5;font-size:10px;text-transform:uppercase;"
                "font-weight:700;margin:0 0 8px 5px;'>Administración</p>",
                unsafe_allow_html=True
            )
            if st.button("👥 Panel de Administración", key="nav_Admin", use_container_width=True):
                st.session_state["seccion_activa"] = "Admin"
                st.rerun()

        st.markdown("<br><br>", unsafe_allow_html=True)
        # ÚNICO lugar donde "autenticado" pasa a False -- ver nota arriba.
        if st.button("🚪 Cerrar Sesión", key="btn_cerrar_sesion", use_container_width=True):
            st.session_state["autenticado"] = False
            st.session_state["usuario_activo_real"] = ""
            st.session_state["seccion_activa"] = "Inicio"
            st.session_state["_avisos_72h_revisados"] = False
            for clave_cache in ["mod_cache", "dm_cache", "analisis_remisiones"]:
                st.session_state.pop(clave_cache, None)
            st.rerun()

    # ── HEADER ──────────────────────────────────────────
    badge = '<span class="badge-admin">ADMIN</span>' if es_admin else ""

    col_titulo, col_inicio_btn, col_perfil_btn = st.columns([4.6, 1, 1])
    with col_titulo:
        st.markdown(
            f'<div style="background:#ffffff;padding:12px 24px;border-radius:10px;'
            f'box-shadow:0 2px 8px rgba(0,0,0,0.07);margin-bottom:22px;'
            f'display:flex;align-items:center;justify-content:space-between;">'
            f'<span class="header-titulo">NexusCore</span>'
            f'<span class="user-pill">👤 <b>{nombre_visible_sesion}</b>{badge}</span>'
            f'</div>',
            unsafe_allow_html=True
        )
    with col_inicio_btn:
        st.markdown('<div class="btn-inicio-header">', unsafe_allow_html=True)
        if st.button("🏠 Inicio", key="btn_header_inicio", use_container_width=True):
            st.session_state["seccion_activa"] = "Inicio"
            st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)
    with col_perfil_btn:
        st.markdown('<div class="btn-perfil-header">', unsafe_allow_html=True)
        if st.button("⚙️ Mi Perfil", key="btn_header_perfil", use_container_width=True):
            st.session_state["seccion_activa"] = "Perfil"
            st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)

    # ==========================================================
    # VISTA 0: MI PERFIL
    # ==========================================================
    if st.session_state["seccion_activa"] == "Perfil":
        st.markdown("<h3 style='color:#0b1d3a;'>👤 Mi Perfil</h3>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;'>Actualice sus datos personales y, si lo desea, "
            "su contraseña de acceso. Los cambios quedan reflejados de inmediato en el "
            "Panel de Administración.</p>",
            unsafe_allow_html=True
        )

        perfil_actual = obtener_perfil(usuario_sesion) or {}

        st.markdown('<div class="perfil-card"><span class="perfil-card-title">📝 Datos Personales</span>', unsafe_allow_html=True)
        st.text_input("Usuario", value=usuario_sesion, disabled=True, key="perfil_usuario_ro")
        nuevo_nombre = st.text_input(
            "Nombre completo",
            value=str(perfil_actual.get("nombre", "")),
            placeholder="Ej: Juan Pérez",
            key="perfil_nombre"
        )
        fecha_guardada = parsear_fecha(perfil_actual.get("fecha_nacimiento", ""))
        nueva_fecha = st.date_input(
            "Fecha de nacimiento",
            value=fecha_guardada if fecha_guardada else datetime.date(2000, 1, 1),
            min_value=datetime.date(1920, 1, 1),
            max_value=datetime.date.today(),
            key="perfil_fecha"
        )
        st.markdown('</div>', unsafe_allow_html=True)

        st.markdown('<div class="perfil-card"><span class="perfil-card-title">🔑 Cambiar mi Contraseña (opcional)</span>', unsafe_allow_html=True)
        st.caption("Deje estos dos campos vacíos si no desea cambiar su contraseña actual.")
        pwd_nueva     = st.text_input("Nueva contraseña",          type="password", key="perfil_pwd1", placeholder="Nueva contraseña")
        pwd_confirmar = st.text_input("Confirmar nueva contraseña", type="password", key="perfil_pwd2", placeholder="Repita la nueva contraseña")
        st.markdown('</div>', unsafe_allow_html=True)

        if st.button("💾 Guardar Cambios", key="btn_guardar_perfil", use_container_width=True):
            if (pwd_nueva or pwd_confirmar) and pwd_nueva != pwd_confirmar:
                st.error("Las contraseñas nuevas no coinciden.")
            elif pwd_nueva and len(pwd_nueva) < 4:
                st.warning("La nueva contraseña debe tener mínimo 4 caracteres.")
            else:
                ok, msg = actualizar_perfil(
                    usuario_sesion,
                    nuevo_nombre=nuevo_nombre,
                    nueva_fecha=nueva_fecha.strftime("%Y-%m-%d"),
                    nueva_password=pwd_nueva if pwd_nueva else None
                )
                if ok:
                    st.success(f"✔ {msg} (visible en el Panel de Administración al instante)")
                    registrar_log(usuario_sesion, "Actualizó su perfil", "-")
                    time.sleep(0.6)
                    st.rerun()
                else:
                    st.error(f"❌ {msg}")

    # ==========================================================
    # VISTA 1: MENÚ PRINCIPAL
    # ==========================================================
    elif st.session_state["seccion_activa"] == "Inicio":
        st.markdown("<h3 style='color:#0b1d3a;margin-bottom:4px;'>Menú Principal</h3>", unsafe_allow_html=True)
        st.markdown("<p style='color:#475569;margin-bottom:20px;'>Seleccione una de las siguientes opciones:</p>", unsafe_allow_html=True)

        st.markdown("""
            <div class="card-azul">
                <h4>1. Extracción Masiva (AccessGudid + Eudamed)</h4>
                <p>Carga masiva de archivos Excel para cruce con AccessGUDID (FDA) y Eudamed (UE), en una sola pantalla dividida.</p>
            </div>""", unsafe_allow_html=True)
        if st.button("🚀 Ingresar al Módulo de Extracción Masiva", key="btn_ext", use_container_width=True):
            st.session_state["seccion_activa"] = "ExtraccionMasiva"; st.rerun()

        st.markdown("""
            <div class="card-azul" style="border-left-color:#15803d;">
                <h4>✅ Registros Sanitarios de Clientes</h4>
                <p>Lista los registros de tus clientes, valida su vigencia, sube resoluciones o la consulta en línea y obtén el consolidado de referencias amparadas por cada registro.</p>
            </div>""", unsafe_allow_html=True)
        if st.button("✅ Ingresar a Registros Sanitarios", key="btn_val_rs", use_container_width=True):
            st.session_state["seccion_activa"] = "ValidacionRS"; st.rerun()

        st.markdown("""
            <div class="card-azul" style="border-left-color:#0369a1;">
                <h4>2. Consulta de Historiales y Reportes</h4>
                <p>Consulta el historial de referencias buscadas por usuario, con fecha y cantidad de resultados obtenidos.</p>
            </div>""", unsafe_allow_html=True)
        if st.button("📋 Ver Historiales y Reportes", key="btn_hist", use_container_width=True):
            st.session_state["seccion_activa"] = "Historiales"; st.rerun()

        st.markdown("""
            <div class="card-azul" style="border-left-color:#0b1d3a;">
                <h4>3. Mi Perfil</h4>
                <p>Edite su nombre, fecha de nacimiento y contraseña de acceso. Los cambios se reflejan en tiempo real.</p>
            </div>""", unsafe_allow_html=True)
        if st.button("👤 Editar mi Perfil", key="btn_perfil_inicio", use_container_width=True):
            st.session_state["seccion_activa"] = "Perfil"; st.rerun()

        if es_admin:
            st.markdown("""
                <div class="card-roja">
                    <h4>🔐 4. Panel de Administración</h4>
                    <p>Gestión completa de usuarios: agregar, eliminar, ver/cambiar contraseñas y editar datos.</p>
                </div>""", unsafe_allow_html=True)
            if st.button("👥 Ir al Panel de Administración", key="btn_admin", use_container_width=True):
                st.session_state["seccion_activa"] = "Admin"; st.rerun()

    # ==========================================================
    # VISTA 2: EXTRACCIÓN MASIVA — PANTALLA DIVIDIDA
    # AccessGudid (izquierda) | Eudamed (derecha)
    # ==========================================================
    elif st.session_state["seccion_activa"] == "ExtraccionMasiva":
        st.markdown("<h3 style='color:#0b1d3a;margin-bottom:4px;'>🚀 Extracción Masiva</h3>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;margin-bottom:18px;'>Trabaja con ambas fuentes en paralelo: "
            "AccessGUDID (FDA) a la izquierda, Eudamed (UE) a la derecha.</p>",
            unsafe_allow_html=True
        )
        _boton_activar_notificaciones()
        st.caption(
            "Actívalas una vez y te avisa con una notificación de escritorio cuando termine una "
            "extracción larga (Eudamed, AccessGudid o Búsqueda en Documentos), aunque estés en otra "
            "pestaña o ventana."
        )

        st.info(
            "🔒 Esta sesión NO se cierra sola por inactividad: puedes dejar el PC sin tocar mientras "
            "corre la extracción. La pestaña se mantiene activa automáticamente. La única forma de "
            "cerrar tu sesión es con el botón 'Cerrar Sesión' del menú lateral."
        )

        with st.expander("⚙ Configuración general (aplica a AccessGudid y Eudamed)"):
            limite_resultados_compartido = st.number_input(
                "Máximo de resultados a procesar por referencia",
                min_value=1, max_value=200, value=15, step=5,
                key="limite_resultados_compartido",
                help="Si una referencia tiene muchas coincidencias (ej: 'mg1' con 94 resultados en Eudamed, "
                     "o una referencia genérica con muchos dispositivos en AccessGudid), procesarlas todas "
                     "puede tardar mucho. Si necesitas todas, sube este número, pero será más lento."
            )
            st.caption(
                "Si una referencia tiene más resultados que este límite, se te avisará en la tabla "
                "cuántos quedaron sin procesar — en ambas fuentes."
            )

        col_gudid, col_eudamed = st.columns(2)

        # ──────────────────────────────────────────────
        # COLUMNA IZQUIERDA: ACCESSGUDID (FDA)
        # ──────────────────────────────────────────────
        with col_gudid:
            st.markdown('<div class="col-extraccion-titulo">🚀 AccessGudid (FDA)</div>', unsafe_allow_html=True)

            archivo_cargado = st.file_uploader(
                "Sube tu archivo de Excel (.xlsx)", type=["xlsx"], key="uploader_gudid"
            )

            reanudar_gudid = st.checkbox(
                "🔄 Reanudar una corrida interrumpida (en vez de empezar de cero)",
                key="chk_reanudar_gudid",
                help="Si una corrida se cortó (por ejemplo, por un reinicio del servidor mientras el PC "
                     "estaba sin tocar), usa esto para continuar solo con lo que falte, sin repetir lo "
                     "que ya se guardó."
            )
            nombre_hoja_a_reanudar = None
            if reanudar_gudid:
                try:
                    hoja_registro_gudid = _obtener_o_crear_hoja(NOMBRE_HOJA_REGISTRO_PESTANAS, ENCABEZADOS_REGISTRO_PESTANAS)
                    registros_gudid_disponibles = [
                        r for r in hoja_registro_gudid.get_all_records() if r.get("Tipo") == "AccessGudid"
                    ]
                except Exception:
                    registros_gudid_disponibles = []

                if registros_gudid_disponibles:
                    # La corrida más reciente queda preseleccionada primero —
                    # normalmente es la que el usuario quiere continuar.
                    nombres_disponibles_gudid = [r["NombrePestaña"] for r in registros_gudid_disponibles][::-1]
                    nombre_hoja_a_reanudar = st.selectbox(
                        "¿Cuál corrida quieres reanudar? (la más reciente aparece primero)",
                        nombres_disponibles_gudid,
                        key="select_reanudar_gudid"
                    )
                    st.caption(
                        "Sube el MISMO archivo de Excel original completo (con todas las referencias) — "
                        "se va a comparar contra lo que ya está guardado en esa pestaña, y solo se "
                        "procesará lo que falte o lo que haya quedado marcado como 'Error de red'."
                    )
                else:
                    st.info("No hay ninguna corrida de AccessGudid registrada todavía para reanudar.")
                    reanudar_gudid = False

            with st.expander("⚙ Filtrar por fabricante (opcional)"):
                for i in range(len(st.session_state["lista_filtros_company"])):
                    col_campo, col_quitar = st.columns([5, 1])
                    with col_campo:
                        valor_actual = st.text_input(
                            f"Fabricante #{i+1}",
                            value=st.session_state["lista_filtros_company"][i],
                            key=f"company_filtro_{i}",
                            placeholder="Ej: MEDTRONIC",
                            label_visibility="collapsed"
                        )
                        st.session_state["lista_filtros_company"][i] = valor_actual
                    with col_quitar:
                        if len(st.session_state["lista_filtros_company"]) > 1:
                            if st.button("✖", key=f"quitar_company_{i}", use_container_width=True):
                                st.session_state["lista_filtros_company"].pop(i)
                                st.rerun()
                if st.button("➕ Agregar otro fabricante", key="btn_agregar_company", use_container_width=True):
                    st.session_state["lista_filtros_company"].append("")
                    st.rerun()

            company_names_filtro = [
                c.strip().upper() for c in st.session_state["lista_filtros_company"] if c.strip()
            ]

            conectar_boton = st.button(
                "🔄 Reanudar Extracción AccessGudid" if reanudar_gudid else "🚀 Iniciar Extracción AccessGudid",
                disabled=(archivo_cargado is None),
                use_container_width=True, key="btn_iniciar_gudid"
            )

            contenedor_gudid = st.container()

            if archivo_cargado and conectar_boton:
                with contenedor_gudid:
                    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
                    try:
                        bytes_data = archivo_cargado.read()
                        df = pd.read_excel(io.BytesIO(bytes_data), header=None, dtype=str)
                        df[0] = df[0].astype(str).str.strip()
                        referencias_totales = [r for r in df[0].tolist() if r and r != "nan"]
                        total_refs = len(referencias_totales)
                    except Exception as e:
                        st.error(f"Error al abrir el archivo de Excel: {e}"); st.stop()

                    # cantidad_previamente_completadas / total_refs_original_excel:
                    # se usan SOLO para que el contador en pantalla muestre el
                    # avance REAL acumulado (incluyendo lo ya guardado en una
                    # corrida anterior), en vez de reiniciar visualmente en 0
                    # cada vez que se reanuda. La lista que se procesa de
                    # verdad (referencias_totales) ya estaba bien filtrada en
                    # el código original — esto solo corrige lo que se MUESTRA.
                    if reanudar_gudid and nombre_hoja_a_reanudar:
                        # Modo reanudar: se compara contra lo que ya está guardado
                        # en esa pestaña, y solo se procesa lo que falte o lo que
                        # haya quedado marcado como 'Error de red (reintentar)'.
                        nombre_hoja_gudid = nombre_hoja_a_reanudar
                        try:
                            hoja_existente_gudid = _obtener_o_crear_hoja(
                                nombre_hoja_gudid,
                                ["Fecha", "Usuario", "Referencia_Original", "Primary_DI_Number",
                                 "Nombre_Empresa_FDA", "Codigo_GMDN", "Definicion_GMDN",
                                 "Estado_GMDN", "Issuing_Agency"]
                            )
                            # OJO: sin 'numericise_ignore', gspread convierte
                            # referencias que parecen números (ej. '1202.5075')
                            # a float/int — eso rompía la comparación contra el
                            # Excel (que sí las trae como texto) y por eso
                            # 'reanudar' no detectaba nada como ya hecho.
                            filas_existentes_gudid = hoja_existente_gudid.get_all_records(
                                numericise_ignore=['all']
                            )
                        except Exception as e:
                            st.error(f"No se pudo leer la pestaña a reanudar: {e}"); st.stop()

                        refs_para_reintentar = {
                            str(f.get("Referencia_Original", "")).strip() for f in filas_existentes_gudid
                            if str(f.get("Primary_DI_Number", "")).startswith("Error de red")
                        }
                        refs_ya_completas = {
                            str(f.get("Referencia_Original", "")).strip() for f in filas_existentes_gudid
                        } - refs_para_reintentar

                        referencias_totales = [
                            r for r in referencias_totales if str(r).strip() not in refs_ya_completas
                        ]
                        total_refs = len(referencias_totales)

                        # ── CONTADOR REAL ACUMULADO (parte del fix) ──
                        cantidad_previamente_completadas = len(refs_ya_completas)
                        total_refs_original_excel = cantidad_previamente_completadas + total_refs

                        st.success(
                            f"📋 Reanudando '{nombre_hoja_gudid}': {cantidad_previamente_completadas} referencia(s) "
                            f"ya listas de {total_refs_original_excel} totales · {total_refs} pendiente(s) por procesar."
                        )
                        if total_refs == 0:
                            st.info("🎉 No queda nada pendiente — esta corrida ya estaba completa.")
                            st.stop()
                    else:
                        cantidad_previamente_completadas = 0
                        total_refs_original_excel = total_refs
                        st.success(f"📋 Referencias encontradas: {total_refs}")
                        # Cada corrida guarda en SU PROPIA pestaña (no en una
                        # compartida que crece para siempre) — se borra sola a
                        # las 72h. De paso, se limpia cualquier otra pestaña
                        # vieja que ya haya superado ese límite.
                        _ejecutar_limpieza_pestanas_resultado()
                        nombre_hoja_gudid = _generar_nombre_pestana_resultado("AccessGudid", total_refs)
                        _registrar_pestana_resultado(
                            nombre_hoja_gudid, st.session_state["usuario_activo_real"], "AccessGudid", total_refs
                        )

                    if company_names_filtro:
                        st.info(f"🔎 Filtrando por: {', '.join(company_names_filtro)}")
                    st.caption(
                        f"💾 Esta corrida se está guardando en la pestaña '{nombre_hoja_gudid}' de tu Google "
                        "Sheet (se elimina sola a las 72h — descarga el Excel si quieres conservarla más tiempo)."
                    )

                    texto_estado = st.empty()
                    barra_custom = st.empty()
                    tabla_viva   = st.empty()
                    lista_resultados = []
                    session = requests.Session()
                    inicio_tiempo = time.time()

                    # OPTIMIZACIÓN: hasta 5 referencias en paralelo (cada una hace
                    # sus propias peticiones HTTP independientes a AccessGUDID,
                    # así que paralelizar es seguro y acelera bastante el total).
                    # Se bajó de 5 a 3 hilos simultáneos (y de 4 a 2 por cada
                    # referencia con varios dispositivos) para no saturar el
                    # sitio de AccessGUDID con demasiadas conexiones a la vez
                    # — es algo más lento, pero más preciso y confiable.
                    MAX_HILOS_GUDID = 2  # bajado de 3: menos peticiones simultáneas = menos "Error de red" por límite de tasa del servidor

                    def actualizar_barra_gudid(pct):
                        barra_custom.markdown(
                            f'<div class="prog-wrap"><div class="prog-bar" style="width:{pct}%;"></div></div>',
                            unsafe_allow_html=True
                        )

                    completados = 0
                    indice_guardado_gudid = 0  # hasta dónde de lista_resultados ya quedó guardado en Sheets
                    # FIX: se bajó de 200 a 40 -- en una corrida muy larga,
                    # mientras más se tarde en hacer el primer checkpoint, más
                    # se pierde si el proceso se corta antes de llegar a él.
                    # Guardar cada 40 referencias cuesta un poco más de tiempo
                    # total, pero garantiza que NUNCA se pierda más que un
                    # puñado de referencias sin guardar.
                    INTERVALO_GUARDADO_GUDID = 40
                    INTERVALO_TABLA_GUDID = 10  # cada cuántas se refresca la tabla en pantalla (no en cada una)

                    with ThreadPoolExecutor(max_workers=MAX_HILOS_GUDID) as executor:
                        futuros = {
                            executor.submit(
                                _buscar_referencia_accessgudid, ref, session, headers, company_names_filtro,
                                limite_resultados=limite_resultados_compartido
                            ): ref
                            for ref in referencias_totales
                        }
                        for futuro in as_completed(futuros):
                            ref_actual = futuros[futuro]
                            try:
                                try:
                                    filas_ref = futuro.result()
                                except Exception:
                                    filas_ref = [{
                                        "Referencia_Original": ref_actual, "Primary_DI_Number": "Error de red (reintentar)",
                                        "Nombre_Empresa_FDA": "Error de red", "Codigo_GMDN": "Error de red",
                                        "Definicion_GMDN": "Error de red", "Estado_GMDN": "Error de red",
                                        "Issuing_Agency": "Error de red"
                                    }]
                                lista_resultados.extend(filas_ref)
                                completados += 1

                                transcurrido = time.time() - inicio_tiempo
                                promedio = transcurrido / completados
                                restante = promedio * (total_refs - completados)
                                # FIX: el contador ahora muestra el avance REAL
                                # acumulado (lo de corridas anteriores + lo de
                                # esta sesión), no solo "completados/total_refs"
                                # de la lista ya filtrada -- así nunca parece
                                # que "volvió a empezar desde 0".
                                texto_estado.info(
                                    f"⏳ {cantidad_previamente_completadas + completados}/{total_refs_original_excel} "
                                    f"totales (esta sesión: {completados}/{total_refs}) | "
                                    f"⏱ ~{int(restante)}s restantes"
                                )
                                actualizar_barra_gudid(int(completados / total_refs * 100))

                                # La tabla en pantalla NO se refresca en cada
                                # referencia (reenviar todas las filas acumuladas
                                # una por una se vuelve cada vez más pesado con
                                # listas grandes) — solo cada 10, y al final.
                                if completados % INTERVALO_TABLA_GUDID == 0 or completados == total_refs:
                                    tabla_viva.dataframe(pd.DataFrame(lista_resultados), use_container_width=True, height=260)

                                # GUARDADO PROGRESIVO -- FIX: ahora es SÍNCRONO
                                # (bloqueante) en vez de lanzarse en un hilo
                                # aparte. El guardado en background con
                                # threading.Thread era justo lo que podía dejar
                                # datos "a medio escribir" si el contenedor se
                                # reiniciaba mientras ese hilo todavía corría --
                                # al hacerlo síncrono, cuando este bloque
                                # continúa es porque el checkpoint YA quedó
                                # guardado de verdad en Google Sheets. Cuesta
                                # un poco más de tiempo por checkpoint, pero es
                                # muchísimo más confiable.
                                if completados % INTERVALO_GUARDADO_GUDID == 0:
                                    filas_nuevas_gudid = lista_resultados[indice_guardado_gudid:]
                                    if filas_nuevas_gudid:
                                        guardar_resultados_accessgudid(
                                            st.session_state["usuario_activo_real"], filas_nuevas_gudid,
                                            nombre_hoja=nombre_hoja_gudid
                                        )
                                        indice_guardado_gudid = len(lista_resultados)
                            except Exception as e:
                                # Blindaje extra: si algo inesperado falla procesando
                                # esta referencia puntual (no la búsqueda en sí, que
                                # ya tiene su propio manejo, sino algo en este bloque),
                                # se registra y se sigue con las demás en vez de que
                                # toda la corrida se caiga en silencio.
                                lista_resultados.append({
                                    "Referencia_Original": ref_actual, "Primary_DI_Number": "Error de red (reintentar)",
                                    "Nombre_Empresa_FDA": f"Error inesperado: {e}", "Codigo_GMDN": "Error de red",
                                    "Definicion_GMDN": "Error de red", "Estado_GMDN": "Error de red",
                                    "Issuing_Agency": "Error de red"
                                })
                                completados += 1

                    texto_estado.empty(); barra_custom.empty()
                    st.success(f"✨ ¡Completado! ({int(time.time()-inicio_tiempo)}s)")
                    _disparar_notificacion_navegador(
                        "NexusCore — AccessGudid completado",
                        f"Terminó la extracción de {total_refs} referencia(s)."
                    )
                    registrar_log(st.session_state["usuario_activo_real"], f"Extracción masiva AccessGudid ({total_refs} refs)", len(lista_resultados))
                    # Guarda lo que quedó pendiente desde el último checkpoint
                    filas_pendientes_gudid = lista_resultados[indice_guardado_gudid:]
                    if filas_pendientes_gudid:
                        guardar_resultados_accessgudid(
                            st.session_state["usuario_activo_real"], filas_pendientes_gudid,
                            nombre_hoja=nombre_hoja_gudid
                        )

                    df_final = pd.DataFrame(lista_resultados)
                    output = io.BytesIO()
                    with pd.ExcelWriter(output, engine='openpyxl') as writer:
                        df_final.to_excel(writer, index=False)
                    st.download_button(
                        label="📥 Descargar Excel (AccessGudid)",
                        data=output.getvalue(),
                        file_name="resultados_fda.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        use_container_width=True, key="dl_gudid"
                    )
            elif not archivo_cargado:
                st.info("👈 Sube un archivo para activar la monitorización.")

        # ──────────────────────────────────────────────
        # COLUMNA DERECHA: EUDAMED (UE)
        # ──────────────────────────────────────────────
        with col_eudamed:
            st.markdown('<div class="col-extraccion-titulo eudamed">🌍 Eudamed (Unión Europea)</div>', unsafe_allow_html=True)
            st.caption("Usa navegador automatizado: ~10-20s por referencia.")

            archivo_eudamed = st.file_uploader(
                "Sube tu archivo de Excel (.xlsx)", type=["xlsx"], key="uploader_eudamed"
            )
            limite_eudamed = limite_resultados_compartido

            if archivo_eudamed is not None:
                if archivo_eudamed.name != st.session_state.get("eudamed_archivo_nombre", ""):
                    st.session_state["eudamed_archivo_bytes"]  = archivo_eudamed.read()
                    st.session_state["eudamed_archivo_nombre"] = archivo_eudamed.name
                    st.session_state["eudamed_iniciar"]        = False

            hay_archivo_eu = st.session_state.get("eudamed_archivo_bytes") is not None

            reanudar_eudamed = st.checkbox(
                "🔄 Reanudar una corrida interrumpida (en vez de empezar de cero)",
                key="chk_reanudar_eudamed",
                help="Si una corrida se cortó (por ejemplo, por un corte de red o el navegador "
                     "automatizado cerrándose), usa esto para continuar solo con lo que falte, sin "
                     "repetir lo que ya se guardó. Como cada referencia tarda 10-20s, esto ahorra "
                     "mucho tiempo en corridas largas."
            )
            nombre_hoja_a_reanudar_eu = None
            if reanudar_eudamed:
                try:
                    hoja_registro_eu = _obtener_o_crear_hoja(NOMBRE_HOJA_REGISTRO_PESTANAS, ENCABEZADOS_REGISTRO_PESTANAS)
                    registros_eudamed_disponibles = [
                        r for r in hoja_registro_eu.get_all_records() if r.get("Tipo") == "Eudamed"
                    ]
                except Exception:
                    registros_eudamed_disponibles = []

                if registros_eudamed_disponibles:
                    nombres_disponibles_eu = [r["NombrePestaña"] for r in registros_eudamed_disponibles][::-1]
                    nombre_hoja_a_reanudar_eu = st.selectbox(
                        "¿Cuál corrida quieres reanudar? (la más reciente aparece primero)",
                        nombres_disponibles_eu,
                        key="select_reanudar_eudamed"
                    )
                    st.caption(
                        "Sube el MISMO archivo de Excel original completo (con todas las referencias) — "
                        "se va a comparar contra lo que ya está guardado en esa pestaña, y solo se "
                        "procesará lo que falte o lo que haya quedado marcado como 'Error de navegador'."
                    )
                else:
                    st.info("No hay ninguna corrida de Eudamed registrada todavía para reanudar.")
                    reanudar_eudamed = False

            en_uso_eu, usuario_en_uso_eu, hora_inicio_eu = _obtener_estado_eudamed()
            if en_uso_eu:
                minutos_en_uso = int((datetime.datetime.now() - hora_inicio_eu).total_seconds() / 60) if hora_inicio_eu else 0
                st.warning(
                    f"🔴 Eudamed está siendo usado ahora mismo por **{usuario_en_uso_eu or 'otro usuario'}** "
                    f"(empezó hace ~{minutos_en_uso} min). Para no saturar el servidor, espera a que termine "
                    "antes de iniciar otra extracción."
                )

            if st.button(
                "🔄 Reanudar Extracción Eudamed" if reanudar_eudamed else "🌍 Iniciar Extracción Eudamed",
                disabled=(not hay_archivo_eu) or en_uso_eu,
                use_container_width=True,
                key="btn_iniciar_eudamed"
            ):
                st.session_state["eudamed_iniciar"] = True
                st.rerun()

            contenedor_eudamed = st.container()

            if st.session_state.get("eudamed_iniciar") and hay_archivo_eu:
                st.session_state["eudamed_iniciar"] = False

                with contenedor_eudamed:
                    # Re-chequeo del semáforo justo antes de empezar (por si dos
                    # personas le dieron clic casi al mismo tiempo, antes de que
                    # el botón se deshabilitara para la otra persona).
                    en_uso_eu_check, usuario_en_uso_eu_check, _ = _obtener_estado_eudamed()
                    if en_uso_eu_check:
                        st.error(
                            f"🔴 {usuario_en_uso_eu_check or 'Otro usuario'} acaba de iniciar una extracción "
                            "de Eudamed justo ahora. Espera a que termine antes de intentar de nuevo."
                        )
                        st.stop()

                    try:
                        bytes_data_eu = st.session_state["eudamed_archivo_bytes"]
                        df_eu = pd.read_excel(io.BytesIO(bytes_data_eu), header=None, dtype=str)
                        df_eu[0] = df_eu[0].astype(str).str.strip()
                        referencias_eu = [r for r in df_eu[0].tolist() if r and r != "nan"]
                        total_refs_eu  = len(referencias_eu)
                    except Exception as e:
                        st.error(f"Error al abrir el archivo de Excel: {e}")
                        st.stop()

                    _marcar_estado_eudamed(True, usuario=st.session_state["usuario_activo_real"])

                    # cantidad_previamente_completadas_eu / total_refs_original_eu:
                    # igual que en AccessGudid, sirven solo para que el contador en
                    # pantalla muestre el avance REAL acumulado (incluyendo lo ya
                    # guardado en una corrida anterior) en vez de reiniciar
                    # visualmente en 0 cada vez que se reanuda.
                    if reanudar_eudamed and nombre_hoja_a_reanudar_eu:
                        nombre_hoja_eudamed = nombre_hoja_a_reanudar_eu
                        try:
                            hoja_existente_eu = _obtener_o_crear_hoja(
                                nombre_hoja_eudamed,
                                ["Fecha", "Usuario", "Referencia_Original", "Codigo_UDI_DI",
                                 "Agencia_Emisora", "Nombre_Dispositivo", "Fabricante",
                                 "Referencia_Eudamed", "Nota_Revision", "Debug_Texto_Detalle"]
                            )
                            # OJO: sin 'numericise_ignore', gspread convierte
                            # referencias que parecen números a float/int -- eso
                            # rompía la comparación contra el Excel (visto antes
                            # con AccessGudid, mismo riesgo acá).
                            filas_existentes_eu = hoja_existente_eu.get_all_records(numericise_ignore=['all'])
                        except Exception as e:
                            _marcar_estado_eudamed(False)
                            st.error(f"No se pudo leer la pestaña a reanudar: {e}")
                            st.stop()

                        refs_para_reintentar_eu = {
                            str(f.get("Referencia_Original", "")).strip() for f in filas_existentes_eu
                            if str(f.get("Codigo_UDI_DI", "")).startswith("Error de navegador")
                        }
                        refs_ya_completas_eu = {
                            str(f.get("Referencia_Original", "")).strip() for f in filas_existentes_eu
                        } - refs_para_reintentar_eu

                        referencias_eu = [
                            r for r in referencias_eu if str(r).strip() not in refs_ya_completas_eu
                        ]
                        total_refs_eu = len(referencias_eu)

                        cantidad_previamente_completadas_eu = len(refs_ya_completas_eu)
                        total_refs_original_eu = cantidad_previamente_completadas_eu + total_refs_eu

                        st.success(
                            f"📋 Reanudando '{nombre_hoja_eudamed}': {cantidad_previamente_completadas_eu} "
                            f"referencia(s) ya lista(s) de {total_refs_original_eu} totales · "
                            f"{total_refs_eu} pendiente(s) por procesar."
                        )
                        if total_refs_eu == 0:
                            st.info("🎉 No queda nada pendiente — esta corrida ya estaba completa.")
                            _marcar_estado_eudamed(False)
                            st.stop()
                    else:
                        cantidad_previamente_completadas_eu = 0
                        total_refs_original_eu = total_refs_eu
                        st.success(f"📋 Referencias encontradas: {total_refs_eu}")
                        _ejecutar_limpieza_pestanas_resultado()
                        nombre_hoja_eudamed = _generar_nombre_pestana_resultado("Eudamed", total_refs_eu)
                        _registrar_pestana_resultado(
                            nombre_hoja_eudamed, st.session_state["usuario_activo_real"], "Eudamed", total_refs_eu
                        )
                    st.caption(
                        f"💾 Esta corrida se está guardando en la pestaña '{nombre_hoja_eudamed}' de tu Google "
                        "Sheet (se elimina sola a las 72h — descarga el Excel si quieres conservarla más tiempo)."
                    )

                    texto_estado_eu  = st.empty()
                    barra_eu         = st.empty()
                    tabla_viva_eu    = st.empty()
                    lista_resultados_eu = []
                    inicio_tiempo_eu = time.time()

                    # Guardado progresivo también para Eudamed: cada 25
                    # referencias se hace un checkpoint síncrono en Sheets, así
                    # si el proceso se corta a mitad de camino (recuerda que
                    # aquí cada referencia tarda 10-20s, así que una corrida de
                    # varias horas es más probable), no se pierde todo el avance.
                    INTERVALO_GUARDADO_EUDAMED = 25
                    indice_guardado_eudamed = 0

                    def actualizar_barra_eu(pct):
                        barra_eu.markdown(
                            f'<div class="prog-wrap"><div class="prog-bar" style="width:{pct}%;"></div></div>',
                            unsafe_allow_html=True
                        )

                    driver_eu = None
                    try:
                        with st.spinner("Abriendo navegador automatizado..."):
                            driver_eu = _crear_driver_eudamed()
                    except Exception as e:
                        _marcar_estado_eudamed(False)
                        st.error("No se pudo iniciar el navegador automatizado para Eudamed.")
                        st.code(str(e))
                        st.info(
                            "Revisa que 'packages.txt' tenga 'chromium' y 'chromium-driver', "
                            "y que 'selenium' esté en requirements.txt."
                        )
                        st.stop()

                    try:
                        for idx, ref in enumerate(referencias_eu):
                            transcurrido = time.time() - inicio_tiempo_eu
                            if idx > 0:
                                promedio = transcurrido / idx
                                restante = promedio * (total_refs_eu - idx)
                                texto_tiempo = f" | ⏱ ~{int(restante)}s restantes"
                            else:
                                texto_tiempo = ""

                            # Igual que en AccessGudid: el contador muestra el
                            # avance REAL acumulado (lo de corridas anteriores +
                            # esta sesión), no solo lo de la lista ya filtrada --
                            # así nunca parece que "volvió a empezar desde 0"
                            # cuando se está reanudando.
                            texto_estado_eu.info(
                                f"⏳ {cantidad_previamente_completadas_eu + idx + 1}/{total_refs_original_eu} "
                                f"totales (esta sesión: {idx+1}/{total_refs_eu}) | 🔍 {ref}{texto_tiempo}"
                            )
                            actualizar_barra_eu(int(idx / total_refs_eu * 100))

                            try:
                                filas_ref = _procesar_referencia_eudamed(
                                    driver_eu, ref, primera_vez=(idx == 0),
                                    limite_resultados=limite_eudamed
                                )
                            except Exception as e:
                                filas_ref = [{
                                    "Referencia_Original": ref,
                                    "Codigo_UDI_DI":       "Error de navegador",
                                    "Agencia_Emisora":     "Error",
                                    "Nombre_Dispositivo":  "Error",
                                    "Fabricante":          f"Error: {_mensaje_error_limpio(e)}",
                                }]

                            lista_resultados_eu.extend(filas_ref)
                            actualizar_barra_eu(int((idx + 1) / total_refs_eu * 100))
                            tabla_viva_eu.dataframe(pd.DataFrame(lista_resultados_eu), use_container_width=True, height=260)

                            # Checkpoint síncrono periódico (ver nota arriba).
                            if (idx + 1) % INTERVALO_GUARDADO_EUDAMED == 0:
                                filas_nuevas_eu = lista_resultados_eu[indice_guardado_eudamed:]
                                if filas_nuevas_eu:
                                    guardar_resultados_eudamed(
                                        st.session_state["usuario_activo_real"], filas_nuevas_eu,
                                        nombre_hoja=nombre_hoja_eudamed
                                    )
                                    indice_guardado_eudamed = len(lista_resultados_eu)

                    finally:
                        if driver_eu is not None:
                            try:
                                driver_eu.quit()
                            except Exception:
                                pass
                        _marcar_estado_eudamed(False)

                    texto_estado_eu.empty()
                    barra_eu.empty()
                    st.success(f"✨ ¡Completado! ({int(time.time()-inicio_tiempo_eu)}s)")
                    _disparar_notificacion_navegador(
                        "NexusCore — Eudamed completado",
                        f"Terminó la extracción de {total_refs_eu} referencia(s)."
                    )

                    st.session_state["eudamed_archivo_bytes"]  = None
                    st.session_state["eudamed_archivo_nombre"] = ""

                    registrar_log(
                        st.session_state["usuario_activo_real"],
                        f"Extracción masiva Eudamed ({total_refs_eu} refs)",
                        len(lista_resultados_eu)
                    )
                    # Guarda lo que quedó pendiente desde el último checkpoint
                    filas_pendientes_eu = lista_resultados_eu[indice_guardado_eudamed:]
                    if filas_pendientes_eu:
                        guardar_resultados_eudamed(
                            st.session_state["usuario_activo_real"], filas_pendientes_eu,
                            nombre_hoja=nombre_hoja_eudamed
                        )

                    df_final_eu = pd.DataFrame(lista_resultados_eu)
                    output_eu   = io.BytesIO()
                    with pd.ExcelWriter(output_eu, engine='openpyxl') as writer:
                        df_final_eu.to_excel(writer, index=False)
                    st.download_button(
                        label="📥 Descargar Excel (Eudamed)",
                        data=output_eu.getvalue(),
                        file_name="resultados_eudamed.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        use_container_width=True, key="dl_eudamed"
                    )
            elif not hay_archivo_eu:
                st.info("👈 Sube un archivo para activar la monitorización.")

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown(
            '<div class="col-extraccion-titulo">📄 Buscar códigos en tus propios documentos</div>',
            unsafe_allow_html=True
        )
        st.caption(
            "Para cuando ya tienes un dossier, certificado o ficha técnica (escaneado, con OCR, "
            "o 100% digital) que probablemente ya trae el código UDI-DI y la agencia emisora. Sube "
            "el/los documento(s) PDF junto con tu Excel de referencias (mismo formato de siempre — "
            "una referencia por fila) y se arma un consolidado con lo que sí se encuentre. Lo que no "
            "aparezca en los documentos, lo completas manualmente o con Extracción Masiva."
        )

        col_docs_refs, col_docs_pdfs = st.columns(2)
        with col_docs_refs:
            archivo_refs_docs = st.file_uploader(
                "Excel con las referencias a buscar (.xlsx)", type=["xlsx"], key="uploader_refs_busqueda_docs"
            )
            archivo_avance_docs = st.file_uploader(
                "Avance anterior (opcional) — el Excel que ya te dio esta misma herramienta antes",
                type=["xlsx"], key="uploader_avance_busqueda_docs",
                help="Si ya corriste esto antes y se cortó a mitad de camino (o quieres agregar más "
                     "documentos), sube aquí el Excel que descargaste la vez anterior. Las referencias "
                     "que ya tienen un código real NO se vuelven a buscar -- solo se procesan las que "
                     "sigan pendientes, y al final se combinan ambos resultados."
            )
        with col_docs_pdfs:
            archivos_pdf_docs = st.file_uploader(
                "Documento(s) PDF donde buscar", type=["pdf"], accept_multiple_files=True,
                key="uploader_pdfs_busqueda_docs"
            )

        if st.button(
            "📋 Cargar y verificar documentos",
            disabled=(not archivos_pdf_docs),
            use_container_width=True, key="btn_verificar_docs"
        ):
            st.caption(
                "Esto solo lee el texto de cada PDF para confirmar qué tan bien se puede extraer -- "
                "todavía no busca las referencias ni llama a Gemini, así que es rápido y no gasta cuota."
            )
            for archivo_pdf_v in archivos_pdf_docs:
                bytes_v = archivo_pdf_v.read()
                texto_v = _extraer_texto_pdf(bytes_v)
                archivo_pdf_v.seek(0)  # para que el botón de abajo lo pueda volver a leer
                if len(texto_v) >= 200 and _texto_pdf_es_confiable(texto_v):
                    st.success(
                        f"✔ **{archivo_pdf_v.name}** — {len(texto_v):,} caracteres de texto extraídos. "
                        f"Vista previa: _{texto_v[:180]}..._"
                    )
                elif len(texto_v) >= 200:
                    st.warning(
                        f"⚠ **{archivo_pdf_v.name}** — se extrajeron {len(texto_v):,} caracteres, pero una "
                        "buena parte parece corrupta/ilegible (probablemente una fuente incrustada sin mapa "
                        "de caracteres válido). Se tratará como escaneado: Gemini lo leerá directamente como "
                        f"imagen. Vista previa de lo extraído: _{texto_v[:180]}..._"
                    )
                else:
                    st.warning(
                        f"⚠ **{archivo_pdf_v.name}** — muy poco texto extraíble ({len(texto_v)} caracteres). "
                        "Se tratará como escaneado: Gemini lo leerá directamente como imagen (más lento y "
                        "sujeto al límite de cuota gratuita, ~20 peticiones/min)."
                    )

        if st.button(
            "🔍 Buscar códigos en documentos",
            disabled=(archivo_refs_docs is None or not archivos_pdf_docs),
            use_container_width=True, key="btn_buscar_codigos_docs"
        ):
            try:
                df_refs_docs = pd.read_excel(io.BytesIO(archivo_refs_docs.read()), header=None, dtype=str)
                df_refs_docs[0] = df_refs_docs[0].astype(str).str.strip()
                referencias_docs = [r for r in df_refs_docs[0].tolist() if r and r != "nan"]
            except Exception as e:
                st.error(f"Error al abrir el archivo de Excel: {e}")
                st.stop()

            if not referencias_docs:
                st.warning("El Excel de referencias parece estar vacío.")
                st.stop()

            # encontrados_por_ref: referencia -> mejor coincidencia encontrada hasta
            # ahora (se recorre un documento a la vez; si una referencia ya se
            # encontró en un documento anterior, no se sobreescribe con un
            # 'no encontrado' de un documento posterior — solo se actualiza si el
            # documento nuevo SÍ trae dato y el anterior no lo tenía).
            encontrados_por_ref = {}

            # Si se subió un Excel de "avance anterior", se precargan sus
            # resultados y se recorta la lista de referencias a buscar: solo
            # se procesan las que TODAVÍA no tienen un código real (ni
            # siquiera se gasta tiempo/cuota re-intentando las que ya
            # quedaron resueltas en una corrida previa).
            referencias_a_procesar = referencias_docs
            if archivo_avance_docs is not None:
                try:
                    df_avance = pd.read_excel(io.BytesIO(archivo_avance_docs.read()), dtype=str).fillna("")
                    columnas_esperadas = {"Referencia_Original", "Codigo_UDI_DI", "Agencia_Emisora", "Contexto", "Documento_Fuente"}
                    if not columnas_esperadas.issubset(set(df_avance.columns)):
                        st.warning(
                            "⚠ El archivo de avance no tiene las columnas esperadas de esta herramienta "
                            "-- se ignora y se busca desde cero."
                        )
                    else:
                        refs_ya_resueltas = 0
                        for _, fila_avance in df_avance.iterrows():
                            ref = str(fila_avance.get("Referencia_Original", "")).strip()
                            codigo_prev = str(fila_avance.get("Codigo_UDI_DI", "")).strip()
                            if not ref:
                                continue
                            tiene_codigo_real = codigo_prev and codigo_prev not in (
                                "No encontrado en documentos",
                            ) and not codigo_prev.startswith("⚠")
                            if tiene_codigo_real:
                                encontrados_por_ref[ref] = {
                                    "Referencia_Original": ref,
                                    "Codigo_UDI_DI":        codigo_prev,
                                    "Agencia_Emisora":      str(fila_avance.get("Agencia_Emisora", "")).strip(),
                                    "Contexto":             str(fila_avance.get("Contexto", "")).strip(),
                                    "Documento_Fuente":     str(fila_avance.get("Documento_Fuente", "")).strip(),
                                }
                                refs_ya_resueltas += 1
                        referencias_a_procesar = [r for r in referencias_docs if r not in encontrados_por_ref]
                        st.success(
                            f"📋 Avance cargado: {refs_ya_resueltas} referencia(s) ya tenían código y se "
                            f"omiten. Quedan {len(referencias_a_procesar)} pendiente(s) por buscar en "
                            "los documentos de esta corrida."
                        )
                        if not referencias_a_procesar:
                            st.info("🎉 No queda ninguna referencia pendiente — el avance anterior ya estaba completo.")
                            st.stop()
                except Exception as e:
                    st.warning(f"⚠ No se pudo leer el archivo de avance ({e}) -- se busca desde cero.")

            texto_estado_docs = st.empty()
            barra_docs = st.empty()

            for idx_doc, archivo_pdf in enumerate(archivos_pdf_docs):
                texto_estado_docs.info(f"⏳ Leyendo documento {idx_doc+1}/{len(archivos_pdf_docs)}: {archivo_pdf.name}")
                barra_docs.markdown(
                    f'<div class="prog-wrap"><div class="prog-bar" style="width:{int(idx_doc/len(archivos_pdf_docs)*100)}%;"></div></div>',
                    unsafe_allow_html=True
                )
                try:
                    bytes_pdf_doc = archivo_pdf.read()
                    texto_pdf_doc = _extraer_texto_pdf(bytes_pdf_doc)
                    # Si salió muy poco texto, es probable que sea un escaneo sin
                    # capa de texto (o con un OCR pobre) — se manda el PDF directo
                    # a Gemini para que lo lea como imagen, igual que con remisiones.
                    pdf_bytes_para_gemini = bytes_pdf_doc if (
                        len(texto_pdf_doc) < 200 or not _texto_pdf_es_confiable(texto_pdf_doc)
                    ) else None

                    resultados_doc, advertencias_doc = _buscar_codigos_udi_en_documento(
                        texto_pdf_doc, referencias_a_procesar, pdf_bytes=pdf_bytes_para_gemini,
                        avisar_progreso=lambda msg, _n=archivo_pdf.name, _i=idx_doc, _t=len(archivos_pdf_docs): (
                            texto_estado_docs.info(f"⏳ Documento {_i+1}/{_t}: {_n} — {msg}")
                        )
                    )
                    for adv in advertencias_doc:
                        st.warning(f"⚠ '{archivo_pdf.name}': {adv}")

                    for r in resultados_doc:
                        ref = str(r.get("referencia", "")).strip()
                        if not ref:
                            continue
                        codigo = str(r.get("codigo_udi_di", "")).strip()
                        encontrado = bool(r.get("encontrado"))
                        ya_tenia = encontrados_por_ref.get(ref)
                        # Prioridad al guardar: un resultado con código real >
                        # uno 'encontrado pero sin código' > nada todavía. Así
                        # un documento posterior con mejor dato no se pisa por
                        # uno anterior más pobre, pero tampoco al revés.
                        tiene_codigo_nuevo = encontrado and codigo
                        ya_tenia_codigo = ya_tenia and ya_tenia.get("Codigo_UDI_DI")
                        if tiene_codigo_nuevo and not ya_tenia_codigo:
                            encontrados_por_ref[ref] = {
                                "Referencia_Original": ref,
                                "Codigo_UDI_DI":        codigo,
                                "Agencia_Emisora":      str(r.get("agencia_emisora", "")).strip(),
                                "Contexto":             str(r.get("contexto", "")).strip(),
                                "Documento_Fuente":     archivo_pdf.name,
                            }
                        elif encontrado and not codigo and not ya_tenia:
                            # Se encontró la referencia en el documento, pero no
                            # se pudo identificar un código UDI-DI cerca -- se
                            # deja constancia con el contexto crudo para que el
                            # usuario lo revise a mano, en vez de decir "no
                            # encontrado" (que sería engañoso: sí está, solo
                            # que sin código legible).
                            encontrados_por_ref[ref] = {
                                "Referencia_Original": ref,
                                "Codigo_UDI_DI":        "",
                                "Agencia_Emisora":      "",
                                "Contexto":             str(r.get("contexto", "")).strip(),
                                "Documento_Fuente":     archivo_pdf.name,
                            }
                except Exception as e:
                    st.warning(f"⚠ No se pudo procesar '{archivo_pdf.name}': {e}")

                # Pausa corta entre documentos para no chocar con el límite de
                # peticiones por minuto de Gemini (mismo criterio que en las
                # otras funciones de IA de esta app).
                if idx_doc < len(archivos_pdf_docs) - 1:
                    time.sleep(2)

            texto_estado_docs.empty()
            barra_docs.empty()

            filas_consolidado_docs = []
            for ref in referencias_docs:
                if ref in encontrados_por_ref:
                    fila = dict(encontrados_por_ref[ref])
                    if not fila["Codigo_UDI_DI"]:
                        fila["Codigo_UDI_DI"] = "⚠ Encontrado en documento, sin código legible — revisar contexto"
                    filas_consolidado_docs.append(fila)
                else:
                    filas_consolidado_docs.append({
                        "Referencia_Original": ref,
                        "Codigo_UDI_DI":        "No encontrado en documentos",
                        "Agencia_Emisora":      "",
                        "Contexto":             "",
                        "Documento_Fuente":     "",
                    })

            total_con_codigo_docs = sum(
                1 for f in filas_consolidado_docs
                if f["Codigo_UDI_DI"] not in ("No encontrado en documentos",)
                and not f["Codigo_UDI_DI"].startswith("⚠")
            )
            total_solo_contexto_docs = sum(
                1 for f in filas_consolidado_docs if f["Codigo_UDI_DI"].startswith("⚠")
            )
            st.success(
                f"✨ Listo — {total_con_codigo_docs} de {len(referencias_docs)} referencia(s) con código "
                f"encontrado" + (f" (+ {total_solo_contexto_docs} encontrada(s) sin código legible, revisar "
                f"contexto)" if total_solo_contexto_docs else "") +
                f" en los {len(archivos_pdf_docs)} documento(s) subido(s)."
            )
            _disparar_notificacion_navegador(
                "NexusCore — Búsqueda en documentos completada",
                f"{total_con_codigo_docs} de {len(referencias_docs)} referencia(s) con código encontrado."
            )
            df_consolidado_docs = pd.DataFrame(filas_consolidado_docs)
            st.dataframe(df_consolidado_docs, use_container_width=True, height=300)

            output_docs = io.BytesIO()
            with pd.ExcelWriter(output_docs, engine='openpyxl') as writer:
                df_consolidado_docs.to_excel(writer, index=False)
            st.download_button(
                label="📥 Descargar Excel (Códigos encontrados en documentos)",
                data=output_docs.getvalue(),
                file_name="codigos_udi_desde_documentos.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True, key="dl_codigos_docs"
            )
            registrar_log(
                st.session_state["usuario_activo_real"],
                f"Búsqueda de códigos UDI en {len(archivos_pdf_docs)} documento(s) ({len(referencias_docs)} refs)",
                total_encontrados_docs
            )

    # ==========================================================
    # VISTA 2-C: DOCUMENTACIÓN POST-VENTA
    # ==========================================================
    elif st.session_state["seccion_activa"] == "DocumentacionPostVenta":
        st.markdown("<h3 style='color:#0b1d3a;'>📄 Documentación Post-Venta</h3>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;'>Sube un archivo .zip con la estructura "
            "<b>Fabricante / Equipo / Referencia / archivos</b>. Las carpetas que no "
            "existan en tu Google Drive se crean automáticamente; las que ya existan "
            "se reutilizan (así puedes ir alimentando esto con nuevos fabricantes, "
            "equipos o referencias sin duplicar nada).</p>",
            unsafe_allow_html=True
        )

        carpeta_raiz_id = _obtener_id_carpeta_raiz_postventa()
        if not carpeta_raiz_id:
            st.error(
                "No hay una carpeta de Google Drive configurada todavía. Agrega en "
                "Settings → Secrets de Streamlit Cloud:\n\n"
                "[drive]\nfolder_id = \"el-id-de-tu-carpeta-de-drive\""
            )
            st.info(
                "Recuerda compartir esa carpeta (permiso Editor) con el correo de la "
                "cuenta de servicio que aparece en tus Secrets, dentro de [gcp] → client_email."
            )
        else:
            archivo_zip = st.file_uploader(
                "Sube el archivo .zip con la documentación", type=["zip"], key="uploader_postventa"
            )

            if archivo_zip and st.button(
                "📤 Procesar y subir a Drive", use_container_width=True, key="btn_procesar_postventa"
            ):
                try:
                    bytes_zip = archivo_zip.read()
                except Exception as e:
                    st.error(f"No se pudo leer el archivo .zip: {e}")
                    st.stop()

                with st.spinner("Conectando con Google Drive..."):
                    try:
                        token = _obtener_token_drive()
                    except Exception as e:
                        st.error(f"No se pudo obtener acceso a Google Drive: {e}")
                        st.stop()

                with st.spinner("Procesando carpetas y subiendo archivos... esto puede tardar varios minutos si hay muchos documentos."):
                    try:
                        filas_resultado = _procesar_zip_postventa(bytes_zip, token, carpeta_raiz_id)
                    except zipfile.BadZipFile:
                        st.error("El archivo subido no es un .zip válido.")
                        st.stop()
                    except Exception as e:
                        st.error(f"Ocurrió un error procesando el .zip: {e}")
                        st.stop()

                df_resultado = pd.DataFrame(filas_resultado)
                total_subidos = (df_resultado["Estado"] == "✅ Subido").sum() if not df_resultado.empty else 0
                total_conflictos = df_resultado["Estado"].str.contains("CONFLICTO", na=False).sum() if not df_resultado.empty else 0
                total_errores = df_resultado["Estado"].str.contains("❌", na=False).sum() if not df_resultado.empty else 0
                total_ignorados = df_resultado["Estado"].str.contains("Ignorado", na=False).sum() if not df_resultado.empty else 0

                st.success(
                    f"✨ Proceso terminado: {total_subidos} archivo(s) subido(s), "
                    f"{total_conflictos} en conflicto, {total_errores} con error, "
                    f"{total_ignorados} ignorado(s)."
                )

                if total_conflictos > 0:
                    st.warning(
                        f"⚠ Hay {total_conflictos} archivo(s) que ya existían en su referencia "
                        "y NO se subieron (para no sobrescribir nada sin tu autorización). "
                        "Revísalos en la tabla de abajo (estado 'CONFLICTO') y avísame cómo "
                        "quieres que proceda con ellos."
                    )

                st.dataframe(df_resultado, use_container_width=True, height=350)

                output_resumen = io.BytesIO()
                with pd.ExcelWriter(output_resumen, engine='openpyxl') as writer:
                    df_resultado.to_excel(writer, index=False)
                st.download_button(
                    label="📥 Descargar resumen en Excel",
                    data=output_resumen.getvalue(),
                    file_name="resumen_documentacion_postventa.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True
                )

                registrar_log(
                    st.session_state["usuario_activo_real"],
                    f"Carga de documentación post-venta ({total_subidos} archivos subidos, {total_conflictos} conflictos)",
                    len(filas_resultado)
                )
            elif not archivo_zip:
                st.info("👈 Sube tu archivo .zip para comenzar.")

            st.markdown("<hr style='margin:32px 0;'>", unsafe_allow_html=True)
            st.markdown(
                "<h4 style='color:#0b1d3a;'>📋 Procesar Remisiones → Generar Carpetas Post-Venta</h4>",
                unsafe_allow_html=True
            )
            st.markdown(
                "<p style='color:#475569;'>Sube un .zip con tu carpeta de remisiones (PDF). Por cada "
                "una, la IA extrae el pedido, la remisión y el cliente, e identifica los equipos de la "
                "tabla. Antes de copiar nada, vas a poder revisar y desmarcar los documentos que NO "
                "quieras incluir. Los archivos originales no se mueven ni se modifican, solo se copian "
                f"dentro de una carpeta nueva por cliente, en <b>{NOMBRE_CARPETA_FINAL_POSTVENTA}</b>.</p>",
                unsafe_allow_html=True
            )

            if "analisis_remisiones" not in st.session_state:
                st.session_state["analisis_remisiones"] = None

            archivo_zip_remisiones = st.file_uploader(
                "Sube el .zip con las remisiones (PDF)", type=["zip"], key="uploader_remisiones"
            )

            if archivo_zip_remisiones and st.button(
                "🔍 Analizar Remisiones", use_container_width=True, key="btn_analizar_remisiones"
            ):
                try:
                    bytes_zip_rem = archivo_zip_remisiones.read()
                except Exception as e:
                    st.error(f"No se pudo leer el .zip: {e}")
                    st.stop()

                with st.spinner("Conectando con Google Drive..."):
                    try:
                        token_rem = _obtener_token_drive()
                    except Exception as e:
                        st.error(f"No se pudo obtener acceso a Google Drive: {e}")
                        st.stop()

                texto_estado_rem = st.empty()

                def _avisar_progreso_remision(idx, total, nombre_archivo):
                    texto_estado_rem.info(f"⏳ Analizando {idx+1}/{total}: {nombre_archivo}...")

                with st.spinner("Analizando remisiones con IA (puede tardar varios minutos)..."):
                    try:
                        resultado_analisis = _analizar_zip_remisiones(
                            bytes_zip_rem, token_rem, carpeta_raiz_id,
                            callback_progreso=_avisar_progreso_remision
                        )
                    except zipfile.BadZipFile:
                        st.error("El archivo subido no es un .zip válido.")
                        st.stop()
                    except Exception as e:
                        st.error(f"Ocurrió un error analizando las remisiones: {e}")
                        st.stop()

                texto_estado_rem.empty()
                st.session_state["analisis_remisiones"] = resultado_analisis
                st.rerun()

            elif not archivo_zip_remisiones:
                st.info("👈 Sube tu .zip con las remisiones para comenzar.")

            # ── Revisión de la selección (después de analizar, antes de copiar) ──
            datos_analisis = st.session_state.get("analisis_remisiones")
            if datos_analisis is not None:
                grupos_rem = datos_analisis["grupos"]
                informativas_rem = datos_analisis["informativas"]

                if informativas_rem:
                    st.warning(
                        f"⚠ {len(informativas_rem)} caso(s) sin coincidencia o sin texto legible "
                        "(no requieren selección, no se les puede copiar nada):"
                    )
                    st.dataframe(pd.DataFrame(informativas_rem), use_container_width=True)

                if grupos_rem:
                    st.markdown("##### ✅ Revisa qué documentos copiar por cada equipo encontrado")
                    st.caption(
                        "Por defecto están todos marcados. Desmarca los que NO quieras incluir en "
                        "la carpeta final de ese cliente."
                    )
                    for grupo_rem in grupos_rem:
                        with st.expander(
                            f"📦 {grupo_rem['remision']} — {grupo_rem['cliente']} — "
                            f"{grupo_rem['equipo']} ({grupo_rem['referencia']}) "
                            f"· {len(grupo_rem['archivos_disponibles'])} documento(s)",
                            expanded=True
                        ):
                            for archivo_rem in grupo_rem["archivos_disponibles"]:
                                key_chk = f"chk_rem_{grupo_rem['id_grupo']}_{archivo_rem['id']}"
                                if key_chk not in st.session_state:
                                    st.session_state[key_chk] = True
                                st.checkbox(archivo_rem["nombre"], key=key_chk)

                    if st.button(
                        "✅ Confirmar selección y copiar a Drive",
                        use_container_width=True, key="btn_confirmar_copia_remisiones"
                    ):
                        with st.spinner("Conectando con Google Drive..."):
                            try:
                                token_copia_rem = _obtener_token_drive()
                            except Exception as e:
                                st.error(f"No se pudo obtener acceso a Google Drive: {e}")
                                st.stop()

                        with st.spinner("Copiando los documentos seleccionados..."):
                            filas_copiados = _ejecutar_copia_seleccionada(
                                token_copia_rem, carpeta_raiz_id, grupos_rem,
                                obtener_seleccion_archivo=lambda gid, fid: st.session_state.get(
                                    f"chk_rem_{gid}_{fid}", True
                                )
                            )

                        filas_finales_rem = filas_copiados + informativas_rem
                        df_rem = pd.DataFrame(filas_finales_rem)
                        total_ok = df_rem["Estado"].str.contains("✅", na=False).sum() if not df_rem.empty else 0
                        total_omitidos = df_rem["Estado"].str.contains("⏭", na=False).sum() if not df_rem.empty else 0
                        total_pendientes = df_rem["Estado"].str.contains("PENDIENTE", na=False).sum() if not df_rem.empty else 0
                        total_err = df_rem["Estado"].str.contains("❌", na=False).sum() if not df_rem.empty else 0

                        st.success(
                            f"✨ Proceso terminado: {total_ok} equipo(s) copiado(s), "
                            f"{total_omitidos} omitido(s) por selección, "
                            f"{total_pendientes} pendiente(s), {total_err} error(es)."
                        )
                        st.dataframe(df_rem, use_container_width=True, height=350)

                        output_rem = io.BytesIO()
                        with pd.ExcelWriter(output_rem, engine='openpyxl') as writer:
                            df_rem.to_excel(writer, index=False)
                        st.download_button(
                            label="📥 Descargar resumen en Excel",
                            data=output_rem.getvalue(),
                            file_name="resumen_remisiones_postventa.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            use_container_width=True
                        )

                        registrar_log(
                            st.session_state["usuario_activo_real"],
                            f"Procesamiento de remisiones post-venta ({total_ok} copiados, {total_pendientes} pendientes)",
                            len(filas_finales_rem)
                        )
                        st.session_state["analisis_remisiones"] = None
                elif not informativas_rem:
                    st.info("No se encontraron remisiones para procesar en ese .zip.")

    # ==========================================================
    # VISTA 2-D: CODIFICACIÓN — COMPARAR REFERENCIAS ENTRE ARCHIVOS
    # ==========================================================
    elif st.session_state["seccion_activa"] == "Codificacion":
        st.markdown("<h3 style='color:#0b1d3a;'>🔢 Codificación — Comparar Referencias entre Archivos</h3>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;'>Sube dos archivos de Excel (sin encabezado, igual que en "
            "Extracción Masiva). Por cada referencia ÚNICA del <b>Archivo 2</b>, se busca en el "
            "<b>Archivo 1</b>: si la encuentra (una o varias veces), te dice en qué registro "
            "sanitario está cada una; si no la encuentra, te lo indica igual. El <b>Archivo 1</b> "
            "admite opcionalmente una segunda columna con el número de registro sanitario de cada "
            "referencia — de ahí se toma el dato.</p>",
            unsafe_allow_html=True
        )

        col_arch1, col_arch2 = st.columns(2)
        with col_arch1:
            st.markdown("**📄 Archivo 1** (donde están los registros sanitarios)")
            archivo_cod_1 = st.file_uploader(
                "Sube el Archivo 1 — 1 columna (referencia) o 2 columnas (referencia + registro sanitario)",
                type=["xlsx"], key="uploader_cod_1"
            )
        with col_arch2:
            st.markdown("**📄 Archivo 2** (las referencias que quieres buscar)")
            archivo_cod_2 = st.file_uploader(
                "Sube el Archivo 2 — solo se usa su primera columna, tenga o no una segunda",
                type=["xlsx"], key="uploader_cod_2"
            )

        ignorar_mayusculas_cod = st.checkbox(
            "Ignorar mayúsculas/minúsculas y espacios extra al comparar (recomendado)",
            value=True, key="chk_cod_ignorar_mayus"
        )
        comparacion_tolerante_cod = st.checkbox(
            "Comparación tolerante: ignorar también puntos, comas, guiones, espacios internos y "
            "cualquier otro símbolo (ej. '110.810,' y '110-810' cuentan como la misma referencia)",
            value=False, key="chk_cod_tolerante",
            help="Útil cuando la misma referencia puede estar escrita con pequeñas variaciones de "
                 "formato entre un archivo y otro. Al activarla, la comparación principal usa solo "
                 "letras y números (sin distinguir mayúsculas) para decidir si una referencia ya "
                 "está o no — no solo para sugerirlo aparte."
        )

        if archivo_cod_1 and archivo_cod_2 and st.button(
            "🔍 Comparar Referencias", use_container_width=True, key="btn_comparar_codificacion"
        ):
            with st.spinner("Leyendo y comparando archivos (si son muy grandes puede tardar un poco)..."):
                try:
                    df_cod_1 = pd.read_excel(archivo_cod_1, header=None, dtype=str)
                    df_cod_2 = pd.read_excel(archivo_cod_2, header=None, dtype=str)
                except Exception as e:
                    st.error(f"No se pudo leer alguno de los archivos: {e}")
                    st.stop()

                # El Archivo 1 puede traer una 2ª columna con el número de
                # registro sanitario de cada referencia. Se detecta su
                # presencia real (no solo que la columna exista: a veces
                # viene de columna pero completamente vacía).
                tiene_columna_registro = (
                    df_cod_1.shape[1] >= 2
                    and df_cod_1[1].astype(str).str.strip().replace("nan", "").ne("").any()
                )

                # refs_1 conserva CADA FILA del Archivo 1 tal cual viene
                # (referencia, registro_o_None) -- es la "base de datos"
                # donde se va a buscar cada referencia del Archivo 2. No se
                # agrupa ni deduplica: si una referencia aparece 3 veces en
                # el Archivo 1 (con el mismo registro o con registros
                # distintos), las 3 quedan disponibles para encontrarse.
                #
                # Construcción VECTORIZADA (con operaciones de pandas sobre
                # toda la columna de una vez) en vez de iterrows -- con
                # archivos grandes (decenas/cientos de miles de filas),
                # iterrows recorre fila por fila desde Python puro y se
                # vuelve uno de los pasos más lentos de toda la comparación
                # (varios segundos solo en este paso); la versión
                # vectorizada hace el mismo filtrado en una fracción del
                # tiempo, sin cambiar qué filas se conservan o descartan.
                col_ref_1 = df_cod_1[0].astype(str).str.strip()
                mascara_ref_valida = col_ref_1.ne("") & col_ref_1.str.lower().ne("nan")

                if tiene_columna_registro and df_cod_1.shape[1] >= 2:
                    col_registro_1 = df_cod_1[1].astype(str).str.strip()
                    col_registro_1 = col_registro_1.where(
                        df_cod_1[1].notna() & col_registro_1.ne("") & col_registro_1.str.lower().ne("nan"),
                        other=None
                    )
                else:
                    col_registro_1 = pd.Series([None] * len(df_cod_1))

                refs_1 = list(zip(
                    col_ref_1[mascara_ref_valida],
                    col_registro_1[mascara_ref_valida]
                ))

                # Normalización alfanumérica agresiva: quita TODO lo que no
                # sea letra o número (puntos, comas, guiones, espacios
                # internos, etc.) e ignora mayúsculas/minúsculas. Con el
                # modo tolerante activado, pasa a ser la clave PRINCIPAL de
                # comparación; en modo normal solo se usa para sugerir
                # "posibles coincidencias" aparte.
                _normalizar_alfanumerico_cod = lambda r: re.sub(r'[^A-Za-z0-9]', '', r).upper()

                if comparacion_tolerante_cod:
                    _normalizar_cod = _normalizar_alfanumerico_cod
                elif ignorar_mayusculas_cod:
                    _normalizar_cod = lambda r: r.strip().upper()
                else:
                    _normalizar_cod = lambda r: r.strip()

                # refs_2: referencias ÚNICAS del Archivo 2 (se pidió una fila
                # de resultado por cada referencia única del Archivo 2,
                # aunque esa referencia esté repetida varias veces ahí).
                # IMPORTANTE: la "unicidad" se calcula con la MISMA clave de
                # normalización activa (_normalizar_cod) -- no por el texto
                # literal. Si no se hiciera así, en modo tolerante (o con
                # "ignorar mayúsculas") dos variantes de la misma referencia
                # en el Archivo 2 (ej. '634.611' y '634611') se tratarían
                # como dos referencias "únicas" distintas, duplicando sin
                # querer la cantidad de coincidencias reportadas más abajo
                # (cada una generaría su propio grupo de filas al buscarla
                # en el Archivo 1, multiplicando el conteo real).
                refs_2_todas = [r for r in df_cod_2[0].astype(str).str.strip().tolist() if r and r.lower() != "nan"]
                refs_2 = []
                claves_2_vistas = set()
                for r in refs_2_todas:
                    clave_r = _normalizar_cod(r)
                    if clave_r not in claves_2_vistas:
                        claves_2_vistas.add(clave_r)
                        refs_2.append(r)  # se conserva la PRIMERA forma en que aparece, para mostrarla

                # Índice del Archivo 1 con la clave de comparación activa:
                # clave -> lista de registros (en el orden en que aparecen,
                # sin deduplicar -- si la misma referencia aparece 3 veces
                # con el mismo registro, las 3 quedan en la lista).
                indice_1_exacto = {}
                for ref_val, registro_val in refs_1:
                    clave = _normalizar_cod(ref_val)
                    indice_1_exacto.setdefault(clave, []).append(registro_val if registro_val else "-")

                # Índice del Archivo 1 con la normalización alfanumérica
                # agresiva -- en modo NORMAL se usa para sugerir "posibles
                # coincidencias" cuando no hay match exacto. En modo
                # TOLERANTE ya es la clave principal (indice_1_exacto usa
                # esa misma normalización), así que no aporta nada nuevo.
                indice_1_super = {}
                for ref_val, registro_val in refs_1:
                    clave_super = _normalizar_alfanumerico_cod(ref_val)
                    indice_1_super.setdefault(clave_super, []).append(
                        {"referencia": ref_val, "registro": registro_val if registro_val else "-"}
                    )

                # ── RESULTADO: una fila por cada referencia única del
                # Archivo 2, multiplicada por cada coincidencia que tenga
                # en el Archivo 1 (1 fila si aparece 1 vez, 3 filas si
                # aparece 3 veces, 1 fila marcada "no encontrada" si no
                # aparece ninguna).
                filas_resultado_cod = []
                for ref_2 in refs_2:
                    clave = _normalizar_cod(ref_2)
                    registros_encontrados = indice_1_exacto.get(clave)

                    if registros_encontrados:
                        for registro in registros_encontrados:
                            fila_resultado = {
                                "Referencia_Archivo2": ref_2,
                                "Estado": "✅ Encontrada en Archivo 1",
                            }
                            if tiene_columna_registro:
                                fila_resultado["Registro_Sanitario"] = registro
                            filas_resultado_cod.append(fila_resultado)
                        continue

                    # No hubo match exacto (según el modo activo). En modo
                    # NORMAL se busca además una posible coincidencia con
                    # formato distinto, y se reporta junto con su registro.
                    fila_resultado = {
                        "Referencia_Archivo2": ref_2,
                        "Estado": "❌ No encontrada en Archivo 1",
                    }
                    if tiene_columna_registro:
                        fila_resultado["Registro_Sanitario"] = "-"
                    if not comparacion_tolerante_cod:
                        clave_super = _normalizar_alfanumerico_cod(ref_2)
                        posibles = indice_1_super.get(clave_super, [])
                        if posibles:
                            fila_resultado["Posibles_Coincidencias_Archivo1"] = ", ".join(
                                sorted(set(p["referencia"] for p in posibles))
                            )
                            fila_resultado["Registro(s)_de_la(s)_Posible(s)"] = ", ".join(
                                p["registro"] for p in posibles
                            )
                        else:
                            fila_resultado["Posibles_Coincidencias_Archivo1"] = "-"
                            fila_resultado["Registro(s)_de_la(s)_Posible(s)"] = "-"
                    filas_resultado_cod.append(fila_resultado)

                encontradas_cod = [f for f in filas_resultado_cod if f["Estado"].startswith("✅")]
                no_encontradas_cod = [f for f in filas_resultado_cod if f["Estado"].startswith("❌")]
                referencias_2_no_encontradas = len(no_encontradas_cod)
                total_con_posible = (
                    sum(1 for f in no_encontradas_cod if f.get("Posibles_Coincidencias_Archivo1", "-") != "-")
                    if not comparacion_tolerante_cod else 0
                )

            st.success(
                f"✨ Archivo 2: {len(refs_2_todas)} filas ({len(refs_2)} referencias únicas) · "
                f"Archivo 1: {len(refs_1)} filas · "
                f"**{referencias_2_no_encontradas} referencia(s) única(s) del Archivo 2 no se encontraron en el Archivo 1**"
            )
            if tiene_columna_registro:
                st.info("🧾 Se detectó número de registro sanitario en el Archivo 1 — se incluye en cada coincidencia.")
            if comparacion_tolerante_cod:
                st.info(
                    "🧩 Comparación tolerante activada: referencias con puntos, comas, guiones o espacios "
                    "distintos entre archivos ya se consideran la misma referencia (no se vuelven a "
                    "sugerir aparte, porque ya cuentan como encontradas)."
                )
            elif no_encontradas_cod and total_con_posible:
                st.info(
                    f"🔎 De esas {referencias_2_no_encontradas}, **{total_con_posible}** tienen una posible "
                    "coincidencia en el Archivo 1 (probablemente la misma referencia con formato distinto — "
                    "un punto, espacio, guion, etc.), ya con su registro asociado en las columnas "
                    "'Posibles_Coincidencias_Archivo1' y 'Registro(s)_de_la(s)_Posible(s)'. O activa la "
                    "'Comparación tolerante' arriba para que cuenten como encontradas directamente."
                )

            df_resultado_cod = pd.DataFrame(filas_resultado_cod)
            st.markdown("###### Resultado: cada referencia única del Archivo 2, buscada en el Archivo 1")
            st.dataframe(df_resultado_cod, use_container_width=True, height=420)

            with st.spinner("Preparando resúmenes y generando el Excel (puede tardar unos segundos con archivos grandes)..."):
                # ── RESUMEN POR REFERENCIA (HORIZONTAL) ──
                # Una sola fila por cada referencia única del Archivo 2, con una
                # columna "Registro_1", "Registro_2", "Registro_3"... por cada
                # vez que esa referencia se encontró en el Archivo 1 -- así, si
                # una referencia aparece repetida (esté en el mismo registro o
                # en registros distintos), TODAS sus coincidencias quedan
                # visibles una junto a la otra en la misma fila, en vez de
                # tener que sumarlas mentalmente a partir de un conteo. Si dos
                # repeticiones caen en el mismo registro, ese mismo registro
                # simplemente se repite en columnas distintas (ej. Registro_1 =
                # Registro_2 = Registro_3 si las 3 son del mismo registro) --
                # así queda igual de visible que si fueran de registros
                # distintos, sin que el lector tenga que adivinar nada.
                #
                # LÍMITE DE COLUMNAS: si UNA SOLA referencia tiene cientos o
                # miles de coincidencias (ej. un código muy genérico repetido
                # muchísimas veces en el Archivo 1), generar una columna por
                # cada una obligaría a TODAS las demás filas a cargar esas
                # mismas columnas, casi siempre vacías -- con archivos grandes
                # esto puede generar miles de columnas y un archivo tan pesado
                # que el proceso se cuelga o tarda varios minutos. Por eso se
                # limita a MAX_COLUMNAS_REGISTRO_COD columnas; si a alguna
                # referencia le faltan coincidencias por mostrar, la última
                # columna ("Y_X_mas") indica cuántas quedaron fuera -- el
                # detalle completo de esos casos siempre se puede consultar en
                # la hoja "Resultado completo", que no tiene este límite.
                if tiene_columna_registro:
                    # Se usa groupby (vectorizado) en vez de recorrer fila por
                    # fila con iterrows -- con archivos grandes (decenas de
                    # miles de filas de resultado) esto es varias veces más
                    # rápido, sin cambiar el resultado.
                    registros_por_referencia = (
                        df_resultado_cod.groupby("Referencia_Archivo2", sort=False)["Registro_Sanitario"]
                        .apply(list)
                        .to_dict()
                    )

                    MAX_COLUMNAS_REGISTRO_COD = 10
                    max_registros_reales = max((len(v) for v in registros_por_referencia.values()), default=1)
                    columnas_a_generar = min(max_registros_reales, MAX_COLUMNAS_REGISTRO_COD)
                    hay_referencias_recortadas = max_registros_reales > MAX_COLUMNAS_REGISTRO_COD

                    filas_resumen_horizontal = []
                    for ref, lista_registros in registros_por_referencia.items():
                        fila_resumen = {"Referencia_Archivo2": ref, "Total_Coincidencias": len(lista_registros)}
                        for i in range(columnas_a_generar):
                            fila_resumen[f"Registro_{i+1}"] = lista_registros[i] if i < len(lista_registros) else ""
                        if hay_referencias_recortadas:
                            sobrantes = max(0, len(lista_registros) - columnas_a_generar)
                            fila_resumen["Y_X_mas"] = f"+{sobrantes} más" if sobrantes > 0 else ""
                        filas_resumen_horizontal.append(fila_resumen)

                    resumen_por_referencia = pd.DataFrame(filas_resumen_horizontal)
                else:
                    resumen_por_referencia = (
                        df_resultado_cod
                        .assign(_es_encontrada=df_resultado_cod["Estado"].str.startswith("✅"))
                        .groupby("Referencia_Archivo2", sort=False)
                        .agg(
                            Veces_Encontrada=("_es_encontrada", "sum"),
                            Veces_No_Encontrada=("_es_encontrada", lambda s: (~s).sum()),
                        )
                        .reset_index()
                    )
                    resumen_por_referencia["Total_Coincidencias"] = (
                        resumen_por_referencia["Veces_Encontrada"] + resumen_por_referencia["Veces_No_Encontrada"]
                    )

                # ── RESUMEN POR REGISTRO SANITARIO ──
                # Solo tiene sentido si el Archivo 1 trajo número de registro.
                # Una fila por cada registro sanitario distinto:
                # - "Cantidad_de_Referencias": a cuántas referencias DISTINTAS
                #   del Archivo 2 corresponde ese registro (si una misma
                #   referencia aparece repetida 3 veces en ese registro, cuenta
                #   como 1 sola referencia aquí, no como 3).
                # - "Total_de_Coincidencias": cuántas veces en total aparece ese
                #   registro en el resultado, sumando TODAS las repeticiones de
                #   todas las referencias (si una referencia aparece 3 veces en
                #   ese registro, aquí sí cuentan las 3).
                resumen_por_registro = None
                if tiene_columna_registro:
                    filas_con_registro = df_resultado_cod[df_resultado_cod["Estado"].str.startswith("✅")]
                    if not filas_con_registro.empty:
                        resumen_por_registro = (
                            filas_con_registro
                            .groupby("Registro_Sanitario", sort=False)["Referencia_Archivo2"]
                            .agg(Cantidad_de_Referencias="nunique", Total_de_Coincidencias="count")
                            .reset_index()
                            .sort_values("Cantidad_de_Referencias", ascending=False)
                        )

                # Para archivos grandes (decenas de miles de filas), openpyxl
                # puede tardar bastante en escribir el Excel final -- xlsxwriter
                # con 'constant_memory' es notablemente más rápido en este caso
                # concreto. Se intenta usar xlsxwriter si está instalado en el
                # entorno; si no lo está (por ejemplo, en una instalación que
                # solo tiene openpyxl), se cae de vuelta a openpyxl sin que el
                # usuario vea ningún error -- solo será un poco más lento.
                try:
                    import xlsxwriter  # noqa: F401
                    motor_excel_cod = "xlsxwriter"
                    kwargs_motor_cod = {"engine_kwargs": {"options": {"constant_memory": True}}}
                except ImportError:
                    motor_excel_cod = "openpyxl"
                    kwargs_motor_cod = {}

                output_cod_completo = io.BytesIO()
                with pd.ExcelWriter(output_cod_completo, engine=motor_excel_cod, **kwargs_motor_cod) as writer:
                    df_resultado_cod.to_excel(writer, sheet_name="Resultado completo", index=False)
                    if no_encontradas_cod:
                        pd.DataFrame(no_encontradas_cod).to_excel(writer, sheet_name="Solo no encontradas", index=False)
                    resumen_por_referencia.to_excel(writer, sheet_name="Resumen por Referencia", index=False)
                    if resumen_por_registro is not None:
                        resumen_por_registro.to_excel(writer, sheet_name="Resumen por Registro", index=False)
            st.download_button(
                label="📥 Descargar resultado en Excel (incluye resúmenes ya calculados)",
                data=output_cod_completo.getvalue(),
                file_name="codificacion_referencias.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="dl_cod_completo"
            )
            st.caption(
                "El Excel descargado incluye las hojas 'Resumen por Referencia' y "
                + ("'Resumen por Registro' " if resumen_por_registro is not None else "")
                + "ya calculadas, para que no tengas que armar una tabla dinámica aparte."
            )

            registrar_log(
                st.session_state["usuario_activo_real"],
                f"Codificación: comparación de referencias ({referencias_2_no_encontradas} no encontradas de {len(refs_2)} únicas)",
                referencias_2_no_encontradas
            )

            if not no_encontradas_cod:
                st.info("🎉 Todas las referencias únicas del Archivo 2 se encontraron en el Archivo 1.")

        elif not archivo_cod_1 or not archivo_cod_2:
            st.info("👈 Sube ambos archivos para activar la comparación.")

    # ==========================================================
    # VISTA 2-E: CREACIÓN DE DOSSIER
    # ==========================================================
    elif st.session_state["seccion_activa"] == "CreacionDossier":
        st.markdown("<h3 style='color:#0b1d3a;'>📁 Creación de Dossier</h3>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;'>Elige el trámite que vas a realizar (numeral 1.3 del Formato Único "
            "ASS-RSA-FM007). Según el trámite y la clasificación de riesgo, te muestro qué documentos "
            "necesitas, y la IA revisa los PDF que subas para indicarte a cuál ítem corresponde cada uno "
            "y si parece estar conforme — basado en el Decreto 4725 de 2005.</p>",
            unsafe_allow_html=True
        )

        OPCIONES_TRAMITE = [
            "(DM) Expedición de Registro Sanitario para Dispositivos Médicos",
            "(DM) Renovación para Dispositivos Médicos",
            "(EB) Expedición de Registro/Permiso de Comercialización Equipos Biomédicos",
            "(EB) Renovación para Equipos Biomédicos",
            "Modificaciones Automáticas",
            "(AUT 32) Autorización de Agotamiento de Existencia",
            "(AUT EB) Autorización Equipos Biomédicos (usado/repotenciado/reparado)",
            "(AUT VUCE) Accesorios, Partes y Repuestos (RS-PC) VUCE",
            "(CERT. CON RS) Certificación con Registro Sanitario (CVL)",
            "(CERT. SIN RS) Certificación sin Registro Sanitario",
            "(DESG) Desglose",
            "(CPFE) Pérdida de Fuerza Ejecutoria",
            "(AUT 46) Autorización Art.46",
        ]
        tramite_elegido = st.selectbox(
            "1.3 — Tipo de trámite que desea realizar", OPCIONES_TRAMITE, key="select_tramite_dossier"
        )

        if tramite_elegido not in (OPCIONES_TRAMITE[0], OPCIONES_TRAMITE[4]):
            st.info(
                "🚧 Este trámite todavía no está construido — por ahora tenemos "
                "**(DM) Expedición de Registro Sanitario** y **Modificaciones Automáticas**. "
                "Cuéntame cuándo quieres que sigamos con los demás."
            )
        elif tramite_elegido == OPCIONES_TRAMITE[0]:
            st.markdown("##### Datos del trámite")
            col_equipo_doss, col_riesgo_doss = st.columns([2.5, 1.4])
            with col_equipo_doss:
                equipo_dossier = st.text_input("Nombre del equipo", key="txt_equipo_dossier")
            with col_riesgo_doss:
                riesgo_dossier = st.selectbox(
                    "Clasificación de riesgo", ["I", "IIA", "IIB", "III"], key="select_riesgo_dossier"
                )

            st.markdown("**Referencias** (opcional)")
            modo_referencias_dm = st.radio(
                "¿Cómo vas a indicar las referencias?",
                ["✍️ Escribir manualmente (1-2 referencias)", "📄 Subir Excel (muchas referencias)"],
                horizontal=True, key="modo_referencias_dm", label_visibility="collapsed"
            )
            lista_referencias_dossier = []
            if modo_referencias_dm.startswith("✍️"):
                texto_referencias_dm = st.text_area(
                    "Escribe una referencia por línea", key="txt_referencias_manual_dm",
                    placeholder="Ej:\nIMEC10\nIMEC12"
                )
                lista_referencias_dossier = [
                    r.strip() for r in texto_referencias_dm.split("\n") if r.strip()
                ]
            else:
                archivo_referencias_dossier = st.file_uploader(
                    "Sube el Excel de referencias (una sola columna, sin encabezado)",
                    type=["xlsx"], key="uploader_referencias_dossier"
                )
                if archivo_referencias_dossier is not None:
                    try:
                        df_refs_dossier = pd.read_excel(archivo_referencias_dossier, header=None, dtype=str)
                        lista_referencias_dossier = [
                            r for r in df_refs_dossier[0].astype(str).str.strip().tolist()
                            if r and r.lower() != "nan"
                        ]
                        st.success(f"✅ {len(lista_referencias_dossier)} referencia(s) cargada(s).")
                    except Exception as e:
                        st.error(f"No se pudo leer el archivo de referencias: {e}")

            items_aplicables_dm = _obtener_items_aplicables_dm(riesgo_dossier)

            with st.expander(
                f"📋 Ver los {len(items_aplicables_dm)} documentos requeridos para riesgo {riesgo_dossier}",
                expanded=False
            ):
                df_checklist_dm = pd.DataFrame([
                    {"Ítem": it["item"], "Documento": it["titulo"], "Sigla": it["sigla"], "Artículo": it["articulo"]}
                    for it in items_aplicables_dm
                ])
                st.dataframe(df_checklist_dm, use_container_width=True, hide_index=True)

            st.markdown("##### Sube los documentos (PDF)")
            archivos_dossier_dm = st.file_uploader(
                "Puedes subir varios PDF a la vez", type=["pdf"], accept_multiple_files=True,
                key="uploader_dossier_dm"
            )

            if archivos_dossier_dm and st.button(
                "🔍 Analizar y Organizar Documentos", use_container_width=True, key="btn_analizar_dossier_dm"
            ):
                archivos_con_bytes_dm = [(f.name, f.read()) for f in archivos_dossier_dm]

                texto_estado_dossier = st.empty()

                def _avisar_progreso_dossier(idx, total, nombre_archivo):
                    texto_estado_dossier.info(f"⏳ Analizando {idx+1}/{total}: {nombre_archivo}...")

                with st.spinner("Analizando documentos con IA..."):
                    resultados_dm, _cobertura_inicial_dm, _zip_inicial_dm = _procesar_documentos_dossier_dm(
                        archivos_con_bytes_dm, items_aplicables_dm,
                        callback_progreso=_avisar_progreso_dossier
                    )
                texto_estado_dossier.empty()

                # Se guarda en sesión (incluyendo los bytes) para poder
                # reintentar solo los archivos que fallen por límite de
                # cuota de Gemini, sin tener que volver a subirlos.
                st.session_state["dm_cache"] = {
                    "resultados": resultados_dm,
                    "bytes_por_archivo": {n: b for n, b in archivos_con_bytes_dm},
                    "equipo": equipo_dossier,
                    "referencias": lista_referencias_dossier,
                    "items_aplicables": items_aplicables_dm,
                    "riesgo": riesgo_dossier,
                }

            cache_dm = st.session_state.get("dm_cache")
            if cache_dm and cache_dm.get("riesgo") == riesgo_dossier:
                resultados_dm = cache_dm["resultados"]
                bytes_por_archivo_dm = cache_dm["bytes_por_archivo"]

                df_resultados_dm = pd.DataFrame(resultados_dm)
                filas_fallidas_dm = df_resultados_dm[
                    df_resultados_dm["Comentario"].astype(str).str.contains("❌", na=False)
                ] if not df_resultados_dm.empty else df_resultados_dm

                if len(filas_fallidas_dm) > 0:
                    st.warning(
                        f"⚠ {len(filas_fallidas_dm)} archivo(s) no se pudieron analizar (por ejemplo, "
                        "por límite de cuota de Gemini). Espera un par de minutos y reintenta solo esos, "
                        "sin gastar cuota de nuevo en los que ya salieron bien."
                    )
                    if st.button(
                        "🔄 Reintentar solo los que fallaron", use_container_width=True, key="btn_reintentar_dm"
                    ):
                        nombres_fallidos_dm = filas_fallidas_dm["Archivo_Original"].tolist()
                        archivos_reintento_dm = [
                            (n, bytes_por_archivo_dm[n]) for n in nombres_fallidos_dm if n in bytes_por_archivo_dm
                        ]

                        texto_estado_retry_dm = st.empty()

                        def _avisar_progreso_retry_dm(idx, total, nombre_archivo):
                            texto_estado_retry_dm.info(f"⏳ Reintentando {idx+1}/{total}: {nombre_archivo}...")

                        with st.spinner("Reintentando los documentos pendientes..."):
                            resultados_retry_dm, _, _ = _procesar_documentos_dossier_dm(
                                archivos_reintento_dm, cache_dm["items_aplicables"],
                                callback_progreso=_avisar_progreso_retry_dm
                            )
                        texto_estado_retry_dm.empty()

                        resultados_por_nombre_dm = {r["Archivo_Original"]: r for r in resultados_dm}
                        for r in resultados_retry_dm:
                            resultados_por_nombre_dm[r["Archivo_Original"]] = r
                        resultados_dm = list(resultados_por_nombre_dm.values())

                        cache_dm["resultados"] = resultados_dm
                        st.session_state["dm_cache"] = cache_dm
                        st.rerun()

                archivos_zip_dm = _construir_zip_desde_resultados(resultados_dm, bytes_por_archivo_dm)
                df_cobertura_dm = pd.DataFrame(_recalcular_cobertura_dm(resultados_dm, cache_dm["items_aplicables"]))
                total_faltan = (df_cobertura_dm["Estado"] == "❌ FALTA").sum() if not df_cobertura_dm.empty else 0
                df_resultados_dm = pd.DataFrame(resultados_dm)
                total_observacion = (df_resultados_dm["Conforme"] == "⚠ Con observación").sum() if not df_resultados_dm.empty else 0

                if total_faltan == 0:
                    st.success("✨ ¡Checklist completo! Todos los documentos requeridos para este riesgo están cubiertos.")
                else:
                    st.warning(f"⚠ Faltan {total_faltan} documento(s) del checklist para este riesgo.")
                if total_observacion > 0:
                    st.warning(f"🔎 {total_observacion} documento(s) tienen alguna observación — revísalos antes de radicar.")

                st.markdown("###### Cobertura del checklist")
                st.dataframe(df_cobertura_dm, use_container_width=True, hide_index=True)

                st.markdown("###### Resultado por cada archivo subido")
                st.dataframe(
                    df_resultados_dm.drop(columns=["Nombre_Final"], errors="ignore"),
                    use_container_width=True, hide_index=True
                )

                if archivos_zip_dm:
                    output_zip_dossier = io.BytesIO()
                    with zipfile.ZipFile(output_zip_dossier, "w") as zf_out:
                        for nombre_final, bytes_archivo in archivos_zip_dm:
                            zf_out.writestr(f"{nombre_final}", bytes_archivo)
                        output_resumen_dm = io.BytesIO()
                        with pd.ExcelWriter(output_resumen_dm, engine='openpyxl') as writer:
                            df_cobertura_dm.to_excel(writer, sheet_name="Cobertura", index=False)
                            df_resultados_dm.drop(columns=["Nombre_Final"], errors="ignore").to_excel(
                                writer, sheet_name="Detalle por archivo", index=False
                            )
                            if cache_dm["referencias"]:
                                pd.DataFrame({"Referencia": cache_dm["referencias"]}).to_excel(
                                    writer, sheet_name="Referencias", index=False
                                )
                        zf_out.writestr("Resumen_Dossier.xlsx", output_resumen_dm.getvalue())

                    st.download_button(
                        label="📥 Descargar Dossier Organizado (.zip)",
                        data=output_zip_dossier.getvalue(),
                        file_name=f"Dossier_DM_{cache_dm['equipo'] or 'equipo'}.zip",
                        mime="application/zip",
                        use_container_width=True
                    )

                registrar_log(
                    st.session_state["usuario_activo_real"],
                    f"Creación de Dossier (DM) - {cache_dm['equipo']} ({len(cache_dm['referencias'])} referencias) "
                    f"riesgo {riesgo_dossier} ({len(resultados_dm)} documentos, {total_faltan} faltantes)",
                    len(resultados_dm)
                )
            elif not archivos_dossier_dm:
                st.info("👈 Sube los documentos PDF para comenzar el análisis.")

            # ---- Dossier foliado (separadoras, folios, marcadores y cortes SOMETER) ----
            try:
                import nexus_ui as _nxui_d
                _cache_fol = st.session_state.get("dm_cache") or {}
                _vigente = _cache_fol.get("riesgo") == riesgo_dossier
                _nxui_d.render_dossier_foliado({
                    "checklist": CHECKLIST_DM,
                    "resultados": _cache_fol.get("resultados") if _vigente else None,
                    "bytes_por_archivo": _cache_fol.get("bytes_por_archivo") if _vigente else None,
                    "equipo": equipo_dossier, "riesgo": riesgo_dossier,
                    "registrar_log": registrar_log,
                    "usuario": st.session_state.get("usuario_activo_real", ""),
                })
            except ImportError as _e_nxd:
                st.error("Falta subir a GitHub, junto a app.py, los archivos nexus_dossier.py y nexus_ui.py. "
                         f"Detalle: {_e_nxd}")

        elif tramite_elegido == OPCIONES_TRAMITE[4]:
            st.markdown("##### Datos del trámite")
            equipo_mod = st.text_input("Nombre del equipo / producto", key="txt_equipo_mod")

            st.markdown("**Referencias relacionadas** (opcional — útil sobre todo para Y1/Y2)")
            modo_referencias_mod = st.radio(
                "¿Cómo vas a indicar las referencias?",
                ["✍️ Escribir manualmente (1-2 referencias)", "📄 Subir Excel (muchas referencias)"],
                horizontal=True, key="modo_referencias_mod", label_visibility="collapsed"
            )
            lista_referencias_mod = []
            if modo_referencias_mod.startswith("✍️"):
                texto_referencias_mod = st.text_area(
                    "Escribe una referencia por línea", key="txt_referencias_manual_mod",
                    placeholder="Ej:\nIMEC10\nIMEC12"
                )
                lista_referencias_mod = [
                    r.strip() for r in texto_referencias_mod.split("\n") if r.strip()
                ]
            else:
                archivo_referencias_mod = st.file_uploader(
                    "Sube el Excel de referencias (una sola columna, sin encabezado)",
                    type=["xlsx"], key="uploader_referencias_mod"
                )
                if archivo_referencias_mod is not None:
                    try:
                        df_refs_mod = pd.read_excel(archivo_referencias_mod, header=None, dtype=str)
                        lista_referencias_mod = [
                            r for r in df_refs_mod[0].astype(str).str.strip().tolist()
                            if r and r.lower() != "nan"
                        ]
                        st.success(f"✅ {len(lista_referencias_mod)} referencia(s) cargada(s).")
                    except Exception as e:
                        st.error(f"No se pudo leer el archivo de referencias: {e}")

            st.markdown("##### 2. Tipo(s) de modificación a realizar")
            st.caption("Marca todos los códigos que apliquen — puedes combinar legales y técnicos en el mismo trámite.")

            codigos_elegidos_mod = []

            col_legal_mod, col_tecnico_mod = st.columns(2)
            with col_legal_mod:
                st.markdown("**MODIFICACIÓN DE TIPO LEGAL**")
                for rol, opciones in CODIGOS_MOD_LEGAL:
                    st.markdown(f"*{rol}*")
                    for codigo, descripcion in opciones:
                        if st.checkbox(f"{codigo} — {descripcion}", key=f"chk_mod_{codigo}"):
                            codigos_elegidos_mod.append(codigo)
            with col_tecnico_mod:
                st.markdown("**MODIFICACIÓN DE TIPO TÉCNICO**")
                for codigo, descripcion in CODIGOS_MOD_TECNICO:
                    if st.checkbox(f"{codigo} — {descripcion}", key=f"chk_mod_{codigo}"):
                        codigos_elegidos_mod.append(codigo)

            if not codigos_elegidos_mod:
                st.info("👈 Marca al menos un código de modificación para continuar.")
            else:
                bloques_activados_mod = _obtener_bloques_desde_codigos(codigos_elegidos_mod)
                total_docs_mod = sum(len(b["documentos"]) for b in bloques_activados_mod) + len(DOCS_UNIVERSALES_MOD)

                with st.expander(f"📋 Ver los {total_docs_mod} documentos requeridos para tu selección", expanded=False):
                    st.markdown("**Documentos para todas las modificaciones**")
                    st.dataframe(
                        pd.DataFrame([{"Documento": d["documento"], "Sigla": d["sigla"]} for d in DOCS_UNIVERSALES_MOD]),
                        use_container_width=True, hide_index=True
                    )
                    for bloque in bloques_activados_mod:
                        st.markdown(f"**{'/'.join(bloque['codigos'])} — {bloque['titulo']}**")
                        st.dataframe(
                            pd.DataFrame([{"Documento": d["documento"], "Sigla": d["sigla"]} for d in bloque["documentos"]]),
                            use_container_width=True, hide_index=True
                        )

                st.markdown("##### Sube los documentos (PDF)")
                archivos_mod = st.file_uploader(
                    "Puedes subir varios PDF a la vez", type=["pdf"], accept_multiple_files=True,
                    key="uploader_mod"
                )

                if archivos_mod and st.button(
                    "🔍 Analizar y Organizar Documentos", use_container_width=True, key="btn_analizar_mod"
                ):
                    archivos_con_bytes_mod = [(f.name, f.read()) for f in archivos_mod]

                    texto_estado_mod = st.empty()

                    def _avisar_progreso_mod(idx, total, nombre_archivo):
                        texto_estado_mod.info(f"⏳ Analizando {idx+1}/{total}: {nombre_archivo}...")

                    with st.spinner("Analizando documentos con IA..."):
                        resultados_mod, _cobertura_inicial, _archivos_zip_inicial = _procesar_documentos_modificacion(
                            archivos_con_bytes_mod, bloques_activados_mod, callback_progreso=_avisar_progreso_mod
                        )
                    texto_estado_mod.empty()

                    # Se guarda todo en sesión (incluyendo los bytes de cada
                    # archivo) para poder reintentar solo los que fallen por
                    # límite de cuota de Gemini, sin tener que volver a subirlos.
                    st.session_state["mod_cache"] = {
                        "resultados": resultados_mod,
                        "bytes_por_archivo": {n: b for n, b in archivos_con_bytes_mod},
                        "equipo": equipo_mod,
                        "referencias": lista_referencias_mod,
                        "bloques_activados": bloques_activados_mod,
                        "codigos_elegidos": codigos_elegidos_mod,
                    }

                cache_mod = st.session_state.get("mod_cache")
                if cache_mod and cache_mod.get("codigos_elegidos") == codigos_elegidos_mod:
                    resultados_mod = cache_mod["resultados"]
                    bytes_por_archivo_mod = cache_mod["bytes_por_archivo"]

                    df_resultados_mod = pd.DataFrame(resultados_mod)
                    filas_fallidas_mod = df_resultados_mod[
                        df_resultados_mod["Comentario"].astype(str).str.contains("❌", na=False)
                    ] if not df_resultados_mod.empty else df_resultados_mod

                    if len(filas_fallidas_mod) > 0:
                        st.warning(
                            f"⚠ {len(filas_fallidas_mod)} archivo(s) no se pudieron analizar (por ejemplo, "
                            "por límite de cuota de Gemini). Espera un par de minutos y reintenta solo esos, "
                            "sin gastar cuota de nuevo en los que ya salieron bien."
                        )
                        if st.button(
                            "🔄 Reintentar solo los que fallaron", use_container_width=True, key="btn_reintentar_mod"
                        ):
                            nombres_fallidos = filas_fallidas_mod["Archivo_Original"].tolist()
                            archivos_reintento = [
                                (n, bytes_por_archivo_mod[n]) for n in nombres_fallidos if n in bytes_por_archivo_mod
                            ]

                            texto_estado_retry = st.empty()

                            def _avisar_progreso_retry(idx, total, nombre_archivo):
                                texto_estado_retry.info(f"⏳ Reintentando {idx+1}/{total}: {nombre_archivo}...")

                            with st.spinner("Reintentando los documentos pendientes..."):
                                resultados_retry, _, _ = _procesar_documentos_modificacion(
                                    archivos_reintento, cache_mod["bloques_activados"],
                                    callback_progreso=_avisar_progreso_retry
                                )
                            texto_estado_retry.empty()

                            # Fusionar: reemplazar las filas viejas (fallidas) por
                            # los resultados nuevos del reintento, conservando las
                            # que ya estaban bien.
                            resultados_por_nombre = {r["Archivo_Original"]: r for r in resultados_mod}
                            for r in resultados_retry:
                                resultados_por_nombre[r["Archivo_Original"]] = r
                            resultados_mod = list(resultados_por_nombre.values())

                            cache_mod["resultados"] = resultados_mod
                            st.session_state["mod_cache"] = cache_mod
                            st.rerun()

                    archivos_zip_mod = _construir_zip_desde_resultados(resultados_mod, bytes_por_archivo_mod)
                    df_cobertura_mod = pd.DataFrame(_recalcular_cobertura_modificacion(
                        resultados_mod, cache_mod["bloques_activados"]
                    ))
                    total_faltan_mod = (df_cobertura_mod["Estado"] == "❌ FALTA").sum() if not df_cobertura_mod.empty else 0
                    df_resultados_mod = pd.DataFrame(resultados_mod)
                    total_obs_mod = (df_resultados_mod["Conforme"] == "⚠ Con observación").sum() if not df_resultados_mod.empty else 0

                    if total_faltan_mod == 0:
                        st.success("✨ ¡Checklist completo! Todos los documentos requeridos están cubiertos.")
                    else:
                        st.warning(f"⚠ Faltan {total_faltan_mod} documento(s) del checklist para tu selección.")
                    if total_obs_mod > 0:
                        st.warning(f"🔎 {total_obs_mod} documento(s) tienen alguna observación — revísalos antes de radicar.")

                    st.markdown("###### Cobertura del checklist")
                    st.dataframe(df_cobertura_mod, use_container_width=True, hide_index=True)

                    st.markdown("###### Resultado por cada archivo subido")
                    st.dataframe(
                        df_resultados_mod.drop(columns=["Nombre_Final"], errors="ignore"),
                        use_container_width=True, hide_index=True
                    )

                    if archivos_zip_mod:
                        output_zip_mod = io.BytesIO()
                        with zipfile.ZipFile(output_zip_mod, "w") as zf_out:
                            for nombre_final, bytes_archivo in archivos_zip_mod:
                                zf_out.writestr(nombre_final, bytes_archivo)
                            output_resumen_mod = io.BytesIO()
                            with pd.ExcelWriter(output_resumen_mod, engine='openpyxl') as writer:
                                df_cobertura_mod.to_excel(writer, sheet_name="Cobertura", index=False)
                                df_resultados_mod.drop(columns=["Nombre_Final"], errors="ignore").to_excel(
                                    writer, sheet_name="Detalle por archivo", index=False
                                )
                                if cache_mod["referencias"]:
                                    pd.DataFrame({"Referencia": cache_mod["referencias"]}).to_excel(
                                        writer, sheet_name="Referencias", index=False
                                    )
                            zf_out.writestr("Resumen_Modificacion.xlsx", output_resumen_mod.getvalue())

                        st.download_button(
                            label="📥 Descargar Dossier Organizado (.zip)",
                            data=output_zip_mod.getvalue(),
                            file_name=f"Modificacion_{cache_mod['equipo'] or 'equipo'}.zip",
                            mime="application/zip",
                            use_container_width=True
                        )

                    registrar_log(
                        st.session_state["usuario_activo_real"],
                        f"Creación de Dossier (Modificaciones) - {cache_mod['equipo']} "
                        f"({len(cache_mod['referencias'])} referencias) "
                        f"({'/'.join(codigos_elegidos_mod)}) ({len(resultados_mod)} documentos, {total_faltan_mod} faltantes)",
                        len(resultados_mod)
                    )
                elif not archivos_mod:
                    st.info("👈 Sube los documentos PDF para comenzar el análisis.")

    # ==========================================================
    # VISTA 3: HISTORIALES
    # ==========================================================
    elif st.session_state["seccion_activa"] == "Historiales":
        st.markdown("<h3 style='color:#0b1d3a;'>📋 Historiales y Reportes</h3>", unsafe_allow_html=True)
        st.markdown("<p style='color:#475569;'>Registro de búsquedas realizadas en la plataforma.</p>", unsafe_allow_html=True)

        with st.spinner("Cargando historial..."):
            df_logs = obtener_logs()

        if df_logs.empty:
            st.info("No hay registros de búsquedas aún.")
        else:
            col_f1, col_f2, col_f3 = st.columns(3)
            with col_f1:
                usuarios_disp = ["Todos"] + sorted(df_logs["Usuario"].dropna().unique().tolist())
                filtro_usuario = st.selectbox("👤 Usuario", usuarios_disp)
            with col_f2:
                fecha_min = df_logs["Fecha"].min().date() if not df_logs["Fecha"].isna().all() else datetime.date.today()
                filtro_fecha_ini = st.date_input("📅 Desde", value=fecha_min)
            with col_f3:
                fecha_max = df_logs["Fecha"].max().date() if not df_logs["Fecha"].isna().all() else datetime.date.today()
                filtro_fecha_fin = st.date_input("📅 Hasta", value=fecha_max)

            df_fil = df_logs.copy()
            if filtro_usuario != "Todos":
                df_fil = df_fil[df_fil["Usuario"] == filtro_usuario]
            df_fil = df_fil[
                (df_fil["Fecha"].dt.date >= filtro_fecha_ini) &
                (df_fil["Fecha"].dt.date <= filtro_fecha_fin)
            ]

            st.markdown("<br>", unsafe_allow_html=True)
            m1, m2, m3 = st.columns(3)
            m1.metric("📊 Total búsquedas", len(df_fil))
            m2.metric("👥 Usuarios activos", df_fil["Usuario"].nunique())
            total_res = pd.to_numeric(df_fil["Resultados"], errors="coerce").sum()
            m3.metric("🔬 Referencias procesadas", int(total_res) if not pd.isna(total_res) else 0)
            st.markdown("<br>", unsafe_allow_html=True)

            df_mostrar = df_fil.copy()
            df_mostrar["Fecha"] = df_mostrar["Fecha"].dt.strftime("%Y-%m-%d %H:%M")
            st.dataframe(df_mostrar, use_container_width=True, hide_index=True)

            out_logs = io.BytesIO()
            with pd.ExcelWriter(out_logs, engine='openpyxl') as writer:
                df_mostrar.to_excel(writer, index=False)
            st.download_button(
                label="📥 Descargar Historial en Excel",
                data=out_logs.getvalue(),
                file_name=f"historial_{datetime.datetime.now().strftime('%Y%m%d')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True
            )

    # ==========================================================
    # VISTA: REGISTROS SANITARIOS DE CLIENTES (por módulos)
    #   1) Registros de clientes + validación de vigencia
    #   2) Documentos (resoluciones / consulta en línea)
    #   3) Consolidado de referencias amparadas
    #   4) Buscar por titular (para alimentar el módulo 1)
    # ==========================================================
    elif st.session_state["seccion_activa"] == "ValidacionRS":
        st.markdown("<h3 style='color:#0b1d3a;margin-bottom:4px;'>✅ Registros Sanitarios de Clientes</h3>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;margin-bottom:10px;'>Trabaja por módulos: <b>1)</b> arma la tabla de registros de tus clientes "
            "(es la de tu plantilla de estándar semántico) y descarga el libro, <b>2)</b> sube las resoluciones (o la consulta en línea) de cada uno y "
            "<b>3)</b> obtén el consolidado de referencias amparadas por cada registro sanitario.</p>",
            unsafe_allow_html=True
        )
        st.session_state.setdefault("rs_lista", _tabla_rs_vacia())
        st.session_state["rs_lista"] = _normalizar_tabla_rs(st.session_state["rs_lista"])
        st.session_state.setdefault("rs_lista_base", st.session_state["rs_lista"])
        st.session_state.setdefault("rs_lista_ver", 0)
        st.session_state.setdefault("rs_docs", [])
        st.session_state.setdefault("rs_docs_firmas", [])

        tab_lista, tab_docs, tab_cons, tab_port, tab_cod = st.tabs([
            "1️⃣ Registros de clientes", "2️⃣ Documentos", "3️⃣ Consolidado de referencias", "🏢 Buscar por titular",
            "4️⃣ Códigos UDI-DI y GMDN"
        ])

        def _reemplazar_tabla_rs(nueva):
            nueva = _normalizar_tabla_rs(nueva)
            st.session_state["rs_lista"] = nueva
            st.session_state["rs_lista_base"] = nueva
            st.session_state["rs_lista_ver"] += 1

        def _agregar_a_lista_rs(nuevas_filas):
            """Agrega filas (dicts con columnas de la tabla) sin duplicar por registro o expediente."""
            actual = st.session_state["rs_lista"]
            def _claves_de(reg, exp):
                c = _parsear_registro_sanitario(reg)[0]
                e = _limpiar_expediente(exp)
                return {x for x in (c, ("EXP" + e) if e else None) if x}
            existentes = set()
            for _, f in actual.iterrows():
                existentes |= _claves_de(f["Registro_Sanitario"], f["Expediente"])
            agregadas = []
            for n in nuevas_filas:
                ks = _claves_de(n.get("Registro_Sanitario", ""), n.get("Expediente", ""))
                if not ks or (ks & existentes):
                    continue
                existentes |= ks
                fila = {c: "" for c in COLUMNAS_TABLA_RS}
                fila.update({c: str(v or "") for c, v in n.items() if c in fila})
                fila["Expediente"] = _limpiar_expediente(fila["Expediente"]) or fila["Expediente"]
                agregadas.append(fila)
            if agregadas:
                _reemplazar_tabla_rs(pd.concat([actual, pd.DataFrame(agregadas)], ignore_index=True))
            return len(agregadas)

        def _leer_pdfs_rs(archivos, barra=None, msg=None):
            """Lee los PDF (resoluciones primero, consultas después) y los guarda en rs_docs. Devuelve cuántos leyó."""
            datos_pdf = [(a.name, a.size, a.getvalue()) for a in archivos]
            # primero resoluciones, después consultas (así la consulta puede apoyarse en los pares de la resolución)
            datos_pdf.sort(key=lambda x: es_consulta_en_linea(x[2]))
            for i, (nombre, tam, contenido) in enumerate(datos_pdf, start=1):
                if msg is not None:
                    msg.caption(f"Leyendo {nombre} ({i}/{len(datos_pdf)})…")
                try:
                    doc = leer_documento_registro(
                        nombre, contenido,
                        avisar=(lambda m, n=nombre: msg.caption(f"{n}: {m}")) if msg is not None else None,
                        docs_previos=st.session_state["rs_docs"]
                    )
                except Exception as e:
                    doc = {"archivo": nombre, "tipo": "No reconocido", "clave": None, "registro_texto": "",
                           "expediente": "", "resolucion_no": "", "fecha_resolucion": "", "tramite": "",
                           "titular": "", "producto": "", "marca": "", "riesgo": "", "estado": "",
                           "vencimiento": "", "referencias": [], "formato": "",
                           "advertencias": [f"Error inesperado al leer: {e}"], "texto_observaciones": ""}
                st.session_state["rs_docs"].append(doc)
                st.session_state["rs_docs_firmas"].append([nombre, tam])
                if barra is not None:
                    barra.progress(i / len(datos_pdf))
            registrar_log(st.session_state["usuario_activo_real"], f"Lectura de documentos de registros sanitarios ({len(datos_pdf)} archivos)", len(datos_pdf))
            return len(datos_pdf)

        def _pdfs_pendientes_rs(archivos):
            firmas_hechas = set(tuple(x) for x in st.session_state["rs_docs_firmas"])
            return [a for a in (archivos or []) if (a.name, a.size) not in firmas_hechas]

        # ═════════════ MÓDULO 1: REGISTROS DE CLIENTES (= tabla de la plantilla) ═════════════
        with tab_lista:
            _fecha_datos = _fecha_actualizacion_datos_invima()
            st.markdown(
                "Esta tabla es la de la hoja **DATOS EMPRESA** de tu plantilla de estándar semántico. Tienes dos formas de empezar; "
                "luego puedes editar la tabla a mano, y al final descargas el libro."
            )
            st.download_button(
                "📥 Descargar la plantilla en blanco", data=_bytes_plantilla_estandar_semantico(),
                file_name="1._DATOS_PARA_ESTANDAR_SEMANTICO.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="rs_dl_plantilla_blanco"
            )
            cliente_def = st.text_input("Cliente (para las filas que no lo traigan)", key="rs_cliente_defecto")
            col_o1, col_o2 = st.columns(2)
            with col_o1:
                st.markdown("**Opción 1 · Ya tengo el libro lleno**")
                st.caption("Súbelo para cargar su tabla (y sus referencias, si las tiene). Luego, en el módulo 3, lo validas contra las resoluciones o la consulta en línea.")
                libro_lleno = st.file_uploader("Libro de estándar semántico (.xlsx)", type=["xlsx"], key="rs_libro_lleno")
                if st.button("📂 Cargar mi libro", key="rs_btn_cargar_libro", use_container_width=True):
                    if libro_lleno is None:
                        st.warning("Sube primero el libro.")
                    else:
                        try:
                            nuevas = leer_tabla_rs_desde_excel(libro_lleno, cliente_def.strip())
                            refs_l = leer_referencias_libro(libro_lleno)
                            n_ag = _agregar_a_lista_rs(nuevas)
                            if not refs_l.empty:
                                previo = st.session_state.get("rs_refs_libro")
                                st.session_state["rs_refs_libro"] = (
                                    pd.concat([previo, refs_l], ignore_index=True).drop_duplicates()
                                    if previo is not None else refs_l
                                )
                            st.success(
                                f"Se cargaron {n_ag} registro(s) nuevos ({len(nuevas) - n_ag} ya estaban)"
                                + (f" y {len(refs_l)} referencia(s) del libro." if not refs_l.empty else ".")
                            )
                        except Exception as e:
                            st.error(f"No pude leer el libro: {e}")
            with col_o2:
                st.markdown("**Opción 2 · Solo tengo expedientes (y los documentos)**")
                st.caption(
                    "Escribe el expediente (uno por línea, o `Cliente ; Registro ; Expediente`) y sube la **resolución o resoluciones** "
                    "del registro y/o el **PDF de la consulta pública** que descargaste del INVIMA. La app los lee y llena sola los campos de la plantilla."
                )
                texto_rs = st.text_area(
                    "Expedientes / registros", height=90, key="rs_texto",
                    placeholder="20147066\nWidex ; INVIMA 2018DM-0018225 ; 20147066"
                )
                pdfs_opc2 = st.file_uploader(
                    "Resoluciones y/o consulta pública (PDF, puedes subir varios)", type=["pdf"],
                    accept_multiple_files=True, key="rs_pdfs_opc2"
                )
                archivo_rs = st.file_uploader("…o un Excel/CSV simple con expedientes (opcional)", type=["xlsx", "xls", "csv"], key="rs_archivo")
                if st.button("✨ Leer documentos y llenar la tabla", key="rs_btn_agregar", type="primary", use_container_width=True):
                    nuevas = []
                    try:
                        if archivo_rs is not None:
                            nuevas += leer_tabla_rs_desde_excel(archivo_rs, cliente_def.strip())
                        for linea in texto_rs.splitlines():
                            partes = [x.strip() for x in linea.split(";")]
                            if not any(partes):
                                continue
                            if len(partes) == 1:
                                if _limpiar_expediente(partes[0]):
                                    nuevas.append({"Cliente": cliente_def.strip(), "Expediente": partes[0]})
                                else:
                                    nuevas.append({"Cliente": cliente_def.strip(), "Registro_Sanitario": partes[0]})
                            elif len(partes) == 2:
                                if _limpiar_expediente(partes[1]) and not _parsear_registro_sanitario(partes[1])[0]:
                                    nuevas.append({"Cliente": partes[0], "Expediente": partes[1]})
                                else:
                                    nuevas.append({"Cliente": partes[0], "Registro_Sanitario": partes[1]})
                            else:
                                nuevas.append({"Cliente": partes[0], "Registro_Sanitario": partes[1], "Expediente": partes[2]})
                    except Exception as e:
                        st.error(f"No pude leer el archivo: {e}")
                    pendientes_o2 = _pdfs_pendientes_rs(pdfs_opc2)
                    if not nuevas and not pdfs_opc2 and not pendientes_o2:
                        st.warning("Escribe al menos un expediente o sube los documentos.")
                    else:
                        msg_o2 = st.empty()
                        avisos_o2 = []
                        try:
                            n_ag = _agregar_a_lista_rs(nuevas) if nuevas else 0
                            n_leidos = 0
                            n_ya = len(pdfs_opc2 or []) - len(pendientes_o2)
                            if pendientes_o2:
                                barra_o2 = st.progress(0.0)
                                n_leidos = _leer_pdfs_rs(pendientes_o2, barra_o2, msg_o2)
                            # documentos cuyo registro no está en la tabla: se agregan como fila nueva
                            claves_tabla = {_parsear_registro_sanitario(x)[0] for x in st.session_state["rs_lista"]["Registro_Sanitario"].tolist()}
                            exps_tabla = {_limpiar_expediente(x) for x in st.session_state["rs_lista"]["Expediente"].tolist()}
                            filas_docs = []
                            for d in st.session_state["rs_docs"]:
                                exp_d = _limpiar_expediente(d.get("expediente", ""))
                                if d.get("clave") and d["clave"] not in claves_tabla and not (exp_d and exp_d in exps_tabla):
                                    filas_docs.append({"Cliente": cliente_def.strip(), "Registro_Sanitario": "INVIMA " + d["clave"],
                                                       "Expediente": d.get("expediente", "")})
                                    claves_tabla.add(d["clave"])
                                elif not d.get("clave"):
                                    avisos_o2.append(f"{d['archivo']}: no pude identificar a qué registro corresponde; corrígelo en el módulo 2.")
                            n_docs_filas = _agregar_a_lista_rs(filas_docs) if filas_docs else 0
                            if st.session_state["rs_lista"].empty:
                                msg_o2.empty()
                                st.warning("No hay nada para llenar: escribe un expediente o sube documentos que se puedan leer.")
                            else:
                                with st.spinner("Consultando el INVIMA y completando la tabla con los documentos…"):
                                    df_c, avisos_c, n_c = completar_tabla_desde_invima(
                                        st.session_state["rs_lista"], st.session_state["rs_docs"],
                                        avisar=lambda m: msg_o2.caption(m)
                                    )
                                msg_o2.empty()
                                # expedientes/registros escritos que quedaron sin ningún documento
                                for _, f in df_c.iterrows():
                                    cl = _parsear_registro_sanitario(f["Registro_Sanitario"])[0]
                                    ex = _limpiar_expediente(f["Expediente"])
                                    if not any((cl and d.get("clave") == cl) or (ex and d.get("expediente") == ex) for d in st.session_state["rs_docs"]):
                                        avisos_c.append(f"{f['Registro_Sanitario'] or f['Expediente']}: sin documentos; se llenó solo con el listado abierto del INVIMA.")
                                _reemplazar_tabla_rs(df_c)
                                st.session_state["rs_avisos_completar"] = list(dict.fromkeys(avisos_o2 + avisos_c))
                                st.session_state["rs_msg_completar"] = (
                                    f"Listo: {n_ag + n_docs_filas} registro(s) nuevos, {n_leidos} documento(s) leídos"
                                    + (f" (otros {n_ya} ya estaban cargados y se usaron igual)" if n_ya > 0 else "")
                                    + f" y {n_c} fila(s) completadas. "
                                    "Solo se llenaron celdas vacías; lo que ya habías escrito no se tocó."
                                )
                                registrar_log(st.session_state["usuario_activo_real"], f"Opción 2 de registros: leer documentos y llenar tabla ({n_c} filas)", n_c)
                                st.rerun()
                        except Exception as e:
                            msg_o2.empty()
                            st.error(f"No se pudo completar el proceso: {e}")
            if st.session_state.get("rs_refs_libro") is not None:
                st.caption(f"📚 Referencias cargadas desde tu libro: {len(st.session_state['rs_refs_libro'])}.")

            st.markdown(f"**Tabla de registros ({len(st.session_state['rs_lista'])})** — edita, agrega o borra filas directamente:")
            config_cols = {c: st.column_config.TextColumn(c) for c in COLUMNAS_TABLA_RS}
            config_cols["Registro_Sanitario"] = st.column_config.TextColumn("Registro sanitario")
            config_cols["Estado"] = st.column_config.SelectboxColumn("Estado", options=ESTADOS_PLANTILLA_RS)
            editado = st.data_editor(
                st.session_state["rs_lista_base"], num_rows="dynamic", use_container_width=True,
                key=f"rs_editor_lista_{st.session_state['rs_lista_ver']}", column_config=config_cols
            )
            st.session_state["rs_lista"] = _normalizar_tabla_rs(editado)

            c_b1, c_b2 = st.columns([3, 1])
            with c_b1:
                if st.button("✨ Completar con datos del INVIMA", key="rs_btn_completar", type="primary", use_container_width=True):
                    if st.session_state["rs_lista"].empty:
                        st.warning("La tabla está vacía.")
                    else:
                        msg_c = st.empty()
                        try:
                            with st.spinner("Consultando el INVIMA y completando la tabla…"):
                                df_c, avisos_c, n_c = completar_tabla_desde_invima(
                                    st.session_state["rs_lista"], st.session_state["rs_docs"],
                                    avisar=lambda m: msg_c.caption(m)
                                )
                            msg_c.empty()
                            _reemplazar_tabla_rs(df_c)
                            st.session_state["rs_avisos_completar"] = avisos_c
                            st.session_state["rs_msg_completar"] = f"Se completaron {n_c} fila(s). Solo se llenaron celdas vacías; lo que ya habías escrito no se tocó."
                            registrar_log(st.session_state["usuario_activo_real"], f"Completar tabla de registros con datos del INVIMA ({n_c} filas)", n_c)
                            st.rerun()
                        except Exception as e:
                            msg_c.empty()
                            st.error(f"No se pudo completar la tabla: {e}")
            with c_b2:
                if st.button("🗑️ Vaciar tabla", key="rs_btn_vaciar", use_container_width=True):
                    _reemplazar_tabla_rs(_tabla_rs_vacia())
                    st.session_state.pop("rs_resultado", None)
                    st.rerun()
            if st.session_state.get("rs_msg_completar"):
                st.success(st.session_state["rs_msg_completar"])
            for av in st.session_state.get("rs_avisos_completar", []):
                st.warning(av)

            st.markdown("---")
            st.markdown("**📥 Descargar el libro de estándar semántico**")
            st.caption(
                "Usa la plantilla incluida en el app (la misma que compartiste). Se escriben las filas de la tabla en la hoja DATOS EMPRESA, "
                "debajo de las que ya existan; el resto del libro queda igual. También puedes subir el libro de un cliente para continuar sobre él."
            )
            clientes_tabla = sorted({c.strip() for c in st.session_state["rs_lista"]["Cliente"].tolist() if c.strip()})
            c_d1, c_d2 = st.columns(2)
            with c_d1:
                cliente_desc = st.selectbox("Filas de qué cliente", ["Todos"] + clientes_tabla, key="rs_cliente_descarga")
            with c_d2:
                libro_propio = st.file_uploader("Usar el libro de un cliente (opcional)", type=["xlsx"], key="rs_libro_propio")
            if st.button("📝 Generar libro", key="rs_btn_generar_libro", use_container_width=True):
                tabla = st.session_state["rs_lista"]
                if cliente_desc != "Todos":
                    tabla = tabla[tabla["Cliente"].str.strip() == cliente_desc]
                tabla = tabla[(tabla["Registro_Sanitario"].str.strip() != "") | (tabla["Expediente"].str.strip() != "")]
                if tabla.empty:
                    st.warning("No hay filas con registro o expediente para escribir.")
                else:
                    try:
                        origen = libro_propio.getvalue() if libro_propio is not None else _bytes_plantilla_estandar_semantico()
                        datos_xlsx, n_esc, omit = llenar_plantilla_semantico(origen, tabla)
                        nombre_base = (libro_propio.name.rsplit(".", 1)[0] if libro_propio is not None else "1._DATOS_PARA_ESTANDAR_SEMANTICO")
                        sufijo = ("_" + re.sub(r"[^A-Za-z0-9]+", "_", cliente_desc).strip("_")) if cliente_desc != "Todos" else ""
                        st.session_state["rs_libro_generado"] = (datos_xlsx, f"{nombre_base}{sufijo}.xlsx", n_esc, omit)
                        registrar_log(st.session_state["usuario_activo_real"], f"Libro de estándar semántico ({n_esc} filas)", n_esc)
                    except Exception as e:
                        st.error(f"No se pudo generar el libro: {e}")
            gen = st.session_state.get("rs_libro_generado")
            if gen:
                datos_xlsx, nombre_xlsx, n_esc, omit = gen
                st.success(f"Se escribieron {n_esc} fila(s) en 'DATOS EMPRESA'." + (f" Se omitieron {len(omit)} que ya estaban en el libro." if omit else ""))
                if omit:
                    st.caption("Ya estaban: " + "; ".join(omit))
                st.download_button(
                    "📥 Descargar libro", data=datos_xlsx, file_name=nombre_xlsx,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="rs_dl_libro", use_container_width=True
                )

            st.markdown("---")
            st.markdown("**Validar vigencia contra el INVIMA (opcional)**")
            st.caption(
                "📅 Listado abierto del INVIMA actualizado al " + (_fecha_datos or "fecha no disponible") +
                ". Es una fuente de apoyo: confirma en la consulta oficial antes de radicar o certificar."
            )
            c_u1, c_u2 = st.columns(2)
            with c_u1:
                umbral_urgente_rs = st.number_input("🟠 Urgente si vence en (días) ≤", min_value=1, max_value=720, value=90, step=15, key="rs_umbral_urgente")
            with c_u2:
                umbral_proximo_rs = st.number_input("🟡 Próximo si vence en (días) ≤", min_value=1, max_value=1440, value=180, step=30, key="rs_umbral_proximo")

            if st.button("🔎 Validar vigencia de la tabla", key="rs_btn_validar", use_container_width=True):
                lista_rs = st.session_state["rs_lista"]
                entradas = [
                    {"Cliente": f.get("Cliente", ""), "Registro": f.get("Registro_Sanitario", ""),
                     "Expediente": f.get("Expediente", ""), "Titular_Esperado": ""}
                    for _, f in lista_rs.iterrows()
                    if str(f.get("Registro_Sanitario", "")).strip() or str(f.get("Expediente", "")).strip()
                ]
                if not entradas:
                    st.warning("La tabla está vacía.")
                else:
                    barra_msg = st.empty()
                    try:
                        with st.spinner(f"Validando {len(entradas)} registro(s)…"):
                            resultado_rs = validar_registros_invima(
                                entradas, int(umbral_urgente_rs), int(umbral_proximo_rs),
                                avisar=lambda m: barra_msg.caption(m)
                            )
                        barra_msg.empty()
                        st.session_state["rs_resultado"] = pd.DataFrame(resultado_rs, columns=COLUMNAS_VALIDACION_RS)
                        st.session_state["rs_resultado_fecha"] = datetime.datetime.now().strftime("%Y%m%d_%H%M")
                        registrar_log(st.session_state["usuario_activo_real"], f"Validación de registros sanitarios ({len(entradas)} registros)", len(entradas))
                    except Exception as e:
                        barra_msg.empty()
                        st.error(f"No se pudo completar la validación: {e}")

            df_res = st.session_state.get("rs_resultado")
            if df_res is not None and not df_res.empty:
                alerta_col = df_res["Alerta"].astype(str)
                m1, m2, m3, m4, m5 = st.columns(5)
                m1.metric("Total", len(df_res))
                m2.metric("🟢 Vigentes", int(alerta_col.str.startswith("🟢").sum()))
                m3.metric("🟠🟡 Por vencer", int(alerta_col.str.startswith(("🟠", "🟡")).sum()))
                m4.metric("🔴 Vencidos", int(alerta_col.str.startswith("🔴").sum()))
                m5.metric("⚪ No encontrados", int(alerta_col.str.startswith("⚪").sum()))
                atencion = ~alerta_col.str.startswith("🟢")
                filtro_rs = st.radio("Mostrar", ["Todos", "Solo los que requieren atención"], horizontal=True, key="rs_filtro")
                st.dataframe(df_res if filtro_rs == "Todos" else df_res[atencion], use_container_width=True, hide_index=True)
                st.download_button(
                    "📥 Descargar validación en Excel",
                    data=_excel_validacion_rs({"Validacion": df_res, "Requieren atencion": df_res[atencion]}),
                    file_name=f"validacion_registros_{st.session_state.get('rs_resultado_fecha', '')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="rs_dl_resultado", use_container_width=True
                )

        # ═════════════ MÓDULO 2: DOCUMENTOS ═════════════
        with tab_docs:
            st.markdown(
                "Sube los PDF de **cada registro**: pueden ser una o varias **resoluciones** del mismo registro (concesión, "
                "renovación, modificaciones…) y/o la **consulta en línea** descargada de la consulta pública del INVIMA "
                "(sirve cuando no tienes las resoluciones, y además muestra el estado actual del registro). "
                "Puedes subir todo junto; el sistema identifica a qué registro corresponde cada archivo."
            )
            archivos_pdf = st.file_uploader(
                "Resoluciones y/o consultas en línea (PDF)", type=["pdf"], accept_multiple_files=True, key="rs_pdfs"
            )
            pendientes = []
            if archivos_pdf:
                pendientes = _pdfs_pendientes_rs(archivos_pdf)
                st.caption(f"{len(archivos_pdf)} archivo(s) cargados — {len(pendientes)} pendiente(s) por leer.")

            c_l1, c_l2 = st.columns([3, 1])
            with c_l1:
                leer_ahora = st.button("📖 Cargar y leer documentos", key="rs_btn_leer", type="primary",
                                       use_container_width=True, disabled=not pendientes)
            with c_l2:
                if st.button("🗑️ Quitar todos", key="rs_btn_quitar_docs", use_container_width=True):
                    st.session_state["rs_docs"] = []
                    st.session_state["rs_docs_firmas"] = []
                    st.rerun()

            if leer_ahora and pendientes:
                barra = st.progress(0.0)
                msg = st.empty()
                _leer_pdfs_rs(pendientes, barra, msg)
                msg.empty()
                st.rerun()

            docs_rs = st.session_state["rs_docs"]
            if docs_rs:
                st.markdown(f"**Documentos leídos ({len(docs_rs)})** — si algún archivo quedó con el registro equivocado o vacío, corrígelo en la columna *Registro*:")
                tabla_docs = pd.DataFrame([{
                    "Archivo": d["archivo"], "Tipo": d["tipo"],
                    "Registro": ("INVIMA " + d["clave"]) if d.get("clave") else "",
                    "Expediente": d.get("expediente", ""), "Resolución": d.get("resolucion_no", ""),
                    "Fecha": d.get("fecha_resolucion", ""), "Referencias": len(d["referencias"]),
                    "Formato": d.get("formato", ""), "Avisos": " | ".join(d.get("advertencias", [])),
                } for d in docs_rs])
                editada = st.data_editor(
                    tabla_docs, use_container_width=True, hide_index=True, key=f"rs_editor_docs_{len(docs_rs)}",
                    disabled=[c for c in tabla_docs.columns if c != "Registro"],
                )
                for d, nuevo in zip(docs_rs, editada["Registro"].tolist()):
                    c_nuevo, _r = _parsear_registro_sanitario(nuevo)
                    d["clave"] = c_nuevo

                # Cobertura: registros de la lista sin ningún documento
                claves_con_doc = {d["clave"] for d in docs_rs if d.get("clave")}
                faltan = []
                for _, f in st.session_state["rs_lista"].iterrows():
                    c, _r = _parsear_registro_sanitario(f.get("Registro_Sanitario", ""))
                    if c and c not in claves_con_doc:
                        faltan.append({"Cliente": f.get("Cliente", ""), "Registro": "INVIMA " + c})
                no_listados = sorted({"INVIMA " + c for c in claves_con_doc} - {
                    "INVIMA " + _parsear_registro_sanitario(x)[0]
                    for x in st.session_state["rs_lista"]["Registro_Sanitario"].tolist() if _parsear_registro_sanitario(x)[0]
                })
                if faltan:
                    st.warning(
                        f"{len(faltan)} registro(s) de tu lista todavía no tienen documentos. Sube sus resoluciones o, si no las tienes, "
                        "la consulta en línea."
                    )
                    st.dataframe(pd.DataFrame(faltan), use_container_width=True, hide_index=True)
                if no_listados:
                    st.info("Estos registros tienen documentos pero no están en tu lista del módulo 1 (se incluirán igual en el consolidado): " + ", ".join(no_listados))
            else:
                st.info("Aún no has cargado documentos.")

        # ═════════════ MÓDULO 3: CONSOLIDADO ═════════════
        with tab_cons:
            st.markdown(
                "Aquí se arma el **listado de referencias amparadas por cada registro sanitario**: una hoja consolidada con "
                "todos los registros y una hoja adicional por cada archivo leído. No requiere IA: solo junta lo que ya se leyó en el módulo 2."
            )
            if not st.session_state["rs_docs"] and st.session_state["rs_lista"].empty:
                st.info("Primero agrega registros (módulo 1) y sube documentos (módulo 2).")
            else:
                if st.button("🧩 Construir consolidado", key="rs_btn_consolidar", type="primary", use_container_width=True):
                    df_cons, df_ctl, hojas_arch = construir_consolidado_referencias(
                        st.session_state["rs_lista"], st.session_state["rs_docs"], st.session_state.get("rs_resultado")
                    )
                    st.session_state["rs_consolidado"] = (df_cons, df_ctl, hojas_arch)
                    st.session_state["rs_consolidado_fecha"] = datetime.datetime.now().strftime("%Y%m%d_%H%M")
                    registrar_log(st.session_state["usuario_activo_real"], "Consolidado de referencias por registro sanitario", len(df_cons))

            if st.session_state.get("rs_consolidado"):
                df_cons, df_ctl, hojas_arch = st.session_state["rs_consolidado"]
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Registros", len(df_ctl))
                m2.metric("Con consulta en línea", int((df_ctl["Consulta_en_linea"] == "Sí").sum()) if not df_ctl.empty else 0)
                m3.metric("Sin documentos", int((df_ctl["Documentos"] == 0).sum()) if not df_ctl.empty else 0)
                m4.metric("Referencias", len(df_cons))

                st.markdown("**Control por registro**")
                st.dataframe(df_ctl, use_container_width=True, hide_index=True)

                st.markdown("**Referencias consolidadas**")
                opciones_reg = ["Todos"] + sorted(df_cons["Registro_Sanitario"].dropna().unique().tolist())
                sel_reg = st.selectbox("Ver registro", opciones_reg, key="rs_sel_registro_cons")
                st.dataframe(df_cons if sel_reg == "Todos" else df_cons[df_cons["Registro_Sanitario"] == sel_reg],
                             use_container_width=True, hide_index=True)

                hojas_excel = {"Consolidado": df_cons, "Control": df_ctl}
                for nombre_h, df_h in hojas_arch.items():
                    hojas_excel[nombre_h] = df_h
                st.download_button(
                    "📥 Descargar consolidado en Excel",
                    data=_excel_validacion_rs(hojas_excel),
                    file_name=f"consolidado_referencias_{st.session_state.get('rs_consolidado_fecha', '')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="rs_dl_consolidado", use_container_width=True
                )
                st.caption(
                    "Cómo leer la columna *Amparo*: ✅ aparece en la consulta en línea (estado vigente); ⚠️ está en alguna resolución "
                    "pero no en la consulta actual (posible exclusión por una modificación); 📄 solo hay resoluciones y conviene "
                    "verificar modificaciones posteriores. Las referencias marcadas “(revisar)” en *Formato_Origen* fueron separadas "
                    "con IA a partir de texto corrido y vale la pena revisarlas."
                )

            # ── Validar la tabla / libro cargado contra los documentos ──
            if not st.session_state["rs_lista"].empty:
                st.divider()
                st.markdown("#### ✔️ Validar la tabla contra los documentos")
                st.caption(
                    "Compara lo que está en la tabla del módulo 1 (o en el libro que cargaste) con las resoluciones, la consulta en línea "
                    "y el listado abierto del INVIMA: expediente, riesgo, rol, producto, fabricante, país y marcas. Si cargaste un libro con la hoja "
                    "“DATOS DE LAS REFERENCIAS”, también revisa cada referencia contra lo amparado."
                )
                refs_libro = st.session_state.get("rs_refs_libro")
                if refs_libro is not None and not refs_libro.empty:
                    st.caption(f"📚 Referencias leídas del libro cargado: {len(refs_libro)}")
                if st.button("✔️ Validar ahora", key="rs_btn_validar_tabla", type="primary", use_container_width=True):
                    msg_val = st.empty()
                    try:
                        with st.spinner("Comparando…"):
                            df_c, df_r, av = validar_tabla_contra_documentos(
                                st.session_state["rs_lista"], st.session_state["rs_docs"], refs_libro,
                                avisar=lambda m: msg_val.caption(m)
                            )
                        msg_val.empty()
                        st.session_state["rs_validacion_tabla"] = (df_c, df_r, av)
                        st.session_state["rs_validacion_tabla_fecha"] = datetime.datetime.now().strftime("%Y%m%d_%H%M")
                        registrar_log(st.session_state["usuario_activo_real"], "Validación de tabla contra documentos", len(df_c))
                    except Exception as e:
                        msg_val.empty()
                        st.error(f"No se pudo validar: {e}")

                if st.session_state.get("rs_validacion_tabla"):
                    df_c, df_r, av = st.session_state["rs_validacion_tabla"]
                    for a in av:
                        st.warning(a)
                    solo_dif = st.checkbox("Mostrar solo diferencias y faltantes", value=True, key="rs_val_solo_dif")
                    if not df_c.empty:
                        res_col = df_c["Resultado"].astype(str)
                        v1, v2, v3, v4 = st.columns(4)
                        v1.metric("✅ Coinciden", int(res_col.str.startswith("✅").sum()))
                        v2.metric("⚠️ Difieren", int(res_col.str.startswith("⚠️").sum()))
                        v3.metric("❌ Faltan", int(res_col.str.startswith("❌").sum()))
                        v4.metric("➖/⚪ Sin dato", int(res_col.str.startswith(("➖", "⚪")).sum()))
                        st.dataframe(df_c[~res_col.str.startswith("✅")] if solo_dif else df_c,
                                     use_container_width=True, hide_index=True)
                    if not df_r.empty:
                        st.markdown("**Referencias del libro vs. documentos**")
                        res_r = df_r["Resultado"].astype(str)
                        st.dataframe(df_r[~res_r.str.startswith("✅")] if solo_dif else df_r,
                                     use_container_width=True, hide_index=True)
                    hojas_val = {"Campos": df_c}
                    if not df_r.empty:
                        hojas_val["Referencias"] = df_r
                    if not df_c.empty:
                        st.download_button(
                            "📥 Descargar validación en Excel",
                            data=_excel_validacion_rs(hojas_val),
                            file_name=f"validacion_tabla_{st.session_state.get('rs_validacion_tabla_fecha', '')}.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            key="rs_dl_validacion_tabla", use_container_width=True
                        )

        # ═════════════ BUSCAR POR TITULAR ═════════════
        with tab_port:
            st.markdown(
                "Escribe una palabra distintiva del nombre de cada cliente tal como aparece como **titular** (una por línea, mínimo "
                "3 letras; ej. *TECNITRAUMA*). Trae **todos** los registros que ese cliente tiene a su nombre, y puedes pasarlos a la "
                "lista del módulo 1. Útil para armar el inventario de los clientes (por ejemplo, para la Circular 23 de 2026)."
            )
            archivo_tit = st.file_uploader("…o sube un Excel con una columna de clientes/titulares", type=["xlsx", "xls", "csv"], key="rs_archivo_tit")
            texto_tit = st.text_area("Titulares a buscar (uno por línea):", height=100, key="rs_texto_tit", placeholder="TECNITRAUMA\nOSTEOAMERICA")
            solo_vig = st.checkbox("Mostrar solo registros vigentes", value=False, key="rs_solo_vigentes")

            if st.button("🏢 Buscar portafolio", key="rs_btn_portafolio", type="primary", use_container_width=True):
                palabras = [l.strip() for l in texto_tit.splitlines() if l.strip()]
                if archivo_tit is not None:
                    try:
                        if archivo_tit.name.lower().endswith(".csv"):
                            df_t = pd.read_csv(archivo_tit, dtype=str, keep_default_na=False, sep=None, engine="python")
                        else:
                            df_t = pd.read_excel(archivo_tit, dtype=str, keep_default_na=False)
                        col_t = _detectar_columna_rs(df_t, ("titular", "cliente", "empresa", "razon", "nombre")) or df_t.columns[0]
                        palabras += [str(v).strip() for v in df_t[col_t].tolist() if str(v).strip()]
                    except Exception as e:
                        st.error(f"No pude leer el archivo: {e}")
                palabras = list(dict.fromkeys(palabras))
                if not palabras:
                    st.warning("Escribe o sube al menos un titular.")
                else:
                    barra_msg2 = st.empty()
                    try:
                        with st.spinner(f"Buscando {len(palabras)} titular(es)…"):
                            filas_p, titulares_p = buscar_portafolio_por_titular(
                                palabras, solo_vig, int(st.session_state.get("rs_umbral_urgente", 90)),
                                int(st.session_state.get("rs_umbral_proximo", 180)),
                                avisar=lambda m: barra_msg2.caption(m)
                            )
                        barra_msg2.empty()
                        st.session_state["rs_portafolio"] = pd.DataFrame(filas_p, columns=COLUMNAS_PORTAFOLIO_RS)
                        st.session_state["rs_titulares"] = pd.DataFrame(titulares_p, columns=["Busqueda", "Titular_INVIMA", "Registros", "Vigentes"])
                        registrar_log(st.session_state["usuario_activo_real"], f"Portafolio por titular ({len(palabras)} búsquedas)", len(filas_p))
                    except Exception as e:
                        barra_msg2.empty()
                        st.error(f"No se pudo completar la búsqueda: {e}")

            df_port = st.session_state.get("rs_portafolio")
            df_tits = st.session_state.get("rs_titulares")
            if df_port is not None and df_tits is not None:
                st.markdown("---")
                st.markdown("**Titulares encontrados** (confirma que son las empresas correctas; una palabra puede traer razones sociales parecidas):")
                st.dataframe(df_tits, use_container_width=True, hide_index=True)
                st.markdown(f"**Registros ({len(df_port)}):**")
                st.dataframe(df_port, use_container_width=True, hide_index=True)
                if not df_port.empty:
                    if st.button("➕ Pasar estos registros a mi lista (módulo 1)", key="rs_btn_pasar_lista", use_container_width=True):
                        n_ag = _agregar_a_lista_rs([
                            {"Cliente": r["Busqueda"], "Registro_Sanitario": r["Registro_INVIMA"], "Expediente": r["Expediente"]}
                            for _, r in df_port.iterrows()
                        ])
                        st.success(f"Se agregaron {n_ag} registro(s) a la lista del módulo 1.")
                    resumen_port = (
                        df_port.groupby(["Titular_INVIMA", "Nivel_Riesgo"]).size()
                        .reset_index(name="Registros").sort_values(["Titular_INVIMA", "Nivel_Riesgo"])
                    )
                    st.download_button(
                        "📥 Descargar portafolio en Excel",
                        data=_excel_validacion_rs({
                            "Portafolio": df_port, "Titulares encontrados": df_tits, "Resumen por riesgo": resumen_port,
                        }),
                        file_name=f"portafolio_titulares_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        key="rs_dl_portafolio", use_container_width=True
                    )

        with tab_cod:
            try:
                import nexus_ui as _nxui
                _nxui.render_tab_codigos({
                    "bytes_plantilla": _bytes_plantilla_estandar_semantico,
                    "extraer_texto_pdf": _extraer_texto_pdf,
                    "texto_confiable": _texto_pdf_es_confiable,
                    "buscar_en_documento": _buscar_codigos_udi_en_documento,
                    "eudamed_fn": _eudamed_para_codigos,
                    "registrar_log": registrar_log,
                    "usuario": st.session_state.get("usuario_activo_real", ""),
                })
            except ImportError as _e_nx:
                st.error("Falta subir a GitHub, junto a app.py, los archivos nexus_codigos.py, nexus_semantico.py, "
                         f"nexus_dossier.py y nexus_ui.py. Detalle: {_e_nx}")

    # ==========================================================
    # VISTA 4: PANEL ADMIN
    # ==========================================================
    elif st.session_state["seccion_activa"] == "Admin":
        if not es_admin:
            st.error("🔒 Acceso denegado."); st.stop()

        st.markdown("<h3 style='color:#991b1b;'>👥 Panel de Administración de Usuarios</h3>", unsafe_allow_html=True)
        st.markdown("<p style='color:#475569;'>Gestión completa de cuentas de acceso a la plataforma.</p>", unsafe_allow_html=True)

        col_lista, col_agregar = st.columns([1.4, 1])

        with col_lista:
            st.markdown('<div class="admin-card"><span class="admin-card-title">📋 Lista de Usuarios Registrados</span>', unsafe_allow_html=True)
            mostrar_pwds = st.checkbox("👁 Mostrar contraseñas", key="chk_mostrar_pwds")
            with st.spinner("Cargando usuarios..."):
                datos_usuarios, _ = obtener_usuarios()
            if datos_usuarios:
                filas = ""
                for u in datos_usuarios:
                    nom_usr    = str(u.get('usuario', '')).strip()
                    pwd_usr    = str(u.get('contraseña', '')).strip()
                    nombre_usr = str(u.get('nombre', '')).strip() or "—"
                    fecha_usr  = str(u.get('fecha_nacimiento', '')).strip() or "—"
                    rol        = "🔴 Admin" if nom_usr.lower() == ADMIN_USER.lower() else "🟢 Usuario"
                    pwd_mostrar = pwd_usr if mostrar_pwds else "•" * max(len(pwd_usr), 4)
                    filas += (
                        f"<tr><td>{nom_usr}</td><td>{pwd_mostrar}</td>"
                        f"<td>{nombre_usr}</td><td>{fecha_usr}</td><td>{rol}</td></tr>"
                    )
                st.markdown(
                    f'<table class="tabla-usr"><thead><tr>'
                    f'<th>Usuario</th><th>Contraseña</th><th>Nombre</th><th>Fecha Nac.</th><th>Rol</th>'
                    f'</tr></thead><tbody>{filas}</tbody></table>'
                    f'<p class="meta-txt">Total: {len(datos_usuarios)} usuario(s)</p>',
                    unsafe_allow_html=True
                )
            else:
                st.info("No se encontraron usuarios.")
            st.markdown('</div>', unsafe_allow_html=True)

        with col_agregar:
            st.markdown('<div class="admin-card"><span class="admin-card-title">➕ Agregar Nuevo Usuario</span>', unsafe_allow_html=True)
            nuevo_usr            = st.text_input("Nombre de usuario",            key="nu",        placeholder="Ej: usuario_nuevo")
            nuevo_nombre_cuenta  = st.text_input("Nombre completo (opcional)",   key="nu_nombre", placeholder="Ej: Juan Pérez")
            nuevo_pwd            = st.text_input("Contraseña",       type="password", key="np",   placeholder="Contraseña segura")
            nuevo_pwd2           = st.text_input("Confirmar contraseña", type="password", key="np2", placeholder="Repita la contraseña")
            if st.button("✅ Crear Usuario", key="btn_crear", use_container_width=True):
                if not nuevo_usr or not nuevo_pwd: st.warning("Complete todos los campos.")
                elif nuevo_pwd != nuevo_pwd2: st.error("Las contraseñas no coinciden.")
                elif len(nuevo_pwd) < 4: st.warning("Mínimo 4 caracteres.")
                else:
                    ok, msg = agregar_usuario(nuevo_usr, nuevo_pwd, nombre=nuevo_nombre_cuenta)
                    if ok:
                        st.success(f"✔ {msg}")
                        registrar_log(usuario_sesion, f"[ADMIN] Creó: {nuevo_usr}", "-")
                        time.sleep(0.5); st.rerun()
                    else:
                        st.error(f"❌ {msg}")
            st.markdown('</div>', unsafe_allow_html=True)

        col_elim, col_pwd = st.columns(2)

        with col_elim:
            st.markdown('<div class="admin-card"><span class="admin-card-title">🗑️ Eliminar Usuario</span>', unsafe_allow_html=True)
            no_admin = [
                str(u.get('usuario','')).strip()
                for u in datos_usuarios
                if str(u.get('usuario','')).strip().lower() != ADMIN_USER.lower()
            ] if datos_usuarios else []
            if no_admin:
                usr_elim = st.selectbox("Seleccionar usuario", no_admin, key="sel_e")
                confirmar = st.checkbox(f"Confirmo eliminar a **{usr_elim}**", key="chk_e")
                if st.button("🗑️ Eliminar Usuario", key="btn_e", use_container_width=True):
                    if not confirmar: st.warning("Marque la casilla de confirmación.")
                    else:
                        ok, msg = eliminar_usuario(usr_elim)
                        if ok:
                            st.success(f"✔ {msg}")
                            registrar_log(usuario_sesion, f"[ADMIN] Eliminó: {usr_elim}", "-")
                            time.sleep(0.5); st.rerun()
                        else:
                            st.error(f"❌ {msg}")
            else:
                st.info("No hay usuarios para eliminar.")
            st.markdown('</div>', unsafe_allow_html=True)

        with col_pwd:
            st.markdown('<div class="admin-card"><span class="admin-card-title">✏️ Editar Usuario (nombre, fecha y/o contraseña)</span>', unsafe_allow_html=True)
            todos = [str(u.get('usuario','')).strip() for u in datos_usuarios] if datos_usuarios else []
            if todos:
                usr_editar   = st.selectbox("Seleccionar usuario", todos, key="sel_p")
                perfil_sel   = next((u for u in datos_usuarios if str(u.get('usuario','')).strip() == usr_editar), {})
                nombre_edit  = st.text_input("Nombre completo", value=str(perfil_sel.get('nombre','')), key="edit_nombre")
                fecha_edit_actual = parsear_fecha(perfil_sel.get('fecha_nacimiento',''))
                fecha_edit = st.date_input(
                    "Fecha de nacimiento",
                    value=fecha_edit_actual if fecha_edit_actual else datetime.date(2000, 1, 1),
                    min_value=datetime.date(1920, 1, 1),
                    max_value=datetime.date.today(),
                    key="edit_fecha"
                )
                npwd1 = st.text_input("Nueva contraseña (opcional)", type="password", key="np1", placeholder="Dejar en blanco para no cambiar")
                npwd2 = st.text_input("Confirmar contraseña",        type="password", key="np2b", placeholder="Repita la nueva contraseña")
                if st.button("💾 Guardar Cambios del Usuario", key="btn_p", use_container_width=True):
                    if npwd1 and npwd1 != npwd2:
                        st.error("Las contraseñas no coinciden.")
                    elif npwd1 and len(npwd1) < 4:
                        st.warning("Mínimo 4 caracteres.")
                    else:
                        ok, msg = actualizar_perfil(
                            usr_editar,
                            nuevo_nombre=nombre_edit,
                            nueva_fecha=fecha_edit.strftime("%Y-%m-%d"),
                            nueva_password=npwd1 if npwd1 else None
                        )
                        if ok:
                            st.success(f"✔ {msg}")
                            registrar_log(usuario_sesion, f"[ADMIN] Editó usuario: {usr_editar}", "-")
                            time.sleep(0.5); st.rerun()
                        else:
                            st.error(f"❌ {msg}")
            else:
                st.info("No hay usuarios disponibles.")
            st.markdown('</div>', unsafe_allow_html=True)

        st.markdown("<hr style='margin:32px 0;'>", unsafe_allow_html=True)
        st.markdown("<h4 style='color:#991b1b;'>🗑 Control de Resultados Guardados (solo Admin)</h4>", unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;'>Las pestañas de resultados (AccessGudid, Eudamed) y el historial de "
            "Logs se borran solos a las 72 horas. Desde aquí, como administrador, puedes borrar lo que "
            "quieras antes de eso.</p>", unsafe_allow_html=True
        )

        with st.spinner("Cargando registro de pestañas de resultados..."):
            try:
                hoja_registro_admin = _obtener_o_crear_hoja(NOMBRE_HOJA_REGISTRO_PESTANAS, ENCABEZADOS_REGISTRO_PESTANAS)
                registros_admin = hoja_registro_admin.get_all_records()
            except Exception as e:
                registros_admin = []
                st.error(f"No se pudo cargar el registro: {e}")

        if registros_admin:
            df_registro_admin = pd.DataFrame(registros_admin)
            st.dataframe(df_registro_admin, use_container_width=True, hide_index=True)

            col_borrar_una, col_borrar_todas = st.columns([2, 1])
            with col_borrar_una:
                pestana_a_borrar = st.selectbox(
                    "Borrar una pestaña específica ahora",
                    [r["NombrePestaña"] for r in registros_admin],
                    key="select_pestana_borrar_admin"
                )
                if st.button("🗑 Borrar esta pestaña", key="btn_borrar_pestana_admin"):
                    try:
                        client_admin = get_gspread_client()
                        doc_admin = client_admin.open_by_key(SHEET_ID)
                        try:
                            doc_admin.del_worksheet(doc_admin.worksheet(pestana_a_borrar))
                        except Exception:
                            pass  # puede que ya no exista la pestaña en sí
                        registros_restantes = [r for r in registros_admin if r["NombrePestaña"] != pestana_a_borrar]
                        hoja_registro_admin.clear()
                        hoja_registro_admin.append_row(ENCABEZADOS_REGISTRO_PESTANAS, value_input_option='RAW')
                        if registros_restantes:
                            hoja_registro_admin.append_rows(
                                [[r.get(c, "") for c in ENCABEZADOS_REGISTRO_PESTANAS] for r in registros_restantes],
                                value_input_option='RAW'
                            )
                        registrar_log(usuario_sesion, f"[ADMIN] Borró pestaña de resultados: {pestana_a_borrar}", "-")
                        st.success(f"✔ Pestaña '{pestana_a_borrar}' eliminada.")
                        time.sleep(0.5); st.rerun()
                    except Exception as e:
                        st.error(f"❌ No se pudo borrar: {e}")

            with col_borrar_todas:
                st.markdown("<br>", unsafe_allow_html=True)
                confirmar_borrar_todo = st.checkbox("Confirmo borrar TODO", key="chk_confirmar_borrar_todo_admin")
                if st.button(
                    "🗑 Borrar TODAS las pestañas de resultados", key="btn_borrar_todas_admin",
                    disabled=not confirmar_borrar_todo, use_container_width=True
                ):
                    try:
                        client_admin = get_gspread_client()
                        doc_admin = client_admin.open_by_key(SHEET_ID)
                        for r in registros_admin:
                            try:
                                doc_admin.del_worksheet(doc_admin.worksheet(r["NombrePestaña"]))
                            except Exception:
                                pass
                        hoja_registro_admin.clear()
                        hoja_registro_admin.append_row(ENCABEZADOS_REGISTRO_PESTANAS, value_input_option='RAW')
                        registrar_log(usuario_sesion, "[ADMIN] Borró TODAS las pestañas de resultados", len(registros_admin))
                        st.success("✔ Todas las pestañas de resultados fueron eliminadas.")
                        time.sleep(0.5); st.rerun()
                    except Exception as e:
                        st.error(f"❌ No se pudo borrar todo: {e}")
        else:
            st.info("No hay pestañas de resultados registradas por ahora.")

        st.markdown("<br>", unsafe_allow_html=True)
        confirmar_borrar_logs = st.checkbox("Confirmo vaciar el historial de Logs", key="chk_confirmar_borrar_logs_admin")
        if st.button(
            "🗑 Vaciar historial de Logs (todo, sin esperar las 72h)", key="btn_borrar_logs_admin",
            disabled=not confirmar_borrar_logs
        ):
            try:
                hoja_logs_admin = _obtener_o_crear_hoja("Logs", ["Fecha", "Usuario", "Búsqueda", "Resultados"])
                hoja_logs_admin.clear()
                hoja_logs_admin.append_row(["Fecha", "Usuario", "Búsqueda", "Resultados"], value_input_option='RAW')
                hoja_logs_admin.append_row(
                    [datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), usuario_sesion,
                     "[ADMIN] Vació el historial de Logs", "-"],
                    value_input_option='RAW'
                )
                st.success("✔ Historial de Logs vaciado.")
                time.sleep(0.5); st.rerun()
            except Exception as e:
                st.error(f"❌ No se pudo vaciar: {e}")

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown('<div class="admin-card"><span class="admin-card-title">🔓 Candado de Eudamed (Extracción Masiva)</span>', unsafe_allow_html=True)
        st.markdown(
            "<p style='color:#475569;'>Solo un usuario puede correr una extracción de Eudamed a la vez. "
            "Si una corrida se corta a la mitad (ej: error de red, sesión cerrada a la fuerza), el candado "
            f"puede quedar 'pegado' hasta {LIMITE_MINUTOS_LOCK_EUDAMED} minutos, que es cuando se libera solo. "
            "Si necesitas desbloquear antes de eso, usa el botón de abajo.</p>",
            unsafe_allow_html=True
        )
        try:
            en_uso_admin, usuario_en_uso_admin, hora_inicio_admin = _obtener_estado_eudamed()
        except Exception:
            en_uso_admin, usuario_en_uso_admin, hora_inicio_admin = False, None, None

        if en_uso_admin:
            minutos_admin = (datetime.datetime.now() - hora_inicio_admin).total_seconds() / 60 if hora_inicio_admin else None
            texto_minutos = f"~{int(minutos_admin)} min" if minutos_admin is not None else "tiempo desconocido"
            st.warning(f"🔴 Eudamed está marcado como en uso por **{usuario_en_uso_admin or 'desconocido'}** (empezó hace {texto_minutos}).")
            if st.button("🔓 Forzar liberación del candado ahora", key="btn_forzar_desbloqueo_eudamed"):
                try:
                    _marcar_estado_eudamed(False)
                    registrar_log(usuario_sesion, f"[ADMIN] Forzó liberación del candado de Eudamed (estaba en uso por: {usuario_en_uso_admin or 'desconocido'})", "-")
                    st.success("✔ Candado liberado. Ya puedes iniciar una nueva extracción de Eudamed.")
                    time.sleep(0.5); st.rerun()
                except Exception as e:
                    st.error(f"❌ No se pudo liberar el candado: {e}")
        else:
            st.success("🟢 Eudamed está libre — nadie tiene una extracción marcada como en curso ahora mismo.")
        st.markdown('</div>', unsafe_allow_html=True)

    # ==========================================================
    # FOOTER
    # ==========================================================
    st.markdown("""
        <div class="footer-box">
            <div class="footer-links">
                <a href="#">Políticas de privacidad</a>
                <a href="#">Tratamiento de datos</a>
                <a href="#">Mesa de Ayuda</a>
            </div>
            <p>v 1.7.0 © Invima 2026. Todos los derechos reservados.</p>
        </div>""", unsafe_allow_html=True)

# -*- coding: utf-8 -*-
"""
nexus_espacio_ui.py — el trámite en una carpeta del PC (modo PC) para la pantalla «📁 Creación de Dossier».

    activo()                       ¿la app corre en un PC con acceso a las carpetas? (solo si se pidió: ver nexus_espacio.modo_pc)
    panel(ctx, S, reiniciar)       arriba de la pantalla: elegir el trámite (NEXUSCORE → espacio → cliente → año → trámite) o, si ya hay uno abierto, su barra.
                                   Devuelve True cuando hay un trámite abierto y la guía puede seguir.
    cierre(ctx, S, deseados)       al final de cada vuelta: «en uso», organizar DOSSIER con los nombres de Tree y guardar lo que cambió.

Aquí no hay reglas de documentos: eso es nexus_someter (el motor) y nexus_espacio (la carpeta). Esto solo dibuja y llama.
"""
from __future__ import annotations

VERSION = "1.0"

import hashlib
import os
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Callable, Dict, List, Optional

import streamlit as st

import nexus_espacio as ne

LATIDO_S = int(os.environ.get("NEXUSCORE_LATIDO_S", "120"))   # cada cuánto se renueva «en uso» (el aviso vence a los 30 minutos sin señales)
ESCANEO_S = 20                                           # cada cuánto se busca lo nuevo en la carpeta, sin que la persona lo pida
ETIQUETA_ESPACIO = {"REGISTROS": "📋 Registros", "ESTANDAR": "📐 Estándar"}
ELIGE = "— elige —"
CLIENTE_NUEVO = "➕ Cliente nuevo…"
TRAMITE_NUEVO = "➕ Trámite nuevo…"


def _secretos():
    try:
        return st.secrets
    except Exception:                                    # noqa: BLE001  (sin secrets.toml Streamlit lanza un error al leerlo)
        return None


def activo() -> bool:
    return ne.modo_pc(_secretos())


def _sesion() -> str:
    ss = st.session_state
    if "nue_sesion" not in ss:
        ss["nue_sesion"] = uuid.uuid4().hex
    return ss["nue_sesion"]


def _hace(ts) -> str:
    try:
        m = max(int((time.time() - float(ts)) // 60), 0)
    except (TypeError, ValueError):
        return ""
    if m < 1:
        return "hace un momento"
    if m < 60:
        return f"hace {m} min"
    return f"hace {m // 60} h {m % 60} min"


# =============================================================================================
#  Abrir y cerrar un trámite
# =============================================================================================
def _abrir(ctx: dict, t: "ne.Tramite", reiniciar: Callable[[], dict], forzar: bool = False) -> bool:
    ss = st.session_state
    usuario = str(ctx.get("usuario") or "")
    libre, de = ne.tomar_bloqueo(t, usuario, _sesion(), forzar=forzar, reemplazar_propio=True)
    if not libre:
        ss["nue_conflicto"] = {"ruta": str(t.ruta), "de": de}
        return False
    ss.pop("nue_conflicto", None)
    ss.pop("nue_error", None)
    S = reiniciar()
    try:
        avisos = ne.abrir_en_sesion(S, t)
    except ne.ErrorEspacio as ex:
        ne.soltar_bloqueo(t, _sesion())
        reiniciar()
        ss["nue_error"] = str(ex)
        return False
    S["_avisos_apertura"] = avisos
    S["_carpeta"]["latido"] = time.time()
    ne.anotar(S["_carpeta"]["estado"], "Trámite abierto", usuario)
    ne.guardar_config(ultimo=str(t.ruta))
    return True


def cerrar(ctx: dict, S: dict, reiniciar: Callable[[], dict]) -> None:
    """Guarda lo último, suelta el «en uso» y vuelve al selector."""
    c = S.get("_carpeta")
    if c:
        try:
            if not c.get("perdido"):
                ne.guardar_sesion(S)
        except OSError:
            pass
        ne.soltar_bloqueo(c["tramite"], _sesion())
    reiniciar()


# =============================================================================================
#  El selector: NEXUSCORE → espacio → cliente → año → trámite
# =============================================================================================
def _pedir_raiz() -> Optional[str]:
    """La carpeta NEXUSCORE de este equipo: si no está configurada, la pide (y la crea si falta). Devuelve su ruta, o None si todavía no hay."""
    raiz = ne.raiz_guardada(_secretos())
    if raiz and ne.es_raiz(raiz):
        return raiz
    st.info("Primero dime dónde está la carpeta **NEXUSCORE** de este equipo (si no existe, la creo con sus dos carpetas: REGISTROS y ESTANDAR). "
            "Si la compartes por Drive, elige la que ven todos.")
    ruta = st.text_input("Ruta de la carpeta NEXUSCORE", value=raiz, key="nue_raiz_txt", placeholder=r"Por ejemplo: G:\Mi unidad\NEXUSCORE")
    if st.button("✅ Usar esta carpeta", key="nue_raiz_ok", type="primary", disabled=not ruta.strip()):
        try:
            p = ne.preparar_raiz(ruta)
        except ne.ErrorEspacio as ex:
            st.error(str(ex))
            return None
        ne.guardar_config(raiz=str(p))
        st.rerun()
    return None


def _conflicto(ctx: dict, reiniciar: Callable[[], dict]) -> None:
    ss = st.session_state
    cf = ss.get("nue_conflicto")
    if not cf:
        return
    de = cf.get("de") or {}
    st.warning(f"🔒 **{de.get('usuario', 'Alguien')}** tiene abierto este trámite" + (f" en «{de['equipo']}»" if de.get("equipo") else "") + f" ({_hace(de.get('latido'))}). "
               "Si abres el mismo trámite a la vez, lo que guarde uno puede pisar lo del otro. Si fue un cierre sin salir (el aviso se apaga solo a los 30 minutos), ábrelo igualmente.")
    c1, c2 = st.columns(2)
    if c1.button("Abrirlo igualmente", key="nue_forzar", use_container_width=True):
        try:
            t = ne.abrir_carpeta(cf["ruta"])
        except ne.ErrorEspacio as ex:
            ss.pop("nue_conflicto", None)
            st.error(str(ex))
            return
        _abrir(ctx, t, reiniciar, forzar=True)
        st.rerun()                                              # abierto, o con un error que se muestra arriba
    if c2.button("Cancelar", key="nue_cancelar", use_container_width=True):
        ss.pop("nue_conflicto", None)
        st.rerun()


def selector(ctx: dict, reiniciar: Callable[[], dict]) -> None:
    ss = st.session_state
    st.markdown("##### 📂 ¿Con qué trámite trabajamos?")
    st.caption("Todo lo del trámite queda en su carpeta (NEXUSCORE → Registros o Estándar → cliente → año → trámite): lo que te envían, el DOSSIER y SOMETER. "
               "La próxima vez que lo abras, sigue donde lo dejaste.")
    if ss.get("nue_error"):
        st.error(ss["nue_error"])
    _conflicto(ctx, reiniciar)
    raiz = _pedir_raiz()
    if not raiz:
        return
    ultimo = str(ne.leer_config().get("ultimo", "") or "")
    if ultimo and ne.existe_carpeta(ultimo) and not ss.get("nue_conflicto"):
        if st.button(f"↩️ Seguir con el último: {Path(ultimo).name}", key="nue_ultimo", use_container_width=True, help=ultimo):
            try:
                tu = ne.abrir_carpeta(ultimo)
            except ne.ErrorEspacio as ex:
                st.error(str(ex))
                return
            _abrir(ctx, tu, reiniciar)
            st.rerun()                                          # abierto, o con el aviso de «en uso» que se muestra arriba
    espacio = st.radio("¿Dónde está?", list(ne.ESPACIOS), format_func=ETIQUETA_ESPACIO.get, horizontal=True, key="nue_espacio",
                       help="Registros y Estándar van en carpetas separadas para que no se confundan.")
    clientes = ne.listar_clientes(raiz, espacio)
    cliente_op = st.selectbox("Cliente", [ELIGE] + clientes + [CLIENTE_NUEVO], key=f"nue_cliente_{espacio}")
    cliente = ""
    if cliente_op == CLIENTE_NUEVO:
        cliente = st.text_input("Nombre del cliente", key=f"nue_cliente_nuevo_{espacio}").strip()
    elif cliente_op != ELIGE:
        cliente = cliente_op
    existente = cliente_op not in (ELIGE, CLIENTE_NUEVO)
    anios = ne.listar_anios(raiz, espacio, cliente) if existente else []
    hoy = date.today().year
    anio = st.selectbox("Año", sorted({str(hoy), str(hoy - 1), *anios}, reverse=True), key=f"nue_anio_{espacio}")
    tramites = ne.listar_tramites(raiz, espacio, cliente, anio) if existente else []
    tramite_op = st.selectbox("Trámite", [ELIGE] + tramites + [TRAMITE_NUEVO], key=f"nue_tramite_{espacio}_{cliente_op}_{anio}")
    tipo = nombre = ""
    if tramite_op == TRAMITE_NUEVO:
        c1, c2 = st.columns([1, 2])
        tipo = c1.selectbox("Tipo", list(ne.TIPOS_TRAMITE[espacio]), key=f"nue_tipo_{espacio}")
        nombre = c2.text_input("Nombre del trámite (el producto o equipo)", key=f"nue_nombre_{espacio}", placeholder="Por ejemplo: EQUIPO EJEMPLO").strip()
    listo = bool(cliente) and (tramite_op not in (ELIGE, TRAMITE_NUEVO) or (tramite_op == TRAMITE_NUEVO and bool(nombre)))
    if st.button("📂 Abrir el trámite", type="primary", key="nue_abrir", disabled=not listo, use_container_width=True):
        try:
            if tramite_op == TRAMITE_NUEVO:
                t = ne.crear_tramite(raiz, espacio, cliente, anio, tipo, nombre)
            else:
                t = ne.abrir_carpeta(Path(raiz) / espacio / cliente / anio / tramite_op)
        except ne.ErrorEspacio as ex:
            st.error(str(ex))
            return
        except OSError as ex:
            st.error(f"No pude crear o abrir la carpeta: {ex}")
            return
        _abrir(ctx, t, reiniciar)
        st.rerun()
    with st.expander("📁 Abrir una carpeta que ya existe (por su ruta)", expanded=False):
        st.caption("Para los trámites que ya tienes en otra parte (por ejemplo, en el Tree de Drive). Solo se agregan las subcarpetas que falten: lo que hay no se toca.")
        ruta = st.text_input("Ruta de la carpeta del trámite", key="nue_ruta_libre", placeholder=r"Por ejemplo: G:\…\2. EMPRESAS\CLIENTE\2026\RS. NUEVO - EQUIPO")
        if st.button("Abrir esta carpeta", key="nue_abrir_ruta", disabled=not ruta.strip()):
            try:
                t = ne.abrir_carpeta(ruta)
            except ne.ErrorEspacio as ex:
                st.error(str(ex))
                return
            except OSError as ex:
                st.error(f"No pude abrir la carpeta: {ex}")
                return
            _abrir(ctx, t, reiniciar)
            st.rerun()


# =============================================================================================
#  La barra del trámite abierto
# =============================================================================================
def _informe_org(inf: "ne.InformeSync") -> List[str]:
    lineas = []
    if inf.copiados:
        lineas.append(f"Copié {len(inf.copiados)} documento(s) a DOSSIER.")
    if inf.renombrados:
        lineas.append(f"Cambié el nombre de {len(inf.renombrados)}: " + "; ".join(f"«{a}» → «{b}»" for a, b in inf.renombrados[:6]) + ("…" if len(inf.renombrados) > 6 else ""))
    if inf.retirados:
        lineas.append(f"Moví {len(inf.retirados)} a BORRADORES (ya no van): " + ", ".join(f"«{x}»" for x in inf.retirados[:6]) + ("…" if len(inf.retirados) > 6 else ""))
    return lineas


def barra(ctx: dict, S: dict, reiniciar: Callable[[], dict]) -> None:
    c = S["_carpeta"]
    t = c["tramite"]
    estado = c["estado"]
    c1, c2, c3 = st.columns([5, 2, 2])
    c1.markdown(f"**📂 {t.etiqueta}**")
    guardado = str(estado.get("actualizado", ""))[11:16]
    c1.caption(f"{t.ruta}" + (f" · guardado a las {guardado}" if guardado else ""))
    if c2.button("🔄 Buscar archivos nuevos", key="nue_buscar", use_container_width=True, help="Mira si hay archivos nuevos en RECIBIDOS (o sueltos en DOSSIER) que todavía no haya leído."):
        S["_nuevos"] = ne.detectar_nuevos(t, estado)
        c["escaneo"] = time.time()
        S["_buscado"] = True
    if c3.button("📂 Cambiar de trámite", key="nue_cambiar", use_container_width=True):
        cerrar(ctx, S, reiniciar)
        st.rerun()
    with st.container():
        for av in una_vez(S, "_avisos_apertura", []) or []:
            st.warning(av)
    if c.get("perdido"):
        de = c["perdido"]
        st.error(f"🔒 {de.get('usuario', 'Alguien')} abrió este mismo trámite" + (f" en «{de['equipo']}»" if de.get("equipo") else "") + ". Para no pisar lo suyo, **no guardo ni organizo nada** desde aquí hasta que decidas.")
        b1, b2 = st.columns(2)
        if b1.button("Tomarlo yo (lo de la otra sesión puede perderse)", key="nue_retomar", use_container_width=True):
            ne.tomar_bloqueo(t, str(ctx.get("usuario") or ""), _sesion(), forzar=True)
            c["perdido"], c["latido"] = None, time.time()
            st.rerun()
        if b2.button("Cerrar este trámite", key="nue_cerrar_perdido", use_container_width=True):
            c["perdido"] = None
            cerrar(ctx, S, reiniciar)
            st.rerun()
    if c.get("error_guardado"):
        st.error(f"No pude guardar en la carpeta: {c['error_guardado']}. Revisa que no esté llena, protegida o sin conexión; lo que hagas ahora no queda guardado.")
    inf = c.get("org_informe")
    o1, o2 = st.columns([3, 2])
    S["g"]["org_auto"] = o1.checkbox("Organizar la carpeta DOSSIER sola (nombres de Tree)", value=bool(S["g"].get("org_auto", True)), key="nue_org_auto",
                                     help="Cada documento queda en DOSSIER con su nombre de Tree («4. CVL … EN.pdf»); si cambias su ítem, se renombra; si lo quitas, va a BORRADORES. "
                                          "Lo que tú pongas a mano en DOSSIER no se renombra ni se mueve.")
    if o2.button("🧹 Organizar DOSSIER ahora", key="nue_org_ahora", use_container_width=True):
        c["org_ahora"] = True
    if inf is not None:
        if inf.requiere_confirmacion:
            st.warning(f"Para dejar DOSSIER como está la pantalla tendría que sacar **{len(inf.retiros_pendientes)}** archivos a BORRADORES (casi todo lo que organicé). "
                       "Si cargaste otro trámite o algo salió mal, no lo confirmes.")
            b1, b2 = st.columns(2)
            if b1.button("Sí, sacarlos a BORRADORES", key="nue_org_si", use_container_width=True):
                c["org_confirmar"], c["org_ahora"] = True, True
                st.rerun()
            if b2.button("No, dejar DOSSIER como está", key="nue_org_no", use_container_width=True):
                c["org_informe"] = None
                st.rerun()
        lineas = _informe_org(inf)
        if lineas or inf.fallos or inf.sugerencias:
            with st.expander("📁 Lo último que hice en DOSSIER" + (f" — ⚠️ {len(inf.fallos)} sin poder" if inf.fallos else ""), expanded=bool(inf.fallos or inf.sugerencias)):
                for x in lineas:
                    st.markdown(f"- {x}")
                for nombre, motivo in inf.fallos:
                    st.warning(f"«{nombre}»: {motivo}")
                for x in inf.sugerencias:
                    st.info(x)


# =============================================================================================
#  El panel completo
# =============================================================================================
def panel(ctx: dict, S: dict, reiniciar: Callable[[], dict]) -> bool:
    """Dibuja el selector (si no hay trámite abierto) o la barra (si lo hay). True si la guía puede seguir."""
    with st.container():                                  # todo en un solo bloque: si cambia lo que se dibuja aquí, las pestañas de abajo no se reinician (volverían al paso ①)
        if not S.get("_carpeta"):
            selector(ctx, reiniciar)
            return False
        barra(ctx, S, reiniciar)
        if not ne.es_guiado(S["_carpeta"]["tramite"]):
            st.info("Esta carpeta es de un trámite que la guía paso a paso todavía no cubre (la guía es para el registro nuevo). La carpeta quedó creada y lista para trabajar a mano. "
                    "Puedes cambiar de trámite arriba.")
            return False
    return True


# =============================================================================================
#  Al final de cada vuelta: «en uso», organizar DOSSIER, guardar
# =============================================================================================
def _sello_deseados(deseados: Dict[str, str]) -> str:
    return hashlib.sha256(repr(sorted(deseados.items())).encode("utf-8")).hexdigest()[:16]


def buscar_nuevos(S: dict) -> None:
    """Mira la carpeta de vez en cuando (no en cada vuelta) para avisar si la persona dejó archivos nuevos."""
    c = S["_carpeta"]
    if time.time() - c.get("escaneo", 0) < ESCANEO_S and "_nuevos" in S:
        return
    try:
        S["_nuevos"] = ne.detectar_nuevos(c["tramite"], c["estado"])
    except OSError:
        S["_nuevos"] = S.get("_nuevos", [])
    c["escaneo"] = time.time()


def una_vez(S: dict, clave: str, defecto=None):
    """Saca de S un aviso que se muestra una sola vez. Lo anota como «ya visto en esta corrida»: si al final la pantalla se repite sola (porque se organizó DOSSIER),
    `cierre` lo vuelve a poner para que la persona alcance a leerlo."""
    v = S.pop(clave, defecto)
    if v:
        S.setdefault("_vistos", {})[clave] = v
    return v


def cierre(ctx: dict, S: dict, deseados: Optional[Dict[str, str]]) -> None:
    """`deseados`: id → nombre de Tree de cada documento (None si no se pudo calcular: entonces no se organiza, pero se guarda igual)."""
    c = S.get("_carpeta")
    if not c:
        return
    t, estado = c["tramite"], c["estado"]
    ahora = time.time()
    if ahora - c.get("latido", 0) > LATIDO_S:                      # «en uso»: se renueva de vez en cuando; si otra sesión lo tomó, aquí se deja de escribir
        libre, de = ne.tomar_bloqueo(t, str(ctx.get("usuario") or ""), _sesion())
        c["latido"] = ahora
        c["perdido"] = None if libre else de
    if c.get("perdido"):
        return
    hizo = False
    forzar_org = bool(c.pop("org_ahora", False))
    if deseados is not None and (S["g"].get("org_auto", True) or forzar_org):
        sello = _sello_deseados(deseados)
        if forzar_org or c.get("org_sello") != sello:
            try:
                inf = ne.sincronizar_dossier(t, estado, S["archivos"], deseados, confirmado=bool(c.pop("org_confirmar", False)))
            except (OSError, ne.ErrorEspacio) as ex:
                inf = ne.InformeSync(fallos=[("DOSSIER", f"No pude organizarlo ({ex})")])
            c["org_informe"], c["org_sello"] = inf, sello
            hizo = inf.hizo_algo
    try:
        ne.guardar_sesion(S, forzar=hizo)
        c["error_guardado"] = ""
    except OSError as ex:
        c["error_guardado"] = str(ex)
    if hizo:
        for k, v in (S.pop("_vistos", None) or {}).items():         # los avisos de esta corrida no se pierden con la repetición
            S[k] = v
        st.rerun()                                                  # que la barra muestre lo que se hizo

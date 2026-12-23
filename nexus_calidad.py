# -*- coding: utf-8 -*-
"""
nexus_calidad.py — Equipo de revisores automáticos del estándar semántico (sin Streamlit).

Cada «agente» es una revisión independiente que mira la tabla de trabajo (o el archivo ya generado) desde un ángulo distinto y
devuelve hallazgos con severidad:
    ERROR        -> no cargar a INVIMA hasta corregirlo
    ADVERTENCIA  -> revisar; puede ser correcto
    INFO         -> dato útil, no bloquea

Agentes:
    formato      UDI-DI y GMDN: caracteres, longitud, dígito de control GS1, coherencia con la agencia
    coherencia   repetidos dentro de un registro, referencias escritas distinto, códigos alternos repetidos
    vocabulario  Empaque, unidad, agencia y catálogo exactamente como en las listas de la plantilla de INVIMA
    fuentes      de dónde salió cada código y qué dijo la verificación cruzada
    gmdn         código presente, vigente (si se cargó la lista) y definición disponible
    completitud  campos obligatorios por referencia
    auditor      relee el archivo final y lo compara celda por celda con lo que se quería escribir

Reglas de Harry que se respetan: nunca se deduce ni se corrige un código (el dígito de control GS1 solo genera una alerta);
un mismo UDI-DI puede repetirse entre registros distintos pero no dentro de uno; no se inventan datos.
"""
from __future__ import annotations

VERSION = "2.0"

import io
import re
import warnings
from typing import Dict, List, Optional

import pandas as pd

import nexus_codigos as nc
import nexus_invima as ni

ERROR, ADV, INFO = "ERROR", "ADVERTENCIA", "INFO"
ICONO = {ERROR: "⛔", ADV: "⚠️", INFO: "ℹ️"}
ORDEN_SEV = {ERROR: 0, ADV: 1, INFO: 2}

AGENTES = [
    ("formato", "🔤 Formato", "UDI-DI y GMDN: caracteres, longitud, dígito de control GS1 y coherencia con la agencia emisora."),
    ("coherencia", "🧩 Coherencia", "Códigos repetidos dentro de un registro, referencias escritas distinto, alternos repetidos."),
    ("vocabulario", "📚 Vocabulario INVIMA", "Empaque, unidad, agencia y catálogo exactamente como en las listas desplegables de la plantilla."),
    ("fuentes", "🔬 Fuentes", "De dónde salió cada código y qué dijo la verificación cruzada con las bases públicas."),
    ("gmdn", "🧬 GMDN", "Código presente y vigente (si cargas tu lista GMDN) y definición para la unidad mínima de consumo."),
    ("completitud", "📋 Completitud", "Campos obligatorios de la plantilla en cada referencia."),
    ("auditor", "🧾 Auditor del archivo", "Relee el archivo generado y lo compara celda por celda con la tabla validada."),
]
NOMBRE_AGENTE = {c: n for c, n, _ in AGENTES}

# Campos de la tabla de trabajo -> campos canónicos de la plantilla (definición única en nexus_semantico)
from nexus_semantico import MAPA_TABLA, clave_grupo_registro  # noqa: E402
NOMBRE_CAMPO = {**ni.ENCABEZADO}


def _s(v) -> str:
    t = "" if v is None else str(v)
    return "" if t.strip().lower() in ("nan", "none") else t


# ----------------------------------------------------------------------------------------
# Preparación: tabla de trabajo -> filas canónicas (lo que realmente se escribiría)
# ----------------------------------------------------------------------------------------
def preparar(df: pd.DataFrame, listas: Optional[Dict[str, List[str]]] = None) -> pd.DataFrame:
    """Devuelve un DataFrame con una columna por campo canónico (ya normalizado como se escribirá) más los datos de contexto.
    Se conserva `crudo_<campo>` para detectar lo que la normalización cambió (espacios, mayúsculas…)."""
    filas = []
    for i, r in df.iterrows():
        crudo = {c: _s(r.get(col, "")) for c, col in MAPA_TABLA.items()}
        norm_ = ni.normalizar_fila(crudo, listas)
        f = {c: norm_[c] for c in ni.CLAVES}
        f.update({f"crudo_{c}": crudo[c] for c in ni.CLAVES})
        f.update({"idx": i, "Cliente": _s(r.get("Cliente")), "Registro": _s(r.get("Registro")), "Expediente": _s(r.get("Expediente")),
                  "Fabricante": _s(r.get("Fabricante")), "Origen": _s(r.get("Origen del código")), "Confianza": _s(r.get("Confianza")),
                  "Verificacion": _s(r.get("Verificación")), "EstadoGMDN": _s(r.get("Estado GMDN")), "Alertas": _s(r.get("Alertas")),
                  "Observacion": _s(r.get("Observación"))})
        filas.append(f)
    return pd.DataFrame(filas)


def _h(agente: str, sev: str, r, campo: str, mensaje: str, sugerencia: str = "") -> dict:
    return {"Severidad": sev, "Agente": NOMBRE_AGENTE.get(agente, agente), "Cliente": r["Cliente"], "Registro": r["Registro"],
            "Referencia": r["ref"], "Campo": NOMBRE_CAMPO.get(campo, campo), "Hallazgo": mensaje, "Qué hacer": sugerencia, "fila": r["idx"]}


# ----------------------------------------------------------------------------------------
# Agente 1 — Formato
# ----------------------------------------------------------------------------------------
_RE_CIENTIFICA = re.compile(r"^\d+(\.\d+)?[eE][+-]?\d+$")
_RE_DECIMAL = re.compile(r"^\d+\.0+$")
_RE_CARACTERES_DI = re.compile(r"^[A-Za-z0-9+=&/\-.]+$")


def _revisar_codigo_di(r, campo_di: str, campo_ag: str) -> List[dict]:
    out: List[dict] = []
    di, crudo, ag = r[campo_di], r[f"crudo_{campo_di}"], r[campo_ag]
    if not crudo.strip():
        return out
    nombre = NOMBRE_CAMPO[campo_di]
    clase, _t = nc.clasificar_di(crudo)
    if clase in ("placeholder", "error_excel") and not _RE_CIENTIFICA.match(crudo.strip()):
        out.append(_h("formato", ERROR, r, campo_di, f"{nombre} «{crudo.strip()[:60]}» no es un código: es texto.",
                      "No se escribe en INVIMA. Déjalo vacío (la referencia queda en faltantes) o escribe el código real."))
        return out
    if _RE_CIENTIFICA.match(crudo.strip()):
        out.append(_h("formato", ERROR, r, campo_di, f"{nombre} «{crudo}» está en notación científica: Excel truncó dígitos.",
                      "No sirve. Pide el código otra vez al fabricante o al cliente (como texto) — no se corrige."))
        return out
    if _RE_DECIMAL.match(crudo.strip()):
        out.append(_h("formato", ERROR, r, campo_di, f"{nombre} «{crudo}» viene como número con decimales (Excel pudo quitarle ceros a la izquierda).",
                      "Confirma el código real con el fabricante: no se corrige."))
        return out
    if re.search(r"\s", crudo):
        out.append(_h("formato", INFO, r, campo_di, f"{nombre} traía espacios; en el archivo se escribe sin ellos («{di}»).", "Sin acción."))
    if not _RE_CARACTERES_DI.match(di):
        malos = "".join(sorted(set(re.findall(r"[^A-Za-z0-9+=&/\-.]", di))))
        out.append(_h("formato", ERROR, r, campo_di, f"{nombre} «{di}» tiene caracteres no permitidos: {malos!r}.",
                      "Revisa el código en el documento del fabricante."))
        return out
    if len(di) > 50:
        out.append(_h("formato", ERROR, r, campo_di, f"{nombre} tiene {len(di)} caracteres (demasiado largo).", "Verifica que no se hayan pegado dos códigos."))
    probable = nc.agencia_probable(di)
    if ag == "GS1" or (not ag and probable == "GS1"):
        if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", di):
            out.append(_h("formato", ERROR, r, campo_di, f"{nombre} «{di}» no es un GTIN: GS1 usa solo dígitos (8, 12, 13 o 14).",
                          "Revisa el código; si no es GS1 cambia la agencia."))
        else:
            ok = nc.gtin_digito_control_valido(di)
            if ok is False:
                out.append(_h("formato", ADV, r, campo_di, f"{nombre} «{di}»: el dígito de control GS1 no coincide (posible error de digitación).",
                              "Confirma el código con el fabricante. NO se corrige: podría ser el código de otro producto."))
    elif ag in ni.AGENCIAS and probable not in ("Desconocida", ag):
        out.append(_h("formato", ADV, r, campo_di, f"La agencia dice {ag} pero el formato de «{di}» parece {probable}.",
                      "Confirma con el documento del fabricante cuál agencia emitió el código."))
    elif ag and ag not in ni.AGENCIAS:
        pass  # lo trata el agente de vocabulario
    return out


def agente_formato(A: pd.DataFrame, ctx: dict) -> List[dict]:
    out: List[dict] = []
    for _, r in A.iterrows():
        out += _revisar_codigo_di(r, "di", "ag")
        for di, ag in ni.CAMPOS_ALTERNOS:
            out += _revisar_codigo_di(r, di, ag)
        g = r["gmdn"]
        if g:
            if not re.fullmatch(r"[0-9]+", g):
                out.append(_h("formato", ERROR, r, "gmdn", f"El GMDN «{g}» debe ser solo dígitos.", "Escribe el código GMDN numérico (5 dígitos)."))
            elif len(g) != 5:
                out.append(_h("formato", ADV, r, "gmdn", f"El GMDN «{g}» tiene {len(g)} dígitos; los códigos GMDN tienen 5.",
                              "Verifica el código en GMDN Agency."))
    return out


# ----------------------------------------------------------------------------------------
# Agente 2 — Coherencia
# ----------------------------------------------------------------------------------------
def agente_coherencia(A: pd.DataFrame, ctx: dict) -> List[dict]:
    """Coherencia dentro de cada registro y entre registros del mismo cliente.
    Trabaja con listas de diccionarios (no con grupos de pandas) para que 5.000 filas se revisen en un par de segundos."""
    out: List[dict] = []
    recs = A.to_dict("records")
    por_registro: Dict[tuple, List[dict]] = {}
    por_cliente: Dict[str, List[dict]] = {}
    for r in recs:
        por_registro.setdefault((r["Cliente"], clave_grupo_registro(r["Registro"])), []).append(r)
        por_cliente.setdefault(r["Cliente"], []).append(r)
    for (cli, reg), g in por_registro.items():
        if not reg.strip():
            for r in g:
                out.append(_h("coherencia", ERROR, r, "ref", "La fila no tiene registro sanitario.", "Asigna el registro: define a cuál archivo va."))
            continue
        if len(g) > 9998:
            out.append(_h("coherencia", ERROR, g[0], "ref", f"El registro tiene {len(g)} filas; la plantilla admite 9.998.", "Divide el registro en dos archivos."))
        # mismo DI principal en referencias distintas del mismo registro
        por_di: Dict[str, List[dict]] = {}
        for r in g:
            if r["di"]:
                por_di.setdefault(r["di"].upper(), []).append(r)
        for di in sorted(por_di):
            gd = por_di[di]
            refs = [r["ref"] for r in gd]
            if len(set(refs)) > 1:
                for r in gd:
                    out.append(_h("coherencia", ERROR, r, "di", f"El UDI-DI «{di}» se repite dentro del mismo registro en: {', '.join(dict.fromkeys(refs))}.",
                                  "Dentro de un registro cada referencia lleva su propio UDI-DI. Revisa cuál corresponde (no se corrige solo)."))
            elif len(refs) > 1:
                for r in gd[1:]:
                    out.append(_h("coherencia", ADV, r, "di", f"La referencia «{r['ref']}» aparece {len(refs)} veces con el mismo UDI-DI.",
                                  "Si es una fila duplicada, elimínala."))
        # referencias que se escriben distinto pero son «la misma» (A-1 / A1 / a 1)
        por_clave: Dict[str, List[dict]] = {}
        for r in g:
            if r["ref"]:
                por_clave.setdefault(nc.clave_ref(r["ref"]), []).append(r)
        for k in sorted(por_clave):
            gk = por_clave[k]
            variantes = list(dict.fromkeys(r["ref"] for r in gk))
            if k and len(variantes) > 1:
                dis = {v: {r["di"] for r in gk if r["ref"] == v and r["di"]} for v in variantes}
                todas_con_di = all(dis[v] for v in variantes)
                disjuntas = todas_con_di and sum(len(x) for x in dis.values()) == len(set().union(*dis.values()))
                for r in gk:
                    if disjuntas:   # cada forma tiene sus propios códigos: casi seguro son productos distintos (p. ej. 7080-35-03R y 708-035-03R)
                        out.append(_h("coherencia", INFO, r, "ref", f"Referencias casi iguales en el registro ({' | '.join(variantes)}) pero con UDI-DI distintos.",
                                      "Probablemente son productos distintos; confirma que no es la misma referencia escrita de dos maneras."))
                    else:
                        out.append(_h("coherencia", ADV, r, "ref", f"La referencia se escribe de varias formas en el registro: {' | '.join(variantes)}.",
                                      "INVIMA las toma como referencias distintas. Si son la misma, escríbelas exactamente igual."))
        # misma referencia con varios DI: normal (presentaciones), se informa una sola vez
        por_ref: Dict[str, List[dict]] = {}
        for r in g:
            if r["ref"]:
                por_ref.setdefault(r["ref"], []).append(r)
        varias = [(ref, len({r["di"] for r in por_ref[ref] if r["di"]})) for ref in sorted(por_ref)]
        varias = [(ref, n) for ref, n in varias if n > 1]
        if 0 < len(varias) <= 15:
            for ref, n in varias:
                out.append(_h("coherencia", INFO, por_ref[ref][0], "ref", f"La referencia «{ref}» tiene {n} UDI-DI distintos (varias presentaciones).",
                              "Es válido si son presentaciones distintas; INVIMA exige escribir la referencia exactamente igual en cada fila."))
        elif varias:   # muchas: un solo aviso, no una lista de cientos
            ejemplos = ", ".join(f"{ref} ({n})" for ref, n in varias[:5])
            out.append(_h("coherencia", INFO, por_ref[varias[0][0]][0], "ref",
                          f"{len(varias)} referencias de este registro tienen varios UDI-DI (presentaciones distintas), p. ej.: {ejemplos}.",
                          "Es válido si son presentaciones distintas; INVIMA exige escribir la referencia exactamente igual en cada fila."))
        # alternos repetidos / iguales al principal
        for r in g:
            ds = [(c, r[c]) for c in ("di", "di1", "di2", "di3") if r[c]]
            vistos: Dict[str, str] = {}
            for c, v in ds:
                if v in vistos:
                    out.append(_h("coherencia", ERROR, r, c, f"«{v}» está repetido en la misma fila ({NOMBRE_CAMPO[vistos[v]]} y {NOMBRE_CAMPO[c]}).",
                                  "Cada código de una referencia debe ser distinto."))
                vistos.setdefault(v, c)
        por_codigo: Dict[str, List[tuple]] = {}
        for r in g:
            for c in ("di", "di1", "di2", "di3"):
                if r[c]:
                    por_codigo.setdefault(r[c].upper(), []).append((c, r))
        for cod in sorted(por_codigo):
            usos = por_codigo[cod]
            refs = list(dict.fromkeys(r["ref"] for _, r in usos))
            if len(refs) > 1:
                for c, r in usos:
                    if c != "di":      # el principal repetido ya se informó arriba
                        out.append(_h("coherencia", ERROR, r, c, f"El UDI-DI «{r[c]}» (alterno) también está en otra referencia del mismo registro: "
                                                                 f"{', '.join(refs)}.",
                                      "Dentro de un registro un UDI-DI no se repite. Revisa que no se haya copiado a la referencia equivocada."))
    # entre registros del mismo cliente: misma referencia con DI principal distinto (informativo)
    for cli, gc in por_cliente.items():
        if len({r["Registro"] for r in gc}) < 2:
            continue
        por_clave = {}
        for r in gc:
            if r["ref"] and r["di"]:
                por_clave.setdefault(nc.clave_ref(r["ref"]), []).append(r)
        for k in sorted(por_clave):
            gk = por_clave[k]
            if k and len({x["Registro"] for x in gk}) > 1 and len({x["di"] for x in gk}) > 1:
                r = gk[0]
                detalle = "; ".join(f"{x['Registro']}: {x['di']}" for x in gk)
                out.append(_h("coherencia", INFO, r, "di", f"La referencia «{r['ref']}» tiene UDI-DI distinto en otro registro del cliente ({detalle}).",
                              "Puede ser correcto (otra presentación); si es el mismo producto, el código debería coincidir."))
    return out


# ----------------------------------------------------------------------------------------
# Agente 3 — Vocabulario de la plantilla
# ----------------------------------------------------------------------------------------
def agente_vocabulario(A: pd.DataFrame, ctx: dict) -> List[dict]:
    out: List[dict] = []
    listas = ctx["listas"]
    for _, r in A.iterrows():
        for c, lista in listas.items():
            v, crudo = r[c], r[f"crudo_{c}"]
            if not v:
                continue
            if v in lista:
                if crudo != v and crudo.strip():
                    out.append(_h("vocabulario", INFO, r, c, f"«{crudo}» se escribirá como «{v}» (ortografía oficial de la lista).", "Sin acción."))
                continue
            sug = ni.sugerir_de_lista(v, lista)
            out.append(_h("vocabulario", ERROR, r, c, f"«{v}» no está en la lista desplegable de INVIMA para «{NOMBRE_CAMPO[c]}».",
                          ("¿Quisiste decir: " + ", ".join(f"«{x}»" for x in sug) + "?") if sug else "Elige un valor de la lista."))
        # contenido numérico positivo
        if r["contenido"]:
            cont = r["contenido"]
            if not re.fullmatch(r"[0-9]+(\.[0-9]+)?", cont):
                out.append(_h("vocabulario", ERROR, r, "contenido", f"El contenido «{cont}» debe ser un número.", "Escribe solo la cantidad (p. ej. 1)."))
            elif float(cont) <= 0:
                out.append(_h("vocabulario", ERROR, r, "contenido", f"El contenido «{cont}» debe ser mayor que cero.", "Corrige la cantidad."))
            elif re.fullmatch(r"[0-9]{1,3}\.[0-9]{3}", cont):
                out.append(_h("vocabulario", ADV, r, "contenido", f"El contenido «{cont}» se escribirá como número decimal ({float(cont):g}); en Colombia «1.000» suele ser mil.",
                              "Si es mil, escribe 1000 sin separador."))
        # alternos: DI y agencia van juntos
        for di, ag in ni.CAMPOS_ALTERNOS:
            if r[di] and not r[ag]:
                out.append(_h("vocabulario", ERROR, r, ag, f"{NOMBRE_CAMPO[di]} sin agencia emisora.", "Indica la agencia del código alterno."))
            if r[ag] and not r[di]:
                out.append(_h("vocabulario", ADV, r, ag, f"{NOMBRE_CAMPO[ag]} sin código.", "Borra la agencia o escribe el código alterno."))
        # catálogo «Otra» exige descripción
        cat = ni._clave_vocab(r["catalogo"])
        if cat == "otra" and not r["otra"]:
            out.append(_h("vocabulario", ERROR, r, "otra", "Elegiste «Otra» como catálogo y falta decir cuál.", "Completa «¿Otra? ¿Cuál?»."))
        elif r["otra"] and cat != "otra":
            out.append(_h("vocabulario", ADV, r, "otra", "«¿Otra? ¿Cuál?» solo se diligencia si el catálogo es «Otra».", "Bórralo o cambia el catálogo."))
    return out


# ----------------------------------------------------------------------------------------
# Agente 4 — Fuentes y verificación cruzada
# ----------------------------------------------------------------------------------------
def agente_fuentes(A: pd.DataFrame, ctx: dict) -> List[dict]:
    out: List[dict] = []
    sin_verificar: Dict[tuple, List[str]] = {}
    de_base: Dict[tuple, List[str]] = {}
    for _, r in A.iterrows():
        if not r["di"]:
            continue
        if not r["Origen"].strip():
            out.append(_h("fuentes", ADV, r, "di", "El UDI-DI no tiene fuente registrada.", "Anota de dónde salió (documento del fabricante, base pública…)."))
        v = r["Verificacion"]
        if v.startswith("⛔"):
            out.append(_h("fuentes", ERROR, r, "di", "La verificación dice que este UDI-DI pertenece a OTRA referencia: " + v[:150],
                          "No lo cargues. Busca el código correcto de esta referencia."))
        elif v.startswith("⚠"):
            out.append(_h("fuentes", ADV, r, "di", "La verificación encontró el código a nombre de otra empresa: " + v[:150],
                          "Confirma con el fabricante que el código es de este producto."))
        elif v.startswith("🟡"):
            out.append(_h("fuentes", ADV, r, "di", "El código existe, pero la referencia solo coincide en parte: " + v[:150],
                          "Compáralo con la etiqueta o el documento del fabricante: puede ser el mismo producto escrito de otra forma, o un código de familia."))
        elif v.startswith("🔌"):
            out.append(_h("fuentes", ADV, r, "di", "La verificación falló por un error de red; no hay resultado.", "Repite la verificación."))
        elif not v.strip():
            sin_verificar.setdefault((r["Cliente"], r["Registro"]), []).append(r["ref"])
        elif v.startswith("➖") and "sin referencia" in v:
            sin_verificar.setdefault((r["Cliente"], r["Registro"], "sr"), []).append(r["ref"])
        elif v.startswith("➖"):
            sin_verificar.setdefault((r["Cliente"], r["Registro"], "nc"), []).append(r["ref"])
        if r["Confianza"] in ("ALTA", "MEDIA", "BAJA") and not r["Origen"].strip().lower().startswith(("documento", "confirmado", "archivo", "ingresado")):
            de_base.setdefault((r["Cliente"], r["Registro"]), []).append(r["ref"])   # lo propuso una base pública y nadie lo confirmó con un documento
        if "DI de caja" in r["Observacion"]:
            out.append(_h("fuentes", INFO, r, "di", "El código encontrado es del nivel «caja» (" + r["Observacion"][:60] + ").",
                          "Confirma qué nivel de empaque se reporta en este registro."))
    for (cli, reg), refs in de_base.items():
        fila = A[(A["Cliente"] == cli) & (A["Registro"] == reg) & (A["ref"] == refs[0])].iloc[0]
        out.append(_h("fuentes", ADV, fila, "di", f"{len(refs)} código(s) de este registro los propuso una base pública (GUDID/NMPA/EUDAMED), no un documento del fabricante. "
                                                  "GUDID es la base de EE. UU.: puede traer el código de la versión para ese mercado y no el de la etiqueta del producto que entra a Colombia.",
                      "Confírmalos con la etiqueta o los documentos del fabricante (pestaña «Búsqueda en documentos») o con el cliente. "
                      "Si ya los confirmaste, cambia «Origen del código» a «Documento del fabricante: …»."))
    for clave, refs in sin_verificar.items():
        cli, reg = clave[0], clave[1]
        fila = A[(A["Cliente"] == cli) & (A["Registro"] == reg) & (A["ref"] == refs[0])].iloc[0]
        if len(clave) == 3 and clave[2] == "sr":
            out.append(_h("fuentes", INFO, fila, "di", f"{len(refs)} código(s) existen en GUDID pero sin referencia para compararlos (no se puede confirmar que sean de esa referencia).",
                          "Confírmalos con el documento del fabricante."))
        elif len(clave) == 3:
            out.append(_h("fuentes", INFO, fila, "di", f"{len(refs)} código(s) no están en GUDID/NMPA (no concluyente; p. ej. productos fuera de EE. UU.).",
                          "Verifica con el documento del fabricante o en EUDAMED."))
        else:
            out.append(_h("fuentes", INFO, fila, "di", f"{len(refs)} código(s) todavía sin verificar contra bases públicas.", "Usa «Verificar los códigos de la tabla»."))
    return out


# ----------------------------------------------------------------------------------------
# Agente 5 — GMDN
# ----------------------------------------------------------------------------------------
_INACTIVOS = ("obsole", "inactiv", "retired", "withdrawn", "no vigente", "baja")


def _estado_gmdn_activo(t: str) -> Optional[bool]:
    t = (t or "").strip().lower()
    if not t:
        return None
    if any(x in t for x in _INACTIVOS):
        return False
    if any(x in t for x in ("activ", "active", "vigente", "current")):
        return True
    return None


def agente_gmdn(A: pd.DataFrame, ctx: dict) -> List[dict]:
    out: List[dict] = []
    ref = ctx.get("gmdn_ref") or {}
    for _, r in A.iterrows():
        g = r["gmdn"]
        if not g:
            continue
        if "GMDN de la tabla" in r["Alertas"]:
            out.append(_h("gmdn", INFO, r, "gmdn", "El GMDN de la tabla es distinto del que GUDID tiene para este UDI-DI (pasa en ~8 % de los casos; puede ser correcto).",
                          "Confírmalo con el documento del fabricante o en GMDN Agency; no se cambió."))
        est_motor = _estado_gmdn_activo(r["EstadoGMDN"])
        if est_motor is False:
            out.append(_h("gmdn", ADV, r, "gmdn", f"GUDID marca el GMDN {g} como no vigente ({r['EstadoGMDN']}).", "Confírmalo en GMDN Agency y usa el vigente."))
        if ref:
            e = ref.get(g)
            if e is None:
                out.append(_h("gmdn", INFO, r, "gmdn", f"El GMDN {g} no está en tu lista de códigos GMDN.", "Confírmalo en GMDN Agency (fuente oficial)."))
            else:
                act = _estado_gmdn_activo(e.get("estado", ""))
                if act is False:
                    out.append(_h("gmdn", ERROR, r, "gmdn", f"El GMDN {g} figura «{e.get('estado')}» en tu lista.", "Busca el código vigente que lo reemplaza."))
                if not r["desc_min"] and e.get("definicion"):
                    out.append(_h("gmdn", INFO, r, "desc_min", "Falta la descripción de unidad mínima y tu lista GMDN trae la definición en español.",
                                  "Usa «Completar descripciones con la definición GMDN»."))
    return out


# ----------------------------------------------------------------------------------------
# Agente 6 — Completitud
# ----------------------------------------------------------------------------------------
def agente_completitud(A: pd.DataFrame, ctx: dict) -> List[dict]:
    out: List[dict] = []
    for _, r in A.iterrows():
        if not r["ref"]:
            out.append(_h("completitud", ERROR, r, "ref", "Fila sin referencia.", "Elimínala o escribe la referencia."))
            continue
        if not r["di"]:
            out.append(_h("completitud", ERROR, r, "di", "Sin UDI-DI: la referencia aún no tiene código.",
                          "Va al libro de faltantes. Si no existe, el cliente/fabricante debe crearlo (GS1) — no se deduce."))
        faltan = [c for c in ni.OBLIGATORIOS if c not in ("ref", "di") and not r[c]]
        if faltan:
            out.append(_h("completitud", ERROR, r, faltan[0], "Faltan campos obligatorios: " + ", ".join(NOMBRE_CAMPO[c] for c in faltan) + ".",
                          "Complétalos en «Atributos de la plantilla» (puedes aplicar valores a varias filas a la vez)."))
        if r["desc"] and len(r["desc"]) < 4:
            out.append(_h("completitud", ADV, r, "desc", "La descripción es muy corta.", "Usa el nombre descriptivo de la referencia (puede basarse en el término GMDN)."))
        if r["desc"] and nc.clave_ref(r["desc"]) == nc.clave_ref(r["ref"]):
            out.append(_h("completitud", ADV, r, "desc", "La descripción es igual a la referencia.", "Escribe una descripción real del producto."))
    return out


# ----------------------------------------------------------------------------------------
# Agente 7 — Auditor del archivo final
# ----------------------------------------------------------------------------------------
def auditar_archivo(filas_esperadas: List[dict], b: bytes, registro: str = "", cliente: str = "",
                    listas: Optional[Dict[str, List[str]]] = None) -> List[dict]:
    """Relee el .xlsx generado con DOS lectores (el propio y openpyxl) y lo compara con lo que se quería escribir."""
    base = {"idx": -1, "Cliente": cliente, "Registro": registro, "ref": ""}
    out: List[dict] = []

    def err(msg, sug="", ref="", campo="ref", sev=ERROR):
        r = dict(base, ref=ref)
        out.append(_h("auditor", sev, r, campo, msg, sug))

    problemas = ni.validar_estructura(b)
    for p in problemas:
        err("Estructura del archivo: " + p, "Genera el archivo de nuevo; si persiste, usa la plantilla base.")
    if problemas:
        return out
    esperadas = [ni.normalizar_fila(f, listas) for f in filas_esperadas]
    leidas, info = ni.leer_filas(b)
    if len(leidas) != len([e for e in esperadas if any(e[c] for c in ni.CLAVES)]):
        err(f"El archivo tiene {len(leidas)} fila(s) con datos y la tabla tenía {len(esperadas)}.", "Genera el archivo de nuevo.")
    for k, (e, l) in enumerate(zip([e for e in esperadas if any(e[c] for c in ni.CLAVES)], leidas), 1):
        for c in ni.CLAVES:
            if c not in info["columnas"]:
                continue
            ev, lv = e[c], l.get(c, "")
            if c in ("contenido", "gmdn") and ev and lv:
                try:
                    if float(ev) == float(lv):
                        continue
                except ValueError:
                    pass
            if ev != lv:
                err(f"Fila {k}, «{NOMBRE_CAMPO[c]}»: se quería escribir «{ev}» y el archivo tiene «{lv}».", "Genera el archivo de nuevo.", ref=e["ref"], campo=c)
    # segundo lector independiente (openpyxl): referencias, UDI-DI y GMDN deben coincidir como TEXTO
    try:
        from openpyxl import load_workbook
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wb = load_workbook(io.BytesIO(b), read_only=True, data_only=True)
            ws = wb[info["hoja"]]
            from openpyxl.utils import column_index_from_string
            idx_col = {c: column_index_from_string(info["columnas"][c]) - 1 for c in ("ref", "di", "gmdn") if c in info["columnas"]}
            exp2 = [e for e in esperadas if any(e[c] for c in ni.CLAVES)]
            fila0 = info["primera_fila"]
            if exp2 and idx_col:
                # UNA sola pasada por la hoja: en modo lectura, pedir ws["A3"] celda por celda vuelve a recorrer el archivo (muy lento)
                leidas_xl = list(ws.iter_rows(min_row=fila0, max_row=fila0 + len(exp2) - 1, max_col=max(idx_col.values()) + 1, values_only=True))
                for k, e in enumerate(exp2):
                    fila_xl = leidas_xl[k] if k < len(leidas_xl) else ()
                    for c, j in idx_col.items():
                        v = fila_xl[j] if j < len(fila_xl) else None
                        v = "" if v is None else (str(int(v)) if isinstance(v, float) and v == int(v) else str(v))
                        if v != e[c]:
                            letra = info["columnas"][c]
                            err(f"Con un segundo lector, la celda {letra}{fila0 + k} («{NOMBRE_CAMPO[c]}») dice «{v}» y debía decir «{e[c]}».",
                                "Genera el archivo de nuevo.", ref=e["ref"], campo=c)
            wb.close()
    except Exception as ex:  # el segundo lector es un refuerzo: si falla no invalida el archivo
        err(f"No se pudo abrir el archivo con el segundo lector: {ex}", "Ábrelo en Excel para confirmar que está bien.", sev=ADV)
    return out


# ----------------------------------------------------------------------------------------
# Coordinación
# ----------------------------------------------------------------------------------------
_FN = {"formato": agente_formato, "coherencia": agente_coherencia, "vocabulario": agente_vocabulario, "fuentes": agente_fuentes,
       "gmdn": agente_gmdn, "completitud": agente_completitud}
COLS_HALLAZGOS = ["Severidad", "Agente", "Cliente", "Registro", "Referencia", "Campo", "Hallazgo", "Qué hacer", "fila"]


def revisar_tabla(df: pd.DataFrame, listas: Optional[Dict[str, List[str]]] = None, gmdn_ref: Optional[dict] = None,
                  agentes: Optional[List[str]] = None) -> pd.DataFrame:
    """Corre el equipo de revisores sobre la tabla de trabajo. Devuelve los hallazgos ordenados por gravedad."""
    if df is None or df.empty:
        return pd.DataFrame(columns=COLS_HALLAZGOS)
    listas_uso = {**ni.LISTAS_V42, **(listas or {})}
    A = preparar(df, listas_uso)
    ctx = {"listas": listas_uso, "gmdn_ref": gmdn_ref or {}}
    todo: List[dict] = []
    for clave, fn in _FN.items():
        if agentes is None or clave in agentes:
            todo += fn(A, ctx)
    h = pd.DataFrame(todo, columns=COLS_HALLAZGOS)
    if h.empty:
        return h
    h["_o"] = h["Severidad"].map(ORDEN_SEV)
    h = h.sort_values(["_o", "Cliente", "Registro", "Referencia"], kind="stable").drop(columns="_o").reset_index(drop=True)
    h["Severidad"] = h["Severidad"].map(lambda s: f"{ICONO[s]} {s}")
    return h


def _sev_limpia(s: str) -> str:
    return s.split(" ", 1)[-1] if " " in s else s


def campos_vacios(df: pd.DataFrame) -> pd.DataFrame:
    """Cuántas filas tienen vacío cada campo obligatorio de la plantilla (para saber qué completar «de golpe»)."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["Campo obligatorio", "Filas vacías", "% de la tabla"])
    A = preparar(df)
    filas = []
    for c in ni.OBLIGATORIOS:
        n = int((A[c] == "").sum())
        if n:
            filas.append({"Campo obligatorio": NOMBRE_CAMPO[c], "Filas vacías": n, "% de la tabla": round(100 * n / len(A))})
    return pd.DataFrame(filas, columns=["Campo obligatorio", "Filas vacías", "% de la tabla"])


def resumen_por_registro(df: pd.DataFrame, hallazgos: pd.DataFrame) -> pd.DataFrame:
    """Una fila por (cliente, registro): referencias, con código, errores, advertencias y estado."""
    cols = ["Cliente", "Registro", "Referencias", "Con UDI-DI", "Errores", "Advertencias", "Estado"]
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    filas = []
    k_h = hallazgos["Registro"].map(clave_grupo_registro) if not hallazgos.empty else None
    for (cli, _k), g in df.groupby([df["Cliente"], df["Registro"].map(clave_grupo_registro)], sort=False):
        reg = next((str(x) for x in g["Registro"].tolist() if str(x or "").strip()), "")
        h = hallazgos[(hallazgos["Cliente"] == cli) & (k_h == _k)] if not hallazgos.empty else hallazgos
        sev = h["Severidad"].map(_sev_limpia) if not h.empty else pd.Series(dtype=str)
        ne, na = int((sev == ERROR).sum()), int((sev == ADV).sum())
        estado = "⛔ Con errores" if ne else ("⚠️ Con advertencias" if na else "✅ Listo para cargar")
        filas.append({"Cliente": cli, "Registro": reg, "Referencias": len(g), "Con UDI-DI": int((g["UDI-DI"].astype(str).str.strip() != "").sum()),
                      "Errores": ne, "Advertencias": na, "Estado": estado})
    return pd.DataFrame(filas, columns=cols)


def conteo_por_agente(hallazgos: pd.DataFrame, apagados=None) -> pd.DataFrame:
    """Para el tablero del equipo: por agente, cuántos errores / advertencias / info y su semáforo.
    `apagados`: claves de los agentes que NO corrieron (se muestran como «⏸ apagado», nunca como ✅: no revisaron nada)."""
    filas = []
    for clave, nombre, desc in AGENTES:
        if apagados and clave in apagados:
            filas.append({"Agente": nombre, "Qué revisa": desc, "Errores": 0, "Advertencias": 0, "Info": 0, "Semáforo": "⏸ apagado"})
            continue
        h = hallazgos[hallazgos["Agente"] == nombre] if not hallazgos.empty else hallazgos
        sev = h["Severidad"].map(_sev_limpia) if not h.empty else pd.Series(dtype=str)
        ne, na, ni_ = int((sev == ERROR).sum()), int((sev == ADV).sum()), int((sev == INFO).sum())
        filas.append({"Agente": nombre, "Qué revisa": desc, "Errores": ne, "Advertencias": na, "Info": ni_,
                      "Semáforo": "⛔" if ne else ("⚠️" if na else "✅")})
    return pd.DataFrame(filas)


def hay_errores(hallazgos: pd.DataFrame, registro: Optional[str] = None, cliente: Optional[str] = None) -> bool:
    if hallazgos is None or hallazgos.empty:
        return False
    h = hallazgos
    if registro is not None:
        h = h[h["Registro"].map(clave_grupo_registro) == clave_grupo_registro(registro)]
    if cliente is not None:
        h = h[h["Cliente"] == cliente]
    return bool((h["Severidad"].map(_sev_limpia) == ERROR).any())


def informe_xlsx(hallazgos: pd.DataFrame, resumen: pd.DataFrame, equipo: pd.DataFrame) -> bytes:
    """Excel con el informe de calidad: resumen por registro, tablero de revisores y todos los hallazgos."""
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        resumen.to_excel(xw, sheet_name="Resumen por registro", index=False)
        equipo.to_excel(xw, sheet_name="Equipo de revisores", index=False)
        (hallazgos.drop(columns=["fila"], errors="ignore") if not hallazgos.empty else hallazgos).to_excel(xw, sheet_name="Hallazgos", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ancho = max((len(str(c.value)) if c.value is not None else 0) for c in list(col)[:80])
                ws.column_dimensions[col[0].column_letter].width = min(max(ancho + 2, 10), 70)
                for c in col:
                    if c.data_type == "f":
                        c.data_type = "s"
    return out.getvalue()

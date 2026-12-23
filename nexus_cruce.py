# -*- coding: utf-8 -*-
"""
nexus_cruce.py — La segunda lectura GRATIS: lo que dijo la IA contra lo que está escrito en el propio PDF (sin Streamlit, sin llamar a ninguna IA).

La IA lee el documento y dice «expedido el 10/12/2026», «sin apostille», «sin notario». Aquí el programa vuelve al texto del PDF (o al del OCR, si era
un escaneado) y comprueba por su cuenta lo que se puede comprobar con certeza:

  · fecha     — la fecha que dijo la IA tiene que estar escrita en el documento. Si el PDF trae texto propio completo y esa fecha no aparece, la IA se
                equivocó al transcribirla (y el resultado no puede salir «SIRVE» ni «NO SIRVE» con una fecha mal leída).
  · palabra   — la IA dijo «no hay apostille / notario / legalización consular» pero el texto menciona esa palabra (o dijo «sí hay» y el texto,
                completo, no la menciona).

Un texto de OCR solo puede CONFIRMAR (puede tener errores): si lo que dijo la IA no aparece en un OCR, no se acusa nada. Lo que no coincide nunca se corrige
solo: el resultado pasa a «REVISAR» diciendo qué no cuadra, y la persona decide mirando el documento. Eso no gasta ni un uso de IA.
"""
from __future__ import annotations

VERSION = "1.0"

import datetime
import re
import unicodedata
from typing import Any, Callable, List, Optional, Tuple

SIRVE, NO_SIRVE, REVISAR = "SIRVE", "NO SIRVE", "REVISAR"          # los mismos textos que usan los agentes

# regla = ("fecha", campo, etiqueta[, campo_de_duración])  ·  ("palabra", campo, etiqueta, patrón, cómo se llama en el texto)
# «campo_de_duración»: si la IA llenó también la duración («2 años»), la fecha de vencimiento pudo ser calculada y no estar escrita: no se acusa.
Regla = Tuple[str, ...]

REGLAS_CVL: Tuple[Regla, ...] = (
    ("fecha", "expedicion_fecha", "fecha de expedición"),
    ("fecha", "vigencia_vence", "fecha de vencimiento", "vigencia_meses"),
    ("palabra", "apostille_presente", "apostille", r"apostil", "apostille"),
    ("palabra", "notarial_presente", "intervención notarial", r"notary|notario|notar[ií]a|notarial|notari[sz]ed", "notario"),
    ("palabra", "consular_presente", "legalización consular", r"consulate|consulado|c[oó]nsul|consular", "consulado"),
)
REGLAS_ERL: Tuple[Regla, ...] = (
    ("fecha", "expedicion_fecha", "fecha de expedición"),
    ("fecha", "vigencia_vence", "fecha de vencimiento", "vigencia_valor"),
    ("palabra", "apostille_presente", "apostille", r"apostil", "apostille"),
)
REGLAS_CCAA: Tuple[Regla, ...] = (
    ("fecha", "expedicion_fecha", "fecha de expedición"),
    ("fecha", "vigencia_vence", "fecha de vencimiento", "vigencia_valor"),
)
REGLAS_AUT: Tuple[Regla, ...] = (
    ("fecha", "fecha_carta", "fecha de la carta"),
    ("fecha", "vigencia_vence", "fecha de vencimiento", "vigencia_valor"),
)
REGLAS_ANEXO: Tuple[Regla, ...] = (
    ("fecha", "fecha_doc", "fecha del documento"),
)


def _sin_tildes(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "")) if unicodedata.category(c) != "Mn")


def _fmt(d: datetime.date) -> str:
    return d.strftime("%d/%m/%Y")


def _fecha(v: Any) -> Optional[datetime.date]:
    """«2026-12-10» (como las deja la lectura) -> fecha."""
    if isinstance(v, datetime.date):
        return v
    m = re.fullmatch(r"\s*(\d{4})-(\d{2})-(\d{2})\s*", str(v or ""))
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def texto_propio_completo(info: Any) -> bool:
    """Todas las páginas traen texto del PDF mismo (ninguna es imagen ni salió de un OCR): ahí, lo que no aparece no está."""
    n = getattr(info, "n_paginas", 0)
    return bool(n) and all(info.pagina_tiene_texto(i) and not info.es_ocr(i) for i in range(1, n + 1))


def fechas_del_pdf(info: Any) -> List[datetime.date]:
    """Todas las fechas sin ambigüedad escritas en el texto del PDF (o del OCR)."""
    import nexus_doc as nd                                           # import tardío: nexus_doc usa este módulo
    out: List[datetime.date] = []
    for t in getattr(info, "paginas", []):
        for d in nd.fechas_en_texto(t):
            if d not in out:
                out.append(d)
    return out


def _paginas_con(info: Any, patron: str) -> List[int]:
    rx = re.compile(patron, re.IGNORECASE)
    return [i + 1 for i, t in enumerate(getattr(info, "paginas", [])) if rx.search(_sin_tildes(t))]


def _marca(valor: Any) -> str:
    return {True: "sí", False: "no"}.get(valor, "no lo determinó")


def revisar_texto(campos: dict, info: Any, reglas: Tuple[Regla, ...]) -> List[dict]:
    """Lo que dijo la IA y NO cuadra con el texto del PDF. Lista de {campo, etiqueta, mensaje}; vacía si todo cuadra o si no hay texto con qué comparar."""
    out: List[dict] = []
    if info is None or not getattr(info, "con_texto", False) or not reglas:
        return out
    completo = texto_propio_completo(info)
    fechas: Optional[List[datetime.date]] = None
    for regla in reglas:
        tipo, campo, etiqueta = regla[0], regla[1], regla[2]
        valor = campos.get(campo)
        if tipo == "fecha":
            f = _fecha(valor)
            if f is None or not completo:                            # con OCR o con páginas sin texto no se acusa: solo se confirma
                continue
            if len(regla) > 3 and campos.get(regla[3]) not in (None, "", 0):
                continue                                             # trae también una duración: la fecha pudo salir de una cuenta
            if fechas is None:
                fechas = fechas_del_pdf(info)
            if not fechas or f in fechas:                            # sin fechas reconocibles no se sabe leer el formato de este documento
                continue
            out.append({"campo": campo, "etiqueta": etiqueta, "tipo": "fecha", "ia": _fmt(f),
                        "mensaje": f"«{etiqueta}»: la IA leyó {_fmt(f)}, pero esa fecha no está escrita en el texto del PDF"
                                   f" (ahí figuran: {', '.join(_fmt(x) for x in sorted(fechas)[:6])})."})
        elif tipo == "palabra":
            patron, palabra = regla[3], regla[4]
            if valor is None:
                continue
            paginas = _paginas_con(info, patron)
            if valor is False and paginas:
                out.append({"campo": campo, "etiqueta": etiqueta, "tipo": "palabra", "ia": "no",
                            "mensaje": f"«{etiqueta}»: la IA dijo que no, pero el texto del PDF menciona «{palabra}» (pág. {', '.join(str(p) for p in paginas[:4])})."})
            elif valor is True and not paginas and completo:
                out.append({"campo": campo, "etiqueta": etiqueta, "tipo": "palabra", "ia": "sí",
                            "mensaje": f"«{etiqueta}»: la IA dijo que sí, pero el texto del PDF no menciona «{palabra}» en ninguna página."})
    return out


def aplicar_discrepancias(res: Any, pendientes: List[dict]) -> None:
    """Si lo que dijo la IA no cuadra con el texto del PDF, el resultado no puede ser «SIRVE» ni «NO SIRVE»: pasa a «REVISAR» con lo que no cuadra
    arriba. Lo que antes era motivo de «NO SIRVE» queda como «con lo leído no cumple…» para que se confirme mirando el documento."""
    if not pendientes:
        return
    res.lectura = dict(getattr(res, "lectura", {}) or {})
    res.lectura["discrepancias"] = [dict(d) for d in pendientes]
    nuevas = ["Lo que leyó la IA no cuadra con el texto del documento. Míralo y confirma: " + " ".join(d["mensaje"] for d in pendientes)]
    if res.veredicto == NO_SIRVE:
        nuevas += [f"Con lo leído no cumple (confírmalo): {m}" for m in res.motivos]
        res.motivos = []
    res.por_confirmar = nuevas + [m for m in res.por_confirmar if m not in nuevas]
    res.veredicto = REVISAR


def escalar(campos: dict, discrepancias: List[dict], info: Any, reglas: Tuple[Regla, ...], normalizar: Callable[[dict], dict], extraer_json: Callable[[str], dict],
            ia_fuerte: Optional[Callable[[str, str, Optional[bytes]], str]], prompt: str, mensaje: str, pdf_bytes: Optional[bytes]) -> Tuple[dict, List[dict], dict]:
    """Solo cuando lo leído NO cuadra con el texto del PDF: se vuelve a leer con un modelo más fuerte (una consulta más, solo en los casos dudosos) y se usa
    esa lectura si cuadra mejor. Si no hay modelo fuerte o falla, todo queda como estaba (y el resultado sigue en «REVISAR»). Devuelve (campos, discrepancias, nota)."""
    if not discrepancias or ia_fuerte is None:
        return campos, discrepancias, {}
    try:
        campos2 = normalizar(extraer_json(ia_fuerte(prompt, mensaje, pdf_bytes)))
    except Exception as e:                                                    # noqa: BLE001 — el modelo fuerte puede no estar disponible: no se frena nada
        return campos, discrepancias, {"escalada": "fallo", "detalle": str(e)[:200]}
    disc2 = revisar_texto(campos2, info, reglas)
    if len(disc2) < len(discrepancias):
        return campos2, disc2, {"escalada": "resolvio" if not disc2 else "mejoro", "antes": len(discrepancias), "despues": len(disc2)}
    return campos, discrepancias, {"escalada": "sin_cambio", "antes": len(discrepancias), "despues": len(disc2)}

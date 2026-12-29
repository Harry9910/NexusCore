# -*- coding: utf-8 -*-
"""Espacio de trabajo en carpetas de NexusCore (modo PC). No usa Streamlit: se prueba solo.

La estructura es la que definió el equipo:

    NEXUSCORE/
      REGISTROS/<cliente>/<año>/<tipo - nombre>/      (por ejemplo «RS Nuevo - EQUIPO EJEMPLO»)
      ESTANDAR/<cliente>/<año>/<tipo - nombre>/

y dentro de cada carpeta de trámite:

    RECIBIDOS/        lo que llegó, tal cual (la app nunca lo modifica ni lo borra)
    DOSSIER/          los documentos con el nombre de Tree («4. CVL EN.pdf»), el dossier foliado y el plan de folios
        SOMETER/      un PDF por ítem y el Excel del formulario
        BORRADORES/   lo que se reemplaza o se retira (nunca va a la papelera): «<nombre> previo <motivo>.pdf»
        VARIOS/
    .nexuscore/       lo guardado: qué es cada documento, lo que se corrigió, las versiones entregadas

Reglas:
  · Lo recibido no se toca. Lo que sale del DOSSIER va a BORRADORES con el sufijo «previo …». No se borra nada.
  · La app solo renombra o mueve lo que ella misma escribió (queda anotado en el estado). Lo que la persona puso a mano no se toca.
  · Todo se escribe primero a un archivo temporal y luego se cambia de nombre: un corte a la mitad no deja archivos cortados.
  · Las rutas largas de Windows (más de 260 caracteres) llevan el prefijo «\\\\?\\».
  · Nada pasa a segundo plano: las funciones hacen lo que dicen y devuelven un informe de lo que hicieron.
"""
from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import re
import secrets as _secrets
import socket
import time
import unicodedata
import zipfile
from collections import OrderedDict
from collections.abc import MutableMapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import nexus_someter as ns

NOMBRE_RAIZ = "NEXUSCORE"
ESPACIOS = ("REGISTROS", "ESTANDAR")
TIPOS_TRAMITE = {"REGISTROS": ("RS Nuevo", "RS Renovación", "RS Modificación"), "ESTANDAR": ("Estándar semántico",)}
SUB_RECIBIDOS = "RECIBIDOS"
SUB_DOSSIER = ns.RAIZ                                   # «DOSSIER»
SUB_SOMETER = "SOMETER"
SUB_BORRADORES = "BORRADORES"
SUB_VARIOS = "VARIOS"
SUB_TRADUCCIONES = "TRADUCCIONES"                        # dentro de RECIBIDOS: las traducciones que sube la persona (se leen como traducciones)
SUB_INTERNO = ".nexuscore"
ARCH_ESTADO = "estado.json"
ARCH_ESTADO_PREV = "estado.prev.json"
ARCH_ANALISIS = "analisis.json"
ARCH_BLOQUEO = "bloqueo.json"
VERSION_ESTADO = 1
EXT_LEIBLES = ("pdf", "jpg", "jpeg", "png", "xlsx", "xlsm")
CARPETAS_DE_SALIDA = ("SOMETER", "BORRADORES", "VARIOS", "__MACOSX")      # de una carpeta DOSSIER solo se leen los documentos sueltos
MAX_ZIP_MB = 600
MAX_ZIP_ARCHIVOS = 300
MAX_HISTORIAL = 300
BLOQUEO_VENCE_S = 30 * 60                               # un trámite «en uso» sin señales en media hora se considera libre
RETIROS_SIN_CONFIRMAR = 3                               # más retiros que estos, y más de la mitad de lo organizado, piden confirmación


class ErrorEspacio(Exception):
    """Algo que la persona puede arreglar (carpeta que no existe, nombre vacío…): el mensaje se le muestra tal cual."""


class ErrorEstado(ErrorEspacio):
    """El estado guardado existe pero no se puede leer: no se sobrescribe, se pide decidir."""


def _ahora() -> str:
    return datetime.now().isoformat(timespec="seconds")


# =============================================================================================
#  Rutas (Windows: rutas largas) y escritura segura
# =============================================================================================
def _prefijo_largo(s: str, windows: bool) -> str:
    """En Windows, una ruta absoluta de 240 caracteres o más lleva el prefijo «\\\\?\\» (o «\\\\?\\UNC\\» si es de red): así pasa el límite de 260."""
    if not windows or s.startswith("\\\\?\\") or len(s) < 240:
        return s
    if s.startswith("\\\\"):
        return "\\\\?\\UNC\\" + s[2:].replace("/", "\\")
    if re.match(r"^[A-Za-z]:[\\/]", s):
        return "\\\\?\\" + s.replace("/", "\\")
    return s


def ruta_os(p) -> str:
    s = os.fspath(p)
    if os.name == "nt":
        s = os.path.abspath(s)
    return _prefijo_largo(s, os.name == "nt")


def _existe(p) -> bool:
    return os.path.exists(ruta_os(p))


def _es_archivo(p) -> bool:
    return os.path.isfile(ruta_os(p))


def _es_carpeta(p) -> bool:
    return os.path.isdir(ruta_os(p))


def _crear_dirs(p) -> None:
    os.makedirs(ruta_os(p), exist_ok=True)


def _listar(p) -> List[str]:
    try:
        return os.listdir(ruta_os(p))
    except OSError:
        return []


def _stat(p):
    return os.stat(ruta_os(p))


def _leer_bytes(p) -> bytes:
    with open(ruta_os(p), "rb") as f:
        return f.read()


def _tmp_junto_a(destino: Path) -> Path:
    return destino.with_name(f".nc-{os.getpid()}-{int(time.time() * 1000)}-{_secrets.token_hex(3)}.tmp")


def _escribir_atomico(destino: Path, datos: bytes) -> None:
    """Escribe a un archivo temporal de la misma carpeta y luego lo cambia de nombre: nunca queda un archivo a medias."""
    destino = Path(destino)
    _crear_dirs(destino.parent)
    tmp = _tmp_junto_a(destino)
    try:
        with open(ruta_os(tmp), "wb") as f:
            f.write(datos)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(ruta_os(tmp), ruta_os(destino))
    except BaseException:
        try:
            os.remove(ruta_os(tmp))
        except OSError:
            pass
        raise


def _copiar_atomico(origen: Path, destino: Path) -> None:
    destino = Path(destino)
    _crear_dirs(destino.parent)
    tmp = _tmp_junto_a(destino)
    try:
        with open(ruta_os(origen), "rb") as fi, open(ruta_os(tmp), "wb") as fo:
            while True:
                trozo = fi.read(4 * 1024 * 1024)
                if not trozo:
                    break
                fo.write(trozo)
            fo.flush()
            try:
                os.fsync(fo.fileno())
            except OSError:
                pass
        os.replace(ruta_os(tmp), ruta_os(destino))
    except BaseException:
        try:
            os.remove(ruta_os(tmp))
        except OSError:
            pass
        raise


def _mover(origen: Path, destino: Path) -> None:
    _crear_dirs(Path(destino).parent)
    os.replace(ruta_os(origen), ruta_os(destino))


def hash_archivo(p) -> str:
    """El mismo identificador que `nexus_someter.hash_corto`, leyendo el archivo por partes (sin cargarlo entero)."""
    h = hashlib.sha256()
    with open(ruta_os(p), "rb") as f:
        while True:
            trozo = f.read(4 * 1024 * 1024)
            if not trozo:
                break
            h.update(trozo)
    return h.hexdigest()[:16]


def _mismo_contenido(a: Path, b: Path) -> bool:
    try:
        if _stat(a).st_size != _stat(b).st_size:
            return False
        return hash_archivo(a) == hash_archivo(b)
    except OSError:
        return False


def _mismo_contenido_bytes(p: Path, datos: bytes) -> bool:
    try:
        if _stat(p).st_size != len(datos):
            return False
        return hash_archivo(p) == ns.hash_corto(datos)
    except OSError:
        return False


# =============================================================================================
#  Nombres de carpetas y archivos (válidos en Windows)
# =============================================================================================
_RESERVADOS = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_ILEGALES = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def limpiar_nombre_carpeta(texto, maximo: int = 70) -> str:
    """Un nombre de carpeta que Windows acepta: sin \\ / : * ? \" < > |, sin puntos ni espacios al final, y que no sea un nombre reservado (CON, NUL…)."""
    t = unicodedata.normalize("NFC", str(texto or ""))
    t = _ILEGALES.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    t = t[:maximo].strip(" .")
    if t.split(".")[0].upper() in _RESERVADOS:
        t = "_" + t
    return t


def nombre_archivo_seguro(nombre, maximo: int = 120) -> str:
    """El nombre de un archivo que llegó (sin carpetas): lo ilegal se quita y se acorta, conservando la extensión (en minúsculas)."""
    base = os.path.basename(str(nombre or "").replace("\\", "/"))
    m = re.match(r"^(.*?)(\.[A-Za-z0-9]{1,5})$", base)
    stem, ext = (m.group(1), m.group(2).lower()) if m else (base, "")
    stem = limpiar_nombre_carpeta(stem, max(maximo - len(ext), 8)) or "documento"
    return stem + ext


def clave_comparacion(texto) -> str:
    """Para saber si dos nombres son «el mismo»: sin mayúsculas, tildes, puntos ni espacios («RS. NUEVO - X» = «RS Nuevo - X»)."""
    return ns._norm(texto).replace(" ", "")


def _nombre_libre(carpeta: Path, nombre: str) -> str:
    """El nombre, o «nombre (2)», «nombre (3)»… si ya existe en la carpeta (Windows no distingue mayúsculas)."""
    existentes = {n.lower() for n in _listar(carpeta)}
    if nombre.lower() not in existentes:
        return nombre
    stem, ext = os.path.splitext(nombre)
    k = 2
    while f"{stem} ({k}){ext}".lower() in existentes:
        k += 1
    return f"{stem} ({k}){ext}"


# =============================================================================================
#  Configuración (dónde está NEXUSCORE) y modo PC
# =============================================================================================
def ruta_config() -> Path:
    env = os.environ.get("NEXUSCORE_CONFIG")
    return Path(env) if env else Path.home() / ".nexuscore" / "config.json"


def leer_config() -> dict:
    try:
        d = json.loads(Path(ruta_config()).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def guardar_config(**cambios) -> None:
    c = leer_config()
    c.update(cambios)
    p = Path(ruta_config())
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                                              # recordar la carpeta es una comodidad: si no se puede, se vuelve a escribir


def _verdadero(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "si", "sí", "yes", "on", "x")


def _de_secretos(secretos, clave):
    try:
        return secretos.get(clave) if secretos else None
    except Exception:                                      # noqa: BLE001
        return None


def modo_pc(secretos=None) -> bool:
    """¿La app corre en un PC con acceso a las carpetas de la persona? Solo si se pidió: la variable NEXUSCORE_MODO_PC, `modo_pc` en los secretos o en la
    configuración. En la nube nunca (ahí el disco es del servidor, no de la persona)."""
    if _verdadero(os.environ.get("NEXUSCORE_MODO_PC", "")):
        return True
    if _verdadero(_de_secretos(secretos, "modo_pc") or ""):
        return True
    return _verdadero(leer_config().get("modo_pc", ""))


def raiz_guardada(secretos=None) -> str:
    return str(os.environ.get("NEXUSCORE_RAIZ") or _de_secretos(secretos, "nexuscore_raiz") or leer_config().get("raiz") or "").strip()


def es_raiz(ruta) -> bool:
    p = Path(ruta)
    return any(_es_carpeta(p / e) for e in ESPACIOS)


def preparar_raiz(ruta) -> Path:
    """Crea (si falta) la carpeta NEXUSCORE con ESTANDAR y REGISTROS. Pide una ruta completa."""
    texto = str(ruta or "").strip().strip('"')
    if not texto:
        raise ErrorEspacio("Escribe la ruta de la carpeta NEXUSCORE.")
    p = Path(texto).expanduser()
    if not p.is_absolute():
        raise ErrorEspacio("La ruta debe ser completa (por ejemplo «G:\\…\\NEXUSCORE»).")
    try:
        _crear_dirs(p)
        for e in ESPACIOS:
            _crear_dirs(p / e)
    except OSError as ex:
        raise ErrorEspacio(f"No pude crear la carpeta: {ex}") from ex
    return p


# =============================================================================================
#  Listar y crear: espacio → cliente → año → trámite
# =============================================================================================
def _subcarpetas(padre: Path) -> List[str]:
    nombres = [n for n in _listar(padre) if not n.startswith(".") and _es_carpeta(padre / n)]
    return sorted(nombres, key=lambda x: ns._norm(x))


def listar_clientes(raiz, espacio: str) -> List[str]:
    return _subcarpetas(Path(raiz) / espacio)


def listar_anios(raiz, espacio: str, cliente: str) -> List[str]:
    return sorted(_subcarpetas(Path(raiz) / espacio / cliente), reverse=True)


def listar_tramites(raiz, espacio: str, cliente: str, anio: str) -> List[str]:
    return _subcarpetas(Path(raiz) / espacio / cliente / anio)


def _hermano(padre: Path, nombre: str) -> Optional[str]:
    """La carpeta que ya existe con ese nombre (aunque cambien mayúsculas, tildes o puntos), para no duplicar clientes ni trámites."""
    clave = clave_comparacion(nombre)
    if not clave:
        return None
    for n in _subcarpetas(padre):
        if clave_comparacion(n) == clave:
            return n
    return None


def nombre_tramite(tipo: str, nombre: str) -> str:
    """«RS Nuevo - NOMBRE DEL REGISTRO»."""
    n = limpiar_nombre_carpeta(nombre, 50)
    if not n:
        raise ErrorEspacio("Escribe el nombre del trámite (por ejemplo el del producto).")
    t = limpiar_nombre_carpeta(tipo, 30)
    return f"{t} - {n}" if t else n


@dataclass
class Tramite:
    ruta: Path
    espacio: str = ""
    cliente: str = ""
    anio: str = ""
    carpeta: str = ""
    raiz: Optional[Path] = None

    @property
    def recibidos(self) -> Path:
        return self.ruta / SUB_RECIBIDOS

    @property
    def dossier(self) -> Path:
        return self.ruta / SUB_DOSSIER

    @property
    def someter(self) -> Path:
        return self.dossier / SUB_SOMETER

    @property
    def borradores(self) -> Path:
        return self.dossier / SUB_BORRADORES

    @property
    def varios(self) -> Path:
        return self.dossier / SUB_VARIOS

    @property
    def interno(self) -> Path:
        return self.ruta / SUB_INTERNO

    @property
    def etiqueta(self) -> str:
        return " · ".join(x for x in (self.cliente, self.anio, self.carpeta) if x) or self.ruta.name

    @property
    def producto_sugerido(self) -> str:
        """Lo que va después del tipo en el nombre de la carpeta («RS Nuevo - EQUIPO EJEMPLO» → «EQUIPO EJEMPLO»)."""
        c = self.carpeta or self.ruta.name
        return c.split(" - ", 1)[1].strip() if " - " in c else ""

    def rel(self, p) -> str:
        """La ruta relativa a la carpeta del trámite, con «/» (así se guarda en el estado)."""
        return Path(p).relative_to(self.ruta).as_posix()

    def abs(self, rel: str) -> Path:
        partes = [x for x in str(rel).replace("\\", "/").split("/") if x]
        if not partes or any(x in (".", "..") for x in partes) or re.match(r"^[A-Za-z]:$", partes[0]):
            raise ErrorEspacio(f"Ruta no válida en el estado guardado: «{rel}».")
        return self.ruta.joinpath(*partes)


def asegurar_carpetas(t: Tramite) -> Tramite:
    """Crea las carpetas que falten del trámite (sin tocar nada de lo que ya hay)."""
    try:
        for p in (t.ruta, t.recibidos, t.dossier, t.someter, t.borradores, t.varios, t.interno):
            _crear_dirs(p)
    except OSError as ex:
        raise ErrorEspacio(f"No pude crear las carpetas del trámite: {ex}") from ex
    return t


def crear_tramite(raiz, espacio: str, cliente: str, anio, tipo: str, nombre: str) -> Tramite:
    """Crea (o reutiliza, si ya existe uno con el mismo nombre) la carpeta del trámite con todo lo que lleva. Idempotente."""
    raiz = Path(raiz)
    if espacio not in ESPACIOS:
        raise ErrorEspacio(f"El espacio debe ser uno de: {', '.join(ESPACIOS)}.")
    cl = limpiar_nombre_carpeta(cliente, 60)
    if not cl:
        raise ErrorEspacio("Escribe el nombre del cliente.")
    an_ = limpiar_nombre_carpeta(str(anio), 10)
    if not re.fullmatch(r"\d{4}", an_):
        raise ErrorEspacio("El año debe tener cuatro cifras (por ejemplo 2026).")
    cl = _hermano(raiz / espacio, cl) or cl
    an_ = _hermano(raiz / espacio / cl, an_) or an_
    carpeta = nombre_tramite(tipo, nombre)
    carpeta = _hermano(raiz / espacio / cl / an_, carpeta) or carpeta
    return asegurar_carpetas(Tramite(ruta=raiz / espacio / cl / an_ / carpeta, espacio=espacio, cliente=cl, anio=an_, carpeta=carpeta, raiz=raiz))


def existe_carpeta(ruta) -> bool:
    """¿Esa ruta completa es una carpeta que existe? (sin crear nada)"""
    try:
        p = Path(str(ruta or "").strip().strip('"')).expanduser()
        return bool(str(ruta or "").strip()) and p.is_absolute() and _es_carpeta(p)
    except (OSError, ValueError):
        return False


def es_guiado(t: Tramite) -> bool:
    """¿La pantalla guiada (documentos → traducciones → SOMETER → auditor) sirve para este trámite? Es la del registro nuevo: ni ESTANDAR ni las renovaciones o modificaciones."""
    if t.espacio == "ESTANDAR":
        return False
    clave = clave_comparacion(t.carpeta or t.ruta.name)
    return not any(clave.startswith(clave_comparacion(x)) for x in ("RS Renovación", "RS Modificación", "Estándar semántico"))


def abrir_carpeta(ruta) -> Tramite:
    """Abre como trámite una carpeta que ya existe (por ejemplo, una de las de antes en Drive). Solo agrega las subcarpetas que falten."""
    texto = str(ruta or "").strip().strip('"')
    p = Path(texto).expanduser()
    if not texto or not p.is_absolute() or not _es_carpeta(p):
        raise ErrorEspacio("No encuentro esa carpeta. Escribe la ruta completa de la carpeta del trámite.")
    anio = p.parent.name if re.fullmatch(r"\d{4}", p.parent.name) else ""
    cliente = p.parent.parent.name if anio else ""
    espacio = p.parent.parent.parent.name if anio and p.parent.parent.parent.name in ESPACIOS else ""
    raiz = p.parent.parent.parent.parent if espacio else None
    return asegurar_carpetas(Tramite(ruta=p, espacio=espacio, cliente=cliente, anio=anio, carpeta=p.name, raiz=raiz))


# =============================================================================================
#  Lo que se saca del DOSSIER: BORRADORES («previo …»), nunca la papelera
# =============================================================================================
def a_borradores(t: Tramite, ruta: Path, motivo: str, conservar_nombre: bool = False) -> Optional[Path]:
    """Mueve un archivo a DOSSIER/BORRADORES como «<nombre> previo <motivo>.<ext>» (o con su mismo nombre si ya lleva su versión). No lo borra.
    Devuelve el nuevo lugar, o None si el archivo ya no estaba."""
    ruta = Path(ruta)
    if not _es_archivo(ruta):
        return None
    stem, ext = os.path.splitext(ruta.name)
    if conservar_nombre or re.search(r"\bprevio\b", stem):
        nombre = ruta.name
    else:
        nombre = limpiar_nombre_carpeta(f"{stem} previo {motivo}", 140) + ext
    _crear_dirs(t.borradores)
    libre = _nombre_libre(t.borradores, nombre)
    _mover(ruta, t.borradores / libre)
    return t.borradores / libre


# =============================================================================================
#  Estado guardado
# =============================================================================================
def estado_vacio(t: Tramite) -> dict:
    return {"version": VERSION_ESTADO, "creado": _ahora(), "actualizado": _ahora(),
            "tramite": {"espacio": t.espacio, "cliente": t.cliente, "anio": t.anio, "carpeta": t.carpeta},
            "entrada": {},                  # lo elegido en la pantalla (riesgo, modalidad, producto…)
            "recibidos": {},                # ruta relativa -> {id, nombre, tamano, mtime_ns, hash, normalizado, retirado, origen, leido}
            "asignaciones": [],             # cada documento: a qué ítem va, idioma, si es traducción…
            "firma_trad": {},               # lo que la persona confirmó de las traducciones oficiales
            "firma_form": {},               # lo que confirmó de las firmas del formulario
            "firma_manuales": {},           # lo que confirmó de la firma de la declaración de manuales
            "veredictos": {},               # lo que dijeron los agentes de documento
            "formulario": {"xlsx": "", "pdf": ""},
            "dossier": {},                  # id -> {nombre, tamano, hash}: lo que la app escribió en DOSSIER (solo eso puede renombrar o mover)
            "formularios_escritos": [],     # las copias de trabajo del formulario que la app dejó en DOSSIER (no son archivos nuevos de la persona)
            "entregas": [],                 # las versiones armadas
            "historial": []}


def _migrar(d: dict, t: Tramite) -> dict:
    base = estado_vacio(t)
    for k, v in base.items():
        d.setdefault(k, v)
    if not isinstance(d.get("formulario"), dict):
        d["formulario"] = {"xlsx": "", "pdf": ""}
    for k in ("xlsx", "pdf"):
        d["formulario"].setdefault(k, "")
    return d


def cargar_estado(t: Tramite) -> dict:
    """El estado guardado, o uno vacío si el trámite es nuevo. Si hay uno pero no se puede leer (ni su copia anterior), avisa en vez de empezar de cero."""
    habia = False
    for nombre in (ARCH_ESTADO, ARCH_ESTADO_PREV):
        p = t.interno / nombre
        if not _es_archivo(p):
            continue
        habia = True
        try:
            d = json.loads(_leer_bytes(p).decode("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            return _migrar(d, t)
    if habia:
        raise ErrorEstado("Lo guardado de este trámite (.nexuscore) está dañado y no lo pude leer. No lo borré: pídele a quien administra la app que lo revise, o empieza de nuevo "
                          "moviendo la carpeta «.nexuscore» a otro lugar (los documentos de RECIBIDOS y DOSSIER no se pierden).")
    return estado_vacio(t)


def guardar_estado(t: Tramite, estado: dict) -> None:
    estado["actualizado"] = _ahora()
    estado["historial"] = estado.get("historial", [])[-MAX_HISTORIAL:]
    actual = t.interno / ARCH_ESTADO
    if _es_archivo(actual):
        try:
            _copiar_atomico(actual, t.interno / ARCH_ESTADO_PREV)
        except OSError:
            pass
    _escribir_atomico(actual, json.dumps(estado, ensure_ascii=False, indent=1, default=str).encode("utf-8"))


def anotar(estado: dict, texto: str, usuario: str = "") -> None:
    estado.setdefault("historial", []).append({"cuando": _ahora(), "quien": usuario, "texto": texto})


def _campos(cls) -> set:
    return {f.name for f in dataclasses.fields(cls)}


def analisis_a_dict(an: "ns.Analisis") -> dict:
    return dataclasses.asdict(an)


def analisis_de_dict(d: dict) -> "ns.Analisis":
    d = dict(d or {})
    nom = ns.Nombre(**{k: v for k, v in (d.pop("nombre_parseado", None) or {}).items() if k in _campos(ns.Nombre)})
    an = ns.Analisis(**{k: v for k, v in d.items() if k in _campos(ns.Analisis)})
    an.nombre_parseado = nom
    return an


def asignacion_a_dict(a: "ns.Asignacion") -> dict:
    return dataclasses.asdict(a)


def asignacion_de_dict(d: dict) -> "ns.Asignacion":
    return ns.Asignacion(**{k: v for k, v in (d or {}).items() if k in _campos(ns.Asignacion)})


def cargar_analisis(t: Tramite) -> Dict[str, dict]:
    p = t.interno / ARCH_ANALISIS
    if not _es_archivo(p):
        return {}
    try:
        d = json.loads(_leer_bytes(p).decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def guardar_analisis(t: Tramite, analisis: Dict[str, dict]) -> None:
    _escribir_atomico(t.interno / ARCH_ANALISIS, json.dumps(analisis, ensure_ascii=False, default=str).encode("utf-8"))


# =============================================================================================
#  Lo recibido: id -> bytes, leído del disco cuando se pide
# =============================================================================================
class ArchivosEnDisco(MutableMapping):
    """El mismo contrato que el diccionario `id -> bytes` de la pantalla, pero los archivos viven en la carpeta del trámite y se leen cuando se piden
    (un trámite de cientos de MB no se carga entero en memoria al abrirlo). Borrar un id no borra el archivo: lo marca como retirado.
    Se guarda tal como llegó en RECIBIDOS; solo si hubo que reparar un PDF, la versión reparada queda en `.nexuscore/normalizados`."""

    def __init__(self, t: Tramite, estado: dict, tope_cache_mb: int = 256):
        self.t = t
        self.estado = estado
        self.an: Dict[str, Any] = {}
        self._cache: "OrderedDict[str, bytes]" = OrderedDict()
        self._tope = int(tope_cache_mb) * 1024 * 1024
        self._en_cache = 0
        self._indice: Dict[str, str] = {}
        self.reindexar()

    def reindexar(self) -> None:
        self._indice = {r["id"]: rel for rel, r in self.estado["recibidos"].items() if r.get("id") and not r.get("retirado")}

    def registro(self, id_: str) -> dict:
        return self.estado["recibidos"][self._indice[id_]]

    def relativa(self, id_: str) -> str:
        return self._indice[id_]

    def ruta_de(self, id_: str) -> Path:
        """Dónde está en el disco el contenido que se usa para ese id (el reparado, si hubo que repararlo)."""
        rel = self._indice[id_]
        if self.estado["recibidos"][rel].get("normalizado"):
            return self.t.interno / "normalizados" / f"{id_}.pdf"
        return self.t.abs(rel)

    def _guardar_en_cache(self, id_: str, datos: bytes) -> None:
        if len(datos) > self._tope:
            return
        self._cache[id_] = datos
        self._cache.move_to_end(id_)
        self._en_cache += len(datos)
        while self._en_cache > self._tope and self._cache:
            _, viejo = self._cache.popitem(last=False)
            self._en_cache -= len(viejo)

    def __getitem__(self, id_: str) -> bytes:
        if id_ not in self._indice:
            raise KeyError(id_)
        if id_ in self._cache:
            self._cache.move_to_end(id_)
            return self._cache[id_]
        try:
            datos = _leer_bytes(self.ruta_de(id_))
        except OSError as ex:
            raise KeyError(id_) from ex
        self._guardar_en_cache(id_, datos)
        return datos

    def __contains__(self, id_) -> bool:
        return id_ in self._indice and _es_archivo(self.ruta_de(id_))

    def __iter__(self):
        return iter(list(self._indice))

    def __len__(self) -> int:
        return len(self._indice)

    def __setitem__(self, id_: str, datos: bytes) -> None:
        an = self.an.get(id_)
        self.agregar(id_, getattr(an, "nombre", "") or f"{id_}.pdf", datos)

    def __delitem__(self, id_: str) -> None:
        self.retirar(id_)

    def pop(self, id_, *defecto):
        if id_ in self._indice:
            self.retirar(id_)
            return None
        if defecto:
            return defecto[0]
        raise KeyError(id_)

    def agregar(self, id_: str, nombre: str, datos: bytes, crudo: Optional[bytes] = None, rel: Optional[str] = None, sub: str = "") -> str:
        """Guarda un documento nuevo. `datos`: lo que se usa (ya reparado, si hizo falta); `crudo`: tal como llegó. `rel`: si el archivo ya está en la carpeta
        (la persona lo puso a mano), no se copia: solo se anota. `sub`: subcarpeta de RECIBIDOS (por ejemplo, el nombre del ZIP del que salió)."""
        crudo_b = crudo if crudo is not None else datos
        if rel is None:
            carpeta = self.t.recibidos / limpiar_nombre_carpeta(sub, 40) if sub else self.t.recibidos
            libre = _nombre_libre(carpeta, nombre_archivo_seguro(nombre))
            ruta = carpeta / libre
            _escribir_atomico(ruta, crudo_b)
            rel = self.t.rel(ruta)
        else:
            ruta = self.t.abs(rel)
        reparado = crudo is not None and crudo != datos
        if reparado:
            _escribir_atomico(self.t.interno / "normalizados" / f"{id_}.pdf", datos)
        st_ = _stat(ruta)
        self.estado["recibidos"][rel] = {"id": id_, "nombre": nombre, "tamano": st_.st_size, "mtime_ns": st_.st_mtime_ns, "hash": ns.hash_corto(crudo_b),
                                         "normalizado": bool(reparado), "retirado": False, "leido": _ahora(),
                                         "origen": "dossier" if rel.startswith(SUB_DOSSIER + "/") else "recibidos"}
        self._indice[id_] = rel
        return rel

    def retirar(self, id_: str) -> None:
        rel = self._indice.pop(id_)
        self.estado["recibidos"][rel]["retirado"] = True
        dato = self._cache.pop(id_, None)
        if dato is not None:
            self._en_cache -= len(dato)

    def restaurar(self, rel: str) -> str:
        r = self.estado["recibidos"][rel]
        r["retirado"] = False
        self._indice[r["id"]] = rel
        return r["id"]

    def faltantes(self) -> List[str]:
        """Los documentos cuyo archivo ya no está en la carpeta (alguien lo movió o lo borró a mano)."""
        return [i for i in self._indice if not _es_archivo(self.ruta_de(i))]


# =============================================================================================
#  Qué hay nuevo en la carpeta
# =============================================================================================
def _ignorable(nombre: str) -> bool:
    n = nombre.lower()
    return n.startswith(".") or n.startswith("~$") or n in ("thumbs.db", "desktop.ini") or n.endswith(".tmp") or n.endswith(".crdownload")


def _extension(nombre: str) -> str:
    return nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""


def _es_salida_generada(nombre: str) -> bool:
    """El dossier foliado y el plan de folios que armó la app: no son documentos de entrada."""
    mayus = ns._sin_tildes(nombre).upper()
    return "FOLIADO" in mayus or mayus.startswith("PLAN DE FOLIOS") or mayus.startswith("PLAN_DE_FOLIOS")


def _recorrer(t: Tramite) -> Iterable[Tuple[str, Path]]:
    """(ruta relativa, ruta) de los archivos que pueden ser documentos: todo lo de RECIBIDOS y lo suelto en DOSSIER (no SOMETER, BORRADORES ni VARIOS)."""
    base = ruta_os(t.recibidos)
    for carpeta, subs, archivos in os.walk(base):
        subs[:] = sorted(s for s in subs if not s.startswith("."))
        for a in sorted(archivos):
            if _ignorable(a):
                continue
            p = Path(carpeta.replace("\\\\?\\", "", 1) if carpeta.startswith("\\\\?\\") else carpeta) / a
            try:
                yield t.rel(p), p
            except ValueError:
                continue
    for a in sorted(_listar(t.dossier)):
        p = t.dossier / a
        if _ignorable(a) or not _es_archivo(p) or _es_salida_generada(a):
            continue
        yield t.rel(p), p


def detectar_nuevos(t: Tramite, estado: dict) -> List[dict]:
    """Los archivos de la carpeta que la app todavía no leyó (o que cambiaron desde que los leyó). No lee su contenido, salvo para confirmar un cambio."""
    conocidos = estado["recibidos"]
    propios = {f"{SUB_DOSSIER}/{r['nombre']}" for r in estado.get("dossier", {}).values()}
    propios.update(estado.get("formularios_escritos", []))
    for e in estado.get("entregas", []):
        propios.update(f"{SUB_DOSSIER}/{x}" for x in e.get("archivos", []))
    for k in ("xlsx", "pdf"):
        if estado.get("formulario", {}).get(k):
            propios.add(estado["formulario"][k])
    salida = []
    for rel, p in _recorrer(t):
        if rel in propios and rel not in conocidos:
            continue
        ext = _extension(p.name)
        if ext not in EXT_LEIBLES and ext != "zip":
            continue
        try:
            st_ = _stat(p)
        except OSError:
            continue
        rec = conocidos.get(rel)
        if rec is not None:
            if rec.get("tamano") == st_.st_size and rec.get("mtime_ns") == st_.st_mtime_ns:
                continue
            try:
                if hash_archivo(p) == rec.get("hash"):                   # solo cambió la fecha: es el mismo contenido
                    rec["mtime_ns"], rec["tamano"] = st_.st_mtime_ns, st_.st_size
                    continue
            except OSError:
                continue
        salida.append({"rel": rel, "nombre": p.name, "tamano": st_.st_size, "mtime_ns": st_.st_mtime_ns, "cambio": rec is not None, "zip": ext == "zip"})
    return salida


def documentos_de_zip(datos: bytes, nombre_zip: str, avisos: List[str]) -> List[Tuple[str, bytes]]:
    """Los documentos sueltos de un ZIP (PDF, fotos y Excel); se saltan SOMETER, BORRADORES y VARIOS, el dossier ya foliado y el plan de folios. Con los mismos
    límites de tamaño que la carga en línea."""
    salida: List[Tuple[str, bytes]] = []
    try:
        z = zipfile.ZipFile(io.BytesIO(datos))
    except Exception:                                                    # noqa: BLE001
        avisos.append(f"No pude abrir «{nombre_zip}» como ZIP.")
        return salida
    total, omitidos = 0, 0
    for info in z.infolist():
        if info.is_dir():
            continue
        partes = [p for p in info.filename.replace("\\", "/").split("/") if p]
        if not partes or any(p.upper() in CARPETAS_DE_SALIDA for p in partes[:-1]):
            continue
        base = partes[-1]
        if _ignorable(base) or _extension(base) not in EXT_LEIBLES or _es_salida_generada(base):
            continue
        total += info.file_size
        if total > MAX_ZIP_MB * 1024 * 1024 or len(salida) >= MAX_ZIP_ARCHIVOS:
            omitidos += 1
            continue
        try:
            salida.append((base, z.read(info)))
        except Exception:                                                # noqa: BLE001
            avisos.append(f"No pude leer «{base}» dentro de «{nombre_zip}».")
    if omitidos:
        avisos.append(f"«{nombre_zip}» trae demasiado (más de {MAX_ZIP_MB} MB o {MAX_ZIP_ARCHIVOS} archivos): dejé {omitidos} archivo(s) fuera. Ponlos aparte en RECIBIDOS.")
    if not salida and not omitidos:
        avisos.append(f"«{nombre_zip}» no trae documentos sueltos (PDF, fotos o Excel) fuera de SOMETER, BORRADORES y VARIOS.")
    return salida


def expandir_zip(t: Tramite, estado: dict, rel: str, avisos: List[str]) -> int:
    """Abre un ZIP de RECIBIDOS en una subcarpeta con su nombre (el ZIP se queda) y lo anota como ya abierto. Devuelve cuántos documentos sacó."""
    ruta = t.abs(rel)
    try:
        datos = _leer_bytes(ruta)
    except OSError as ex:
        avisos.append(f"No pude leer «{ruta.name}»: {ex}")
        return 0
    docs = documentos_de_zip(datos, ruta.name, avisos)
    carpeta = ruta.parent / limpiar_nombre_carpeta(os.path.splitext(ruta.name)[0], 40)
    for nombre, contenido in docs:
        destino = carpeta / _nombre_libre(carpeta, nombre_archivo_seguro(nombre))
        _escribir_atomico(destino, contenido)
    st_ = _stat(ruta)
    estado["recibidos"][rel] = {"id": "", "nombre": ruta.name, "tamano": st_.st_size, "mtime_ns": st_.st_mtime_ns, "hash": ns.hash_corto(datos), "normalizado": False,
                                "retirado": False, "leido": _ahora(), "origen": "zip", "expandido": len(docs)}
    return len(docs)


def anotar_sin_id(estado: dict, rel: str, ruta: Path, nota: str, hash_: str = "") -> None:
    """Un archivo que se vio pero no entra (repetido, ilegible): se anota para no volver a avisar de él cada vez."""
    st_ = _stat(ruta)
    estado["recibidos"][rel] = {"id": "", "nombre": ruta.name, "tamano": st_.st_size, "mtime_ns": st_.st_mtime_ns, "hash": hash_, "normalizado": False,
                                "retirado": False, "leido": _ahora(), "origen": "disco", "nota": nota}


# =============================================================================================
#  DOSSIER: las copias con el nombre de Tree
# =============================================================================================
@dataclass
class InformeSync:
    copiados: List[str] = field(default_factory=list)
    renombrados: List[Tuple[str, str]] = field(default_factory=list)
    retirados: List[str] = field(default_factory=list)
    sin_cambio: int = 0
    fallos: List[Tuple[str, str]] = field(default_factory=list)
    sugerencias: List[str] = field(default_factory=list)
    requiere_confirmacion: bool = False
    retiros_pendientes: List[str] = field(default_factory=list)

    @property
    def hizo_algo(self) -> bool:
        return bool(self.copiados or self.renombrados or self.retirados)


def sincronizar_dossier(t: Tramite, estado: dict, store: ArchivosEnDisco, deseados: Dict[str, str], confirmado: bool = False) -> InformeSync:
    """Deja en DOSSIER una copia de cada documento con su nombre de Tree (`deseados`: id → «4. CVL EN.pdf»). Solo toca lo que la app escribió antes:
    lo que la persona puso a mano en DOSSIER no se renombra ni se mueve. Lo que sale va a BORRADORES. Si habría que retirar demasiado de golpe, no hace nada y pide confirmación."""
    inf = InformeSync()
    propios: Dict[str, dict] = estado.setdefault("dossier", {})
    a_retirar = [i for i in propios if i not in deseados]
    if len(a_retirar) > RETIROS_SIN_CONFIRMAR and len(a_retirar) > len(propios) / 2 and not confirmado:
        inf.requiere_confirmacion = True
        inf.retiros_pendientes = [propios[i]["nombre"] for i in a_retirar]
        return inf
    for i in a_retirar:                                                   # 1) lo que ya no va
        rec = propios[i]
        ruta = t.dossier / rec["nombre"]
        retirado = i not in store._indice
        try:
            a_borradores(t, ruta, "retirado" if retirado else "sin asignar")
        except OSError as ex:
            inf.fallos.append((rec["nombre"], f"No pude moverlo a BORRADORES ({ex}). ¿Está abierto en otro programa?"))
            continue
        propios.pop(i)
        inf.retirados.append(rec["nombre"])
    renombres: List[Tuple[str, str, str]] = []                              # 2) lo que cambió de nombre: en dos tiempos, para que dos documentos puedan intercambiar nombres
    for i, nombre in deseados.items():
        if i not in store._indice:
            continue
        rel_fuente = store.relativa(i)
        rec_f = estado["recibidos"][rel_fuente]
        if rec_f.get("origen") == "dossier":                              # lo puso la persona en DOSSIER: no se toca, solo se sugiere
            actual = rel_fuente.split("/", 1)[1]
            if actual.lower() != nombre.lower():
                inf.sugerencias.append(f"«{actual}» podría llamarse «{nombre}».")
            continue
        rec = propios.get(i)
        if rec and rec["nombre"] != nombre and _es_archivo(t.dossier / rec["nombre"]):
            renombres.append((i, rec["nombre"], nombre))
    temporales: Dict[str, Path] = {}
    for i, viejo, _nuevo in renombres:
        tmp = t.dossier / f".nc-ren-{_secrets.token_hex(4)}.tmp"
        try:
            _mover(t.dossier / viejo, tmp)
            temporales[i] = tmp
        except OSError as ex:
            inf.fallos.append((viejo, f"No pude cambiarle el nombre ({ex}). ¿Está abierto en otro programa?"))
    for i, viejo, nuevo in renombres:
        if i not in temporales:
            continue
        libre = nuevo if not _existe(t.dossier / nuevo) else _nombre_libre(t.dossier, nuevo)
        try:
            _mover(temporales[i], t.dossier / libre)
        except OSError as ex:
            try:
                _mover(temporales[i], t.dossier / viejo)                      # que no quede con nombre temporal
            except OSError:
                pass
            inf.fallos.append((viejo, f"No pude cambiarle el nombre ({ex})."))
            continue
        propios[i]["nombre"] = libre
        inf.renombrados.append((viejo, libre))
    for i, nombre in deseados.items():                                        # 3) lo que falta: copiarlo
        if i not in store._indice:
            continue
        rel_fuente = store.relativa(i)
        rec_f = estado["recibidos"][rel_fuente]
        if rec_f.get("origen") == "dossier":
            continue
        rec = propios.get(i)
        if rec and _es_archivo(t.dossier / rec["nombre"]):
            inf.sin_cambio += 1
            continue
        fuente = store.ruta_de(i)
        if not _es_archivo(fuente):
            inf.fallos.append((nombre, "El documento ya no está en RECIBIDOS."))
            continue
        destino_nombre = nombre
        if _es_archivo(t.dossier / nombre):
            if _mismo_contenido(fuente, t.dossier / nombre):                  # ya está (se cortó a la mitad la vez anterior): se adopta
                propios[i] = {"nombre": nombre, "tamano": _stat(t.dossier / nombre).st_size, "hash": rec_f.get("hash", "")}
                inf.sin_cambio += 1
                continue
            destino_nombre = _nombre_libre(t.dossier, nombre)
            inf.sugerencias.append(f"Ya había un archivo distinto llamado «{nombre}»: guardé el documento como «{destino_nombre}».")
        try:
            _copiar_atomico(fuente, t.dossier / destino_nombre)
        except OSError as ex:
            inf.fallos.append((nombre, f"No pude copiarlo a DOSSIER ({ex})."))
            continue
        propios[i] = {"nombre": destino_nombre, "tamano": _stat(t.dossier / destino_nombre).st_size, "hash": rec_f.get("hash", "")}
        inf.copiados.append(destino_nombre)
    return inf


# =============================================================================================
#  El formulario: vive en la carpeta y se lee de nuevo cada vez (la persona lo edita en Excel)
# =============================================================================================
def leer_formulario(t: Tramite, estado: dict, tipo: str) -> Optional[Tuple[str, bytes]]:
    rel = (estado.get("formulario") or {}).get(tipo, "")
    if not rel:
        return None
    try:
        p = t.abs(rel)
        return p.name, _leer_bytes(p)
    except (OSError, ErrorEspacio):
        return None


def firma_formulario(t: Tramite, estado: dict, tipo: str) -> Tuple[int, int]:
    """(tamaño, fecha) del formulario en el disco: para saber si cambió sin leerlo entero."""
    rel = (estado.get("formulario") or {}).get(tipo, "")
    try:
        s = _stat(t.abs(rel)) if rel else None
    except (OSError, ErrorEspacio):
        s = None
    return (s.st_size, s.st_mtime_ns) if s else (0, 0)


def fijar_formulario(t: Tramite, estado: dict, tipo: str, nombre: str, datos: bytes, rel: Optional[str] = None, producto: str = "") -> str:
    """Deja el formulario (Excel o PDF) como el de este trámite.
    · Llegó por la pantalla (`rel` vacío): se guarda tal cual en RECIBIDOS y se deja una copia de trabajo en DOSSIER con el nombre «1. FORMULARIO RSN <producto>».
    · Ya estaba en RECIBIDOS (`rel`): se hace la copia de trabajo en DOSSIER.
    · La persona lo puso en DOSSIER (`rel`): solo se anota dónde está (es el de trabajo).
    La copia de trabajo anterior, si era distinta, va a BORRADORES. Devuelve la ruta relativa del formulario de trabajo."""
    escritos = estado.setdefault("formularios_escritos", [])
    if rel is not None and rel.startswith(SUB_DOSSIER + "/"):
        anterior = estado["formulario"].get(tipo, "")
        if anterior and anterior != rel and anterior in escritos:                  # la copia de trabajo que dejó la app queda reemplazada por la de la persona
            try:
                a_borradores(t, t.abs(anterior), "reemplazo del formulario")
            except (OSError, ErrorEspacio):
                pass
        estado["formulario"][tipo] = rel
        return rel
    if rel is None:
        libre = _nombre_libre(t.recibidos, nombre_archivo_seguro(nombre))
        _escribir_atomico(t.recibidos / libre, datos)
        rel = t.rel(t.recibidos / libre)
    if rel not in estado["recibidos"]:
        anotar_sin_id(estado, rel, t.abs(rel), "formulario", ns.hash_corto(datos))
    trabajo = t.dossier / ns.nombre_formulario(producto or t.producto_sugerido, _extension(nombre) or ("pdf" if tipo == "pdf" else "xlsx"))
    if _es_archivo(trabajo) and not _mismo_contenido_bytes(trabajo, datos):
        a_borradores(t, trabajo, "reemplazo del formulario")
    if not _es_archivo(trabajo):
        _escribir_atomico(trabajo, datos)
    if t.rel(trabajo) not in escritos:
        escritos.append(t.rel(trabajo))
    estado["formulario"][tipo] = t.rel(trabajo)
    return estado["formulario"][tipo]


def guardar_subido(t: Tramite, estado: dict, nombre: str, datos: bytes, sub: str = "", avisos: Optional[List[str]] = None) -> Optional[str]:
    """Guarda en RECIBIDOS, tal como llegó, un archivo que se subió por la pantalla (`sub`: subcarpeta de RECIBIDOS). Si ya había uno con el mismo nombre y el mismo contenido,
    no lo repite (None). Devuelve su ruta relativa; la lectura la hace después «lo nuevo» (la misma que para lo que la persona deja a mano)."""
    seguro = nombre_archivo_seguro(nombre)
    h = ns.hash_corto(datos)
    for r in estado["recibidos"].values():
        if r.get("hash") == h and not r.get("retirado") and nombre_archivo_seguro(r.get("nombre", "")).lower() == seguro.lower():
            if avisos is not None:
                avisos.append(f"«{nombre}» ya estaba en el trámite: no lo repetí.")
            return None
    carpeta = t.recibidos / limpiar_nombre_carpeta(sub, 40) if sub else t.recibidos
    ruta = carpeta / _nombre_libre(carpeta, seguro)
    _escribir_atomico(ruta, datos)
    return t.rel(ruta)


def leer_archivo(t: Tramite, rel: str) -> bytes:
    """El contenido de un archivo de la carpeta del trámite (por su ruta relativa)."""
    return _leer_bytes(t.abs(rel))


def es_traduccion_subida(rel: str) -> bool:
    """¿El archivo está en RECIBIDOS/TRADUCCIONES? Ahí van las traducciones que sube la persona; se leen como traducciones."""
    return rel.replace("\\", "/").startswith(f"{SUB_RECIBIDOS}/{SUB_TRADUCCIONES}/")


def retirados(estado: dict) -> List[Tuple[str, str]]:
    """(ruta relativa, nombre) de los documentos que la persona quitó del trámite: siguen en RECIBIDOS y se pueden volver a incluir."""
    return [(rel, r.get("nombre", rel)) for rel, r in estado["recibidos"].items() if r.get("retirado") and r.get("id")]


def hay_someter(t: Tramite) -> bool:
    """¿Hay algo en DOSSIER/SOMETER? (sin leer los archivos)"""
    return any(not _ignorable(n) and _es_archivo(t.someter / n) for n in _listar(t.someter))


def entrega_completa(t: Tramite, entrega: Optional[dict]) -> bool:
    """¿Siguen en la carpeta todos los archivos de esa entrega? (por si alguien los movió o borró a mano)"""
    if not entrega:
        return False
    try:
        return all(_es_archivo(t.abs(f"{SUB_DOSSIER}/{r}")) for r in entrega.get("archivos", []) if not r.endswith("/"))
    except ErrorEspacio:
        return False


# =============================================================================================
#  Entregar lo que arma la app: dossier foliado, plan de folios y SOMETER
# =============================================================================================
@dataclass
class InformeEntrega:
    version: int = 0
    escritos: List[str] = field(default_factory=list)
    sin_cambio: List[str] = field(default_factory=list)
    a_borradores: List[str] = field(default_factory=list)
    fallos: List[Tuple[str, str]] = field(default_factory=list)


def siguiente_version(estado: dict) -> int:
    return max([int(e.get("n", 0)) for e in estado.get("entregas", [])] or [0]) + 1


def ultima_entrega(estado: dict) -> Optional[dict]:
    return estado["entregas"][-1] if estado.get("entregas") else None


def _lleva_version(nombre: str) -> bool:
    return bool(re.search(r"\bv\d+\.[A-Za-z0-9]+$", nombre))


def entregar(t: Tramite, estado: dict, entradas: Iterable[Tuple[str, bytes]], version: int, meta: Optional[dict] = None) -> InformeEntrega:
    """Escribe en DOSSIER lo que armó la app (`entradas`: ruta dentro de DOSSIER → contenido; las que terminan en «/» son carpetas). Lo que ya estaba con otro contenido
    pasa a BORRADORES («<nombre> previo v1»); las versiones anteriores del dossier foliado y lo que antes se entregó y ahora ya no, también."""
    meta = meta or {}
    inf = InformeEntrega(version=version)
    previa = ultima_entrega(estado)
    escritos_rel: List[str] = []
    for rel, datos in entradas:
        if rel.endswith("/"):
            _crear_dirs(t.dossier.joinpath(*[x for x in rel.split("/") if x]))
            continue
        destino = t.abs(f"{SUB_DOSSIER}/{rel}")
        try:
            if _es_archivo(destino):
                if _mismo_contenido_bytes(destino, datos):
                    inf.sin_cambio.append(rel)
                    escritos_rel.append(rel)
                    continue
                a_borradores(t, destino, f"v{previa['n']}" if previa else "reemplazo", conservar_nombre=_lleva_version(destino.name))
                inf.a_borradores.append(rel)
            _escribir_atomico(destino, datos)
        except OSError as ex:
            inf.fallos.append((rel, f"No pude escribirlo ({ex}). ¿Está abierto en otro programa?"))
            continue
        inf.escritos.append(rel)
        escritos_rel.append(rel)
    if previa:
        for rel in previa.get("archivos", []):
            if rel in escritos_rel:
                continue
            try:
                p = t.abs(f"{SUB_DOSSIER}/{rel}")
                if a_borradores(t, p, f"v{previa['n']}", conservar_nombre=_lleva_version(p.name)) is not None:
                    inf.a_borradores.append(rel)
            except (OSError, ErrorEspacio) as ex:
                inf.fallos.append((rel, f"No pude moverlo a BORRADORES ({ex})."))
    estado.setdefault("entregas", []).append({"n": version, "creado": _ahora(), "archivos": escritos_rel, "fallos": [rel for rel, _ in inf.fallos],
                                              **{k: v for k, v in meta.items() if k not in ("archivos", "fallos")}})
    return inf


def leer_someter(t: Tramite) -> Dict[str, bytes]:
    """Lo que hay ahora en DOSSIER/SOMETER (nombre → contenido), tal como está en el disco: así el auditor ve también lo que se cambió a mano."""
    salida: Dict[str, bytes] = {}
    for n in sorted(_listar(t.someter)):
        p = t.someter / n
        if _ignorable(n) or not _es_archivo(p):
            continue
        try:
            salida[n] = _leer_bytes(p)
        except OSError:
            continue
    return salida


# =============================================================================================
#  Quién lo tiene abierto (la carpeta se comparte por Drive)
# =============================================================================================
def leer_bloqueo(t: Tramite) -> Optional[dict]:
    p = t.interno / ARCH_BLOQUEO
    try:
        d = json.loads(_leer_bytes(p).decode("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def bloqueo_vigente(b: Optional[dict], ahora: Optional[float] = None) -> bool:
    if not b:
        return False
    return ((ahora if ahora is not None else time.time()) - float(b.get("latido", 0))) < BLOQUEO_VENCE_S


def tomar_bloqueo(t: Tramite, usuario: str, sesion: str, forzar: bool = False, reemplazar_propio: bool = False) -> Tuple[bool, Optional[dict]]:
    """Marca el trámite como «en uso» por esta sesión. Si otra persona lo tiene abierto hace poco, no lo toma (a menos que se fuerce) y devuelve quién es.
    `reemplazar_propio`: al abrir el trámite, si el aviso es de la misma persona en este mismo equipo (por ejemplo, recargó la página), se toma sin preguntar."""
    actual = leer_bloqueo(t)
    propio = bool(actual) and actual.get("usuario") == (usuario or "alguien") and actual.get("equipo") == socket.gethostname()
    if bloqueo_vigente(actual) and actual.get("sesion") != sesion and not forzar and not (reemplazar_propio and propio):
        return False, actual
    nuevo = {"usuario": usuario or "alguien", "equipo": socket.gethostname(), "sesion": sesion, "desde": (actual or {}).get("desde") if actual and actual.get("sesion") == sesion else _ahora(),
             "latido": time.time()}
    try:
        _escribir_atomico(t.interno / ARCH_BLOQUEO, json.dumps(nuevo, ensure_ascii=False).encode("utf-8"))
    except OSError:
        return True, None                                                 # no poder avisar a los demás no debe impedir trabajar
    return True, nuevo


def soltar_bloqueo(t: Tramite, sesion: str) -> None:
    b = leer_bloqueo(t)
    if b and b.get("sesion") == sesion:
        try:
            os.remove(ruta_os(t.interno / ARCH_BLOQUEO))
        except OSError:
            pass


# =============================================================================================
#  Pasar lo guardado a la pantalla y lo de la pantalla a lo guardado (la pantalla es un diccionario `S`)
# =============================================================================================
def _json_seguro(valor):
    return json.loads(json.dumps(valor, ensure_ascii=False, default=str))


def abrir_en_sesion(S: dict, t: Tramite) -> List[str]:
    """Carga en `S` todo lo guardado del trámite. `S` viene vacío (con sus valores por defecto). Devuelve avisos para la persona."""
    avisos: List[str] = []
    estado = cargar_estado(t)
    analisis = cargar_analisis(t)
    store = ArchivosEnDisco(t, estado)
    ids = set(store._indice)
    S["an"] = {i: analisis_de_dict(d) for i, d in analisis.items() if i in ids}
    store.an = S["an"]
    S["archivos"] = store
    S["asigs"] = [a for a in (asignacion_de_dict(d) for d in estado.get("asignaciones", [])) if a.id in S["an"]]
    S["g"] = dict(estado.get("entrada") or {})
    S["firma"] = dict(estado.get("firma_trad") or {})
    S["firma_form"] = dict(estado.get("firma_form") or {})
    S["firma_manuales"] = dict(estado.get("firma_manuales") or {})
    S["veredictos_guardados"] = dict(estado.get("veredictos") or {})
    for i in sorted(ids - set(S["an"])):
        avisos.append(f"De «{estado['recibidos'][store.relativa(i)]['nombre']}» no quedó guardado su análisis: usa «Leer lo nuevo» para leerlo otra vez.")
    for i in store.faltantes():
        avisos.append(f"«{S['an'][i].nombre if i in S['an'] else i}» ya no está en la carpeta (¿lo movieron?): no lo puedo usar hasta que vuelva.")
    S["_carpeta"] = {"estado": estado, "analisis": analisis, "firma_guardada": "", "tramite": t}
    S["form_xlsx"] = leer_formulario(t, estado, "xlsx")
    S["form_pdf"] = leer_formulario(t, estado, "pdf")
    S["_form_vistos"] = {"xlsx": firma_formulario(t, estado, "xlsx"), "pdf": firma_formulario(t, estado, "pdf")}
    ult = ultima_entrega(estado)
    if ult and ult.get("resumen"):
        S["someter"] = {**ult["resumen"], "plan_xlsx": b"", "de_carpeta": True}
    S["_carpeta"]["firma_guardada"] = firma_de_sesion(S)
    return avisos


def refrescar_formularios(S: dict) -> bool:
    """Vuelve a leer el formulario del disco si cambió (la persona lo edita en Excel). True si cambió alguno."""
    c = S.get("_carpeta")
    if not c:
        return False
    t, estado = c["tramite"], c["estado"]
    cambio = False
    for tipo, clave in (("xlsx", "form_xlsx"), ("pdf", "form_pdf")):
        ahora = firma_formulario(t, estado, tipo)
        if ahora != S["_form_vistos"].get(tipo):
            S[clave] = leer_formulario(t, estado, tipo)
            S["_form_vistos"][tipo] = ahora
            cambio = True
    return cambio


def firma_de_sesion(S: dict) -> str:
    """Un sello de todo lo que se guarda: si cambia, hay que guardar."""
    c = S["_carpeta"]
    cuerpo = {"asigs": [asignacion_a_dict(a) for a in S["asigs"]], "g": S["g"], "firma": S["firma"], "firma_form": S.get("firma_form", {}), "firma_manuales": S.get("firma_manuales", {}),
              "veredictos": S.get("veredictos_vivos", {}), "ids": sorted(S["an"]), "retirados": sorted(i for i in c["estado"]["recibidos"] if c["estado"]["recibidos"][i].get("retirado")),
              "form": c["estado"]["formulario"], "n_recibidos": len(c["estado"]["recibidos"])}
    return hashlib.sha256(json.dumps(cuerpo, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:20]


def guardar_sesion(S: dict, forzar: bool = False) -> bool:
    """Guarda lo de la pantalla en la carpeta (estado y análisis) si algo cambió. True si guardó."""
    c = S.get("_carpeta")
    if not c:
        return False
    sello = firma_de_sesion(S)
    if sello == c["firma_guardada"] and not forzar:
        return False
    t, estado, analisis = c["tramite"], c["estado"], c["analisis"]
    estado["asignaciones"] = [asignacion_a_dict(a) for a in S["asigs"]]
    estado["entrada"] = _json_seguro(S["g"])
    estado["firma_trad"] = _json_seguro(S["firma"])
    estado["firma_form"] = _json_seguro(S.get("firma_form", {}))
    estado["firma_manuales"] = _json_seguro(S.get("firma_manuales", {}))
    estado["veredictos"] = _json_seguro({**S.get("veredictos_guardados", {}), **S.get("veredictos_vivos", {})})
    nuevos = False
    for i, an in S["an"].items():
        if i not in analisis:
            analisis[i] = analisis_a_dict(an)
            nuevos = True
    if nuevos:
        guardar_analisis(t, analisis)
    guardar_estado(t, estado)
    c["firma_guardada"] = sello
    return True

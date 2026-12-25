# -*- coding: utf-8 -*-
"""
nexus_ocr.py — OCR (tesseract) para los PDF escaneados. Sin Streamlit.

Un PDF escaneado no trae texto: la IA lo lee mirando la imagen, pero el programa no tenía con qué comprobar lo que ella cita. Este módulo convierte en
texto las páginas que son imagen, como una SEGUNDA lectura independiente de la IA (a la IA nunca se le pasa este texto: si se lo pasáramos, comprobar
sus citas contra él no probaría nada). Con ese texto se confirman las citas de la IA, se buscan referencias y números y se releen las fechas.

El OCR se equivoca (letras por números, dígitos mal leídos): por eso su texto solo sirve para CONFIRMAR. Que algo no aparezca en él nunca prueba que el
documento no lo diga.

Necesita en el servidor el programa `tesseract` (apt: tesseract-ocr y tesseract-ocr-spa, en packages.txt) y los paquetes pypdfium2 y Pillow
(requirements.txt). Si algo falta, `disponible()` dice qué y todo sigue funcionando como antes (sin comprobar el texto de los escaneados).
Para apagarlo: variable de entorno NEXUS_OCR=0.
"""
from __future__ import annotations

VERSION = "1.0"

import concurrent.futures
import importlib
import io
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import nexus_cvl as ncv

DPI = 300                      # resolución a la que se pasa cada página al OCR
MAX_LADO_PX = 3800             # una página nunca se pasa a más de esto por lado (memoria)
MAX_PAGINAS = 10               # páginas sin texto que se pasan por OCR en un mismo PDF
TIEMPO_TOTAL_S = 120           # presupuesto de tiempo por PDF; lo que no alcance queda sin OCR
TIEMPO_PAGINA_S = 75           # tope de tesseract por página
TRABAJADORES = 2               # páginas que se leen a la vez
IDIOMAS_PREFERIDOS = ("spa", "eng")
CALIDAD_MINIMA = 0.55          # por debajo de esto se prueba girar la página

_cache: Dict[str, tuple] = {}
_lock_motor = threading.Lock()
_lock_pdfium = threading.Lock()      # pdfium no es seguro entre hilos: las páginas se dibujan de una en una


# =============================================================================================
#  ¿Hay con qué hacer OCR?
# =============================================================================================
def _listar_idiomas(ruta: str) -> List[str]:
    try:
        r = subprocess.run([ruta, "--list-langs"], capture_output=True, timeout=30)
    except Exception:                                                       # noqa: BLE001
        return []
    txt = (r.stdout or b"").decode("utf-8", "replace") + "\n" + (r.stderr or b"").decode("utf-8", "replace")
    return [x.strip() for x in txt.splitlines() if x.strip() and " " not in x.strip() and ":" not in x]


def motor() -> Tuple[Optional[str], str, str]:
    """(ruta de tesseract, idiomas que se usan, motivo si no está disponible). Se averigua una sola vez."""
    with _lock_motor:
        if "motor" in _cache:
            return _cache["motor"]
        res: Tuple[Optional[str], str, str]
        if os.environ.get("NEXUS_OCR", "1").strip().lower() in ("0", "no", "false", "off"):
            res = (None, "", "El OCR está apagado (NEXUS_OCR=0).")
        else:
            ruta = shutil.which("tesseract")
            if not ruta:
                res = (None, "", "No está instalado el programa tesseract (falta «tesseract-ocr» en packages.txt).")
            else:
                usar = [x for x in IDIOMAS_PREFERIDOS if x in _listar_idiomas(ruta)]
                if not usar:
                    res = (None, "", "tesseract no tiene el idioma español ni el inglés (falta «tesseract-ocr-spa» en packages.txt).")
                else:
                    res = (ruta, "+".join(usar), "")
            if res[0]:
                for modulo, paquete in (("pypdfium2", "pypdfium2"), ("PIL", "Pillow")):
                    try:
                        importlib.import_module(modulo)
                    except Exception:                                       # noqa: BLE001
                        res = (None, "", f"Falta el paquete {paquete} en requirements.txt.")
                        break
        _cache["motor"] = res
        return res


def reiniciar_motor():
    """Vuelve a averiguar si hay OCR (para las pruebas)."""
    with _lock_motor:
        _cache.pop("motor", None)


def disponible() -> Tuple[bool, str]:
    """(¿hay OCR?, descripción corta para mostrar)."""
    ruta, idiomas, motivo = motor()
    return (ruta is not None), (f"tesseract ({idiomas})" if ruta else motivo)


# =============================================================================================
#  Página -> imagen -> texto
# =============================================================================================
def _renderizar(pdf, i: int) -> bytes:
    """La página i (desde 0) como PNG en grises y con el contraste arreglado."""
    from PIL import ImageOps
    with _lock_pdfium:
        pagina = pdf[i]
        try:
            ancho, alto = pagina.get_size()
            escala = min(DPI / 72.0, MAX_LADO_PX / max(ancho, alto, 1.0))
            img = pagina.render(scale=escala).to_pil()
        finally:
            try:
                pagina.close()
            except Exception:                                               # noqa: BLE001
                pass
    img = ImageOps.autocontrast(img.convert("L"), cutoff=1)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def calidad(texto: str) -> float:
    """Qué parte del texto son palabras de verdad (de 3 letras o más): 0.7–0.85 en un texto limpio, menos de 0.5 si el OCR leyó basura."""
    s = re.sub(r"\s+", "", texto or "")
    if len(s) < 25:
        return 0.0
    palabras = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3,}", texto)
    return sum(len(p) for p in palabras) / len(s)


class _Lectura:
    """Una pasada de tesseract sobre una página: el texto, qué tan seguro está y cuántas palabras confiables encontró."""
    __slots__ = ("texto", "conf_media", "confiables", "score")

    def __init__(self, texto: str = "", conf_media: float = 0.0, confiables: int = 0, score: float = 0.0):
        self.texto, self.conf_media, self.confiables, self.score = texto, conf_media, confiables, score

    @property
    def buena(self) -> bool:
        return self.confiables >= 8 and self.conf_media >= 75


def _desde_tsv(tsv: str) -> _Lectura:
    """Texto (en orden de lectura) y confianza a partir de la salida TSV de tesseract."""
    lineas: Dict[tuple, List[str]] = {}
    confs: List[float] = []
    confiables = 0
    score = 0.0
    for fila in tsv.splitlines()[1:]:
        c = fila.split("\t", 11)
        if len(c) < 12 or c[0] != "5":
            continue
        palabra = c[11].strip()
        try:
            conf = float(c[10])
        except ValueError:
            continue
        if conf < 0 or not palabra:
            continue
        lineas.setdefault((c[2], c[3], c[4]), []).append(palabra)
        confs.append(conf)
        if conf >= 60 and len(palabra) >= 2:
            confiables += 1
            score += conf / 100.0
    texto, bloque_ant = [], None
    for clave, palabras in lineas.items():
        if bloque_ant is not None and clave[0] != bloque_ant:
            texto.append("")                                                # línea en blanco entre bloques
        bloque_ant = clave[0]
        texto.append(" ".join(palabras))
    return _Lectura("\n".join(texto), (sum(confs) / len(confs)) if confs else 0.0, confiables, score)


def _tesseract(png: bytes, ruta: str, idiomas: str, psm: int = 3, dpi: int = DPI) -> _Lectura:
    entorno = dict(os.environ, OMP_THREAD_LIMIT="1")                         # un hilo por proceso: las páginas ya se leen de a dos
    cmd = [ruta, "stdin", "stdout", "-l", idiomas, "--psm", str(psm), "--oem", "1", "--dpi", str(dpi), "-c", "preserve_interword_spaces=1", "tsv"]
    r = subprocess.run(cmd, input=png, capture_output=True, timeout=TIEMPO_PAGINA_S, env=entorno)
    if r.returncode != 0:
        raise RuntimeError(f"tesseract terminó con error {r.returncode}")
    return _desde_tsv((r.stdout or b"").decode("utf-8", "replace"))


def _giro_osd(png: bytes, ruta: str) -> int:
    """Cuántos grados hay que girar la página para que quede derecha (0 si no se pudo saber)."""
    try:
        r = subprocess.run([ruta, "stdin", "stdout", "--psm", "0", "-l", "osd"], input=png, capture_output=True, timeout=45)
        m = re.search(r"Rotate:\s*(\d+)", (r.stdout or b"").decode("utf-8", "replace")) if r.returncode == 0 else None
        return int(m.group(1)) % 360 if m else 0
    except Exception:                                                       # noqa: BLE001
        return 0


def _variante(png: bytes, escala: float = 1.0, grados: int = 0, mediana: int = 0) -> bytes:
    """La página retocada para que tesseract la lea mejor: girada, a menor resolución o con un filtro de mediana que limpia el ruido del escaneo."""
    from PIL import Image, ImageFilter
    img = Image.open(io.BytesIO(png))
    if grados:
        img = img.rotate(grados, expand=True, fillcolor=255)
    if mediana:
        img = img.filter(ImageFilter.MedianFilter(mediana))
    if escala != 1.0:
        img = img.resize((max(1, int(img.width * escala)), max(1, int(img.height * escala))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# Otras maneras de leer una página cuando la primera pasada sale floja (escaneo borroso, con ruido, torcido o con letra pequeña):
# (modo de página de tesseract, escala, filtro de mediana)
_VARIANTES = ((3, 0.6, 0), (6, 1.0, 5), (11, 1.0, 0), (3, 0.5, 0), (6, 0.6, 3))


def ocr_pagina_tesseract(png: bytes, ruta: str, idiomas: str) -> str:
    """Texto de una página. Una pasada normal casi siempre basta; si sale floja se prueba la página girada (si el OSD dice que está de lado o al revés)
    y varias maneras de leerla —a otra resolución, sin ruido, en modo de texto disperso— y se queda con la lectura que encontró más palabras seguras."""
    mejor = _tesseract(png, ruta, idiomas)
    if mejor.buena:
        return mejor.texto

    def probar(png_variante: bytes, psm: int = 3, escala: float = 1.0) -> bool:
        nonlocal mejor
        try:
            cand = _tesseract(png_variante, ruta, idiomas, psm=psm, dpi=max(70, int(DPI * escala)))
        except Exception:                                                   # noqa: BLE001 — una variante que falla no tumba a las demás
            return False
        if cand.score > mejor.score:
            mejor = cand
        return mejor.buena

    giro = _giro_osd(png, ruta)                                             # ¿de lado o al revés? el OSD lo dice; se prueba ese giro primero
    if giro and probar(_variante(png, grados=-giro)):
        return mejor.texto
    for psm, escala, mediana in _VARIANTES:
        if probar(_variante(png, escala=escala, mediana=mediana), psm=psm, escala=escala):
            return mejor.texto
    if giro:                                                                # el OSD a veces gira al lado contrario
        probar(_variante(png, grados=giro))
    return mejor.texto


# =============================================================================================
#  OCR de un PDF
# =============================================================================================
def ocr_paginas(pdf_bytes: bytes, paginas: List[int], ocr_png: Optional[Callable[[bytes], str]] = None,
                tiempo_total: float = TIEMPO_TOTAL_S, maximo: int = MAX_PAGINAS) -> ncv.ResultadoOCR:
    """Pasa por OCR las páginas pedidas (1 = la primera). Nunca lanza excepciones: si algo falla, `estado` y `detalle` lo dicen.
    `ocr_png` (png -> texto) reemplaza a tesseract; sirve para las pruebas. `maximo`: cuántas páginas se leen como máximo (por defecto MAX_PAGINAS)."""
    t0 = time.monotonic()
    r = ncv.ResultadoOCR(n_pedidas=len(paginas))
    if not paginas:
        return r
    if ocr_png is None:
        ruta, idiomas, motivo = motor()
        if not ruta:
            r.estado, r.detalle = "no_disponible", motivo
            return r
        ocr_png = lambda png: ocr_pagina_tesseract(png, ruta, idiomas)       # noqa: E731
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(pdf_bytes)
    except Exception as e:                                                  # noqa: BLE001
        r.estado, r.detalle = "fallo", f"No se pudo abrir el PDF para el OCR ({type(e).__name__})."
        return r
    hechas, errores, omitidas = 0, 0, max(0, len(paginas) - maximo)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=TRABAJADORES) as ex:
            futuros: Dict[concurrent.futures.Future, int] = {}
            for n in paginas[:maximo]:
                if time.monotonic() - t0 > tiempo_total:
                    omitidas += 1
                    continue
                try:
                    png = _renderizar(pdf, n - 1)
                except Exception:                                           # noqa: BLE001
                    errores += 1
                    continue
                futuros[ex.submit(ocr_png, png)] = n
            for f in concurrent.futures.as_completed(futuros):
                n = futuros[f]
                try:
                    r.textos[n] = f.result() or ""
                    hechas += 1
                except Exception:                                           # noqa: BLE001
                    errores += 1
    finally:
        try:
            pdf.close()
        except Exception:                                                   # noqa: BLE001
            pass
    r.segundos = time.monotonic() - t0
    if hechas == 0:
        r.estado, r.detalle = "fallo", "El OCR no pudo leer ninguna página."
    elif errores or omitidas:
        r.estado, r.detalle = "parcial", f"El OCR leyó {hechas} de {len(paginas)} páginas" + (" (se acabó el tiempo o hay demasiadas páginas)." if omitidas else ".")
    else:
        r.estado = "aplicado"
    return r


LADO_MIN_SELLO, LADO_MAX_SELLO = 40, 1600      # una firma o un sello mide de unas decenas a pocas centenas de píxeles; más grande es una foto o un escaneo de página
MAX_IMAGENES_SELLO = 8                          # imágenes chicas distintas que se leen en total por PDF


def imagenes_chicas(pdf_bytes: bytes, paginas: List[int]) -> List[Tuple[int, bytes]]:
    """Las imágenes chicas —firmas, sellos, logos— de esas páginas del PDF, como PNG en grises sobre fondo blanco: [(página donde se vio por primera vez, png)].
    Una misma imagen (la firma del traductor se repite en todas las hojas) sale una sola vez. Nunca lanza excepciones."""
    salida: List[Tuple[int, bytes]] = []
    vistas = set()
    try:
        from pypdf import PdfReader
        from PIL import Image
        lector = PdfReader(io.BytesIO(pdf_bytes))
    except Exception:                                                       # noqa: BLE001
        return salida
    for n in paginas:
        if len(salida) >= MAX_IMAGENES_SELLO or not (1 <= n <= len(lector.pages)):
            continue
        try:
            imgs = list(lector.pages[n - 1].images)
        except Exception:                                                   # noqa: BLE001 — filtros raros (JBIG2…): esa página queda sin leer
            continue
        for im in imgs:
            if len(salida) >= MAX_IMAGENES_SELLO:
                break
            try:
                clave = hash(bytes(im.data))
                if clave in vistas:
                    continue
                vistas.add(clave)
                pil = im.image
                if min(pil.size) < LADO_MIN_SELLO or max(pil.size) > LADO_MAX_SELLO:
                    continue
                if pil.mode in ("RGBA", "LA", "P"):
                    pil = pil.convert("RGBA")
                    fondo = Image.new("RGBA", pil.size, (255, 255, 255, 255))
                    fondo.alpha_composite(pil)
                    pil = fondo
                buf = io.BytesIO()
                pil.convert("L").save(buf, format="PNG")
                salida.append((n, buf.getvalue()))
            except Exception:                                               # noqa: BLE001 — una imagen que no se puede abrir no tumba a las demás
                continue
    return salida


def ocr_sello(png: bytes, ruta: str, idiomas: str) -> str:
    """Texto de una imagen chica (firma, sello). Las letras de un sello miden pocos píxeles: se agranda 2 y 3 veces y se lee como un solo bloque (modo 6); junta lo que lee cada tamaño."""
    from PIL import Image
    base = Image.open(io.BytesIO(png))
    textos = []
    for escala in (2, 3):
        img = base.resize((base.width * escala, base.height * escala), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        try:
            textos.append(_tesseract(buf.getvalue(), ruta, idiomas, psm=6, dpi=DPI).texto)
        except Exception:                                                   # noqa: BLE001
            continue
    return "\n".join(t for t in textos if t.strip())


def leer_sellos(pdf_bytes: bytes, paginas: List[int]) -> Dict[int, str]:
    """Lo que dicen las imágenes chicas (firmas, sellos) de esas páginas: {página: texto}. Vacío si no hay OCR o no hay imágenes chicas."""
    ruta, idiomas, _motivo = motor()
    if not ruta:
        return {}
    res: Dict[int, str] = {}
    for n, png in imagenes_chicas(pdf_bytes, paginas):
        try:
            t = ocr_sello(png, ruta, idiomas)
        except Exception:                                                   # noqa: BLE001
            continue
        if t.strip():
            res[n] = (res[n] + "\n" + t) if n in res else t
    return res


def lanzar(pdf_bytes: bytes, paginas: List[int], maximo: int = MAX_PAGINAS) -> concurrent.futures.Future:
    """Pone a correr el OCR en segundo plano (mientras la IA lee) y devuelve algo con `.result()`.
    `maximo` mayor que MAX_PAGINAS (para un documento que hay que leer entero, como el CVL con su traducción) amplía también el tiempo disponible."""
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    futuro = ex.submit(ocr_paginas, pdf_bytes, paginas, None, max(TIEMPO_TOTAL_S, 10 * maximo), maximo)
    ex.shutdown(wait=False)
    return futuro

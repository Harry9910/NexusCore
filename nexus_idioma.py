# -*- coding: utf-8 -*-
"""
nexus_idioma.py — En qué idioma está un texto o un PDF (sin IA y sin Streamlit).

Sirve para tres cosas del DOSSIER: saber qué documentos necesitan traducción al español, comprobar que una traducción de verdad está en español y, en el SOMETER,
ver qué páginas son el original y cuáles su traducción.

Se decide contando palabras de uso común de cada idioma (solo las que no se parecen a las de otro idioma: «el», «los», «del» son del español; «the», «of», «and»,
del inglés) y las letras de cada escritura (hangul, kana, han, cirílico, árabe). Lo que no se puede saber (pocas palabras, un escaneo ilegible, una tabla de números)
queda como «?»: nunca se supone.
"""
from __future__ import annotations

VERSION = "1.0"

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

NOMBRES = {"es": "Español", "en": "Inglés", "pt": "Portugués", "fr": "Francés", "de": "Alemán", "it": "Italiano", "zh": "Chino", "ko": "Coreano",
           "ja": "Japonés", "ru": "Ruso", "ar": "Árabe", "?": "Sin determinar"}
# sufijos que Tree pone al final del nombre del archivo («4. CVL APOSTILLADO EN.pdf», «13. VIDA ÚTIL ANEXO 6 SEGURIDAD ELÉCTRICA JA.pdf»)
SUFIJOS = {"EN": "en", "ENG": "en", "ES": "es", "ESP": "es", "ZH": "zh", "CN": "zh", "KO": "ko", "KR": "ko", "JA": "ja", "JP": "ja", "PT": "pt", "FR": "fr",
           "DE": "de", "IT": "it", "RU": "ru", "AR": "ar"}

# umbrales (se prueban en t/test_idioma.py)
MIN_PALABRAS = 20            # palabras con las que se puede decidir un texto en escritura latina
MIN_ACIERTOS = 8             # y de ellas, cuántas deben ser de uso común en algún idioma
MIN_LETRAS_OTRA_ESCRITURA = 30
UMBRAL_ESPANOL = 0.70        # desde aquí el documento «está en español»
UMBRAL_ESPANOL_SOLO = 0.50   # o desde aquí si ningún otro idioma llega a UMBRAL_OTRO_IDIOMA (un texto en español con algunas palabras sueltas de otro)
UMBRAL_BILINGUE = 0.25       # con tanto español y otro idioma presente, el documento es bilingüe
UMBRAL_OTRO_IDIOMA = 0.20
MAX_PAGINAS_MUESTRA = 60     # un catálogo de 400 páginas no se lee entero para saber su idioma

_RAW = {
    # Palabras de uso común de cada idioma que son ≥ 10 veces más frecuentes en él que en cualquiera de los otros cinco (se generaron con listas de frecuencia de
    # palabras y se fijaron aquí: la aplicación no depende de nada externo). Las que se escriben igual en dos idiomas («de», «la», «para», «por», «no»…) no están.
    "es": (
        "los las sus segun debe deben estan tiene tienen cuyo cuya expedido producto productos origen entidad expedicion cumplen cumple seran ademas tambien "
        "sin hasta estos dicho dicha otros otras aquel aunque hay han el ya cuando fue muy asi eso puede hacer donde esto ahora hace tiempo mejor mucho tan "
        "despues ese mismo siempre tengo esa estoy quien otro gracias otra cosas habia personas trabajo tener creo ellos hecho quiero cuenta decir gobierno soy "
        "nuevo ella estaba hoy cual alguien voy bueno ciudad nuestro luego pues nuestra pueden verdad aun mientras nadie nueva primera veces hacia muchos dijo "
        "entonces algunos mayor muchas primer acuerdo cualquier dios fueron manera unos bajo ley paso fuera haber hombre puedo ahi tenia buena mujer hizo noche "
        "nosotros pasado quiere tenemos tus eres espana buen misma pueblo esos mujeres informacion alguna equipo manana ante embargo gusta pasa tienes dinero "
        "ejemplo millones algun senor algunas hablar"
    ),
    "en": (
        "the of and to that for with this are from which have has been shall must under issued certify certificate manufacturer device devices product products "
        "country origin valid validity agency comply complies freely sold attached hereby you not but your his they if can about what when more were who had "
        "their there her would she how some them now other its our than only after him into two any because where those down through while such something both "
        "three around between always better"
    ),
    "pt": (
        "os em uma nao sao seu seus suas ao sem onde devem foi tem tambem quem pelo pela pelos pelas num numa isto isso aquele ainda com produtos na eu voce "
        "ele muito meu ela vai bem ate pode mesmo pessoas ter tudo fazer minha agora nas assim depois vou brasil estao esse essa eles tenho melhor bom foram "
        "aos coisa sou quero mim outros tao hoje entao nem nossa faz cidade deus quer estou trabalho pra novo seja maior outro primeiro qualquer sim acho "
        "alguem coisas sendo diz falar tinha boa estava mae alguns ficar pouco alem noite nosso nova podem vezes apos duas meio primeira dizer paulo mulher "
        "outras ninguem voces enquanto fez outra verdade vem algumas fim acordo jogo pessoa atraves meus pai quase filho fora homem vao pois preciso disso "
        "fazendo janeiro dele direito muitos dinheiro escola mesma muitas regiao teve brasileiro precisa projeto sair temos"
    ),
    "fr": (
        "une et dans pour pas sur avec est sont aux cette ces par ses leur leurs nous vous elle ils elles etre avoir fait dont tout tous toute toutes ete sans "
        "sous vers chez cet doit doivent selon comme fabricant dispositif produits pays les je qui ce au qu plus ca faire meme ont etait mon aussi peut deux "
        "moi quand apres suis encore alors avait temps ans autres dit peu autre france rien monde fois faut toujours voir votre bon contre avant depuis donc "
        "notre jamais vie moins toi quoi soit trop ton oui gens juste vraiment ainsi francais passe beaucoup jour quelques premier parce personne etat cela "
        "trois homme ici vu cas chose partie premiere trouve bonne mieux pendant petit puis annee ceux plusieurs pourquoi ville jours mois histoire mort sais "
        "reste annees fais nouveau nouvelle travail compte demande cote merci prendre veut cours peux politique veux celui"
    ),
    "de": (
        "der die und ist nicht ein eine einen einem einer von zu mit den dem auf fur im auch sich werden wird wurde sind oder bei nach aus als wie noch nur "
        "uber durch dass diese dieser dieses diesem sowie sein seine ihre ihr kann konnen muss mussen hersteller produkt produkte ich sie er aber hat wir war "
        "wenn haben zum schon dann habe mehr mir vor zur hier mich bis doch hatte immer jetzt wieder keine sehr bin unter vom gut gibt gegen alles geht viel "
        "waren zeit ab ganz machen denn meine konnte damit dir einfach ohne weil wurden beim etwas zwei mein eines kein seit soll selbst wo dich menschen hab "
        "heute kommt nichts nun leben wer macht anderen deutschland ihm jahr ob ware ihn jahren seiner viele zwischen jahre dabei dort gerade neue sondern erst "
        "ersten ihrer lassen sollte andere hast warum weiss weiter wirklich ihnen"
    ),
    "it": (
        "gli della dei delle che non sono piu anche questo questa questi queste nel nella nei nelle alla dal dalla fra tra suo suoi sue devono secondo essere "
        "stato stata fabbricante prodotti paese di per ho ad io perche cui tutti ed tutto hanno fatto prima cosi loro anni sia fare degli dopo poi quello fa "
        "chi ancora molto senza ogni puo altri ora mio mia sulla gia dove vita quella quindi hai altro bene grazie li lavoro noi persone sta italia giorno "
        "mondo siamo stesso cose primo contro mentre tutte abbiamo citta oggi po nuovo detto sara qualche quale aveva anno dalle stati storia tre tuo avere "
        "fino cio altre dello erano meglio meno sarebbe sotto aver vedere forse giorni invece nostro agli qualcosa sembra oltre troppo vero allora fu legge "
        "niente sto alcuni fuori roma voi andare insieme qualcuno quelli tutta altra davvero nessuno nuova quali verso volte"
    ),
}


def _sin_tildes(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(s or "")) if not unicodedata.combining(c))


def _palabras_por_idioma() -> Dict[str, frozenset]:
    """Cada idioma con SOLO sus palabras exclusivas (las que se escriben igual en otro idioma, como «no», «a» o «me», se descartan)."""
    sets = {k: {_sin_tildes(w) for w in v.split()} for k, v in _RAW.items()}
    todos = [w for s in sets.values() for w in s]
    comunes = {w for w in todos if todos.count(w) > 1}
    return {k: frozenset(s - comunes) for k, s in sets.items()}


PALABRAS = _palabras_por_idioma()
_RE_PALABRA = re.compile(r"[^\W\d_]+")


def _escritura(ch: str) -> str:
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
        return "ko"
    if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF:
        return "kana"
    if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF:
        return "han"
    if 0x0400 <= o <= 0x04FF:
        return "ru"
    if 0x0600 <= o <= 0x06FF or 0x0750 <= o <= 0x077F:
        return "ar"
    if o < 0x0250 or 0x1E00 <= o <= 0x1EFF:
        return "lat"
    return "otra"


@dataclass
class Conteo:
    palabras: int = 0                                                   # palabras en escritura latina
    aciertos: Dict[str, int] = field(default_factory=dict)              # palabras de uso común de cada idioma latino
    letras: Dict[str, int] = field(default_factory=dict)                # letras de cada escritura

    def sumar(self, otro: "Conteo") -> "Conteo":
        self.palabras += otro.palabras
        for k, v in otro.aciertos.items():
            self.aciertos[k] = self.aciertos.get(k, 0) + v
        for k, v in otro.letras.items():
            self.letras[k] = self.letras.get(k, 0) + v
        return self


def contar(texto: str) -> Conteo:
    c = Conteo()
    t = str(texto or "")
    if not t.strip():
        return c
    for ch in t:
        if ch.isalpha():
            e = _escritura(ch)
            c.letras[e] = c.letras.get(e, 0) + 1
    plano = _sin_tildes(t).lower()
    for w in _RE_PALABRA.findall(plano):
        if not w.isascii():
            continue
        c.palabras += 1
        for k, ps in PALABRAS.items():
            if w in ps:
                c.aciertos[k] = c.aciertos.get(k, 0) + 1
    return c


def proporciones(c: Conteo) -> Tuple[Dict[str, float], bool]:
    """(porcentaje de cada idioma entre 0 y 1, ¿hay con qué decidir?). «?» es el texto latino sin palabras de uso común."""
    total = sum(c.letras.values())
    if total == 0:
        return {}, False
    prop: Dict[str, float] = {}
    han, kana = c.letras.get("han", 0), c.letras.get("kana", 0)
    if kana:
        prop["ja"] = (han + kana) / total
    elif han:
        prop["zh"] = han / total
    for esc, cod in (("ko", "ko"), ("ru", "ru"), ("ar", "ar")):
        if c.letras.get(esc):
            prop[cod] = c.letras[esc] / total
    if c.letras.get("otra"):
        prop["?"] = c.letras["otra"] / total
    lat = c.letras.get("lat", 0)
    aciertos = sum(c.aciertos.values())
    if lat:
        if aciertos:
            for k, v in c.aciertos.items():
                prop[k] = prop.get(k, 0.0) + (lat / total) * (v / aciertos)
        else:
            prop["?"] = prop.get("?", 0.0) + lat / total
    no_latino = total - lat
    suficiente = (c.palabras >= MIN_PALABRAS and aciertos >= MIN_ACIERTOS) or no_latino >= MIN_LETRAS_OTRA_ESCRITURA
    return prop, suficiente


def idioma_de_texto(texto: str) -> Tuple[str, Dict[str, float], bool]:
    """(código del idioma principal o «?», porcentajes, confiable)."""
    prop, ok = proporciones(contar(texto))
    cand = {k: v for k, v in prop.items() if k != "?"}
    if not cand or not ok:
        return "?", prop, False
    k = max(cand, key=cand.get)
    return (k, prop, cand[k] >= 0.5)


@dataclass
class Idioma:
    proporciones: Dict[str, float] = field(default_factory=dict)
    principal: str = "?"
    confiable: bool = False
    por_pagina: List[str] = field(default_factory=list)        # código por página ("" si la página no tiene texto suficiente)
    n_paginas: int = 0
    fuente: str = "sin_texto"                                  # texto · ocr · sin_texto

    @property
    def es(self) -> float:
        return self.proporciones.get("es", 0.0)

    @property
    def otro_max(self) -> float:
        return max((v for k, v in self.proporciones.items() if k not in ("es", "?")), default=0.0)

    @property
    def espanol(self) -> bool:
        """Está en español: casi todo es español, o es mucho más español que de cualquier otro idioma."""
        return self.confiable and (self.es >= UMBRAL_ESPANOL or (self.es >= UMBRAL_ESPANOL_SOLO and self.otro_max < UMBRAL_OTRO_IDIOMA))

    @property
    def bilingue_es(self) -> bool:
        """Trae español y otro idioma en proporciones parecidas (un original y su traducción, una carta bilingüe)."""
        return self.confiable and not self.espanol and self.es >= UMBRAL_BILINGUE and self.otro_max >= UMBRAL_OTRO_IDIOMA

    @property
    def necesita_traduccion(self) -> Optional[bool]:
        """True: está en otro idioma y falta su traducción · False: ya está en español (o es bilingüe) · None: no se pudo determinar."""
        if not self.confiable:
            return None
        return not (self.espanol or self.bilingue_es)

    @property
    def idiomas(self) -> List[str]:
        """Los idiomas presentes (con al menos 10 %), del más al menos frecuente."""
        return [k for k, v in sorted(self.proporciones.items(), key=lambda kv: -kv[1]) if k != "?" and v >= 0.10]

    def etiqueta(self) -> str:
        if not self.confiable:
            return "Sin determinar"
        if self.bilingue_es:
            return "Bilingüe: " + " + ".join(NOMBRES.get(k, k) for k in self.idiomas[:2])
        return NOMBRES.get(self.principal, self.principal)

    def paginas_de(self, codigo: str) -> List[int]:
        return [i + 1 for i, c in enumerate(self.por_pagina) if c == codigo]


def _muestra(n: int) -> List[int]:
    if n <= MAX_PAGINAS_MUESTRA:
        return list(range(n))
    paso = n / MAX_PAGINAS_MUESTRA
    return sorted({int(i * paso) for i in range(MAX_PAGINAS_MUESTRA)} | {0, n - 1})


def idioma_de_paginas(paginas: List[str], es_ocr: Optional[List[bool]] = None) -> Idioma:
    """Idioma de un documento a partir del texto de cada página (el del PDF o el de su OCR)."""
    n = len(paginas)
    res = Idioma(n_paginas=n, por_pagina=[""] * n)
    total = Conteo()
    hay_texto = hay_ocr = False
    for i in _muestra(n):
        t = paginas[i] or ""
        if not t.strip():
            continue
        c = contar(t)
        total.sumar(c)
        cod, _, conf = idioma_de_texto(t)
        res.por_pagina[i] = cod if (conf and cod != "?") else ""
        hay_texto = True
        if es_ocr and i < len(es_ocr) and es_ocr[i]:
            hay_ocr = True
    if n > MAX_PAGINAS_MUESTRA:                      # las páginas que no se leyeron toman el idioma de la muestra
        res.por_pagina = [c if c else "" for c in res.por_pagina]
    prop, ok = proporciones(total)
    res.proporciones = {k: round(v, 4) for k, v in prop.items()}
    cand = {k: v for k, v in prop.items() if k != "?"}
    if hay_texto and cand:
        res.principal = max(cand, key=cand.get)
        res.confiable = bool(ok)
    res.fuente = "sin_texto" if not hay_texto else ("ocr" if hay_ocr else "texto")
    return res


def idioma_de_info(info) -> Idioma:
    """`info`: un `InfoPDF` de nexus_cvl (texto por página, con su OCR si lo hubo)."""
    return idioma_de_paginas(list(info.paginas), list(getattr(info, "ocr", []) or []))


# =============================================================================================
#  El idioma que dice el nombre del archivo
# =============================================================================================
_SUF = "|".join(sorted(SUFIJOS, key=len, reverse=True))
_RE_SUFIJO = re.compile(rf"^(?P<base>.*?)(?:[\s_\-\(\[]+)(?P<suf>(?:{_SUF})(?:\s*[-/+]\s*(?:{_SUF}))?)[\)\]\s]*$", re.I)
_RE_TRAD = re.compile(r"(?:[\s_\-\(\[]+)(?:TRAD|TRADUCCION|TRADUCIDO|TRADUCIDA|TRADUCCIÓN)[\)\]\s]*$", re.I)


def sufijo_de_nombre(base: str) -> Tuple[str, str, bool, bool]:
    """Del nombre SIN extensión: (base sin el sufijo, sufijo en mayúsculas, ¿bilingüe español?, ¿dice «TRAD»?).
    «4. CVL APOSTILLADO EN» -> («4. CVL APOSTILLADO», «EN», False, False) · «5. AUTORIZACIÓN EN-ES» -> («5. AUTORIZACIÓN», «EN-ES», True, False)."""
    b = str(base or "").strip()
    m = _RE_TRAD.search(b)
    if m:
        return b[: m.start()].rstrip(" _-"), "TRAD", False, True
    m = _RE_SUFIJO.match(b)
    if not m:
        return b, "", False, False
    suf = re.sub(r"\s+", "", m.group("suf").upper()).replace("/", "-").replace("+", "-")
    partes = suf.split("-")
    codigos = [SUFIJOS.get(p, "") for p in partes]
    bilingue = len(partes) > 1 and "es" in codigos and any(c and c != "es" for c in codigos)
    return m.group("base").rstrip(" _-"), suf, bilingue, False


def codigo_de_sufijo(suf: str) -> str:
    """«EN» -> en · «EN-ES» -> es (bilingüe: se tiene por español) · «TRAD» -> es · «» -> ''."""
    s = str(suf or "").upper()
    if s == "TRAD":
        return "es"
    partes = [SUFIJOS.get(p, "") for p in s.split("-") if p]
    if len(partes) > 1 and "es" in partes:
        return "es"
    return partes[0] if partes else ""

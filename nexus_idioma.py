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
MIN_PALABRAS_UNANIME = 60    # una carta corta con muchos nombres propios (empresas, siglas) trae pocas palabras de uso común: si todas son de un mismo idioma, basta con…
MIN_ACIERTOS_UNANIME = 4     # …esto (con tantas palabras y tan pocas pistas repartidas entre idiomas no es basura de OCR)
UNANIME = 0.90
MIN_LETRAS_OTRA_ESCRITURA = 30
UMBRAL_ESPANOL = 0.70        # desde aquí el documento «está en español»
UMBRAL_ESPANOL_SOLO = 0.50   # o desde aquí si ningún otro idioma llega a UMBRAL_OTRO_IDIOMA (un texto en español con algunas palabras sueltas de otro)
UMBRAL_BILINGUE = 0.25       # con tanto español y otro idioma presente, el documento es bilingüe
UMBRAL_OTRO_IDIOMA = 0.20
UMBRAL_BILINGUE_PAGINAS = 0.30   # …o, por páginas: una página en español y otra en otro idioma (las del original suelen tener más texto y pesan más al contar palabras)
UMBRAL_PAGINA_MIXTA = 0.25       # una página «trae» un idioma desde esta parte de su texto (una página con las dos columnas trae los dos)
COBERTURA_PAGINAS_ES = 0.6       # con varias páginas, un documento es bilingüe si tiene al menos esta parte de páginas en español por cada página en otro idioma: un certificado con
                                 # un párrafo en español delante de un documento en inglés (el de la cámara de comercio de China, por ejemplo) NO es bilingüe: el inglés sigue sin traducir
VENTANA = 40                 # palabras de cada ventana con que se compara el español con el inglés (segunda opinión, ver `ventanas`)
MIN_VENTANAS = 4             # ventanas con pistas que hacen falta para corregir el reparto de un documento…
MIN_VENTANAS_PAGINA = 2      # …o el de una página
VENTANAS_SEGURAS = 0.85      # con tantas ventanas de un solo idioma, el idioma está claro aunque las palabras exclusivas sean pocas
MAX_OTROS_ES_EN = 0.20       # la corrección solo vale si los demás idiomas (portugués, francés, alemán…) casi no están: el español comparte muchas palabras con ellos…
MIN_ACIERTOS_VENTANAS = 1      # palabras exclusivas que debe tener un idioma para que las ventanas le den peso sin ganar por mayoría de ventanas
MIN_ACIERTOS_ES_BILINGUE = 4   # palabras españolas exclusivas que hacen falta para llamar bilingüe a un texto por sus palabras (con 1 o 2 sueltas, de un OCR sucio, no lo es)
MIN_OTROS_ACIERTOS = 4       # …y «no están» se mira en palabras: una o dos sueltas de otro idioma, en un texto corto, no cuentan
UMBRAL_DOMINANTE = 0.50      # para fiarse del idioma de un documento, el principal debe llegar a esto…
UMBRAL_DOS_IDIOMAS = 0.80    # …o los dos principales juntos a esto (un documento bilingüe). Un escaneo mal leído (p. ej. chino con el OCR en español) reparte las palabras sueltas entre todos los idiomas.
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
    unanime = (c.palabras >= MIN_PALABRAS_UNANIME and aciertos >= MIN_ACIERTOS_UNANIME and max(c.aciertos.values()) / aciertos >= UNANIME)
    suficiente = (c.palabras >= MIN_PALABRAS and (aciertos >= MIN_ACIERTOS or unanime)) or no_latino >= MIN_LETRAS_OTRA_ESCRITURA
    return prop, suficiente


# Segunda opinión entre el español y el inglés. Las palabras exclusivas del español son pocas (casi todas las de uso general las comparten el portugués, el italiano o el francés),
# y las del inglés muchas: una carta en español con un sello y dos normas en inglés, o una carta bilingüe, salía «en inglés». Entre esos dos idiomas se compara, por ventanas de
# palabras, con las palabras de uso general de cada uno (las compartidas también): una ventana es del idioma del que tiene más, y la que no tiene pistas (una tabla) no cuenta.
_VAC_ES = frozenset("de la el en y que los las del para con por una un se su al como es son este esta lo mas sus entre sobre sin ser fue han cuando donde tiene pueden debe segun".split())
_VAC_EN = frozenset("the of and to in is for that with are this on be by as at or from which shall has have not an it its was were been their these those will can must may".split())


def ventanas(texto: str) -> Tuple[int, int]:
    """(ventanas en español, ventanas en inglés) del texto. Cada ventana son `VENTANA` palabras seguidas; es de un idioma si trae al menos 3 palabras de uso general suyas y
    una vez y media las del otro."""
    ws = [w for w in _RE_PALABRA.findall(_sin_tildes(texto).lower()) if w.isascii()]
    es_v = en_v = 0
    for i in range(0, len(ws), VENTANA):
        v = ws[i:i + VENTANA]
        if len(v) < VENTANA // 2:
            break
        s = sum(1 for w in v if w in _VAC_ES)
        e = sum(1 for w in v if w in _VAC_EN)
        if s >= 3 and s >= 1.5 * e:
            es_v += 1
        elif e >= 3 and e >= 1.5 * s:
            en_v += 1
    return es_v, en_v


_LATINOS_OTROS = ("pt", "fr", "de", "it")


def _corregir_es_en(prop: Dict[str, float], ok: bool, aciertos: Dict[str, int], es_v: int, en_v: int, minimo: int) -> Tuple[Dict[str, float], bool]:
    """Si en el texto solo compiten el español y el inglés, el reparto entre los dos se toma de las ventanas (y con ellas, si son de un solo idioma, el idioma queda confiable
    aunque las palabras exclusivas sean pocas). Si hay otros idiomas de verdad o pocas ventanas, no se toca. Una o dos palabras sueltas de otro idioma latino no cuentan:
    el español comparte muchas con el portugués, el italiano y el francés."""
    if es_v + en_v < minimo:
        return prop, ok
    otros = sum(v for k, v in aciertos.items() if k not in ("es", "en"))
    if otros >= MIN_OTROS_ACIERTOS and otros >= MAX_OTROS_ES_EN * sum(aciertos.values()):
        return prop, ok
    nuevo = dict(prop)
    masa = nuevo.get("es", 0.0) + nuevo.get("en", 0.0)
    if otros < MIN_OTROS_ACIERTOS:
        for k in _LATINOS_OTROS:
            masa += nuevo.pop(k, 0.0)
    if masa <= 0:
        return prop, ok
    parte_es = es_v / (es_v + en_v)
    # las ventanas no inventan un idioma: si el que no gana por mayoría de ventanas (o empata) no tiene ni una palabra exclusiva suya, no se le da peso. Un OCR sucio de una tabla de
    # códigos trae «y», «a», «es» sueltas que parecen español y daban un 33 % de español en un certificado en inglés.
    if parte_es <= 0.5 and aciertos.get("es", 0) < MIN_ACIERTOS_VENTANAS:
        parte_es = 0.0
    elif parte_es >= 0.5 and aciertos.get("en", 0) < MIN_ACIERTOS_VENTANAS:
        parte_es = 1.0
    nuevo["es"], nuevo["en"] = parte_es * masa, (1 - parte_es) * masa
    cand = {k: v for k, v in nuevo.items() if k != "?"}
    principal = max(cand, key=cand.get)
    return nuevo, bool(ok) or (principal in ("es", "en") and max(parte_es, 1 - parte_es) >= VENTANAS_SEGURAS)


def _idioma_de_pagina(texto: str) -> Tuple[str, Dict[str, float], bool]:
    """Como `idioma_de_texto`, con la segunda opinión entre el español y el inglés."""
    c = contar(texto)
    prop, ok = proporciones(c)
    es_v, en_v = ventanas(texto)
    prop, ok = _corregir_es_en(prop, ok, c.aciertos, es_v, en_v, MIN_VENTANAS_PAGINA)
    cand = {k: v for k, v in prop.items() if k != "?"}
    if not cand or not ok:
        return "?", prop, False
    k = max(cand, key=cand.get)
    return (k, prop, cand[k] >= 0.5)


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
    pag_es: int = -1                                           # páginas que traen español (con al menos UMBRAL_PAGINA_MIXTA de su texto); -1: no se contó
    pag_otro: int = -1                                         # páginas que traen otro idioma (con al menos UMBRAL_PAGINA_MIXTA de su texto)
    aciertos_es: int = -1                                      # palabras españolas exclusivas contadas en el texto leído; -1: no se contó (resultado guardado antes)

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
        """Trae el español y el otro idioma en proporciones parecidas (un original y su traducción, una carta bilingüe). Una sola página con las dos lenguas se
        cuenta por palabras. Con varias páginas se cuenta página por página: tiene que haber páginas con español para casi todas las páginas en otro idioma (al menos
        COBERTURA_PAGINAS_ES por cada una); un párrafo en español en una página de tres, delante de un documento en inglés, no lo hace bilingüe: el resto sigue sin traducir."""
        if not self.confiable or self.espanol:
            return False
        palabras = self.es >= UMBRAL_BILINGUE and self.otro_max >= UMBRAL_OTRO_IDIOMA
        if palabras and 0 <= self.aciertos_es < MIN_ACIERTOS_ES_BILINGUE:               # un par de palabras sueltas «españolas» no hacen bilingüe un texto en otro idioma
            palabras = False
        con_texto = [c for c in self.por_pagina if c]
        if self.pag_es >= 0 and self.pag_otro >= 0:                 # con las páginas contadas
            if len(con_texto) >= 2:
                return self.pag_es >= 1 and self.pag_otro >= 1 and self.pag_es >= COBERTURA_PAGINAS_ES * self.pag_otro
            return palabras
        if palabras:                                                # un resultado guardado antes de contar las páginas: como antes
            return True
        if len(con_texto) >= 2:
            en_es = sum(1 for c in con_texto if c == "es") / len(con_texto)
            en_otro = sum(1 for c in con_texto if c != "es") / len(con_texto)
            return en_es >= UMBRAL_BILINGUE_PAGINAS and en_otro >= UMBRAL_BILINGUE_PAGINAS
        return False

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
            ids = self.idiomas[:2]
            if "es" not in ids:
                ids = ids[:1] + ["es"]
            return "Bilingüe: " + " + ".join(NOMBRES.get(k, k) for k in ids)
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
    total_es = total_en = 0
    hay_texto = hay_ocr = False
    con_texto = pag_es = pag_otro = 0
    for i in _muestra(n):
        t = paginas[i] or ""
        if not t.strip():
            continue
        con_texto += 1
        c = contar(t)
        total.sumar(c)
        es_v, en_v = ventanas(t)
        total_es += es_v
        total_en += en_v
        cod, props_pag, conf = _idioma_de_pagina(t)
        res.por_pagina[i] = cod if (conf and cod != "?") else ""
        if conf and cod != "?":
            pag_es += props_pag.get("es", 0.0) >= UMBRAL_PAGINA_MIXTA
            pag_otro += max((v for k, v in props_pag.items() if k not in ("es", "?")), default=0.0) >= UMBRAL_PAGINA_MIXTA
        hay_texto = True
        if es_ocr and i < len(es_ocr) and es_ocr[i]:
            hay_ocr = True
    if n > MAX_PAGINAS_MUESTRA:                      # las páginas que no se leyeron toman el idioma de la muestra
        res.por_pagina = [c if c else "" for c in res.por_pagina]
    prop, ok = proporciones(total)
    minimo = MIN_VENTANAS_PAGINA if con_texto == 1 else MIN_VENTANAS      # un documento de una sola página con texto (así se lee cada página del auditor) vale con las ventanas de una página
    prop, ok = _corregir_es_en(prop, ok, total.aciertos, total_es, total_en, minimo)
    res.proporciones = {k: round(v, 4) for k, v in prop.items()}
    res.pag_es, res.pag_otro = int(pag_es), int(pag_otro)
    res.aciertos_es = int(total.aciertos.get("es", 0))
    cand = {k: v for k, v in prop.items() if k != "?"}
    if hay_texto and cand:
        res.principal = max(cand, key=cand.get)
        dos = sum(sorted(cand.values(), reverse=True)[:2])
        res.confiable = bool(ok) and (cand[res.principal] >= UMBRAL_DOMINANTE or dos >= UMBRAL_DOS_IDIOMAS)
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

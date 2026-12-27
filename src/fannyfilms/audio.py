"""L'audio del film: tagliato, copiato, incollato, sostituito, senza mai spostare il resto.

Una modifica copre un intervallo di frame e dice che cosa si sente lì: niente, un pezzo del film o un suono importato.
Le modifiche si applicano in ordine e l'ultima vince. L'audio compresso è fatto di pacchetti di pochi centesimi di
secondo: si ricomprimono solo quelli toccati, gli altri restano identici.
"""

import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from .ff import ErroreFilm, Seguito
from .film import Film
from .formati import MKV, tracce
from .montaggio import accorpa, verifica_contenitore

SFUMO = 0.006  # secondi: ai bordi si passa da un suono all'altro in dissolvenza, altrimenti si sente uno scatto
INCERTEZZA = 0.002  # secondi: l'MKV arrotonda gli istanti al millesimo
MARGINE = 8  # pacchetti: di quanto si può allargare un ritocco per trovare una giunzione pulita
A_PACCHETTI = {"ac3": 1536, "eac3": 1536, "aac": 1024}  # campioni per pacchetto dei formati che si possono ritoccare


class NonRitoccabile(ErroreFilm):
    """Questa traccia va ricompressa tutta."""


# --- lettura ----------------------------------------------------------------------------------------------------------


class Traccia:
    """I campioni di una traccia. Il campione 0 è quello che si sente all'istante 'zero' del file."""

    BLOCCO, IN_MEMORIA = 10, 6  # secondi, blocchi

    def __init__(self, file: Path, indice: int, zero=0.0, disposizioni: tuple[str, ...] = ()):
        """disposizioni: i canali in cui convertire, un passaggio dopo l'altro (per esempio 5.1 e poi stereo)."""
        self.contenitore = av.open(str(file))
        self.flusso = self.contenitore.streams[indice]
        cc = self.flusso.codec_context
        self.codec, self.rate, self.zero = cc.name, cc.sample_rate, zero
        self.originale, self.disposizioni = cc.layout.name, disposizioni
        self.disposizione = disposizioni[-1] if disposizioni else self.originale
        self.canali = av.AudioLayout(self.disposizione).nb_channels
        primo = next((p for p in self.contenitore.demux(self.flusso) if p.pts is not None), None)
        self.origine = float(primo.pts * primo.time_base) if primo else zero
        self.blocchi: OrderedDict[int, np.ndarray] = OrderedDict()
        self.chiave = threading.Lock()
        self.prossimo, self.frame, self.resto = None, iter(()), None

    def chiudi(self):
        with self.chiave:
            self.contenitore.close()

    def posizione(self, istante: float, campioni: int) -> int:
        """Il campione che corrisponde a un istante del file. I pacchetti si susseguono a passo costante: l'istante
        scritto, arrotondato, serve solo a capire di quale si tratta."""
        k = (istante - self.origine) * self.rate / campioni
        if abs(k - round(k)) * campioni <= min(INCERTEZZA * self.rate, 0.1 * campioni):
            return round((self.origine - self.zero) * self.rate) + round(k) * campioni
        return round((istante - self.zero) * self.rate)

    def leggi(self, x: int, y: int) -> np.ndarray:
        """I campioni [x, y), un canale per riga. Dove la traccia non c'è, silenzio."""
        n = self.BLOCCO * self.rate
        if y <= x:
            return np.zeros((self.canali, 0), np.float32)
        with self.chiave:
            return np.concatenate([self._blocco(b)[:, max(0, x - b * n): y - b * n] for b in range(x // n, (y - 1) // n + 1)], 1)

    def _blocco(self, b: int) -> np.ndarray:
        if b not in self.blocchi:
            self.blocchi[b] = self._decodifica(b)
            if len(self.blocchi) > self.IN_MEMORIA:
                self.blocchi.popitem(last=False)
        self.blocchi.move_to_end(b)
        return self.blocchi[b]

    def _decodifica(self, b: int) -> np.ndarray:
        n = self.BLOCCO * self.rate
        a, z, uscita = b * n, (b + 1) * n, np.zeros((self.canali, n), np.float32)
        if self.prossimo != b:  # un secondo prima: i primi campioni dopo un salto non sono quelli giusti
            self.contenitore.seek(max(0, int((a / self.rate + self.zero - 1) * av.time_base)))
            self.frame, self.resto = self._decodificati(), None
        while pezzo := self.resto or next(self.frame, None):
            pos, dati = pezzo
            fine = pos + dati.shape[1]
            u, v = max(pos, a), min(fine, z)
            if u < v:
                uscita[:, u - a: v - a] = dati[:, u - pos: v - pos]
            self.resto = pezzo if fine > z else None
            if fine >= z:
                break
        self.prossimo = b + 1
        return uscita

    def _decodificati(self) -> Iterator[tuple[int, np.ndarray]]:
        passaggi = [av.AudioResampler("fltp", d) for d in self.disposizioni or (self.originale,)]
        atteso = None
        for p in self.contenitore.demux(self.flusso):
            try:
                frame = p.decode()
            except av.error.InvalidDataError:  # un pacchetto rovinato: al suo posto resta il silenzio
                continue
            for f in frame:
                pos = atteso if f.pts is None else self.posizione(float(f.pts * f.time_base), f.samples)
                if atteso is not None and abs(pos - atteso) <= 1.5 * INCERTEZZA * self.rate:
                    pos = atteso
                pezzi = [f]
                for r in passaggi:
                    pezzi = [y for x in pezzi for y in r.resample(x)]
                dati = np.concatenate([x.to_ndarray() for x in pezzi], 1) if pezzi else None
                if pos is not None and dati is not None:
                    atteso = pos + dati.shape[1]
                    yield pos, dati


def inizio_vero(file: Path) -> float:
    """L'istante del primo campione che si sente: negli MP3 il codificatore ne aggiunge qualcuno in testa, da saltare."""
    with av.open(str(file)) as c:
        f = next(c.decode(c.streams.audio[0]))
        return float(f.pts * f.time_base)


def apri_traccia(film: Film, indice: int) -> Traccia:
    return Traccia(film.percorso, indice, film.tempi[0])


def istante_nel_film(film: Film) -> Callable[[int], float]:
    """Secondi dal primo frame. Vale anche per il frame dopo l'ultimo: è la fine del film."""
    fine = film.tempi[-1] + 1 / float(film.fps)
    return lambda n: (film.tempi[n] if n < len(film.tempi) else fine) - film.tempi[0]


# --- modifiche --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Innesto:
    """I campioni [s, e) di una traccia, e che cosa vi si sente. 'suono' conta i campioni da s; None è silenzio."""

    s: int
    e: int
    suono: Callable[[int, int], np.ndarray] | None
    insieme: bool = False  # si aggiunge a quello che c'era, invece di prenderne il posto


def innesti(modifiche: list[dict], traccia: Traccia, istante: Callable[[int], float],
            suono: Callable[[str, Traccia], Traccia]) -> list[Innesto]:
    """Le modifiche tradotte in campioni di questa traccia. suono(id, traccia): un suono importato, letto con lo stesso
    passo e gli stessi canali."""
    def campione(n: int) -> int:
        return round(istante(n) * traccia.rate)

    elenco = []
    for m in modifiche:
        s, e, cosa, leggi = campione(m["da"]), campione(m["a"] + 1), m["cosa"], None
        if cosa and cosa["tipo"] == "film":
            inizio, sotto = campione(cosa["da"]), innesti(cosa["sotto"], traccia, istante, suono)
            e = min(e, s + campione(cosa["a"] + 1) - inizio)

            def leggi(u, v, inizio=inizio, sotto=sotto):
                return componi(traccia, sotto, inizio + u, inizio + v)
        elif cosa:
            altro = suono(cosa["id"], traccia)
            e, leggi = min(e, s + round(cosa["secondi"] * traccia.rate)), altro.leggi
        if s < e:
            elenco.append(Innesto(s, e, leggi, bool(m.get("insieme"))))
    return elenco


def componi(traccia: Traccia, elenco: list[Innesto], x: int, y: int) -> np.ndarray:
    """Quello che si sente tra i campioni x e y, con le modifiche."""
    k = next((k for k in reversed(range(len(elenco))) if elenco[k].s < y and elenco[k].e > x), None)
    if k is None or y <= x:
        return traccia.leggi(x, y)
    i, sotto = elenco[k], elenco[:k]
    parti = [componi(traccia, sotto, x, i.s)] if x < i.s else []
    parti.append(_dentro(traccia, sotto, i, max(x, i.s), min(y, i.e)))
    if y > i.e:
        parti.append(componi(traccia, sotto, i.e, y))
    return np.concatenate(parti, 1)


def _dentro(traccia: Traccia, sotto: list[Innesto], i: Innesto, u: int, v: int) -> np.ndarray:
    f = max(1, min(round(SFUMO * traccia.rate), (i.e - i.s) // 2))
    campioni = np.arange(u, v) + 0.5
    forza = np.clip(np.minimum(campioni - i.s, i.e - campioni) / f, 0, 1).astype(np.float32)
    uscita = i.suono(u - i.s, v - i.s) * forza if i.suono else np.zeros((traccia.canali, v - u), np.float32)
    if i.insieme:
        return uscita + componi(traccia, sotto, u, v)
    for a, b in ((u, min(v, i.s + f)), (max(u, i.e - f), v)):  # quello di prima serve solo per le dissolvenze
        if a < b:
            uscita[:, a - u: b - u] += componi(traccia, sotto, a, b) * (1 - forza[a - u: b - u])
    return uscita


def unisci(intervalli: list[tuple[int, int]], distanza=0) -> list[tuple[int, int]]:
    """Intervalli ordinati, con quelli che si toccano (o quasi) fusi insieme."""
    uniti: list[tuple[int, int]] = []
    for a, b in sorted(intervalli):
        if uniti and a <= uniti[-1][1] + distanza:
            uniti[-1] = (uniti[-1][0], max(b, uniti[-1][1]))
        else:
            uniti.append((a, b))
    return uniti


# --- compressione -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Codifica:
    codec: str
    rate: int
    disposizione: str
    kbit: int = 0
    opzioni: dict = field(default_factory=dict)
    formato: str = "fltp"  # come il codificatore vuole i campioni


def _prepara(cc, c: Codifica):
    cc.sample_rate, cc.layout, cc.format, cc.time_base = c.rate, c.disposizione, c.formato, Fraction(1, c.rate)
    if c.kbit:
        cc.bit_rate = c.kbit * 1000
    cc.options = c.opzioni


def comprimi(cc, c: Codifica, blocchi: Iterator[np.ndarray], inizio: int) -> Iterator[av.Packet]:
    """I pacchetti escono con l'istante del primo campione che contengono, contato come 'inizio'."""
    resto, pos, n = None, inizio, None
    for dati in blocchi:
        resto = dati if resto is None else np.concatenate([resto, dati], 1)
        if n is None:
            cc.open(strict=False)
            n = cc.frame_size or 4096
        interi = resto.shape[1] // n * n
        for k in range(0, interi, n):
            yield from cc.encode(_frame(resto[:, k: k + n], c, pos + k))
        resto, pos = resto[:, interi:], pos + interi
    if resto is not None and resto.shape[1]:
        yield from cc.encode(_frame(resto, c, pos))
    yield from cc.encode(None)


def _frame(dati: np.ndarray, c: Codifica, pts: int) -> av.AudioFrame:
    dati = np.clip(dati, -1, 1)
    if c.formato == "fltp":
        dati = np.ascontiguousarray(dati, np.float32)
    else:  # campioni interi, un canale dopo l'altro
        tipo, massimo = (np.int16, 32767) if c.formato == "s16" else (np.int32, 2**31 - 256)
        dati = np.round(dati.T.astype(np.float64) * massimo).astype(tipo).reshape(1, -1)
    f = av.AudioFrame.from_ndarray(dati, format=c.formato, layout=c.disposizione)
    f.sample_rate, f.pts, f.time_base = c.rate, pts, Fraction(1, c.rate)
    return f


def _a_blocchi(traccia: Traccia, elenco: list[Innesto], x: int, y: int, seguito: Seguito, segnala=lambda k: None):
    passo = 5 * traccia.rate
    for k in range(x, y, passo):
        seguito.controlla()
        yield componi(traccia, elenco, k, min(y, k + passo))
        segnala((min(y, k + passo) - x) / (y - x))


def _bit(dati: bytes, posto: int, quanti: int) -> int:
    return int.from_bytes(dati[:16].ljust(16, b"\0"), "big") >> (128 - posto - quanti) & (1 << quanti) - 1


def _come_dolby(codec: str, dati: bytes) -> dict:
    """Volume dichiarato e livelli per lo stereo scritti in un pacchetto: i ricevitori ne tengono conto, e un pezzo che
    ne dichiarasse altri si sentirebbe più forte o più piano del resto."""
    if codec == "eac3":
        volume = _bit(dati, 45, 5)
        return {"dialnorm": str(-(volume or 31))}
    canali, p, opzioni = _bit(dati, 48, 3), 51, {}
    if canali & 1 and canali != 1:
        opzioni["center_mixlev"] = {0: "0.707", 1: "0.595", 2: "0.5"}.get(_bit(dati, p, 2), "0.595")
        p += 2
    if canali & 4:
        opzioni["surround_mixlev"] = {0: "0.707", 1: "0.5", 2: "0"}.get(_bit(dati, p, 2), "0.5")
        p += 2
    if canali == 2:
        p += 2
    return opzioni | {"dialnorm": str(-(_bit(dati, p + 1, 5) or 31))}


# --- il film con l'audio nuovo ----------------------------------------------------------------------------------------


@dataclass
class Pista:
    """Una traccia audio del film e i suoi pacchetti, com'erano e come diventano."""

    traccia: Traccia
    elenco: list[Innesto]
    istanti: list[float]
    esempio: bytes  # un pacchetto qualsiasi
    byte: int
    nuovi: dict[int, bytes] = field(default_factory=dict)
    toccati: list[tuple[float, float]] | None = field(default_factory=list)  # secondi dal primo frame; None: tutta
    file: Path | None = None  # la traccia ricompressa per intero

    def ritocca(self, seguito: Seguito, segnala):
        """Ricomprime solo i pacchetti toccati e pochi altri attorno."""
        t, n = self.traccia, A_PACCHETTI.get(self.traccia.codec)
        if not n or t.canali > 6 or len(self.istanti) < 3:
            raise NonRitoccabile(f"L'audio {t.codec} non si può ritoccare a pezzi.")
        posti = [round((x - t.zero) * t.rate) for x in self.istanti]
        for i in self.elenco:  # un suono messo dove la traccia non c'è ancora, o non c'è più
            if i.suono and (i.s < posti[0] - 0.05 * t.rate or i.e > posti[-1] + n + 0.05 * t.rate):
                raise NonRitoccabile("La traccia non copre tutto il film.")
        tratti = [(max(0, bisect_right(posti, i.s) - 2), min(len(posti) - 1, bisect_left(posti, i.e))) for i in self.elenco]
        tratti = unisci([(a, b) for a, b in tratti if a <= b], distanza=2 * MARGINE + 2)
        durata = len(self.istanti) * n / t.rate
        kbit = round(len(self.esempio) * 8 * t.rate / n / 1000) if t.codec == "ac3" else round(self.byte * 8 / durata / 1000)
        if t.codec == "aac":
            kbit = max(kbit, 80 * t.canali)
        c = Codifica(t.codec, t.rate, t.originale, kbit, _come_dolby(t.codec, self.esempio) if t.codec != "aac" else {})
        totale, fatti = sum(b - a + 1 for a, b in tratti) or 1, 0
        for primo, ultimo in tratti:
            a, b = max(0, primo - MARGINE), min(len(posti) - 1, ultimo + MARGINE)
            if any(abs(posti[k] - posti[a] - (k - a) * n) > INCERTEZZA * t.rate for k in range(a, b + 1)):
                raise NonRitoccabile("L'audio ha dei buchi proprio in quel punto.")
            cc = av.CodecContext.create(c.codec, "w")
            _prepara(cc, c)
            cc.open(strict=False)
            if cc.frame_size != n or t.codec == "aac" and (cc.extradata or b"")[:2] != (t.flusso.codec_context.extradata or b"")[:2]:
                raise NonRitoccabile("L'audio è compresso in un modo che non so riprodurre.")
            # Il codificatore anticipa i pacchetti di qualche campione: si parte più avanti per ritrovarsi sulla stessa
            # griglia. I primi due pacchetti si buttano, perché non conoscono il suono che li precede.
            ancora, anticipo = t.posizione(self.istanti[a], n), {"aac": 1024}.get(t.codec, 256)
            x, y = ancora - 2 * n + anticipo, ancora + (b - a + 1) * n + anticipo
            quanti, nuovi = ultimo - primo + 1, {}
            blocchi = _a_blocchi(t, self.elenco, x, y, seguito, lambda q, n=quanti, f=fatti: segnala((f + q * n) / totale))
            for p in comprimi(cc, c, blocchi, x):
                k, avanzo = divmod(p.pts - ancora, n)
                if avanzo:
                    raise NonRitoccabile("I pacchetti nuovi non cadono al posto dei vecchi.")
                if a <= a + k <= b:
                    nuovi[a + k] = bytes(p)
            if any(k not in nuovi for k in range(a, b + 1)):
                raise NonRitoccabile("Mancano dei pacchetti.")
            i = self._giunta(nuovi, range(primo, a - 1, -1), n, prima=True)
            j = self._giunta(nuovi, range(ultimo, b + 1), n, prima=False)
            self.nuovi |= {k: nuovi[k] for k in range(i, j + 1)}
            self.toccati.append((self.istanti[i] - t.zero, self.istanti[j] - t.zero + n / t.rate))
            fatti += quanti

    def _giunta(self, nuovi: dict[int, bytes], posti: range, n: int, prima: bool) -> int:
        """Il pacchetto più vicino al ritocco da cui (o fino a cui) si può passare dai vecchi ai nuovi senza che si senta.

        Ogni pacchetto si sovrappone al successivo, e si completano solo se sono stati compressi allo stesso modo: vicino
        a un suono improvviso può non essere così. Si riascolta la giunzione e, se non è pulita, si prova un po' più in là."""
        t, fine, migliore = self.traccia, len(self.istanti) - 1, None
        vecchi = self._vecchi(min(posti) - 3, max(posti) + 3)
        for k in posti:
            if k == (0 if prima else fine):  # dall'altra parte non c'è niente
                return k
            fila = {q: vecchi[q] if (q < k if prima else q > k) else nuovi[q] for q in range(k - 3, k + 4)
                    if q in (vecchi if (q < k if prima else q > k) else nuovi)}
            errore = 0.0
            for q, sente in self._riascolta(fila, n):
                if q in ((k - 1, k) if prima else (k, k + 1)):
                    x = t.posizione(self.istanti[q], n)
                    vuole = np.clip(componi(t, self.elenco, x, x + n), -1, 1)
                    tollerato = max(0.06 * np.sqrt((vuole**2).mean()), 0.0015)
                    errore = max(errore, np.sqrt(((vuole - sente) ** 2).mean()) / tollerato)
            if migliore is None or errore < migliore[0]:
                migliore = errore, k
            if errore <= 1:
                break
        return migliore[1]

    def _vecchi(self, a: int, b: int) -> dict[int, bytes]:
        """I pacchetti del film dal numero a al numero b."""
        a, b, trovati = max(0, a), min(len(self.istanti) - 1, b), {}
        with av.open(self.traccia.contenitore.name) as c:
            c.seek(max(0, int((self.istanti[a] - 1) * av.time_base)))
            for p in c.demux(c.streams[self.traccia.flusso.index]):
                if p.pts is None:
                    continue
                k = bisect_left(self.istanti, float(p.pts * p.time_base))
                if k > b:
                    break
                if k >= a:
                    trovati[k] = bytes(p)
        return trovati

    def _riascolta(self, fila: dict[int, bytes], n: int) -> Iterator[tuple[int, np.ndarray]]:
        cc = av.CodecContext.create(self.traccia.codec, "r")
        if extra := self.traccia.flusso.codec_context.extradata:
            cc.extradata = extra
        for q, dati in sorted(fila.items()):
            p = av.Packet(dati)
            p.pts, p.time_base = q * n, Fraction(1, self.traccia.rate)
            for f in cc.decode(p):
                if f.samples == n:
                    yield f.pts // n, f.to_ndarray()

    def ricomprimi(self, fine: float, uscita: Path, seguito: Seguito, segnala):
        """Tutta la traccia: nello stesso formato se si può, altrimenti senza perdita."""
        t = self.traccia
        self.nuovi, self.toccati, self.file = {}, None, uscita
        if t.codec in A_PACCHETTI and t.canali <= 6:
            c = Codifica(t.codec, t.rate, t.originale, {1: 128, 2: 256}.get(t.canali, 640))
        else:
            fine_24 = t.codec in ("truehd", "dts", "dca") or getattr(t.flusso.codec_context.format, "bits", 16) > 16 and t.codec in (
                "flac", "alac", "pcm_s24le", "pcm_s24be", "pcm_s32le", "pcm_s32be", "mlp")
            c = Codifica("flac", t.rate, t.originale, 0, {}, "s32" if fine_24 else "s16")
        # Nel file provvisorio gli istanti sono quelli del film: comincia dal più antico tra audio e immagini.
        prima = round(t.zero * t.rate)
        inizio = max(-prima, min(0, round((self.istanti[0] - t.zero) * t.rate))) if self.istanti else 0
        if len(self.istanti) > 1:  # l'audio può durare più delle immagini
            fine = max(fine, 2 * self.istanti[-1] - self.istanti[-2] - t.zero)
        scrivi(t, self.elenco, inizio, round(fine * t.rate), uscita, c, "matroska", seguito, segnala, pts=inizio + prima)


def scrivi(t: Traccia, elenco: list[Innesto], x: int, y: int, uscita: Path, c: Codifica, contenitore: str, seguito: Seguito,
           segnala=lambda q: None, lingua="", opzioni: dict | None = None, pts=0):
    """Un file con i campioni [x, y). pts: il posto del primo, contato in campioni."""
    with av.open(str(uscita), "w", format=contenitore, options=opzioni or {}) as esce:
        s = esce.add_stream(c.codec, rate=c.rate, layout=c.disposizione)
        _prepara(s.codec_context, c)
        if lingua:
            s.metadata["language"] = lingua
        converti = av.AudioResampler("fltp", c.disposizione) if c.disposizione != t.disposizione else None

        def blocchi():
            for dati in _a_blocchi(t, elenco, x, y, seguito, segnala):
                if converti:
                    f = av.AudioFrame.from_ndarray(np.ascontiguousarray(dati), format="fltp", layout=t.disposizione)
                    f.sample_rate = t.rate
                    dati = np.concatenate([g.to_ndarray() for g in converti.resample(f)], 1)
                yield dati
        for p in comprimi(s.codec_context, c, blocchi(), pts):
            p.stream = s
            esce.mux(p)


def applica(film: Film, modifiche: list[dict], suono: Callable, uscita: Path, cartella: Path, seguito: Seguito | None = None,
            da=0.0, a=1.0) -> dict[int, list | None]:
    """Un MKV con lo stesso video e l'audio modificato. Restituisce, per ogni traccia audio, gli intervalli ricompressi
    (in secondi dal primo frame), oppure None se è stata ricompressa tutta."""
    seguito = seguito or Seguito()
    voci, quota = tracce(film)[0], a - da
    piste, pts = _esamina(film, [v.i for v in voci if v.tipo == "audio"], modifiche, suono, seguito)
    avanti = dict.fromkeys(piste, 0.0)

    def lavora(i: int):
        def segnala(q: float):
            avanti[i] = q
            seguito.avanzamento = da + quota * 0.4 * sum(avanti.values()) / len(avanti)
        pista = piste[i]
        try:
            if not next(v for v in voci if v.i == i).copiata:
                raise NonRitoccabile("")
            pista.ritocca(seguito, segnala)
        except NonRitoccabile:
            pista.ricomprimi(istante_nel_film(film)(len(film.tempi)), cartella / f"audio-{i}.mka", seguito, segnala)

    try:
        with ThreadPoolExecutor(4) as gruppo:
            list(gruppo.map(lavora, piste))
        comprese = [v.i for v in voci if v.tipo == "audio" or v.copiata and v.tipo == "subtitle"]
        base = cartella / "base-audio.mkv"
        _riscrivi(film, piste, pts, comprese, base, seguito, da + quota * 0.4, da + quota * 0.7)
        accorpa(film, base, comprese, uscita, seguito, da + quota * 0.7, a)
        base.unlink()
    finally:
        for p in piste.values():
            p.traccia.chiudi()
            if p.file:
                p.file.unlink(missing_ok=True)
    return {i: p.toccati for i, p in piste.items()}


def _esamina(film: Film, audio: list[int], modifiche: list[dict], suono: Callable, seguito: Seguito) -> tuple[dict[int, Pista], list[int]]:
    """Le tracce audio, e i pts del video in ordine di decodifica."""
    istanti, esempi, byte, pts = {i: [] for i in audio}, {}, dict.fromkeys(audio, 0), []
    with av.open(str(film.percorso)) as c:
        for k, p in enumerate(c.demux([c.streams[i] for i in (film.indice_video, *audio)])):
            if k % 5000 == 0:
                seguito.controlla()
            if p.pts is None:
                continue
            if (i := p.stream.index) == film.indice_video:
                pts.append(p.pts)
            else:
                istanti[i].append(float(p.pts * p.time_base))
                byte[i] += p.size
                esempi.setdefault(i, bytes(p))
    piste = {}
    for i in audio:
        t = apri_traccia(film, i)
        piste[i] = Pista(t, innesti(modifiche, t, istante_nel_film(film), suono), istanti[i], esempi.get(i, b""), byte[i])
    return piste, pts


def _riscrivi(film: Film, piste: dict[int, Pista], pts: list[int], comprese: list[int], uscita: Path, seguito: Seguito, da: float,
              a: float):
    """Copia i pacchetti del film nel loro ordine, mettendo quelli nuovi al posto dei vecchi."""
    ordine = sorted(pts)
    posto = {x: n for n, x in enumerate(ordine)}
    # Il muxer vuole dts crescenti e mai oltre il pts; nel file MKV finisce solo il pts.
    ritardo = max(ordine[k] - x for k, x in enumerate(pts))
    if len(posto) != len(pts):
        raise ErroreFilm("Il video ha due frame nello stesso istante.")
    intere = {i: av.open(str(p.file)) for i, p in piste.items() if p.file}
    try:
        with av.open(str(film.percorso)) as origine, \
                av.open(str(uscita), "w", format="matroska", options={"avoid_negative_ts": "disabled"}) as esce:
            uscite, attesa = {}, {}
            for i in (film.indice_video, *comprese):
                uscite[i] = esce.add_stream_from_template(intere[i].streams[0] if i in intere else origine.streams[i])
                if i != film.indice_video:
                    uscite[i].disposition = origine.streams[i].disposition
            flussi = {i: (p for p in c.demux(c.streams[0]) if p.pts is not None) for i, c in intere.items()}

            def intera_fino_a(istante: float):
                """Le tracce ricompresse avanzano insieme alle immagini."""
                for i, flusso in flussi.items():
                    while p := attesa.pop(i, None) or next(flusso, None):
                        t = float(p.pts * p.time_base)
                        if t > istante:
                            attesa[i] = p
                            break
                        q = av.Packet(bytes(p))
                        q.stream, q.time_base, q.duration, q.is_keyframe = uscite[i], Fraction(1, 1000), round(p.duration * p.time_base * 1000), True
                        q.pts = q.dts = round(t * 1000)
                        esce.mux(q)

            contati, scritti = dict.fromkeys(piste, 0), 0
            for p in origine.demux([origine.streams[i] for i in (film.indice_video, *comprese)]):
                if p.pts is None:
                    continue
                i = p.stream.index
                if i == film.indice_video:
                    p.dts = ordine[scritti] - ritardo
                    intera_fino_a(float(p.pts * p.time_base))
                    scritti += 1
                    if scritti % 2000 == 0:
                        seguito.controlla()
                        seguito.avanzamento = da + (a - da) * scritti / len(pts)
                elif i in intere:
                    continue
                elif i in piste:
                    k = contati[i]
                    contati[i] += 1
                    if k in piste[i].nuovi:
                        q = av.Packet(piste[i].nuovi[k])
                        q.pts, q.dts, q.duration, q.time_base, q.is_keyframe = p.pts, p.pts, p.duration, p.time_base, True
                        p = q
                p.stream = uscite[i]
                esce.mux(p)
            intera_fino_a(float("inf"))
    finally:
        for c in intere.values():
            c.close()


# --- verifica ---------------------------------------------------------------------------------------------------------


def verifica_audio(film: Film, nuovo: Film, modifiche: list[dict], suono: Callable, toccate: dict[int, list | None]) -> dict:
    """Il video e tutto l'audio non toccato devono essere gli stessi, byte per byte; quello toccato si riascolta e si
    confronta con quello voluto."""
    voci = tracce(film, MKV)[0]
    esito = verifica_contenitore(film, nuovo, voci, toccate)
    nuove = [i for i, t in enumerate(nuovo.tracce) if t[0] == "audio"]
    vecchie, somiglia = [v.i for v in voci if v.tipo == "audio"], True
    for i, j in zip(vecchie, nuove):
        prima, dopo = apri_traccia(film, i), apri_traccia(nuovo, j)
        elenco = innesti(modifiche, prima, istante_nel_film(film), suono)
        tratti = toccate[i] if toccate[i] is not None else [(e.s / prima.rate, e.e / prima.rate) for e in elenco]
        try:
            somiglia &= all(suona_uguale(prima, elenco, dopo, x, y) for x, y in _campioni(tratti, prima.rate))
        finally:
            prima.chiudi()
            dopo.chiudi()
    esito["audio_modificato_giusto"] = bool(somiglia)
    esito["ok"] = esito["ok"] and esito["audio_modificato_giusto"]
    return esito


def _campioni(tratti: list[tuple[float, float]], rate: int) -> list[tuple[int, int]]:
    """Dove riascoltare: i bordi di ogni tratto, e qualche punto in mezzo a quelli lunghi."""
    punti = []
    for a, b in tratti:
        if b - a <= 30:
            punti.append((a - 0.5, b + 0.5))
        else:
            punti += [(a - 0.5, a + 8), (b - 8, b + 0.5), *((a + (b - a) * q - 2, a + (b - a) * q + 2) for q in (0.25, 0.5, 0.75))]
    return [(round(a * rate), round(b * rate)) for a, b in punti]


def suona_uguale(voluta: Traccia, elenco: list[Innesto], sentita: Traccia, x: int, y: int, spostata=0) -> bool:
    """La compressione cambia un po' ogni campione: si confronta un quarto di secondo alla volta, con larghezza."""
    vuole = componi(voluta, elenco, x, y).astype(np.float64)
    sente = sentita.leggi(x - spostata, y - spostata).astype(np.float64)
    if vuole.shape != sente.shape:
        return False
    n = voluta.rate // 4
    forza = np.sqrt((vuole**2).mean())
    for k in range(0, vuole.shape[1] - n + 1, n):
        v, s = np.clip(vuole[:, k: k + n], -1, 1), sente[:, k: k + n]
        if np.sqrt(((v - s) ** 2).mean()) > max(0.5 * np.sqrt((v**2).mean()), 0.12 * forza, 0.003):
            return False
    return True

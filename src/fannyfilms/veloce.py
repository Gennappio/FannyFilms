"""Esportazione veloce: ricodifica solo i tratti attorno alle sostituzioni e copia il resto del video così com'è.

Un video compresso si può tagliare solo sui keyframe. Per ogni sostituzione si ricodifica quindi dal keyframe
precedente a quello successivo, e i nuovi pacchetti prendono il posto dei vecchi con gli stessi istanti.
"""

from collections import defaultdict
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

import av
import numpy as np

from .ff import ErroreFilm, Seguito, ffmpeg
from .film import Film
from .formati import tracce
from .montaggio import (Toppa, accorpa, codifica_video, contenitore_ok, controlla_contenitore, controlla_toppe,
                        etichette_uscita, filtri_toppe)

CODEC = {"hevc": {"parametri": {32, 33, 34}, "chiavi": {16, 17, 18, 19, 20, 21}},
         "h264": {"parametri": {7, 8}, "chiavi": {5}}}  # in H.264 si può ripartire solo da un vero IDR
CRA, BLA = 21, 18


class NonPossibile(ErroreFilm):
    """Questo film va esportato ricodificandolo tutto."""


@dataclass(frozen=True)
class Tratto:
    """Frame [s, e) da ricodificare: sostituiscono i pacchetti [i, j) in ordine di decodifica."""

    s: int
    e: int
    i: int
    j: int


def _tipo(codec: str, nal: bytes) -> int:
    return (nal[0] >> 1) & 63 if codec == "hevc" else nal[0] & 31


def _unita(dati: bytes) -> list[bytes]:
    """Le unità NAL di un pacchetto, ciascuna preceduta da 4 byte di lunghezza."""
    unita, p = [], 0
    while p + 4 <= len(dati):
        n = int.from_bytes(dati[p: p + 4], "big")
        unita.append(dati[p + 4: p + 4 + n])
        p += 4 + n
    if p != len(dati) or not all(unita):
        raise NonPossibile("Il video ha una struttura che non so tagliare.")
    return unita


def _parametri(codec: str, extra: bytes) -> list[bytes]:
    """VPS/SPS/PPS dall'intestazione della traccia (hvcC o avcC)."""
    if not extra or extra[0] != 1 or (extra[21] if codec == "hevc" else extra[4]) & 3 != 3:
        raise NonPossibile("L'intestazione del video non è nel formato previsto.")
    unita, gruppi, p = [], [], 0
    if codec == "hevc":
        p = 23
        for _ in range(extra[22]):
            gruppi.append(int.from_bytes(extra[p + 1: p + 3], "big"))
            p += 3
            for _ in range(gruppi[-1]):
                n = int.from_bytes(extra[p: p + 2], "big")
                unita.append(extra[p + 2: p + 2 + n])
                p += 2 + n
    else:
        p = 5
        for maschera in (31, 255):
            quanti = extra[p] & maschera
            p += 1
            for _ in range(quanti):
                n = int.from_bytes(extra[p: p + 2], "big")
                unita.append(extra[p + 2: p + 2 + n])
                p += 2 + n
    return [u for u in unita if _tipo(codec, u) in CODEC[codec]["parametri"]]


def _con_lunghezza(unita: list[bytes]) -> bytes:
    return b"".join(len(u).to_bytes(4, "big") + u for u in unita)


def trova_tratti(film: Film, toppe: list[Toppa]) -> tuple[list[Tratto], list[int]]:
    """Per ogni sostituzione, il tratto più corto che si può ricodificare da solo; e i pts in ordine di decodifica."""
    if film.codec not in CODEC:
        raise NonPossibile(f"L'esportazione veloce non gestisce il formato {film.codec}.")
    pts, chiavi = [], {}
    with av.open(str(film.percorso)) as c:
        v = c.streams[film.indice_video]
        _parametri(film.codec, v.codec_context.extradata)
        for p in c.demux(v):
            if p.pts is None:
                continue
            if p.is_keyframe:
                chiavi[len(pts)] = any(_tipo(film.codec, u) in CODEC[film.codec]["chiavi"] for u in _unita(bytes(p)))
            pts.append(p.pts)
    ordine = sorted(pts)
    if len(pts) != len(film.tempi) or len(set(pts)) != len(pts):
        raise NonPossibile("I pacchetti del film non corrispondono ai suoi frame.")
    posto = {t: n for n, t in enumerate(ordine)}
    # Si può tagliare prima del pacchetto k se quelli precedenti contengono esattamente i primi k frame.
    massimo, inizi, fini = -1, [0], []
    for k, t in enumerate(pts):
        if k in chiavi and massimo == k - 1:
            if k:
                inizi.append(k)
            if chiavi[k] and k:
                fini.append((posto[t], k))
        massimo = max(massimo, posto[t])
    tratti: list[Tratto] = []
    for t in sorted(toppe, key=lambda t: t.a):
        s = max(k for k in inizi if k <= t.a)
        e, j = next(((e, j) for e, j in fini if e > t.b), (len(pts), len(pts)))
        if tratti and s < tratti[-1].e:  # due sostituzioni vicine: un tratto solo
            prima = tratti.pop()
            s, e, j = prima.s, max(e, prima.e), max(j, prima.j)
        tratti.append(Tratto(s, e, s, j))
    return tratti, pts


def _ricodifica(film: Film, toppe: list[Toppa], t: Tratto, uscita: Path, seguito: Seguito, da: float, a: float):
    dentro = [x for x in toppe if t.s <= x.a and x.b < t.e]
    partenza = film.seek(t.s)
    filtri, fine = filtri_toppe(film, dentro, partenza)
    seguito.ffmpeg("-ss", f"{partenza:.6f}", "-i", film.percorso, "-filter_complex", ";".join(filtri),
                   "-map", fine, "-map_chapters", -1, "-frames:v", t.e - t.s, *codifica_video(film, 0, gop_chiusi=True),
                   *etichette_uscita(film),
                   "-fps_mode", "passthrough", "-enc_time_base", "demux", uscita, frame=t.e - t.s, da=da, a=a)


def _pacchetti_nuovi(film: Film, file: Path, t: Tratto) -> list[tuple[int, bool, bytes]]:
    """(frame, keyframe, dati) dei pacchetti ricodificati, pronti per stare in mezzo a quelli vecchi."""
    with av.open(str(file)) as c:
        v = c.streams.video[0]
        intestazione = _con_lunghezza(_parametri(film.codec, v.codec_context.extradata))
        nuovi = [(p.pts, p.is_keyframe, bytes(p)) for p in c.demux(v) if p.pts is not None]
    if len(nuovi) != t.e - t.s:
        raise NonPossibile(f"Il tratto ricodificato ha {len(nuovi)} frame invece di {t.e - t.s}.")
    posto = {x: n for n, x in enumerate(sorted(p for p, _, _ in nuovi))}
    return [(t.s + posto[p], k, _con_intestazione(film.codec, d, intestazione) if k else d) for p, k, d in nuovi]


def _con_intestazione(codec: str, dati: bytes, intestazione: bytes) -> bytes:
    """Il pezzo ricodificato ha parametri diversi dal resto. Chi salta da un punto all'altro del film riparte da un
    keyframe qualsiasi: ognuno deve quindi portare i propri, altrimenti il lettore userebbe gli ultimi incontrati."""
    if any(_tipo(codec, u) in CODEC[codec]["parametri"] for u in _unita(dati)):
        return dati
    return intestazione + dati


def inserisci_veloce(film: Film, toppe: list[Toppa], uscita: Path, cartella: Path, seguito: Seguito | None = None,
                     fino_a=1.0) -> list[Tratto]:
    seguito = seguito or Seguito()
    controlla_toppe(film, toppe)
    tratti, pts = trova_tratti(film, toppe)
    totale, fatti, nuovi = sum(t.e - t.s for t in tratti), 0, defaultdict(list)
    for k, t in enumerate(tratti):
        file, quota = cartella / f"tratto-{k}.mkv", 0.6 * fino_a / totale
        _ricodifica(film, toppe, t, file, seguito, quota * fatti, quota * (fatti + t.e - t.s))
        fatti += t.e - t.s
        # Ogni pacchetto nuovo prende il posto di uno vecchio: scriverli tutti insieme li allontanerebbe dall'audio.
        for n, x in enumerate(_pacchetti_nuovi(film, file, t)):
            nuovi[min(t.i + n, t.j)].append(x)

    ordine = sorted(pts)
    posto = {x: n for n, x in enumerate(ordine)}
    tenuti = _tenuti(tratti, [posto[x] for x in pts])
    ripartenze = {next((q for q in range(t.j, len(pts)) if q in tenuti), None) for t in tratti}
    sequenza = []  # frame nell'ordine in cui verranno scritti
    for q in range(len(pts)):
        sequenza += [n for n, _, _ in nuovi.get(q, ())] + ([posto[pts[q]]] if q in tenuti else [])
    if sorted(sequenza) != list(range(len(pts))):
        raise NonPossibile("Il video ricomposto non avrebbe tutti i frame.")
    # Il muxer vuole dts crescenti e mai oltre il pts; nel file MKV finisce solo il pts.
    ritardo = max(ordine[k] - ordine[n] for k, n in enumerate(sequenza))

    base = cartella / "base.mkv"
    comprese = [x.i for x in tracce(film)[0] if x.copiata and x.tipo in ("audio", "subtitle")]
    with av.open(str(film.percorso)) as origine, \
            av.open(str(base), "w", format="matroska", options={"avoid_negative_ts": "disabled"}) as esce:
        v = origine.streams[film.indice_video]
        traccia, scritti, q = esce.add_stream_from_template(v), 0, 0
        altre = {i: esce.add_stream_from_template(origine.streams[i]) for i in comprese}
        for i, x in altre.items():
            x.disposition = origine.streams[i].disposition
        intestazione = _con_lunghezza(_parametri(film.codec, v.codec_context.extradata))

        def scrivi(frame: int, chiave: bool, dati: bytes):
            nonlocal scritti
            p = av.Packet(dati)
            p.stream, p.time_base, p.is_keyframe = traccia, v.time_base, chiave
            p.pts, p.dts = ordine[frame], ordine[scritti] - ritardo
            esce.mux(p)
            scritti += 1

        for p in origine.demux([v, *(origine.streams[i] for i in comprese)]):
            if p.pts is None:
                continue
            if p.stream.index != film.indice_video:
                p.stream = altre[p.stream.index]
                esce.mux(p)
                continue
            for x in nuovi.get(q, ()):
                scrivi(*x)
            if q in tenuti:
                dati = bytes(p)
                if q in ripartenze:
                    dati = _rientro(film.codec, dati)
                if p.is_keyframe or q in ripartenze:
                    dati = _con_intestazione(film.codec, dati, intestazione)
                scrivi(posto[p.pts], p.is_keyframe, dati)
            if q % 2000 == 0:
                seguito.controlla()
                seguito.avanzamento = fino_a * (0.6 + 0.2 * q / len(pts))
            q += 1
    accorpa(film, base, comprese, uscita, seguito, da=0.8 * fino_a, a=fino_a)
    base.unlink()
    return tratti


def _tenuti(tratti: list[Tratto], frame: list[int]) -> set[int]:
    """Posizioni dei pacchetti originali da copiare. Quelli che seguono un keyframe ma si vedono prima
    dipendono anche da ciò che lo precede: sono già compresi nel tratto ricodificato."""
    tolti = set()
    for t in tratti:
        tolti.update(range(t.i, t.j))
        q = t.j + 1
        while q < len(frame) and q < t.j + 64:
            if frame[q] < t.e:
                tolti.add(q)
            q += 1
    return set(range(len(frame))) - tolti


def _rientro(codec: str, dati: bytes) -> bytes:
    """Il keyframe da cui riprende l'originale. In HEVC un CRA conta i frame a partire da quelli prima, che ora
    sono altri: diventa un BLA, il tipo previsto dallo standard per le giunzioni. L'immagine non cambia."""
    if codec != "hevc":
        return dati
    return _con_lunghezza([bytes([u[0] & 0x81 | BLA << 1]) + u[1:] if _tipo(codec, u) == CRA else u for u in _unita(dati)])


def verifica_veloce(film: Film, nuovo: Film, toppe: list[Toppa], tratti: list[Tratto], cartella: Path,
                    seguito: Seguito | None = None, da=0.0, a=1.0) -> dict:
    """Fuori dai tratti ricodificati i dati compressi devono essere gli stessi, byte per byte. Dentro, e per due
    secondi attorno, si decodifica e si confronta l'immagine: è lì che una giunzione sbagliata si vedrebbe."""
    seguito = seguito or Seguito()
    esito = controlla_contenitore(film, nuovo)
    seguito.avanzamento = da + (a - da) * 0.3
    esito["pacchetti_diversi_fuori"] = _pacchetti_diversi(film, nuovo, tratti, seguito)
    seguito.avanzamento = da + (a - da) * 0.6
    ricodificati, toccati = np.zeros(len(film.tempi), bool), np.zeros(len(film.tempi), bool)
    for t in tratti:
        ricodificati[t.s: t.e] = True
    for t in toppe:
        toccati[t.a: t.b + 1] = True
    fuori, dentro, margine = [], [], round(2 * float(film.fps))
    for t in tratti:
        seguito.controlla()
        x, y = max(0, t.s - margine), min(len(film.tempi), t.e + margine)
        valori = _confronta_tratto(film, nuovo, x, y, cartella)
        fuori += list(valori[~toccati[x:y]])
        dentro += list(valori[toccati[x:y]])
    esito["frame_ricodificati"] = int(ricodificati.sum())
    esito["somiglianza_minima_fuori"] = round(float(min(fuori)), 4) if fuori else None
    esito["somiglianza_media_dentro"] = round(float(np.mean(dentro)), 4)
    esito["ok"] = (contenitore_ok(esito) and esito["pacchetti_diversi_fuori"] == 0
                   and (esito["somiglianza_minima_fuori"] or 1) > 0.95)
    seguito.avanzamento = a
    return esito


def _pacchetti_diversi(film: Film, nuovo: Film, tratti: list[Tratto], seguito: Seguito) -> int:
    """Confronta in ordine i pacchetti video originali rimasti con quelli del nuovo file."""
    zone = [(film.tempi[t.s] - 0.004, film.tempi[t.e - 1] + 0.004) for t in tratti]
    scarto = nuovo.inizio_contenitore - film.inizio_contenitore

    def originali(f: Film, sposta: float):
        with av.open(str(f.percorso)) as c:
            v = c.streams[f.indice_video]
            for k, p in enumerate(c.demux(v)):
                if p.pts is None:
                    continue
                if k % 2000 == 0:
                    seguito.controlla()
                t = float(p.pts * p.time_base) - sposta
                if not any(x <= t <= y for x, y in zone):
                    yield round(t, 3), bytes(p)

    diversi = 0
    for x, y in zip_longest(originali(film, 0.0), originali(nuovo, scarto)):
        if x is None or y is None or abs(x[0] - y[0]) > 0.0021:
            diversi += 1
        # I keyframe possono avere in testa l'intestazione aggiunta; al rientro nell'originale ne cambia anche il tipo.
        elif x[1] != y[1] and not y[1].endswith((x[1], _rientro(film.codec, x[1]))):
            diversi += 1
    return diversi


def _confronta_tratto(film: Film, nuovo: Film, a: int, b: int, cartella: Path) -> np.ndarray:
    file, n = cartella / "tratto.txt", b - a
    ffmpeg("-xerror", "-ss", f"{film.seek(a):.6f}", "-i", film.percorso, "-ss", f"{nuovo.seek(a):.6f}", "-i", nuovo.percorso,
           "-lavfi", f"[0:V:0]trim=end_frame={n},settb=1/1000,setpts=N[x];[1:V:0]trim=end_frame={n},settb=1/1000,setpts=N[y];"
                     f"[x][y]ssim=stats_file={file.name}", "-f", "null", "-", cartella=cartella)
    valori = np.array([float(r.split("All:")[1].split()[0]) for r in file.read_text().splitlines()])
    if len(valori) != n:
        raise ErroreFilm(f"Attorno al frame {a} si decodificano {len(valori)} frame invece di {n}.")
    return valori

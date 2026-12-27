"""Rifiniture della clip prima di metterla nel film: colore, grana, dissolvenze, movimento.

Le correzioni si misurano confrontando la clip con i frame originali dello stesso punto. I valori sono sempre in
livelli su 255, anche per i film a 10 bit.
"""

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import lavori
from .ff import ErroreFilm, ffprobe_json
from .film import Film, Riquadro
from .montaggio import Pezzo, Toppa, adatta

BASE = {"colore": 100, "grana": "film", "movimento": "netto", "sfuma_inizio": 0, "sfuma_fine": 0}
GRANA = {"nessuna": 0.0, "leggera": 1.2, "marcata": 2.8}  # deviazione standard; "film" si misura
FORMATI = {"yuv420p": (1, 1, 1), "yuv420p10le": (1, 1, 4), "yuv422p": (1, 0, 1), "yuv422p10le": (1, 0, 4)}
BLOCCO, LOTTO = 16, 16
PASSA_ALTO = 6.0


def normalizza(dati: dict | None, frame: int) -> dict:
    r = BASE | {k: v for k, v in (dati or {}).items() if k in BASE}
    try:
        r |= {k: int(r[k]) for k in ("colore", "sfuma_inizio", "sfuma_fine")}
    except (TypeError, ValueError):
        raise ErroreFilm("Rifinitura non valida.") from None
    if not 0 <= r["colore"] <= 100 or r["grana"] not in {"film", *GRANA} or r["movimento"] not in ("netto", "fluido"):
        raise ErroreFilm("Rifinitura non valida.")
    if min(r["sfuma_inizio"], r["sfuma_fine"]) < 0 or r["sfuma_inizio"] + r["sfuma_fine"] > frame:
        raise ErroreFilm(f"Le due dissolvenze insieme non possono superare i {frame} frame della sostituzione.")
    return r


def prepara_toppa(scheda: Path, film: Film, uscita: Path) -> tuple[Toppa, dict]:
    """Dalla clip alla toppa rifinita, come entrerà nel film. Anteprima ed esportazione passano da qui."""
    s = lavori.leggi(scheda)
    r, clip = normalizza(s.get("ritocchi"), s["a"] - s["da"] + 1), lavori.clip(scheda, s)
    pezzo, agli_estremi = None, s["modo"] != "inizio"
    if s["modo"] == lavori.SPEZZONE:
        pezzo = Pezzo(Film.apri(clip, scheda.parent.parent / "cache"), s["inizio"], s["fine"], s["quadro"] == "intero")
        agli_estremi = s["ritmo"] == "adatta"
    grezza = uscita.with_suffix(".grezza.mkv")
    try:
        toppa, m = adatta(clip, film, s["da"], s["a"], Riquadro(*s["riquadro"]), grezza, agli_estremi=agli_estremi,
                          fluido=r["movimento"] == "fluido", pezzo=pezzo)
        m["ritocchi"] = r
        if r["colore"] or r["grana"] != "nessuna" or r["sfuma_inizio"] or r["sfuma_fine"]:
            m |= ritocca(film, toppa, uscita, s["modo"], r)
        else:
            grezza.replace(uscita)
    finally:
        grezza.unlink(missing_ok=True)
    return Toppa(toppa.a, toppa.b, uscita, toppa.riquadro), m


class Fotogrammi:
    """Forma dei frame grezzi: come passare da byte a piani Y, U, V in virgola mobile e viceversa."""

    def __init__(self, film: Film, r: Riquadro):
        if film.pix_fmt not in FORMATI:
            raise ErroreFilm(f"Formato pixel {film.pix_fmt} non gestito.")
        sx, sy, self.q = FORMATI[film.pix_fmt]
        self.tipo = np.uint8 if self.q == 1 else np.dtype("<u2")
        self.forme = [(r.h, r.w), (r.h >> sy, r.w >> sx), (r.h >> sy, r.w >> sx)]
        self.byte = sum(h * w for h, w in self.forme) * (1 if self.q == 1 else 2)
        self.pix_fmt, self.r = film.pix_fmt, r

    def piani(self, dati: bytes) -> list[np.ndarray]:
        grezzi, piani, i = np.frombuffer(dati, self.tipo), [], 0
        for h, w in self.forme:
            piani.append(grezzi[i: i + h * w].reshape(h, w).astype(np.float32) / self.q)
            i += h * w
        return piani

    def byte_da(self, piani: list[np.ndarray], caso: np.random.Generator) -> bytes:
        """Arrotonda con un pizzico di rumore: senza, le correzioni lascerebbero gradini nelle sfumature."""
        massimo = 256 * self.q - 1
        return b"".join(np.clip(np.floor(p * self.q + caso.random(p.shape, np.float32)), 0, massimo)
                        .astype(self.tipo).tobytes() for p in piani)

    def leggi(self, *ingresso, frame: int, filtro="null"):
        """I byte di ogni frame, uno alla volta."""
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", *map(str, ingresso), "-map", "0:V:0", "-frames:v",
                              str(frame), "-vf", filtro, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt",
                              self.pix_fmt, "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            for k in range(frame):
                dati = p.stdout.read(self.byte)
                if len(dati) != self.byte:
                    raise ErroreFilm(f"Lettura interrotta al frame {k} di {frame}.")
                yield dati
        finally:
            p.stdout.close()
            p.kill()
            p.wait()

    def originali(self, film: Film, a: int, b: int):
        return self.leggi("-ss", f"{film.seek(a):.6f}", "-i", film.percorso, frame=b - a + 1, filtro=self.r.filtro)


# --- colore ----------------------------------------------------------------------------------------------------------


def _blocchi(piani: list[np.ndarray]) -> list[np.ndarray]:
    """Medie di blocchi: tolgono grana e piccoli spostamenti dal confronto."""
    righe, colonne = piani[0].shape[0] // BLOCCO, piani[0].shape[1] // BLOCCO
    medie = []
    for p in piani:
        h, w = BLOCCO * p.shape[0] // piani[0].shape[0], BLOCCO * p.shape[1] // piani[0].shape[1]
        medie.append(p[: righe * h, : colonne * w].reshape(righe, h, colonne, w).mean((1, 3)).ravel())
    return medie


def _retta(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    """(guadagno, scarto, quota di punti d'accordo) che portano x su y, ignorando le parti cambiate dall'IA."""
    centro, d = float(np.median(x)), y - x
    g, c = 0.0, float(np.median(d))
    for _ in range(12):
        resto = d - g * (x - centro) - c
        scala = max(0.6, 1.4826 * float(np.median(np.abs(resto))))
        w = np.clip(1 - (resto / (4.685 * scala)) ** 2, 0, None) ** 2
        somma = float(w.sum())
        mx, md = float((w * (x - centro)).sum() / somma), float((w * d).sum() / somma)
        # Rapporto tra i contrasti, non pendenza della regressione: quella cala da sola quando il contenuto si è
        # spostato tra clip e film. Il termine in più tiene il guadagno vicino a 1 se l'immagine è quasi uniforme.
        my = mx + md
        vx, vy = ((w * (v - m) ** 2).sum() / somma for v, m in ((x - centro, mx), (y - centro, my)))
        g = min(0.18, max(-0.15, float(np.sqrt((vy + 4) / (vx + 4))) - 1))
        c = md - g * mx
    d_accordo = float(np.mean(np.abs(d - g * (x - centro) - c) < 4))
    return 1 + g, c - g * centro, d_accordo


def _correzione(coppie: list[tuple]) -> np.ndarray | None:
    """Guadagno e scarto per Y, U, V da uno o più frame; None se clip e film non si somigliano abbastanza."""
    esito = []
    for canale in range(3):
        x, y = (np.concatenate([c[lato][canale] for c in coppie]) for lato in (0, 1))
        g, c, accordo = _retta(x, y)
        if canale == 0 and (accordo < 0.35 or abs(float(np.median(x)) * (g - 1) + c) > 15):
            return None
        esito.append((g, c))
    return np.array(esito, np.float32)


def curva_colore(clip: dict, film: dict, frame: int, modo: str) -> list[tuple[int, np.ndarray]]:
    """Correzioni a certi frame, da interpolare. Da 'clip' e 'film' arrivano i blocchi dei frame campionati.

    Misurato sulle clip vere: i frame agganciati (il primo, e l'ultimo in 'estremi') escono più scuri di circa due
    livelli, e quelli subito dopo no. Per questo i primi hanno ciascuno la propria correzione.
    """
    if modo in ("modifica", lavori.SPEZZONE):
        tutta = _correzione([(clip[k], film[k]) for k in clip])
        return [] if tutta is None else [(0, tutta)]
    nodi = []
    for lato in ("inizio", "fine") if modo == "estremi" else ("inizio",):
        posti = [k for k in _campioni_bordo(frame, modo) if (k < frame / 2) == (lato == "inizio") or modo == "inizio"]
        distanza = (lambda k: k) if lato == "inizio" else (lambda k: frame - 1 - k)
        singoli, resto = [k for k in posti if distanza(k) < 4], [k for k in posti if distanza(k) >= 4]
        nodi += [(k, _correzione([(clip[k], film[k])])) for k in singoli]
        if resto:
            nodi.append((min(resto, key=distanza), _correzione([(clip[k], film[k]) for k in resto])))
    return sorted(((k, c) for k, c in nodi if c is not None), key=lambda x: x[0])


def _campioni_bordo(frame: int, modo: str) -> list[int]:
    inizio = set(range(min(10, frame)))
    return sorted(inizio | set(range(max(0, frame - 10), frame)) if modo == "estremi" else inizio)


def _colore_al_frame(nodi: list, k: int) -> np.ndarray:
    posti = [p for p, _ in nodi]
    valori = np.stack([c for _, c in nodi])
    return np.array([[np.interp(k, posti, valori[:, i, j]) for j in range(2)] for i in range(3)], np.float32)


# --- grana -----------------------------------------------------------------------------------------------------------


def _residuo(y: np.ndarray) -> np.ndarray:
    r = 4 * y[1:-1, 1:-1] - 2 * (y[:-2, 1:-1] + y[2:, 1:-1] + y[1:-1, :-2] + y[1:-1, 2:])
    return (r + y[:-2, :-2] + y[:-2, 2:] + y[2:, :-2] + y[2:, 2:]) / PASSA_ALTO


FASCE = np.linspace(16, 235, 9)


def _livello_grana(y: np.ndarray) -> np.ndarray:
    """Quanto rumore fine c'è a ogni luminosità, guardando solo le zone più lisce. NaN dove non si può dire."""
    r = _residuo(y)
    h, w = r.shape[0] // BLOCCO, r.shape[1] // BLOCCO
    def a_blocchi(p): return p[: h * BLOCCO, : w * BLOCCO].reshape(h, BLOCCO, w, BLOCCO)
    rumore, luce = a_blocchi(r).std((1, 3)).ravel(), a_blocchi(y[1:-1, 1:-1]).mean((1, 3)).ravel()
    esito = np.full(8, np.nan)
    for i in range(8):
        dentro = rumore[(luce >= FASCE[i]) & (luce < FASCE[i + 1])]
        if len(dentro) >= 40:
            esito[i] = np.percentile(dentro, 25)
    return esito


def _rumore(forma: tuple, caso: np.random.Generator) -> np.ndarray:
    """Rumore a varianza unitaria, appena ammorbidito come la grana di pellicola."""
    c = 0.3
    n = caso.standard_normal((forma[0] + 2, forma[1] + 2), np.float32)
    n = c * (n[:-2] + n[2:]) + n[1:-1]
    n = c * (n[:, :-2] + n[:, 2:]) + n[:, 1:-1]
    return n / (1 + 2 * c * c)


def _grana_da_aggiungere(clip: list[np.ndarray], film: list[np.ndarray]) -> np.ndarray:
    """Quello che manca alla clip per avere la stessa grana del film, per fascia di luminosità."""
    with np.errstate(all="ignore"):
        c, f = (np.array([_livello_grana(y) for y in lista]) for lista in (clip, film))
        c, f = (np.array([np.median(x[~np.isnan(x)]) if (~np.isnan(x)).any() else np.nan for x in m.T]) for m in (c, f))
    unita = float(_residuo(_rumore((256, 256), np.random.default_rng(1))).std())
    manca = np.sqrt(np.clip(f**2 - c**2, 0, None)) / unita
    note = ~np.isnan(manca)
    return np.interp(np.arange(8), np.arange(8)[note], manca[note]) if note.any() else np.zeros(8)


# --- tutto insieme ---------------------------------------------------------------------------------------------------


def ritocca(film: Film, toppa: Toppa, uscita: Path, modo: str, r: dict) -> dict:
    """Scrive in 'uscita' la toppa rifinita, senza perdita. Restituisce quello che ha misurato."""
    n, forma = toppa.b - toppa.a + 1, Fotogrammi(film, toppa.riquadro)
    if modo in ("modifica", lavori.SPEZZONE):
        campioni = sorted({round(k) for k in np.linspace(0, n - 1, min(n, 10))})
    else:
        campioni = _campioni_bordo(n, modo)
    nodi, manca = [], np.zeros(8)
    if r["colore"] or r["grana"] == "film":
        scelti, blocchi, luce = set(campioni), ({}, {}), ([], [])
        per_grana = set(campioni[:: max(1, len(campioni) // 4)])
        ultimo = campioni[-1] + 1
        coppie = zip(forma.leggi("-i", toppa.file, frame=ultimo), forma.originali(film, toppa.a, toppa.a + ultimo - 1))
        for k, coppia in enumerate(coppie):
            if k in scelti:
                for lato, dati in enumerate(coppia):
                    piani = forma.piani(dati)
                    blocchi[lato][k] = _blocchi(piani)
                    if k in per_grana:
                        luce[lato].append(piani[0])
        nodi = curva_colore(*blocchi, n, modo) if r["colore"] else []
        manca = _grana_da_aggiungere(*luce) if r["grana"] == "film" else manca
    if r["grana"] in GRANA:
        # Come in pellicola, meno visibile nei neri e nei bianchi.
        manca = GRANA[r["grana"]] * np.array([0.6, 0.9, 1, 1, 1, 0.9, 0.7, 0.4])
    if float(manca.max()) < 0.3:
        manca = np.zeros(8)  # meno di un terzo di livello: sparirebbe nell'arrotondamento
    centri = (FASCE[:-1] + FASCE[1:]) / 2

    def rifinisci(voce: tuple) -> bytes:
        k, clip, originale = voce
        peso = min(1.0, (k + 1) / (r["sfuma_inizio"] + 1), (n - k) / (r["sfuma_fine"] + 1))
        if not nodi and not manca.any() and peso == 1:
            return clip
        piani, caso = forma.piani(clip), np.random.default_rng([toppa.a, k])
        if nodi:
            for p, (g, c) in zip(piani, _colore_al_frame(nodi, k)):
                p += r["colore"] / 100 * ((g - 1) * p + c)
        if manca.any():
            piani[0] += _rumore(piani[0].shape, caso) * np.interp(piani[0], centri, manca).astype(np.float32)
        if peso < 1:
            piani = [peso * p + (1 - peso) * o for p, o in zip(piani, forma.piani(originale))]
        return forma.byte_da(piani, caso)

    sfuma = r["sfuma_inizio"] or r["sfuma_fine"]
    vecchi = forma.originali(film, toppa.a, toppa.b) if sfuma else (None for _ in range(n))
    _scrivi(toppa, uscita, forma, rifinisci, zip(range(n), forma.leggi("-i", toppa.file, frame=n), vecchi))
    return {"colore": {k: [[round(float(x), 3) for x in canale] for canale in c] for k, c in nodi},
            "grana_aggiunta": round(float(manca.max()), 2)}


def _scrivi(toppa: Toppa, uscita: Path, forma: Fotogrammi, funzione, voci):
    """Applica la funzione ai frame, più d'uno per volta ma in ordine, e li salva senza perdita."""
    v = next(s for s in ffprobe_json("-show_streams", toppa.file)["streams"] if s["codec_type"] == "video")
    nomi = {"color_range": "-color_range", "color_space": "-colorspace"}
    colore = [x for k, o in nomi.items() if v.get(k, "unknown") != "unknown" for x in (o, v[k])]
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-nostats", "-y", "-f", "rawvideo", "-pix_fmt", forma.pix_fmt,
                          "-video_size", f"{forma.r.w}x{forma.r.h}", "-framerate", v["r_frame_rate"], *colore, "-i", "-",
                          "-c:v", "ffv1", *colore, str(uscita)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    errori: list[bytes] = []
    ascolto = threading.Thread(target=lambda: errori.append(p.stderr.read()), daemon=True)
    ascolto.start()
    try:
        with ThreadPoolExecutor(8) as gruppo:
            lotto = []
            for voce in voci:
                lotto.append(voce)
                if len(lotto) == LOTTO:
                    p.stdin.writelines(gruppo.map(funzione, lotto))
                    lotto = []
            p.stdin.writelines(gruppo.map(funzione, lotto))
        p.stdin.close()
    except BrokenPipeError:
        pass
    except BaseException:
        p.kill()
        raise
    finally:
        p.wait()
        ascolto.join()
    if p.returncode:
        raise ErroreFilm(f"Rifinitura non riuscita:\n{errori[0].decode(errors='replace').strip()[-800:]}")

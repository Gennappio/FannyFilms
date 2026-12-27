"""Analisi del film originale. L'originale viene solo letto, mai modificato."""

import hashlib
import json
import re
from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .ff import ErroreFilm, ffmpeg, ffprobe_json

# La conversione veloce di ffmpeg scurisce di circa 1,5 livelli su 255 a ogni passaggio: serve quella precisa.
PRECISO = "flags=lanczos+accurate_rnd+full_chroma_int+full_chroma_inp"
ALTEZZA_COPIA = 540
HDR = ("smpte2084", "arib-std-b67")
FREQUENZE = [Fraction(x) for x in ("24000/1001", 24, 25, "30000/1001", 30, 48, 50, "60000/1001", 60, "120000/1001", 120)]
MATRICI = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601", "bt2020nc": "bt2020"}


def matrice_colore(dichiarata: str | None, larghezza: int, altezza: int) -> str:
    """Se il file non la dichiara vale la convenzione HD/SD (verificata sulle clip di Wan 3.0 a 480p)."""
    if dichiarata in MATRICI:
        return MATRICI[dichiarata]
    return "bt709" if altezza >= 720 or larghezza >= 1280 else "bt601"


def frequenza(v: dict) -> Fraction:
    """Fotogrammi al secondo di una traccia. Negli MP4 si ricava dalla durata e può uscirne 23,97598: se è a un soffio
    da una frequenza standard, è quella."""
    for chiave in ("avg_frame_rate", "r_frame_rate"):
        if not v.get(chiave, "0/0").startswith("0") and not v[chiave].endswith("/0"):
            letta = Fraction(v[chiave])
            vicina = min(FREQUENZE, key=lambda s: abs(s - letta))
            return vicina if abs(vicina / letta - 1) < 0.0006 else letta
    raise ErroreFilm("Il file non dichiara la frequenza dei fotogrammi.")


def leggi_tracce(info: dict) -> tuple:
    """(tipo, codec, lingua, canali) di ogni traccia."""
    return tuple(("copertina" if s.get("disposition", {}).get("attached_pic") else s["codec_type"], s.get("codec_name", "?"),
                  s.get("tags", {}).get("language", "-"), s.get("channels", 0)) for s in info["streams"])


def traccia_video(info: dict) -> dict:
    for s in info["streams"]:
        if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"):
            return s
    raise ErroreFilm("Il file non contiene una traccia video.")


@dataclass(frozen=True)
class Riquadro:
    """Area dell'immagine senza le bande nere."""

    w: int
    h: int
    x: int
    y: int

    @property
    def filtro(self) -> str:
        return f"crop={self.w}:{self.h}:{self.x}:{self.y}"


@dataclass(frozen=True)
class Film:
    percorso: Path
    indice_video: int
    codec: str
    larghezza: int
    altezza: int
    pix_fmt: str
    fps: Fraction
    sar: Fraction
    inizio_contenitore: float
    colore: dict
    tempi: tuple  # istante (s) di ogni frame decodificato, in ordine di visione
    tracce: tuple  # (tipo, codec, lingua, canali) per ogni traccia
    da_mkv: bool = True

    @classmethod
    def apri(cls, percorso, cartella_cache: Path, tempi: tuple | None = None) -> "Film":
        percorso = Path(percorso).expanduser().resolve()
        if not percorso.is_file():
            raise ErroreFilm(f"File non trovato: {percorso}")
        info = ffprobe_json("-show_streams", "-show_format", percorso)
        v = traccia_video(info)
        if v.get("color_transfer") in HDR:
            raise ErroreFilm("Questo film è in HDR: importalo dall'app, che ne prepara una copia adatta.")
        if v.get("field_order", "progressive") not in ("progressive", "unknown"):
            raise ErroreFilm("Il video è interlacciato: importalo dall'app, che ne prepara una copia adatta.")
        sar = v.get("sample_aspect_ratio", "1:1")
        sar = Fraction(1) if sar.startswith("0") else Fraction(sar.replace(":", "/"))
        return cls(
            percorso=percorso,
            indice_video=v["index"],
            codec=v["codec_name"],
            larghezza=v["width"],
            altezza=v["height"],
            pix_fmt=v["pix_fmt"],
            fps=frequenza(v),
            sar=sar,
            inizio_contenitore=float(info["format"].get("start_time", 0) or 0),
            colore={k: v[k] for k in ("color_range", "color_space", "color_primaries", "color_transfer") if k in v},
            tempi=tempi or _tempi_frame(percorso, cartella_cache),
            tracce=leggi_tracce(info),
            da_mkv="matroska" in info["format"]["format_name"],
        )

    @property
    def matrice(self) -> str:
        return matrice_colore(self.colore.get("color_space"), self.larghezza, self.altezza)

    def controlla_regolare(self, a: int, b: int):
        """I frame da sostituire devono essere equidistanti. Altrove i tempi originali sono conservati,
        quindi non conta (gli estratti, per esempio, hanno spesso un buco in coda)."""
        atteso, tratto = 1 / float(self.fps), self.tempi[a: b + 2]
        if any(abs((y - x) - atteso) > 0.002 for x, y in zip(tratto, tratto[1:])):
            raise ErroreFilm(f"Tra i frame {a} e {b} la frequenza dei fotogrammi è irregolare: scegli un altro punto.")

    @property
    def gamma(self) -> str:
        return "pc" if self.colore.get("color_range") == "pc" else "tv"

    def controlla_intervallo(self, a: int, b: int) -> int:
        """Restituisce il numero di frame dell'intervallo [a, b], estremi compresi."""
        ultimo = len(self.tempi) - 1
        if not 0 <= a <= b <= ultimo:
            raise ErroreFilm(f"Intervallo {a}-{b} non valido: i frame vanno da 0 a {ultimo}.")
        return b - a + 1

    def frame_da_tempo(self, testo: str) -> int:
        """Accetta un numero di frame ("1234") o un tempo ("12.5s", "1:02.5", "0:01:02.5")."""
        if re.fullmatch(r"\d+", testo):
            return int(testo)
        try:
            secondi = 0.0
            for parte in testo.removesuffix("s").split(":"):
                secondi = secondi * 60 + float(parte)
        except ValueError:
            raise ErroreFilm(f"Non capisco '{testo}': usa un numero di frame o un tempo come 1:02.5") from None
        return max(0, bisect_right(self.tempi, secondi + self.tempi[0] + 1e-4) - 1)

    def seek(self, n: int) -> float:
        """Posizione per -ss che fa partire la decodifica esattamente dal frame n."""
        mezzo = 0.5 / float(self.fps)
        return max(0.0, self.tempi[n] - mezzo - self.inizio_contenitore)

    def riquadro(self) -> Riquadro:
        """Trova le bande nere campionando il film; tiene l'area più grande vista."""
        n = len(self.tempi)
        campioni = sorted({int(n * (i + 0.5) / 24) for i in range(24)})
        x0, y0, x1, y1 = self.larghezza, self.altezza, 0, 0
        for i in campioni:
            grigio = np.frombuffer(
                ffmpeg("-ss", f"{self.seek(i):.6f}", "-i", self.percorso, "-map", "0:V:0", "-frames:v", 1,
                       "-vf", "scale=out_range=pc,format=gray", "-f", "rawvideo", "-"),
                np.uint8,
            ).reshape(self.altezza, self.larghezza)
            righe = np.flatnonzero(np.percentile(grigio, 99, axis=1) > 24)
            colonne = np.flatnonzero(np.percentile(grigio, 99, axis=0) > 24)
            if len(righe) and len(colonne):
                x0, x1 = min(x0, int(colonne[0])), max(x1, int(colonne[-1]) + 1)
                y0, y1 = min(y0, int(righe[0])), max(y1, int(righe[-1]) + 1)
        if x1 <= x0 or y1 <= y0:
            return Riquadro(self.larghezza, self.altezza, 0, 0)
        # Bordi pari (richiesti dal chroma 4:2:0); scarti minuscoli non sono bande.
        x0, y0 = (0 if x0 < 8 else x0 + x0 % 2), (0 if y0 < 8 else y0 + y0 % 2)
        x1 = self.larghezza if self.larghezza - x1 < 8 else x1 - x1 % 2
        y1 = self.altezza if self.altezza - y1 < 8 else y1 - y1 % 2
        return Riquadro(x1 - x0, y1 - y0, x0, y0)

    @property
    def dimensioni_copia(self) -> tuple[int, int]:
        """Larghezza e altezza della copia leggera e delle anteprime: devono coincidere."""
        return round(ALTEZZA_COPIA * self.larghezza * self.sar / self.altezza / 2) * 2, ALTEZZA_COPIA

    def _filtro_per_ai(self, r: Riquadro, lato_max: int) -> str:
        """Toglie le bande, rende i pixel quadrati e limita la larghezza."""
        w = r.w * self.sar
        k = min(Fraction(1), Fraction(lato_max) / max(w, r.h))
        w, h = (int(round(float(d * k) / 2)) * 2 for d in (w, r.h))
        return f"{r.filtro},scale={w}:{h}:{PRECISO}:in_color_matrix={self.matrice}:in_range={self.gamma}"

    def estrai_frame(self, n: int, r: Riquadro, uscita: Path, lato_max=1920) -> Path:
        self.controlla_intervallo(n, n)
        ffmpeg("-ss", f"{self.seek(n):.6f}", "-i", self.percorso, "-map", "0:V:0", "-frames:v", 1,
               "-vf", f"{self._filtro_per_ai(r, lato_max)},format=rgb24,setsar=1", uscita)
        return uscita

    def estrai_spezzone(self, a: int, b: int, r: Riquadro, uscita: Path, lato_max=1920) -> Path:
        """MP4 H.264 senza audio, stesso numero di frame dell'intervallo."""
        n = self.controlla_intervallo(a, b)
        # Senza capitoli: in MP4 diventano una traccia lunga quanto il film, e la durata (e il costo) risulta sbagliata.
        ffmpeg("-ss", f"{self.seek(a):.6f}", "-i", self.percorso, "-map", "0:V:0", "-an",
               "-map_chapters", -1, "-map_metadata", -1,
               "-vf", f"{self._filtro_per_ai(r, lato_max)}:out_color_matrix=bt709:out_range=tv,"
                      f"setpts=N/({self.fps})/TB,format=yuv420p,setsar=1",
               "-r", self.fps, "-frames:v", n, "-c:v", "libx264", "-crf", 12, "-preset", "medium",
               "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
               "-movflags", "+faststart", uscita)
        return uscita


def tempi_dai_pacchetti(percorso: Path) -> tuple:
    """Quasi istantaneo, ma un file tagliato male può contenere pacchetti non decodificabili."""
    dati = ffprobe_json("-select_streams", "V:0", "-show_entries", "packet=pts_time", percorso)
    tempi = tuple(sorted(float(p["pts_time"]) for p in dati["packets"] if "pts_time" in p))
    if len(tempi) < 2:
        raise ErroreFilm("Il file non contiene abbastanza frame.")
    return tempi


def impronta(percorso: Path) -> str:
    """Identifica il file: cambia se viene spostato o modificato."""
    st = percorso.stat()
    return hashlib.sha256(f"{percorso}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]


def tempi_in_cache(percorso: Path, cache: Path) -> Path:
    return cache / f"frame-{impronta(percorso)}.json"


def _tempi_frame(percorso: Path, cache: Path) -> tuple:
    """Istante di ogni frame decodificabile. Decodifica tutto, quindi il risultato va in cache."""
    file = tempi_in_cache(percorso, cache)
    if file.exists():
        return tuple(json.loads(file.read_text()))
    dati = ffprobe_json("-threads", "0", "-select_streams", "V:0", "-show_entries",
                        "frame=best_effort_timestamp_time", percorso)
    tempi = [float(f["best_effort_timestamp_time"]) for f in dati["frames"] if "best_effort_timestamp_time" in f]
    if len(tempi) < 2 or tempi != sorted(tempi):
        raise ErroreFilm("Non riesco a leggere una sequenza di frame ordinata da questo file.")
    cache.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(tempi))
    return tuple(tempi)


def provini(film: Film, uscita: Path, a: int, b: int, quanti=48) -> Path:
    """Foglio di miniature numerate, per scegliere i frame a occhio."""
    n = film.controlla_intervallo(a, b)
    quanti = min(quanti, n)
    indici = [a + round(i * (n - 1) / max(1, quanti - 1)) for i in range(quanti)]
    colonne, larg = 6, 320
    alt = round(larg * film.altezza / (film.larghezza * film.sar) / 2) * 2
    foglio = Image.new("RGB", (colonne * larg, -(-quanti // colonne) * (alt + 24)), "#111")
    disegno, font = ImageDraw.Draw(foglio), ImageFont.load_default(16)
    for k, i in enumerate(indici):
        grezzo = ffmpeg("-ss", f"{film.seek(i):.6f}", "-i", film.percorso, "-map", "0:V:0", "-frames:v", 1,
                        "-vf", f"scale={larg}:{alt}:{PRECISO}:in_color_matrix={film.matrice},format=rgb24",
                        "-f", "rawvideo", "-")
        x, y = (k % colonne) * larg, (k // colonne) * (alt + 24)
        foglio.paste(Image.frombytes("RGB", (larg, alt), grezzo), (x, y))
        t = film.tempi[i] - film.tempi[0]
        disegno.text((x + 6, y + alt + 3), f"{i}   {int(t // 60)}:{t % 60:05.2f}", fill="#eee", font=font)
    foglio.save(uscita, quality=88)
    return uscita


def ritaglia(origine, inizio: str, durata: float, uscita: Path) -> Path:
    """Estratto senza ricodifica: parte dal keyframe precedente a 'inizio'."""
    ffmpeg("-ss", inizio, "-i", Path(origine).expanduser(), "-t", durata, "-map", "0", "-c", "copy",
           "-avoid_negative_ts", "make_zero", uscita)
    return uscita

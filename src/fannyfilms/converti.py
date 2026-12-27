"""Rende lavorabile qualunque video.

Quello che il programma non sa montare così com'è diventa un MKV in lavoro/materiale; il file di partenza resta
com'era. Quando basta cambiare contenitore l'immagine non viene ricompressa.
"""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .ff import ErroreFilm, Seguito, ffprobe_json
from .film import FREQUENZE, HDR, PRECISO, frequenza, leggi_tracce, tempi_dai_pacchetti, traccia_video
from .formati import mappa, tracce_per, MKV
from .montaggio import SOVRAPPOSIZIONE

# Misurata su immagini SDR portate in HDR e riportate indietro: la luminosità media torna la stessa.
DA_HDR = ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=mobius:desat=0,"
          "zscale=t=bt709:m=bt709:r=tv,format=yuv420p10le")


@dataclass(frozen=True)
class Cura:
    motivo: str  # completa la frase "Preparo una copia adatta: il video ..."
    filtri: tuple = ()
    fps: Fraction | None = None  # None: basta cambiare contenitore


def esamina(percorso: Path, info: dict, da_montare: bool) -> tuple[Cura | None, tuple | None]:
    """Che cosa va cambiato, se serve, e gli istanti dei frame quando sono già stati letti.

    da_montare=False per gli spezzoni da inserire: quelli vengono comunque portati al formato del film."""
    v, contenitore = traccia_video(info), info["format"]["format_name"]
    motivi, filtri = [], []
    diretto = "matroska" in contenitore or "mov" in contenitore
    interlacciato = v.get("field_order", "progressive") not in ("progressive", "unknown")
    if interlacciato:
        motivi.append("è interlacciato")
        filtri.append("bwdif=mode=send_frame")
    if v.get("color_transfer") in HDR:
        motivi.append("è in HDR")
        if v.get("color_space", "unknown") == "unknown" or v.get("color_primaries", "unknown") == "unknown":
            filtri.append("setparams=colorspace=bt2020nc:color_primaries=bt2020")
        filtri.append(DA_HDR)
    if any(int(d.get("rotation", 0)) % 360 for d in v.get("side_data_list", [])):
        motivi.append("è ruotato")  # ffmpeg lo raddrizza da solo quando ricodifica
    if da_montare and v["pix_fmt"] not in SOVRAPPOSIZIONE:
        motivi.append("ha un formato di colore insolito")
    if da_montare and (v["width"] % 2 or v["height"] % 2):
        motivi.append("ha dimensioni dispari")
        filtri.append("crop=trunc(iw/2)*2:trunc(ih/2)*2")
    if not diretto and v["codec_name"] not in ("h264", "hevc"):
        motivi.append("è in un formato vecchio")
    if not motivi and not diretto:
        return Cura("è in un contenitore che non si può montare"), None
    tempi = None
    if not motivi:
        tempi, passo = tempi_dai_pacchetti(percorso), 1 / float(frequenza(v))
        storti = sum(abs((y - x) - passo) > 0.003 for x, y in zip(tempi, tempi[1:]))
        if storti <= max(3, 0.1 * len(tempi)):
            return None, tempi
        motivi.append("ha una frequenza variabile")
    return Cura(" e ".join(motivi), tuple(filtri), _regolare(v, interlacciato)), None


def _regolare(v: dict, interlacciato: bool) -> Fraction:
    """La frequenza standard più vicina."""
    f = frequenza(v)
    if interlacciato and f > 30:
        f /= 2  # alcuni file dichiarano i semiquadri invece dei quadri
    if f < 23:  # registrazioni dello schermo e simili: la media non dice nulla sul ritmo vero
        return Fraction(30)
    return min(FREQUENZE, key=lambda s: abs(s - f)) if f < 125 else Fraction(60)


def converti(percorso: Path, info: dict, cura: Cura, uscita: Path, seguito: Seguito):
    v = traccia_video(info)
    voci = tracce_per(leggi_tracce(info), info["streams"].index(v), "matroska" in info["format"]["format_name"], MKV)[0]
    k = next(i for i, x in enumerate(voci) if x.tipo == "video")
    durata = float(info["format"].get("duration", 0) or 0)
    if cura.fps is None:
        video, frame = [], durata * float(frequenza(v))
    else:
        dieci = v.get("color_transfer") in HDR or any(x in v["pix_fmt"] for x in ("10", "12", "14", "16", "p210", "p010"))
        rgb = v["pix_fmt"].startswith(("rgb", "bgr", "gbr", "pal", "argb", "abgr", "0rgb", "0bgr"))
        filtri = [*cura.filtri, f"fps={cura.fps}",
                  f"scale=out_range=tv:{PRECISO}" + (":out_color_matrix=bt709" if rgb else ""),
                  "format=yuv420p10le" if dieci else "format=yuv420p"]
        if rgb:
            filtri.append("setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709")
        codec = ["libx265", "-crf", 14, "-preset", "fast", "-x265-params", "log-level=error:open-gop=0"] if dieci else [
            "libx264", "-crf", 14, "-preset", "fast"]
        video = [f"-filter:{k}", ",".join(filtri), f"-c:{k}", *codec, f"-g:{k}", round(2 * cura.fps)]
        frame = durata * float(cura.fps)
    seguito.ffmpeg("-fflags", "+genpts", "-i", percorso, *mappa(voci, f"0:{voci[k].i}"), *video, uscita,
                   frame=max(1, round(frame)))


def leggi_info(percorso: Path) -> dict:
    try:
        info = ffprobe_json("-show_streams", "-show_format", percorso)
        traccia_video(info)
    except ErroreFilm:
        raise ErroreFilm("Non riesco a leggere un video da questo file.") from None
    return info

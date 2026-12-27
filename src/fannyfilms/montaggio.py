"""Adatta la clip generata al film, la reinserisce e controlla che il resto sia intatto."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from .ff import ErroreFilm, Seguito, ffmpeg, ffprobe_json
from .film import PRECISO, Film, Riquadro, matrice_colore

SOVRAPPOSIZIONE = {"yuv420p": "yuv420", "yuv420p10le": "yuv420p10", "yuv422p": "yuv422", "yuv422p10le": "yuv422p10"}


@dataclass(frozen=True)
class Toppa:
    a: int
    b: int
    file: Path
    riquadro: Riquadro


def misura(clip: Path) -> dict:
    v = ffprobe_json("-count_frames", "-show_streams", clip)["streams"]
    audio = any(s["codec_type"] == "audio" for s in v)
    v = next(s for s in v if s["codec_type"] == "video")
    return {"larghezza": v["width"], "altezza": v["height"], "fps": Fraction(v["avg_frame_rate"]),
            "frame": int(v["nb_read_frames"]), "codec": v["codec_name"], "pix_fmt": v["pix_fmt"],
            "matrice": v.get("color_space", "non dichiarata"),
            "gamma": "pc" if v.get("color_range") == "pc" else "tv", "audio": audio}


def adatta(clip: Path, film: Film, a: int, b: int, r: Riquadro, uscita: Path, agli_estremi: bool,
           fluido=False) -> tuple[Toppa, dict]:
    """Produce una toppa senza perdita con esattamente i frame dell'intervallo.

    agli_estremi=True: primo e ultimo frame della clip cadono sul primo e sull'ultimo dell'intervallo
    (la velocità può cambiare). False: velocità reale, la coda in eccesso si taglia.
    fluido=True: se il ritmo della clip è diverso da quello del film, costruisce i frame intermedi seguendo il
    movimento, invece di scegliere ogni volta il frame più vicino.
    """
    n, m = film.controlla_intervallo(a, b), misura(clip)
    fps, g = float(film.fps), m["frame"]
    if g < 2:
        raise ErroreFilm("La clip generata ha meno di due frame.")
    quasi_uguali = abs(float(m["fps"]) / fps - 1) < 0.005  # 24 contro 23,976: un frame per un frame
    passo = 1 / fps if quasi_uguali else 1 / float(m["fps"])
    if agli_estremi and n > 1 and g != n:
        passo = (n - 1) / (g - 1) / fps
    m["velocita"] = round((1 / float(film.fps if quasi_uguali else m["fps"])) / passo, 3)
    m["frame_mancanti"] = max(0, n - 1 - round((g - 1) * passo * fps))

    m["ritmo_diverso"] = abs(passo * fps - 1) > 0.001
    if fluido and m["ritmo_diverso"]:
        cadenza = f"minterpolate=fps={film.fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1:scd=none"
    else:
        cadenza = f"fps={film.fps}:round=near"

    # Taglia la clip alle proporzioni del riquadro, poi la porta alla dimensione esatta.
    obiettivo = float(r.w * film.sar / r.h)
    w, h = m["larghezza"], m["altezza"]
    cw, ch = (int(h * obiettivo) & ~1, h) if w / h > obiettivo else (w, int(w / obiettivo) & ~1)
    cw, ch = min(cw, w), min(ch, h)
    m["immagine_tagliata_%"] = round(100 * (1 - cw * ch / (w * h)), 1)
    matrice = matrice_colore(m["matrice"], w, h)
    ffmpeg("-i", clip, "-map", "0:v:0", "-an", "-vf",
           # tpad prima della cadenza: altrimenti si perde l'ultimo frame della clip.
           f"crop={cw}:{ch},tpad=stop_mode=clone:stop=-1,settb=1/1000000,setpts=N*{passo * 1e6:.6f},{cadenza},"
           f"scale={r.w}:{r.h}:{PRECISO}:in_color_matrix={matrice}:in_range={m['gamma']}:"
           f"out_color_matrix={film.matrice}:out_range={film.gamma},format={film.pix_fmt},setsar=1",
           "-frames:v", n, "-c:v", "ffv1", uscita)
    if (reali := misura(uscita)["frame"]) != n:
        raise ErroreFilm(f"La toppa ha {reali} frame invece di {n}.")
    return Toppa(a, b, uscita, r), m


def anteprima(film: Film, toppa: Toppa, uscita: Path) -> Path:
    """La toppa come si vedrà nel film, alla misura della copia leggera: il frame k è il frame a + k del film."""
    w, h = film.dimensioni_copia
    r, parziale = toppa.riquadro, uscita.with_suffix(".parziale.mp4")
    ffmpeg("-i", toppa.file, "-an", "-vf",
           f"pad={film.larghezza}:{film.altezza}:{r.x}:{r.y}:black,scale={w}:{h}:flags=bilinear,setsar=1,"
           f"settb=1/{film.fps.numerator},setpts=N*{film.fps.denominator}{_etichette_colore(film)}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", 18, "-g", 12, "-bf", 0, "-pix_fmt", "yuv420p",
           "-fps_mode", "passthrough", "-video_track_timescale", film.fps.numerator, "-movflags", "+faststart", parziale)
    parziale.replace(uscita)
    return uscita


def _etichette_colore(film: Film) -> str:
    nomi = {"color_space": "colorspace", "color_primaries": "color_primaries", "color_transfer": "color_trc"}
    coppie = [f"{nomi[k]}={v}" for k, v in film.colore.items() if k in nomi and v != "unknown"]
    return ",setparams=" + ":".join(coppie) if coppie else ""


def controlla_toppe(film: Film, toppe: list[Toppa]):
    for t in toppe:
        film.controlla_regolare(t.a, t.b)
    if film.pix_fmt not in SOVRAPPOSIZIONE:
        raise ErroreFilm(f"Formato pixel {film.pix_fmt} non gestito.")
    ordinate = sorted(toppe, key=lambda t: t.a)
    if any(x.b >= y.a for x, y in zip(ordinate, ordinate[1:])):
        raise ErroreFilm("Due sostituzioni si sovrappongono.")


def filtri_toppe(film: Film, toppe: list[Toppa], salto=0.0) -> tuple[list, list[str], str]:
    """Ingressi e filtri che sovrappongono le toppe al film, aperto a partire dal secondo 'salto'."""
    ingressi, filtri, base = [], [], "[0:V:0]"
    for i, t in enumerate(sorted(toppe, key=lambda t: t.a), 1):
        ingressi += ["-i", t.file]
        # Anticipo di mezzo frame: assorbe gli arrotondamenti al millesimo dell'MKV. Il frame di coda
        # serve perché overlay smette all'istante dell'ultimo frame, che altrimenti resterebbe originale.
        partenza = film.tempi[t.a] - film.inizio_contenitore - salto - 0.5 / float(film.fps)
        filtri.append(f"[{i}:v]tpad=stop_mode=clone:stop=1,settb=1/1000000,setpts=PTS{partenza:+.6f}/TB[t{i}]")
        filtri.append(f"{base}[t{i}]overlay={t.riquadro.x}:{t.riquadro.y}:format={SOVRAPPOSIZIONE[film.pix_fmt]}:"
                      f"eof_action=pass:repeatlast=0[v{i}]")
        base = f"[v{i}]"
    return ingressi, filtri, base


def codifica_video(film: Film, traccia: int, gop_chiusi=False) -> list:
    if film.codec == "hevc":
        extra = ":open-gop=0" if gop_chiusi else ""
        codec = [f"-c:{traccia}", "libx265", "-crf", 15, "-preset", "medium", "-x265-params", "log-level=error" + extra]
    else:
        codec = [f"-c:{traccia}", "libx264", "-crf", 14, "-preset", "medium"]
    nomi = {"color_range": "-color_range", "color_space": "-colorspace",
            "color_primaries": "-color_primaries", "color_transfer": "-color_trc"}
    return [*codec, "-pix_fmt", film.pix_fmt, *(x for k, v in film.colore.items() if v != "unknown" for x in (nomi[k], v))]


def _tracce(film: Film, video: str) -> list:
    """Tutte le tracce nell'ordine originale, con quella video sostituita."""
    mappe = [x for i in range(len(film.tracce)) for x in ("-map", video if i == film.indice_video else f"0:{i}")]
    # Un'impostazione per traccia: basta indicarne una perché ffmpeg smetta di copiare le altre.
    dati = [x for i in range(len(film.tracce)) for x in (f"-map_metadata:s:{i}", f"0:s:{i}")]
    return [*mappe, "-map_metadata", 0, *dati, "-map_chapters", 0, "-c", "copy"]


def inserisci(film: Film, toppe: list[Toppa], uscita: Path, seguito: Seguito | None = None, fino_a=1.0) -> Path:
    """Ricodifica tutto il video con le toppe sovrapposte; le altre tracce sono copiate."""
    controlla_toppe(film, toppe)
    ingressi, filtri, video = filtri_toppe(film, toppe)
    k = film.indice_video
    (seguito or Seguito()).ffmpeg(
        "-i", film.percorso, *ingressi, "-filter_complex", ";".join(filtri), *_tracce(film, video),
        *codifica_video(film, k), f"-fps_mode:{k}", "passthrough", f"-enc_time_base:{k}", "demux", uscita,
        frame=len(film.tempi), a=fino_a)
    return uscita


def accorpa(film: Film, video: Path, uscita: Path, seguito: Seguito, da: float, a: float):
    """Il film originale con un'altra traccia video già compressa, senza ricodificare nulla."""
    # -copyts: altrimenti ogni ingresso verrebbe riportato a zero per conto suo, sfasando video e audio.
    seguito.ffmpeg("-copyts", "-i", film.percorso, "-i", video, *_tracce(film, "1:v:0"),
                   f"-disposition:{film.indice_video}", "default", uscita, frame=len(film.tempi), da=da, a=a)


def verifica(film: Film, nuovo: Film, toppe: list[Toppa], cartella: Path, seguito: Seguito | None = None,
             da=0.0) -> dict:
    """Confronta l'MKV nuovo con l'originale."""
    esito = {}
    esito |= controlla_contenitore(film, nuovo)
    ssim = _ssim(film.percorso, nuovo.percorso, cartella / "ssim.txt", seguito or Seguito(), da, len(film.tempi))
    if len(ssim) != len(film.tempi):
        raise ErroreFilm("Il nuovo file non si decodifica per intero.")
    toccati = np.zeros(len(ssim), bool)
    for t in toppe:
        toccati[t.a: t.b + 1] = True
    esito["somiglianza_minima_fuori"] = round(float(ssim[~toccati].min()), 4) if (~toccati).any() else None
    esito["somiglianza_media_dentro"] = round(float(ssim[toccati].mean()), 4)
    esito["ok"] = contenitore_ok(esito) and (esito["somiglianza_minima_fuori"] or 1) > 0.95
    return esito


def controlla_contenitore(film: Film, nuovo: Film) -> dict:
    """Tutto quello che si può confrontare senza decodificare il video."""
    esito = {"frame_uguali": len(film.tempi) == len(nuovo.tempi)}
    zero_a, zero_b = film.inizio_contenitore, nuovo.inizio_contenitore
    scarto = max((abs((x - zero_a) - (y - zero_b)) for x, y in zip(film.tempi, nuovo.tempi)), default=0)
    esito["scarto_tempi_ms"] = round(scarto * 1000, 2)
    esito["tracce_uguali"] = [t[0::2] for t in film.tracce] == [t[0::2] for t in nuovo.tracce]
    with ThreadPoolExecutor(2) as due:
        prima, dopo = due.map(_impronta, (film, nuovo))
    esito["audio_sottotitoli_identici"] = prima == dopo
    # Tempi relativi all'inizio del contenitore: ffmpeg può spostare tutte le tracce insieme di pochi ms.
    # Un capitolo che comincia prima del primo frame viene riportato all'inizio.
    c1, c2 = ([(max(0.0, float(c["start_time"]) - f.inizio_contenitore), c.get("tags", {}).get("title")) for c in
               ffprobe_json("-show_chapters", f.percorso)["chapters"]] for f in (film, nuovo))
    esito["capitoli_uguali"] = len(c1) == len(c2) and all(
        abs(x[0] - y[0]) <= 0.002 and x[1] == y[1] for x, y in zip(c1, c2))
    return esito


def contenitore_ok(esito: dict) -> bool:
    return esito["scarto_tempi_ms"] <= 2 and all(
        esito[k] for k in ("frame_uguali", "tracce_uguali", "audio_sottotitoli_identici", "capitoli_uguali"))


def _impronta(f: Film) -> list[str]:
    """Pacchetti (istante e contenuto) di audio e sottotitoli."""
    if not any(t[0] in ("audio", "subtitle") for t in f.tracce):
        return []
    testo = ffmpeg("-i", f.percorso, "-map", "0:a?", "-map", "0:s?", "-c", "copy", "-f", "framehash", "-hash", "md5", "-")
    return [r for r in testo.decode().splitlines() if r and not r.startswith("#")]


def _ssim(x: Path, y: Path, file: Path, seguito: Seguito, da: float, frame: int) -> np.ndarray:
    seguito.ffmpeg("-i", x, "-i", y, "-lavfi", f"[0:V:0][1:V:0]ssim=stats_file={file.name}", "-f", "null", "-",
           cartella=file.parent, frame=frame, da=da)
    return np.array([float(r.split("All:")[1].split()[0]) for r in file.read_text().splitlines()])


def frame_della_clip(clip: Path, m: dict, n: int, uscita: Path) -> Path:
    matrice = matrice_colore(m["matrice"], m["larghezza"], m["altezza"])
    ffmpeg("-i", clip, "-vf", f"select=eq(n\\,{n}),scale={PRECISO}:in_color_matrix={matrice}:in_range={m['gamma']},"
           "format=rgb24", "-frames:v", 1, uscita)
    return uscita


def confronta_immagini(x: Path, y: Path) -> dict:
    """Quanto la clip rispetta il frame richiesto: somiglianza e deriva media dei colori (0-255)."""
    p, q = Image.open(x).convert("RGB"), Image.open(y).convert("RGB")
    p, q = (np.asarray(i.resize((640, 360))).astype(float) for i in (p, q))
    return {"deriva_rgb": [round(float(d), 1) for d in (q - p).mean(axis=(0, 1))],
            "differenza_media": round(float(np.abs(q - p).mean()), 1)}


def confronto(film: Film, nuovo: Path, a: int, b: int, uscita: Path) -> Path:
    """MP4 prima | dopo, con due secondi di contesto, apribile con QuickTime."""
    margine = round(2 * float(film.fps))
    i, f = max(0, a - margine), min(len(film.tempi) - 1, b + margine)
    da, durata = film.seek(i), film.tempi[f] - film.tempi[i] + 1 / float(film.fps)
    ha_audio = any(t[0] == "audio" for t in film.tracce)
    lato = "scale=960:-2,setsar=1,format=yuv420p"
    ffmpeg("-ss", da, "-t", durata, "-i", film.percorso, "-ss", da, "-t", durata, "-i", nuovo,
           "-map_chapters", -1, "-filter_complex", f"[0:V:0]{lato}[p];[1:V:0]{lato}[d];[p][d]hstack[v]", "-map", "[v]",
           *(["-map", "0:a:0", "-c:a", "aac", "-ac", 2] if ha_audio else []),
           "-c:v", "libx264", "-crf", 18, "-movflags", "+faststart", uscita)
    return uscita

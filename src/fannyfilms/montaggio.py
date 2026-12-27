"""Adatta la clip generata al film, la reinserisce e controlla che il resto sia intatto."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from .ff import ErroreFilm, Seguito, ffmpeg, ffprobe_json
from .film import PRECISO, Film, Riquadro, frequenza, matrice_colore
from .formati import MKV, Formato, Voce, codifica, mappa, passo_esatto, tracce

SOVRAPPOSIZIONE = {"yuv420p": "yuv420", "yuv420p10le": "yuv420p10", "yuv422p": "yuv422", "yuv422p10le": "yuv422p10"}


@dataclass(frozen=True)
class Toppa:
    a: int
    b: int
    file: Path
    riquadro: Riquadro


@dataclass(frozen=True)
class Pezzo:
    """La parte da usare di un video dell'utente: i frame da 'inizio' a 'fine', compresi."""

    video: Film
    inizio: int
    fine: int
    intero: bool = False  # l'immagine entra tutta, con bande nere se serve, invece di riempire il riquadro


def misura(clip: Path, frame: int | None = None) -> dict:
    """Se il numero di frame è già noto si evita di decodificare tutto per contarli."""
    v = ffprobe_json(*(["-count_frames"] if frame is None else []), "-show_streams", clip)["streams"]
    audio = any(s["codec_type"] == "audio" for s in v)
    v = next(s for s in v if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"))
    return {"larghezza": v["width"], "altezza": v["height"], "fps": frequenza(v),
            "frame": frame or int(v["nb_read_frames"]), "codec": v["codec_name"], "pix_fmt": v["pix_fmt"],
            "matrice": v.get("color_space", "non dichiarata"),
            "gamma": "pc" if v.get("color_range") == "pc" else "tv", "audio": audio}


def adatta(clip: Path, film: Film, a: int, b: int, r: Riquadro, uscita: Path, agli_estremi: bool,
           fluido=False, pezzo: Pezzo | None = None) -> tuple[Toppa, dict]:
    """Produce una toppa senza perdita con esattamente i frame dell'intervallo.

    agli_estremi=True: primo e ultimo frame della clip cadono sul primo e sull'ultimo dell'intervallo
    (la velocità può cambiare). False: velocità reale, la coda in eccesso si taglia.
    fluido=True: se il ritmo della clip è diverso da quello del film, costruisce i frame intermedi seguendo il
    movimento, invece di scegliere ogni volta il frame più vicino.
    """
    n, m = film.controlla_intervallo(a, b), misura(clip, pezzo and pezzo.fine - pezzo.inizio + 1)
    fps, g = float(film.fps), m["frame"]
    if g < 2 <= n:
        raise ErroreFilm("La clip ha meno di due frame.")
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

    # Taglia la clip alle proporzioni del riquadro, poi la porta alla dimensione esatta. Le proporzioni sono in pixel
    # della clip, che possono non essere quadrati.
    obiettivo = float(r.w * film.sar / r.h / (pezzo.video.sar if pezzo else 1))
    w, h = m["larghezza"], m["altezza"]
    cw, ch, lw, lh, bande = w, h, r.w, r.h, ""
    if pezzo and pezzo.intero:
        lw, lh = (r.w, _pari(r.h * obiettivo / (w / h))) if w / h > obiettivo else (_pari(r.w * w / h / obiettivo), r.h)
        lw, lh = min(lw, r.w), min(lh, r.h)
        bande = f",pad={r.w}:{r.h}:{(r.w - lw) // 4 * 2}:{(r.h - lh) // 4 * 2}:black"
    else:
        cw, ch = (int(h * obiettivo) & ~1, h) if w / h > obiettivo else (w, int(w / obiettivo) & ~1)
        cw, ch = min(cw, w), min(ch, h)
    m["immagine_tagliata_%"] = round(100 * (1 - cw * ch / (w * h)), 1)
    matrice, ingresso, parte = matrice_colore(m["matrice"], w, h), ["-i", clip], ""
    if pezzo:
        ingresso, parte = ["-ss", f"{pezzo.video.seek(pezzo.inizio):.6f}", "-i", clip], f"trim=end_frame={g},"
    ffmpeg(*ingresso, "-map", "0:V:0", "-an", "-vf",
           # tpad prima della cadenza: altrimenti si perde l'ultimo frame della clip.
           f"{parte}crop={cw}:{ch},tpad=stop_mode=clone:stop=-1,settb=1/1000000,setpts=N*{passo * 1e6:.6f},{cadenza},"
           f"scale={lw}:{lh}:{PRECISO}:in_color_matrix={matrice}:in_range={m['gamma']}:"
           f"out_color_matrix={film.matrice}:out_range={film.gamma},format={film.pix_fmt}{bande},setsar=1",
           "-frames:v", n, "-c:v", "ffv1", uscita)
    if (reali := misura(uscita)["frame"]) != n:
        raise ErroreFilm(f"La toppa ha {reali} frame invece di {n}.")
    return Toppa(a, b, uscita, r), m


def _pari(x: float) -> int:
    return max(2, round(x / 2) * 2)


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
    return [*codec, "-pix_fmt", film.pix_fmt]


def etichette_uscita(film: Film) -> list:
    nomi = {"color_range": "-color_range", "color_space": "-colorspace",
            "color_primaries": "-color_primaries", "color_transfer": "-color_trc"}
    return [x for k, v in film.colore.items() if v != "unknown" for x in (nomi[k], v)]


def _posto_video(voci: list[Voce]) -> int:
    return next(k for k, v in enumerate(voci) if v.tipo == "video")


def inserisci(film: Film, toppe: list[Toppa], uscita: Path, seguito: Seguito | None = None, fino_a=1.0,
              formato: Formato = MKV) -> Path:
    """Ricodifica tutto il video con le toppe sovrapposte; le altre tracce sono copiate, se il formato le accetta."""
    controlla_toppe(film, toppe)
    voci = tracce(film, formato)[0]
    ingressi, filtri, video = filtri_toppe(film, toppe)
    k, tempi = _posto_video(voci), ["-enc_time_base:v", "demux"]
    if formato is not MKV and passo_esatto(film):
        # Istanti esatti invece che al millesimo: i programmi di montaggio vogliono una frequenza costante.
        num, den = film.fps.as_integer_ratio()
        inizio = round((film.tempi[0] - film.inizio_contenitore) * num)
        # Ogni frame va al suo posto sulla griglia: contarli in fila chiuderebbe gli eventuali buchi.
        filtri.append(f"{video}settb=1/{num},setpts=round((PTS-STARTPTS)/{den})*{den}+{inizio}[esatti]")
        video, tempi = "[esatti]", ["-enc_time_base:v", "filter", "-video_track_timescale", num]
    (seguito or Seguito()).ffmpeg(
        "-i", film.percorso, *ingressi, *(["-filter_complex", ";".join(filtri)] if filtri else []),
        *mappa(voci, video if filtri else "0:V:0"), *(codifica(formato, k) or codifica_video(film, k)),
        *etichette_uscita(film), f"-fps_mode:{k}", "passthrough", *tempi, *_chiusura(formato), uscita,
        frame=len(film.tempi), a=fino_a)
    return uscita


def _chiusura(formato: Formato) -> list:
    # Con un'altra sigla (quella che ffmpeg sceglie per i MOV) macOS non riconosce i sottotitoli.
    return [] if formato is MKV else ["-tag:s", "tx3g", "-movflags", "+faststart"]


def accorpa(film: Film, video: Path, uscita: Path, seguito: Seguito, da: float, a: float):
    """Il film originale con un'altra traccia video già compressa, senza ricodificare nulla."""
    voci = tracce(film)[0]
    # -copyts: altrimenti ogni ingresso verrebbe riportato a zero per conto suo, sfasando video e audio.
    seguito.ffmpeg("-copyts", "-i", film.percorso, "-i", video, *mappa(voci, "1:v:0"),
                   f"-disposition:{_posto_video(voci)}", "default", uscita, frame=len(film.tempi), da=da, a=a)


def cambia_contenitore(film: Film, uscita: Path, formato: Formato, seguito: Seguito | None = None, da=0.0,
                       a=1.0) -> list[Voce]:
    """Lo stesso video compresso in un altro tipo di file."""
    voci, extra = tracce(film, formato)[0], []
    k = _posto_video(voci)
    if formato is not MKV:
        # Il nome con cui i programmi Apple riconoscono l'HEVC.
        extra = [f"-tag:{k}", "hvc1"] if film.codec == "hevc" else []
        if passo_esatto(film):
            num, den = film.fps.as_integer_ratio()
            esatto = "round(({0}-STARTPTS)*TB*%d/%d)*%d+round(STARTPTS*TB*%d)" % (num, den, den, num)
            extra += [f"-bsf:{k}", f"setts=time_base=1/{num}:pts={esatto.format('PTS')}:dts={esatto.format('DTS')}",
                      "-video_track_timescale", num]
    (seguito or Seguito()).ffmpeg("-i", film.percorso, *mappa(voci, "0:V:0"), *extra, *_chiusura(formato), uscita,
                                  frame=len(film.tempi), da=da, a=a)
    return voci


def verifica_contenitore(film: Film, nuovo: Film, voci: list[Voce]) -> dict:
    """Dopo un cambio di contenitore i dati compressi del video devono essere gli stessi, byte per byte."""
    esito = controlla_contenitore(film, nuovo, voci)
    prima, dopo = (_pacchetti(f, [f.indice_video])[0] for f in (film, nuovo))
    esito["video_identico"] = [x[1] for x in prima] == [x[1] for x in dopo]
    esito["ok"] = contenitore_ok(esito) and esito["video_identico"]
    return esito


def verifica(film: Film, nuovo: Film, toppe: list[Toppa], cartella: Path, seguito: Seguito | None = None,
             da=0.0, a=1.0, formato: Formato = MKV) -> dict:
    """Confronta il file nuovo con l'originale."""
    esito = controlla_contenitore(film, nuovo, tracce(film, formato)[0])
    ssim = _ssim(film.percorso, nuovo.percorso, cartella / "ssim.txt", seguito or Seguito(), da, a, len(film.tempi))
    if len(ssim) != len(film.tempi):
        raise ErroreFilm("Il nuovo file non si decodifica per intero.")
    toccati = np.zeros(len(ssim), bool)
    for t in toppe:
        toccati[t.a: t.b + 1] = True
    esito["somiglianza_minima_fuori"] = round(float(ssim[~toccati].min()), 4) if (~toccati).any() else None
    esito["somiglianza_media_dentro"] = round(float(ssim[toccati].mean()), 4) if toppe else None
    # Una compressione più leggera cambia un po' ogni frame; un frame fuori posto scende comunque molto più in basso.
    esito["ok"] = contenitore_ok(esito) and (esito["somiglianza_minima_fuori"] or 1) > (0.9 if formato.ricodifica else 0.95)
    return esito


def controlla_contenitore(film: Film, nuovo: Film, voci: list[Voce] | None = None) -> dict:
    """Tutto quello che si può confrontare senza decodificare il video. 'voci' sono le tracce che ci si aspetta."""
    voci = tracce(film)[0] if voci is None else voci
    esito = {"frame_uguali": len(film.tempi) == len(nuovo.tempi)}
    # Istanti contati dal primo frame: spostare tutte le tracce insieme non cambia nulla per chi guarda.
    zero_a, zero_b = film.tempi[0], nuovo.tempi[0]
    scarto = max((abs((x - zero_a) - (y - zero_b)) for x, y in zip(film.tempi, nuovo.tempi)), default=0)
    esito["scarto_tempi_ms"] = round(scarto * 1000, 2)
    # In MP4 e MOV i capitoli e il timecode stanno in tracce loro, di tipo "data".
    nuove = [i for i, t in enumerate(nuovo.tracce) if t[0] != "data"]
    esito["tracce_uguali"] = len(nuove) == len(voci) and all(
        nuovo.tracce[i][0] == v.tipo and _stessa_lingua(film.tracce[v.i][2], nuovo.tracce[i][2])
        for i, v in zip(nuove, voci))
    if esito["tracce_uguali"]:
        coppie = [(v, i) for v, i in zip(voci, nuove) if v.tipo in ("audio", "subtitle")]
        with ThreadPoolExecutor(2) as due:
            prima, dopo = due.map(_pacchetti, (film, nuovo), ([v.i for v, _ in coppie], [i for _, i in coppie]))
        esito["audio_sottotitoli_identici"] = all(
            _stessi(x, y, zero_a, zero_b) if v.copiata else v.tipo != "audio" or _stessa_durata(x, y, zero_a, zero_b)
            for (v, _), x, y in zip(coppie, prima, dopo))
    else:
        esito["audio_sottotitoli_identici"] = False
    # Un capitolo che comincia prima del file vale come se partisse con lui; in MP4 il primo parte sempre da lì.
    c1, c2 = ([(max(float(c["start_time"]), f.inizio_contenitore) - zero, c.get("tags", {}).get("title")) for c in
               ffprobe_json("-show_chapters", f.percorso)["chapters"]] for f, zero in ((film, zero_a), (nuovo, zero_b)))
    tolleranza = 0.002 if nuovo.da_mkv and film.da_mkv else 0.1
    esito["capitoli_uguali"] = len(c1) == len(c2) and all(
        (abs(x[0] - y[0]) <= tolleranza or not nuovo.da_mkv and k == 0) and x[1] == y[1]
        for k, (x, y) in enumerate(zip(c1, c2)))
    return esito


def _stessa_lingua(prima: str, dopo: str) -> bool:
    return prima == dopo or dopo in ("-", "und")  # MP4 accetta solo le sigle di tre lettere


def _stessi(x: list, y: list, zero_x: float, zero_y: float) -> bool:
    return len(x) == len(y) and all(
        p[1] == q[1] and abs((p[0] - zero_x) - (q[0] - zero_y)) < 0.0025 for p, q in zip(x, y))


def _stessa_durata(x: list, y: list, zero_x: float, zero_y: float) -> bool:
    """Per l'audio convertito: comincia e finisce dove cominciava e finiva quello del film."""
    return bool(x) == bool(y) and (not x or all(
        abs((p[0] - zero_x) - (q[0] - zero_y)) < 0.25 for p, q in ((x[0], y[0]), (x[-1], y[-1]))))


def contenitore_ok(esito: dict) -> bool:
    return esito["scarto_tempi_ms"] <= 2 and all(
        esito[k] for k in ("frame_uguali", "tracce_uguali", "audio_sottotitoli_identici", "capitoli_uguali"))


def _pacchetti(f: Film, indici: list[int]) -> list[list[tuple[float, str]]]:
    """Istante e impronta di ogni pacchetto compresso, traccia per traccia."""
    if not indici:
        return []
    testo = ffmpeg("-copyts", "-i", f.percorso, *(x for i in indici for x in ("-map", f"0:{i}")), "-c", "copy",
                   "-f", "framehash", "-hash", "md5", "-").decode()
    basi, esito = {}, [[] for _ in indici]
    for riga in testo.splitlines():
        if riga.startswith("#tb "):
            k, base = riga[4:].split(": ")
            basi[int(k)] = Fraction(base)
        elif riga and not riga.startswith("#"):
            k, _, pts, _, _, md5 = (x.strip() for x in riga.split(",")[:6])
            esito[int(k)].append((float(int(pts) * basi[int(k)]), md5))
    return esito


def _ssim(x: Path, y: Path, file: Path, seguito: Seguito, da: float, a: float, frame: int) -> np.ndarray:
    seguito.ffmpeg("-i", x, "-i", y, "-lavfi", "[0:V:0]settb=1/1000,setpts=N[x];[1:V:0]settb=1/1000,setpts=N[y];"
                   f"[x][y]ssim=stats_file={file.name}", "-f", "null", "-",
           cartella=file.parent, frame=frame, da=da, a=a)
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

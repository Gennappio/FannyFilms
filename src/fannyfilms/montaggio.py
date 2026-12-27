"""Adatta la clip generata al film, la reinserisce e controlla che il resto sia intatto."""

import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image

from .ff import ErroreFilm, Seguito, ffmpeg, ffprobe_json
from .film import PRECISO, Film, Riquadro, frequenza, matrice_colore
from .formati import MKV, Formato, Voce, codifica, mappa, passo_esatto, tracce

DISTACCO_MASSIMO, DISTACCO_CON_INDICE = 1.5, 15.0  # secondi; vedi distacco_audio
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


def filtri_toppe(film: Film, toppe: list[Toppa], salto=0.0) -> tuple[list[str], str]:
    """I filtri che sovrappongono le toppe al film, aperto a partire dal secondo 'salto'.

    Le toppe le apre il filtro 'movie', non '-i': tra gli ingressi ffmpeg dà la precedenza a quello della traccia
    rimasta più indietro. Con sottotitoli radi è sempre il film: la toppa non verrebbe mai letta, e i frame del film
    si accumulerebbero in attesa fino a esaurire la memoria."""
    filtri, base = [], "[0:V:0]"
    for i, t in enumerate(sorted(toppe, key=lambda t: t.a), 1):
        # Anticipo di mezzo frame: assorbe gli arrotondamenti al millesimo dell'MKV. Il frame di coda
        # serve perché overlay smette all'istante dell'ultimo frame, che altrimenti resterebbe originale.
        # Gli istanti si contano dai frame: quelli del file aperto da 'movie' metterebbero la coda troppo presto.
        partenza, passo = film.tempi[t.a] - film.inizio_contenitore - salto - 0.5 / float(film.fps), 1 / film.fps
        filtri.append(f"movie={_nel_filtro(t.file)}:dec_threads=4,tpad=stop_mode=clone:stop=1,settb=1/1000000,"
                      f"setpts=(N*{passo.numerator}/{passo.denominator}{partenza:+.6f})/TB[t{i}]")
        filtri.append(f"{base}[t{i}]overlay={t.riquadro.x}:{t.riquadro.y}:format={SOVRAPPOSIZIONE[film.pix_fmt]}:"
                      f"eof_action=pass:repeatlast=0[v{i}]")
        base = f"[v{i}]"
    return filtri, base


def _nel_filtro(file: Path) -> str:
    """Un percorso come valore di un'opzione di un filtro: va protetto due volte, per l'opzione e per l'elenco."""
    valore = re.sub(r"([\\':])", r"\\\1", str(file))
    return re.sub(r"([\\'\[\],;])", r"\\\1", valore)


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
    filtri, video = filtri_toppe(film, toppe)
    k, tempi = _posto_video(voci), ["-enc_time_base:v", "demux"]
    if formato is not MKV and passo_esatto(film):
        # Istanti esatti invece che al millesimo: i programmi di montaggio vogliono una frequenza costante.
        num, den = film.fps.as_integer_ratio()
        inizio = round((film.tempi[0] - film.inizio_contenitore) * num)
        # Ogni frame va al suo posto sulla griglia: contarli in fila chiuderebbe gli eventuali buchi.
        filtri.append(f"{video}settb=1/{num},setpts=round((PTS-STARTPTS)/{den})*{den}+{inizio}[esatti]")
        video, tempi = "[esatti]", ["-enc_time_base:v", "filter", "-video_track_timescale", num]
    (seguito or Seguito()).ffmpeg(
        "-i", film.percorso, *(["-filter_complex", ";".join(filtri)] if filtri else []),
        *mappa(voci, video if filtri else "0:V:0"), *(codifica(formato, k) or codifica_video(film, k)),
        *etichette_uscita(film), f"-fps_mode:{k}", "passthrough", *tempi, *_chiusura(formato), uscita,
        frame=len(film.tempi), a=fino_a)
    return uscita


def _chiusura(formato: Formato) -> list:
    # Con un'altra sigla (quella che ffmpeg sceglie per i MOV) macOS non riconosce i sottotitoli.
    return [] if formato is MKV else ["-tag:s", "tx3g", "-movflags", "+faststart"]


def accorpa(film: Film, base: Path, comprese: list[int], uscita: Path, seguito: Seguito, da: float, a: float):
    """Completa 'base' (il video nuovo, poi le tracce 'comprese' del film) con titoli, capitoli, allegati e quello che
    va convertito. Video e audio devono stare già insieme in 'base': presi da due file diversi, ffmpeg può scriverli
    a grande distanza l'uno dall'altro, e i lettori restano senza audio."""
    voci = tracce(film)[0]
    # -copyts: altrimenti ogni ingresso verrebbe riportato a zero per conto suo, sfasando video e audio.
    seguito.ffmpeg("-copyts", "-i", film.percorso, "-i", base,
                   *mappa(voci, "1:0", {i: f"1:{k}" for k, i in enumerate(comprese, 1)}),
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


def ritaglio(film: Film, toppa: Toppa, uscita: Path, formato: Formato, seguito: Seguito | None = None,
             suoni: dict[int, Path] | None = None) -> list[Voce]:
    """Solo il pezzo sostituito, come si vede nel film e con l'audio del film. Senza sottotitoli né capitoli.
    suoni: per le tracce con l'audio modificato in quel punto, il file che lo contiene."""
    suoni = suoni or {}
    voci = [_da_comprimere(v, film) if v.i in suoni and v.copiata else v
            for v in tracce(film, formato)[0] if v.i == film.indice_video or v.tipo == "audio"]
    n, k, partenza = film.controlla_intervallo(toppa.a, toppa.b), _posto_video(voci), film.seek(toppa.a)
    num, den = film.fps.as_integer_ratio()
    filtri, video = filtri_toppe(film, [toppa], partenza)
    # Con -frames:v ffmpeg chiuderebbe anche l'audio insieme all'ultimo frame, un po' prima della fine.
    filtri.append(f"{video}trim=end_frame={n},settb=1/{num},setpts=N*{den}[v]")
    args = ["-ss", f"{partenza:.6f}", "-i", film.percorso]
    if len(voci) > 1:  # aperto una seconda volta: l'audio parte dall'istante esatto del primo frame
        args += ["-ss", f"{film.tempi[toppa.a] - film.inizio_contenitore:.6f}", "-i", film.percorso]
    altrove = {v.i: f"1:{v.i}" for v in voci}
    for j, (i, file) in enumerate(suoni.items(), 2):
        args += ["-i", file]
        altrove[i] = f"{j}:0"
    args += ["-filter_complex", ";".join(filtri), *mappa(voci, "[v]", altrove)]
    args += ["-map_metadata", -1, "-map_chapters", -1, "-copypriorss", 0]
    for j, v in enumerate(voci):  # degli altri dati, come la durata, quelli del film qui sarebbero sbagliati
        args += [f"-map_metadata:s:{j}", -1]
        if (lingua := film.tracce[v.i][2]) != "-":
            args += [f"-metadata:s:{j}", f"language={lingua}"]
    if formato.nome == "mp4" and film.codec == "hevc":
        args += [f"-tag:{k}", "hvc1"]
    (seguito or Seguito()).ffmpeg(
        *args, *(codifica(formato, k) or codifica_video(film, k)), *etichette_uscita(film), "-t",
        f"{n / float(film.fps):.6f}", f"-fps_mode:{k}", "passthrough", "-enc_time_base:v", "filter",
        *([] if formato is MKV else ["-video_track_timescale", num]), *_chiusura(formato), uscita, frame=n, a=0.9)
    return voci


def _da_comprimere(v: Voce, film: Film) -> Voce:
    """Una traccia che di solito si copia, ma questa volta ha un audio nuovo: nello stesso formato, se si può."""
    codec, canali = film.tracce[v.i][1], film.tracce[v.i][3]
    if codec in ("ac3", "eac3", "aac") and canali <= 6:
        return Voce(v.i, v.tipo, (codec, f"{ {1: 128, 2: 256}.get(canali, 640)}k"))
    if codec == "mp3":
        return Voce(v.i, v.tipo, ("libmp3lame", "320k"))
    return Voce(v.i, v.tipo, (codec if codec.startswith("pcm_") or codec in ("flac", "alac") else "flac",))


def verifica_ritaglio(film: Film, nuovo: Film, toppa: Toppa, voci: list[Voce]) -> dict:
    """Ci sono tutti i frame, e l'audio è quello del film nello stesso punto?"""
    n, da = toppa.b - toppa.a + 1, film.tempi[toppa.a]
    a, zero = da + n / float(film.fps), nuovo.tempi[0]
    nuove = [i for i, t in enumerate(nuovo.tracce) if t[0] == "audio"]
    attese = [v for v in voci if v.tipo == "audio"]
    uguale = len(nuove) == len(attese)
    for v, i in zip(attese, nuove):
        prima, dopo = _audio_nel_tratto(film, v.i, da, a), _audio_nel_tratto(nuovo, i, zero, zero + a - da)
        if v.copiata:
            # Ai bordi un pacchetto può cadere a cavallo del taglio: quelli in mezzo devono esserci tutti.
            uguale &= [x[1] for x in prima[1:-1]] == [x[1] for x in dopo if x[1] in {y[1] for y in prima[1:-1]}]
        uguale &= bool(prima) == bool(dopo) and (not prima or all(
            abs((x[0] - da) - (y[0] - zero)) < 0.1 for x, y in ((prima[0], dopo[0]), (prima[-1], dopo[-1]))))
    esito = {"frame_uguali": len(nuovo.tempi) == n, "audio_uguale": bool(uguale)}
    return esito | {"ok": all(esito.values())}


def _audio_nel_tratto(film: Film, indice: int, da: float, a: float) -> list[tuple[float, bytes]]:
    """(istante, dati) dei pacchetti di una traccia che cominciano tra 'da' e 'a'."""
    pacchetti = []
    with av.open(str(film.percorso)) as c:
        if da > 1:
            c.seek(int((da - 1) * av.time_base))
        for p in c.demux(c.streams[indice]):
            t = None if p.pts is None else float(p.pts * p.time_base)
            if t is not None and t >= a - 0.0005:
                break
            if t is not None and t >= da - 0.0005:
                pacchetti.append((t, bytes(p)))
    return pacchetti


def riordina(film: Film, nuovo: Film, formato: Formato, seguito: Seguito | None = None) -> bool:
    """Quando una traccia va convertita, ffmpeg a volte scrive i primi secondi di audio lontano dalle immagini (dipende
    da quanto è occupato il computer). Una seconda passata, di sola copia, li rimette accanto. Vero se è servita."""
    if (distacco := distacco_audio(nuovo)) <= max(DISTACCO_MASSIMO, distacco_audio(film) + 0.5):
        return False
    file = nuovo.percorso
    if shutil.disk_usage(file.parent).free < file.stat().st_size * 1.1:
        return False
    ordinato, extra, seguito = file.with_name(f"{file.stem}.ordinato{file.suffix}"), [], seguito or Seguito()
    if formato is not MKV:
        extra = ["-map", "-0:d", *(["-tag:v", "hvc1"] if nuovo.codec == "hevc" else []),
                 *(["-video_track_timescale", film.fps.numerator] if passo_esatto(film) else [])]
    try:
        # Quanti secondi di film ffmpeg può tenere da parte per rimettere in ordine i pezzi.
        finestra = round((min(distacco, 300) + 10) * 1e6)
        seguito.ffmpeg("-i", file, "-map", 0, *extra, "-c", "copy", "-max_interleave_delta", finestra, *_chiusura(formato),
                       ordinato, frame=len(film.tempi), da=seguito.avanzamento, a=seguito.avanzamento)
        ordinato.replace(file)
    finally:
        ordinato.unlink(missing_ok=True)
    return True


def verifica_contenitore(film: Film, nuovo: Film, voci: list[Voce], toccate: dict | None = None) -> dict:
    """Dopo un cambio di contenitore i dati compressi del video devono essere gli stessi, byte per byte."""
    esito = controlla_contenitore(film, nuovo, voci, toccate)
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


def controlla_contenitore(film: Film, nuovo: Film, voci: list[Voce] | None = None, toccate: dict | None = None) -> dict:
    """Tutto quello che si può confrontare senza decodificare il video. 'voci' sono le tracce che ci si aspetta.
    toccate: per ogni traccia con l'audio modificato, gli intervalli dove può essere diversa; None se lo è tutta."""
    toccate = toccate or {}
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
            _stessi(x, y, zero_a, zero_b, toccate.get(v.i, ())) if v.copiata and toccate.get(v.i, ()) is not None
            else v.tipo != "audio" or _stessa_durata(x, y, zero_a, zero_b, allungata=v.i in toccate)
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
    esito["distacco_audio_s"] = round(distacco_audio(nuovo), 2)
    # MP4 e MOV hanno un indice di ogni pezzo: i lettori ritrovano l'audio anche se non è proprio accanto.
    massimo = DISTACCO_MASSIMO if nuovo.da_mkv else DISTACCO_CON_INDICE
    esito["audio_vicino"] = esito["distacco_audio_s"] <= massimo or esito["distacco_audio_s"] <= distacco_audio(film) + 0.5
    return esito


def distacco_audio(film: Film) -> float:
    """Di quanti secondi, al massimo, l'audio è scritto nel file lontano dalle immagini che accompagna. Chi legge il
    film dall'inizio alla fine tiene da parte solo pochi istanti: oltre, l'audio c'è ma non si sente."""
    posti, istanti, audio = [], [], []
    with av.open(str(film.percorso)) as c:
        for p in c.demux([s for s in c.streams if s.type == "audio" or s.index == film.indice_video]):
            if p.pts is not None and p.pos is not None and p.pos >= 0:
                if p.stream.index == film.indice_video:
                    posti.append(p.pos)
                    istanti.append(float(p.pts * p.time_base))
                else:
                    audio.append((p.pos, float(p.pts * p.time_base)))
    if not audio or not posti:
        return 0.0
    ordine, audio = np.argsort(posti, kind="stable"), np.array(audio)
    posti, istanti = np.array(posti)[ordine], np.maximum.accumulate(np.array(istanti)[ordine])
    # Istante delle immagini scritte appena prima di ogni pezzo di audio. Conta solo l'audio che ha immagini accanto.
    accanto = istanti[np.maximum(0, np.searchsorted(posti, audio[:, 0]) - 1)]
    con_immagini = (audio[:, 1] >= istanti[0]) & (audio[:, 1] <= istanti[-1])
    return float(np.abs(audio[:, 1] - accanto)[con_immagini].max(initial=0.0))


def _stessa_lingua(prima: str, dopo: str) -> bool:
    return prima == dopo or dopo in ("-", "und")  # MP4 accetta solo le sigle di tre lettere


def _stessi(x: list, y: list, zero_x: float, zero_y: float, tranne: list | tuple = ()) -> bool:
    """Stessi pacchetti negli stessi istanti. Negli intervalli 'tranne', in secondi dal primo frame, il contenuto cambia."""
    return len(x) == len(y) and all(
        abs((p[0] - zero_x) - (q[0] - zero_y)) < 0.0025 and
        (p[1] == q[1] or any(a - 0.001 <= p[0] - zero_x < b for a, b in tranne)) for p, q in zip(x, y))


def _stessa_durata(x: list, y: list, zero_x: float, zero_y: float, allungata=False) -> bool:
    """Per l'audio convertito: comincia e finisce dove cominciava e finiva quello del film. Se è stato modificato può
    anche cominciare prima e finire dopo."""
    if not x or not y:
        return not x and not y
    inizio, fine = ((y[k][0] - zero_y) - (x[k][0] - zero_x) for k in (0, -1))
    return (inizio < 0.25 and fine > -0.25) if allungata else abs(inizio) < 0.25 and abs(fine) < 0.25


def contenitore_ok(esito: dict) -> bool:
    return esito["scarto_tempi_ms"] <= 2 and all(
        esito[k] for k in ("frame_uguali", "tracce_uguali", "audio_sottotitoli_identici", "capitoli_uguali", "audio_vicino"))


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

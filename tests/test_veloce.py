"""Esportazione veloce: solo i tratti attorno alle sostituzioni sono ricodificati, il resto è copiato."""

import subprocess

import av
import numpy as np
import pytest
from conftest import A as ALT, AREA_H, BANDA, FPS, L, N, codifica, decodifica, disegna, leggi

from fannyfilms.ff import ErroreFilm, ffprobe_json
from fannyfilms.film import Film, Riquadro, tempi_dai_pacchetti
from fannyfilms.formati import FORMATI, tracce
from fannyfilms.montaggio import Toppa, contenitore_ok, controlla_contenitore, distacco_audio, riordina
from fannyfilms.veloce import NonPossibile, inserisci_veloce, trova_tratti, verifica_veloce

R = Riquadro(L, AREA_H, 0, BANDA)


def toppa(cartella, a, b):
    file = cartella / f"t{a}.mkv"
    codifica(file, (disegna(1023 - n).tobytes() for n in range(a, b + 1)), L, AREA_H, FPS,
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-c:v", "ffv1")
    return Toppa(a, b, file, R)


def prova(film, toppe, cartella):
    uscita = cartella / "nuovo.mkv"
    tratti = inserisci_veloce(film, toppe, uscita, cartella)
    nuovo = Film.apri(uscita, cartella, tempi=tempi_dai_pacchetti(uscita))
    esito = verifica_veloce(film, nuovo, toppe, tratti, cartella)
    letti = [leggi(f[BANDA: BANDA + AREA_H]) for f in decodifica(uscita, L, ALT)]
    attesi = list(range(len(film.tempi)))
    for t in toppe:
        attesi[t.a: t.b + 1] = [1023 - n for n in range(t.a, t.b + 1)]
    assert letti == attesi
    assert esito["ok"], esito
    return tratti, esito, nuovo


@pytest.mark.parametrize("punti", [[(60, 83)], [(0, 10)], [(230, 239)], [(50, 60), (70, 80), (200, 210)], [(47, 48)]],
                         ids=["centro", "inizio", "fine", "piu-di-una", "sul-keyframe"])
def test_solo_i_tratti_toccati(mkv, tmp_path, punti):
    film = Film.apri(mkv, tmp_path)
    tratti, esito, nuovo = prova(film, [toppa(tmp_path, a, b) for a, b in punti], tmp_path)
    assert esito["pacchetti_diversi_fuori"] == 0 and esito["scarto_tempi_ms"] <= 1
    assert esito["frame_ricodificati"] < N * 0.65 and len(tratti) <= len(punti)
    assert nuovo.tracce == film.tracce and nuovo.colore == film.colore


@pytest.mark.parametrize("codec, extra", [
    ("libx265", ["-x265-params", "log-level=error:open-gop=1:keyint=40:min-keyint=20:bframes=5:b-adapt=0:scenecut=0"]),
    ("libx265", ["-x265-params", "log-level=error:open-gop=1:keyint=40:min-keyint=20:bframes=4:repeat-headers=1"]),
    ("libx264", ["-x264-params", "open-gop=1:keyint=40:min-keyint=20:bframes=5:b-adapt=0:scenecut=0"]),
], ids=["hevc-gop-aperti", "hevc-intestazioni-ripetute", "h264-gop-aperti"])
def test_keyframe_che_non_isolano(tmp_path, codec, extra):
    """Con i GOP aperti alcuni frame dopo un keyframe dipendono da quello che c'è prima."""
    film = tmp_path / "f.mkv"
    codifica(film, (np.pad(disegna(n), ((BANDA, BANDA), (0, 0), (0, 0))).tobytes() for n in range(N)), L, ALT, FPS,
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-c:v", codec, "-crf", "14", *extra)
    tipi = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time,flags",
                           "-of", "csv=p=0", film], capture_output=True, text=True).stdout
    assert tipi.count("K") >= 4
    f = Film.apri(film, tmp_path)
    prova(f, [toppa(tmp_path, 90, 110)], tmp_path)


def test_formati_non_adatti(tmp_path):
    film = tmp_path / "f.mkv"
    codifica(film, (np.zeros((ALT, L, 3), np.uint8).tobytes() for _ in range(48)), L, ALT, FPS, "-c:v", "mpeg4")
    with pytest.raises(NonPossibile):
        trova_tratti(Film.apri(film, tmp_path), [Toppa(3, 5, film, R)])


def test_la_verifica_si_accorge_dei_danni(mkv_semplice, tmp_path):
    film = Film.apri(mkv_semplice, tmp_path)
    t = toppa(tmp_path, 60, 83)
    tratti = inserisci_veloce(film, [t], tmp_path / "n.mkv", tmp_path)
    nuovo = Film.apri(tmp_path / "n.mkv", tmp_path, tempi=tempi_dai_pacchetti(tmp_path / "n.mkv"))
    # Dichiarando una sostituzione diversa da quella fatta, il confronto deve fallire.
    assert not verifica_veloce(film, nuovo, [Toppa(60, 70, t.file, R)], tratti, tmp_path)["ok"]
    dati = bytearray((tmp_path / "n.mkv").read_bytes())
    for k in range(20):  # rovina il video verso la fine, lontano dai tratti ricodificati
        dati[int(len(dati) * 0.8) + k * 1500] ^= 0xFF
    (tmp_path / "rotto.mkv").write_bytes(dati)
    try:
        rotto = Film.apri(tmp_path / "rotto.mkv", tmp_path, tempi=tempi_dai_pacchetti(tmp_path / "rotto.mkv"))
        assert not verifica_veloce(film, rotto, [t], tratti, tmp_path)["ok"]
    except ErroreFilm:
        pass
    assert ffprobe_json("-show_format", tmp_path / "n.mkv")["format"]["tags"]["title"] == "Film di prova"


def salta_e_leggi(percorso, da, a):
    """Come un lettore: guarda dal frame 'da', poi salta ad 'a' senza riaprire il file."""
    letti = []
    with av.open(str(percorso)) as c:
        v = c.streams.video[0]
        for punto in (da, a):
            c.seek(int(punto / float(v.average_rate) / v.time_base), stream=v)
            v.codec_context.flush_buffers()
            for _, f in zip(range(12), c.decode(v)):
                letti.append(leggi(f.to_ndarray(format="rgb24")[BANDA: BANDA + AREA_H]))
    return letti[12:]


@pytest.mark.parametrize("codec, extra", [("libx264", ["-x264-params", "cabac=0:8x8dct=0:ref=1:keyint=48"]),
                                          ("libx265", ["-x265-params", "log-level=error:keyint=48:ctu=32:sao=0:ref=1"])])
def test_si_puo_saltare_da_un_punto_all_altro(tmp_path, codec, extra):
    """Il pezzo ricodificato ha intestazioni diverse dal resto: ogni keyframe deve portare le proprie."""
    codifica(tmp_path / "f.mkv", (np.pad(disegna(n), ((BANDA, BANDA), (0, 0), (0, 0))).tobytes() for n in range(N)), L, ALT,
             FPS, "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-c:v", codec, *extra)
    film = Film.apri(tmp_path / "f.mkv", tmp_path)
    _, _, nuovo = prova(film, [toppa(tmp_path, 60, 83)], tmp_path)
    for da, a in ((70, 200), (70, 10), (200, 70), (10, 70)):
        attesi = salta_e_leggi(film.percorso, da, a)
        assert salta_e_leggi(nuovo.percorso, da, a) == [1023 - n if 60 <= n <= 83 else n for n in attesi], (da, a)


def film_con_un_solo_sottotitolo(cartella, frame=960):
    codifica(cartella / "v.mkv", (np.pad(disegna(k), ((BANDA, BANDA), (0, 0), (0, 0))).tobytes() for k in range(frame)), L, ALT,
             FPS, "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset",
             "veryfast", "-g", "48")
    (cartella / "s.srt").write_text("1\n00:00:38,000 --> 00:00:39,000\nUnico\n")
    subprocess.run(["ffmpeg", "-v", "error", "-i", cartella / "v.mkv", "-f", "lavfi", "-t", "40", "-i", "sine=440:r=48000",
                    "-i", cartella / "s.srt", "-map", "0", "-map", "1", "-map", "2", "-c:v", "copy", "-c:a", "ac3", "-c:s", "srt",
                    cartella / "f.mkv"], check=True)
    return Film.apri(cartella / "f.mkv", cartella)


@pytest.mark.parametrize("a, b", [(30, 40), (100, 430)], ids=["breve", "lunga"])
def test_audio_accanto_alle_immagini(tmp_path, a, b):
    """Con sottotitoli molto radi l'audio finiva tutto in testa al file: c'era, ma i lettori restavano muti."""
    film = film_con_un_solo_sottotitolo(tmp_path)
    assert distacco_audio(film) < 1
    _, esito, nuovo = prova(film, [toppa(tmp_path, a, b)], tmp_path)
    assert distacco_audio(nuovo) < 1 and esito["audio_vicino"]


@pytest.mark.parametrize("formato", ["mkv", "mp4"])
def test_audio_lontano_scoperto_e_riordinato(tmp_path, formato):
    """Prendendo video e audio da due file diversi si ricrea il difetto."""
    film, file = film_con_un_solo_sottotitolo(tmp_path), tmp_path / f"n.{formato}"
    sottotitoli = ["-c:s", "mov_text", "-video_track_timescale", "24000"] if formato == "mp4" else []
    subprocess.run(["ffmpeg", "-v", "error", "-copyts", "-i", film.percorso, "-i", tmp_path / "v.mkv", "-map", "1:v", "-map",
                    "0:a", "-map", "0:s", "-c", "copy", *sottotitoli,
                    file], check=True)
    apri = lambda: Film.apri(file, tmp_path, tempi=tempi_dai_pacchetti(file))  # noqa: E731
    voci = tracce(film, FORMATI[formato])[0]
    prima = controlla_contenitore(film, apri(), voci)
    assert prima["distacco_audio_s"] > 20 and not prima["audio_vicino"] and not contenitore_ok(prima)
    assert riordina(film, apri(), FORMATI[formato])
    dopo = controlla_contenitore(film, apri(), voci)
    assert dopo["distacco_audio_s"] < 1 and contenitore_ok(dopo), dopo
    assert not riordina(film, apri(), FORMATI[formato]) and not list(tmp_path.glob("*.ordinato*"))

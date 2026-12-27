"""Esportazione veloce: solo i tratti attorno alle sostituzioni sono ricodificati, il resto è copiato."""

import subprocess

import numpy as np
import pytest
from conftest import A as ALT, AREA_H, BANDA, FPS, L, N, codifica, decodifica, disegna, leggi

from fannyfilms.ff import ErroreFilm, ffprobe_json
from fannyfilms.film import Film, Riquadro, tempi_dai_pacchetti
from fannyfilms.montaggio import Toppa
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

from dataclasses import replace

import numpy as np
import pytest
from conftest import A, AREA_H, BANDA, L, N, decodifica, leggi
from PIL import Image

from fannyfilms.ff import ErroreFilm, ffprobe_json
from fannyfilms.film import Film, Riquadro, provini, ritaglia


@pytest.fixture
def film(mkv, tmp_path):
    return Film.apri(mkv, tmp_path / "cache")


def test_analisi(film):
    assert len(film.tempi) == N
    assert abs(float(film.fps) - 23.976) < 0.01
    film.controlla_regolare(0, N - 1)
    assert [t[0] for t in film.tracce] == ["video", "audio", "audio", "subtitle", "attachment"]


def test_bande_nere(film):
    r = film.riquadro()
    assert (r.w, r.x) == (L, 0)
    assert abs(r.y - BANDA) <= 2 and abs(r.h - AREA_H) <= 4


@pytest.mark.parametrize("n", [0, 1, 47, 48, 49, 100, N - 1])
def test_estrae_proprio_quel_frame(film, tmp_path, n):
    img = np.asarray(Image.open(film.estrai_frame(n, Riquadro(L, AREA_H, 0, BANDA), tmp_path / "f.png")))
    assert leggi(img) == n


def test_colori_fedeli(film, tmp_path):
    from conftest import disegna
    img = np.asarray(Image.open(film.estrai_frame(60, Riquadro(L, AREA_H, 0, BANDA), tmp_path / "f.png")))
    assert np.abs(img.astype(int) - disegna(60)).mean() < 1.5
    assert np.abs((img.astype(int) - disegna(60)).mean(axis=(0, 1))).max() < 0.7  # nessuno scurimento


def test_spezzone(film, tmp_path):
    clip = film.estrai_spezzone(50, 121, Riquadro(L, AREA_H, 0, BANDA), tmp_path / "s.mp4")
    assert [leggi(f) for f in decodifica(clip, L, AREA_H)] == list(range(50, 122))
    info = ffprobe_json("-show_streams", "-show_format", clip)  # nessuna traccia nascosta che allunghi il file
    assert len(info["streams"]) == 1 and abs(float(info["format"]["duration"]) - 72 / 23.976) < 0.05


def test_tempi_e_limiti(film):
    assert film.frame_da_tempo("37") == 37
    assert film.frame_da_tempo("0:02") == 47
    with pytest.raises(ErroreFilm):
        film.controlla_intervallo(5, N)
    with pytest.raises(ErroreFilm):
        film.frame_da_tempo("boh")


def test_provini(film, tmp_path):
    foglio = Image.open(provini(film, tmp_path / "p.jpg", 0, N - 1, 12))
    assert foglio.width == 6 * 320


def test_conta_solo_la_regolarita_del_tratto(film):
    bucato = replace(film, tempi=film.tempi[:200] + tuple(t + 0.125 for t in film.tempi[200:]))
    bucato.controlla_regolare(100, 198)
    for a, b in ((100, 199), (150, 220)):
        with pytest.raises(ErroreFilm, match="irregolare"):
            bucato.controlla_regolare(a, b)


def test_ritaglio_resta_leggibile(mkv, tmp_path):
    f = Film.apri(ritaglia(mkv, "3", 4, tmp_path / "e.mkv"), tmp_path)
    assert 80 < len(f.tempi) < 160
    primo, ultimo = (leggi(np.asarray(Image.open(
        f.estrai_frame(i, Riquadro(L, AREA_H, 0, BANDA), tmp_path / "x.png")))) for i in (0, len(f.tempi) - 1))
    assert ultimo - primo == len(f.tempi) - 1

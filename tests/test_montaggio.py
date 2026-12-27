import numpy as np
import pytest
from conftest import A as ALT, AREA_H, BANDA, L, N, codifica, decodifica, disegna, leggi

from fannyfilms.ff import ErroreFilm
from fannyfilms.film import PRECISO, Film, Riquadro, ritaglia
from fannyfilms.montaggio import adatta, confronto, inserisci, misura, verifica

R = Riquadro(L, AREA_H, 0, BANDA)
BASE = 500  # i frame "generati" sono numerati da 500: si distinguono da quelli del film


def genera(percorso, quanti, fps=24, w=1280, h=536):
    codifica(percorso, (disegna(BASE + i, w, h, (60, 40, 160)).tobytes() for i in range(quanti)), w, h, fps,
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-c:v", "libx264",
             "-crf", "12", "-colorspace", "bt709")
    return percorso


@pytest.fixture
def film(mkv, tmp_path):
    return Film.apri(mkv, tmp_path / "cache")


@pytest.mark.parametrize("a,b", [(0, 30), (48, 119), (200, N - 1)])
def test_sostituisce_solo_l_intervallo(film, tmp_path, a, b):
    n = b - a + 1
    toppa, _ = adatta(genera(tmp_path / "g.mp4", n), film, a, b, R, tmp_path / "t.mkv", True)
    nuovo = Film.apri(inserisci(film, [toppa], tmp_path / "n.mkv"), tmp_path / "cache")
    letti = [leggi(f[BANDA:BANDA + AREA_H]) for f in decodifica(nuovo.percorso, L, ALT)]
    assert letti == [*range(a), *range(BASE, BASE + n), *range(b + 1, N)]
    esito = verifica(film, nuovo, [toppa], tmp_path)
    assert esito["ok"], esito
    assert esito["somiglianza_media_dentro"] < esito["somiglianza_minima_fuori"] - 0.05
    assert nuovo.pix_fmt == film.pix_fmt and nuovo.colore == film.colore


@pytest.mark.parametrize("durata", [3.3, 4, 4.7])
def test_su_un_estratto(mkv, tmp_path, durata):
    """Un estratto ha buchi in coda e un capitolo che comincia prima del primo frame."""
    film = Film.apri(ritaglia(mkv, "3", durata, tmp_path / "e.mkv"), tmp_path / "cache")
    toppa, _ = adatta(genera(tmp_path / "g.mp4", 24), film, 30, 53, R, tmp_path / "t.mkv", True)
    nuovo = Film.apri(inserisci(film, [toppa], tmp_path / "n.mkv"), tmp_path / "cache")
    esito = verifica(film, nuovo, [toppa], tmp_path)
    assert esito["ok"], esito
    letti = [leggi(f[BANDA:BANDA + AREA_H]) for f in decodifica(nuovo.percorso, L, ALT)]
    assert letti[30:54] == [*range(BASE, BASE + 24)] and max(letti[:30] + letti[54:]) < N


def test_due_sostituzioni(film, tmp_path):
    toppe = [adatta(genera(tmp_path / f"g{a}.mp4", 24), film, a, a + 23, R, tmp_path / f"t{a}.mkv", True)[0]
             for a in (120, 40)]
    nuovo = inserisci(film, toppe, tmp_path / "n.mkv")
    gen = [*range(BASE, BASE + 24)]
    assert [leggi(f[BANDA:BANDA + AREA_H]) for f in decodifica(nuovo, L, ALT)] == [
        *range(40), *gen, *range(64, 120), *gen, *range(144, N)]
    with pytest.raises(ErroreFilm, match="sovrappongono"):
        inserisci(film, [toppe[0], toppe[0]], tmp_path / "x.mkv")


@pytest.mark.parametrize("quanti,fps", [(73, 24), (90, 30), (180, 60), (40, 24)])
def test_estremi_combaciano_a_ogni_frequenza(film, tmp_path, quanti, fps):
    toppa, m = adatta(genera(tmp_path / "g.mp4", quanti, fps), film, 50, 107, R, tmp_path / "t.mkv", True)
    letti = [leggi(f) - BASE for f in decodifica(toppa.file, L, AREA_H)]
    assert len(letti) == 58 and letti == sorted(letti)
    assert letti[0] <= 2 and letti[-1] == quanti - 1
    assert m["frame_mancanti"] == 0


def test_velocita_reale_taglia_la_coda(film, tmp_path):
    toppa, m = adatta(genera(tmp_path / "g.mp4", 73), film, 50, 107, R, tmp_path / "t.mkv", False)
    assert [leggi(f) - BASE for f in decodifica(toppa.file, L, AREA_H)] == list(range(58))
    assert m["velocita"] == 1


def test_proporzioni_diverse(film, tmp_path):
    toppa, m = adatta(genera(tmp_path / "g.mp4", 24, w=1280, h=720), film, 50, 73, R, tmp_path / "t.mkv", True)
    assert 20 < m["immagine_tagliata_%"] < 30
    assert (misura(toppa.file)["larghezza"], misura(toppa.file)["altezza"]) == (L, AREA_H)


def test_colori_della_toppa(film, tmp_path):
    toppa, _ = adatta(genera(tmp_path / "g.mp4", 24), film, 50, 73, R, tmp_path / "t.mkv", True)
    img = decodifica(toppa.file, L, AREA_H, "-vf", "scale=in_color_matrix=bt709")[0].astype(int)
    assert np.abs(img[200:, :, 2] - 160).mean() < 6 and np.abs(img[200:, :, 0] - 60).mean() < 6


@pytest.mark.parametrize("w,h,matrice", [(854, 480, "smpte170m"), (1280, 720, "bt709")])
def test_colori_non_dichiarati(film, tmp_path, w, h, matrice):
    codifica(tmp_path / "g.mp4", (disegna(BASE + i, w, h, (60, 40, 160)).tobytes() for i in range(24)), w, h, 24,
             "-vf", f"scale=out_color_matrix={matrice}:out_range=tv", "-pix_fmt", "yuv420p", "-crf", "12",
             "-bsf:v", "h264_metadata=matrix_coefficients=2")
    assert misura(tmp_path / "g.mp4")["matrice"] in ("non dichiarata", "unknown")
    toppa, _ = adatta(tmp_path / "g.mp4", film, 50, 73, R, tmp_path / "t.mkv", True)
    img = decodifica(toppa.file, L, AREA_H, "-vf", f"scale=in_color_matrix=bt709:{PRECISO}")[0].astype(int)
    atteso = disegna(BASE, L, AREA_H, (60, 40, 160))
    assert np.abs(img[200:].mean(axis=(0, 1)) - atteso[200:].mean(axis=(0, 1))).max() < 1


def test_confronto(film, tmp_path):
    m = misura(confronto(film, film.percorso, 60, 90, tmp_path / "c.mp4"))
    assert m["larghezza"] == 1920 and m["audio"] and abs(m["frame"] - (31 + 96)) <= 2

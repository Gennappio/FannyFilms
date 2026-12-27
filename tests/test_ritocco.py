"""Rifiniture: ogni prova parte da una clip con un difetto noto e controlla che sparisca."""

import numpy as np
import pytest
from conftest import FPS, codifica

from fannyfilms import ritocco
from fannyfilms.ff import ErroreFilm
from fannyfilms.film import Film, Riquadro
from fannyfilms.montaggio import Toppa, adatta, misura

L, A, N = 320, 192, 60
R = Riquadro(L, A, 0, 0)
NIENTE = ritocco.BASE | {"colore": 0, "grana": "nessuna"}


def scena(n, passo=1.0):
    """Sfumatura con un quadrato chiaro che scorre: grigi da 40 a 200, un po' di colore."""
    x, y = np.meshgrid(np.arange(L), np.arange(A))
    g = 40 + 130 * x / L + 20 * np.sin(y / 17)
    c = int(20 + n * passo)
    g[60:110, c: c + 50] = 195
    return np.stack([g + 6, g, g - 6], -1)


def scrivi(file, frame, pix="yuv420p", fps=FPS, codec=("-c:v", "libx264", "-qp", "4", "-g", "12")):
    codifica(file, (np.clip(np.rint(f), 0, 255).astype(np.uint8).tobytes() for f in frame), L, A, fps, "-vf",
             "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int", "-pix_fmt", pix, *codec)
    return file


def piani(film, file, n):
    f = ritocco.Fotogrammi(film, R)
    return [f.piani(d) for d in f.leggi("-i", file, frame=n)]


def luce(p, zona=np.s_[120:180, 10:300]):
    return float(p[0][zona].mean())


@pytest.fixture(scope="module", params=["yuv420p", "yuv420p10le"], ids=["8bit", "10bit"])
def film(request, tmp_path_factory):
    d = tmp_path_factory.mktemp("film")
    codec = ("-c:v", "libx265", "-x265-params", "log-level=error:qp=6") if "10" in request.param else ("-c:v", "libx264", "-qp", "6")
    return Film.apri(scrivi(d / "f.mkv", map(scena, range(N)), request.param, codec=codec), d)


def rifinisci(film, tmp_path, frame, modo="inizio", a=10, **ritocchi):
    grezza = scrivi(tmp_path / "g.mkv", frame, film.pix_fmt, codec=("-c:v", "ffv1"))
    n = len(frame)
    m = ritocco.ritocca(film, Toppa(a, a + n - 1, grezza, R), tmp_path / "r.mkv", modo, NIENTE | ritocchi)
    return piani(film, tmp_path / "r.mkv", n), piani(film, grezza, n), m


def originali(film, a, n):
    f = ritocco.Fotogrammi(film, R)
    return [f.piani(d) for d in f.originali(film, a, a + n - 1)]


def test_senza_ritocchi_non_cambia_un_bit(film, tmp_path):
    dopo, prima, _ = rifinisci(film, tmp_path, [scena(10 + k) for k in range(20)])
    assert all(np.array_equal(x, y) for p, q in zip(dopo, prima) for x, y in zip(p, q))


def test_colore_dal_primo_frame(film, tmp_path):
    """Primo frame più scuro degli altri, come succede davvero: ognuno riceve la propria correzione."""
    clip = [scena(10 + k) * (0.95 if k == 0 else 0.98) - (3 if k == 0 else 0) for k in range(30)]
    dopo, prima, m = rifinisci(film, tmp_path, clip, colore=100)
    giusti = originali(film, 10, 30)
    assert luce(prima[0]) < luce(giusti[0]) - 5
    assert all(abs(luce(x) - luce(y)) < 0.6 for x, y in zip(dopo, giusti)), [luce(x) - luce(y) for x, y in zip(dopo, giusti)]
    assert 0 in m["colore"]
    meta, _, _ = rifinisci(film, tmp_path, clip, colore=50)
    assert luce(meta[0]) == pytest.approx((luce(prima[0]) + luce(giusti[0])) / 2, abs=0.5)


def test_colore_agli_estremi(film, tmp_path):
    clip = [scena(10 + k) - 6 * (k / 39) for k in range(40)]
    dopo, _, _ = rifinisci(film, tmp_path, clip, "estremi", colore=100)
    giusti = originali(film, 10, 40)
    assert max(abs(luce(x) - luce(y)) for x, y in zip(dopo, giusti)) < 0.8


def test_colore_ignora_la_parte_modificata(film, tmp_path):
    clip = []
    for k in range(30):
        f = scena(10 + k) * 0.95 - 2
        f[:110, 180:] = (250, 40, 120)  # la modifica voluta: un terzo dell'immagine
        clip.append(f)
    dopo, prima, _ = rifinisci(film, tmp_path, clip, "modifica", colore=100)
    giusti = originali(film, 10, 30)
    sotto = np.s_[130:185, 10:300]
    assert max(abs(luce(x, sotto) - luce(y, sotto)) for x, y in zip(dopo, giusti)) < 1.2
    assert abs(luce(dopo[5], np.s_[20:90, 200:300]) - luce(prima[5], np.s_[20:90, 200:300])) < 12


def test_immagini_troppo_diverse_restano_come_sono(film, tmp_path):
    caso = np.random.default_rng(0)
    clip = [np.repeat(np.repeat(caso.uniform(0, 255, (A // 16, L // 16, 1)), 16, 0), 16, 1).repeat(3, -1) for _ in range(12)]
    dopo, prima, m = rifinisci(film, tmp_path, clip, colore=100)
    assert m["colore"] == {} and all(np.array_equal(x[0], y[0]) for x, y in zip(dopo, prima))


def test_contenuto_spostato_non_abbassa_il_contrasto():
    caso = np.random.default_rng(2)
    base = caso.uniform(40, 200, 4000)
    x, y = base + caso.normal(0, 14, 4000), base + caso.normal(0, 14, 4000)
    g, c, accordo = ritocco._retta(x, y)
    assert g == pytest.approx(1, abs=0.012) and g * 120 + c == pytest.approx(120, abs=1)


def test_grana_come_il_film(tmp_path):
    caso = np.random.default_rng(3)
    def con_grana(n): return scena(n) + ritocco._rumore((A, L), caso)[..., None] * 3
    film = Film.apri(scrivi(tmp_path / "f.mkv", map(con_grana, range(N)), codec=("-c:v", "libx264", "-qp", "2")), tmp_path)
    dopo, prima, m = rifinisci(film, tmp_path, [scena(10 + k) for k in range(20)], grana="film")
    vero, pulito, rifinito = (float(ritocco._residuo(x[8][0]).std()) for x in (originali(film, 10, 20), prima, dopo))
    assert pulito < vero * 0.5 and rifinito == pytest.approx(vero, rel=0.2), (vero, pulito, rifinito, m)
    assert abs(luce(dopo[8]) - luce(prima[8])) < 0.3
    assert not np.array_equal(dopo[4][0] - prima[4][0], dopo[5][0] - prima[5][0])  # cambia a ogni frame
    ancora, _, m = rifinisci(film, tmp_path, [con_grana(10 + k) for k in range(20)], grana="film")
    assert m["grana_aggiunta"] < 1.2  # c'è già: non si raddoppia


def test_grana_scelta_a_mano_ripetibile(film, tmp_path):
    clip = [scena(10 + k) for k in range(5)]
    leggera, prima, _ = rifinisci(film, tmp_path, clip, grana="leggera")
    marcata, _, _ = rifinisci(film, tmp_path, clip, grana="marcata")
    di_nuovo, _, _ = rifinisci(film, tmp_path, clip, grana="marcata")
    r = [float((x[2][0] - prima[2][0]).std()) for x in (leggera, marcata)]
    assert 0.6 < r[0] < 1.6 < r[1] < 3.2
    assert all(np.array_equal(x[0], y[0]) for x, y in zip(marcata, di_nuovo))


def test_dissolvenze(film, tmp_path):
    clip = [np.full((A, L, 3), 230.0) for _ in range(20)]
    dopo, prima, _ = rifinisci(film, tmp_path, clip, sfuma_inizio=4, sfuma_fine=2)
    giusti = originali(film, 10, 20)
    for k, peso in {0: 0.2, 1: 0.4, 3: 0.8, 4: 1, 17: 1, 18: 2 / 3, 19: 1 / 3}.items():
        attesa = peso * luce(prima[k]) + (1 - peso) * luce(giusti[k])
        assert luce(dopo[k]) == pytest.approx(attesa, abs=0.3), k


def test_valori_non_validi():
    for dati in ({"colore": 101}, {"colore": "x"}, {"grana": "tanta"}, {"movimento": "a"}, {"sfuma_inizio": -1},
                 {"sfuma_inizio": 6, "sfuma_fine": 5}):
        with pytest.raises(ErroreFilm):
            ritocco.normalizza(dati, 10)
    assert ritocco.normalizza({"sfuma_inizio": "5", "sfuma_fine": 5, "altro": 1}, 10)["sfuma_inizio"] == 5


@pytest.mark.parametrize("estremi", [False, True], ids=["velocita-reale", "agli-estremi"])
def test_movimento_fluido(film, tmp_path, estremi):
    """30 fps portati a 23,976: scegliendo i frame più vicini il quadrato avanza a scatti, interpolando no."""
    clip = scrivi(tmp_path / "c.mp4", [scena(k, 3.0) for k in range(60)], fps=30)
    n, passi = 40, {}
    for fluido in (False, True):
        t, m = adatta(clip, film, 10, 10 + n - 1, R, tmp_path / f"{fluido}.mkv", agli_estremi=estremi, fluido=fluido)
        assert m["ritmo_diverso"] and misura(t.file)["frame"] == n
        righe = [p[0][70:100].mean(0) for p in piani(film, t.file, n)]
        bordi = [float(np.interp(172, r[c - 3: c + 4], np.arange(c - 3, c + 4))) for r in righe
                 for c in [int(np.argmax(np.diff(r))) + 1]]
        passi[fluido] = np.diff(bordi)[1:-1]
        assert bordi[0] == pytest.approx(20, abs=1.5)
    assert passi[True].std() < passi[False].std() * 0.45, (passi[True].round(1), passi[False].round(1))

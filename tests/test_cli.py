"""Giro completo con il finto Higgsfield: prepara → genera → inserisci."""

import json

import numpy as np
import pytest
from conftest import A as ALT, AREA_H, BANDA, L, N, decodifica, leggi
from finto_higgsfield import Finto, video_di_prova

from fannyfilms.cli import main
from fannyfilms.ff import ErroreFilm
from fannyfilms.higgsfield import Higgsfield
from fannyfilms.lavori import secondi_da_chiedere


@pytest.fixture
def giro(mkv, tmp_path):
    finto = Finto(video_di_prova(tmp_path / "server"))
    api = Higgsfield("id", "segreto", base=finto.base, attesa=0.01)
    yield finto, lambda *argv: main([str(x) for x in argv], radice=tmp_path, api=api), tmp_path / "lavoro"
    finto.chiudi()


@pytest.mark.parametrize("modo", ["inizio", "estremi", "modifica"])
def test_giro_completo(giro, mkv, modo, capsys):
    finto, esegui, lavoro = giro
    esegui("prepara", mkv, "--da", 60, "--a", 131, "--modo", modo, "--prompt", "prova", "--nome", "x")
    esegui("genera", "x", "--max-usd", "0.50")
    esegui("inserisci", "x")
    letti = [leggi(f[BANDA:BANDA + AREA_H]) for f in decodifica(lavoro / "x/montato.mkv", L, ALT)]
    dentro = [60] * 72 if modo != "modifica" else [1023 - i for i in range(60, 132)]
    assert letti == [*range(60), *dentro, *range(132, N)]
    assert (lavoro / "x/confronto.mp4").stat().st_size > 10_000
    corpo = finto.invii[0][2]
    assert ("end_image_url" in corpo) == (modo == "estremi")
    if modo == "modifica":
        assert corpo["mode"] == "std" and "resolution" not in corpo and "duration" not in corpo
    else:
        assert corpo["duration"] == 3 and corpo["generate_audio"] is False
        assert json.loads((lavoro / "x/relazione.json").read_text())["aderenza_primo_frame"]["differenza_media"] < 4
    assert "ok: True" in capsys.readouterr().out
    with pytest.raises(ErroreFilm, match="già stato inviato"):
        esegui("genera", "x", "--max-usd", "0.50")
    assert len(finto.invii) == 1


def test_definitiva_parte_dalla_bozza(giro, mkv):
    finto, esegui, lavoro = giro
    esegui("prepara", mkv, "--da", 60, "--a", 131, "--modo", "estremi", "--prompt", "prova", "--nome", "x", "--modello", "kling45")
    with pytest.raises(ErroreFilm, match="completata"):
        esegui("definitiva", "x")
    esegui("genera", "x", "--max-usd", "0.50")
    esegui("definitiva", "x")
    assert len(finto.invii) == 1  # preparare non spende
    esegui("genera", "x-1080p", "--max-usd", "0.50")
    percorso, _, corpo = finto.invii[1]
    assert percorso.endswith("/finalize-draft") and corpo == {"draft_id": "r0"}
    esegui("inserisci", "x-1080p")
    assert (lavoro / "x-1080p/montato.mkv").exists()
    with pytest.raises(ErroreFilm, match="esiste già"):
        esegui("definitiva", "x")


def test_provini_e_ritaglio(giro, mkv):
    _, esegui, lavoro = giro
    esegui("ritaglia", mkv, "--da", "0:00:02", "--durata", 4)
    esegui("provini", mkv, "--da", "0:01", "--a", "0:03")
    assert list(lavoro.glob("estratto-*.mkv")) and list(lavoro.glob("provini-*.jpg"))


def test_modifica_troppo_breve(giro, mkv):
    _, esegui, lavoro = giro
    with pytest.raises(ErroreFilm, match="almeno 3 s .72 frame."):
        esegui("prepara", mkv, "--da", 0, "--a", 60, "--modo", "modifica", "--prompt", "x", "--nome", "y")
    assert not (lavoro / "y").exists()


def test_nome_non_esce_dalla_cartella(giro, mkv):
    _, esegui, _ = giro
    with pytest.raises(ErroreFilm, match="nome"):
        esegui("prepara", mkv, "--da", 0, "--a", 80, "--modo", "inizio", "--prompt", "x", "--nome", "../fuori")


@pytest.mark.parametrize("modo,durata,attesi", [
    ("estremi", 4.05, 4), ("estremi", 4.5, 5), ("estremi", 1.0, 3), ("estremi", 45.0, 44),
    ("inizio", 4.04, 4), ("inizio", 4.2, 5), ("inizio", 45.0, 45)])
def test_secondi_da_chiedere(modo, durata, attesi):
    assert secondi_da_chiedere(modo, durata, 3) == attesi

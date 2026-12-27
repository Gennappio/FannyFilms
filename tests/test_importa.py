import json
import subprocess
import time

import numpy as np
import pytest
from conftest import A as ALT, AREA_H, BANDA, L, N, codifica, decodifica, leggi
from PIL import Image
from starlette.testclient import TestClient

from fannyfilms.ff import ffprobe_json
from fannyfilms.film import Film, ritaglia
from fannyfilms.importa import Importazione, trova_tagli
from fannyfilms.server import crea_app


def importa(percorso, lavoro):
    i = Importazione(percorso, lavoro)
    i.esegui()
    assert i.stato == "pronto", i.errore
    return i, json.loads((i.cartella / "indice.json").read_text())


def numeri(immagini, w, h):
    y = round(BANDA * h / ALT)
    return [leggi(f[y: h - y]) for f in immagini]


def test_copia_ha_gli_stessi_frame(mkv, tmp_path):
    i, d = importa(mkv, tmp_path)
    assert d["frame"] == N and d["miniature"]["passo"] == 24
    assert numeri(decodifica(i.cartella / "copia.mp4", 960, 540), 960, 540) == list(range(N))
    foglio = np.asarray(Image.open(i.cartella / "foglio-00000.jpg"))
    celle = [foglio[k // 10 * 108: k // 10 * 108 + 108, k % 10 * 192: k % 10 * 192 + 192] for k in range(N // 24)]
    assert numeri(celle, 192, 108) == list(range(0, N, 24))
    assert sorted(p.name for p in i.cartella.iterdir()) == ["copia.mp4", "foglio-00000.jpg", "indice.json"]
    # I tempi salvati dall'importazione sono gli stessi che si ottengono decodificando tutto.
    assert np.allclose(Film.apri(mkv, tmp_path / "cache").tempi, Film.apri(mkv, tmp_path / "altra").tempi)


def test_piu_blocchi_si_uniscono_senza_perdere_frame(mkv, tmp_path, monkeypatch):
    monkeypatch.setattr("fannyfilms.importa.LATO_FOGLIO", 2)  # blocchi da 96 frame invece di 2400
    i, d = importa(mkv, tmp_path)
    assert numeri(decodifica(i.cartella / "copia.mp4", 960, 540), 960, 540) == list(range(N))
    audio = ffprobe_json("-select_streams", "a", "-show_streams", i.cartella / "copia.mp4")["streams"][0]
    assert abs(float(audio["duration"]) - 10) < 0.6
    assert len(list(i.cartella.glob("foglio-*.jpg"))) == 3 and d["tagli"] == []


def test_estratto_e_annullamento(mkv, tmp_path):
    _, d = importa(ritaglia(mkv, "3", 4, tmp_path / "e.mkv"), tmp_path)
    assert d["frame"] == len(Film.apri(tmp_path / "e.mkv", tmp_path / "altra").tempi)
    i = Importazione(mkv, tmp_path)
    i.annulla()
    i.esegui()
    assert i.stato == "annullato" and not i.cartella.exists()
    assert not list((tmp_path / "film").glob("*.parziale"))


def test_trova_tagli_su_film_costruito(tmp_path):
    """Inquadrature scure e chiare con un oggetto in movimento: contano solo i cambi di scena."""
    def frame(n):
        scena = sum(n >= t for t in (40, 75, 130))
        img = np.random.default_rng(scena).integers(0, (40, 255, 60, 200)[scena], (9, 16, 3), np.uint8)
        img = img.repeat(40, 0).repeat(40, 1)
        img[100:200, n * 3: n * 3 + 100] = 90
        return img.tobytes()

    codifica(tmp_path / "t.mkv", (frame(n) for n in range(180)), 640, 360, 24, "-c:v", "libx264", "-crf", "16")
    assert importa(tmp_path / "t.mkv", tmp_path)[1]["tagli"] == [40, 75, 130]


def test_tagli_ignora_bordi_e_movimento():
    punteggi = [0.01] * 100
    punteggi[2] = punteggi[50] = punteggi[98] = 0.4
    assert trova_tagli(punteggi) == [50]
    assert trova_tagli([0.2, 0.25] * 50) == []


@pytest.fixture
def client(tmp_path):
    with TestClient(crea_app(tmp_path), base_url="http://127.0.0.1:8765") as c:
        yield c


def test_api(mkv, tmp_path, client):
    (tmp_path / "Mio film.mkv").symlink_to(mkv)
    voce = client.get("/api/film").json()[0]
    assert not voce["importato"]
    id = client.post("/api/importazioni", json={"percorso": voce["percorso"]}).json()["id"]
    i = client.app.state.archivio.importazioni[id]
    for _ in range(300):
        if client.get(f"/api/importazioni/{id}").json()["stato"] != "in corso":
            break
        time.sleep(0.1)
    assert i.stato == "pronto", i.errore
    base = f"/api/film/{id}"
    assert client.get(base).json()["frame"] == N
    assert client.get(base + "/fogli/0.jpg").status_code == 200
    pezzo = client.get(base + "/copia.mp4", headers={"Range": "bytes=0-99"})
    assert pezzo.status_code == 206 and len(pezzo.content) == 100
    for n in (0, 1, 47, 48, 121, N - 1):
        for tipo, w, h in (("miniature", 192, 108), ("originali", L, ALT)):
            (tmp_path / "f.jpg").write_bytes(client.get(f"{base}/{tipo}/{n}.jpg").content)
            assert numeri([np.asarray(Image.open(tmp_path / "f.jpg"))], w, h) == [n]
    assert client.get(f"{base}/miniature/{N}.jpg").status_code == 404


def test_finestra_di_scelta(client, monkeypatch):
    esito = lambda *a: lambda *_, **__: subprocess.CompletedProcess([], *a)  # noqa: E731
    monkeypatch.setattr("fannyfilms.server.subprocess.run", esito(0, "/film/a b.mkv\n", ""))
    assert client.post("/api/scegli").json() == {"percorso": "/film/a b.mkv"}
    monkeypatch.setattr("fannyfilms.server.subprocess.run", esito(1, "", "User canceled. (-128)"))
    assert client.post("/api/scegli").json() == {"percorso": None}
    monkeypatch.setattr("fannyfilms.server.subprocess.run", esito(1, "", "non autorizzato (-1743)"))
    assert "-1743" in client.post("/api/scegli").json()["errore"]


def test_api_rifiuta_altri_siti_e_percorsi(client, tmp_path):
    assert client.get("/api/film", headers={"Host": "cattivo.example"}).status_code == 400
    r = client.post("/api/importazioni", json={"percorso": "/x.mkv"}, headers={"Origin": "https://cattivo.example"})
    assert r.status_code == 403
    assert "errore" in client.post("/api/importazioni", json={"percorso": "/etc/passwd"}).json()
    assert client.get("/api/film/..%2f..%2fcache").status_code == 404
    assert client.get("/api/film/0123456789abcdef").status_code == 404

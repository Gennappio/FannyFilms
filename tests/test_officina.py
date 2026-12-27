"""L'app che genera: prezzi, tetto di spesa, versioni, annullamento, ripresa. Tutto con il finto Higgsfield."""

import json
import shutil
import time

import pytest
from conftest import A as ALT, BANDA, decodifica, leggi
from finto_higgsfield import Finto, video_di_prova
from starlette.testclient import TestClient

from fannyfilms.higgsfield import Higgsfield
from fannyfilms.importa import Importazione
from fannyfilms.server import crea_app

RICHIESTA = {"da": 60, "a": 107, "modo": "inizio", "prompt": "una papera", "modello": "wan3", "risoluzione": "480p"}


class App:
    def __init__(self, radice, mkv, finto):
        self.radice, self.finto, self.lavoro = radice, finto, radice / "lavoro"
        i = Importazione(mkv, self.lavoro)
        i.esegui()
        self.id = i.id
        self.apri()

    def apri(self):
        api = Higgsfield("id", "segreto", base=self.finto.base, attesa=0.01)
        self.client = TestClient(crea_app(self.radice, api), base_url="http://127.0.0.1:8765")
        self.client.__enter__()

    def chiudi(self):
        self.client.__exit__(None, None, None)

    def versioni(self):
        return self.client.get(f"/api/film/{self.id}/versioni").json()

    def genera(self, max_usd="0.147", **altro):
        return self.client.post(f"/api/film/{self.id}/versioni", json=RICHIESTA | {"max_usd": max_usd} | altro)

    def attendi(self, *stati, quante=1):
        for _ in range(400):
            v = self.versioni()["versioni"]
            if len(v) >= quante and all(x["stato"] in stati for x in v):
                return v
            time.sleep(0.03)
        raise AssertionError(v)


@pytest.fixture
def app(mkv_semplice, tmp_path):
    finto = Finto(video_di_prova(tmp_path / "server"))
    a = App(tmp_path, mkv_semplice, finto)
    yield a
    a.chiudi()
    finto.chiudi()


def test_preventivo_dal_piu_economico(app):
    chiedi = lambda **q: app.client.get(f"/api/film/{app.id}/preventivo", params=q).json()  # noqa: E731
    r = chiedi(da=60, a=107, modo="inizio")
    assert [(v["etichetta"], v["risoluzione"], v["costo"]) for v in r["opzioni"]][:3] == [
        ("Wan 3.0", "480p", "0.075"), ("Kling 4.5", "480p", "0.147"), ("Wan 3.0", "720p", "0.150")]
    r = chiedi(da=60, a=95, modo="estremi")
    assert r["opzioni"][0]["accelerazione"] == 1.33 and r["opzioni"][0]["termina_a"] == 107
    r = chiedi(da=60, a=131, modo="modifica")
    assert {v["modello"] for v in r["opzioni"]} == {"omni"} and "almeno 4 s" in r["escluse"][0]["motivo"]
    assert "errore" in chiedi(da=60, a=9999, modo="inizio")
    assert "errore" in chiedi(da="x", a=70, modo="inizio")
    assert app.finto.invii == []


def test_versioni_pronte_e_allineate(app):
    assert app.genera("0.294", quante=2).status_code == 200
    v = app.attendi("pronta", quante=2)
    assert [(x["numero"], x["da"], x["a"], x["addebitata"]) for x in v] == [(1, 60, 107, True), (2, 60, 107, True)]
    assert len(app.finto.invii) == 2 and app.finto.invii[0][1] != app.finto.invii[1][1]
    assert app.versioni()["speso"] == "0.294"
    (app.radice / "v.mp4").write_bytes(app.client.get(f"/api/versioni/{v[0]['nome']}/anteprima.mp4").content)
    frame = decodifica(app.radice / "v.mp4", 960, 540)
    y = round(BANDA * 540 / ALT)
    assert [leggi(f[y: 540 - y]) for f in frame] == [60] * 48
    app.genera("0.147")
    assert [x["numero"] for x in app.attendi("pronta", quante=3)] == [1, 2, 3]


def test_oltre_il_prezzo_mostrato_non_parte_nulla(app):
    app.genera("0.293", quante=2)  # Higgsfield risponde 0.147 l'una: una basterebbe, due no
    v = app.attendi("errore", quante=2)
    assert "oltre il tetto" in v[0]["errore"] and not v[0]["addebitata"]
    assert app.finto.invii == [] and app.versioni()["speso"] == "0"
    app.client.post(f"/api/versioni/{v[0]['nome']}/invia", json={"max_usd": "0.147"})
    app.client.post(f"/api/versioni/{v[1]['nome']}/elimina")
    app.attendi("pronta")
    assert len(app.finto.invii) == 1


def test_annulla_in_coda(app):
    app.finto.in_coda = 10**6
    app.genera()
    v = app.attendi("coda")
    assert v[0]["annullabile"]
    assert "ancora in lavorazione" in app.client.post(f"/api/versioni/{v[0]['nome']}/elimina").json()["errore"]
    assert app.client.post(f"/api/versioni/{v[0]['nome']}/annulla").status_code == 200
    assert "Annullata" in app.attendi("errore")[0]["errore"] and app.versioni()["speso"] == "0"


def test_alla_riapertura_riaggancia_senza_ripagare(app):
    app.finto.in_coda = 10**6
    app.genera()
    app.attendi("coda")
    vecchia = app.client.app.state.archivio.officina
    app.chiudi()
    # Se la vecchia officina continuasse a seguire il lavoro, scriverebbe gli stessi file della nuova.
    assert vecchia.fili and not any(f.is_alive() for f in vecchia.fili)
    app.finto.in_coda = 0
    app.apri()
    app.attendi("pronta")
    assert len(app.finto.invii) == 1


def test_invio_interrotto_non_riparte_da_solo(app):
    """Non si sa se Higgsfield l'ha ricevuto: riprova solo l'utente, con la stessa chiave di idempotenza."""
    app.genera()
    v = app.attendi("pronta")[0]
    scheda = app.lavoro / v["nome"] / "lavoro.json"
    s = json.loads(scheda.read_text())
    for k in ("status_url", "richiesta", "cancel_url"):
        s.pop(k)
    scheda.write_text(json.dumps(s | {"stato": "da_inviare"}))
    (scheda.parent / "generato.mp4").unlink()
    app.chiudi()
    app.apri()
    assert app.versioni()["versioni"][0]["stato"] == "interrotta"
    app.client.post(f"/api/versioni/{v['nome']}/riprendi")
    app.attendi("pronta")
    assert len({chiave for _, chiave, _ in app.finto.invii}) == 1 and len(app.finto.lavori) == 1


def test_elimina_sposta_nel_cestino(app):
    app.genera()
    nome = app.attendi("pronta")[0]["nome"]
    app.client.post(f"/api/versioni/{nome}/elimina")
    assert app.versioni()["versioni"] == [] and (app.lavoro / "cestino" / nome / "generato.mp4").exists()
    app.genera()
    assert app.attendi("pronta")[0]["nome"] != nome


def test_definitiva_dalla_bozza(app):
    app.genera(modello="kling45")
    v = app.attendi("pronta")[0]
    assert v["definitiva"]
    app.client.post(f"/api/versioni/{v['nome']}/definitiva", json={"max_usd": "0.394"})
    due = app.attendi("pronta", quante=2)
    assert due[1]["risoluzione"] == "1080p" and app.finto.invii[1][2] == {"draft_id": "r0"}


def test_senza_credenziali_o_da_altri_siti(mkv_semplice, tmp_path, monkeypatch):
    for k in ("HF_API_KEY_ID", "HF_API_KEY_SECRET"):
        monkeypatch.delenv(k, raising=False)
    i = Importazione(mkv_semplice, tmp_path / "lavoro")
    i.esegui()
    with TestClient(crea_app(tmp_path), base_url="http://127.0.0.1:8765") as c:
        assert c.get(f"/api/film/{i.id}/versioni").json()["credenziali"] is False
        r = c.post(f"/api/film/{i.id}/versioni", json=RICHIESTA | {"max_usd": "1"})
        assert "credenziali" in r.json()["errore"] and not list((tmp_path / "lavoro").glob("*/lavoro.json"))
        for indirizzo in (f"/api/film/{i.id}/versioni", "/api/versioni/x/invia", "/api/versioni/x/elimina"):
            r = c.post(indirizzo, json=RICHIESTA | {"max_usd": "1"}, headers={"Origin": "https://cattivo.example"})
            assert r.status_code == 403
        assert "errore" in c.post("/api/versioni/..%2fcache/elimina").json()


def test_anteprima_mancante_si_rifa_da_sola(app):
    """Le clip generate dai comandi non hanno anteprima: l'app la crea aprendosi."""
    app.genera()
    nome = app.attendi("pronta")[0]["nome"]
    app.chiudi()
    (app.lavoro / nome / "anteprima.mp4").unlink()
    shutil.rmtree(app.lavoro / "cestino", ignore_errors=True)
    app.apri()
    app.attendi("pronta")
    assert len(app.finto.invii) == 1


def esporta(app, nome="nuovo"):
    r = app.client.post(f"/api/film/{app.id}/esporta", json={"nome": nome})
    assert r.status_code == 200, r.json()
    for _ in range(600):
        e = app.versioni()["esportazione"]
        if e["stato"] != "in corso":
            return e
        time.sleep(0.05)
    raise AssertionError(e)


def usa(app, nome):
    return app.client.post(f"/api/film/{app.id}/montaggio", json={"usa": nome}).json()


def test_montaggio_ed_esportazione(app, mkv_semplice):
    app.genera("0.294", quante=2)
    v = app.attendi("pronta", quante=2)
    app.genera(da=150, a=221, modo="modifica", modello="omni", risoluzione="720p", max_usd="0.284")
    v = app.attendi("pronta", quante=3)
    assert "identico all'originale" in app.client.post(f"/api/film/{app.id}/esporta", json={"nome": "x"}).json()["errore"]
    assert usa(app, v[2]["nome"]) == {"tolte": []} and usa(app, v[0]["nome"]) == {"tolte": []}
    assert usa(app, v[1]["nome"]) == {"tolte": [v[0]["nome"]]}  # stesso punto: prende il posto dell'altra
    assert app.versioni()["montaggio"] == [v[1]["nome"], v[2]["nome"]]
    assert "usata nel montaggio" in app.client.post(f"/api/versioni/{v[1]['nome']}/elimina").json()["errore"]
    e = esporta(app)
    assert e["stato"] == "pronta" and e["avanzamento"] == 1, e
    esito = app.client.app.state.archivio.montatore.esportazioni[app.id].esito
    assert esito["ok"] and esito["scarto_tempi_ms"] <= 2
    letti = [leggi(f[BANDA: ALT - BANDA]) for f in decodifica(app.lavoro / "esportati/nuovo.mkv", 640, ALT)]
    assert letti == [*range(60), *[60] * 48, *range(108, 150), *(1023 - n for n in range(150, 222)), *range(222, 240)]
    app.client.post(f"/api/film/{app.id}/montaggio", json={"togli": v[2]["nome"]})
    assert esporta(app)["file"] == "nuovo (2).mkv"
    assert sorted(f.name for f in (app.lavoro / "esportati").iterdir()) == ["nuovo (2).mkv", "nuovo.mkv"]


def test_esportazione_annullata_non_lascia_file(app):
    app.genera()
    usa(app, app.attendi("pronta")[0]["nome"])
    assert "nome" in app.client.post(f"/api/film/{app.id}/esporta", json={"nome": "../fuori"}).json()["errore"]
    assert app.client.post(f"/api/film/{app.id}/esporta", json={"nome": "x"}).json()["stato"] == "in corso"
    app.client.post(f"/api/film/{app.id}/esporta/annulla")
    for _ in range(200):
        if app.versioni()["esportazione"]["stato"] != "in corso":
            break
        time.sleep(0.05)
    assert app.versioni()["esportazione"]["stato"] == "annullata"
    assert list((app.lavoro / "esportati").iterdir()) == []


def test_rifiniture(app):
    app.genera()
    v = app.attendi("pronta")[0]
    assert v["ritocchi"]["colore"] == 100 and v["ritmo_diverso"] is False
    def ritocca(**dati): return app.client.post(f"/api/versioni/{v['nome']}/ritocchi", json=dati)
    assert ritocca(sfuma_inizio=99).status_code == 400
    prima = (app.lavoro / v["nome"] / "anteprima.mp4").read_bytes()
    assert ritocca(sfuma_inizio=6, grana="marcata").status_code == 200
    dopo = app.attendi("pronta")[0]
    assert dopo["marca"] > v["marca"] and dopo["ritocchi"] | {"sfuma_inizio": 6, "grana": "marcata"} == dopo["ritocchi"]
    assert (app.lavoro / v["nome"] / "anteprima.mp4").read_bytes() != prima
    assert len(app.finto.lavori) == 1  # nessuna nuova generazione
    usa(app, v["nome"])
    assert esporta(app)["stato"] == "pronta"
    assert not list((app.lavoro / v["nome"]).glob("toppa*"))


def test_esportazione_completa_a_richiesta(app):
    app.genera()
    usa(app, app.attendi("pronta")[0]["nome"])
    veloce = esporta(app)
    assert veloce["stato"] == "pronta" and not veloce["completa"] and veloce["nota"] is None
    app.client.post(f"/api/film/{app.id}/esporta", json={"nome": "tutto", "completa": True})
    for _ in range(600):
        if (e := app.versioni()["esportazione"])["stato"] != "in corso":
            break
        time.sleep(0.05)
    assert e["stato"] == "pronta" and e["completa"], e


def test_salva_la_clip_generata(app):
    """Il file di Higgsfield così com'è, senza doverlo mettere nel film."""
    app.genera()
    [v] = app.attendi("pronta")
    r = app.client.post(f"/api/film/{app.id}/esporta", json={"nome": "clip", "formato": "originale", "versione": v["nome"]})
    assert r.status_code == 200 and app.versioni()["montaggio"] == []
    for _ in range(200):
        if (e := app.versioni()["esportazione"])["stato"] != "in corso":
            break
        time.sleep(0.05)
    assert e["stato"] == "pronta" and e["file"] == "clip.mp4" and e["versione"] == v["nome"]
    assert (app.lavoro / "esportati/clip.mp4").read_bytes() == (app.lavoro / v["nome"] / "generato.mp4").read_bytes()

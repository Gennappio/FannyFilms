import json
from decimal import Decimal

import pytest
from finto_higgsfield import Finto

from fannyfilms.ff import ErroreFilm
from fannyfilms.higgsfield import Higgsfield, credenziali
from fannyfilms.modelli import IMMAGINE, VIDEO

KLING = IMMAGINE["kling45"]


@pytest.fixture
def servi():
    aperti = []

    def avvia(**kw):
        aperti.append(Finto(lambda corpo, file: b"video", **kw))
        return aperti[-1], Higgsfield("id", "segreto", base=aperti[-1].base, attesa=0.01)

    yield avvia
    for f in aperti:
        f.chiudi()


def test_giro_completo(servi, tmp_path):
    finto, api = servi()
    (tmp_path / "a.png").write_bytes(b"png")
    url = api.carica(tmp_path / "a.png")
    api.genera(KLING, {"image_url": url}, "480p", 3, Decimal(1), tmp_path / "l.json")
    uscita = api.attendi(tmp_path / "l.json", tmp_path / "o.mp4", avviso=lambda _: None)
    assert uscita.read_bytes() == b"video"
    assert json.loads((tmp_path / "l.json").read_text())["stato"] == "completed"
    assert finto.credenziali_fuori_posto == []


def test_oltre_il_tetto_non_invia(servi, tmp_path):
    finto, api = servi(usd="3.50")
    with pytest.raises(ErroreFilm, match="tetto"):
        api.genera(KLING, {}, "480p", 3, Decimal(1), tmp_path / "l.json")
    assert finto.invii == [] and not (tmp_path / "l.json").exists()


def test_risposta_persa_non_paga_due_volte(servi, tmp_path):
    finto, api = servi(guasti=1)
    api.genera(KLING, {}, "480p", 3, Decimal(1), tmp_path / "l.json")
    assert len(finto.invii) == 2 and len(finto.lavori) == 1


@pytest.mark.parametrize("esito,testo", [("nsfw", "moderazione"), ("failed", "failed")])
def test_esiti_negativi(servi, tmp_path, esito, testo):
    _, api = servi(esito=esito)
    api.genera(KLING, {}, "480p", 3, Decimal(1), tmp_path / "l.json")
    with pytest.raises(ErroreFilm, match=testo):
        api.attendi(tmp_path / "l.json", tmp_path / "o.mp4", avviso=lambda _: None)


def test_chiave_errata_non_ritenta(servi):
    finto, _ = servi()
    with pytest.raises(ErroreFilm, match="credenziali"):
        Higgsfield("x", "y", base=finto.base, attesa=0.01).stima(KLING, {}, "480p", 3)


def test_non_manda_la_chiave_ad_altri_host(servi, tmp_path):
    _, api = servi()
    (tmp_path / "l.json").write_text(json.dumps({"status_url": "https://altrove.example/x", "stato": "queued"}))
    with pytest.raises(ErroreFilm, match="host"):
        api.attendi(tmp_path / "l.json", tmp_path / "o.mp4")


def test_listino_e_credenziali(tmp_path, monkeypatch):
    assert KLING.costo("1080p", 5) == Decimal("0.985")
    assert VIDEO["happywanprime"].costo("1080p", 10) == Decimal("4.480")
    monkeypatch.delenv("HF_API_KEY_ID", raising=False)
    monkeypatch.delenv("HF_API_KEY_SECRET", raising=False)
    with pytest.raises(ErroreFilm, match="credenziali"):
        credenziali(tmp_path)
    (tmp_path / ".env").write_text("# nota\nHF_API_KEY_ID=aa\nHF_API_KEY_SECRET='bb'\n")
    assert credenziali(tmp_path) == ("aa", "bb")
    (tmp_path / ".env").write_text("HF_API_KEY_ID=aa:bb\nHF_API_KEY_SECRET=\n")
    assert credenziali(tmp_path) == ("aa", "bb")


DESCRIZIONE = "Rates in USD per video second: 480p: $0.0375; 720p: $0.0750; 1080p: $0.1500."


def test_listino_a_parole(servi, tmp_path):
    """Per molti modelli /estimate risponde con un testo invece che con una cifra."""
    finto, api = servi(descrizione=DESCRIZIONE)
    assert api.stima(IMMAGINE["wan3"], {}, "480p", 2) == Decimal("0.075")
    with pytest.raises(ErroreFilm, match="cambiate"):
        api.genera(KLING, {}, "480p", 3, Decimal(1), tmp_path / "l.json")
    with pytest.raises(ErroreFilm, match="tetto"):
        api.genera(IMMAGINE["wan3"], {}, "720p", 30, Decimal(1), tmp_path / "l.json")
    assert finto.invii == []


def test_omni_arrotonda_e_usa_mode():
    omni = VIDEO["omni"]
    assert omni.costo("720p", 3.128) == omni.costo("720p", 3) < omni.costo("720p", 3.5)
    assert omni.qualita("720p") == {"mode": "std"} and omni.video("u") == {"video_urls": ["u"]}
    assert VIDEO["happywan"].video("u") == {"video_url": "u"}


def test_il_predefinito_e_il_piu_economico():
    for gruppo in (IMMAGINE, VIDEO):
        costi = [m.costo(next(iter(m.tariffe)), 10) for m in gruppo.values()]
        assert costi[0] == min(costi)

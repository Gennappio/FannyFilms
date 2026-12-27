"""Taglia, copia, incolla, importa ed esporta l'audio del film.

In ogni secondo del film di prova si sente una nota diversa, più acuta di quella prima: dalla nota si capisce quale
secondo si sta ascoltando. La seconda lingua ha note sue.
"""

import io
import json
import subprocess
import wave

import numpy as np
import pytest
from conftest import FPS, L, N
from test_formati import apri, clip, ff, numeri, tipi  # noqa: F401 - 'apri' è una fixture

from fannyfilms.audio import _come_dolby, applica, apri_traccia, componi, innesti, istante_nel_film, unisci, verifica_audio
from fannyfilms.ff import ffprobe_json
from fannyfilms.film import Film, tempi_dai_pacchetti

SECONDO = 23.976


def frame(secondi):
    return round(secondi * SECONDO)


def note(percorso, base, rate=48000, canali=2, volume=0.2, secondi=10, anticipo=0.0):
    """Un WAV con la nota base + 100 Hz per ogni secondo passato, dopo quelli di anticipo."""
    t = np.arange(round((secondi + anticipo) * rate)) / rate - anticipo
    dati = volume * np.sin(2 * np.pi * np.cumsum(base + 100 * np.floor(t)) / rate)
    with wave.open(str(percorso), "wb") as w:
        w.setnchannels(canali), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(np.repeat((dati * 32767).astype("<i2")[:, None], canali, 1).tobytes())
    return percorso


def film_con_note(mkv, uscita, *codec, ritardo=0.0, video=("-c:v", "copy")):
    """Lo stesso film con altre tracce audio: 400 Hz e oltre nella prima, 1450 e oltre nella seconda."""
    prima = float(next(x for x in ffprobe_json("-show_streams", mkv)["streams"] if x["codec_type"] == "video")["start_time"])
    a, b = (note(uscita.with_suffix(f".{x}.wav"), x, anticipo=prima) for x in (400, 1450))
    codec = codec or ("-c:a:0", "ac3", "-b:a:0", "448k", "-filter:a:0", "aformat=channel_layouts=5.1(side)", "-c:a:1", "aac")
    ff("-i", mkv, "-itsoffset", ritardo, "-i", a, "-itsoffset", ritardo, "-i", b, "-map", "0:V", "-map", "1:a", "-map", "2:a",
       "-map", "0:s?", "-map_chapters", 0, *video, "-c:s", "copy", *codec, "-metadata:s:a:0", "language=ita",
       "-metadata:s:a:1", "language=eng", "-disposition:a:0", "default", uscita)
    return uscita


def suoni(percorso, traccia=0, zero=None):
    """Tutto l'audio di una traccia in mono, decodificato da ffmpeg; il campione 0 è il primo frame del video."""
    s = ffprobe_json("-show_streams", percorso)["streams"]
    audio = [x for x in s if x["codec_type"] == "audio"][traccia]
    video = next((x for x in s if x["codec_type"] == "video"), None)
    scarto = float(audio.get("start_time", 0)) - (float(video["start_time"]) if video else float(audio.get("start_time", 0)))
    dati = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", percorso, "-map", f"0:a:{traccia}", "-af", "pan=mono|c0=c0",
                                         "-ar", "48000", "-f", "f32le", "-"], check=True, capture_output=True).stdout, np.float32)
    k = round(scarto * 48000)
    return np.concatenate([np.zeros(k, np.float32), dati]) if k >= 0 else dati[-k:]


def nota(dati, secondi, quanto=0.2):
    """La frequenza che si sente di più in quel punto; 0 è silenzio."""
    x = dati[round(secondi * 48000): round((secondi + quanto) * 48000)]
    if np.sqrt((x**2).mean()) < 0.002:
        return 0
    return round(np.argmax(np.abs(np.fft.rfft(x * np.hanning(len(x)), 480000))) / 10)


def ascolta(dati, *istanti):
    return [nota(dati, t) for t in istanti]


def pacchetti(percorso, traccia):
    testo = subprocess.run(["ffmpeg", "-v", "error", "-i", percorso, "-map", f"0:a:{traccia}", "-c", "copy", "-f", "framemd5", "-"],
                           check=True, capture_output=True, text=True).stdout
    return [r.split(",")[-1].strip() for r in testo.splitlines() if not r.startswith("#")]


def fai(app, azione, atteso=200, **dati):
    return app.manda(f"/api/film/{app.id}/audio", atteso, azione=azione, **dati)


@pytest.fixture
def app(apri, mkv, tmp_path):  # noqa: F811
    cartella = tmp_path / "originale"
    cartella.mkdir()
    a = apri(film_con_note(mkv, cartella / "film.mkv"))
    a.file = cartella / "film.mkv"
    return a


# --- nel film esportato -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("formato, codec", [("mkv", ["ac3", "aac"]), ("mp4", ["ac3", "aac"]), ("h264", ["aac", "aac"]),
                                            ("prores", ["pcm_s24le"] * 2)])
def test_taglia_e_incolla_nel_film(app, formato, codec):
    s = fai(app, "taglia", da=frame(2), a=frame(3) - 1)
    assert s["appunti"] == {"da": frame(2), "a": frame(3) - 1} and s["annullabile"] and [m["cosa"] for m in s["modifiche"]] == [None]
    s = fai(app, "incolla", da=frame(6))
    assert s["zone"] == [[frame(2), frame(3)], [frame(6), frame(7)]]
    e = app.esporta(formato)
    assert e["modifiche_audio"] == 2 and e["sostituzioni"] == 0
    file = app.lavoro / "esportati" / e["file"]
    assert numeri(file) == list(range(N))
    assert [c for t, c in tipi(file) if t == "audio"] == codec
    for k, base in enumerate((400, 1450)):
        prima, dopo = suoni(app.file, k), suoni(file, k)
        assert ascolta(prima, 1.4, 2.1, 2.7, 3.4, 6.1, 6.7, 8.4) == [base + x for x in (100, 200, 200, 300, 600, 600, 800)]
        assert ascolta(dopo, 1.4, 2.1, 2.7, 3.4, 6.1, 6.7, 8.4) == [base + 100, 0, 0, base + 300, base + 200, base + 200, base + 800]
        if formato == "mkv":  # si ricomprimono solo i pacchetti toccati
            x, y = pacchetti(app.file, k), pacchetti(file, k)
            durata = 1536 if k == 0 else 1024
            assert len(x) == len(y) and 2 * 48000 / durata <= sum(p != q for p, q in zip(x, y)) <= 2 * 48000 / durata + 20
            n = min(len(prima), len(dopo))
            fuori = np.ones(n, bool)
            for a, b in ((1.9, 3.1), (5.9, 7.1)):
                fuori[round(a * 48000): round(b * 48000)] = False
            assert np.abs(prima[:n] - dopo[:n])[fuori].max() < 5e-4
            # Anche dove i pacchetti nuovi incontrano i vecchi, appena fuori dal taglio, il suono è continuo.
            for t in (2, 3, 6, 7):
                for a, b in ((t - 0.08, t - 0.01), (t + 0.01, t + 0.08)):
                    if not (2 <= a < 3 or 6 <= a < 7):
                        i, j = round(a * 48000), round(b * 48000)
                        assert np.abs(prima[i:j] - dopo[i:j]).max() < 0.02


def test_insieme_alle_sostituzioni(app, tmp_path):
    app.usa(app.spezzone(clip(tmp_path / "c.mp4")), 100, 159)
    app.pronte()
    [v] = app.stato()["versioni"]
    fai(app, "taglia", da=110, a=140)
    for formato in ("mkv", "mp4"):
        e = app.esporta(formato)
        assert not e["completa"] and e["sostituzioni"] == 1
        file = app.lavoro / "esportati" / e["file"]
        assert numeri(file) == [*range(100), *range(500, 560), *range(160, N)]
        assert ascolta(suoni(file), 3.2, 5.0, 6.2) == [700, 0, 1000]
    for formato in ("mkv", "h264"):  # anche lo spezzone da solo si salva con l'audio modificato
        e = app.esporta(formato, versione=v["nome"])
        file = app.lavoro / "esportati" / e["file"]
        inizio = 100 / SECONDO
        assert ascolta(suoni(file), 0.05, 5.0 - inizio, 6.2 - inizio) == [800, 0, 1000]
        assert ascolta(suoni(file, 1), 5.0 - inizio, 6.2 - inizio) == [0, 2050]


@pytest.mark.parametrize("codec", [("libmp3lame", "libopus"), ("flac", "pcm_s16le"), ("dca", "truehd"), ("eac3", "libvorbis")], ids="-".join)
def test_audio_di_ogni_tipo(mkv_semplice, tmp_path, codec):
    """I formati che non si possono ritoccare a pezzi si riscrivono senza perdita."""
    file = film_con_note(mkv_semplice, tmp_path / "film.mkv", *(x for k, c in enumerate(codec) for x in (f"-c:a:{k}", c)), "-strict", -2)
    film = Film.apri(file, tmp_path)
    modifiche = [{"da": frame(4), "a": frame(5) - 1, "cosa": None}]
    toccate = applica(film, modifiche, None, tmp_path / "nuovo.mkv", tmp_path)
    nuovo = Film.apri(tmp_path / "nuovo.mkv", tmp_path)
    esito = verifica_audio(film, nuovo, modifiche, None, toccate)
    assert esito["ok"], esito
    assert [t is None for t in toccate.values()] == [c != "eac3" for c in codec]
    assert [t[1] for t in nuovo.tracce if t[0] == "audio"] == [c if c == "eac3" else "flac" for c in codec]
    for k, base in enumerate((400, 1450)):
        assert ascolta(suoni(nuovo.percorso, k), 3.4, 4.1, 4.7, 5.4) == [base + 300, 0, 0, base + 500]
    assert not list(tmp_path.glob("*.mka")) and not (tmp_path / "base-audio.mkv").exists()


def test_suono_dove_la_traccia_non_c_e(apri, mkv_semplice, tmp_path):  # noqa: F811
    """La traccia comincia al terzo secondo: per mettere un suono prima bisogna riscriverla da capo."""
    app = apri(film_con_note(mkv_semplice, tmp_path / "film.mkv", "-c:a", "ac3", ritardo=3))
    [s] = app.manda("/api/suoni", percorsi=[str(note(tmp_path / "campana.wav", 3000, secondi=1))])
    fai(app, "inserisci", suono=s["id"], da=frame(1))
    dopo = suoni(app.lavoro / "esportati" / app.esporta()["file"])
    assert ascolta(dopo, 0.4, 1.4, 2.4, 3.4, 5.4) == [0, 3000, 0, 400, 600]


def test_volume_dichiarato_dolby(mkv_semplice, tmp_path):
    """I pacchetti nuovi dichiarano lo stesso volume dei vecchi, altrimenti un ricevitore li suonerebbe più forte."""
    for codec, opzioni in (("ac3", ("-dialnorm", -24, "-center_mixlev", 0.5, "-surround_mixlev", 0.707)), ("eac3", ("-dialnorm", -20))):
        file = film_con_note(mkv_semplice, tmp_path / f"{codec}.mkv", "-c:a", codec, "-filter:a", "aformat=channel_layouts=5.1(side)", *opzioni)
        film = Film.apri(file, tmp_path)
        applica(film, [{"da": 50, "a": 80, "cosa": None}], None, tmp_path / "n.mkv", tmp_path)
        grezzo = {}
        for f in (file, tmp_path / "n.mkv"):
            dati = ffprobe_json("-select_streams", "a:0", "-show_data", "-show_packets", f)["packets"]
            grezzo[f] = {str(_come_dolby(codec, bytes.fromhex("".join(r[10:50].replace(" ", "") for r in p["data"].strip().splitlines()[:2]))))
                         for p in dati}
        assert len(grezzo[file]) == 1 and grezzo[file] == grezzo[tmp_path / "n.mkv"]
        assert str(-opzioni[1]) in str(grezzo[file])


def test_la_verifica_si_accorge_degli_errori(mkv_semplice, tmp_path):
    film = Film.apri(film_con_note(mkv_semplice, tmp_path / "film.mkv"), tmp_path)
    giuste, altre = ([{"da": a, "a": a + 30, "cosa": None}] for a in (50, 52))
    toccate = applica(film, giuste, None, tmp_path / "n.mkv", tmp_path)
    nuovo = Film.apri(tmp_path / "n.mkv", tmp_path, tempi=tempi_dai_pacchetti(tmp_path / "n.mkv"))
    assert verifica_audio(film, nuovo, giuste, None, toccate)["ok"]
    assert not verifica_audio(film, nuovo, altre, None, toccate)["ok"]
    assert not verifica_audio(film, nuovo, [], None, toccate)["ok"]
    assert not verifica_audio(film, nuovo, giuste, None, {i: [] for i in toccate})["ok"]
    # Il suono giusto, ma in ritardo di due centesimi.
    ff("-i", tmp_path / "n.mkv", "-itsoffset", 0.02, "-i", tmp_path / "n.mkv", "-map", "0:v", "-map", "1:a", "-map", "0:s", "-c", "copy",
       tmp_path / "tardi.mkv")
    tardi = Film.apri(tmp_path / "tardi.mkv", tmp_path, tempi=tempi_dai_pacchetti(tmp_path / "tardi.mkv"))
    assert not verifica_audio(film, tardi, giuste, None, toccate)["ok"]


# --- comandi ----------------------------------------------------------------------------------------------------------


def sente(app, *istanti):
    """Quello che si ascolta nell'app."""
    r = app.client.get(f"/api/film/{app.id}/audio/ascolto.wav?da=0&a=10")
    with wave.open(io.BytesIO(r.content)) as w:
        dati = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels())[:, 0] / 32768
    assert len(dati) == 480000
    return ascolta(dati, *istanti)


def test_si_incolla_quello_che_si_sentiva_copiando(app):
    fai(app, "taglia", da=frame(2), a=frame(3) - 1)
    fai(app, "copia", da=frame(1), a=frame(4) - 1)  # il secondo in mezzo è muto
    s = fai(app, "togli", modifica=app.client.get(f"/api/film/{app.id}/audio").json()["modifiche"][0]["id"])
    assert s["modifiche"] == [] and sente(app, 1.4, 2.4, 3.4) == [500, 600, 700]
    fai(app, "incolla", da=frame(5))
    assert sente(app, 2.4, 4.4, 5.4, 6.4, 7.4, 8.4) == [600, 800, 500, 0, 700, 1200]
    fai(app, "copia", da=frame(5), a=frame(8) - 1)  # una copia della copia, solo sulla selezione
    s = fai(app, "incolla", da=0, a=frame(1) - 1)
    assert (s["modifiche"][-1]["da"], s["modifiche"][-1]["a"]) == (0, frame(1) - 1)
    assert sente(app, 0.4, 1.4) == [500, 500]
    s = fai(app, "incolla", da=frame(9))  # oltre la fine del film si taglia
    assert s["modifiche"][-1]["a"] == N - 1 and sente(app, 8.4, 9.4) == [1200, 500]


def test_annulla_un_passo_alla_volta(app):
    fai(app, "taglia", da=0, a=20)
    fai(app, "taglia", da=40, a=60)
    fai(app, "togli", modifica=app.client.get(f"/api/film/{app.id}/audio").json()["modifiche"][0]["id"])
    fai(app, "copia", da=0, a=20)  # copiare non cambia il film: non c'è niente da annullare
    assert [len(fai(app, "annulla")["modifiche"]) for _ in range(3)] == [2, 1, 0]
    assert "annullare" in fai(app, "annulla", 400)["errore"]


def test_suoni_importati(app, tmp_path):
    [s] = app.manda("/api/suoni", percorsi=[str(note(tmp_path / "Campana.wav", 3000, rate=44100, canali=1, secondi=1.5))])
    assert (s["nome"], s["secondi"], s["canali"]) == ("Campana", 1.5, "mono")
    r = app.client.post("/api/suoni/carica?nome=Tromba.mp3", content=ff_byte(tmp_path, note(tmp_path / "t.wav", 5000, secondi=1)))
    assert r.status_code == 200 and {x["nome"] for x in app.client.get("/api/suoni").json()} == {"Campana", "Tromba"}
    assert app.client.get(f"/api/suoni/{s['id']}/suono.flac").content[:4] == b"fLaC"
    dopo = fai(app, "inserisci", suono=s["id"], da=frame(4))
    [m] = dopo["modifiche"]
    assert m["cosa"]["nome"] == "Campana" and m["a"] - m["da"] + 1 == 36
    assert sente(app, 3.4, 4.4, 5.1, 5.7) == [700, 3000, 3100, 900]  # finito il suono riprende il film
    fai(app, "insieme", modifica=m["id"], insieme=True)
    dati = suoni(app.lavoro / "esportati" / app.esporta()["file"], 1)
    spettro = np.abs(np.fft.rfft(dati[round(4.2 * 48000): round(4.7 * 48000)]))
    assert {round(k * 2) for k in np.argsort(spettro)[-2:]} == {1850, 3000}  # si sentono tutti e due
    assert "usato" in app.client.delete(f"/api/suoni/{s['id']}").json()["errore"]
    fai(app, "togli", modifica=m["id"])
    assert app.client.delete(f"/api/suoni/{s['id']}").status_code == 200
    assert list(app.lavoro.glob("cestino/suono-*/suono.flac"))
    assert fai(app, "annulla")["modifiche"] == []  # il suono non c'è più: la modifica che lo usava non torna


def ff_byte(cartella, wav):
    ff("-i", wav, cartella / "x.mp3")
    return (cartella / "x.mp3").read_bytes()


def test_forma_d_onda(app):
    r = app.client.get(f"/api/film/{app.id}/audio/onda")
    onda = np.frombuffer(r.content, np.uint8)
    assert len(onda) == N * 8 and onda[100:N * 8 - 100].min() > 60
    fai(app, "taglia", da=100, a=149)
    nuova = np.frombuffer(app.client.get(f"/api/film/{app.id}/audio/onda?da=90&a=160").content, np.uint8)
    assert len(nuova) == 70 * 8 and nuova[82: 58 * 8].max() == 0
    assert np.abs(nuova[:76].astype(int) - onda[90 * 8: 90 * 8 + 76]).max() <= 2


def test_film_importato_con_una_versione_vecchia(app):
    """Allora l'indice non diceva se il film ha l'audio: senza, la forma d'onda non comparirebbe."""
    indice = app.lavoro / "film" / app.id / "indice.json"
    d = json.loads(indice.read_text())
    assert d.pop("audio") is True
    indice.write_text(json.dumps(d))
    assert app.client.get(f"/api/film/{app.id}").json()["audio"] is True


@pytest.mark.parametrize("formato, codec", [("m4a", "aac"), ("mp3", "mp3"), ("wav", "pcm_s24le")])
def test_esporta_solo_l_audio(app, formato, codec):
    fai(app, "taglia", da=frame(4), a=frame(5) - 1)
    for traccia, base in ((1, 400), (2, 1450)):
        e = app.esporta(formato, audio={"traccia": traccia, "da": frame(3), "a": frame(6) - 1})
        file = app.lavoro / "esportati" / e["file"]
        info = ffprobe_json("-show_streams", file)["streams"]
        assert [(s["codec_name"], s["channels"]) for s in info] == [(codec, 6 if traccia == 1 and formato != "mp3" else 2)]
        assert abs(float(info[0]["duration"]) - 3) < 0.06 and e["solo_audio"]
        assert ascolta(suoni(file), 0.4, 1.4, 2.4) == [base + 300, 0, base + 500]


def test_richieste_non_valide(app, apri, mkv_semplice, tmp_path):  # noqa: F811
    assert "copiato" in fai(app, "incolla", 400, da=0)["errore"]
    assert "Intervallo" in fai(app, "taglia", 400, da=5, a=N)["errore"]
    assert "non c'è più" in fai(app, "inserisci", 400, da=0, suono="../../film")["errore"]
    fai(app, "salta", 400)
    (tmp_path / "nota.txt").write_text("ciao")
    assert "audio" in app.manda("/api/suoni", 400, percorsi=[str(tmp_path / "nota.txt")])["errore"]
    assert not list((app.lavoro / "suoni").glob("*.parziale"))
    esporta = f"/api/film/{app.id}/esporta"
    app.manda(esporta, 400, nome="x", formato="mkv", audio={"traccia": 1, "da": 0, "a": 5})
    app.manda(esporta, 400, nome="x", formato="wav", audio={"traccia": 0, "da": 0, "a": 5})
    assert "cambiato nulla" in app.manda(esporta, 400, nome="x", formato="mkv")["errore"]
    assert app.client.post(f"/api/film/{app.id}/audio", json={"azione": "annulla"}, headers={"origin": "http://altro.it"}).status_code == 403
    ff("-i", mkv_semplice, "-map", "0:v", "-c", "copy", tmp_path / "muto.mkv")
    muto = apri(tmp_path / "muto.mkv")
    assert muto.client.get(f"/api/film/{muto.id}/audio").json()["tracce"] == []
    assert "traccia audio" in fai(muto, "taglia", 400, da=0, a=5)["errore"]


def test_intervalli_e_bordi(mkv_semplice, tmp_path):
    assert unisci([(5, 8), (0, 2), (2, 3), (7, 9)]) == [(0, 3), (5, 9)] and unisci([(0, 2), (4, 6)], 2) == [(0, 6)]
    film = Film.apri(film_con_note(mkv_semplice, tmp_path / "film.mkv"), tmp_path)
    t = apri_traccia(film, 1)
    elenco = innesti([{"da": 24, "a": 47, "cosa": None}, {"da": 30, "a": 60, "cosa": {"tipo": "film", "da": 100, "a": 110, "sotto": []}}],
                     t, istante_nel_film(film), None)
    insieme = componi(t, elenco, 40000, 140000)
    pezzi = np.concatenate([componi(t, elenco, x, min(140000, x + 7001)) for x in range(40000, 140000, 7001)], 1)
    assert np.array_equal(insieme, pezzi)  # leggere a pezzi non cambia niente
    assert np.abs(np.diff(insieme[0])).max() < 0.06  # nessuno scatto ai bordi
    assert L and FPS

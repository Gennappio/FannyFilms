"""Formati diversi in ingresso e in uscita, e video dell'utente al posto di un pezzo di film."""

import json
import shutil
import subprocess
import time

import numpy as np
import pytest
from conftest import A as ALT, AREA_H, BANDA, FPS, L, N, codifica, decodifica, disegna, leggi
from starlette.testclient import TestClient

from fannyfilms.ff import ffprobe_json
from fannyfilms.film import Film, frequenza, ritaglia, tempi_dai_pacchetti
from fannyfilms.formati import FORMATI, tracce
from fannyfilms.importa import Importazione
from fannyfilms.montaggio import cambia_contenitore, verifica_contenitore
from fannyfilms.server import crea_app


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def tipi(percorso):
    return [(s["codec_type"], s.get("codec_name")) for s in ffprobe_json("-show_streams", percorso)["streams"]
            if s["codec_type"] != "data"]


def numeri(percorso, w=L, h=ALT):
    y = round(BANDA * h / ALT)
    return [leggi(f[y: h - y]) for f in decodifica(percorso, w, h)]


class App:
    def __init__(self, radice, percorso):
        self.lavoro = radice / "lavoro"
        self.client = TestClient(crea_app(radice), base_url="http://127.0.0.1:8765")
        self.client.__enter__()
        self.id = self.aspetta(self.manda("/api/importazioni", percorso=str(percorso))["id"])
        self.film = self.client.get(f"/api/film/{self.id}").json()

    def manda(self, indirizzo, atteso=200, **dati):
        r = self.client.post(indirizzo, json=dati)
        assert r.status_code == atteso, r.json()
        return r.json()

    def finche(self, leggi_stato, pronto, secondi=60):
        limite = time.monotonic() + secondi
        while not pronto(s := leggi_stato()):
            assert time.monotonic() < limite, s
            time.sleep(0.03)
        return s

    def aspetta(self, id):
        s = self.finche(lambda: self.client.get(f"/api/importazioni/{id}").json(), lambda s: s["stato"] != "in corso")
        assert s["stato"] == "pronto", s
        return id

    def spezzone(self, percorso):
        [id] = self.manda("/api/spezzoni", percorsi=[str(percorso)])["id"]
        elenco = self.finche(lambda: self.client.get("/api/spezzoni").json(), lambda e: all("stato" not in x or x["errore"] for x in e))
        return next(x for x in elenco if x["id"] == id)

    def usa(self, clip, da, a, atteso=200, **altro):
        dati = {"spezzone": clip["id"], "da": da, "a": a, "inizio": 0, "fine": clip["frame"] - 1, "ritmo": "reale", "quadro": "riempi"}
        return self.manda(f"/api/film/{self.id}/spezzone", atteso, **(dati | altro))

    def stato(self):
        return self.client.get(f"/api/film/{self.id}/versioni").json()

    def pronte(self):
        return self.finche(self.stato, lambda s: all(v["stato"] in ("pronta", "errore") for v in s["versioni"]))["versioni"]

    def esporta(self, formato="mkv", **altro):
        self.manda(f"/api/film/{self.id}/esporta", nome="nuovo", formato=formato, **altro)
        e = self.finche(lambda: self.stato()["esportazione"], lambda e: e["stato"] != "in corso", 90)
        assert e["stato"] == "pronta", e
        return e


@pytest.fixture
def apri(tmp_path):
    aperte = []

    def nuova(percorso):
        aperte.append(App(tmp_path, percorso))
        return aperte[-1]
    yield nuova
    for a in aperte:
        a.client.__exit__(None, None, None)


def clip(percorso, quanti=60, fps=FPS, base=500, w=L, h=AREA_H, *args):
    codifica(percorso, (disegna(base + i, w, h, (60, 40, 160)).tobytes() for i in range(quanti)), w, h, fps,
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "12",
             "-colorspace", "bt709", *args)
    return percorso


# --- esportazione ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("formato, video, audio, sottotitoli", [
    ("mkv", None, ["ac3", "aac"], "subrip"), ("mp4", None, ["ac3", "aac"], "mov_text"),
    ("h264", "h264", ["aac", "aac"], "mov_text"), ("prores", "prores", ["pcm_s24le"] * 2, "mov_text")])
def test_esporta_in_ogni_formato(apri, mkv, tmp_path, formato, video, audio, sottotitoli):
    app = apri(mkv)
    app.usa(app.spezzone(clip(tmp_path / "c.mp4")), 100, 159)
    app.pronte()
    e = app.esporta(formato)
    file = app.lavoro / "esportati" / e["file"]
    originale = Film.apri(mkv, tmp_path / "x").codec
    attese = [("video", video or originale), *(("audio", a) for a in audio), ("subtitle", sottotitoli)]
    assert [t for t in tipi(file) if t[0] != "attachment"] == attese
    assert e["completa"] == FORMATI[formato].ricodifica
    assert numeri(file) == [*range(100), *range(500, 560), *range(160, N)]
    info = ffprobe_json("-show_streams", "-show_chapters", file)
    assert [c["tags"]["title"] for c in info["chapters"]] == ["Uno", "Due"]
    assert [s["tags"]["language"] for s in info["streams"] if s["codec_type"] == "audio"] == ["ita", "eng"]
    if formato != "mkv":
        pts = ffprobe_json("-select_streams", "V:0", "-show_entries", "packet=pts", file)["packets"]
        assert {b - a for a, b in zip(sorted(p["pts"] for p in pts), sorted(p["pts"] for p in pts)[1:])} == {1001}
        # Video e audio restano sfasati quanto nell'originale (in un caso il video parte mezzo secondo dopo).
        def ritardo(f):
            s = ffprobe_json("-show_streams", f)["streams"]
            return float(s[0]["start_time"]) - float(next(x for x in s if x["codec_type"] == "audio")["start_time"])
        assert abs(ritardo(file) - ritardo(mkv)) < 0.03
    assert not list(app.lavoro.glob(".lavorazione-*")) and len(list((app.lavoro / "esportati").iterdir())) == 1


def test_senza_sostituzioni_cambia_solo_formato(apri, mkv_semplice, tmp_path):
    app = apri(mkv_semplice)
    assert "identico" in app.manda(f"/api/film/{app.id}/esporta", 400, nome="x", formato="mkv")["errore"]
    fuori = tmp_path / "Mia cartella"
    assert "cartella" in app.manda(f"/api/film/{app.id}/esporta", 400, nome="x", formato="mp4", cartella=str(fuori))["errore"]
    fuori.mkdir()
    e = app.esporta("mp4", cartella=str(fuori))
    assert e["cartella"] == str(fuori) and not e["completa"] and e["sostituzioni"] == 0
    assert numeri(fuori / "nuovo.mp4") == list(range(N)) and [f.name for f in fuori.iterdir()] == ["nuovo.mp4"]
    assert app.esporta("mp4", cartella=str(fuori))["file"] == "nuovo (2).mp4"
    assert "sconosciuto" in app.manda(f"/api/film/{app.id}/esporta", 400, nome="x", formato="gif")["errore"]


@pytest.mark.parametrize("formato", ["mkv", "mp4", "h264", "prores"])
@pytest.mark.parametrize("caso", ["estratto", "buco"])
def test_estratto_e_buco(apri, mkv, tmp_path, formato, caso):
    """Un estratto ha un capitolo che comincia prima del primo frame, e in coda possono mancare dei frame: non deve
    bastare a ricodificare tutto, e chi viene dopo il buco deve restare al suo posto."""
    film = tmp_path / "e.mkv"
    if caso == "estratto":
        ritaglia(mkv, "3", 6, film)
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-i", mkv, "-map", "0:v:0", "-map", "0:a:0", "-vf",
                        "select='not(between(n,150,152))'", "-fps_mode", "passthrough", "-enc_time_base", "demux",
                        "-c:v", "libx264", "-crf", "12", "-c:a", "copy", film], check=True)
    app = apri(film)
    prima, istanti = numeri(film), tempi_dai_pacchetti(film)
    assert (max(y - x for x, y in zip(istanti, istanti[1:])) > 0.15) == (caso == "buco")
    app.usa(app.spezzone(clip(tmp_path / "c.mp4", 20)), 70, 89)
    app.pronte()
    e = app.esporta(formato)
    assert e["completa"] == (formato in ("h264", "prores")) and e["nota"] is None
    nuovo = app.lavoro / "esportati" / e["file"]
    assert numeri(nuovo) == [*prima[:70], *range(500, 520), *prima[90:]]
    dopo = tempi_dai_pacchetti(nuovo)
    assert max(abs((x - istanti[0]) - (y - dopo[0])) for x, y in zip(istanti, dopo, strict=True)) < 0.002


@pytest.mark.parametrize("canali, disposizione", [("mono", "mono"), ("stereo", "stereo"), ("5.1(side)", "5.1"), ("7.1", "5.1")])
def test_audio_e_sottotitoli_leggibili_dal_mac(apri, mkv, tmp_path, canali, disposizione):
    """macOS ignora l'AAC con canali disposti in modo non standard (il file sarebbe muto) e i sottotitoli senza 'tx3g'."""
    film, srt = tmp_path / "e.mkv", tmp_path / "s.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nCiao\n")
    subprocess.run(["ffmpeg", "-v", "error", "-i", mkv, "-f", "lavfi", "-i", "sine=440:r=48000", "-i", srt, "-map", "0:v:0",
                    "-map", "1:a", "-map", "2:s", "-c:v", "copy", "-c:a", "flac", "-af", f"aformat=channel_layouts={canali}",
                    "-c:s", "srt", "-t", "5", film], check=True)
    app = apri(film)
    for formato, codec in (("h264", "aac"), ("prores", "pcm_s24le")):
        nuovo = app.lavoro / "esportati" / app.esporta(formato)["file"]
        _, audio, testo = [s for s in ffprobe_json("-show_streams", nuovo)["streams"] if s["codec_type"] != "data"]
        assert (audio["codec_name"], testo["codec_name"], testo["codec_tag_string"]) == (codec, "mov_text", "tx3g")
        if formato == "h264":
            assert audio["channel_layout"] == disposizione


def test_i_formati_dicono_cosa_resta_fuori(apri, mkv_semplice):
    f = Film.apri(mkv_semplice, mkv_semplice.parent / "x")
    immagini = [*f.tracce, ("subtitle", "hdmv_pgs_subtitle", "eng", 0)]
    finto = Film(**{k: getattr(f, k) for k in f.__dataclass_fields__} | {"tracce": tuple(immagini)})
    assert tracce(finto)[1] == [] and tracce(finto, FORMATI["mp4"])[1] == ["sottotitoli a immagini (eng)"]
    app = apri(mkv_semplice)
    d = app.client.get(f"/api/film/{app.id}/formati").json()
    assert [x["nome"] for x in d["formati"]] == ["mkv", "mp4", "h264", "prores"] and d["mkv"]
    assert d["formati"][3]["peso"] > d["formati"][0]["peso"]


def test_la_verifica_del_contenitore_si_accorge_dei_danni(mkv_semplice, tmp_path):
    film = Film.apri(mkv_semplice, tmp_path)
    voci = cambia_contenitore(film, tmp_path / "a.mp4", FORMATI["mp4"])
    assert verifica_contenitore(film, Film.apri(tmp_path / "a.mp4", tmp_path), voci)["ok"]
    dati = bytearray((tmp_path / "a.mp4").read_bytes())
    dati[len(dati) // 2] ^= 0xFF
    (tmp_path / "b.mp4").write_bytes(dati)
    assert not verifica_contenitore(film, Film.apri(tmp_path / "b.mp4", tmp_path, tempi=film.tempi), voci)["ok"]
    ff("-i", tmp_path / "a.mp4", "-map", "0:v", "-map", "0:a:1", "-c", "copy", tmp_path / "c.mp4")
    assert not verifica_contenitore(film, Film.apri(tmp_path / "c.mp4", tmp_path), voci)["tracce_uguali"]


# --- importazione ------------------------------------------------------------------------------------------------------

SORGENTI = {
    "mp4": (["-c:v", "copy", "-c:a", "aac", "-c:s", "mov_text"], "f.mp4", None),
    "mp4-hevc": (["-c:v", "libx265", "-x265-params", "log-level=error", "-tag:v", "hvc1", "-c:a", "ac3", "-sn"], "f.mp4", None),
    "mov-prores": (["-c:v", "prores_ks", "-c:a", "pcm_s16le", "-sn"], "f.mov", None),
    "ts": (["-c:v", "copy", "-c:a", "aac", "-sn"], "f.ts", "contenitore"),
    "m2ts": (["-c:v", "copy", "-c:a", "ac3", "-sn"], "f.m2ts", "contenitore"),
    "avi": (["-c:v", "mpeg4", "-q:v", "2", "-c:a", "mp3", "-sn"], "f.avi", "formato vecchio"),
    "wmv": (["-c:v", "wmv2", "-b:v", "8M", "-c:a", "wmav2", "-sn"], "f.wmv", "formato vecchio"),
    "webm": (["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "6M", "-c:a", "libopus", "-sn"], "f.webm", None),
    "mpg": (["-c:v", "mpeg2video", "-q:v", "2", "-c:a", "mp2", "-sn"], "f.mpg", "formato vecchio"),
    "flv": (["-c:v", "copy", "-c:a", "aac", "-map", "-0:a:1", "-sn"], "f.flv", "contenitore"),
}


@pytest.mark.parametrize("tipo", SORGENTI)
def test_importa_modifica_ed_esporta(apri, mkv_semplice, tmp_path, tipo):
    """Dal file di partenza al film modificato, nel formato originale e in MP4."""
    args, nome, motivo = SORGENTI[tipo]
    ff("-i", mkv_semplice, "-map", "0:v", "-map", "0:a", "-map", "0:s?", *args, tmp_path / nome)
    prima = (tmp_path / nome).read_bytes()
    app = apri(tmp_path / nome)
    assert app.film["nome"] == "f" and app.film["fps"] == [24000, 1001]
    assert (motivo in app.film["convertito"]) if motivo else "convertito" not in app.film
    assert [f["percorso"] for f in app.client.get("/api/film").json()] == [str(tmp_path / nome)]
    base = numeri(app.lavoro / "film" / app.id / "copia.mp4", 960, 540)
    # Un AVI con l'audio che parte prima ha posti vuoti all'inizio: lì si ripete il primo frame, per non sfasare.
    assert base[base.count(0) - 1:] == list(range(N)) and base.count(0) <= (3 if tipo == "avi" else 1)
    app.usa(app.spezzone(clip(tmp_path / "c.mp4")), 100, 159)
    app.pronte()
    for formato in ("mkv", "mp4"):
        e = app.esporta(formato)
        assert numeri(app.lavoro / "esportati" / e["file"]) == [*base[:100], *range(500, 560), *base[160:]]
        assert any(t[0] == "audio" for t in tipi(app.lavoro / "esportati" / e["file"]))
    assert (tmp_path / nome).read_bytes() == prima


def importa(percorso, lavoro, raccolta="film"):
    i = Importazione(percorso, lavoro, raccolta)
    i.esegui()
    assert i.stato == "pronto", i.errore
    return json.loads((i.cartella / "indice.json").read_text())


def test_interlacciato(tmp_path):
    ff("-f", "lavfi", "-i", "testsrc2=s=720x576:r=50:d=2", "-vf", "tinterlace=interleave_top,setfield=tff", "-c:v", "libx264",
       "-flags", "+ildct+ilme", "-x264-params", "tff=1", "-pix_fmt", "yuv420p", tmp_path / "i.mkv")
    d = importa(tmp_path / "i.mkv", tmp_path / "lavoro")
    assert d["convertito"] == "è interlacciato" and d["fps"] == [25, 1] and d["frame"] == 50


@pytest.mark.parametrize("curva", ["smpte2084", "arib-std-b67"])
def test_hdr(tmp_path, curva):
    """Un'immagine normale portata in HDR deve tornare quasi uguale."""
    luce = lambda f, *a: decodifica(f, 320, 180, *a).mean(axis=(0, 1, 2))  # noqa: E731
    clip(tmp_path / "sdr.mkv", 24, 24, 500, 320, 180, "-color_primaries", "bt709", "-color_trc", "bt709")
    ff("-i", tmp_path / "sdr.mkv", "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709,"
       "zscale=t=linear:npl=203,format=gbrpf32le,"
       f"zscale=p=2020:t={curva}:m=2020_ncl:r=tv:npl=203,format=yuv420p10le", "-c:v", "libx265", "-crf", 8, "-x265-params",
       "log-level=error", "-colorspace", "bt2020nc", "-color_primaries", "bt2020", "-color_trc", curva, tmp_path / "hdr.mp4")
    d = importa(tmp_path / "hdr.mp4", tmp_path / "lavoro")
    assert d["convertito"] == "è in HDR"
    v = ffprobe_json("-show_streams", d["percorso"])["streams"][0]
    assert v["color_transfer"] == v["color_space"] == v["color_primaries"] == "bt709" and v["pix_fmt"] == "yuv420p10le"
    assert np.abs(luce(d["percorso"]) - luce(tmp_path / "sdr.mkv")).max() < 12


def test_ruotato_e_a_frequenza_variabile(tmp_path):
    """Un video di telefono: girato in verticale, con i frame a distanze irregolari."""
    clip(tmp_path / "a.mp4", 90, 30, 0, 320, 180)
    ff("-display_rotation", "90", "-i", tmp_path / "a.mp4", "-c", "copy", tmp_path / "r.mp4")
    d = importa(tmp_path / "r.mp4", tmp_path / "lavoro", "spezzoni")
    assert (d["larghezza"], d["altezza"], d["frame"]) == (180, 320, 90) and "convertito" not in d
    ff("-i", tmp_path / "a.mp4", "-vf", "setpts='(N/30+0.012*mod(N,3))/TB'", "-fps_mode", "passthrough", "-enc_time_base", "1/1000",
       tmp_path / "v.mp4")
    d = importa(tmp_path / "v.mp4", tmp_path / "lavoro")
    assert d["convertito"] == "ha una frequenza variabile" and d["fps"] == [30, 1] and abs(d["frame"] - 90) <= 2


def test_non_e_un_video(tmp_path):
    (tmp_path / "x.mp4").write_text("ciao")
    i = Importazione(tmp_path / "x.mp4", tmp_path / "lavoro")
    i.esegui()
    assert i.stato == "errore" and "Non riesco a leggere" in i.errore


def test_frequenza_vicina_a_una_standard():
    leggi_fps = lambda x: str(frequenza({"avg_frame_rate": x}))  # noqa: E731
    assert leggi_fps("57760/2409") == "24000/1001" and leggi_fps("24/1") == "24" and leggi_fps("2997/100") == "30000/1001"
    assert leggi_fps("17/1") == "17" and str(frequenza({"avg_frame_rate": "0/0", "r_frame_rate": "25/1"})) == "25"


# --- spezzoni dell'utente ----------------------------------------------------------------------------------------------


def nel_film(app):
    e = app.esporta()
    return numeri(app.lavoro / "esportati" / e["file"])


def test_parte_di_uno_spezzone(apri, mkv, tmp_path):
    app = apri(mkv)
    c = app.spezzone(clip(tmp_path / "Mia clip.mp4", 120))
    assert c["nome"] == "Mia clip" and c["frame"] == 120
    app.usa(c, 60, 89, inizio=37)
    [v] = app.pronte()
    assert (v["da"], v["a"], v["inizio"], v["fine"], v["prompt"]) == (60, 89, 37, 66, "Mia clip")
    assert v["ritocchi"]["colore"] == 0 and v["ritocchi"]["grana"] == "nessuna" and not v["ritmo_diverso"]
    assert app.stato()["montaggio"] == [v["nome"]] and app.stato()["speso"] == "0"
    assert nel_film(app) == [*range(60), *range(537, 567), *range(90, N)]
    # Le rifiniture valgono anche qui.
    app.manda(f"/api/versioni/{v['nome']}/ritocchi", colore=100, sfuma_inizio=4)
    assert app.pronte()[0]["ritocchi"]["sfuma_inizio"] == 4


def test_spezzone_piu_corto_della_selezione(apri, mkv_semplice, tmp_path):
    app = apri(mkv_semplice)
    c = app.spezzone(clip(tmp_path / "c.mp4", 40))
    app.usa(c, 60, 159, inizio=10)
    assert [(v["da"], v["a"]) for v in app.pronte()] == [(60, 89)]
    app.usa(c, 150, 209, inizio=10, fine=39, ritmo="adatta")  # la metà dei frame: va al rallentatore
    v = app.pronte()[-1]
    assert (v["da"], v["a"], v["ritmo_diverso"]) == (150, 209, True)
    letti = nel_film(app)
    assert letti[:60] + letti[90:150] + letti[210:] == [*range(60), *range(90, 150), *range(210, N)]
    assert letti[60:90] == [*range(510, 540)]
    assert letti[150] == 510 and letti[209] == 539 and letti[150:210] == sorted(letti[150:210])


def test_spezzone_di_altra_frequenza(apri, mkv_semplice, tmp_path):
    app = apri(mkv_semplice)
    app.usa(app.spezzone(clip(tmp_path / "c.mp4", 90, 30)), 100, 147)  # 48 frame a 23,976 sono 2 s: 60 frame a 30
    letti = nel_film(app)[100:148]
    assert letti[0] == 500 and abs(letti[-1] - 559) <= 1 and letti == sorted(set(letti))


def test_inquadratura_intera_o_riempita(apri, mkv_semplice, tmp_path):
    """Un video verticale: riempiendo si tagliano sopra e sotto, intero ha le bande ai lati."""
    app = apri(mkv_semplice)
    codifica(tmp_path / "v.mp4", (np.full((640, 360, 3), (200, 60, 60), np.uint8).tobytes() for _ in range(30)), 360, 640, 24,
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", "-colorspace", "bt709")
    c = app.spezzone(tmp_path / "v.mp4")
    app.usa(c, 20, 39)
    app.usa(c, 60, 79, quadro="intero")
    app.pronte()
    e = app.esporta()
    rosso = decodifica(app.lavoro / "esportati" / e["file"], L, ALT)[..., 0]
    assert rosso[30, ALT // 2].min() > 150 and rosso[30, 10].max() < 30  # riempie l'area senza toccare le bande del film
    assert rosso[70, 5].max() > 150  # intero: usa anche lo spazio delle bande nere
    pieni = np.flatnonzero(rosso[70, ALT // 2] > 100)
    assert abs(len(pieni) - ALT * 360 / 640) <= 4 and abs(pieni.mean() - L / 2) < 3
    assert numeri(app.lavoro / "esportati" / e["file"])[40:60] == [*range(40, 60)]


def test_trascinato_eliminato_e_in_uso(apri, mkv_semplice, tmp_path):
    app = apri(mkv_semplice)
    dati = clip(tmp_path / "c.mp4").read_bytes()
    assert "non sembra" in app.client.post("/api/spezzoni/carica?nome=x.txt", content=b"ciao").json()["errore"]
    app.client.post("/api/spezzoni/carica?nome=..%2FMia%20clip.mp4", content=dati).raise_for_status()
    [c] = app.finche(lambda: app.client.get("/api/spezzoni").json(), lambda e: "frame" in e[0])
    assert c["nome"] == "Mia clip" and list((app.lavoro / "arrivi").iterdir()) == []
    assert app.client.get(f"/api/spezzoni/{c['id']}/copia.mp4").status_code == 200
    assert app.client.get(f"/api/spezzoni/{c['id']}/fogli/0.jpg").status_code == 200
    nome = app.usa(c, 100, 120)["nome"]
    app.pronte()
    assert "usato" in app.client.delete(f"/api/spezzoni/{c['id']}").json()["errore"]
    app.manda(f"/api/film/{app.id}/montaggio", togli=nome)
    app.manda(f"/api/versioni/{nome}/elimina")
    assert app.client.delete(f"/api/spezzoni/{c['id']}").status_code == 200
    assert app.client.get("/api/spezzoni").json() == [] and len(list((app.lavoro / "cestino").glob("*/Mia clip.mp4"))) == 1
    (tmp_path / "rotto.mp4").write_text("ciao")
    app.manda("/api/spezzoni", percorsi=[str(tmp_path / "rotto.mp4")])
    [r] = app.finche(lambda: app.client.get("/api/spezzoni").json(), lambda e: e[0]["stato"] == "errore")
    assert "Non riesco a leggere" in r["errore"] and app.client.delete(f"/api/spezzoni/{r['id']}").status_code == 200
    assert app.client.get("/api/spezzoni").json() == []


def test_richieste_non_valide(apri, mkv_semplice, tmp_path):
    app = apri(mkv_semplice)
    c = app.spezzone(clip(tmp_path / "c.mp4", 30))
    for altro in ({"inizio": 40}, {"ritmo": "x"}, {"quadro": "x"}, {"spezzone": "../film"}, {"da": 5, "a": 2}, {"a": N},
                  {"inizio": 29, "ritmo": "adatta"}):
        app.usa(c, **({"da": 10, "a": 20} | altro), atteso=400)
    assert app.stato()["versioni"] == [] and app.stato()["montaggio"] == []
    for indirizzo in (f"/api/film/{app.id}/spezzone", "/api/spezzoni", "/api/spezzoni/carica?nome=x.mp4"):
        assert app.client.post(indirizzo, json={}, headers={"Origin": "https://cattivo.example"}).status_code == 403
    shutil.rmtree(app.lavoro / "spezzoni")
    assert "importalo di nuovo" in app.usa(c, 10, 20, atteso=400)["errore"]


# --- un solo spezzone --------------------------------------------------------------------------------------------------


def suono(percorso, traccia, da=0.0, durata=None):
    """Campioni mono a 8 kHz di una traccia audio."""
    grezzo = subprocess.run(["ffmpeg", "-v", "error", "-i", percorso, "-map", f"0:a:{traccia}", "-af",
                             f"aresample=8000:async=1:first_pts=0,atrim=start={da}" + (f":duration={durata}" if durata else ""),
                             "-ac", "1", "-f", "s16le", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(grezzo, np.int16).astype(float)


def sfasamento(x, y):
    """Di quanti secondi y è in ritardo su x. Il suono di prova cambia nota di continuo, quindi il punto è uno solo."""
    n, margine = min(len(x), len(y)), 800
    assert n > 2 * 8000
    centro = x[margine: n - margine]
    somiglianze = [np.corrcoef(centro, y[k: k + len(centro)])[0, 1] for k in range(2 * margine)]
    assert max(somiglianze) > 0.9, max(somiglianze)
    return (int(np.argmax(somiglianze)) - margine) / 8000


@pytest.mark.parametrize("formato, video, audio", [("mkv", None, ["ac3", "aac"]), ("mp4", None, ["ac3", "aac"]),
                                                   ("h264", "h264", ["aac", "aac"]), ("prores", "prores", ["pcm_s24le"] * 2)])
def test_salva_un_solo_spezzone(apri, mkv, tmp_path, formato, video, audio):
    """Il pezzo com'è nel film, con l'audio di quel punto. Vale anche per una versione tolta dal montaggio."""
    # Un suono che cambia nota di continuo: se l'audio fosse preso da un altro punto, si vedrebbe.
    film = tmp_path / "suoni.mkv"
    ff("-i", mkv, "-f", "lavfi", "-t", 10, "-i", "aevalsrc='0.5*sin(2*PI*(200+100*t)*t)':s=48000", "-map", "0:v", "-map", "1:a",
       "-map", "1:a", "-map", "0:s", "-c:v", "copy", "-c:a:0", "ac3", "-c:a:1", "aac", "-c:s", "copy",
       "-metadata:s:a:0", "language=ita", "-metadata:s:a:1", "language=eng", film)
    app = apri(film)
    app.usa(app.spezzone(clip(tmp_path / "c.mp4")), 100, 159)
    [v] = app.pronte()
    app.manda(f"/api/film/{app.id}/montaggio", togli=v["nome"])
    e = app.esporta(formato, versione=v["nome"])
    assert e["versione"] == v["nome"] and e["avanzamento"] == 1
    file, f = app.lavoro / "esportati" / e["file"], Film.apri(film, tmp_path / "x")
    assert tipi(file) == [("video", video or f.codec), *(("audio", a) for a in audio)]
    assert numeri(file) == [*range(500, 560)]
    info = ffprobe_json("-show_streams", "-show_chapters", "-show_format", file)
    assert not info["chapters"] and abs(float(info["format"]["duration"]) - 60 / float(f.fps)) < 0.06
    assert [s["tags"]["language"] for s in info["streams"] if s["codec_type"] == "audio"] == ["ita", "eng"]
    da = f.tempi[100] - f.inizio_contenitore
    for k in range(2):
        ritardo = sfasamento(suono(film, k, da + 0.1, 2.2), suono(file, k, 0.1, 2.2))
        assert abs(ritardo) < 0.012
    assert app.stato()["montaggio"] == [] and not list(app.lavoro.glob(".lavorazione-*"))


def test_spezzone_da_salvare_non_valido(apri, mkv_semplice, tmp_path):
    app = apri(mkv_semplice)
    app.usa(app.spezzone(clip(tmp_path / "c.mp4")), 100, 159)
    [v] = app.pronte()
    esporta = lambda **d: app.manda(f"/api/film/{app.id}/esporta", 400, nome="x", **d)["errore"]  # noqa: E731
    assert "non trovato" in esporta(versione="../film") and "sconosciuto" in esporta(formato="originale")
    assert "sconosciuto" in esporta(formato="originale", versione=v["nome"])  # è un video dell'utente: l'originale ce l'ha già

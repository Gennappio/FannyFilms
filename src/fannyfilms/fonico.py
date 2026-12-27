"""Le modifiche all'audio di ogni film, gli appunti, i suoni importati, e l'ascolto mentre si lavora."""

import hashlib
import io
import json
import math
import shutil
import subprocess
import threading
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np

from .audio import Traccia, componi, innesti, unisci
from .ff import ErroreFilm, ffmpeg, ffprobe_json
from .film import Film, impronta

ESTENSIONI_AUDIO = {".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".flac", ".ogg", ".oga", ".opus", ".wma", ".ac3", ".eac3",
                    ".dts", ".mka", ".caf", ".m4b", ".mp2", ".amr"}
PER_FRAME = 8  # valori della forma d'onda per ogni frame
RICORDATE = 50  # quante volte si può annullare


class Fonico:
    def __init__(self, lavoro: Path):
        self.lavoro, self.cartella, self.raccolta = lavoro, lavoro / "audio", lavoro / "suoni"
        self.blocco, self.aperte, self.chiave = threading.RLock(), {}, threading.Lock()
        self.onde: dict[str, threading.Lock] = {}

    # --- modifiche ----------------------------------------------------------------------------------------------------

    def _leggi(self, id: str) -> dict:
        file = self.cartella / f"{id}.json"
        dati = json.loads(file.read_text()) if file.exists() else {}
        return {"modifiche": [], "appunti": None, "storia": []} | dati

    def _scrivi(self, id: str, dati: dict):
        self.cartella.mkdir(parents=True, exist_ok=True)
        tmp = self.cartella / f"{id}.tmp"
        tmp.write_text(json.dumps(dati, ensure_ascii=False))
        tmp.replace(self.cartella / f"{id}.json")

    def modifiche(self, id: str) -> list[dict]:
        return self._leggi(id)["modifiche"]

    def agisci(self, id: str, film: Film, dati: dict) -> dict:
        """Taglia, copia, incolla e simili. Restituisce la situazione aggiornata."""
        if not any(t[0] == "audio" for t in film.tracce):
            raise ErroreFilm("Questo film non ha una traccia audio.")
        azione, ultimo = str(dati["azione"]), len(film.tempi) - 1
        with self.blocco:
            ora = self._leggi(id)
            prima = ora["modifiche"]
            nuove = list(prima)
            if azione in ("taglia", "copia"):
                da, a = int(dati["da"]), int(dati["a"])
                film.controlla_intervallo(da, a)
                ora["appunti"] = {"da": da, "a": a, "sotto": [m for m in prima if m["da"] <= a and m["a"] >= da]}
                if azione == "taglia":
                    nuove.append(self._nuova(da, a, None))
            elif azione in ("incolla", "inserisci"):
                da = int(dati["da"])
                film.controlla_intervallo(da, da)
                if azione == "incolla":
                    if not ora["appunti"]:
                        raise ErroreFilm("Non hai ancora copiato nulla.")
                    cosa = {"tipo": "film", **ora["appunti"]}
                    frame = cosa["a"] - cosa["da"] + 1
                else:
                    suono = self.suono(str(dati["suono"]))
                    cosa = {"tipo": "suono", "id": suono["id"], "nome": suono["nome"], "secondi": suono["secondi"]}
                    frame = max(1, math.ceil(suono["secondi"] * float(film.fps) - 1e-3))
                fine = min(ultimo, da + frame - 1, int(dati["a"]) if dati.get("a") is not None else ultimo)
                film.controlla_intervallo(da, fine)
                nuove.append(self._nuova(da, fine, cosa))
            elif azione == "insieme":
                if not any(m["id"] == dati["modifica"] and m["cosa"] for m in prima):
                    raise ErroreFilm("Questa modifica non c'è più.")
                nuove = [m | {"insieme": bool(dati["insieme"])} if m["id"] == dati["modifica"] else m for m in prima]
            elif azione == "togli":
                nuove = [m for m in prima if m["id"] != dati["modifica"]]
            elif azione == "annulla":
                if not ora["storia"]:
                    raise ErroreFilm("Non c'è niente da annullare.")
                # Nel frattempo un suono può essere stato eliminato: quello che lo usava non può tornare.
                ora["modifiche"] = [m for m in ora["storia"].pop() if all(self._cartella(s).exists() for s in _suoni([m]))]
                nuove = prima = None
            else:
                raise ErroreFilm("Azione sconosciuta.")
            if nuove != prima:
                ora["modifiche"], ora["storia"] = nuove, [*ora["storia"], prima][-RICORDATE:]
            self._scrivi(id, ora)
        return self.descrivi(id, film)

    @staticmethod
    def _nuova(da: int, a: int, cosa: dict | None) -> dict:
        return {"id": uuid.uuid4().hex[:8], "da": da, "a": a, "cosa": cosa, "insieme": False}

    def descrivi(self, id: str, film: Film) -> dict:
        ora = self._leggi(id)
        appunti = ora["appunti"]
        return {
            "tracce": [{"i": i, "lingua": t[2], "canali": t[3]} for i, t in enumerate(film.tracce) if t[0] == "audio"],
            "modifiche": [m | {"cosa": m["cosa"] and {k: v for k, v in m["cosa"].items() if k != "sotto"}} for m in ora["modifiche"]],
            "zone": unisci([(m["da"], m["a"] + 1) for m in ora["modifiche"]]),
            "appunti": appunti and {"da": appunti["da"], "a": appunti["a"]}, "annullabile": bool(ora["storia"]),
            "versione": hashlib.md5(json.dumps(ora["modifiche"]).encode()).hexdigest()[:10]}

    # --- ascolto e forma d'onda, dalla copia leggera ------------------------------------------------------------------

    def _apri(self, chiave: tuple, crea) -> Traccia:
        """Tiene aperte le ultime tracce usate: aprire la copia di un film intero ogni volta sarebbe lento."""
        with self.chiave:
            if chiave not in self.aperte:
                while len(self.aperte) >= 8:
                    self.aperte.pop(next(iter(self.aperte)))
                self.aperte[chiave] = crea()
            traccia = self.aperte[chiave] = self.aperte.pop(chiave)
            return traccia

    def _copia(self, id: str) -> Traccia:
        file = self.lavoro / "film" / id / "copia.mp4"

        def crea():
            info = ffprobe_json("-select_streams", "a:0", "-show_entries", "stream=index", file)["streams"]
            if not info:
                raise ErroreFilm("Questo film non ha una traccia audio.")
            return Traccia(file, info[0]["index"])
        return self._apri(("copia", id), crea)

    def _pronto(self, id: str, film: Film) -> tuple[Traccia, list]:
        copia = self._copia(id)
        canali = next(t[3] for t in film.tracce if t[0] == "audio")
        # Come nel film: prima nei suoi canali, poi in stereo. Così il volume rispetto al resto è quello vero.
        nel_film = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(canali)
        disposizioni = tuple(d for d in (nel_film, copia.originale) if d)
        return copia, innesti(self.modifiche(id), copia, lambda n: n / float(film.fps), partial(self.traccia_suono, disposizioni=disposizioni))

    def ascolto(self, id: str, film: Film, da: float, a: float) -> bytes:
        """Un pezzo di audio con le modifiche, in WAV. Il secondo 0 è il primo frame."""
        if not 0 <= da < a <= da + 60:
            raise ErroreFilm("Intervallo non valido.")
        copia, elenco = self._pronto(id, film)
        dati = componi(copia, elenco, round(da * copia.rate), round(a * copia.rate))
        uscita = io.BytesIO()
        with wave.open(uscita, "wb") as w:
            w.setnchannels(copia.canali)
            w.setsampwidth(2)
            w.setframerate(copia.rate)
            w.writeframes(np.round(np.clip(dati.T, -1, 1) * 32767).astype("<i2").tobytes())
        return uscita.getvalue()

    def onda_modificata(self, id: str, film: Film, da: int, a: int) -> bytes:
        """La forma d'onda dei frame [da, a), con le modifiche."""
        if not 0 <= da < a <= len(film.tempi) or a - da > 10000:
            raise ErroreFilm("Intervallo non valido.")
        copia, elenco = self._pronto(id, film)
        bordi = _bordi(da, a, copia.rate, float(film.fps))
        return _picchi(componi(copia, elenco, int(bordi[0]), int(bordi[-1])), bordi[:-1] - bordi[0]).tobytes()

    def onda(self, id: str, film: Film) -> bytes:
        """La forma d'onda di tutto il film originale: si calcola una volta sola."""
        file = self.lavoro / "film" / id / "onda.bin"
        with self.chiave:
            blocco = self.onde.setdefault(id, threading.Lock())
        with blocco:
            if not file.exists():
                copia, totale = self._copia(id), len(film.tempi)
                passo = max(2000, -(-totale // 4))
                with ThreadPoolExecutor(4) as gruppo:
                    pezzi = list(gruppo.map(lambda k: _onda_del_tratto(copia, k, min(totale, k + passo), float(film.fps)), range(0, totale, passo)))
                tmp = file.with_suffix(".tmp")
                tmp.write_bytes(b"".join(pezzi))
                tmp.replace(file)
        return file.read_bytes()

    # --- suoni importati ----------------------------------------------------------------------------------------------

    def _cartella(self, id: str) -> Path:
        return self.raccolta / id

    def suono(self, id: str) -> dict:
        file = self._cartella(id) / "suono.json"
        if not id.isalnum() or not file.exists():
            raise ErroreFilm("Questo suono non c'è più.")
        return json.loads(file.read_text())

    def suoni(self) -> list[dict]:
        file = [c / "suono.json" for c in self.raccolta.glob("*") if not c.suffix]
        pronti = sorted(((f.stat().st_mtime, json.loads(f.read_text())) for f in file if f.exists()), key=lambda x: -x[0])
        return [s for _, s in pronti]

    def importa(self, percorso: Path, nome: str | None = None) -> dict:
        """Ne tiene una copia senza perdita: chi lo importa può poi spostare o cancellare il suo file."""
        percorso = Path(percorso).expanduser().resolve()
        if not percorso.is_file():
            raise ErroreFilm(f"File non trovato: {percorso}")
        id, nome = impronta(percorso), nome or percorso.stem
        with self.blocco:
            if (self._cartella(id) / "suono.json").exists():
                return self.suono(id)
            parziale = self.raccolta / f"{id}.parziale"
            shutil.rmtree(parziale, ignore_errors=True)
            parziale.mkdir(parents=True)
            try:
                try:
                    info = ffprobe_json("-select_streams", "a", "-show_streams", percorso)["streams"]
                except ErroreFilm:
                    info = []
                if not info:
                    raise ErroreFilm(f"«{nome}» non contiene audio che so leggere.")
                canali = {1: "mono", 2: "stereo"}.get(info[0].get("channels", 2), "5.1")
                try:
                    ffmpeg("-i", percorso, "-map", "0:a:0", "-map_metadata", -1, "-af", f"aformat=channel_layouts={canali}",
                           "-ar", 48000, "-c:a", "flac", "-sample_fmt", "s16", parziale / "suono.flac")
                    durata = ffprobe_json("-show_entries", "stream=duration", parziale / "suono.flac")["streams"][0]
                    secondi = float(durata["duration"])
                except (ErroreFilm, KeyError, ValueError):
                    raise ErroreFilm(f"Non riesco a leggere l'audio di «{nome}».") from None
                if secondi < 0.05:
                    raise ErroreFilm(f"«{nome}» è vuoto.")
                (parziale / "suono.json").write_text(json.dumps(
                    {"id": id, "nome": nome, "secondi": round(secondi, 4), "canali": canali}, ensure_ascii=False))
                parziale.rename(self._cartella(id))
            finally:
                shutil.rmtree(parziale, ignore_errors=True)
        return self.suono(id)

    def togli_suono(self, id: str):
        """Il file di partenza è rimasto dov'era: qui si toglie la copia dell'app, che comunque passa dal cestino."""
        with self.blocco:
            self.suono(id)
            for file in self.cartella.glob("*.json"):
                dati = json.loads(file.read_text())
                if id in _suoni([*dati["modifiche"], *((dati["appunti"] or {}).get("sotto", []))]):
                    raise ErroreFilm("È usato in un film: togli prima la modifica che lo usa.")
            with self.chiave:
                for chiave in [k for k in self.aperte if k[0] == "suono" and k[1] == id]:
                    self.aperte.pop(chiave)
            cestino = self.lavoro / "cestino" / f"suono-{id}-{uuid.uuid4().hex[:6]}"
            cestino.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self._cartella(id), cestino)

    def file_suono(self, id: str) -> Path:
        self.suono(id)
        return self._cartella(id) / "suono.flac"

    def traccia_suono(self, id: str, come: Traccia, disposizioni: tuple[str, ...] | None = None) -> Traccia:
        """Il suono con lo stesso passo e gli stessi canali della traccia in cui va messo."""
        file, disposizioni = self.file_suono(id), disposizioni or (come.disposizione,)
        if come.rate != 48000:
            altro = file.with_name(f"suono-{come.rate}.flac")
            with self.blocco:
                if not altro.exists():
                    tmp = altro.with_name(f"parziale-{come.rate}.flac")
                    ffmpeg("-i", file, "-ar", come.rate, "-sample_fmt", "s16", tmp)
                    tmp.replace(altro)
            file = altro
        return self._apri(("suono", id, come.rate, disposizioni), lambda: Traccia(file, 0, 0.0, disposizioni))


def _suoni(modifiche: list[dict]) -> set[str]:
    """Quali suoni importati servono a queste modifiche, anche attraverso i pezzi copiati."""
    usati = set()
    for m in modifiche:
        if m["cosa"]:
            usati |= {m["cosa"]["id"]} if m["cosa"]["tipo"] == "suono" else _suoni(m["cosa"]["sotto"])
    return usati


def _bordi(da: int, a: int, rate: int, fps: float) -> np.ndarray:
    return np.round(np.arange(da * PER_FRAME, a * PER_FRAME + 1) * rate / (fps * PER_FRAME)).astype(np.int64)


def _picchi(dati: np.ndarray, inizi: np.ndarray) -> np.ndarray:
    """Il massimo di ogni tratto, da 0 a 255. La radice quadrata fa vedere anche i suoni deboli."""
    picchi = np.maximum.reduceat(np.abs(dati).max(axis=0), inizi)
    return np.round(np.sqrt(np.clip(picchi, 0, 1)) * 255).astype(np.uint8)


def _onda_del_tratto(copia: Traccia, da: int, a: int, fps: float) -> bytes:
    bordi, passo, uscita = _bordi(da, a, copia.rate, fps), 500 * PER_FRAME, []
    comando = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{bordi[0] / copia.rate:.6f}", "-i", copia.contenitore.name, "-map", "0:a:0", "-f", "s16le", "-"]
    with subprocess.Popen(comando, stdout=subprocess.PIPE) as p:
        for k in range(0, len(bordi) - 1, passo):
            questi = bordi[k: k + passo + 1]
            byte = int(questi[-1] - questi[0]) * copia.canali * 2
            letti = p.stdout.read(byte).ljust(byte, b"\0")  # l'audio può finire un po' prima del video
            dati = np.frombuffer(letti, "<i2").reshape(-1, copia.canali).T.astype(np.float32) / 32768
            uscita.append(_picchi(dati, questi[:-1] - questi[0]).tobytes())
        p.kill()
    return b"".join(uscita)

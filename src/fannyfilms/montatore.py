"""Quali versioni entrano nel film, e l'esportazione del nuovo MKV."""

import json
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import lavori
from .ff import Annullata, ErroreFilm, Seguito
from .film import Film, tempi_dai_pacchetti
from .montaggio import inserisci, verifica
from .officina import Officina
from .veloce import NonPossibile, inserisci_veloce, verifica_veloce


class Montatore:
    def __init__(self, lavoro: Path, officina: Officina):
        self.lavoro, self.officina = lavoro, officina
        self.cartella, self.esportati = lavoro / "montaggi", lavoro / "esportati"
        self.esportazioni: dict[str, Esportazione] = {}
        self.blocco = threading.RLock()
        officina.in_uso = lambda nome: any(nome in json.loads(f.read_text()) for f in self.cartella.glob("*.json"))

    def nomi(self, id: str) -> list[str]:
        """Versioni usate, in ordine di posizione nel film. Quelle sparite dal disco si ignorano."""
        file = self.cartella / f"{id}.json"
        nomi = json.loads(file.read_text()) if file.exists() else []
        presenti = [n for n in nomi if (self.lavoro / n / "lavoro.json").exists()]
        return sorted(presenti, key=lambda n: lavori.leggi(self.lavoro / n / "lavoro.json")["da"])

    def _scrivi(self, id: str, nomi: list[str]):
        self.cartella.mkdir(parents=True, exist_ok=True)
        tmp = self.cartella / f"{id}.tmp"
        tmp.write_text(json.dumps(nomi))
        tmp.replace(self.cartella / f"{id}.json")

    def usa(self, id: str, film: Film, nome: str) -> list[str]:
        """Mette una versione nel film. Restituisce quelle tolte perché occupavano gli stessi frame."""
        scheda = lavori.trova(self.lavoro, nome)
        s = lavori.leggi(scheda)
        if s["film"] != str(film.percorso):
            raise ErroreFilm("Questa versione appartiene a un altro film.")
        if not (scheda.parent / "generato.mp4").exists():
            raise ErroreFilm("Questa versione non è ancora pronta.")
        with self.blocco:
            tolte = []
            for altro in self.nomi(id):
                x = lavori.leggi(self.lavoro / altro / "lavoro.json")
                if x["da"] <= s["a"] and s["da"] <= x["a"] and altro != nome:
                    tolte.append(altro)
            self._scrivi(id, [n for n in self.nomi(id) if n not in tolte and n != nome] + [nome])
        return tolte

    def togli(self, id: str, nome: str):
        with self.blocco:
            self._scrivi(id, [n for n in self.nomi(id) if n != nome])

    def esporta(self, id: str, film: Film, nome: str, completa=False) -> "Esportazione":
        if not re.fullmatch(r"[^/\\:\x00-\x1f]{1,180}", nome) or nome.startswith("."):
            raise ErroreFilm("Questo nome non si può usare per un file.")
        with self.blocco:
            if any(e.stato == "in corso" for e in self.esportazioni.values()):
                raise ErroreFilm("È già in corso un'altra esportazione.")
            schede = [self.lavoro / n / "lavoro.json" for n in self.nomi(id)]
            if not schede:
                raise ErroreFilm("Non c'è ancora nessuna sostituzione da esportare.")
            self.esportati.mkdir(parents=True, exist_ok=True)
            libero = shutil.disk_usage(self.esportati).free
            if libero < film.percorso.stat().st_size * 2.5:
                raise ErroreFilm(f"Spazio insufficiente: ne restano {libero / 1e9:.0f} GB.")
            uscita, k = self.esportati / f"{nome}.mkv", 1
            while uscita.exists():
                k += 1
                uscita = self.esportati / f"{nome} ({k}).mkv"
            e = self.esportazioni[id] = Esportazione(self.officina, film, schede, uscita, completa)
        threading.Thread(target=e.esegui, daemon=True).start()
        return e

    def chiudi(self):
        for e in self.esportazioni.values():
            e.seguito.annulla()


class Esportazione:
    def __init__(self, officina: Officina, film: Film, schede: list[Path], uscita: Path, completa=False):
        self.officina, self.film, self.schede, self.uscita = officina, film, schede, uscita
        self.completa, self.nota = completa, None
        self.seguito, self.stato, self.errore, self.esito = Seguito(), "in corso", None, None
        self.inizio, self.secondi = time.monotonic(), None
        self.inizio_fase = self.inizio

    def esegui(self):
        """Da lanciare in un thread. Il file prende il nome definitivo solo se la verifica riesce."""
        parziale = self.uscita.with_suffix(".parziale.mkv")
        try:
            with tempfile.TemporaryDirectory(dir=self.uscita.parent, prefix=".lavorazione-") as tmp:
                self.seguito.fase = "Preparo le clip"
                with ThreadPoolExecutor(3) as gruppo:
                    toppe = list(gruppo.map(self._toppa, self.schede, (Path(tmp) / f"toppa-{i}.mkv" for i in
                                                                       range(len(self.schede)))))
                if not self.completa:
                    try:
                        self.esito = self._veloce(toppe, parziale, Path(tmp))
                    except NonPossibile as e:
                        self.completa, self.nota = True, str(e)
                    else:
                        if not self.esito["ok"]:
                            self.completa, self.nota = True, "La versione veloce non ha superato la verifica."
                if self.completa:
                    self.esito = self._tutto(toppe, parziale, Path(tmp))
            if not self.esito["ok"]:
                raise ErroreFilm("La verifica ha trovato differenze fuori dalle parti sostituite: ho scartato il file.")
            parziale.replace(self.uscita)
            self.stato, self.secondi = "pronta", round(time.monotonic() - self.inizio)
        except Annullata:
            self.stato = "annullata"
        except Exception as e:  # noqa: BLE001 - va mostrato nell'interfaccia
            self.stato, self.errore = "errore", str(e) if isinstance(e, ErroreFilm) else f"Errore imprevisto: {e!r}"
        finally:
            parziale.unlink(missing_ok=True)

    def _toppa(self, scheda: Path, uscita: Path):
        self.seguito.controlla()
        return self.officina.toppa(scheda, uscita)

    def _veloce(self, toppe: list, parziale: Path, tmp: Path) -> dict:
        self.seguito.fase = "Creo il film"
        tratti = inserisci_veloce(self.film, toppe, parziale, tmp, self.seguito, fino_a=0.7)
        self.seguito.fase = "Verifico"
        nuovo = Film.apri(parziale, tmp, tempi=tempi_dai_pacchetti(parziale))
        return verifica_veloce(self.film, nuovo, toppe, tratti, tmp, self.seguito, da=0.7)

    def _tutto(self, toppe: list, parziale: Path, tmp: Path) -> dict:
        self.seguito.fase, self.seguito.avanzamento = "Ricodifico tutto il film", 0.0
        self.inizio_fase = time.monotonic()
        inserisci(self.film, toppe, parziale, self.seguito, fino_a=0.7)
        self.seguito.fase = "Verifico"
        nuovo = Film.apri(parziale, tmp, tempi=tempi_dai_pacchetti(parziale))
        return verifica(self.film, nuovo, toppe, tmp, self.seguito, da=0.7)

    def descrivi(self) -> dict:
        return {"stato": self.stato, "fase": self.seguito.fase, "avanzamento": round(self.seguito.avanzamento, 3),
                "trascorsi": round(time.monotonic() - self.inizio_fase), "file": self.uscita.name, "errore": self.errore,
                "secondi": self.secondi, "completa": self.completa, "nota": self.nota}

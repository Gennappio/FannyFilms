"""Quali versioni entrano nel film, e l'esportazione del film nuovo."""

import json
import os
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
from .formati import MKV, Formato, peso_stimato, trova_formato
from .montaggio import cambia_contenitore, inserisci, verifica, verifica_contenitore
from .officina import Officina
from .veloce import CODEC, NonPossibile, inserisci_veloce, verifica_veloce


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
        if not lavori.clip(scheda, s).exists():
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

    def esporta(self, id: str, film: Film, nome: str, formato: str = "mkv", cartella: str | None = None,
                completa=False) -> "Esportazione":
        formato, destinazione = trova_formato(formato), Path(cartella) if cartella else self.esportati
        nome = nome.removesuffix(formato.estensione)
        if not re.fullmatch(r"[^/\\:\x00-\x1f]{1,180}", nome) or nome.startswith("."):
            raise ErroreFilm("Questo nome non si può usare per un file.")
        if cartella and not (destinazione.is_absolute() and destinazione.is_dir() and os.access(destinazione, os.W_OK)):
            raise ErroreFilm("Non posso scrivere nella cartella scelta: sceglila di nuovo.")
        with self.blocco:
            if any(e.stato == "in corso" for e in self.esportazioni.values()):
                raise ErroreFilm("È già in corso un'altra esportazione.")
            schede = [self.lavoro / n / "lavoro.json" for n in self.nomi(id)]
            if not schede and formato is MKV and film.percorso.suffix.lower() == ".mkv" and not completa:
                raise ErroreFilm("Non c'è ancora nessuna sostituzione: il file sarebbe identico all'originale.")
            if not cartella:
                self.esportati.mkdir(parents=True, exist_ok=True)
            self._controlla_spazio(film, formato, destinazione)
            uscita, k = destinazione / f"{nome}{formato.estensione}", 1
            while uscita.exists():
                k += 1
                uscita = destinazione / f"{nome} ({k}){formato.estensione}"
            e = self.esportazioni[id] = Esportazione(self.officina, film, schede, uscita, formato, completa)
        threading.Thread(target=e.esegui, daemon=True).start()
        return e

    def _controlla_spazio(self, film: Film, formato: Formato, destinazione: Path):
        peso, dischi = film.percorso.stat().st_size, {}
        di_passaggio = 0.1 * peso if formato.ricodifica else peso * (1 if formato is MKV else 2)
        for posto, serve in ((self.lavoro, di_passaggio), (destinazione, peso_stimato(film, formato))):
            disco = posto.stat().st_dev
            dischi[disco] = (posto, dischi.get(disco, (posto, 0))[1] + serve * 1.1)
        for posto, serve in dischi.values():
            if (libero := shutil.disk_usage(posto).free) < serve:
                raise ErroreFilm(f"Spazio insufficiente: servono circa {serve / 1e9:.0f} GB, ne restano {libero / 1e9:.0f}.")

    def chiudi(self):
        for e in self.esportazioni.values():
            e.seguito.annulla()


class Esportazione:
    def __init__(self, officina: Officina, film: Film, schede: list[Path], uscita: Path, formato: Formato = MKV,
                 completa=False):
        self.officina, self.film, self.schede, self.uscita = officina, film, schede, uscita
        self.formato, self.completa, self.nota = formato, completa or formato.ricodifica, None
        self.seguito, self.stato, self.errore, self.esito = Seguito(), "in corso", None, None
        self.inizio, self.secondi = time.monotonic(), None
        self.inizio_fase = self.inizio

    def esegui(self):
        """Da lanciare in un thread. Il file prende il nome definitivo solo se la verifica riesce."""
        parziale = self.uscita.with_name(f"{self.uscita.stem}.parziale{self.uscita.suffix}")
        try:
            with tempfile.TemporaryDirectory(dir=self.officina.lavoro, prefix=".lavorazione-") as tmp:
                self.seguito.fase = "Preparo le clip"
                with ThreadPoolExecutor(3) as gruppo:
                    toppe = list(gruppo.map(self._toppa, self.schede, (Path(tmp) / f"toppa-{i}.mkv" for i in
                                                                       range(len(self.schede)))))
                if self.formato is MKV or self.formato.ricodifica:
                    self._crea(toppe, parziale, Path(tmp))
                else:
                    self._cambia(toppe, parziale, Path(tmp))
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

    def _crea(self, toppe: list, uscita: Path, tmp: Path, fino_a=1.0):
        """Il film con le sostituzioni, già verificato: veloce se si può, altrimenti ricodificato tutto."""
        self.quota = fino_a
        if not self.completa:
            try:
                if not toppe:
                    raise NonPossibile("")
                self.esito = self._veloce(toppe, uscita, tmp)
            except NonPossibile as e:
                self.completa, self.nota = True, str(e) or None
            else:
                if not self.esito["ok"]:
                    self.completa, self.nota = True, "La versione veloce non ha superato la verifica."
        if self.completa:
            self.esito = self._tutto(toppe, uscita, tmp)

    def _cambia(self, toppe: list, parziale: Path, tmp: Path):
        """Stesso video compresso, altro contenitore: prima il film modificato in MKV, poi il passaggio."""
        base, da = self.film, 0.0
        if toppe or self.completa or self.film.codec not in CODEC:
            self._crea(toppe, tmp / "film.mkv", tmp, fino_a=0.8)
            if not self.esito["ok"]:
                return
            base, da = self._apri(tmp / "film.mkv", tmp), 0.8
        self.seguito.fase = f"Passo a {self.formato.etichetta}"
        voci = cambia_contenitore(base, parziale, self.formato, self.seguito, da=da, a=da + (1 - da) * 0.7)
        self.seguito.fase = "Verifico"
        self.esito = verifica_contenitore(base, self._apri(parziale, tmp), voci)

    @staticmethod
    def _apri(file: Path, tmp: Path) -> Film:
        return Film.apri(file, tmp, tempi=tempi_dai_pacchetti(file))

    def _veloce(self, toppe: list, parziale: Path, tmp: Path) -> dict:
        self.seguito.fase = "Creo il film"
        tratti = inserisci_veloce(self.film, toppe, parziale, tmp, self.seguito, fino_a=0.7 * self.quota)
        self.seguito.fase = "Verifico"
        return verifica_veloce(self.film, self._apri(parziale, tmp), toppe, tratti, tmp, self.seguito,
                               da=0.7 * self.quota, a=self.quota)

    def _tutto(self, toppe: list, parziale: Path, tmp: Path) -> dict:
        self.seguito.fase, self.seguito.avanzamento = "Ricodifico tutto il film", 0.0
        self.inizio_fase = time.monotonic()
        formato = self.formato if self.formato.ricodifica else MKV
        inserisci(self.film, toppe, parziale, self.seguito, fino_a=0.7 * self.quota, formato=formato)
        self.seguito.fase = "Verifico"
        return verifica(self.film, self._apri(parziale, tmp), toppe, tmp, self.seguito, da=0.7 * self.quota,
                        a=self.quota, formato=formato)

    def descrivi(self) -> dict:
        return {"stato": self.stato, "fase": self.seguito.fase, "avanzamento": round(self.seguito.avanzamento, 3),
                "trascorsi": round(time.monotonic() - self.inizio_fase), "file": self.uscita.name, "errore": self.errore,
                "cartella": str(self.uscita.parent), "formato": self.formato.nome, "sostituzioni": len(self.schede),
                "secondi": self.secondi, "completa": self.completa, "nota": self.nota}

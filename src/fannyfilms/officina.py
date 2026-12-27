"""Il lavoro in sottofondo dell'app: generazioni in corso, versioni pronte, anteprime.

Lo stato vero sta sempre nelle schede su disco: se l'app si chiude, alla riapertura si riparte da lì.
"""

import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import higgsfield as hf
from . import lavori, modelli
from .ff import Annullata, ErroreFilm
from .film import Film
from .montaggio import Toppa, anteprima
from .ritocco import normalizza, prepara_toppa

IN_CORSO = {"queued", "in_progress"}


class Officina:
    def __init__(self, lavoro: Path, apri_film, api=None):
        self.lavoro, self.apri_film, self._api = lavoro, apri_film, api
        self.attivi: dict[str, str] = {}  # nome -> cosa sta succedendo adesso
        self.blocco = threading.RLock()
        self.in_uso = lambda nome: False
        self.chiusa, self.fili = threading.Event(), set()
        self.preparazione = ThreadPoolExecutor(2, thread_name_prefix="anteprima")

    @property
    def api(self) -> hf.Higgsfield:
        with self.blocco:
            if self._api is None:
                self._api = hf.Higgsfield(*hf.credenziali(self.lavoro.parent))
            return self._api

    def pronta(self) -> bool:
        try:
            return bool(self.api)
        except ErroreFilm:
            return False

    # --- lettura -------------------------------------------------------------------------------------------------

    def _schede(self):
        for scheda in self.lavoro.glob("*/lavoro.json"):
            try:
                yield scheda, lavori.leggi(scheda)
            except (ValueError, FileNotFoundError):
                continue  # spostata nel cestino proprio adesso, o rovinata: non deve bloccare le altre

    def versioni(self, film: Path) -> list[dict]:
        proprie = [(x, s) for x, s in self._schede() if s["film"] == str(film)]
        proprie.sort(key=lambda v: (v[1].get("creato", ""), v[0].parent.name))
        numeri, elenco = {}, []
        for scheda, s in proprie:
            punto = (s["da"], s["a"])
            numeri[punto] = numeri.get(punto, 0) + 1
            elenco.append(self._voce(scheda, s, numeri[punto]))
        return elenco

    def _voce(self, scheda: Path, s: dict, numero: int) -> dict:
        nome, cartella = scheda.parent.name, scheda.parent
        fase = self.attivi.get(nome)
        clip, vista = lavori.clip(scheda, s), cartella / "anteprima.mp4"
        if s["stato"] == "completed" and clip.exists():
            stato = "pronta" if vista.exists() and not fase else "errore" if s.get("errore") and not fase else "anteprima"
        elif fase:
            stato = "coda" if s["stato"] == "queued" else "generazione" if s["stato"] == "in_progress" else "invio"
        elif s.get("errore") or s["stato"] in hf.FINALI - {"completed"}:
            stato = "errore"
        elif "idempotenza" in s:
            stato = "interrotta"
        else:
            stato = "preparata"
        voce = {
            "nome": nome, "numero": numero, "da": s["da"], "a": s["a"], "modo": s["modo"], "prompt": s["prompt"],
            "stato": stato, "ritocchi": self._ritocchi(s), "ritmo_diverso": s.get("ritmo_diverso", False),
            "marca": int(vista.stat().st_mtime * 1000) if vista.exists() else None, "errore": s.get("errore")}
        if s["modo"] == lavori.SPEZZONE:
            return voce | {k: s[k] for k in ("spezzone", "inizio", "fine", "ritmo", "quadro")} | {"recuperabile": True}
        m = modelli.TUTTI[s["modello"]]
        return voce | {
            "modello": s["modello"], "etichetta": m.etichetta, "risoluzione": s["risoluzione"],
            "costo": s.get("costo_usd") or str(m.costo(s["risoluzione"], s["secondi"])),
            "addebitata": s["stato"] in IN_CORSO | {"completed"},
            "errore": s.get("errore") or ("Non riuscita. Non viene addebitata." if stato == "errore" else None),
            "annullabile": stato == "coda" and "cancel_url" in s, "definitiva": lavori.ha_definitiva(s),
            "mai_inviata": "idempotenza" not in s,
            "recuperabile": "status_url" in s and s["stato"] in IN_CORSO | {"completed"},
            "costo_definitiva": str(modelli.DEFINITIVA.costo("1080p", s["secondi"])) if lavori.ha_definitiva(s) else None,
        }

    def speso(self) -> Decimal:
        """Somma dei costi confermati di quello che è stato generato o è in corso, per tutti i film."""
        return sum((Decimal(s["costo_usd"]) for _, s in self._schede()
                    if "costo_usd" in s and s["stato"] in IN_CORSO | {"completed"}), Decimal(0))

    # --- azioni --------------------------------------------------------------------------------------------------

    def crea(self, film: Film, sigla: str, dati: dict) -> list[str]:
        """SPENDE, ma mai più di quanto mostrato all'utente (max_usd)."""
        try:
            da, a, quante, tetto = int(dati["da"]), int(dati["a"]), int(dati.get("quante", 1)), Decimal(dati["max_usd"])
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise ErroreFilm("Richiesta incompleta.") from None
        if not 1 <= quante <= 4:
            raise ErroreFilm("Si possono chiedere da una a quattro versioni alla volta.")
        self.api  # noqa: B018 - senza credenziali ci si ferma prima di preparare i file
        with self.blocco:
            nomi = self._nomi_liberi(f"{sigla[:6]}-{da}-{a}", quante)
            prima, _ = lavori.prepara(film, self.lavoro, da, a, dati["modo"], str(dati.get("prompt", "")),
                                      dati.get("modello"), dati.get("risoluzione"), nomi[0])
            schede = [prima, *(lavori.duplica(prima, n) for n in nomi[1:])]
        self._avvia(schede, tetto)
        return nomi

    def usa_spezzone(self, film: Film, sigla: str, dati: dict) -> str:
        """Una versione fatta con un video dell'utente: pronta appena c'è l'anteprima, senza passare da Higgsfield."""
        with self.blocco:
            [nome] = self._nomi_liberi(f"{sigla[:6]}-{int(dati['da'])}-spezzone", 1)
            scheda = lavori.prepara_spezzone(film, self.lavoro, dati, nome)
            self.attivi[nome] = "anteprima"
        self._in_sottofondo(self._segui, scheda)
        return nome

    def spezzoni_usati(self) -> set[str]:
        return {s["spezzone"] for _, s in self._schede() if "spezzone" in s}

    def _nomi_liberi(self, base: str, quanti: int) -> list[str]:
        usati = {p.name for posto in (self.lavoro, self.lavoro / "cestino") if posto.exists() for p in posto.iterdir()}
        nomi, k = [], 0
        while len(nomi) < quanti:
            k += 1
            if f"{base}-v{k}" not in usati:
                nomi.append(f"{base}-v{k}")
        return nomi

    def invia(self, nome: str, max_usd):
        """SPENDE. Per una versione preparata e mai partita, per esempio perché il prezzo era cambiato."""
        self._avvia([lavori.trova(self.lavoro, nome)], Decimal(str(max_usd)))

    def definitiva(self, nome: str, max_usd) -> str:
        scheda, _ = lavori.prepara_definitiva(lavori.trova(self.lavoro, nome))
        self._avvia([scheda], Decimal(str(max_usd)))
        return scheda.parent.name

    def _avvia(self, schede: list[Path], tetto: Decimal):
        with self.blocco:
            if any(x.parent.name in self.attivi for x in schede):
                raise ErroreFilm("Questa versione è già in lavorazione.")
            self.attivi |= {x.parent.name: "invio" for x in schede}

        def lavora():
            try:
                for x in schede:
                    lavori.aggiorna(x, errore=None)
                lavori.genera(schede, self.api, tetto)
            except Exception as e:  # noqa: BLE001 - finisce nella scheda, dove l'utente lo legge
                for x in schede:
                    if "status_url" not in lavori.leggi(x):
                        self._fallita(x, e)
            for x in schede:
                if "status_url" in lavori.leggi(x):
                    self._in_sottofondo(self._segui, x)

        self._in_sottofondo(lavora)

    def riprendi(self, nome: str):
        """Riaggancia un lavoro già inviato, oppure rifà un'anteprima non riuscita. Non spende di nuovo."""
        scheda = lavori.trova(self.lavoro, nome)
        with self.blocco:
            if nome in self.attivi:
                return
            self.attivi[nome] = "ripresa"
        self._in_sottofondo(self._segui, scheda)

    def riprendi_tutte(self):
        """All'avvio: riaggancia quello che Higgsfield sta ancora generando. Sono solo letture."""
        for scheda, s in list(self._schede()):
            da_seguire = "status_url" in s and s["stato"] in IN_CORSO
            da_scaricare = s["stato"] == "completed" and not lavori.clip(scheda, s).exists()
            senza_vista = s["stato"] == "completed" and not (
                (scheda.parent / "anteprima.mp4").exists() and s.get("vista") == self._ritocchi(s))
            if (da_seguire or da_scaricare) and self.pronta() or senza_vista and not da_scaricare:
                self.riprendi(scheda.parent.name)

    def ritocca(self, nome: str, dati: dict):
        """Cambia le rifiniture e rifà l'anteprima. Non passa da Higgsfield e non costa nulla."""
        scheda = lavori.trova(self.lavoro, nome)
        s = lavori.leggi(scheda)
        ritocchi = normalizza(self._ritocchi(s) | dati, s["a"] - s["da"] + 1)
        if not lavori.clip(scheda, s).exists():
            raise ErroreFilm("Questa versione non è ancora pronta.")
        with self.blocco:
            if nome in self.attivi:
                raise ErroreFilm("È ancora in lavorazione: aspetta che finisca.")
            self.attivi[nome] = "anteprima"
        lavori.aggiorna(scheda, ritocchi=ritocchi)
        self._in_sottofondo(self._segui, scheda)

    @staticmethod
    def _ritocchi(s: dict) -> dict:
        return normalizza(s.get("ritocchi"), s["a"] - s["da"] + 1)

    def annulla(self, nome: str):
        self.api.annulla(lavori.trova(self.lavoro, nome))

    def elimina(self, nome: str) -> Path:
        """La clip è stata pagata: si sposta nel cestino della cartella di lavoro, non si cancella."""
        scheda = lavori.trova(self.lavoro, nome)
        with self.blocco:
            if nome in self.attivi:
                raise ErroreFilm("È ancora in lavorazione: aspetta che finisca o annullala.")
            if self.in_uso(nome):
                raise ErroreFilm("È usata nel montaggio: toglila da lì prima di eliminarla.")
            cestino = self.lavoro / "cestino"
            cestino.mkdir(exist_ok=True)
            return Path(shutil.move(scheda.parent, cestino / nome))

    def file(self, nome: str, quale: str) -> Path:
        f = lavori.trova(self.lavoro, nome).parent / quale
        if not f.exists():
            raise ErroreFilm("Non ancora disponibile.")
        return f

    # --- sottofondo ----------------------------------------------------------------------------------------------

    def _in_sottofondo(self, funzione, *args):
        filo = threading.Thread(target=funzione, args=args, daemon=True)
        with self.blocco:
            self.fili = {f for f in self.fili if f.is_alive()} | {filo}
            filo.start()

    def chiudi(self):
        """Smette di seguire le generazioni, che proseguono da Higgsfield: alla riapertura si riagganciano."""
        self.chiusa.set()
        limite = time.monotonic() + 3
        for filo in list(self.fili):
            filo.join(max(0, limite - time.monotonic()))

    def _fallita(self, scheda: Path, e: Exception):
        testo = str(e) if isinstance(e, ErroreFilm) else f"Errore imprevisto: {e!r}"
        # I messaggi nati per il terminale nominano comandi che qui non servono.
        lavori.aggiorna(scheda, errore=re.sub(r" Riprendi con:.*| Riprova con 'riprendi'\.", "", testo))
        with self.blocco:
            self.attivi.pop(scheda.parent.name, None)

    def _segui(self, scheda: Path):
        try:
            lavori.aggiorna(scheda, errore=None)
            clip = lavori.clip(scheda)
            if not clip.exists():
                if lavori.leggi(scheda)["modo"] == lavori.SPEZZONE:
                    raise ErroreFilm("Il video importato non c'è più nella cartella di lavoro.")
                lavori.riprendi(scheda, self.api)
                self.api.attendi(scheda, clip, massimo_s=6 * 3600, avviso=lambda _: None, ferma=self.chiusa)
            self.preparazione.submit(self.rifai_anteprima, scheda).result()
            with self.blocco:
                self.attivi.pop(scheda.parent.name, None)
        except Annullata:
            pass
        except Exception as e:  # noqa: BLE001
            self._fallita(scheda, e)

    def toppa(self, scheda: Path, uscita: Path) -> Toppa:
        return prepara_toppa(scheda, self.apri_film(lavori.leggi(scheda)["film"]), uscita)[0]

    def rifai_anteprima(self, scheda: Path):
        cartella = scheda.parent
        film = self.apri_film(lavori.leggi(scheda)["film"])
        toppa, m = prepara_toppa(scheda, film, cartella / "toppa.mkv")
        anteprima(film, toppa, cartella / "anteprima.mp4")
        toppa.file.unlink()  # senza perdita, quindi pesante: l'esportazione la rifà in pochi secondi
        lavori.aggiorna(scheda, vista=m["ritocchi"], ritmo_diverso=m["ritmo_diverso"])

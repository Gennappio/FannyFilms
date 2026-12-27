"""Client per l'API Higgsfield. Nessuna generazione parte senza stima e tetto di spesa."""

import json
import os
import random
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path

import httpx

from . import lavori
from .ff import Annullata, ErroreFilm
from .modelli import Modello

BASE = "https://api.higgsfield.ai"
FINALI = {"completed", "failed", "nsfw", "canceled"}
TIPI = {".png": "image/png", ".jpg": "image/jpeg", ".mp4": "video/mp4"}


def credenziali(cartella: Path) -> tuple[str, str]:
    valori = dict(os.environ)
    file = cartella / ".env"
    if file.exists():
        for riga in file.read_text().splitlines():
            if "=" in riga and not riga.lstrip().startswith("#"):
                k, v = riga.split("=", 1)
                valori[k.strip()] = v.strip().strip("\"'")
    chiave, segreto = valori.get("HF_API_KEY_ID", ""), valori.get("HF_API_KEY_SECRET", "")
    if not segreto and ":" in chiave:  # incollati insieme, come "id:segreto"
        chiave, segreto = (x.strip() for x in chiave.split(":", 1))
    if not chiave or not segreto:
        raise ErroreFilm(f"Mancano le credenziali: copia .env.example in {file} e compila le due righe.")
    return chiave, segreto


class Higgsfield:
    def __init__(self, chiave: str, segreto: str, base=BASE, attesa=2.0):
        self.base, self.attesa = base, attesa
        self.api = httpx.Client(headers={"Authorization": f"Key {chiave}:{segreto}"}, timeout=60)
        # Archivio e CDN sono host diversi: non devono mai ricevere le credenziali.
        self.esterno = httpx.Client(timeout=300, follow_redirects=True)

    def _chiama(self, metodo: str, url: str, ripetibile: bool, **kw) -> dict:
        """Ripete solo le chiamate sicure da ripetere (letture, o invii con chiave di idempotenza)."""
        for tentativo in range(6):
            try:
                r = self.api.request(metodo, url, **kw)
            except httpx.TransportError as e:
                if not ripetibile or tentativo == 5:
                    raise ErroreFilm(f"Higgsfield non raggiungibile: {e}") from e
            else:
                if r.is_success:
                    return r.json() if r.content else {}
                if not (ripetibile and (r.status_code == 429 or r.status_code >= 500)) or tentativo == 5:
                    raise ErroreFilm(_spiega(r))
                if r.headers.get("Retry-After", "").isdigit():
                    time.sleep(min(int(r.headers["Retry-After"]), 60))
                    continue
            time.sleep(self.attesa * 2**tentativo * random.uniform(0.5, 1))
        raise AssertionError("irraggiungibile")

    def carica(self, file: Path) -> str:
        tipo = TIPI[file.suffix.lower()]
        dati = self._chiama("POST", f"{self.base}/files/generate-upload-url", True, json={"content_type": tipo})
        r = self.esterno.put(dati["upload_url"], headers=dati["upload_headers"], content=file.read_bytes())
        if not r.is_success:
            raise ErroreFilm(f"Caricamento di {file.name} non riuscito (HTTP {r.status_code}).")
        return dati["public_url"]

    def stima(self, modello: Modello, parametri: dict, risoluzione: str, secondi: float) -> Decimal:
        r = self._chiama("POST", f"{self.base}/estimate/{modello.endpoint}", True, json=parametri)
        return modello.costo_confermato(r, risoluzione, secondi)

    def genera(self, modello: Modello, parametri: dict, risoluzione: str, secondi: float,
               tetto_usd: Decimal, scheda: Path) -> dict:
        """Stima, invia e registra subito il lavoro su disco, così non si perde né si paga due volte."""
        costo = self.stima(modello, parametri, risoluzione, secondi)
        if costo > tetto_usd:
            raise ErroreFilm(f"Costo stimato ${costo}, oltre il tetto di ${tetto_usd}. Non ho inviato nulla.")
        lavoro = json.loads(scheda.read_text()) if scheda.exists() else {}
        lavoro |= {"endpoint": modello.endpoint, "parametri": parametri, "costo_usd": str(costo),
                   "idempotenza": str(uuid.uuid4()), "stato": "da_inviare"}
        _salva(scheda, lavoro)
        return self.invia(scheda)

    def invia(self, scheda: Path) -> dict:
        lavoro = json.loads(scheda.read_text())
        r = self._chiama("POST", f"{self.base}/{lavoro['endpoint']}", True, json=lavoro["parametri"],
                         headers={"Idempotency-Key": lavoro["idempotenza"]})
        lavoro |= {"richiesta": r["request_id"], "status_url": r["status_url"], "stato": r["status"]}
        if "cancel_url" in r:
            lavoro["cancel_url"] = r["cancel_url"]
        _salva(scheda, lavoro)
        return lavoro

    def annulla(self, scheda: Path):
        """Possibile solo finché è in coda; in quel caso viene rimborsato."""
        url = json.loads(scheda.read_text()).get("cancel_url", "")
        if not url.startswith(self.base + "/"):
            raise ErroreFilm("Questo lavoro non si può annullare.")
        try:
            self._chiama("POST", url, False)
        except ErroreFilm as e:
            if "HTTP 400" in str(e):
                raise ErroreFilm("La generazione è già iniziata: non si può più annullare.") from None
            raise

    def attendi(self, scheda: Path, uscita: Path, massimo_s=1800, avviso=print,
                ferma: threading.Event | None = None) -> Path:
        """Segue il lavoro fino alla fine e scarica il video (Higgsfield lo cancella dopo 7 giorni).

        Con 'ferma' si smette di seguirlo senza toccare la scheda: il lavoro prosegue da Higgsfield."""
        ferma = ferma or threading.Event()
        lavoro = json.loads(scheda.read_text())
        if not lavoro["status_url"].startswith(self.base + "/"):
            raise ErroreFilm("Indirizzo di stato inatteso: non invio le credenziali a un altro host.")
        pausa, fine = self.attesa, time.monotonic() + massimo_s
        while True:
            r = self._chiama("GET", lavoro["status_url"], True)
            if ferma.is_set():
                raise Annullata("L'app si sta chiudendo.")
            if r["status"] != lavoro["stato"]:
                avviso(f"  stato: {r['status']}")
            lavoro["stato"] = r["status"]
            _salva(scheda, lavoro)
            if r["status"] in FINALI:
                break
            if time.monotonic() > fine:
                raise ErroreFilm(f"Ancora in corso dopo {massimo_s // 60} minuti. Riprendi con: "
                                 f"fannyfilms riprendi {scheda.parent.name}")
            if ferma.wait(pausa + random.uniform(0, pausa / 4)):
                raise Annullata("L'app si sta chiudendo.")
            pausa = min(pausa * 1.5, 10.0)
        if r["status"] == "canceled":
            raise ErroreFilm("Annullata prima di cominciare. Non viene addebitata.")
        if r["status"] == "nsfw":
            raise ErroreFilm("Rifiutato dalla moderazione di Higgsfield. Non viene addebitato.")
        if r["status"] != "completed":
            raise ErroreFilm(f"Generazione terminata come '{r['status']}': {r.get('error', 'nessun dettaglio')}. "
                             "Non viene addebitata.")
        parziale = uscita.with_suffix(".parziale")
        with self.esterno.stream("GET", r["video"]["url"]) as risposta:
            if not risposta.is_success:
                raise ErroreFilm(f"Scaricamento non riuscito (HTTP {risposta.status_code}). Riprova con 'riprendi'.")
            with parziale.open("wb") as f:
                for blocco in risposta.iter_bytes():
                    f.write(blocco)
        parziale.replace(uscita)
        return uscita


def _salva(scheda: Path, lavoro: dict):
    lavori.scrivi(scheda, lavoro)


def _spiega(r: httpx.Response) -> str:
    try:
        dettaglio = r.json().get("detail", r.text)
    except ValueError:
        dettaglio = r.text[:300]
    causa = {401: "credenziali non valide", 403: "credito insufficiente", 404: "modello non disponibile per l'account",
             422: "parametri rifiutati", 423: "modello temporaneamente bloccato", 429: "coda piena",
             503: "modello non pronto"}.get(r.status_code, "errore")
    return f"Higgsfield: {causa} (HTTP {r.status_code}): {dettaglio}"

"""Modelli usabili, con tariffe lette da Higgsfield il 27/12/2026 e ricontrollate a ogni invio."""

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from .ff import ErroreFilm


@dataclass(frozen=True)
class Modello:
    nome: str
    etichetta: str
    endpoint: str
    tariffe: dict  # risoluzione -> tariffe che si sommano, in USD per secondo di clip
    minimo: int
    massimo: int
    parametri: dict = field(default_factory=dict)
    modi: dict = field(default_factory=dict)  # per i modelli che chiedono "mode" invece di "resolution"
    secondi_interi: bool = False  # fattura la durata arrotondata al secondo

    def qualita(self, risoluzione: str) -> dict:
        return {"mode": self.modi[risoluzione]} if self.modi else {"resolution": risoluzione}

    def video(self, url: str) -> dict:
        return {"video_urls": [url]} if self.modi else {"video_url": url}

    def costo(self, risoluzione: str, secondi: float) -> D:
        if risoluzione not in self.tariffe:
            raise ErroreFilm(f"{self.nome} non offre {risoluzione}: scegli tra {', '.join(self.tariffe)}.")
        durata = D(str(secondi))
        if self.secondi_interi:
            durata = durata.quantize(D(1), ROUND_HALF_UP)
        return (sum(self.tariffe[risoluzione]) * durata).quantize(D("0.001"))

    def costo_confermato(self, risposta: dict, risoluzione: str, secondi: float) -> D:
        """Costo dalla risposta di /estimate: una cifra, oppure un listino a parole da confrontare col nostro."""
        if "usd" in risposta:
            return D(risposta["usd"])
        testo = risposta.get("pricing_description", "")
        comunicate = {D(x) for x in re.findall(r"\$(\d+(?:\.\d+)?)", testo)}
        costo = self.costo(risoluzione, secondi)
        if not set(self.tariffe[risoluzione]) <= comunicate:
            raise ErroreFilm(f"Le tariffe di {self.nome} sono cambiate, non ho inviato nulla. Higgsfield dice: {testo}")
        return costo


IMMAGINE = {m.nome: m for m in (
    Modello("wan3", "Wan 3.0", "alibaba/wan-3.0/image-to-video",
            {"480p": (D("0.0375"),), "720p": (D("0.075"),), "1080p": (D("0.15"),)}, 2, 30, {"generate_audio": False}),
    Modello("kling45", "Kling 4.5", "kling-video/v4.5-preview/image-to-video",
            {"480p": (D("0.049"),), "1080p": (D("0.197"),)}, 3, 45),
)}
VIDEO = {m.nome: m for m in (
    Modello("omni", "Kling Omni", "kling-video/omni/video-edit", {"720p": (D("0.0945"),), "1080p": (D("0.1252"),)}, 3, 10,
            modi={"720p": "std", "1080p": "pro"}, secondi_interi=True),
    # Il minimo di Happy Wan non è documentato: 2,4 s sono falliti due volte, 4 è una scelta prudente.
    Modello("happywan", "Happy Wan", "alibaba/happy-wan/video-edit",
            {"480p": (D("0.05"),) * 2, "720p": (D("0.10"),) * 2, "1080p": (D("0.20"),) * 2}, 4, 45,
            {"generate_audio": False}),
    Modello("happywanprime", "Happy Wan Prime", "alibaba/happy-wan-prime/video-edit",
            {"480p": (D("0.0408"), D("0.068")), "720p": (D("0.084"), D("0.14")), "1080p": (D("0.168"), D("0.28"))},
            4, 45, {"generate_audio": False}),
)}
DEFINITIVA = Modello("kling45-definitiva", "Kling 4.5 definitiva",
                     "kling-video/v4.5-preview/finalize-draft", {"1080p": (D("0.197"),)}, 3, 45)
TUTTI = IMMAGINE | VIDEO | {DEFINITIVA.nome: DEFINITIVA}

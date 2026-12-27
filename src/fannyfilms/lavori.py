"""Versioni generate, dal preventivo alla clip scaricata. Le usano sia i comandi sia l'app.

Ogni versione è una cartella in lavoro/ con dentro lavoro.json, i frame inviati e la clip ricevuta.
"""

import json
import math
import re
import shutil
import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from . import modelli
from .ff import ErroreFilm
from .film import Film, Riquadro, impronta

MODI = {
    "inizio": "dal primo frame + prompt",
    "estremi": "dal primo all'ultimo frame + prompt",
    "modifica": "modifica dello spezzone esistente + prompt",
}
_scrittura = threading.RLock()


def leggi(scheda: Path) -> dict:
    return json.loads(scheda.read_text())


def scrivi(scheda: Path, dati: dict):
    with _scrittura:
        tmp = scheda.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(dati, indent=2, ensure_ascii=False))
        tmp.replace(scheda)


def aggiorna(scheda: Path, **campi) -> dict:
    """Cambia solo i campi indicati; None li toglie."""
    with _scrittura:
        dati = leggi(scheda) | campi
        dati = {k: v for k, v in dati.items() if v is not None}
        scrivi(scheda, dati)
        return dati


def trova(lavoro: Path, nome: str) -> Path:
    scheda = lavoro / nome / "lavoro.json"
    if not re.fullmatch(r"[\w.\- ]+", nome) or nome.startswith(".") or not scheda.exists():
        raise ErroreFilm(f"Lavoro '{nome}' non trovato in {lavoro}.")
    return scheda


# --- preventivo ---------------------------------------------------------------------------------------------------


def secondi_da_chiedere(modo: str, durata: float, minimo_modello: int) -> int:
    """I modelli accettano solo secondi interi. Un rallentamento fino al 3% non si nota: evita
    di pagare un secondo in più e di accelerare molto la clip. A velocità reale si tollera un frame."""
    minimo = durata / 1.03 if modo == "estremi" else durata - 0.05
    return max(minimo_modello, math.ceil(minimo))


def modelli_per(modo: str) -> dict:
    if modo not in MODI:
        raise ErroreFilm(f"Modalità sconosciuta: {modo}.")
    return modelli.VIDEO if modo == "modifica" else modelli.IMMAGINE


def preventivo(film: Film, da: int, a: int, modo: str, m: modelli.Modello, risoluzione: str) -> dict:
    """Durata da chiedere e costo da listino. Non contatta nessuno e non spende."""
    n = film.controlla_intervallo(da, a)
    fps = float(film.fps)
    durata = n / fps
    if modo == "estremi" and n < 2:
        raise ErroreFilm("Per andare dal primo all'ultimo frame ne servono almeno due.")
    if modo == "modifica" and durata < m.minimo:
        raise ErroreFilm(f"Intervallo di {durata:.2f} s: {m.nome} richiede almeno {m.minimo} s "
                         f"({math.ceil(m.minimo * fps)} frame).")
    secondi = durata if modo == "modifica" else secondi_da_chiedere(modo, durata, m.minimo)
    if secondi > m.massimo:
        raise ErroreFilm(f"Intervallo di {durata:.1f} s: con {m.nome} il massimo è {m.massimo} s.")
    voce = {"modello": m.nome, "etichetta": m.etichetta, "risoluzione": risoluzione, "secondi": secondi,
            "costo": str(m.costo(risoluzione, secondi)), "accelerazione": None}
    if modo == "estremi" and secondi / durata > 1.02:
        esatto = da + round(secondi * fps) - 1
        voce["accelerazione"] = round(secondi / durata, 2)
        voce["termina_a"] = esatto if esatto < len(film.tempi) else None
    return voce


def opzioni(film: Film, da: int, a: int, modo: str) -> dict:
    """Tutti i modelli adatti con il loro costo, dal più economico; a parte quelli esclusi e perché."""
    film.controlla_intervallo(da, a)
    film.controlla_regolare(da, a)
    adatte, escluse = [], []
    for m in modelli_per(modo).values():
        try:
            adatte += [preventivo(film, da, a, modo, m, r) for r in m.tariffe]
        except ErroreFilm as e:
            escluse.append({"etichetta": m.etichetta, "motivo": str(e)})
    return {"opzioni": sorted(adatte, key=lambda v: Decimal(v["costo"])), "escluse": escluse}


# --- dalla scheda alla clip -----------------------------------------------------------------------------------------


def riquadro(film: Film, lavoro: Path) -> Riquadro:
    """Area senza bande nere: si cerca in tutto il film, quindi il risultato si conserva."""
    file = lavoro / "cache" / f"riquadro-{impronta(film.percorso)}.json"
    if not file.exists():
        r = film.riquadro()
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps([r.w, r.h, r.x, r.y]))
    return Riquadro(*json.loads(file.read_text()))


def prepara(film: Film, lavoro: Path, da: int, a: int, modo: str, prompt: str, modello: str | None = None,
            risoluzione: str | None = None, nome: str | None = None) -> tuple[Path, dict]:
    """Estrae quello che va inviato e scrive la scheda. Non spende."""
    film.controlla_intervallo(da, a)
    film.controlla_regolare(da, a)
    adatti = modelli_per(modo)
    m = adatti.get(modello or next(iter(adatti)))
    if m is None:
        raise ErroreFilm(f"Per la modalità '{modo}' i modelli sono: {', '.join(adatti)}.")
    if not prompt.strip():
        raise ErroreFilm("Manca la descrizione di cosa generare.")
    risoluzione = risoluzione or next(iter(m.tariffe))
    voce = preventivo(film, da, a, modo, m, risoluzione)
    nome = nome or f"{film.percorso.stem}-{da}-{a}-{modo}-{m.nome}-{risoluzione}"
    if not re.fullmatch(r"[\w.\- ]+", nome) or nome.startswith("."):
        raise ErroreFilm("Il nome può contenere solo lettere, numeri, spazi, punti e trattini.")
    cartella = lavoro / nome
    if (cartella / "lavoro.json").exists():
        raise ErroreFilm(f"Il lavoro '{nome}' esiste già: usa --nome per crearne un altro.")
    r = riquadro(film, lavoro)
    cartella.mkdir(parents=True, exist_ok=True)
    film.estrai_frame(da, r, cartella / "primo.png")
    film.estrai_frame(a, r, cartella / "ultimo.png")
    if modo == "modifica":
        film.estrai_spezzone(da, a, r, cartella / "spezzone.mp4")
    scrivi(cartella / "lavoro.json", {
        "film": str(film.percorso), "da": da, "a": a, "modo": modo, "modello": m.nome, "prompt": prompt.strip(),
        "risoluzione": risoluzione, "secondi": voce["secondi"], "riquadro": [r.w, r.h, r.x, r.y],
        "stato": "preparato", "creato": _adesso()})
    return cartella / "lavoro.json", voce


def duplica(scheda: Path, nome: str) -> Path:
    """Un'altra versione con la stessa richiesta: il modello darà un risultato diverso."""
    s, cartella = leggi(scheda), scheda.parent.parent / nome
    cartella.mkdir()
    for f in ("primo.png", "ultimo.png", "spezzone.mp4"):
        if (scheda.parent / f).exists():
            shutil.copy2(scheda.parent / f, cartella / f)
    tieni = ("film", "da", "a", "modo", "modello", "prompt", "risoluzione", "secondi", "riquadro", "bozza")
    scrivi(cartella / "lavoro.json", {k: s[k] for k in tieni if k in s} | {"stato": "preparato", "creato": _adesso()})
    return cartella / "lavoro.json"


def prepara_definitiva(scheda: Path) -> tuple[Path, Decimal]:
    """Lo stesso video della bozza a 1080p: rigenerare da zero ne darebbe uno diverso."""
    s, nome = leggi(scheda), f"{scheda.parent.name}-1080p"
    if not ha_definitiva(s):
        raise ErroreFilm("Serve una bozza già completata, fatta con kling45 a 480p.")
    if (scheda.parent.parent / nome / "lavoro.json").exists():
        raise ErroreFilm(f"Il lavoro '{nome}' esiste già.")
    nuova = duplica(scheda, nome)
    aggiorna(nuova, modello=modelli.DEFINITIVA.nome, risoluzione="1080p", bozza=s["richiesta"],
             ritocchi=s.get("ritocchi"))
    return nuova, modelli.DEFINITIVA.costo("1080p", s["secondi"])


def ha_definitiva(s: dict) -> bool:
    return s["modello"] == "kling45" and s["risoluzione"] == "480p" and s["stato"] == "completed"


def genera(schede: list[Path], api, tetto: Decimal) -> list[dict]:
    """SPENDE. Invia una o più versioni della stessa richiesta, solo se il costo totale confermato sta nel tetto."""
    prime = leggi(schede[0])
    if any("idempotenza" in leggi(x) for x in schede):
        raise ErroreFilm("Questo lavoro è già stato inviato: usa 'riprendi', oppure 'prepara' con un altro --nome.")
    m, cartella = modelli.TUTTI[prime["modello"]], schede[0].parent
    parametri = {"prompt": prime["prompt"], **m.qualita(prime["risoluzione"]), **m.parametri}
    if "bozza" in prime:
        parametri = {"draft_id": prime["bozza"]}
    elif prime["modo"] == "modifica":
        parametri |= m.video(api.carica(cartella / "spezzone.mp4"))
    else:
        parametri |= {"image_url": api.carica(cartella / "primo.png"), "duration": prime["secondi"]}
        if prime["modo"] == "estremi":
            parametri["end_image_url"] = api.carica(cartella / "ultimo.png")
    costo = api.stima(m, parametri, prime["risoluzione"], prime["secondi"])
    if costo * len(schede) > tetto:
        raise ErroreFilm(f"Costo stimato ${costo * len(schede)}, oltre il tetto di ${tetto}. Non ho inviato nulla.")
    return [api.genera(m, parametri, prime["risoluzione"], prime["secondi"], costo, x) for x in schede]


def riprendi(scheda: Path, api):
    s = leggi(scheda)
    if "idempotenza" not in s:
        raise ErroreFilm("Questo lavoro non è ancora stato inviato: usa 'genera'.")
    if "status_url" not in s:
        api.invia(scheda)  # stessa chiave di idempotenza: non viene pagato due volte


def _adesso() -> str:
    return datetime.now().isoformat(timespec="milliseconds")

"""Server del visualizzatore. Ascolta solo su questo computer e rifiuta le richieste di altri siti."""

import json
import re
import socket
import subprocess
import threading
import webbrowser
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .ff import ErroreFilm, ffmpeg
from .film import PRECISO, Film
from . import lavori
from .importa import ESTENSIONI, Importazione, impronta
from .montatore import Montatore
from .officina import Officina

PAGINE = Path(__file__).parent / "web"
PER_SEMPRE = {"Cache-Control": "private, max-age=31536000, immutable"}  # l'id cambia se cambia il film


class Archivio:
    def __init__(self, radice: Path, api=None):
        self.radice, self.lavoro = radice, radice / "lavoro"
        self.importazioni: dict[str, Importazione] = {}
        self.blocco = threading.Lock()
        self.ffmpeg_insieme = threading.Semaphore(6)
        self.officina = Officina(self.lavoro, lambda p: Film.apri(p, self.lavoro / "cache"), api)
        self.montatore = Montatore(self.lavoro, self.officina)

    def indice(self, id: str) -> dict:
        file = self.lavoro / "film" / id / "indice.json"
        if not re.fullmatch(r"[0-9a-f]{16}", id) or not file.exists():
            raise HTTPException(404, "Film non importato.")
        return json.loads(file.read_text())

    def elenco(self) -> list[dict]:
        """Film già importati, più i video trovati nella cartella del progetto e tra gli estratti."""
        film = {}
        for file in (self.lavoro / "film").glob("*/indice.json"):
            d = json.loads(file.read_text())
            if Path(d["percorso"]).is_file():
                film[d["percorso"]] = {"id": d["id"], "nome": d["nome"], "percorso": d["percorso"], "importato": True,
                                       "durata": d["frame"] * d["fps"][1] / d["fps"][0]}
        for file in [*self.radice.iterdir(), *self.lavoro.glob("*.mkv")]:
            if file.suffix.lower() in ESTENSIONI and file.is_file():
                p = str(file.resolve())
                if p not in film or film[p]["id"] != impronta(file.resolve()):
                    film[p] = {"id": impronta(file.resolve()), "nome": file.stem, "percorso": p, "importato": False}
        for id, i in self.importazioni.items():
            if i.stato == "in corso" and str(i.percorso) in film:
                film[str(i.percorso)]["importazione"] = id
        return sorted(film.values(), key=lambda f: (not f["importato"], f["nome"].lower()))

    def importa(self, percorso: str) -> Importazione:
        nuova = Importazione(percorso, self.lavoro)
        with self.blocco:
            corrente = self.importazioni.get(nuova.id)
            if corrente and corrente.stato == "in corso":
                return corrente
            if any(i.stato == "in corso" for i in self.importazioni.values()):
                raise ErroreFilm("È già in corso un'altra importazione: aspetta che finisca o annullala.")
            self.importazioni[nuova.id] = nuova
        threading.Thread(target=nuova.esegui, daemon=True).start()
        return nuova

    def chiudi(self):
        for i in self.importazioni.values():
            i.annulla()
        self.montatore.chiudi()
        self.officina.chiudi()

    @lru_cache(maxsize=4)  # noqa: B019 - vive quanto il programma
    def film(self, id: str) -> Film:
        return Film.apri(self.indice(id)["percorso"], self.lavoro / "cache")

    def _numero(self, indice: dict, n: int) -> int:
        if not 0 <= n < indice["frame"]:
            raise HTTPException(404, "Frame inesistente.")
        return n

    def miniatura(self, id: str, n: int) -> bytes:
        """Dalla copia leggera: serve quando la timeline è ingrandita oltre una miniatura al secondo."""
        d = self.indice(id)
        self._numero(d, n)
        m, (num, den) = d["miniature"], d["fps"]
        with self.ffmpeg_insieme:
            return ffmpeg("-threads", 1, "-ss", f"{max(0, n - 0.5) * den / num:.6f}", "-i",
                          self.lavoro / "film" / id / "copia.mp4", "-map", "0:v", "-frames:v", 1,
                          "-vf", f"scale={m['larghezza']}:{m['altezza']}", "-q:v", 4, "-f", "mjpeg", "-")

    def originale(self, id: str, n: int) -> bytes:
        """Frame a piena qualità, letto dal film vero."""
        self._numero(self.indice(id), n)
        film = self.film(id)
        larghezza = round(film.larghezza * film.sar)
        with self.ffmpeg_insieme:
            return ffmpeg("-ss", f"{film.seek(n):.6f}", "-i", film.percorso, "-map", "0:V:0", "-frames:v", 1, "-vf",
                          f"scale={larghezza}:{film.altezza}:{PRECISO}:in_color_matrix={film.matrice}:"
                          f"in_range={film.gamma}:out_color_matrix=bt601:out_range=pc,format=yuvj444p",
                          "-q:v", 2, "-f", "mjpeg", "-")


def crea_app(radice: Path, api=None) -> Starlette:
    archivio = Archivio(Path(radice).resolve(), api)
    officina, montatore = archivio.officina, archivio.montatore

    async def elenco(_):
        return JSONResponse(await run_in_threadpool(archivio.elenco))

    async def importa(r: Request):
        _stesso_sito(r)
        dati = await r.json()
        i = await run_in_threadpool(archivio.importa, str(dati.get("percorso", "")))
        return JSONResponse(_stato(i))

    async def stato(r: Request):
        i = archivio.importazioni.get(r.path_params["id"])
        if not i:
            raise HTTPException(404, "Importazione non trovata.")
        return JSONResponse(_stato(i))

    async def annulla(r: Request):
        _stesso_sito(r)
        if i := archivio.importazioni.get(r.path_params["id"]):
            await run_in_threadpool(i.annulla)
        return JSONResponse({})

    async def scegli(r: Request):
        _stesso_sito(r)
        return JSONResponse({"percorso": await run_in_threadpool(_finestra_scelta)})

    async def film(r: Request):
        d = archivio.indice(r.path_params["id"])
        d["originale_presente"] = Path(d["percorso"]).is_file()
        return JSONResponse(d)

    async def copia(r: Request):
        archivio.indice(r.path_params["id"])
        return FileResponse(archivio.lavoro / "film" / r.path_params["id"] / "copia.mp4", headers=PER_SEMPRE)

    async def foglio(r: Request):
        archivio.indice(r.path_params["id"])
        file = archivio.lavoro / "film" / r.path_params["id"] / f"foglio-{r.path_params['i']:05d}.jpg"
        if not file.exists():
            raise HTTPException(404, "Foglio inesistente.")
        return FileResponse(file, headers=PER_SEMPRE)

    def immagine(produci):
        async def risposta(r: Request):
            dati = await run_in_threadpool(produci, r.path_params["id"], r.path_params["n"])
            return Response(dati, media_type="image/jpeg", headers=PER_SEMPRE)
        return risposta

    async def versioni(r: Request):
        def leggi():
            id = r.path_params["id"]
            d, e = archivio.indice(id), montatore.esportazioni.get(id)
            return {"montaggio": montatore.nomi(id), "esportazione": e and e.descrivi(), "versioni": officina.versioni(Path(d["percorso"])), "speso": str(officina.speso()),
                    "credenziali": officina.pronta()}
        return JSONResponse(await run_in_threadpool(leggi))

    async def preventivo(r: Request):
        def calcola():
            q = r.query_params
            return lavori.opzioni(archivio.film(r.path_params["id"]), int(q["da"]), int(q["a"]), q["modo"])
        return JSONResponse(await run_in_threadpool(calcola))

    async def genera(r: Request):
        _stesso_sito(r)
        dati, id = await r.json(), r.path_params["id"]
        nomi = await run_in_threadpool(lambda: officina.crea(archivio.film(id), id, dati))
        return JSONResponse({"nomi": nomi})

    async def azione_versione(r: Request):
        _stesso_sito(r)
        nome, azione = r.path_params["nome"], r.path_params["azione"]
        dati = await r.json() if azione in ("invia", "definitiva", "ritocchi") else {}
        azioni = {"invia": lambda: officina.invia(nome, dati["max_usd"]), "riprendi": lambda: officina.riprendi(nome),
                  "definitiva": lambda: officina.definitiva(nome, dati["max_usd"]),
                  "annulla": lambda: officina.annulla(nome), "ritocchi": lambda: officina.ritocca(nome, dati),
                  "elimina": lambda: officina.elimina(nome)}
        if azione not in azioni:
            raise HTTPException(404, "Azione sconosciuta.")
        await run_in_threadpool(azioni[azione])
        return JSONResponse({})

    async def montaggio(r: Request):
        _stesso_sito(r)
        dati, id = await r.json(), r.path_params["id"]
        if "togli" in dati:
            await run_in_threadpool(montatore.togli, id, str(dati["togli"]))
            return JSONResponse({"tolte": []})
        return JSONResponse({"tolte": await run_in_threadpool(
            lambda: montatore.usa(id, archivio.film(id), str(dati["usa"])))})

    async def esporta(r: Request):
        _stesso_sito(r)
        dati, id = await r.json(), r.path_params["id"]
        e = await run_in_threadpool(lambda: montatore.esporta(id, archivio.film(id), str(dati["nome"]).strip(),
                                                            bool(dati.get("completa"))))
        return JSONResponse(e.descrivi())

    async def ferma_esportazione(r: Request):
        _stesso_sito(r)
        if e := montatore.esportazioni.get(r.path_params["id"]):
            await run_in_threadpool(e.seguito.annulla)
        return JSONResponse({})

    async def mostra(r: Request):
        """Apre il Finder su un film esportato."""
        _stesso_sito(r)
        file = montatore.esportati / Path(str((await r.json())["file"])).name
        if not file.is_file():
            raise ErroreFilm("Il file non c'è più.")
        await run_in_threadpool(subprocess.run, ["open", "-R", str(file)])
        return JSONResponse({})

    async def vista_versione(r: Request):
        return FileResponse(officina.file(r.path_params["nome"], "anteprima.mp4"), headers=PER_SEMPRE)

    async def pagina(_):
        return FileResponse(PAGINE / "index.html", headers={"Cache-Control": "no-cache"})

    async def errore_film(_, e):
        return JSONResponse({"errore": str(e)}, 400)

    async def errore_dati(_, e):
        return JSONResponse({"errore": "Richiesta incompleta o non valida."}, 400)

    async def errore_http(_, e):
        return JSONResponse({"errore": e.detail}, e.status_code)

    @asynccontextmanager
    async def vita(_):
        await run_in_threadpool(officina.riprendi_tutte)
        yield
        archivio.chiudi()

    app = Starlette(
        routes=[
            Route("/", pagina),
            Route("/api/film", elenco),
            Route("/api/scegli", scegli, methods=["POST"]),
            Route("/api/importazioni", importa, methods=["POST"]),
            Route("/api/importazioni/{id}", stato),
            Route("/api/importazioni/{id}", annulla, methods=["DELETE"]),
            Route("/api/film/{id}", film),
            Route("/api/film/{id}/copia.mp4", copia),
            Route("/api/film/{id}/fogli/{i:int}.jpg", foglio),
            Route("/api/film/{id}/miniature/{n:int}.jpg", immagine(archivio.miniatura)),
            Route("/api/film/{id}/originali/{n:int}.jpg", immagine(archivio.originale)),
            Route("/api/film/{id}/versioni", versioni),
            Route("/api/film/{id}/versioni", genera, methods=["POST"]),
            Route("/api/film/{id}/preventivo", preventivo),
            Route("/api/film/{id}/montaggio", montaggio, methods=["POST"]),
            Route("/api/film/{id}/esporta", esporta, methods=["POST"]),
            Route("/api/film/{id}/esporta/annulla", ferma_esportazione, methods=["POST"]),
            Route("/api/mostra", mostra, methods=["POST"]),
            Route("/api/versioni/{nome}/anteprima.mp4", vista_versione),
            Route("/api/versioni/{nome}/{azione}", azione_versione, methods=["POST"]),
            Mount("/web", StaticFiles(directory=PAGINE)),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])],
        exception_handlers={ErroreFilm: errore_film, KeyError: errore_dati, ValueError: errore_dati, HTTPException: errore_http},
        lifespan=vita,
    )
    app.state.archivio = archivio
    return app


def _stato(i: Importazione) -> dict:
    return {"id": i.id, "stato": i.stato, "avanzamento": round(i.avanzamento, 3), "errore": i.errore}


def _stesso_sito(r: Request):
    """Un'altra pagina aperta nel browser non deve poter comandare questa app."""
    origine = r.headers.get("origin")
    if origine and origine != f"{r.url.scheme}://{r.headers['host']}":
        raise HTTPException(403, "Richiesta da un altro sito.")


def _finestra_scelta() -> str | None:
    """Finestra di macOS per scegliere il file: il browser non rivela il percorso di un file scelto."""
    p = subprocess.run(
        ["osascript", "-e", "activate", "-e",
         'POSIX path of (choose file with prompt "Scegli il film da importare")'], capture_output=True, text=True)
    if p.returncode and "-128" not in p.stderr:  # -128: l'utente ha premuto Annulla
        raise ErroreFilm(f"Non riesco ad aprire la finestra di scelta: {p.stderr.strip()}")
    return p.stdout.strip() or None


def _gia_aperto(indirizzo: str, porta: int) -> bool:
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", porta)):
            return False
    try:
        nostro = "FannyFilms" in httpx.get(indirizzo, timeout=3).text
    except httpx.HTTPError:
        nostro = False
    if not nostro:
        raise ErroreFilm(f"La porta {porta} è usata da un altro programma: riprova con --porta {porta + 1}.")
    return True


def avvia_server(radice: Path, porta: int, apri_browser: bool):
    indirizzo = f"http://127.0.0.1:{porta}"
    if _gia_aperto(indirizzo, porta):
        print(f"Il visualizzatore è già aperto: {indirizzo}")
        if apri_browser:
            webbrowser.open(indirizzo)
        return
    print(f"Visualizzatore: {indirizzo}  (Ctrl+C per chiudere)", flush=True)
    if apri_browser:
        threading.Timer(1, webbrowser.open, [indirizzo]).start()
    uvicorn.run(crea_app(radice), host="127.0.0.1", port=porta, log_level="warning",
                timeout_graceful_shutdown=1)  # il browser tiene aperta la richiesta del video

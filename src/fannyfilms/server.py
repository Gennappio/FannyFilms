"""Server del visualizzatore. Ascolta solo su questo computer e rifiuta le richieste di altri siti."""

import json
import re
import shutil
import socket
import subprocess
import threading
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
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
from .fonico import ESTENSIONI_AUDIO, Fonico
from .formati import FORMATI, FORMATI_AUDIO, peso_stimato, tracce
from .importa import ESTENSIONI, Importazione, impronta
from .montatore import Montatore
from .officina import Officina

PAGINE = Path(__file__).parent / "web"
PER_SEMPRE = {"Cache-Control": "private, max-age=31536000, immutable"}  # l'id cambia se cambia il film


class Archivio:
    def __init__(self, radice: Path, api=None):
        self.radice, self.lavoro = radice, radice / "lavoro"
        self.importazioni: dict[str, Importazione] = {}
        self.coda_spezzoni = ThreadPoolExecutor(1, thread_name_prefix="spezzoni")
        self.blocco = threading.Lock()
        self.ffmpeg_insieme = threading.Semaphore(6)
        self.officina = Officina(self.lavoro, lambda p: Film.apri(p, self.lavoro / "cache"), api)
        self.fonico = Fonico(self.lavoro)
        self.montatore = Montatore(self.lavoro, self.officina, self.fonico)

    def indice(self, id: str, raccolta="film") -> dict:
        file = self.lavoro / raccolta / id / "indice.json"
        if not re.fullmatch(r"[0-9a-f]{16}", id) or not file.exists():
            raise HTTPException(404, "Film non importato." if raccolta == "film" else "Spezzone non trovato.")
        return json.loads(file.read_text())

    def _indici(self, raccolta: str) -> list[tuple[float, dict]]:
        """(quando, contenuto) degli indici già completi: quelli in preparazione stanno in cartelle .parziale."""
        file = [c / "indice.json" for c in (self.lavoro / raccolta).glob("*") if not c.suffix]
        return [(f.stat().st_mtime, json.loads(f.read_text())) for f in file if f.exists()]

    def elenco(self) -> list[dict]:
        """Film già importati, più i video trovati nella cartella del progetto e tra gli estratti."""
        film = {}
        for _, d in self._indici("film"):
            if Path(d["percorso"]).is_file():
                p = d.get("origine", d["percorso"])
                film[p] = {"id": d["id"], "nome": d["nome"], "percorso": p, "importato": True,
                           "durata": d["frame"] * d["fps"][1] / d["fps"][0]}
        for file in [*self.radice.iterdir(), *self.lavoro.glob("*.mkv")]:
            if file.suffix.lower() in ESTENSIONI and file.is_file():
                p = str(file.resolve())
                if p not in film or film[p]["id"] != impronta(file.resolve()):
                    film[p] = {"id": impronta(file.resolve()), "nome": file.stem, "percorso": p, "importato": False}
        for id, i in self.importazioni.items():
            if i.raccolta == "film" and i.stato == "in corso" and str(i.percorso) in film:
                film[str(i.percorso)]["importazione"] = id
        return sorted(film.values(), key=lambda f: (not f["importato"], f["nome"].lower()))

    def importa(self, percorso: str) -> Importazione:
        nuova = Importazione(percorso, self.lavoro)
        with self.blocco:
            corrente = self.importazioni.get(nuova.id)
            if corrente and corrente.stato == "in corso":
                return corrente
            if any(i.stato == "in corso" and i.raccolta == "film" for i in self.importazioni.values()):
                raise ErroreFilm("È già in corso un'altra importazione: aspetta che finisca o annullala.")
            self.importazioni[nuova.id] = nuova
        threading.Thread(target=nuova.esegui, daemon=True).start()
        return nuova

    # --- spezzoni dell'utente ----------------------------------------------------------------------------------------

    def spezzoni(self) -> list[dict]:
        """Quelli pronti, dal più recente, preceduti da quelli che si stanno importando."""
        pronti = []
        for quando, d in self._indici("spezzoni"):
            if Path(d["percorso"]).is_file():
                pronti.append((quando, {k: d[k] for k in (
                    "id", "nome", "frame", "fps", "larghezza", "altezza", "proporzioni", "miniature", "audio")}))
        with self.blocco:
            corso = [_stato(i) | {"nome": i.nome} for i in self.importazioni.values()
                     if i.raccolta == "spezzoni" and i.stato in ("in corso", "errore")]
        return corso + [d for _, d in sorted(pronti, key=lambda x: -x[0])]

    def importa_spezzone(self, percorso: Path, nome: str | None = None, dopo=lambda: None) -> Importazione:
        """Uno alla volta: gli altri aspettano il loro turno."""
        nuova = Importazione(percorso, self.lavoro, "spezzoni", nome)
        with self.blocco:
            corrente = self.importazioni.get(f"spezzone-{nuova.id}")
            if corrente and corrente.stato == "in corso":
                return corrente
            self.importazioni[f"spezzone-{nuova.id}"] = nuova
        nuova.fase = "In attesa"

        def lavora():
            nuova.fase = ""
            try:
                nuova.esegui()
            finally:
                dopo()

        self.coda_spezzoni.submit(lavora)
        return nuova

    def togli_spezzone(self, id: str):
        """L'originale è rimasto dov'era: qui si toglie la copia dell'app, che comunque passa dal cestino."""
        with self.blocco:
            if i := self.importazioni.get(f"spezzone-{id}"):
                i.annulla()
                if i.stato != "pronto":  # non riuscito o ancora in corso: non c'è altro da togliere
                    self.importazioni.pop(f"spezzone-{id}")
                    return
        d = self.indice(id, "spezzoni")
        if id in self.officina.spezzoni_usati():
            raise ErroreFilm("È usato da una versione: elimina prima quella, nella scheda Versioni.")
        cestino = self.lavoro / "cestino" / f"spezzone-{id}-{uuid.uuid4().hex[:6]}"
        cestino.mkdir(parents=True)
        shutil.move(self.lavoro / "spezzoni" / id, cestino / "app")
        shutil.move(d["percorso"], cestino / f"{d['nome']}{Path(d['percorso']).suffix}")
        self.importazioni.pop(f"spezzone-{id}", None)

    def chiudi(self):
        for i in list(self.importazioni.values()):
            i.annulla()
        self.coda_spezzoni.shutdown(cancel_futures=True)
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
    officina, montatore, fonico = archivio.officina, archivio.montatore, archivio.fonico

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
        cosa = str((await r.json()).get("cosa", "film")) if await r.body() else "film"
        if cosa not in FINESTRE:
            raise HTTPException(404, "Finestra sconosciuta.")
        return JSONResponse({"percorsi": await run_in_threadpool(_finestra_scelta, cosa)})

    async def film(r: Request):
        d = archivio.indice(r.path_params["id"])
        d["originale_presente"] = Path(d["percorso"]).is_file()
        if "audio" not in d:  # importato con una versione che non lo scriveva
            d["audio"] = d["originale_presente"] and await run_in_threadpool(
                lambda: any(t[0] == "audio" for t in archivio.film(d["id"]).tracce))
        return JSONResponse(d)

    def copia(raccolta: str):
        async def risposta(r: Request):
            archivio.indice(r.path_params["id"], raccolta)
            return FileResponse(archivio.lavoro / raccolta / r.path_params["id"] / "copia.mp4", headers=PER_SEMPRE)
        return risposta

    def foglio(raccolta: str):
        async def risposta(r: Request):
            archivio.indice(r.path_params["id"], raccolta)
            file = archivio.lavoro / raccolta / r.path_params["id"] / f"foglio-{r.path_params['i']:05d}.jpg"
            if not file.exists():
                raise HTTPException(404, "Foglio inesistente.")
            return FileResponse(file, headers=PER_SEMPRE)
        return risposta

    async def spezzoni(r: Request):
        if r.method == "GET":
            return JSONResponse(await run_in_threadpool(archivio.spezzoni))
        _stesso_sito(r)
        percorsi = [Path(str(p)) for p in (await r.json())["percorsi"]]
        nuovi = await run_in_threadpool(lambda: [archivio.importa_spezzone(p).id for p in percorsi])
        return JSONResponse({"id": nuovi})

    async def carica_spezzone(r: Request):
        """Un file trascinato nella pagina: il browser ne manda il contenuto, perché non rivela dove si trova."""
        _stesso_sito(r)
        nome = Path(r.query_params["nome"]).name
        if Path(nome).suffix.lower() not in ESTENSIONI:
            raise ErroreFilm(f"«{nome}» non sembra un video.")
        arrivo = archivio.lavoro / "arrivi" / uuid.uuid4().hex
        arrivo.mkdir(parents=True)
        file, preso = arrivo / f"video{Path(nome).suffix.lower()}", False
        try:
            with file.open("wb") as f:
                async for pezzo in r.stream():
                    await run_in_threadpool(f.write, pezzo)
            i = await run_in_threadpool(lambda: archivio.importa_spezzone(
                file, Path(nome).stem, dopo=lambda: shutil.rmtree(arrivo, ignore_errors=True)))
            preso = True
        finally:
            if not preso:
                shutil.rmtree(arrivo, ignore_errors=True)
        return JSONResponse({"id": [i.id]})

    # --- audio ---

    async def audio(r: Request):
        id = r.path_params["id"]
        if r.method == "GET":
            return JSONResponse(await run_in_threadpool(lambda: fonico.descrivi(id, archivio.film(id))))
        _stesso_sito(r)
        dati = await r.json()
        return JSONResponse(await run_in_threadpool(lambda: fonico.agisci(id, archivio.film(id), dati)))

    async def ascolto(r: Request):
        id, da, a = r.path_params["id"], float(r.query_params["da"]), float(r.query_params["a"])
        dati = await run_in_threadpool(lambda: fonico.ascolto(id, archivio.film(id), da, a))
        return Response(dati, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    async def onda(r: Request):
        """Senza intervallo, quella del film originale; con un intervallo, quella con le modifiche."""
        id, q = r.path_params["id"], r.query_params
        if "da" in q:
            da, a = int(q["da"]), int(q["a"])
            dati = await run_in_threadpool(lambda: fonico.onda_modificata(id, archivio.film(id), da, a))
            return Response(dati, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})
        dati = await run_in_threadpool(lambda: fonico.onda(id, archivio.film(id)))
        return Response(dati, media_type="application/octet-stream", headers=PER_SEMPRE)

    async def suoni(r: Request):
        if r.method == "GET":
            return JSONResponse(await run_in_threadpool(fonico.suoni))
        _stesso_sito(r)
        percorsi = [Path(str(p)) for p in (await r.json())["percorsi"]]
        return JSONResponse(await run_in_threadpool(lambda: [fonico.importa(p) for p in percorsi]))

    async def carica_suono(r: Request):
        """Un file trascinato nella pagina."""
        _stesso_sito(r)
        nome = Path(r.query_params["nome"]).name
        if Path(nome).suffix.lower() not in ESTENSIONI_AUDIO:
            raise ErroreFilm(f"«{nome}» non sembra un suono.")
        arrivo = archivio.lavoro / "arrivi" / uuid.uuid4().hex
        arrivo.mkdir(parents=True)
        try:
            file = arrivo / f"suono{Path(nome).suffix.lower()}"
            with file.open("wb") as f:
                async for pezzo in r.stream():
                    await run_in_threadpool(f.write, pezzo)
            return JSONResponse([await run_in_threadpool(fonico.importa, file, Path(nome).stem)])
        finally:
            shutil.rmtree(arrivo, ignore_errors=True)

    async def togli_suono(r: Request):
        _stesso_sito(r)
        await run_in_threadpool(fonico.togli_suono, r.path_params["id"])
        return JSONResponse({})

    async def file_suono(r: Request):
        return FileResponse(await run_in_threadpool(fonico.file_suono, r.path_params["id"]), headers=PER_SEMPRE)

    async def togli_spezzone(r: Request):
        _stesso_sito(r)
        await run_in_threadpool(archivio.togli_spezzone, r.path_params["id"])
        return JSONResponse({})

    async def usa_spezzone(r: Request):
        """Crea la versione e la mette subito nel film: a differenza di quelle generate, si sa già com'è."""
        _stesso_sito(r)
        dati, id = await r.json(), r.path_params["id"]

        def usa():
            film = archivio.film(id)
            nome = officina.usa_spezzone(film, id, dati)
            return {"nome": nome, "tolte": montatore.usa(id, film, nome)}
        return JSONResponse(await run_in_threadpool(usa))

    def immagine(produci):
        async def risposta(r: Request):
            dati = await run_in_threadpool(produci, r.path_params["id"], r.path_params["n"])
            return Response(dati, media_type="image/jpeg", headers=PER_SEMPRE)
        return risposta

    async def versioni(r: Request):
        def leggi():
            id = r.path_params["id"]
            d, e = archivio.indice(id), montatore.esportazioni.get(id)
            return {"montaggio": montatore.nomi(id), "esportazione": e and e.descrivi(),
                    "versioni": officina.versioni(Path(d["percorso"])), "speso": str(officina.speso()),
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

    async def formati(r: Request):
        """I formati per questo film: quanto peserà il file e che cosa non ci entra."""
        def leggi():
            film = archivio.film(r.path_params["id"])
            return {"cartella": str(montatore.esportati), "spezzoni": True, "mkv": film.percorso.suffix.lower() == ".mkv", "audio": [
                {"nome": f.nome, "etichetta": f.etichetta, "estensione": f.estensione, "descrizione": f.descrizione,
                 "escluse": []} for f in FORMATI_AUDIO.values()], "formati": [
                {"nome": f.nome, "etichetta": f.etichetta, "estensione": f.estensione, "descrizione": f.descrizione,
                 "ricodifica": f.ricodifica, "peso": peso_stimato(film, f),
                 "escluse": sorted(set(tracce(film, f)[1]))} for f in FORMATI.values()]}
        return JSONResponse(await run_in_threadpool(leggi))

    async def esporta(r: Request):
        _stesso_sito(r)
        dati, id = await r.json(), r.path_params["id"]
        e = await run_in_threadpool(lambda: montatore.esporta(
            id, archivio.film(id), str(dati["nome"]).strip(), str(dati.get("formato", "mkv")), dati.get("cartella"),
            bool(dati.get("completa")), dati.get("versione") and str(dati["versione"]), dati.get("audio")))
        return JSONResponse(e.descrivi())

    async def ferma_esportazione(r: Request):
        _stesso_sito(r)
        if e := montatore.esportazioni.get(r.path_params["id"]):
            await run_in_threadpool(e.seguito.annulla)
        return JSONResponse({})

    async def mostra(r: Request):
        """Apre il Finder sull'ultimo file esportato da questo film."""
        _stesso_sito(r)
        e = montatore.esportazioni.get(r.path_params["id"])
        file = e and e.uscita
        if not file or e.stato != "pronta" or not file.is_file():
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
            Route("/api/film/{id}/copia.mp4", copia("film")),
            Route("/api/film/{id}/fogli/{i:int}.jpg", foglio("film")),
            Route("/api/film/{id}/miniature/{n:int}.jpg", immagine(archivio.miniatura)),
            Route("/api/film/{id}/originali/{n:int}.jpg", immagine(archivio.originale)),
            Route("/api/film/{id}/versioni", versioni),
            Route("/api/film/{id}/versioni", genera, methods=["POST"]),
            Route("/api/film/{id}/preventivo", preventivo),
            Route("/api/film/{id}/montaggio", montaggio, methods=["POST"]),
            Route("/api/film/{id}/esporta", esporta, methods=["POST"]),
            Route("/api/film/{id}/esporta/annulla", ferma_esportazione, methods=["POST"]),
            Route("/api/film/{id}/esporta/mostra", mostra, methods=["POST"]),
            Route("/api/film/{id}/formati", formati),
            Route("/api/film/{id}/spezzone", usa_spezzone, methods=["POST"]),
            Route("/api/film/{id}/audio", audio, methods=["GET", "POST"]),
            Route("/api/film/{id}/audio/ascolto.wav", ascolto),
            Route("/api/film/{id}/audio/onda", onda),
            Route("/api/suoni", suoni, methods=["GET", "POST"]),
            Route("/api/suoni/carica", carica_suono, methods=["POST"]),
            Route("/api/suoni/{id}", togli_suono, methods=["DELETE"]),
            Route("/api/suoni/{id}/suono.flac", file_suono),
            Route("/api/spezzoni", spezzoni, methods=["GET", "POST"]),
            Route("/api/spezzoni/carica", carica_spezzone, methods=["POST"]),
            Route("/api/spezzoni/{id}", togli_spezzone, methods=["DELETE"]),
            Route("/api/spezzoni/{id}/copia.mp4", copia("spezzoni")),
            Route("/api/spezzoni/{id}/fogli/{i:int}.jpg", foglio("spezzoni")),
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
    return {"id": i.id, "stato": i.stato, "avanzamento": round(i.avanzamento, 3), "errore": i.errore, "fase": i.fase}


def _stesso_sito(r: Request):
    """Un'altra pagina aperta nel browser non deve poter comandare questa app."""
    origine = r.headers.get("origin")
    if origine and origine != f"{r.url.scheme}://{r.headers['host']}":
        raise HTTPException(403, "Richiesta da un altro sito.")


FINESTRE = {
    "film": 'choose file with prompt "Scegli il film da importare"',
    "spezzoni": 'choose file with prompt "Scegli uno o più video da usare nel film" with multiple selections allowed',
    "suoni": 'choose file with prompt "Scegli uno o più suoni da usare nel film" with multiple selections allowed',
    "cartella": 'choose folder with prompt "Dove salvo il file?"',
}


def _finestra_scelta(cosa: str) -> list[str]:
    """Finestra di macOS per scegliere: il browser non rivela il percorso di un file scelto. Vuoto se si annulla."""
    p = subprocess.run(
        ["osascript", "-e", "activate", "-e", f"set scelti to ({FINESTRE[cosa]}) as list", "-e", 'set righe to ""',
         "-e", "repeat with x in scelti", "-e", "set righe to righe & POSIX path of x & linefeed", "-e", "end repeat",
         "-e", "righe"], capture_output=True, text=True)
    if p.returncode and "-128" not in p.stderr:  # -128: l'utente ha premuto Annulla
        raise ErroreFilm(f"Non riesco ad aprire la finestra di scelta: {p.stderr.strip()}")
    return [r for r in p.stdout.splitlines() if r]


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

"""Chiamate a ffmpeg/ffprobe con errori leggibili."""

import json
import subprocess
import threading


class ErroreFilm(Exception):
    """Errore da mostrare all'utente senza traceback."""


class Annullata(ErroreFilm):
    """L'utente ha fermato il lavoro."""


class Seguito:
    """Un lavoro lungo che si può seguire e fermare: ogni passo occupa una parte della barra."""

    def __init__(self):
        self.avanzamento, self.fase = 0.0, ""
        self._ferma, self._processo, self._blocco = threading.Event(), None, threading.Lock()

    def annulla(self):
        self._ferma.set()
        with self._blocco:
            if self._processo:
                self._processo.kill()

    def controlla(self):
        if self._ferma.is_set():
            raise Annullata("Annullata.")

    def ffmpeg(self, *args, frame: int, da=0.0, a=1.0, cartella=None):
        """Come ffmpeg(), ma aggiorna l'avanzamento da 'da' ad 'a' contando i frame."""
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats",
               *map(str, args)]
        with self._blocco:
            self.controlla()
            p = self._processo = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                                  errors="replace", cwd=cartella)
        errori = []
        lettore = threading.Thread(target=lambda: errori.append(p.stderr.read()), daemon=True)
        lettore.start()
        for riga in p.stdout:
            if riga.startswith("frame="):
                self.avanzamento = da + (a - da) * min(1.0, int(riga[6:]) / max(1, frame))
        p.wait()
        lettore.join()
        with self._blocco:
            self._processo = None
        self.controlla()
        if p.returncode:
            raise ErroreFilm(f"ffmpeg non riuscito:\n{errori[0].strip()[-1500:]}")
        self.avanzamento = a


def ffmpeg(*args, cartella=None) -> bytes:
    return _esegui(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], cartella)


def ffprobe_json(*args) -> dict:
    return json.loads(_esegui(["ffprobe", "-v", "error", "-of", "json", *map(str, args)]))


def _esegui(cmd, cartella=None) -> bytes:
    p = subprocess.run(cmd, capture_output=True, cwd=cartella)
    if p.returncode != 0:
        coda = p.stderr.decode(errors="replace").strip()[-1500:]
        raise ErroreFilm(f"{cmd[0]} non riuscito:\n{coda}")
    return p.stdout

"""Prepara un film o uno spezzone per l'app: copia leggera, miniature e tagli.

La copia ha esattamente gli stessi frame dell'originale, a frequenza costante: il frame n della copia
è il frame n del film. Il lavoro è diviso in blocchi paralleli, e ogni blocco viene controllato
confrontando gli istanti dei frame decodificati con quelli dell'originale.
"""

import json
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .converti import converti, esamina, leggi_info
from .ff import Annullata, ErroreFilm, Seguito
from .film import Film, impronta, tempi_dai_pacchetti, tempi_in_cache

LARGHEZZA_MINIATURA, LATO_FOGLIO = 192, 10
PARALLELI = 3  # misurato: oltre tre blocchi la velocità non cresce
ESTENSIONI = {".mkv", ".mp4", ".mov", ".m4v", ".avi", ".webm", ".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".vob", ".wmv", ".asf",
              ".flv", ".f4v", ".3gp", ".ogv", ".mxf", ".divx"}


class FrameDiversi(ErroreFilm):
    pass


class Importazione:
    """raccolta="film": il film da modificare, letto sempre dal suo posto. raccolta="spezzoni": un video da mettere nel
    film; se ne tiene una copia, perché chi lo importa può poi spostarlo o cancellarlo."""

    def __init__(self, percorso, lavoro: Path, raccolta="film", nome: str | None = None):
        self.percorso, self.lavoro = Path(percorso).expanduser().resolve(), lavoro
        self.raccolta, self.nome = raccolta, nome or self.percorso.stem
        if self.percorso.suffix.lower() not in ESTENSIONI:
            raise ErroreFilm("Questo file non sembra un video.")
        if not self.percorso.is_file():
            raise ErroreFilm(f"File non trovato: {self.percorso}")
        self.id = impronta(self.percorso)
        self.stato, self.errore, self.fase = "in corso", None, ""
        self.seguito, self._avanzamento, self._quota = Seguito(), 0.0, 0.0
        self._ferma, self._processi, self._blocco = threading.Event(), set(), threading.Lock()

    @property
    def cartella(self) -> Path:
        return self.lavoro / self.raccolta / self.id

    @property
    def avanzamento(self) -> float:
        """La conversione, quando serve, occupa la prima parte della barra."""
        return self._quota * self.seguito.avanzamento + (1 - self._quota) * self._avanzamento

    def annulla(self):
        self._ferma.set()
        self.seguito.annulla()
        with self._blocco:
            for p in self._processi:
                p.kill()  # i file parziali vengono comunque buttati

    def esegui(self):
        """Da lanciare in un thread: l'esito resta in stato/errore."""
        parziale = self.cartella.with_name(self.id + ".parziale")
        try:
            if not (self.cartella / "indice.json").exists():
                shutil.rmtree(parziale, ignore_errors=True)
                parziale.mkdir(parents=True)
                self._prepara(parziale, *self._materiale())
                shutil.rmtree(self.cartella, ignore_errors=True)
                parziale.rename(self.cartella)
            self.stato, self._avanzamento = "pronto", 1.0
        except Annullata:
            self.stato = "annullato"
        except Exception as e:  # noqa: BLE001 - l'errore va mostrato nell'interfaccia, non perso nel thread
            self.annulla()
            self.stato, self.errore = "errore", str(e) if isinstance(e, ErroreFilm) else f"Errore imprevisto: {e!r}"
        finally:
            shutil.rmtree(parziale, ignore_errors=True)

    def _materiale(self) -> tuple[Path, tuple | None, str | None]:
        """Il file su cui lavorare, gli istanti dei suoi frame se già noti, e perché è stato convertito."""
        deposito, info = self.lavoro / "materiale", leggi_info(self.percorso)
        cura, tempi = esamina(self.percorso, info, da_montare=self.raccolta == "film")
        if cura is None and self.raccolta == "film":
            return self.percorso, tempi, None
        deposito.mkdir(parents=True, exist_ok=True)
        pronto = deposito / (self.id + (self.percorso.suffix.lower() if cura is None else ".mkv"))
        if not pronto.exists():
            parziale = pronto.with_stem(self.id + ".parziale")
            try:
                if cura is None:
                    # -c: su un disco del Mac la copia è immediata e non occupa altro spazio.
                    subprocess.run(["cp", "-c", self.percorso, parziale], capture_output=True)
                    if not parziale.exists() or parziale.stat().st_size != self.percorso.stat().st_size:
                        shutil.copyfile(self.percorso, parziale)
                else:
                    self.fase, self._quota = f"Preparo una copia adatta: il video {cura.motivo}", 0.7
                    converti(self.percorso, info, cura, parziale, self.seguito)
                parziale.replace(pronto)
            finally:
                parziale.unlink(missing_ok=True)
                self.fase = ""
        return pronto, tempi, cura and cura.motivo

    def _prepara(self, cartella: Path, percorso: Path, tempi: tuple | None, motivo: str | None):
        cache = self.lavoro / "cache"
        in_cache = tempi_in_cache(percorso, cache)
        if in_cache.exists():
            film = Film.apri(percorso, cache)
            punteggi = self._video(film, cartella)
        else:
            # Leggere i tempi dai pacchetti è quasi istantaneo, ma un file tagliato male può contenere
            # pacchetti non decodificabili: in quel caso i blocchi non tornano e si decodifica tutto.
            film = Film.apri(percorso, cache, tempi=tempi or tempi_dai_pacchetti(percorso))
            try:
                punteggi = self._video(film, cartella)
                cache.mkdir(parents=True, exist_ok=True)
                in_cache.write_text(json.dumps(film.tempi))
            except FrameDiversi:
                film = Film.apri(percorso, cache)
                punteggi = self._video(film, cartella)
        passo = _passo(film)
        indice = {
            "id": self.id, "nome": self.nome, "percorso": str(percorso), "frame": len(film.tempi),
            "fps": [film.fps.numerator, film.fps.denominator], "larghezza": film.larghezza, "altezza": film.altezza,
            "proporzioni": float(film.larghezza * film.sar / film.altezza), "codec": film.codec,
            "miniature": {"passo": passo, "lato": LATO_FOGLIO, "larghezza": LARGHEZZA_MINIATURA,
                          "altezza": _altezza_miniatura(film)},
            "tagli": trova_tagli(punteggi), "audio": any(t[0] == "audio" for t in film.tracce),
        }
        if percorso != self.percorso and self.raccolta == "film":
            indice |= {"origine": str(self.percorso), "convertito": motivo}
        (cartella / "indice.json").write_text(json.dumps(indice, ensure_ascii=False))

    def _video(self, film: Film, cartella: Path) -> list[float]:
        totale, ampiezza = len(film.tempi), LATO_FOGLIO**2 * _passo(film)
        inizi = range(0, totale, ampiezza)
        ha_audio = any(t[0] == "audio" for t in film.tracce)
        punteggi, fatti = [0.0] * totale, 0
        with ThreadPoolExecutor(PARALLELI + 1) as gruppo:
            audio = gruppo.submit(self._audio, film, cartella) if ha_audio else None
            blocchi = {}
            semaforo = threading.Semaphore(PARALLELI)
            for i, a in enumerate(inizi):
                blocchi[gruppo.submit(self._blocco_video, film, i, a, min(a + ampiezza, totale), cartella,
                                      semaforo)] = a
            try:
                for f in as_completed(blocchi):
                    a, valori = blocchi[f], f.result()
                    punteggi[a: a + len(valori)] = valori
                    fatti += len(valori)
                    self._avanzamento = 0.95 * fatti / totale
                if audio:
                    audio.result()
            except BaseException:
                for f in blocchi:
                    f.cancel()
                raise
        elenco = cartella / "blocchi.txt"
        # Durata dichiarata: l'ultimo frame di ogni blocco ne è privo, e a ogni giunzione si perderebbe un frame.
        elenco.write_text("".join(
            f"file 'blocco-{i:05d}.mp4'\nduration {(min(a + ampiezza, totale) - a) / float(film.fps):.6f}\n"
            for i, a in enumerate(inizi)))
        self._ffmpeg("-f", "concat", "-i", elenco, *(["-i", cartella / "audio.m4a"] if ha_audio else []),
                     "-map", "0:v", *(["-map", "1:a"] if ha_audio else []), "-c", "copy",
                     "-video_track_timescale", film.fps.numerator, "-movflags", "+faststart", cartella / "copia.mp4")
        self._controlla_copia(film, cartella / "copia.mp4")
        for f in (elenco, cartella / "audio.m4a", *cartella.glob("blocco-*.mp4"), *cartella.glob("scena-*.txt")):
            f.unlink(missing_ok=True)
        return punteggi

    def _blocco_video(self, film: Film, i: int, a: int, b: int, cartella: Path, semaforo) -> list[float]:
        """Frame [a, b). Parte un frame prima, così anche il primo ha un punteggio di cambio scena."""
        with semaforo:
            prima = 1 if a else 0
            n, partenza = b - a + prima, film.seek(a - prima)
            scala = "scale={}:{}".format(*film.dimensioni_copia)
            filtro = (
                f"[0:V:0]trim=end_frame={n},{scala}:flags=bilinear,setsar=1,split[a][b];"
                f"[a]trim=start_frame={prima},settb=1/{film.fps.numerator},setpts=N*{film.fps.denominator}[v];"
                f"[b]scale={LARGHEZZA_MINIATURA}:{_altezza_miniatura(film)}:flags=bilinear,select=gte(scene\\,0),"
                f"metadata=print:key=lavfi.scene_score:file=scena-{i:05d}.txt,"
                f"trim=start_frame={prima},select=not(mod(n\\,{_passo(film)})),tile={LATO_FOGLIO}x{LATO_FOGLIO}[m]")
            self._ffmpeg(
                "-ss", f"{partenza:.6f}", "-t", f"{film.tempi[b - 1] - film.tempi[a - prima] + 2:.3f}",
                "-i", film.percorso, "-filter_complex", filtro,
                "-map", "[v]", "-an", "-map_chapters", -1, "-c:v", "libx264", "-preset", "veryfast", "-crf", 24,
                "-g", 12, "-bf", 0, "-pix_fmt", "yuv420p", "-fps_mode", "passthrough", "-enc_time_base", "filter",
                "-video_track_timescale", film.fps.numerator, f"blocco-{i:05d}.mp4",
                "-map", "[m]", "-frames:v", 1, "-q:v", 4, "-update", 1, f"foglio-{i:05d}.jpg", cartella=cartella)
        testo = (cartella / f"scena-{i:05d}.txt").read_text()
        istanti = [float(x) for x in re.findall(r"pts_time:(-?[\d.]+)", testo)]
        attesi = [t - film.inizio_contenitore - partenza for t in film.tempi[a - prima: b]]
        if len(istanti) != n or any(abs(x - y) > 0.003 for x, y in zip(istanti, attesi)):
            raise FrameDiversi(f"I frame {a}-{b - 1} non corrispondono a quelli del film.")
        return [float(x) for x in re.findall(r"scene_score=([\d.]+)", testo)][prima:]

    def _audio(self, film: Film, cartella: Path):
        anticipo = film.tempi[0] - film.inizio_contenitore
        self._ffmpeg("-i", film.percorso, "-map", "0:a:0", "-map_chapters", -1, "-af",
                     f"asetpts=PTS-{anticipo:.6f}/TB,aresample=async=1:first_pts=0",
                     "-c:a", "aac", "-ac", 2, "-b:a", "128k", cartella / "audio.m4a")

    def _controlla_copia(self, film: Film, copia: Path):
        testo = self._lancia(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries", "packet=pts_time",
                              "-of", "csv=p=0", str(copia)])
        istanti = [float(x) for x in re.findall(r"^-?\d+\.\d+", testo, re.M)]
        fps = float(film.fps)
        if len(istanti) != len(film.tempi) or any(abs(t * fps - n) > 0.2 for n, t in enumerate(istanti)):
            raise ErroreFilm("La copia leggera non ha gli stessi frame del film.")

    def _ffmpeg(self, *args, cartella=None):
        self._lancia(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], cartella)

    def _lancia(self, cmd, cartella=None) -> str:
        with self._blocco:
            if self._ferma.is_set():
                raise Annullata("Importazione annullata.")
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cartella, text=True,
                                 errors="replace")
            self._processi.add(p)
        try:
            uscita, errori = p.communicate()
        finally:
            with self._blocco:
                self._processi.discard(p)
        if self._ferma.is_set():
            raise Annullata("Importazione annullata.")
        if p.returncode:
            raise ErroreFilm(f"{cmd[0]} non riuscito:\n{errori.strip()[-800:]}")
        return uscita


def _passo(film: Film) -> int:
    """Una miniatura al secondo."""
    return max(1, round(float(film.fps)))


def _altezza_miniatura(film: Film) -> int:
    return max(2, round(LARGHEZZA_MINIATURA * film.altezza / (film.larghezza * film.sar) / 2) * 2)


def trova_tagli(punteggi: list[float], vicini=8, distanza=6) -> list[int]:
    """Primo frame di ogni nuova inquadratura.

    Un taglio è un picco isolato: conta quanto il punteggio supera quello dei frame attorno, perché
    nelle scene scure anche i tagli veri hanno valori bassi e in quelle mosse i valori sono sempre alti.
    Ai bordi del file non si cerca: gli estratti hanno spesso salti nei primi e negli ultimi frame.
    """
    tagli = []
    for n in range(distanza, len(punteggi) - distanza + 1):
        p = punteggi[n]
        if p < 0.05:
            continue
        attorno = sorted(punteggi[max(1, n - vicini): n] + punteggi[n + 1: n + 1 + vicini])
        tipico = attorno[len(attorno) * 3 // 4] if attorno else 0.0
        if p < 0.05 + 3 * tipico:
            continue
        if tagli and n - tagli[-1] < distanza:
            if p > punteggi[tagli[-1]]:
                tagli[-1] = n
            continue
        tagli.append(n)
    return tagli

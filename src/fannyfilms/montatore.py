"""Quali versioni entrano nel film, e l'esportazione del film nuovo."""

import filecmp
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
from .audio import (Codifica, Traccia, applica, apri_traccia, inizio_vero, innesti, istante_nel_film, scrivi,
                    suona_uguale, verifica_audio)
from .ff import Annullata, ErroreFilm, Seguito
from .film import Film, tempi_dai_pacchetti
from .fonico import Fonico
from .formati import FORMATI_AUDIO, MKV, ORIGINALE, Formato, peso_stimato, trova_formato
from .montaggio import (cambia_contenitore, inserisci, riordina, ritaglio, verifica, verifica_contenitore,
                        verifica_ritaglio)
from .officina import Officina
from .veloce import CODEC, NonPossibile, inserisci_veloce, verifica_veloce


class Montatore:
    def __init__(self, lavoro: Path, officina: Officina, fonico: Fonico):
        self.lavoro, self.officina, self.fonico = lavoro, officina, fonico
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
        s = lavori.leggi(self._pronta(film, nome))
        with self.blocco:
            tolte = []
            for altro in self.nomi(id):
                x = lavori.leggi(self.lavoro / altro / "lavoro.json")
                if x["da"] <= s["a"] and s["da"] <= x["a"] and altro != nome:
                    tolte.append(altro)
            self._scrivi(id, [n for n in self.nomi(id) if n not in tolte and n != nome] + [nome])
        return tolte

    def _pronta(self, film: Film, nome: str) -> Path:
        scheda = lavori.trova(self.lavoro, nome)
        s = lavori.leggi(scheda)
        if s["film"] != str(film.percorso):
            raise ErroreFilm("Questa versione appartiene a un altro film.")
        if not lavori.clip(scheda, s).exists():
            raise ErroreFilm("Questa versione non è ancora pronta.")
        return scheda

    def togli(self, id: str, nome: str):
        with self.blocco:
            self._scrivi(id, [n for n in self.nomi(id) if n != nome])

    def esporta(self, id: str, film: Film, nome: str, formato: str = "mkv", cartella: str | None = None,
                completa=False, versione: str | None = None, audio: dict | None = None) -> "Esportazione":
        """Il film intero, oppure solo il pezzo sostituito da una versione, che può anche non essere nel film, oppure
        solo l'audio: {"traccia": i, "da": frame, "a": frame}."""
        sola = self._pronta(film, versione) if versione else None
        if audio:
            audio = {k: int(audio[k]) for k in ("traccia", "da", "a")}
            film.controlla_intervallo(audio["da"], audio["a"])
            if formato not in FORMATI_AUDIO or not 0 <= audio["traccia"] < len(film.tracce) or film.tracce[audio["traccia"]][0] != "audio":
                raise ErroreFilm("Scegli una traccia audio e un formato.")
            formato = FORMATI_AUDIO[formato]
        elif formato == ORIGINALE.nome and sola and lavori.leggi(sola)["modo"] != lavori.SPEZZONE:
            formato = ORIGINALE
        else:
            formato = trova_formato(formato)
        destinazione = Path(cartella) if cartella else self.esportati
        nome = nome.removesuffix(formato.estensione)
        if not re.fullmatch(r"[^/\\:\x00-\x1f]{1,180}", nome) or nome.startswith("."):
            raise ErroreFilm("Questo nome non si può usare per un file.")
        if cartella and not (destinazione.is_absolute() and destinazione.is_dir() and os.access(destinazione, os.W_OK)):
            raise ErroreFilm("Non posso scrivere nella cartella scelta: sceglila di nuovo.")
        with self.blocco:
            if any(e.stato == "in corso" for e in self.esportazioni.values()):
                raise ErroreFilm("È già in corso un'altra esportazione.")
            schede = [sola] if sola else [self.lavoro / n / "lavoro.json" for n in self.nomi(id) if not audio]
            modifiche = self.fonico.modifiche(id)
            if not schede and not modifiche and formato is MKV and film.percorso.suffix.lower() == ".mkv" and not completa:
                raise ErroreFilm("Non hai ancora cambiato nulla: il file sarebbe identico all'originale.")
            if not cartella:
                self.esportati.mkdir(parents=True, exist_ok=True)
            if not sola and not audio:
                self._controlla_spazio(film, formato, destinazione, bool(modifiche), bool(schede) or completa)
            uscita, k = destinazione / f"{nome}{formato.estensione}", 1
            while uscita.exists():
                k += 1
                uscita = destinazione / f"{nome} ({k}){formato.estensione}"
            tipo = SalvaAudio if audio else SalvaSpezzone if sola else Esportazione
            e = self.esportazioni[id] = tipo(self.officina, film, schede, uscita, formato, completa, modifiche, self.fonico)
            e.audio = audio
        threading.Thread(target=e.esegui, daemon=True).start()
        return e

    def _controlla_spazio(self, film: Film, formato: Formato, destinazione: Path, con_audio: bool, altro: bool):
        peso, dischi = film.percorso.stat().st_size, {}
        di_passaggio = 0.1 * peso if formato.ricodifica else peso * (1 if formato is MKV else 2)
        if con_audio and (altro or formato is not MKV):  # prima si prepara una copia del film con l'audio nuovo
            di_passaggio = max(2 * peso, peso + di_passaggio)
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
    DIFETTO = "La verifica ha trovato differenze fuori dalle parti sostituite: ho scartato il file."

    def __init__(self, officina: Officina, film: Film, schede: list[Path], uscita: Path, formato: Formato = MKV,
                 completa=False, modifiche: list[dict] | None = None, fonico: Fonico | None = None):
        self.officina, self.film, self.schede, self.uscita = officina, film, schede, uscita
        self.modifiche, self.fonico, self.audio = modifiche or [], fonico, None
        self.parte = (0.0, 1.0)  # quale pezzo della barra occupa il lavoro in corso
        self.formato, self.completa, self.nota = formato, completa or formato.ricodifica, None
        self.seguito, self.stato, self.errore, self.esito = Seguito(), "in corso", None, None
        self.inizio, self.secondi = time.monotonic(), None
        self.inizio_fase = self.inizio

    def esegui(self):
        """Da lanciare in un thread. Il file prende il nome definitivo solo se la verifica riesce."""
        parziale = self.uscita.with_name(f"{self.uscita.stem}.parziale{self.uscita.suffix}")
        try:
            with tempfile.TemporaryDirectory(dir=self.officina.lavoro, prefix=".lavorazione-") as tmp:
                self._lavora(parziale, Path(tmp))
            if not self.esito["ok"]:
                raise ErroreFilm(self.DIFETTO)
            parziale.replace(self.uscita)
            self.stato, self.secondi = "pronta", round(time.monotonic() - self.inizio)
        except Annullata:
            self.stato = "annullata"
        except Exception as e:  # noqa: BLE001 - va mostrato nell'interfaccia
            self.stato, self.errore = "errore", str(e) if isinstance(e, ErroreFilm) else f"Errore imprevisto: {e!r}"
        finally:
            parziale.unlink(missing_ok=True)

    def _lavora(self, parziale: Path, tmp: Path):
        self.seguito.fase = "Preparo le clip"
        with ThreadPoolExecutor(3) as gruppo:
            toppe = list(gruppo.map(self._toppa, self.schede, (tmp / f"toppa-{i}.mkv" for i in range(len(self.schede)))))
        if self.modifiche:
            solo = not toppe and self.formato is MKV and not self.completa
            self._con_audio(parziale if solo else tmp / "audio.mkv", tmp, 1.0 if solo else 0.4)
            if solo or not self.esito["ok"]:
                return
        if self.formato is MKV or self.formato.ricodifica:
            self._crea(toppe, parziale, tmp)
        else:
            self._cambia(toppe, parziale, tmp)

    def _con_audio(self, uscita: Path, tmp: Path, fino_a: float):
        """Il film con lo stesso video e l'audio modificato: da qui in poi è lui l'originale su cui si lavora."""
        self.parte, self.seguito.fase = (0.0, fino_a), "Preparo l'audio"
        toccate = applica(self.film, self.modifiche, self.fonico.traccia_suono, uscita, tmp, self.seguito, a=0.8)
        self.seguito.fase = "Verifico l'audio"
        nuovo = self._ordinato(uscita, tmp, MKV)
        self.esito = verifica_audio(self.film, nuovo, self.modifiche, self.fonico.traccia_suono, toccate)
        self.film, self.parte, self.seguito.avanzamento = nuovo, (fino_a, 1.0) if fino_a < 1 else self.parte, 0.0 if fino_a < 1 else 1.0
        self.inizio_fase = self.inizio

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
        self.esito = verifica_contenitore(base, self._ordinato(parziale, tmp, self.formato), voci)

    @staticmethod
    def _apri(file: Path, tmp: Path) -> Film:
        return Film.apri(file, tmp, tempi=tempi_dai_pacchetti(file))

    def _ordinato(self, file: Path, tmp: Path, formato: Formato) -> Film:
        nuovo = self._apri(file, tmp)
        return self._apri(file, tmp) if riordina(self.film, nuovo, formato, self.seguito) else nuovo

    def _veloce(self, toppe: list, parziale: Path, tmp: Path) -> dict:
        self.seguito.fase = "Creo il film"
        tratti = inserisci_veloce(self.film, toppe, parziale, tmp, self.seguito, fino_a=0.7 * self.quota)
        self.seguito.fase = "Verifico"
        return verifica_veloce(self.film, self._ordinato(parziale, tmp, MKV), toppe, tratti, tmp, self.seguito,
                               da=0.7 * self.quota, a=self.quota)

    def _tutto(self, toppe: list, parziale: Path, tmp: Path) -> dict:
        self.seguito.fase, self.seguito.avanzamento = "Ricodifico tutto il film", 0.0
        self.inizio_fase = time.monotonic()
        formato = self.formato if self.formato.ricodifica else MKV
        inserisci(self.film, toppe, parziale, self.seguito, fino_a=0.7 * self.quota, formato=formato)
        self.seguito.fase = "Verifico"
        return verifica(self.film, self._ordinato(parziale, tmp, formato), toppe, tmp, self.seguito, da=0.7 * self.quota,
                        a=self.quota, formato=formato)

    def descrivi(self) -> dict:
        da, a = self.parte
        return {"stato": self.stato, "fase": self.seguito.fase, "avanzamento": round(da + (a - da) * self.seguito.avanzamento, 3),
                "trascorsi": round(time.monotonic() - self.inizio_fase), "file": self.uscita.name, "errore": self.errore,
                "cartella": str(self.uscita.parent), "formato": self.formato.nome, "sostituzioni": len(self.schede),
                "secondi": self.secondi, "completa": self.completa, "nota": self.nota, "versione": None,
                "modifiche_audio": len(self.modifiche), "solo_audio": False}


class SalvaSpezzone(Esportazione):
    """Un solo pezzo in un file suo: com'è nel film, oppure la clip generata così com'è arrivata."""

    DIFETTO = "Lo spezzone salvato non corrisponde a quello del film: ho scartato il file."

    def _lavora(self, parziale: Path, tmp: Path):
        [scheda] = self.schede
        if self.formato is ORIGINALE:
            self.seguito.fase, clip = "Copio la clip", lavori.clip(scheda)
            shutil.copyfile(clip, parziale)
            self.esito = {"ok": filecmp.cmp(clip, parziale, shallow=False)}
        else:
            self.seguito.fase = "Preparo la clip"
            toppa = self._toppa(scheda, tmp / "toppa.mkv")
            self.seguito.fase = "Salvo lo spezzone"
            voci = ritaglio(self.film, toppa, parziale, self.formato, self.seguito, self._suoni(toppa, tmp))
            self.seguito.fase = "Verifico"
            self.esito = verifica_ritaglio(self.film, Film.apri(parziale, tmp), toppa, voci)
        self.seguito.avanzamento = 1.0

    def _suoni(self, toppa, tmp: Path) -> dict[int, Path]:
        """Se in quel punto l'audio è stato modificato, anche lo spezzone deve avere quello nuovo."""
        file = {}
        if any(m["da"] <= toppa.b and m["a"] >= toppa.a for m in self.modifiche):
            for i in (i for i, t in enumerate(self.film.tracce) if t[0] == "audio"):
                file[i] = tmp / f"suono-{i}.wav"
                _scrivi_pezzo(self, i, toppa.a, toppa.b, file[i], FORMATI_AUDIO["wav"])
        return file

    def descrivi(self) -> dict:
        return super().descrivi() | {"versione": self.schede[0].parent.name}


class SalvaAudio(Esportazione):
    """Solo il suono, di un pezzo o di tutto il film, con le modifiche."""

    DIFETTO = "L'audio salvato non corrisponde a quello del film: ho scartato il file."

    def _lavora(self, parziale: Path, tmp: Path):
        self.seguito.fase = "Salvo l'audio"
        i, da, a = self.audio["traccia"], self.audio["da"], self.audio["a"]
        self.esito = {"ok": _scrivi_pezzo(self, i, da, a, parziale, self.formato, self.film.tracce[i][2])}

    def descrivi(self) -> dict:
        return super().descrivi() | {"solo_audio": True}


def _scrivi_pezzo(e: Esportazione, traccia: int, da: int, a: int, uscita: Path, formato: Formato, lingua="") -> bool:
    """L'audio dei frame da..a, estremi compresi. Restituisce se quello che si riascolta è quello voluto."""
    t, istante = apri_traccia(e.film, traccia), istante_nel_film(e.film)
    try:
        elenco = innesti(e.modifiche, t, istante, e.fonico.traccia_suono)
        x, y = round(istante(da) * t.rate), round(istante(a + 1) * t.rate)
        disposizione = {1: "mono", 2: "stereo"}.get(t.canali, "stereo" if formato.nome == "mp3" else "5.1" if t.canali == 6 else t.disposizione)
        c, contenitore, opzioni = {
            "m4a": (Codifica("aac", t.rate, disposizione, {1: 128, 2: 256}.get(t.canali, 576)), "mp4", {"movflags": "+faststart"}),
            "mp3": (Codifica("libmp3lame", t.rate, disposizione, 128 if t.canali == 1 else 320), "mp3", {}),
            "wav": (Codifica("pcm_s24le", t.rate, disposizione, formato="s32"), "wav", {"rf64": "auto"}),
        }[formato.nome]
        scrivi(t, elenco, x, y, uscita, c, contenitore, e.seguito, lambda q: setattr(e.seguito, "avanzamento", 0.95 * q),
               "" if lingua == "-" else lingua, opzioni)
        nuova = Traccia(uscita, 0, inizio_vero(uscita))
        voluta = t if disposizione == t.disposizione else apri_traccia(e.film, traccia)
        try:
            if voluta is not t:  # si confronta negli stessi canali
                voluta.chiudi()
                voluta = Traccia(e.film.percorso, traccia, e.film.tempi[0], (disposizione,))
                elenco = innesti(e.modifiche, voluta, istante, lambda i, come: e.fonico.traccia_suono(i, come, (t.disposizione, disposizione)))
            punti = sorted({x, *(x + (y - x) * k // 5 for k in range(1, 5)), max(x, y - 5 * t.rate)})
            return all(suona_uguale(voluta, elenco, nuova, p, min(y, p + 5 * t.rate), spostata=x) for p in punti)
        finally:
            nuova.chiudi()
            if voluta is not t:
                voluta.chiudi()
    finally:
        t.chiudi()

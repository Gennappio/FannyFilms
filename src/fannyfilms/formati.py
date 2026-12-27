"""In quali formati si esporta, e che cosa può entrare in ciascuno."""

from dataclasses import dataclass
from functools import lru_cache

from .ff import ErroreFilm, ffmpeg
from .film import Film


@dataclass(frozen=True)
class Formato:
    nome: str
    etichetta: str
    estensione: str
    descrizione: str
    ricodifica: bool = False  # tutto il video, sempre
    bit_per_pixel: float = 0.0  # solo se ricodifica: serve a stimare il peso


FORMATI = {f.nome: f for f in (
    Formato("mkv", "MKV", ".mkv", "Stessa qualità del film, con tutte le tracce."),
    Formato("mp4", "MP4", ".mp4", "Stessa qualità del film. Per QuickTime, telefoni e TV."),
    Formato("h264", "MP4 H.264", ".mp4", "Si apre anche sui dispositivi vecchi. Ricodifica tutto il film.", True, 0.2),
    Formato("prores", "MOV ProRes 422", ".mov",
            "Per continuare in Final Cut, Premiere o DaVinci. Ricodifica tutto il film.", True, 2.4),
)}
MKV = FORMATI["mkv"]
FORMATI_AUDIO = {f.nome: f for f in (
    Formato("m4a", "M4A", ".m4a", "Leggero, si apre ovunque. Tiene tutti i canali."),
    Formato("mp3", "MP3", ".mp3", "Il più diffuso. Solo stereo."),
    Formato("wav", "WAV", ".wav", "Senza perdita, per i programmi di montaggio. Pesa molto di più."),
)}
ORIGINALE = Formato("originale", "File generato", ".mp4", "La clip così com'è arrivata.")  # solo per i singoli spezzoni

TESTO = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text", "microdvd", "subviewer", "subviewer1", "sami", "realtext",
         "jacosub", "mpl2", "vplayer", "stl", "pjs"}
SOTTOTITOLI_MKV = {"subrip", "ass", "ssa", "webvtt", "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle",
                   "hdmv_text_subtitle"}
AUDIO = {"mkv": {"aac", "ac3", "eac3", "dts", "truehd", "mp2", "mp3", "flac", "opus", "vorbis", "alac",
                 "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le"},
         "mp4": {"aac", "ac3", "eac3", "mp3", "alac"},
         "h264": {"aac", "mp3"},
         "prores": {"pcm_s16le", "pcm_s24le"}}


@dataclass(frozen=True)
class Voce:
    """Una traccia del file nuovo: da dove viene e come la si scrive."""

    i: int
    tipo: str
    codec: tuple = ("copy",)
    canali: str = ""  # solo per l'audio in AAC

    @property
    def copiata(self) -> bool:
        return self.codec == ("copy",)


def trova_formato(nome: str) -> Formato:
    if nome not in FORMATI:
        raise ErroreFilm("Formato sconosciuto.")
    return FORMATI[nome]


def tracce_per(tracce: tuple, indice_video: int, da_mkv: bool, formato: Formato) -> tuple[list[Voce], list[str]]:
    """Le tracce che entrano nel formato, nell'ordine originale, e a parole quelle che restano fuori."""
    voci, escluse = [], []
    for i, (tipo, codec, lingua, canali) in enumerate(tracce):
        if i == indice_video:
            voci.append(Voce(i, "video"))
        elif formato is MKV and da_mkv:
            voci.append(Voce(i, tipo))
        elif tipo == "audio":
            if codec in AUDIO[formato.nome]:
                voci.append(Voce(i, tipo))
            elif formato.nome == "mkv":
                voci.append(Voce(i, tipo, ("flac",)))
            elif formato.nome == "prores":
                voci.append(Voce(i, tipo, ("pcm_s24le",)))
            else:
                # Le altre disposizioni dei canali, come il 5.1 dei film in AC-3, in AAC per macOS e molte TV sono mute.
                disposizione, kbit = {1: ("mono", 96), 2: ("stereo", 192)}.get(canali, ("5.1", 576))
                voci.append(Voce(i, tipo, ("aac", f"{kbit}k"), disposizione))
        elif tipo == "subtitle":
            if formato is MKV and codec in SOTTOTITOLI_MKV or formato is not MKV and codec == "mov_text":
                voci.append(Voce(i, tipo))
            elif codec in TESTO:
                voci.append(Voce(i, tipo, ("srt" if formato is MKV else "mov_text",)))
            else:
                escluse.append("sottotitoli a immagini" + (f" ({lingua})" if lingua not in ("-", "und") else ""))
    return voci, escluse


def tracce(film: Film, formato: Formato = MKV) -> tuple[list[Voce], list[str]]:
    return tracce_per(film.tracce, film.indice_video, film.da_mkv, formato)


def mappa(voci: list[Voce], video: str, altrove: dict[int, str] | None = None) -> list:
    """Le opzioni di ffmpeg per prendere le tracce dal primo ingresso, tranne quella video e quelle in 'altrove'."""
    args = [x for v in voci for x in ("-map", video if v.tipo == "video" else (altrove or {}).get(v.i, f"0:{v.i}"))]
    # Un'impostazione per traccia: basta indicarne una perché ffmpeg smetta di copiare le altre.
    args += ["-map_metadata", 0, *(x for k, v in enumerate(voci) for x in (f"-map_metadata:s:{k}", f"0:s:{v.i}"))]
    args += ["-map_chapters", 0, "-c", "copy"]
    for k, v in enumerate(voci):
        if v.tipo != "video" and not v.copiata:
            args += [f"-c:{k}", v.codec[0], *([f"-b:{k}", v.codec[1]] if len(v.codec) > 1 else [])]
        if v.canali:
            args += [f"-filter:{k}", f"aformat=channel_layouts={v.canali}"]
    return args


def codifica(formato: Formato, k: int) -> list | None:
    """Come scrivere il video, per i formati che lo ricodificano sempre."""
    if formato.nome == "h264":
        return [f"-c:{k}", "libx264", "-crf", 18, "-preset", "fast", "-pix_fmt", "yuv420p"]
    if formato.nome == "prores":
        if _prores_del_mac():
            return [f"-c:{k}", "prores_videotoolbox", f"-profile:{k}", "standard", "-pix_fmt", "p210le"]
        return [f"-c:{k}", "prores_ks", f"-profile:{k}", "standard", "-vendor", "apl0", "-pix_fmt", "yuv422p10le"]
    return None


@lru_cache
def _prores_del_mac() -> bool:
    """Il codificatore del Mac è molto più veloce, ma non c'è ovunque."""
    try:
        ffmpeg("-f", "lavfi", "-i", "color=s=640x360:d=0.1", "-pix_fmt", "p210le", "-c:v", "prores_videotoolbox",
               "-f", "null", "-")
        return True
    except ErroreFilm:
        return False


def peso_stimato(film: Film, formato: Formato) -> float:
    """In byte."""
    if not formato.ricodifica:
        return film.percorso.stat().st_size
    return film.larghezza * film.altezza * len(film.tempi) * formato.bit_per_pixel / 8


def passo_esatto(film: Film) -> bool:
    """Tutti i frame cadono su una griglia regolare, a parte gli arrotondamenti al millesimo dell'MKV?"""
    fps, inizio = float(film.fps), film.tempi[0]
    return all(abs((n := (t - inizio) * fps) - round(n)) < 0.002 * fps for t in film.tempi)

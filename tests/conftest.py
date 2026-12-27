"""MKV sintetico: ogni frame porta il proprio numero scritto come codice a barre."""

import subprocess

import numpy as np
import pytest

L, A, BANDA, FPS, N = 640, 360, 46, "24000/1001", 240
AREA_H = A - 2 * BANDA  # 268
BIT = 10


def disegna(n, w=L, h=AREA_H, tinta=(90, 120, 150)):
    img = np.empty((h, w, 3), np.uint8)
    img[:] = tinta
    img[:, :, 1] = np.linspace(40, 200, w).astype(np.uint8)
    x = (n * 5) % (w - 40)
    img[h // 2: h // 2 + 40, x: x + 40] = (220, 60, 40)
    passo = w // BIT
    for b in range(BIT):
        img[10: h // 4, b * passo + 6: (b + 1) * passo - 6] = 235 if n >> (BIT - 1 - b) & 1 else 20
    return img


def leggi(img):
    """Numero del frame scritto nell'immagine (area senza bande)."""
    h, w = img.shape[:2]
    passo, n = w // BIT, 0
    for b in range(BIT):
        n = n << 1 | int(img[h // 10: h // 5, b * passo + passo // 3: (b + 1) * passo - passo // 3].mean() > 128)
    return n


def decodifica(percorso, w, h, *extra):
    grezzo = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(percorso), "-map", "0:V:0", *extra, "-fps_mode", "passthrough",
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(grezzo, np.uint8).reshape(-1, h, w, 3)


def codifica(percorso, frames, w, h, fps, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                    "-r", str(fps), "-i", "-", *args, str(percorso)], input=b"".join(frames), check=True)


def crea_mkv(cartella, codec, ritardo):
    video, uscita = cartella / "v.mkv", cartella / "film.mkv"
    vuoto = np.zeros((BANDA, L, 3), np.uint8)
    pix = "yuv420p10le" if codec == "libx265" else "yuv420p"
    codifica(video, (np.vstack([vuoto, disegna(n), vuoto]).tobytes() for n in range(N)), L, A, FPS,
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", pix, "-c:v", codec, "-crf", "14",
             "-g", "48", "-bf", "3", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
             *(["-x265-params", "log-level=error"] if codec == "libx265" else []))
    (cartella / "s.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nCiao Fanny\n\n"
                                    "2\n00:00:05,000 --> 00:00:07,000\nSeconda riga\n")
    (cartella / "c.txt").write_text(";FFMETADATA1\ntitle=Film di prova\n"
                                    "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=5000\ntitle=Uno\n"
                                    "[CHAPTER]\nTIMEBASE=1/1000\nSTART=5000\nEND=10000\ntitle=Due\n")
    (cartella / "nota.txt").write_text("allegato")
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-itsoffset", str(ritardo), "-i", video,
        "-f", "lavfi", "-t", "10", "-i", "sine=440:r=48000", "-f", "lavfi", "-t", "10", "-i", "sine=880:r=48000",
        "-i", cartella / "s.srt", "-i", cartella / "c.txt",
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-map_chapters", "4", "-map_metadata", "4",
        "-c:v", "copy", "-c:a:0", "ac3", "-c:a:1", "aac", "-c:s", "srt",
        "-metadata:s:a:0", "language=ita", "-metadata:s:a:1", "language=eng", "-metadata:s:s:0", "language=ita",
        "-attach", cartella / "nota.txt", "-metadata:s:t:0", "mimetype=text/plain", uscita], check=True)
    return uscita


@pytest.fixture(scope="session")
def mkv_semplice(tmp_path_factory):
    return crea_mkv(tmp_path_factory.mktemp("semplice"), "libx264", 0)


@pytest.fixture(scope="session", params=[("libx264", 0), ("libx265", 0), ("libx264", 0.5)],
                ids=["h264", "hevc10", "video-in-ritardo"])
def mkv(request, tmp_path_factory):
    return crea_mkv(tmp_path_factory.mktemp("film"), *request.param)

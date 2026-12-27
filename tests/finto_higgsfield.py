"""Server locale che imita l'API documentata, per collaudare senza spendere."""

import io
import json
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image


def video_di_prova(cartella):
    """Immagine: clip ferma sul primo frame. Video: lo stesso spezzone in negativo."""
    cartella.mkdir(parents=True, exist_ok=True)

    def crea(corpo, file):
        if "draft_id" in corpo:
            return file[f"/cdn/{corpo['draft_id']}.mp4"]
        base = cartella / uuid.uuid4().hex
        uscita = base.with_suffix(".mp4")
        video = corpo.get("video_url") or corpo.get("video_urls", [None])[0]
        dati = file["/" + (video or corpo["image_url"]).split("/", 3)[3]]
        if video:
            base.with_suffix(".in.mp4").write_bytes(dati)
            ingresso = ["-i", base.with_suffix(".in.mp4"), "-vf", "negate"]
        else:
            im = Image.open(io.BytesIO(dati))
            im.crop((0, 0, im.width & ~1, im.height & ~1)).save(base.with_suffix(".png"))
            ingresso = ["-loop", "1", "-r", "24", "-t", str(corpo["duration"]), "-i", base.with_suffix(".png"),
                        "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-colorspace", "bt709"]
        subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, ingresso), "-pix_fmt", "yuv420p", "-crf", "12",
                        str(uscita)], check=True)
        return uscita.read_bytes()
    return crea


class Finto:
    def __init__(self, crea_video, usd="0.147", esito="completed", guasti=0, descrizione=None, in_coda=0):
        self.crea_video, self.usd, self.esito, self.guasti = crea_video, usd, esito, guasti
        self.file, self.invii, self.lavori, self.credenziali_fuori_posto = {}, [], {}, []
        self.descrizione, self.in_coda = descrizione, in_coda
        padre = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def corpo(self):
                return self.rfile.read(int(self.headers.get("Content-Length", 0)))

            def rispondi(self, stato, dati, tipo="application/json"):
                dati = dati if isinstance(dati, bytes) else json.dumps(dati).encode()
                self.send_response(stato)
                self.send_header("Content-Type", tipo)
                self.send_header("Content-Length", str(len(dati)))
                self.end_headers()
                self.wfile.write(dati)

            def autorizzato(self):
                if self.headers.get("Authorization") == "Key id:segreto":
                    return True
                self.rispondi(401, {"detail": "Invalid credentials"})
                return False

            def do_PUT(self):
                if self.headers.get("Authorization"):
                    padre.credenziali_fuori_posto.append(self.path)
                padre.file[self.path.replace("/deposito/", "/cdn/")] = self.corpo()
                self.rispondi(200, b"")

            def do_POST(self):
                corpo = json.loads(self.corpo() or b"{}")
                if not self.autorizzato():
                    return
                if self.path == "/files/generate-upload-url":
                    nome = f"{len(padre.file)}.{corpo['content_type'].split('/')[1]}"
                    return self.rispondi(200, {
                        "public_url": f"{padre.base}/cdn/{nome}", "upload_url": f"{padre.base}/deposito/{nome}",
                        "upload_headers": {"Content-Type": corpo["content_type"], "x-amz-tagging": "retention=temporary"}})
                if self.path.startswith("/estimate/"):
                    usd = padre.usd(self.path, corpo) if callable(padre.usd) else padre.usd
                    return self.rispondi(200, {"usd": usd} if not padre.descrizione else {
                        "type": "description", "pricing_description": padre.descrizione})
                if self.path.endswith("/cancel"):
                    lavoro = next(v for v in padre.lavori.values() if v["id"] == self.path.split("/")[2])
                    if lavoro["letture"] > padre.in_coda:
                        return self.rispondi(400, {"detail": "already started"})
                    lavoro["annullato"] = True
                    return self.rispondi(202, b"")
                chiave = self.headers.get("Idempotency-Key")
                padre.invii.append((self.path, chiave, corpo))
                nuovo = chiave not in padre.lavori
                padre.lavori.setdefault(chiave, {"id": f"r{len(padre.lavori)}", "corpo": corpo, "letture": 0})
                if nuovo and padre.guasti:  # accettato, ma la risposta si perde
                    padre.guasti -= 1
                    return self.rispondi(500, {"detail": "boom"})
                rid = padre.lavori[chiave]["id"]
                self.rispondi(200, {"status": "queued", "request_id": rid,
                                    "status_url": f"{padre.base}/requests/{rid}/status",
                                    "cancel_url": f"{padre.base}/requests/{rid}/cancel"})

            def do_GET(self):
                if self.path.startswith("/cdn/"):
                    if self.headers.get("Authorization"):
                        padre.credenziali_fuori_posto.append(self.path)
                    return self.rispondi(200, padre.file[self.path], "video/mp4")
                if not self.autorizzato():
                    return
                rid = self.path.split("/")[2]
                lavoro = next(v for v in padre.lavori.values() if v["id"] == rid)
                lavoro["letture"] += 1
                if lavoro.get("annullato"):
                    return self.rispondi(200, {"status": "canceled", "request_id": rid})
                if lavoro["letture"] <= padre.in_coda:
                    return self.rispondi(200, {"status": "queued", "request_id": rid})
                if lavoro["letture"] < 3 + padre.in_coda:
                    return self.rispondi(200, {"status": "in_progress", "request_id": rid})
                risposta = {"status": padre.esito, "request_id": rid}
                if padre.esito == "completed":
                    padre.file[f"/cdn/{rid}.mp4"] = padre.crea_video(lavoro["corpo"], padre.file)
                    risposta["video"] = {"url": f"{padre.base}/cdn/{rid}.mp4"}
                self.rispondi(200, risposta)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def chiudi(self):
        self.server.shutdown()
        self.server.server_close()

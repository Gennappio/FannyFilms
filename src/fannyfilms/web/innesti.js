// Le versioni scelte per il montaggio, mostrate sopra il film al loro posto mentre lo si scorre o lo si riproduce.
import { Cercatore } from "/web/lettore.js";

export class Innesti {
  constructor(contenitore, principale) {
    Object.assign(this, { contenitore, principale, lista: [], attivo: null, visibili: true });
  }

  carica(film, versioni) {
    this.fps = film.fps[0] / film.fps[1];
    const prima = new Map(this.lista.map((i) => [i.src, i]));
    this.lista = versioni.map((v) => {
      const gia = prima.get(v.src);
      if (gia) { prima.delete(v.src); return gia; }
      const video = Object.assign(document.createElement("video"), { src: v.src, muted: true, preload: "auto", playsInline: true });
      const cercatore = new Cercatore(video);
      cercatore.fps = this.fps;
      this.contenitore.append(video);
      cercatore.cerca(0); // pronto sul primo frame
      return { ...v, video, cercatore };
    });
    for (const i of prima.values()) {
      if (this.attivo === i) this.attivo = null;
      i.video.removeAttribute("src");
      i.video.remove();
    }
  }

  // Chiamata a ogni frame del film, fermo o in riproduzione.
  segui(n, inRiproduzione) {
    const ora = this.visibili ? this.lista.find((i) => n >= i.da && n <= i.a) ?? null : null;
    if (this.attivo && this.attivo !== ora) {
      this.attivo.video.classList.remove("in-vista");
      this.attivo.video.pause();
      this.attivo.cercatore.cerca(0);
    }
    this.attivo = ora;
    if (!ora) return;
    const { video, cercatore, da } = ora;
    video.classList.add("in-vista");
    if (!inRiproduzione) {
      video.pause();
      return cercatore.cerca(n - da);
    }
    const scarto = video.currentTime - (this.principale.currentTime - da / this.fps);
    if (video.paused || video.ended) {
      if (Math.abs(scarto) > 0.1) cercatore.cerca(n - da);
      video.play().catch(() => {});
    } else if (Math.abs(scarto) > 0.4) cercatore.cerca(n - da);
    else video.playbackRate = Math.abs(scarto) < 0.012 ? 1 : Math.max(0.5, Math.min(2, 1 - scarto * 5));
  }
}

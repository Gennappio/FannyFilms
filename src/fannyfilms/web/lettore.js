// Player che ragionano in frame. Nelle copie leggere il frame n comincia a n/fps ed è lo stesso frame n del film.

// Porta un video su un frame esatto. Durante il trascinamento tiene solo l'ultima richiesta: le altre resterebbero in coda.
export class Cercatore {
  constructor(video) {
    Object.assign(this, { video, atteso: null, fps: 24 });
    video.addEventListener("seeked", () => {
      if (this.atteso !== null) this.cerca(this.atteso);
    });
  }

  cerca(n) {
    this.atteso = this.video.seeking ? n : null;
    // Al centro del frame, così gli arrotondamenti non fanno mai cadere su quello accanto.
    if (this.atteso === null) this.video.currentTime = (n + 0.5) / this.fps;
  }
}

export class Lettore {
  constructor(video, alFrame, alloStato) {
    Object.assign(this, { video, alFrame, alloStato, frame: 0, ciclo: null, cercatore: new Cercatore(video) });
    video.addEventListener("play", () => { this.#segui(); alloStato(true); });
    video.addEventListener("pause", () => { alloStato(false); this.vai(this.frame); });
  }

  carica(film, indirizzo) {
    this.video.pause();
    this.fps = this.cercatore.fps = film.fps[0] / film.fps[1];
    this.totale = film.frame;
    this.ciclo = this.cercatore.atteso = null;
    this.video.src = indirizzo;
  }

  get inRiproduzione() { return !this.video.paused; }

  vai(n) {
    this.frame = Math.max(0, Math.min(this.totale - 1, Math.round(n)));
    this.cercatore.cerca(this.frame);
    this.alFrame(this.frame);
  }

  alterna() {
    if (this.inRiproduzione) return this.video.pause();
    this.ciclo = null;
    if (this.frame >= this.totale - 1) this.vai(0);
    this.#avvia();
  }

  riproduci(a, b) {
    this.ciclo = { a, b };
    this.vai(a);
    this.#avvia();
  }

  #avvia() { this.video.play().catch(() => this.alloStato(false)); }

  #segui() {
    this.video.requestVideoFrameCallback((_, dati) => {
      if (!this.inRiproduzione) return;
      if (!this.video.seeking) {
        const n = Math.round(dati.mediaTime * this.fps);
        if (this.ciclo && n >= this.ciclo.b) this.vai(this.ciclo.a);
        else if (n !== this.frame) this.alFrame(this.frame = Math.min(n, this.totale - 1));
      }
      this.#segui();
    });
  }
}

// Originale e versioni una accanto all'altra, sempre sullo stesso frame. Comanda l'originale, che porta anche l'audio.
import { Cercatore } from "/web/lettore.js";

export class Confronto {
  constructor(contenitore, azioni) {
    Object.assign(this, { contenitore, azioni, celle: [], frame: 0, inRiproduzione: false });
  }

  get aperto() { return !this.contenitore.hidden; }

  apri(film, copia, da, a, versioni) {
    this.chiudi();
    Object.assign(this, { da, a, fps: film.fps[0] / film.fps[1], frame: da });
    const fonti = [{ nome: "Originale", src: copia, primo: da },
      ...versioni.map((v) => ({ nome: `Versione ${v.numero}`, src: v.src, primo: 0 }))];
    const griglia = document.createElement("div"), barra = document.createElement("div");
    griglia.className = "celle";
    griglia.style.setProperty("--colonne", fonti.length < 2 ? 1 : Math.ceil(Math.sqrt(fonti.length)));
    barra.className = "barra";
    this.celle = fonti.map((f, i) => {
      const cella = document.createElement("div"), video = document.createElement("video"), nome = document.createElement("span");
      cella.className = "cella";
      Object.assign(video, { src: f.src, muted: i > 0, preload: "auto", playsInline: true });
      nome.textContent = f.nome;
      cella.append(video, nome);
      cella.onclick = () => this.mostra(this.scelta === i ? null : i);
      griglia.append(cella);
      const cercatore = new Cercatore(video);
      cercatore.fps = this.fps;
      return { cella, video, cercatore, primo: f.primo };
    });
    this.pulsanti = [["Affiancate", null], ...fonti.map((f, i) => [f.nome, i])].map(([testo, i]) => {
      const b = document.createElement("button");
      Object.assign(b, { textContent: testo, title: i === null ? "Tasto 0" : `Tasto ${i + 1}`, onclick: () => this.mostra(i) });
      barra.append(b);
      return [b, i];
    });
    const chiudi = document.createElement("button");
    Object.assign(chiudi, { textContent: "Chiudi confronto", className: "chiudi", title: "Tasto Esc", onclick: () => this.azioni.chiuso() });
    barra.append(chiudi);
    this.contenitore.replaceChildren(griglia, barra);
    this.contenitore.hidden = false;
    this.griglia = griglia;
    this.mostra(null);
    this.vai(da);
  }

  chiudi() {
    if (this.inRiproduzione) this.#ferma();
    for (const c of this.celle) { c.video.removeAttribute("src"); c.video.load(); }
    this.celle = [];
    this.contenitore.hidden = true;
    this.contenitore.replaceChildren();
  }

  // Una sola alla volta, per saltare dall'una all'altra restando sullo stesso frame; null le affianca.
  mostra(i) {
    if (i !== null && !this.celle[i]) return;
    this.scelta = i;
    this.griglia.classList.toggle("sola", i !== null);
    this.celle.forEach((c, k) => c.cella.classList.toggle("scelta", k === i));
    for (const [b, k] of this.pulsanti) b.setAttribute("aria-pressed", k === i);
  }

  vai(n) {
    this.frame = Math.max(this.da, Math.min(this.a, Math.round(n)));
    for (const c of this.celle) c.cercatore.cerca(this.frame - this.da + c.primo);
    this.azioni.frame(this.frame);
  }

  async alterna() {
    if (this.inRiproduzione) { this.#ferma(); return this.vai(this.frame); }
    this.inRiproduzione = true;
    this.azioni.stato(true);
    await this.#parti(this.frame >= this.a ? this.da : this.frame);
  }

  #ferma() {
    this.inRiproduzione = false;
    this.giro = null;
    for (const c of this.celle) c.video.pause();
    this.azioni.stato(false);
  }

  // Tutti fermi sul frame di partenza, poi via insieme.
  async #parti(n) {
    const giro = this.giro = {};
    for (const c of this.celle) c.video.pause();
    this.vai(n);
    for (let i = 0; i < 200 && this.celle.some((c) => c.video.seeking || c.video.readyState < 3); i++) await new Promise((ok) => setTimeout(ok, 10));
    if (this.giro !== giro) return;
    await Promise.allSettled(this.celle.map((c) => c.video.play()));
    if (this.giro === giro) this.#segui(giro);
  }

  #segui(giro) {
    const [prima, ...altre] = this.celle;
    prima.video.requestVideoFrameCallback((_, dati) => {
      if (this.giro !== giro) return;
      const n = Math.round(dati.mediaTime * this.fps) - prima.primo + this.da;
      if (n >= this.a) return this.#parti(this.da);
      if (n !== this.frame) this.azioni.frame(this.frame = Math.max(this.da, n));
      // I video partono con qualche millisecondo di scarto: si ritocca la velocità, senza salti visibili.
      const t = prima.video.currentTime - prima.primo / this.fps;
      for (const c of altre) {
        const scarto = c.video.currentTime - c.primo / this.fps - t;
        c.video.playbackRate = Math.abs(scarto) < 0.012 ? 1 : Math.max(0.5, Math.min(1.5, 1 - scarto * 4));
      }
      this.#segui(giro);
    });
  }
}

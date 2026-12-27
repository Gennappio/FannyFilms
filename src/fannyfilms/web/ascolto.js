// Fa sentire l'audio modificato mentre si guarda il film: nei punti toccati il video tace e al suo posto suona quello
// preparato dal programma, a pezzi di pochi secondi. Altrove si sente il video, come sempre.
const PEZZO = 4, ANTICIPO = 5, SCARTO = 0.06; // secondi

export class Ascolto {
  constructor(video) {
    Object.assign(this, { video, film: null, zone: [], pezzi: new Map(), sorgenti: new Set(), fatti: new Set(), scarto: null, attivo: true, giro: 0 });
    // Serve solo a leggere i pezzi: funziona anche prima che l'utente tocchi la pagina.
    this.lettore = new OfflineAudioContext(2, 1, 48000);
    setInterval(() => this.#segui(), 80);
    for (const evento of ["pause", "seeking", "emptied"]) video.addEventListener(evento, () => this.#zitto());
    video.addEventListener("seeked", () => this.#prepara());
  }

  // zone: intervalli [primo frame, frame dopo l'ultimo) dove l'audio è diverso.
  carica(film, zone) {
    this.#zitto();
    this.giro++;
    this.pezzi.clear();
    const secondi = film.fps[1] / film.fps[0];
    Object.assign(this, { film, zone: zone.map(([da, a]) => ({ da: da * secondi, a: a * secondi })) });
    this.#prepara();
  }

  mostra(si) { this.attivo = si; this.#zitto(); }

  get serve() { return this.attivo && this.zone.length > 0; }

  // Collega il video al mixer del browser: solo la prima volta che serve, e solo se il browser lo lascia suonare.
  #collega() {
    this.mixer ??= new AudioContext();
    if (this.mixer.state !== "running") { this.mixer.resume(); return false; }
    if (!this.volume) {
      this.volume = this.mixer.createGain();
      this.mixer.createMediaElementSource(this.video).connect(this.volume).connect(this.mixer.destination);
    }
    return true;
  }

  #pezzo(k) {
    let p = this.pezzi.get(k);
    if (!p) {
      p = { suono: null };
      this.pezzi.set(k, p);
      if (this.pezzi.size > 24) this.pezzi.delete(this.pezzi.keys().next().value);
      fetch(`/api/film/${this.film.id}/audio/ascolto.wav?da=${k * PEZZO}&a=${(k + 1) * PEZZO}`)
        .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error(r.status))))
        .then((b) => this.lettore.decodeAudioData(b)).then((suono) => { p.suono = suono; })
        .catch(() => { if (this.pezzi.get(k) === p) setTimeout(() => this.pezzi.delete(k), 1000); }); // si riprova
    }
    return p.suono;
  }

  // I pezzi di zona che cadono tra due istanti: [numero del pezzo, da, a).
  *#tratti(x, y) {
    for (const z of this.zone) {
      const da = Math.max(z.da, x), a = Math.min(z.a, y);
      for (let k = Math.floor(da / PEZZO); k * PEZZO < a; k++) {
        const u = Math.max(z.da, k * PEZZO), v = Math.min(z.a, (k + 1) * PEZZO);
        if (u < v && v > x) yield [k, u, v];
      }
    }
  }

  // Da fermi si tiene pronto il punto in cui si è.
  #prepara() {
    clearTimeout(this.attesa);
    if (this.serve) this.attesa = setTimeout(() => { const t = this.video.currentTime; for (const [k] of this.#tratti(t, t + ANTICIPO)) this.#pezzo(k); }, 120);
  }

  #segui() {
    const { video } = this;
    if (!this.serve || video.paused || video.seeking || video.readyState < 3) return this.#zitto();
    if (!this.#collega()) return;
    const ora = this.mixer.currentTime, t = video.currentTime, scarto = ora - t; // istante del mixer = istante del film + scarto
    if (this.scarto === null || Math.abs(scarto - this.scarto) > SCARTO) {
      this.#zitto();
      this.scarto = scarto;
      this.volume.gain.setValueAtTime(this.zone.some((z) => t >= z.da && t < z.a) ? 0 : 1, ora);
    }
    for (const z of this.zone) {
      for (const [istante, valore] of [[z.da, 0], [z.a, 1]]) {
        const nome = `${valore}-${istante}`;
        if (istante <= t || istante > t + 1 || this.fatti.has(nome)) continue;
        this.fatti.add(nome);
        // Due zone attaccate: tra l'una e l'altra il video non deve farsi sentire.
        if (valore && this.zone.some((altra) => istante >= altra.da && istante < altra.a)) continue;
        this.volume.gain.setValueAtTime(valore, istante + this.scarto);
      }
    }
    for (const [k, da, a] of this.#tratti(t, t + ANTICIPO)) {
      const suono = this.#pezzo(k), nome = `pezzo-${da}`;
      if (!suono || this.fatti.has(nome)) continue;
      this.fatti.add(nome);
      const inizio = Math.max(da, t + 0.01), sorgente = new AudioBufferSourceNode(this.mixer, { buffer: suono });
      if (inizio >= a) continue;
      sorgente.connect(this.mixer.destination);
      sorgente.start(inizio + this.scarto, inizio - k * PEZZO, a - inizio);
      this.sorgenti.add(sorgente);
      sorgente.onended = () => this.sorgenti.delete(sorgente);
    }
  }

  #zitto() {
    if (this.scarto === null) return;
    this.scarto = null;
    this.fatti.clear();
    for (const s of this.sorgenti) { s.onended = null; s.stop(); s.disconnect(); }
    this.sorgenti.clear();
    this.volume.gain.cancelScheduledValues(0);
    this.volume.gain.setValueAtTime(1, this.mixer.currentTime);
  }
}

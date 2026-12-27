// Timeline disegnata su canvas. Ogni miniatura copre un numero intero di frame ("passo"): è il livello di zoom.
const RIGHELLO = 22, ALTEZZA = 72, ONDA = 46, PRESA = 9, CALAMITA = 7;
const PER_FRAME = 8; // valori della forma d'onda per ogni frame
const css = (nome) => getComputedStyle(document.documentElement).getPropertyValue(nome).trim();

export class Timeline {
  constructor(striscia, panoramica, azioni) {
    Object.assign(this, { striscia, panoramica, azioni, film: null, frame: 0, selezione: null, inizio: 0, livello: 0 });
    this.colore = { scelta: css("--scelta"), testo: css("--testo"), innesto: css("--innesto"), suono: css("--suono"), tenue: css("--tenue"), piano: css("--piano") };
    this.fogli = new Map();
    this.miniature = new Map();
    this.coda = [];
    this.attive = 0;
    new ResizeObserver(() => this.#ridimensiona()).observe(striscia);
    this.#ascolta();
  }

  carica(film, base, vista) {
    Object.assign(this, { film, base, selezione: null, innesti: [], sfondo: null, coda: [], sopra: null, onda: null, suoni: [], notaOnda: "Preparo la forma d'onda…" });
    this.alta = ALTEZZA + (film.audio ? ONDA : 0); // immagini e, sotto, il suono
    this.striscia.style.height = `${RIGHELLO + this.alta + 4}px`;
    this.fogli.clear();
    this.miniature.clear();
    const k = film.miniature.passo;
    this.larghezzaMiniatura = ALTEZZA * film.proporzioni;
    this.tuttiIPassi = [1, 2, 4, 8].filter((p) => p < k).concat([1, 2, 5, 10, 30, 60, 120, 300, 600].map((s) => s * k));
    this.#calcolaPassi();
    const livello = this.passi.indexOf(vista?.passo);
    this.livello = livello < 0 ? this.passi.length - 1 : livello;
    this.#scorriA(vista?.inizio ?? 0);
  }

  // Dal singolo frame fino al livello in cui il film intero riempie esattamente la larghezza.
  #calcolaPassi() {
    const intero = Math.max(1, Math.ceil((this.film.frame * this.larghezzaMiniatura) / this.w));
    this.passi = this.tuttiIPassi.filter((p) => p < intero * 0.8).concat(intero);
  }

  get w() { return this.striscia.clientWidth; }
  get intero() { return this.livello === this.passi.length - 1; } // si vede tutto il film
  get passo() { return this.passi[this.livello]; }
  get px() { return this.larghezzaMiniatura / this.passo; } // pixel per frame
  x(frame) { return (frame - this.inizio) * this.px; }
  bordo(x) { return this.inizio + x / this.px; }
  frameA(x) { return Math.max(0, Math.min(this.film.frame - 1, Math.floor(this.bordo(x)))); }

  mostra(frame, segui) {
    this.frame = frame;
    if (segui) {
      const x = this.x(frame);
      if (x < 0 || x + Math.min(this.px, 40) > this.w) this.#scorriA(frame - (this.w / this.px) * 0.1);
    }
    this.disegna();
  }

  // livelli: la forma d'onda, sempre più riassunta; suoni: gli intervalli [da, a) dove l'audio è stato modificato.
  mostraOnda(livelli, suoni, nota) {
    Object.assign(this, { onda: livelli ?? this.onda, suoni, notaOnda: nota ?? this.notaOnda });
    this.disegna();
  }

  innesta(lista) { this.innesti = lista; this.disegna(); }

  seleziona(selezione) { this.selezione = selezione; this.disegna(); }

  zoom(verso, centro = null) {
    const nuovo = Math.max(0, Math.min(this.passi.length - 1, this.livello - verso));
    if (nuovo === this.livello) return;
    let x = centro ?? this.x(this.frame + 0.5);
    if (x < 0 || x > this.w) x = this.w / 2;
    const fermo = this.bordo(x);
    this.livello = nuovo;
    this.#scorriA(fermo - x / this.px);
    this.azioni.vista();
  }

  inquadra(a, b) {
    const largo = (p) => ((b - a + 1) * this.larghezzaMiniatura) / p;
    const i = this.passi.findIndex((p) => largo(p) <= this.w * 0.9);
    this.livello = i < 0 ? this.passi.length - 1 : i;
    this.#scorriA((a + b + 1) / 2 - this.w / this.px / 2);
    this.azioni.vista();
  }

  #scorriA(inizio) {
    this.inizio = Math.max(0, Math.min(inizio, this.film.frame - this.w / this.px));
    this.disegna();
  }

  #ridimensiona() {
    for (const c of [this.striscia, this.panoramica]) {
      c.width = c.clientWidth * devicePixelRatio;
      c.height = c.clientHeight * devicePixelRatio;
    }
    if (!this.film) return;
    // Chi vedeva il film intero continua a vederlo intero; gli altri restano allo stesso ingrandimento.
    const passo = this.passo, intero = this.intero;
    this.#calcolaPassi();
    this.livello = !intero && this.passi.includes(passo) ? this.passi.indexOf(passo) : this.passi.length - 1;
    this.sfondo = null;
    this.#scorriA(this.inizio);
    this.azioni.vista();
  }

  disegna() {
    if (this.prenotato || !this.film) return;
    this.prenotato = requestAnimationFrame(() => {
      this.prenotato = null;
      this.#disegnaStriscia();
      this.#disegnaPanoramica();
    });
  }

  // --- immagini -----------------------------------------------------------------------------------------------

  #foglio(i) {
    let img = this.fogli.get(i);
    if (img) this.fogli.delete(i);
    else {
      img = new Image();
      img.onload = () => { this.sfondo = null; this.disegna(); };
      img.src = `${this.base}/fogli/${i}.jpg`;
    }
    this.fogli.set(i, img); // in fondo: la Map fa da coda, si buttano i meno usati
    if (this.fogli.size > 48) this.fogli.delete(this.fogli.keys().next().value);
    return img;
  }

  #daFoglio(g, frame, x, y, w, h) {
    const { passo, lato, larghezza, altezza } = this.film.miniature;
    const i = Math.floor(frame / passo), cella = i % (lato * lato), img = this.#foglio(Math.floor(i / (lato * lato)));
    if (!img.complete || !img.naturalWidth) return;
    g.drawImage(img, (cella % lato) * larghezza, Math.floor(cella / lato) * altezza, larghezza, altezza, x, y, w, h);
  }

  #miniatura(frame) {
    const img = this.miniature.get(frame);
    if (img) return img.complete && img.naturalWidth ? img : null;
    if (!this.coda.includes(frame)) this.coda.push(frame);
    return null;
  }

  // Sei richieste alla volta, e solo per i frame ancora visibili.
  #scarica() {
    this.coda = this.coda.filter((f) => f >= this.inizio - this.passo && f <= this.bordo(this.w));
    while (this.attive < 6 && this.coda.length) {
      const frame = this.coda.shift(), film = this.film, img = new Image();
      this.miniature.set(frame, img);
      if (this.miniature.size > 600) this.miniature.delete(this.miniature.keys().next().value);
      this.attive++;
      const fine = () => { this.attive--; if (film === this.film) this.disegna(); };
      img.onload = fine;
      img.onerror = () => { this.miniature.delete(frame); this.attive--; };
      img.src = `${this.base}/miniature/${frame}.jpg`;
    }
  }

  // --- disegno ------------------------------------------------------------------------------------------------

  #disegnaStriscia() {
    const g = this.striscia.getContext("2d"), { w, px, passo, film, colore } = this, k = film.miniature.passo;
    g.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    g.fillStyle = colore.piano;
    g.fillRect(0, 0, w, RIGHELLO + this.alta + 4);
    const fine = Math.min(film.frame, Math.ceil(this.bordo(w))), y = RIGHELLO;

    for (let f = Math.floor(this.inizio / passo) * passo; f < fine; f += passo) {
      const x = this.x(f), largo = Math.min(passo, film.frame - f) * px;
      g.save();
      g.beginPath();
      g.rect(x, y, largo, ALTEZZA);
      g.clip();
      const esatta = passo < k && f % k > 0; // oltre una miniatura al secondo i fogli non bastano
      const img = esatta ? this.#miniatura(f) : null;
      if (img) g.drawImage(img, x, y, this.larghezzaMiniatura, ALTEZZA);
      else {
        if (esatta) g.globalAlpha = 0.35; // in attesa di quella esatta, la più vicina
        this.#daFoglio(g, f, x, y, this.larghezzaMiniatura, ALTEZZA);
      }
      g.restore();
      if (passo <= 8) { g.fillStyle = "#0009"; g.fillRect(x, y, 1, ALTEZZA); }
    }
    this.#scarica();
    this.#disegnaRighello(g);

    // Gli stacchi si mostrano solo quando sono abbastanza distanti da distinguerli.
    if (film.tagli.length && (film.frame / film.tagli.length) * px > 9) {
      for (const t of film.tagli) {
        const x = Math.round(this.x(t));
        if (x < 0 || x > w) continue;
        g.fillStyle = "#000";
        g.fillRect(x - 2, y, 4, ALTEZZA);
        g.fillStyle = colore.testo;
        g.fillRect(x - 0.5, y - 5, 1, ALTEZZA + 5);
      }
    }
    const { alta } = this;
    if (film.audio) this.#disegnaOnda(g);
    if (this.selezione) {
      const a = this.x(this.selezione.a), b = this.x(this.selezione.b + 1);
      g.fillStyle = "#0008";
      g.fillRect(0, y, Math.max(0, a), alta);
      g.fillRect(b, y, Math.max(0, w - b), alta);
      g.strokeStyle = g.fillStyle = colore.scelta;
      g.lineWidth = 3;
      g.strokeRect(a + 1.5, y + 1.5, Math.max(1, b - a - 3), alta - 3);
      for (const x of [a, b - 6]) { g.fillStyle = colore.scelta; g.fillRect(x, y, 6, alta); g.fillStyle = "#0008"; g.fillRect(x + 2.5, y + ALTEZZA / 2 - 9, 1, 18); }
    }
    g.fillStyle = colore.innesto;
    for (const i of this.innesti) {
      const a = this.x(i.da), b = this.x(i.a + 1);
      if (b > 0 && a < w) g.fillRect(a, y + ALTEZZA - 6, Math.max(3, b - a), 6);
    }
    const x = this.x(this.frame), largo = Math.max(2, px);
    if (px > 12) { g.strokeStyle = "#fff"; g.lineWidth = 2; g.strokeRect(x + 1, y + 1, largo - 2, alta - 2); }
    else { g.fillStyle = "#000"; g.fillRect(x - 1, y, 4, alta); g.fillStyle = "#fff"; g.fillRect(x, 4, 2, y + alta - 4); }
    g.fillStyle = "#fff";
    g.beginPath();
    const c = px > 12 ? x + px / 2 : x + 1;
    g.moveTo(c - 6, y - 9); g.lineTo(c + 6, y - 9); g.lineTo(c, y - 1); g.fill();

    const s = this.striscia, tempo = this.azioni.tempo(this.frame);
    s.setAttribute("aria-valuemax", film.frame - 1);
    s.setAttribute("aria-valuenow", this.frame);
    s.setAttribute("aria-valuetext", `${tempo}, frame ${this.frame}`);
  }

  #disegnaOnda(g) {
    const { w, colore, onda } = this, y = RIGHELLO + ALTEZZA, meta = y + ONDA / 2, normale = new Path2D(), modificata = new Path2D();
    g.fillStyle = "#121212";
    g.fillRect(0, y, w, ONDA);
    const zone = this.suoni.map(([da, a]) => [this.x(da), Math.max(this.x(da) + 2, this.x(a))]).filter(([a, b]) => b > 0 && a < w);
    g.fillStyle = `${colore.suono}2e`;
    for (const [a, b] of zone) g.fillRect(a, y, b - a, ONDA);
    if (!onda) {
      g.font = "12px system-ui";
      g.textBaseline = "middle";
      g.fillStyle = colore.tenue;
      g.fillText(this.notaOnda, 8, meta);
      return;
    }
    // Il livello in cui ogni pixel riassume pochi valori.
    const fitti = PER_FRAME / this.px, l = Math.max(0, Math.min(onda.length - 1, Math.floor(Math.log(fitti) / Math.log(4)))), dati = onda[l], passo = 4 ** l;
    for (let x = 0, z = 0; x < w; x++) {
      const da = Math.floor((this.bordo(x) * PER_FRAME) / passo), a = Math.max(da + 1, Math.ceil((this.bordo(x + 1) * PER_FRAME) / passo));
      if (da >= dati.length) break;
      let v = 0;
      for (let i = da; i < a && i < dati.length; i++) if (dati[i] > v) v = dati[i];
      while (z < zone.length && zone[z][1] <= x) z++;
      const h = Math.max(0.5, (v / 255) * (ONDA / 2 - 3));
      (z < zone.length && zone[z][0] <= x ? modificata : normale).rect(x, meta - h, 1, 2 * h);
    }
    g.fillStyle = "#8b8b8b";
    g.fill(normale);
    g.fillStyle = colore.suono;
    g.fill(modificata);
  }

  #disegnaRighello(g) {
    const fps = this.film.fps[0] / this.film.fps[1], pxSecondo = this.px * fps;
    g.font = "11px system-ui";
    g.textBaseline = "middle";
    if (this.px >= 40) { // si vedono i singoli frame: numeri di frame
      for (let f = Math.floor(this.inizio); f <= this.bordo(this.w) && f < this.film.frame; f++) this.#tacca(g, this.x(f), String(f));
      return;
    }
    const s = [1, 2, 5, 10, 30, 60, 120, 300, 600, 1200, 1800, 3600].find((n) => n * pxSecondo >= 74) ?? 7200;
    for (let t = Math.floor(this.inizio / fps / s) * s; t * pxSecondo <= (this.inizio + this.w / this.px) * this.px; t += s) {
      this.#tacca(g, this.x(t * fps), this.azioni.tempo(t * fps, 0));
    }
  }

  #tacca(g, x, testo) {
    g.fillStyle = "#666";
    g.fillRect(Math.round(x), RIGHELLO - 7, 1, 7);
    g.fillStyle = this.colore.tenue;
    g.fillText(testo, x + 4, RIGHELLO / 2 - 2);
  }

  #disegnaPanoramica() {
    const c = this.panoramica, w = c.clientWidth, h = c.clientHeight, g = c.getContext("2d"), totale = this.film.frame;
    if (!this.sfondo) {
      this.sfondo = Object.assign(document.createElement("canvas"), { width: c.width, height: c.height });
      const s = this.sfondo.getContext("2d"), mw = h * this.film.proporzioni;
      s.scale(devicePixelRatio, devicePixelRatio);
      for (let x = 0; x < w; x += mw) this.#daFoglio(s, Math.min(totale - 1, ((x + mw / 2) / w) * totale), x, 0, mw, h);
    }
    const X = (f) => (f / totale) * w, a = X(this.inizio), b = X(Math.min(totale, this.bordo(this.w)));
    g.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    g.clearRect(0, 0, w, h);
    g.drawImage(this.sfondo, 0, 0, w, h);
    g.fillStyle = "#0006";
    g.fillRect(0, 0, a, h);
    g.fillRect(b, 0, w - b, h);
    if (b - a < w - 1) {
      g.strokeStyle = "#fff";
      g.lineWidth = 1.5;
      g.strokeRect(Math.min(a, w - 5) + 0.75, 0.75, Math.max(4, b - a - 1.5), h - 1.5);
    }
    if (this.selezione) {
      g.fillStyle = this.colore.scelta;
      g.fillRect(X(this.selezione.a), h - 5, Math.max(3, X(this.selezione.b + 1) - X(this.selezione.a)), 5);
    }
    g.fillStyle = this.colore.innesto;
    for (const i of this.innesti) g.fillRect(X(i.da), 0, Math.max(3, X(i.a + 1) - X(i.da)), 4);
    g.fillStyle = this.colore.suono;
    for (const [da, a] of this.suoni) g.fillRect(X(da), 4, Math.max(3, X(a) - X(da)), 4);
    g.fillStyle = "#fff";
    g.fillRect(X(this.frame), 0, 2, h);
  }

  // --- mouse --------------------------------------------------------------------------------------------------

  // I bordi della selezione si agganciano agli stacchi vicini; con Alt no.
  #calamita(bordo, e) {
    bordo = Math.max(0, Math.min(this.film.frame, bordo));
    if (!e.altKey) for (const t of [...this.film.tagli, this.frame]) if (Math.abs(t - bordo) * this.px < CALAMITA) return t;
    return Math.round(bordo);
  }

  #presa(x, y) {
    if (!this.selezione || y < RIGHELLO) return null;
    const da = Math.abs(x - this.x(this.selezione.a) - 3), db = Math.abs(x - this.x(this.selezione.b + 1) + 3);
    if (Math.min(da, db) > PRESA) return null;
    return da < db ? "a" : "b";
  }

  #ascolta() {
    const s = this.striscia, pos = (e) => [e.offsetX, e.offsetY];
    let gesto = null, rullo = 0;

    const muovi = (e, x) => {
      const n = this.film.frame;
      if (gesto.tipo === "scorri") return this.azioni.vai(this.frameA(x));
      if (gesto.tipo === "forse") {
        if (Math.abs(x - gesto.x) < 4) return;
        gesto.tipo = "nuova";
      }
      const bordo = this.#calamita(this.bordo(x), e);
      let { a, b } = gesto.tipo === "nuova" ? {} : this.selezione;
      if (gesto.tipo === "nuova") [a, b] = bordo > gesto.bordo ? [gesto.frame, bordo - 1] : [bordo, gesto.frame];
      else if (gesto.tipo === "a") a = Math.min(bordo, b);
      else b = Math.max(bordo - 1, a);
      a = Math.max(0, Math.min(a, b));
      b = Math.min(n - 1, Math.max(a, b));
      const lato = gesto.tipo === "nuova" ? (bordo > gesto.bordo ? "b" : "a") : gesto.tipo;
      this.azioni.seleziona({ a, b });
      this.azioni.vai(lato === "a" ? a : b);
    };

    s.addEventListener("pointerdown", (e) => {
      if (!this.film || e.button) return;
      const [x, y] = pos(e);
      s.setPointerCapture(e.pointerId);
      const inizio = this.#calamita(this.bordo(x), e);
      gesto = { tipo: y < RIGHELLO ? "scorri" : this.#presa(x, y) ?? "forse", x, frame: this.frameA(x), bordo: this.bordo(x), e };
      // Se si parte vicino a uno stacco, la selezione comincia dallo stacco.
      if (gesto.tipo === "forse" && this.film.tagli.includes(inizio)) gesto.frame = inizio;
      if (gesto.tipo === "scorri") this.azioni.vai(gesto.frame);
      gesto.timer = setInterval(() => { // trascinando oltre il bordo la timeline scorre
        const x = gesto.e.offsetX, fuori = x < 0 ? x : x > this.w ? x - this.w : 0;
        if (!fuori || gesto.tipo === "forse") return;
        this.#scorriA(this.inizio + Math.max(-60, Math.min(60, fuori)) / this.px / 2);
        muovi(gesto.e, Math.max(0, Math.min(this.w, x)));
      }, 40);
    });
    s.addEventListener("pointermove", (e) => {
      if (!this.film) return;
      if (gesto) { gesto.e = e; muovi(e, Math.max(0, Math.min(this.w, e.offsetX))); return; }
      s.style.cursor = this.#presa(...pos(e)) ? "ew-resize" : e.offsetY < RIGHELLO ? "col-resize" : "default";
    });
    const fine = (e) => {
      if (!gesto) return;
      clearInterval(gesto.timer);
      const { tipo, frame } = gesto;
      gesto = null;
      if (tipo === "forse" && e.type === "pointerup") this.azioni.vai(this.frameA(e.offsetX));
      else this.azioni.vista();
    };
    s.addEventListener("pointerup", fine);
    s.addEventListener("pointercancel", fine);
    s.addEventListener("dblclick", (e) => { if (this.film && e.offsetY >= RIGHELLO) this.azioni.inquadratura(this.frameA(e.offsetX)); });
    s.addEventListener("wheel", (e) => {
      if (!this.film) return;
      e.preventDefault();
      if (e.ctrlKey || e.metaKey) { // pizzico sul trackpad
        rullo += e.deltaY;
        if (Math.abs(rullo) > 24) { this.zoom(rullo < 0 ? 1 : -1, e.offsetX); rullo = 0; }
        return;
      }
      this.#scorriA(this.inizio + (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) / this.px);
      this.azioni.vista();
    }, { passive: false });

    const p = this.panoramica;
    const salta = (e) => {
      const f = Math.max(0, Math.min(1, e.offsetX / p.clientWidth)) * (this.film.frame - 1);
      this.#scorriA(f - this.w / this.px / 2);
      this.azioni.vai(f);
    };
    p.addEventListener("pointerdown", (e) => { if (!this.film) return; p.setPointerCapture(e.pointerId); salta(e); });
    p.addEventListener("pointermove", (e) => { if (this.film && p.hasPointerCapture(e.pointerId)) salta(e); });
  }
}

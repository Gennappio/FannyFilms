// I video dell'utente: importarli, sceglierne una parte, metterla al posto della selezione.
import { $, api, avvisa, durata, el, invia, migliaia } from "/web/comune.js";
import { Cercatore } from "/web/lettore.js";
import { eUnSuono } from "/web/suono.js";

export class Spezzoni {
  constructor(contesto) {
    Object.assign(this, { contesto, lista: [], aperto: null, selezione: null });
    $("importa-spezzoni").onclick = () => this.#scegli();
    $("torna-spezzoni").onclick = () => this.#chiudi();
    $("uso-spezzone").onsubmit = (e) => { e.preventDefault(); this.#sostituisci(); };
    $("seleziona-da-qui").onclick = () => this.#selezionaDaQui();
    $("ritmo").onchange = $("quadro").onchange = () => this.#descrivi();
    $("inizio-spezzone").oninput = () => { this.#ordina("inizio"); this.#guarda(this.inizio); };
    $("fine-spezzone").oninput = () => { this.#ordina("fine"); this.#guarda(this.fine); };
    const video = $("vista-spezzone");
    this.cercatore = new Cercatore(video);
    video.onclick = () => (video.paused ? video.play() : video.pause());
    video.ontimeupdate = () => { if (!video.paused && video.currentTime >= this.ultimoIstante) { video.pause(); this.#guarda(this.inizio); } };
    this.#trascinamento();
    this.aggiorna();
  }

  get inizio() { return Number($("inizio-spezzone").value); }
  get fine() { return Number($("fine-spezzone").value); }
  get adatta() { return $("ritmo").value === "adatta"; }

  // --- raccolta -----------------------------------------------------------------------------------------------

  async aggiorna() {
    clearTimeout(this.sveglia);
    try { this.lista = await api("/api/spezzoni"); }
    catch { this.sveglia = setTimeout(() => this.aggiorna(), 3000); return; }
    const testo = JSON.stringify(this.lista);
    if (testo !== this.ultimo) {
      this.ultimo = testo;
      $("elenco-spezzoni").replaceChildren(...this.lista.map((s) => this.#voce(s)));
    }
    if (this.lista.some((s) => s.stato === "in corso")) this.sveglia = setTimeout(() => this.aggiorna(), 500);
  }

  #voce(s) {
    const togli = el("button", { textContent: s.stato === "in corso" ? "Annulla" : "Elimina", title: "Il tuo file originale resta dov'è", onclick: async (e) => {
      e.target.disabled = true;
      try { await api(`/api/spezzoni/${s.id}`, { method: "DELETE" }); } catch (x) { avvisa(x.message); e.target.disabled = false; }
      this.aggiorna();
    } });
    if (s.stato) {
      const barra = el("progress", s.avanzamento ? { value: s.avanzamento } : {});
      barra.setAttribute("aria-label", "Importazione");
      return el("article", { className: "versione" }, el("strong", { textContent: s.nome }),
        s.errore ? el("p", { className: "errore", textContent: s.errore }) : barra,
        s.fase ? el("p", { className: "tenue", textContent: `${s.fase}.` }) : "", el("div", { className: "azioni" }, togli));
    }
    const { lato, larghezza, altezza } = s.miniature, poster = el("button", { className: "poster", title: "Usa nel film", onclick: () => this.apri(s) });
    poster.setAttribute("aria-label", `Usa ${s.nome}`);
    poster.style.cssText = `background-image: url(/api/spezzoni/${s.id}/fogli/0.jpg); background-size: ${lato * 100}% ${lato * 100}%; aspect-ratio: ${larghezza} / ${altezza}; width: ${Math.min(112, Math.round((84 * larghezza) / altezza))}px`;
    return el("article", { className: "versione spezzone" }, poster, el("div", {},
      el("strong", { textContent: s.nome }),
      el("p", { className: "tenue", textContent: `${durata(this.#secondi(s, s.frame))}, ${s.larghezza}×${s.altezza}` }),
      el("div", { className: "azioni" }, el("button", { textContent: "Usa nel film…", onclick: () => this.apri(s) }), togli)));
  }

  #secondi(s, frame) { return (frame * s.fps[1]) / s.fps[0]; }

  async #scegli() {
    try {
      const { percorsi } = await invia("/api/scegli", { cosa: "spezzoni" });
      if (percorsi.length) await invia("/api/spezzoni", { percorsi });
    } catch (e) { avvisa(e.message); }
    this.aggiorna();
  }

  #trascinamento() {
    let dentro = 0;
    const conFile = (e) => e.dataTransfer?.types.includes("Files");
    const mostra = (si) => { $("rilascio").hidden = !si; };
    addEventListener("dragenter", (e) => { if (conFile(e)) { e.preventDefault(); dentro++; mostra(true); } });
    addEventListener("dragover", (e) => { if (conFile(e)) e.preventDefault(); });
    addEventListener("dragleave", (e) => { if (conFile(e) && --dentro <= 0) { dentro = 0; mostra(false); } });
    addEventListener("drop", (e) => {
      if (!conFile(e)) return;
      e.preventDefault();
      dentro = 0;
      mostra(false);
      if (document.querySelector("dialog[open]")) return avvisa("Per un film intero usa «Importa un altro film»: qui si trascinano gli spezzoni, dopo averne aperto uno.");
      const file = [...e.dataTransfer.files], suoni = file.filter(eUnSuono), video = file.filter((f) => !eUnSuono(f));
      if (video.length) this.carica(video);
      if (suoni.length) this.contesto.suoni(suoni);
    });
  }

  async carica(file) {
    this.contesto.scheda("spezzoni");
    for (const f of file) {
      try { await api(`/api/spezzoni/carica?nome=${encodeURIComponent(f.name)}`, { method: "POST", body: f }); }
      catch (e) { avvisa(e.message); }
      this.aggiorna();
    }
  }

  // --- uso di uno spezzone --------------------------------------------------------------------------------------

  apri(s, prima = {}) {
    this.aperto = s;
    $("raccolta-spezzoni").hidden = true;
    $("uso-spezzone").hidden = false;
    $("nome-spezzone").textContent = s.nome;
    const video = $("vista-spezzone");
    video.src = `/api/spezzoni/${s.id}/copia.mp4`;
    video.style.aspectRatio = Math.max(1, s.proporzioni);
    this.cercatore.fps = s.fps[0] / s.fps[1];
    for (const id of ["inizio-spezzone", "fine-spezzone"]) $(id).max = s.frame - 1;
    $("inizio-spezzone").value = prima.inizio ?? 0;
    $("fine-spezzone").value = prima.fine ?? s.frame - 1;
    $("ritmo").value = prima.ritmo ?? "reale";
    $("quadro").value = prima.quadro ?? "riempi";
    this.#guarda(this.inizio);
    $("inizio-spezzone").focus();
  }

  riusa(v) {
    const s = this.lista.find((x) => x.id === v.spezzone);
    if (!s) return avvisa("Questo video non è più tra gli spezzoni: importalo di nuovo.");
    this.contesto.seleziona({ a: v.da, b: v.a });
    this.contesto.scheda("spezzoni");
    this.apri(s, v);
  }

  #chiudi() {
    this.aperto = null;
    $("vista-spezzone").removeAttribute("src");
    $("vista-spezzone").load();
    $("raccolta-spezzoni").hidden = false;
    $("uso-spezzone").hidden = true;
  }

  seleziona(selezione) { this.selezione = selezione; this.#descrivi(); }

  #ordina(mosso) {
    if (this.fine <= this.inizio) {
      if (mosso === "inizio") $("fine-spezzone").value = this.inizio + 1; else $("inizio-spezzone").value = this.fine - 1;
    }
  }

  #guarda(n) { $("vista-spezzone").pause(); this.cercatore.cerca(n); this.#descrivi(); }

  get ultimoIstante() { return this.#secondi(this.aperto, (this.adatta ? this.fine : this.aperto.frame - 1) + 0.5); }

  // Quanti frame del film si possono coprire da 'inizio' alla fine del video, senza cambiarne la velocità.
  #coperti() {
    const s = this.aperto, f = this.contesto.film(), rapporto = (s.fps[0] / s.fps[1]) / (f.fps[0] / f.fps[1]);
    return Math.max(1, Math.floor((s.frame - this.inizio) / (Math.abs(rapporto - 1) < 0.005 ? 1 : rapporto) + 0.01));
  }

  #descrivi() {
    const s = this.aperto, film = this.contesto.film();
    if (!s || !film) return;
    const { tempo } = this.contesto, istante = (n) => this.#secondi(s, n).toLocaleString("it", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " s";
    $("riga-fine").hidden = !this.adatta;
    $("testo-inizio").textContent = istante(this.inizio);
    $("testo-fine").textContent = istante(this.fine);
    $("sostituisci").disabled = !this.selezione || this.inviando;
    if (!this.selezione) {
      $("nota-spezzone").textContent = "Seleziona sulla timeline il pezzo di film da sostituire.";
      return;
    }
    const { a, b } = this.selezione, n = b - a + 1, coperti = this.adatta ? n : Math.min(n, this.#coperti()), fine = a + coperti - 1;
    let nota = `Prende il posto del film da ${tempo(a)} a ${tempo(fine)} (${migliaia.format(coperti)} frame).`;
    if (coperti < n) nota += " Il video finisce prima della selezione: il resto del film non cambia.";
    if (this.adatta) {
      const x = this.#secondi(s, this.fine - this.inizio + 1) / ((n * film.fps[1]) / film.fps[0]);
      if (Math.abs(x - 1) > 0.01) nota += ` Il video va a ${x.toLocaleString("it", { maximumFractionDigits: 2 })}× della sua velocità.`;
    }
    $("nota-spezzone").textContent = `${nota} L'audio resta quello del film.`;
  }

  #selezionaDaQui() {
    const film = this.contesto.film(), a = this.contesto.frame();
    const usati = this.adatta ? Math.round((this.#secondi(this.aperto, this.fine - this.inizio + 1) * film.fps[0]) / film.fps[1]) : this.#coperti();
    this.contesto.seleziona({ a, b: Math.min(film.frame - 1, a + Math.max(1, usati) - 1) }, true);
  }

  async #sostituisci() {
    const { a, b } = this.selezione;
    this.inviando = true;
    this.#descrivi();
    try {
      const r = await invia(`/api/film/${this.contesto.film().id}/spezzone`, { spezzone: this.aperto.id, da: a, a: b, inizio: this.inizio,
        fine: this.adatta ? this.fine : this.aperto.frame - 1, ritmo: $("ritmo").value, quadro: $("quadro").value });
      this.#chiudi();
      this.contesto.creata(r);
    } catch (e) { avvisa(e.message); }
    this.inviando = false;
    this.#descrivi();
  }
}

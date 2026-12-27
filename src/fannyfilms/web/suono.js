// L'audio del film: taglia, copia, incolla, i suoni importati e la forma d'onda. Le immagini restano dove sono.
import { $, api, avvisa, conta, durata, el, invia } from "/web/comune.js";

const PER_FRAME = 8, A_PEZZI = 2000; // valori della forma d'onda per frame; frame chiesti alla volta
const AUDIO = /\.(mp3|m4a|aac|wav|aiff?|flac|og[ga]|opus|wma|e?ac3|dts|mka|caf|m4b|mp2|amr)$/i;
export const eUnSuono = (file) => file.type.startsWith("audio/") || AUDIO.test(file.name);

export class Suono {
  constructor(contesto) {
    Object.assign(this, { contesto, film: null, stato: null, selezione: null, suoni: [], giro: 0 });
    const comandi = { taglia: () => this.taglia(), copia: () => this.copia(), incolla: () => this.incolla(), annulla: () => this.annulla(),
      importa: () => this.#scegli(), esporta: () => this.contesto.esporta() };
    for (const [nome, azione] of Object.entries(comandi)) $(`audio-${nome}`).onclick = azione;
    this.prova = new Audio();
    this.prova.onended = this.prova.onpause = () => this.#disegnaSuoni();
  }

  async carica(film) {
    Object.assign(this, { film, stato: null, originale: null });
    this.prova.pause();
    this.#mostra();
    try {
      const [stato, suoni] = await Promise.all([api(`/api/film/${film.id}/audio`), api("/api/suoni")]);
      if (film !== this.film) return;
      this.suoni = suoni;
      this.#nuovo(stato);
      this.#disegnaSuoni();
    } catch { if (film === this.film) $("nota-audio").textContent = "L'app è stata aggiornata: riavviala per lavorare sull'audio."; }
  }

  get muto() { return !this.stato?.tracce.length; }

  // --- comandi ------------------------------------------------------------------------------------------------

  async #agisci(dati, detto = "") {
    if (this.muto) return avvisa(this.stato ? "Questo film non ha una traccia audio." : "L'audio non è ancora pronto.");
    const film = this.film;
    try {
      const stato = await invia(`/api/film/${film.id}/audio`, dati);
      if (film !== this.film) return;
      this.#nuovo(stato);
      if (detto) avvisa(detto, true);
    } catch (e) { avvisa(e.message); }
  }

  #conSelezione(azione, detto) {
    if (!this.selezione) return avvisa("Seleziona prima un pezzo sulla timeline.");
    const { a, b } = this.selezione;
    return this.#agisci({ azione, da: a, a: b }, `${detto}: ${this.#secondi(b - a + 1)}.`);
  }

  taglia() { return this.#conSelezione("taglia", "Audio tagliato"); }
  copia() { return this.#conSelezione("copia", "Audio copiato"); }
  incolla() { return this.#agisci({ azione: "incolla", ...this.punto }, this.stato?.appunti ? `Audio incollato da ${this.contesto.tempo(this.punto.da)}.` : ""); }
  annulla() { return this.#agisci({ azione: "annulla" }, "Ultima modifica annullata."); }

  // Se il cursore è dentro la selezione si lavora su quella, altrimenti dal cursore in poi.
  get punto() {
    const n = this.contesto.frame(), s = this.selezione;
    return s && n >= s.a && n <= s.b ? { da: s.a, a: s.b } : { da: n };
  }

  seleziona(selezione) { this.selezione = selezione; this.descrivi(); }

  #secondi(frame) {
    const s = (frame * this.film.fps[1]) / this.film.fps[0];
    return s < 60 ? `${s.toLocaleString("it", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} s` : durata(s);
  }

  // Chiamata anche a ogni frame: dice da dove si incollerebbe adesso.
  descrivi() {
    if (!this.stato) return;
    const { tempo } = this.contesto, { da, a } = this.punto, { appunti } = this.stato;
    const dove = a === undefined ? `da ${tempo(da)}, dove sei ora` : `sulla selezione, da ${tempo(da)} a ${tempo(a)}`;
    const testo = this.muto ? "Questo film non ha una traccia audio."
      : (appunti ? `Negli appunti: ${this.#secondi(appunti.a - appunti.da + 1)} presi da ${tempo(appunti.da)}. ` : this.suoni.length ? "" : "Seleziona un pezzo sulla timeline e taglia o copia il suono: le immagini restano dove sono.")
        + (appunti || this.suoni.length ? `Si incolla ${dove}.` : "");
    if (testo !== $("nota-audio").textContent) $("nota-audio").textContent = testo;
    $("audio-taglia").disabled = $("audio-copia").disabled = this.muto || !this.selezione;
    $("audio-incolla").disabled = this.muto || !appunti;
    $("audio-annulla").disabled = !this.stato.annullabile;
    $("audio-importa").disabled = $("audio-esporta").disabled = this.muto;
  }

  // --- modifiche ----------------------------------------------------------------------------------------------

  #nuovo(stato) {
    const cambiata = stato.versione !== this.stato?.versione;
    this.stato = stato;
    this.#mostra();
    if (!cambiata) return;
    this.contesto.cambiato(stato);
    this.#onda();
  }

  #mostra() {
    const m = [...(this.stato?.modifiche ?? [])].sort((x, y) => x.da - y.da);
    conta("tab-audio", "Audio", m.length);
    for (const b of document.querySelectorAll("#pan-audio .comandi-audio button")) b.disabled = !this.stato;
    $("nota-audio").textContent = "";
    $("elenco-modifiche").replaceChildren(...m.map((x) => this.#voce(x)));
    this.descrivi();
  }

  #voce(m) {
    const { tempo } = this.contesto, { cosa } = m;
    const come = el("select", { title: "Se si sente al posto dell'audio del film, o insieme", onchange: (e) => this.#agisci({ azione: "insieme", modifica: m.id, insieme: e.target.value === "si" }) },
      el("option", { value: "no", textContent: "Al posto dell'audio" }), el("option", { value: "si", textContent: "Insieme all'audio" }));
    come.setAttribute("aria-label", "Come si sente");
    come.value = m.insieme ? "si" : "no";
    return el("article", { className: "versione suono" },
      el("div", { className: "testa" }, el("strong", { textContent: `Da ${tempo(m.da)} a ${tempo(m.a + 1)}` })),
      el("p", { className: "prompt", textContent: !cosa ? "Silenzio" : cosa.tipo === "film" ? `Audio del film da ${tempo(cosa.da)}` : cosa.nome }),
      el("div", { className: "azioni" },
        el("button", { textContent: "Ascolta", title: "Riproduce il punto con un po' di contesto", onclick: () => this.contesto.ascolta(m) }),
        cosa ? come : "", el("button", { textContent: "Togli", onclick: () => this.#agisci({ azione: "togli", modifica: m.id }) })));
  }

  // --- suoni importati ----------------------------------------------------------------------------------------

  async #scegli() {
    try {
      const { percorsi } = await invia("/api/scegli", { cosa: "suoni" });
      if (percorsi.length) await this.#importando(() => invia("/api/suoni", { percorsi }));
    } catch (e) { avvisa(e.message); }
  }

  // File trascinati nella pagina.
  async porta(file) {
    this.contesto.scheda("audio");
    for (const f of file) await this.#importando(() => api(`/api/suoni/carica?nome=${encodeURIComponent(f.name)}`, { method: "POST", body: f }));
  }

  async #importando(lavora) {
    const b = $("audio-importa");
    b.disabled = true;
    b.textContent = "Importo…";
    try { await lavora(); } catch (e) { avvisa(e.message); }
    b.textContent = "Importa…";
    b.disabled = false;
    await this.#aggiornaSuoni();
  }

  async #aggiornaSuoni() {
    try { this.suoni = await api("/api/suoni"); } catch (e) { return avvisa(e.message); }
    this.#disegnaSuoni();
    this.descrivi();
  }

  #disegnaSuoni() {
    $("titolo-suoni").hidden = !this.suoni.length;
    $("elenco-suoni").replaceChildren(...this.suoni.map((s) => {
      const src = `/api/suoni/${s.id}/suono.flac`, suona = !this.prova.paused && this.prova.src.endsWith(src);
      return el("article", { className: "versione" },
        el("div", { className: "testa" }, el("strong", { textContent: s.nome }), el("span", { textContent: durata(s.secondi) })),
        el("div", { className: "azioni" },
          el("button", { textContent: "Incolla nel film", title: "Dal punto in cui sei, oppure sulla selezione", onclick: () => { const { punto } = this; this.#agisci({ azione: "inserisci", suono: s.id, ...punto }, `${s.nome} incollato da ${this.contesto.tempo(punto.da)}.`); } }),
          el("button", { textContent: suona ? "Ferma" : "Ascolta", onclick: () => {
            if (suona) return this.prova.pause();
            this.contesto.ferma();
            this.prova.src = src;
            this.prova.play().then(() => this.#disegnaSuoni()).catch(() => {});
          } }),
          el("button", { textContent: "Elimina", title: "Il tuo file originale resta dov'è", onclick: async () => {
            if (suona) this.prova.pause();
            try { await api(`/api/suoni/${s.id}`, { method: "DELETE" }); } catch (e) { avvisa(e.message); }
            this.#aggiornaSuoni();
          } })));
    }));
  }

  // --- forma d'onda -------------------------------------------------------------------------------------------

  async #onda() {
    const giro = ++this.giro, { film, stato } = this, base = `/api/film/${film.id}/audio/onda`;
    if (this.muto) return;
    const leggi = async (indirizzo) => {
      const r = await fetch(indirizzo);
      if (!r.ok) throw new Error();
      return new Uint8Array(await r.arrayBuffer());
    };
    try {
      this.originale ??= await leggi(base);
      if (giro !== this.giro) return;
      const dati = this.originale.slice();
      for (const [da, a] of stato.zone) {
        for (let k = da; k < a; k += A_PEZZI) {
          const pezzo = await leggi(`${base}?da=${k}&a=${Math.min(a, k + A_PEZZI)}`);
          if (giro !== this.giro) return;
          dati.set(pezzo, k * PER_FRAME);
        }
      }
      this.contesto.onda(livelli(dati), stato.zone);
    } catch { if (giro === this.giro) this.contesto.onda(null, stato.zone, "Forma d'onda non disponibile"); }
  }
}

// La stessa forma d'onda sempre più riassunta (ogni livello, quattro valori in uno): così disegnarla da lontano è veloce.
function livelli(dati) {
  const tutti = [dati];
  while (tutti.at(-1).length > 4000) {
    const p = tutti.at(-1), n = new Uint8Array(Math.ceil(p.length / 4));
    for (let i = 0, k = 0; i < p.length; i += 4, k++) n[k] = Math.max(p[i], p[i + 1] ?? 0, p[i + 2] ?? 0, p[i + 3] ?? 0);
    tutti.push(n);
  }
  return tutti;
}

// La finestra per salvare il film, un solo spezzone o solo l'audio: nome, formato, cartella, avanzamento.
import { $, api, avvisa, durata, el, invia } from "/web/comune.js";

const giga = (b) => (b < 1e9 ? `${Math.max(1, Math.round(b / 1e6))} MB` : `${(b / 1e9).toLocaleString("it", { maximumFractionDigits: b < 1e10 ? 1 : 0 })} GB`);

const PER_SPEZZONE = {
  mkv: "Come nel film, nello stesso tipo di file.",
  mp4: "Come nel film. Per QuickTime, telefoni e TV recenti.",
  h264: "Si apre ovunque, anche sui dispositivi vecchi.",
  prores: "Per continuare in Final Cut, Premiere o DaVinci.",
};
const GENERATO = { nome: "originale", etichetta: "File generato", estensione: ".mp4", descrizione: "La clip com'è arrivata da Higgsfield, non adattata al film e senza il suo audio.", escluse: [] };

export class Esporta {
  constructor(contesto) {
    Object.assign(this, { contesto, film: null, dati: null, usate: 0, stato: null, versione: null, soloAudio: false });
    $("apri-esporta").onclick = () => this.apri();
    $("chiudi-esporta").onclick = () => $("esporta").close();
    $("esportazione").onsubmit = (e) => { e.preventDefault(); this.#parti(); };
    $("completa").onchange = $("traccia-audio").onchange = () => this.#descrivi();
    $("tratto-audio").onchange = () => { $("nome-file").value = this.#nomeAudio(); this.#descrivi(); };
    $("cambia-cartella").onclick = async () => {
      try {
        const { percorsi: [scelta] } = await invia("/api/scegli", { cosa: "cartella" });
        if (scelta) localStorage.setItem("cartella", scelta);
      } catch (e) { avvisa(e.message); }
      this.#descrivi();
    };
  }

  carica(film) {
    Object.assign(this, { film, dati: null, stato: null, visto: null, versione: null, soloAudio: false, nomeFilm: `${film.nome} - modificato` });
    $("nome-file").value = this.nomeFilm;
    $("apri-esporta").hidden = false;
  }

  // Tra quali formati si sceglie: per uno spezzone generato c'è anche il file di partenza.
  get formati() {
    if (this.soloAudio) return this.dati.audio;
    if (!this.versione) return this.dati?.formati ?? [];
    const comuni = this.dati.formati.map((f) => ({ ...f, descrizione: PER_SPEZZONE[f.nome], escluse: [], peso: null }));
    return this.versione.modo === "spezzone" ? comuni : [...comuni, GENERATO];
  }
  get ricordo() { return this.soloAudio ? "formato-audio" : this.versione ? "formato-spezzone" : "formato"; }
  get formato() { return this.formati.find((f) => f.nome === document.querySelector("[name=formato]:checked")?.value); }
  get cartella() { return localStorage.getItem("cartella"); }

  get modificheAudio() { return this.contesto.audio()?.modifiche.length ?? 0; }
  // Quale audio si salva: primo e ultimo frame.
  get tratto() {
    const s = this.contesto.selezione();
    return s && $("tratto-audio").value === "selezione" ? { da: s.a, a: s.b } : { da: 0, a: this.film.frame - 1 };
  }

  #punto(da, a) { return `${this.contesto.tempo(da, 0)}-${this.contesto.tempo(a, 0)}`.replaceAll(":", "."); }
  #nomeAudio() { const { da, a } = this.tratto; return `${this.film.nome} - audio${a - da + 1 < this.film.frame ? ` ${this.#punto(da, a)}` : ""}`; }

  aggiornaAudio() { if ($("esporta").open) this.#descrivi(); }

  // Senza 'versione' salva tutto il film; con soloAudio, il suono della selezione o di tutto il film.
  async apri(versione = null, soloAudio = false) {
    if (!this.film || document.querySelector("dialog[open]")) return;
    if ((versione || soloAudio) && this.stato?.stato === "in corso") return avvisa("Aspetta che finisca il salvataggio in corso.");
    if (this.stato?.stato !== "in corso") Object.assign(this, { visto: this.stato ?? this.visto, stato: null }); // l'esito dell'altra volta non interessa più
    const film = this.film;
    try { this.dati ??= await api(`/api/film/${film.id}/formati`); } catch (e) { return avvisa(e.message); }
    if (film !== this.film || $("esporta").open) return;
    if (versione && !this.dati.spezzoni) return avvisa("L'app è stata aggiornata: riavviala per salvare un solo spezzone.");
    if (soloAudio && !this.dati.audio) return avvisa("L'app è stata aggiornata: riavviala per salvare l'audio.");
    if (!this.versione && !this.soloAudio) this.nomeFilm = $("nome-file").value || this.nomeFilm; // il nome già scritto per il film non si perde
    Object.assign(this, { versione, soloAudio });
    if (soloAudio) this.#preparaAudio();
    $("nome-file").value = soloAudio ? this.#nomeAudio() : versione ? `${film.nome} - spezzone ${this.#punto(versione.da, versione.a)} v${versione.numero}` : this.nomeFilm;
    const prima = localStorage.getItem(this.ricordo) ?? (versione ? "h264" : null);
    $("formati").replaceChildren($("formati").firstElementChild, ...this.formati.map((f) => {
      const scelta = el("input", { type: "radio", name: "formato", value: f.nome, checked: f.nome === prima, onchange: () => { localStorage.setItem(this.ricordo, f.nome); this.#descrivi(); } });
      return el("label", { className: "formato" }, scelta, el("span", {}, el("strong", { textContent: f.etichetta }), el("small", { textContent: f.descrizione })),
        f.peso ? el("span", { className: "tenue", textContent: `circa ${giga(f.peso)}` }) : "");
    }));
    if (!this.formato) document.querySelector("[name=formato]").checked = true;
    this.#mostra();
    $("esporta").showModal();
  }

  #preparaAudio() {
    const { tracce } = this.contesto.audio(), scelta = $("traccia-audio").value, lingue = new Intl.DisplayNames("it", { type: "language" });
    const nome = (t, i) => { try { return t.lingua === "-" || t.lingua === "und" ? `Traccia ${i + 1}` : lingue.of(t.lingua); } catch { return t.lingua; } };
    $("traccia-audio").replaceChildren(...tracce.map((t, i) => el("option", { value: t.i, textContent: nome(t, i) })));
    if (tracce.some((t) => String(t.i) === scelta)) $("traccia-audio").value = scelta;
    $("riga-traccia").hidden = tracce.length < 2;
    $("tratto-audio").options[0].disabled = !this.contesto.selezione();
    $("tratto-audio").value = this.contesto.selezione() ? "selezione" : "tutto";
  }

  // Chiamata a ogni aggiornamento: quante sostituzioni ci sono e a che punto è l'esportazione.
  segui(usate, stato) {
    Object.assign(this, { usate, stato });
    if (stato && this.visto && stato.file === this.visto.file && stato.stato === this.visto.stato) this.stato = null;
    const corso = stato?.stato === "in corso";
    $("apri-esporta").textContent = corso ? `Esporto ${Math.round(stato.avanzamento * 100)}%` : "Esporta film…";
    if (this.correva && !corso && !$("esporta").open) {
      if (stato?.stato === "pronta") avvisa(`${stato.file} è pronto.`, true);
      else if (stato?.stato === "errore") avvisa(`Esportazione non riuscita. ${stato.errore}`);
    }
    this.correva = corso;
    this.#mostra();
  }

  #descrivi() {
    const f = this.formato, v = this.versione, modifiche = this.modificheAudio;
    if (!f) return;
    $("cosa-audio").hidden = !this.soloAudio;
    if (this.soloAudio) {
      const { da, a } = this.tratto, secondi = ((a - da + 1) * this.film.fps[1]) / this.film.fps[0], tutto = a - da + 1 === this.film.frame;
      const canali = this.contesto.audio().tracce.find((t) => String(t.i) === $("traccia-audio").value)?.canali ?? 2, peso = secondi * 48000 * 3 * canali;
      $("riassunto-esporta").textContent = tutto ? `L'audio di tutto il film, ${durata(secondi)}.` : `L'audio da ${this.contesto.tempo(da)} a ${this.contesto.tempo(a + 1)}.`;
      $("nota-esporta").textContent = (modifiche ? "Con le tue modifiche." : "Com'è nel film.") + (f.nome === "wav" && peso > 1e8 ? ` Il file peserà circa ${giga(peso)}.` : "");
      $("riga-completa").hidden = true;
      $("conferma-esporta").disabled = false;
    }
    if (v) {
      const { tempo } = this.contesto;
      $("riassunto-esporta").textContent = `Solo il pezzo da ${tempo(v.da)} a ${tempo(v.a)}, versione ${v.numero}.`;
      $("nota-esporta").textContent = f === GENERATO ? "È il file di partenza: può avere un audio suo, creato dal modello."
        : "Com'è nel film, con l'audio di quel punto. Senza sottotitoli.";
      $("riga-completa").hidden = true;
      $("conferma-esporta").disabled = false;
    }
    $("estensione").textContent = f.estensione;
    $("cartella").textContent = $("cartella").title = this.cartella ?? this.dati.cartella;
    if (v || this.soloAudio) return;
    const niente = !this.usate && !modifiche, inutile = niente && f.nome === "mkv" && this.dati.mkv;
    const cosa = [this.usate && (this.usate === 1 ? "la tua sostituzione" : `le tue ${this.usate} sostituzioni`),
      modifiche && (modifiche === 1 ? "una modifica all'audio" : `${modifiche} modifiche all'audio`)].filter(Boolean).join(" e ");
    $("riassunto-esporta").textContent = niente ? "Non hai ancora cambiato nulla: puoi comunque salvare il film in un altro formato." : `Il film intero, con ${cosa}.`;
    $("riga-completa").hidden = f.ricodifica || niente;
    const note = [];
    if (inutile) note.push("Sarebbe identico all'originale: scegli un altro formato.");
    if (f.escluse.length) note.push(`Non entrano in questo formato: ${f.escluse.join(", ")}.`);
    if (f.ricodifica || (!niente && $("completa").checked)) note.push("Per un film intero può volerci parecchio: nel frattempo puoi continuare a lavorare.");
    $("nota-esporta").textContent = note.join(" ");
    $("conferma-esporta").disabled = inutile;
  }

  #mostra() {
    const e = this.stato, corso = e?.stato === "in corso", fatto = e?.stato === "pronta";
    const [spezzone, audio] = corso || fatto ? [e.versione, e.solo_audio] : [this.versione, this.soloAudio];
    $("titolo-esporta").textContent = audio ? "Esporta l'audio" : spezzone ? "Salva lo spezzone" : "Esporta il film";
    $("conferma-esporta").textContent = this.versione ? "Salva" : "Esporta";
    $("esportazione").hidden = corso || fatto;
    $("conferma-esporta").hidden = corso || fatto;
    $("stato-esportazione").replaceChildren(...this.#esito(e, corso));
    this.#descrivi();
  }

  #esito(e, corso) {
    if (!e || e.stato === "annullata") return [];
    if (e.stato === "errore") return [el("p", { className: "errore", textContent: e.errore })];
    if (corso) {
      const barra = el("progress", { value: e.avanzamento });
      barra.setAttribute("aria-label", "Esportazione");
      const mancano = e.avanzamento > 0.03 && e.trascorsi > 3 ? (e.trascorsi * (1 - e.avanzamento)) / e.avanzamento : null;
      return [el("p", {}, el("strong", { textContent: e.file })), barra,
        el("p", { className: "tenue", textContent: `${e.fase}, ${Math.round(e.avanzamento * 100)}%${mancano ? `, ancora circa ${durata(mancano)}` : ""}` }),
        el("div", { className: "azioni" }, el("button", { textContent: e.versione || e.solo_audio ? "Annulla" : "Annulla l'esportazione", onclick: (x) => { x.target.disabled = true; invia(`/api/film/${this.film.id}/esporta/annulla`).catch((y) => avvisa(y.message)); } }))];
    }
    const ancora = () => { this.visto = this.stato; this.stato = null; this.#mostra(); };
    if (e.versione || e.solo_audio) {
      const come = e.solo_audio ? "è l'audio che senti nel film" : e.formato === "originale" ? "è identico a quello arrivato da Higgsfield" : "ci sono tutti i frame e l'audio del film";
      return [el("p", {}, el("strong", { textContent: e.file })), el("p", { className: "tenue percorso", textContent: e.cartella }),
        el("p", { textContent: `Salvato e controllato: ${come}.` }), el("div", { className: "azioni" }, this.#finder(), this.versione || this.soloAudio ? el("button", { textContent: "Salva in un altro formato…", onclick: ancora }) : "")];
    }
    const esito = e.formato === "h264" || e.formato === "prores" || e.completa ? "è stato ricodificato e somiglia all'originale"
      : e.sostituzioni || e.modifiche_audio ? "fuori dai punti toccati è identico all'originale" : "l'immagine è identica all'originale";
    return [el("p", {}, el("strong", { textContent: e.file })), el("p", { className: "tenue percorso", textContent: e.cartella }),
      el("p", { textContent: `Salvato in ${durata(e.secondi)} e controllato: ${esito}.` }),
      e.nota ? el("p", { className: "tenue", textContent: `È stato ricodificato tutto il film. ${e.nota}` }) : "",
      el("div", { className: "azioni" },
        this.#finder(), el("button", { textContent: "Esporta di nuovo…", onclick: ancora }))];
  }

  #finder() {
    return el("button", { className: "principale", textContent: "Mostra nel Finder", onclick: () => invia(`/api/film/${this.film.id}/esporta/mostra`).catch((x) => avvisa(x.message)) });
  }

  async #parti() {
    const f = this.formato;
    $("conferma-esporta").disabled = true;
    try {
      const dati = { nome: $("nome-file").value, formato: f.nome, completa: !this.versione && !this.soloAudio && $("completa").checked && !f.ricodifica && this.usate + this.modificheAudio > 0 };
      if (this.versione) dati.versione = this.versione.nome;
      if (this.soloAudio) dati.audio = { traccia: Number($("traccia-audio").value), ...this.tratto };
      if (this.cartella) dati.cartella = this.cartella;
      await invia(`/api/film/${this.film.id}/esporta`, dati);
      this.visto = null;
      await this.contesto.aggiorna();
    } catch (e) { avvisa(e.message); }
    this.#descrivi();
  }
}

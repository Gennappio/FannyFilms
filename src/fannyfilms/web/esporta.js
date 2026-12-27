// La finestra «Esporta il film»: nome, formato, cartella, avanzamento.
import { $, api, avvisa, durata, el, invia } from "/web/comune.js";

const giga = (b) => (b < 1e9 ? `${Math.max(1, Math.round(b / 1e6))} MB` : `${(b / 1e9).toLocaleString("it", { maximumFractionDigits: b < 1e10 ? 1 : 0 })} GB`);

export class Esporta {
  constructor(contesto) {
    Object.assign(this, { contesto, film: null, dati: null, usate: 0, stato: null });
    $("apri-esporta").onclick = () => this.apri();
    $("chiudi-esporta").onclick = () => $("esporta").close();
    $("esportazione").onsubmit = (e) => { e.preventDefault(); this.#parti(); };
    $("completa").onchange = () => this.#descrivi();
    $("cambia-cartella").onclick = async () => {
      try {
        const { percorsi: [scelta] } = await invia("/api/scegli", { cosa: "cartella" });
        if (scelta) localStorage.setItem("cartella", scelta);
      } catch (e) { avvisa(e.message); }
      this.#descrivi();
    };
  }

  carica(film) {
    Object.assign(this, { film, dati: null, stato: null, visto: null });
    $("nome-file").value = `${film.nome} - modificato`;
    $("apri-esporta").hidden = false;
  }

  get formato() { return this.dati?.formati.find((f) => f.nome === document.querySelector("[name=formato]:checked")?.value); }
  get cartella() { return localStorage.getItem("cartella"); }

  async apri() {
    if (!this.film || document.querySelector("dialog[open]")) return;
    if (this.stato?.stato !== "in corso") this.visto = this.stato; // l'esito dell'altra volta non interessa più
    const film = this.film;
    try { this.dati ??= await api(`/api/film/${film.id}/formati`); } catch (e) { return avvisa(e.message); }
    if (film !== this.film || $("esporta").open) return;
    const prima = localStorage.getItem("formato");
    $("formati").replaceChildren($("formati").firstElementChild, ...this.dati.formati.map((f) => {
      const scelta = el("input", { type: "radio", name: "formato", value: f.nome, checked: f.nome === prima, onchange: () => { localStorage.setItem("formato", f.nome); this.#descrivi(); } });
      return el("label", { className: "formato" }, scelta, el("span", {}, el("strong", { textContent: f.etichetta }), el("small", { textContent: f.descrizione })),
        el("span", { className: "tenue", textContent: `circa ${giga(f.peso)}` }));
    }));
    if (!this.formato) document.querySelector("[name=formato]").checked = true;
    this.#mostra();
    $("esporta").showModal();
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
    const f = this.formato;
    if (!f) return;
    const niente = !this.usate, inutile = niente && f.nome === "mkv" && this.dati.mkv;
    $("riassunto-esporta").textContent = niente ? "Non hai ancora sostituito nulla: puoi comunque salvare il film in un altro formato."
      : `Il film intero, con ${this.usate === 1 ? "la tua sostituzione" : `le tue ${this.usate} sostituzioni`}.`;
    $("estensione").textContent = f.estensione;
    $("cartella").textContent = $("cartella").title = this.cartella ?? this.dati.cartella;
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
        el("div", { className: "azioni" }, el("button", { textContent: "Annulla l'esportazione", onclick: (x) => { x.target.disabled = true; invia(`/api/film/${this.film.id}/esporta/annulla`).catch((y) => avvisa(y.message)); } }))];
    }
    const esito = e.formato === "h264" || e.formato === "prores" || e.completa ? "è stato ricodificato e somiglia all'originale"
      : e.sostituzioni ? "fuori dai punti toccati è identico all'originale" : "l'immagine è identica all'originale";
    return [el("p", {}, el("strong", { textContent: e.file })), el("p", { className: "tenue percorso", textContent: e.cartella }),
      el("p", { textContent: `Salvato in ${durata(e.secondi)} e controllato: ${esito}.` }),
      e.nota ? el("p", { className: "tenue", textContent: `È stato ricodificato tutto il film. ${e.nota}` }) : "",
      el("div", { className: "azioni" },
        el("button", { className: "principale", textContent: "Mostra nel Finder", onclick: () => invia(`/api/film/${this.film.id}/esporta/mostra`).catch((x) => avvisa(x.message)) }),
        el("button", { textContent: "Esporta di nuovo…", onclick: () => { this.visto = this.stato; this.stato = null; this.#mostra(); } }))];
  }

  async #parti() {
    const f = this.formato;
    $("conferma-esporta").disabled = true;
    try {
      const dati = { nome: $("nome-file").value, formato: f.nome, completa: $("completa").checked && !f.ricodifica && this.usate > 0 };
      if (this.cartella) dati.cartella = this.cartella;
      await invia(`/api/film/${this.film.id}/esporta`, dati);
      this.visto = null;
      await this.contesto.aggiorna();
    } catch (e) { avvisa(e.message); }
    this.#descrivi();
  }
}

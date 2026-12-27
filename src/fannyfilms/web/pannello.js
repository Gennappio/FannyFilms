// Pannello laterale: modulo di generazione con i prezzi, elenco delle versioni.
import { $, api, avvisa, el, invia, migliaia } from "/web/comune.js";

export const dollari = (n) => Number(n).toLocaleString("it", { minimumFractionDigits: 2, maximumFractionDigits: 3 }) + " $";
const MODI = {
  inizio: "Parte dal primo frame e segue la descrizione.",
  estremi: "Parte dal primo frame e arriva all'ultimo.",
  modifica: "Cambia quello che c'è già, tenendo il movimento.",
};
const COLORI = { 100: "Come il film", 50: "A metà strada", 0: "Della clip" };
const GRANE = { film: "Come il film", nessuna: "Nessuna", leggera: "Leggera", marcata: "Marcata" };
const MOVIMENTI = { netto: "Netto", fluido: "Fluido" };
const ATTESE = { invio: "Invio in corso", coda: "In coda", generazione: "In generazione", anteprima: "Preparo l'anteprima" };

export class Pannello {
  constructor(contesto) {
    Object.assign(this, { contesto, film: null, selezione: null, versioni: [], listino: null, giro: 0, aperte: new Set() });
    for (const tab of document.querySelectorAll("[role=tab]")) {
      tab.onclick = () => this.scheda(tab.id.slice(4));
      tab.onkeydown = (e) => {
        const tutte = [...document.querySelectorAll("[role=tab]")], k = tutte.indexOf(tab) + ({ ArrowRight: 1, ArrowLeft: -1 }[e.key] ?? 0);
        if (tutte[k] && tutte[k] !== tab) { tutte[k].click(); tutte[k].focus(); }
        if (/^Arrow(Left|Right)$/.test(e.key)) e.stopPropagation();
      };
    }
    for (const r of document.querySelectorAll("[name=modo]")) r.onchange = () => { this.#chiediPrezzi(); $("nota-modo").textContent = MODI[this.modo]; };
    $("nota-modo").textContent = MODI[this.modo];
    $("modello").onchange = $("quante").onchange = () => this.#mostraPrezzo();
    $("prompt").oninput = () => { this.#mostraPrezzo(); localStorage.setItem("prompt", $("prompt").value); };
    $("prompt").value = localStorage.getItem("prompt") ?? "";
    $("modulo").onsubmit = (e) => { e.preventDefault(); this.#genera(); };
    $("esportazione").onsubmit = (e) => { e.preventDefault(); this.#esporta(); };
    window.addEventListener("focus", () => this.aggiorna());
  }

  carica(film) {
    this.film = film;
    this.versioni = [];
    $("nome-file").value = `${film.nome} - modificato`;
    this.aggiorna();
  }

  scheda(nome) {
    for (const tab of document.querySelectorAll("[role=tab]")) {
      const scelta = tab.id === `tab-${nome}`;
      tab.setAttribute("aria-selected", scelta);
      tab.tabIndex = scelta ? 0 : -1;
      $(tab.getAttribute("aria-controls")).hidden = !scelta;
    }
  }

  // --- modulo -------------------------------------------------------------------------------------------------

  get modo() { return document.querySelector("[name=modo]:checked").value; }
  get scelta() { return this.listino?.opzioni[$("modello").value]; }

  seleziona(selezione) {
    this.selezione = selezione;
    this.listino = null;
    this.#mostraPrezzo();
    clearTimeout(this.attesa);
    if (selezione) this.attesa = setTimeout(() => this.#chiediPrezzi(), 200);
  }

  async #chiediPrezzi() {
    if (!this.selezione) return;
    const { a, b } = this.selezione, giro = ++this.giro, prima = this.preferito ?? this.scelta;
    this.preferito = null;
    let listino;
    try { listino = await api(`/api/film/${this.film.id}/preventivo?da=${a}&a=${b}&modo=${this.modo}`); }
    catch (e) { listino = { opzioni: [], escluse: [], errore: e.message }; }
    if (giro !== this.giro) return;
    this.listino = listino;
    $("modello").replaceChildren(
      ...listino.opzioni.map((o, i) => el("option", { value: i, textContent: `${o.etichetta} ${o.risoluzione}, ${dollari(o.costo)}` })),
      ...listino.escluse.map((e) => el("option", { disabled: true, textContent: `${e.etichetta}: non per questa durata`, title: e.motivo })));
    const uguale = listino.opzioni.findIndex((o) => o.modello === prima?.modello && o.risoluzione === prima?.risoluzione);
    $("modello").value = Math.max(0, uguale);
    this.#mostraPrezzo();
  }

  #totale() { return (Math.round(Number(this.scelta.costo) * 1000) * Number($("quante").value)) / 1000; }

  #mostraPrezzo() {
    const o = this.scelta, n = Number($("quante").value), vuoto = !$("prompt").value.trim();
    $("genera").disabled = !o || vuoto || !this.credenziali || this.inviando;
    $("genera").textContent = o ? `Genera ${n === 1 ? "una versione" : n + " versioni"} per ${dollari(this.#totale())}` : "Genera";
    const l = this.listino;
    let nota = l?.errore ?? "";
    if (l && !l.errore && !l.opzioni.length) nota = l.escluse.map((e) => e.motivo).join(" ");
    if (o) {
      nota = `Clip di ${Number(o.secondi).toLocaleString("it", { maximumFractionDigits: 1 })} s.`;
      if (o.accelerazione) nota += ` Verrà accelerata ${o.accelerazione.toLocaleString("it")}×` + (o.termina_a ? `: per evitarlo termina al frame ${migliaia.format(o.termina_a)}.` : ".");
    }
    $("nota-modello").textContent = nota;
    $("nota-genera").textContent = this.credenziali === false ? "Per generare servono le credenziali Higgsfield nel file .env."
      : vuoto ? "Scrivi la descrizione per poter generare."
        : "Se il prezzo è salito, non parte nulla.";
  }

  async #genera() {
    const { a, b } = this.selezione, o = this.scelta;
    this.inviando = true;
    this.#mostraPrezzo();
    try {
      await invia(`/api/film/${this.film.id}/versioni`, { da: a, a: b, modo: this.modo, prompt: $("prompt").value, modello: o.modello,
        risoluzione: o.risoluzione, quante: Number($("quante").value), max_usd: this.#totale().toFixed(3) });
      await this.aggiorna();
      this.scheda("versioni");
    } catch (e) { avvisa(e.message); }
    this.inviando = false;
    this.#mostraPrezzo();
  }

  riusa(v) {
    this.contesto.seleziona({ a: v.da, b: v.a });
    this.preferito = v;
    document.querySelector(`[name=modo][value=${v.modo}]`).checked = true;
    $("nota-modo").textContent = MODI[v.modo];
    $("prompt").value = v.prompt;
    this.scheda("genera");
    $("prompt").focus();
  }

  // --- versioni -----------------------------------------------------------------------------------------------

  async aggiorna() {
    if (!this.film) return;
    clearTimeout(this.sveglia);
    const film = this.film;
    let dati;
    try { dati = await api(`/api/film/${film.id}/versioni`); }
    catch (e) {
      this.sveglia = setTimeout(() => this.aggiorna(), 3000);
      return;
    }
    if (film !== this.film) return;
    clearTimeout(this.sveglia);
    const testo = JSON.stringify(dati);
    if (testo !== this.ultimo || film !== this.disegnato) {
      Object.assign(this, { ultimo: testo, disegnato: film, versioni: dati.versioni, montaggio: dati.montaggio, credenziali: dati.credenziali });
      this.#disegna(dati);
      this.#disegnaMontaggio(dati);
      this.#mostraPrezzo();
      this.contesto.cambiato(dati);
    }
    if (dati.versioni.some((v) => v.stato in ATTESE) || dati.esportazione?.stato === "in corso") this.sveglia = setTimeout(() => this.aggiorna(), 1000);
  }

  src(v) { return `/api/versioni/${encodeURIComponent(v.nome)}/anteprima.mp4?${v.marca}`; }

  #disegna(dati) {
    const gruppi = Map.groupBy(dati.versioni, (v) => `${v.da}-${v.a}`), n = dati.versioni.length;
    $("tab-versioni").textContent = n ? `Versioni (${n})` : "Versioni";
    $("elenco-versioni").replaceChildren(...[...gruppi.values()].reverse().map((g) => this.#gruppo(g)));
    if (!n) $("elenco-versioni").append(el("p", { className: "tenue", textContent: "Qui compariranno le clip generate per questo film." }));
    $("speso").textContent = Number(dati.speso) ? `Speso finora in tutto: ${dollari(dati.speso)}` : "";
  }

  #gruppo(g) {
    const { da, a } = g[0], pronte = g.filter((v) => v.stato === "pronta"), { tempo } = this.contesto;
    const vai = el("button", { title: "Seleziona questo punto sulla timeline", onclick: () => this.contesto.seleziona({ a: da, b: a }, true) },
      `Da ${tempo(da)} a ${tempo(a)}`, el("small", { textContent: `frame ${migliaia.format(da)}-${migliaia.format(a)}` }));
    const testa = el("header", {}, vai);
    if (pronte.length > 1) testa.append(el("button", { textContent: "Confronta tutte", onclick: () => this.contesto.confronta(da, a, pronte) }));
    return el("section", { className: "gruppo" }, testa, ...g.map((v) => this.#voce(v)).reverse());
  }

  #voce(v) {
    const fai = (azione, dati) => async (e) => {
      e.target.disabled = true;
      try { await invia(`/api/versioni/${encodeURIComponent(v.nome)}/${azione}`, dati); }
      catch (x) { avvisa(x.message); e.target.disabled = false; }
      this.aggiorna();
    };
    const b = (testo, onclick, title = "") => el("button", { textContent: testo, onclick, title });
    const azioni = [];
    if (v.stato === "pronta") azioni.push(b("Confronta", () => this.contesto.confronta(v.da, v.a, [v]), "Accanto all'originale, in sincrono"));
    if (v.stato === "pronta") {
      const usata = this.montaggio.includes(v.nome);
      azioni.unshift(b(usata ? "Togli dal film" : "Usa nel film", () => this.#monta(usata ? { togli: v.nome } : { usa: v.nome })));
    }
    if (v.annullabile) azioni.push(b("Annulla", fai("annulla")));
    if (v.stato === "interrotta") azioni.push(b("Riprendi", fai("riprendi"), "Non viene pagata due volte"));
    if (v.stato === "errore" && v.recuperabile) azioni.push(b("Riprova", fai("riprendi"), "Non viene pagata di nuovo"));
    if (["errore", "preparata"].includes(v.stato) && v.mai_inviata) azioni.push(b(`Invia per ${dollari(v.costo)}`, fai("invia", { max_usd: v.costo })));
    if (v.definitiva && v.stato === "pronta") azioni.push(b(`In 1080p per ${dollari(v.costo_definitiva)}`, fai("definitiva", { max_usd: v.costo_definitiva }), "Lo stesso video a piena risoluzione"));
    azioni.push(b("Riusa", () => this.riusa(v), "Riporta richiesta e punto nel modulo"));
    if (!(v.stato in ATTESE)) azioni.push(b("Elimina", fai("elimina"), "La sposta in lavoro/cestino"));
    const stato = v.stato in ATTESE ? el("p", { className: "attesa-testo", textContent: ATTESE[v.stato] })
      : v.errore ? el("p", { className: "errore", textContent: v.errore })
        : v.stato === "interrotta" ? el("p", { className: "errore", textContent: "Invio interrotto a metà: non è certo che sia arrivato." })
          : v.stato === "preparata" ? el("p", { textContent: "Preparata, mai inviata." }) : "";
    return el("article", { className: `versione${this.montaggio.includes(v.nome) ? " usata" : ""}` },
      el("div", { className: "testa" }, el("strong", { textContent: `Versione ${v.numero}` }), el("span", { textContent: `${v.etichetta} ${v.risoluzione}, ${v.addebitata ? dollari(v.costo) : "non addebitata"}` })),
      el("p", { className: "prompt", textContent: v.prompt, title: v.prompt }), stato, el("div", { className: "azioni" }, ...azioni),
      v.marca ? this.#rifiniture(v) : "");
  }

  #rifiniture(v) {
    const r = v.ritocchi, n = v.a - v.da + 1, ferma = v.stato !== "pronta";
    const cambia = async (dati) => {
      try { await invia(`/api/versioni/${encodeURIComponent(v.nome)}/ritocchi`, dati); }
      catch (e) { avvisa(e.message); this.ultimo = null; }
      this.aggiorna();
    };
    const riga = (testo, campo, title) => el("label", { title }, el("span", { textContent: testo }), campo);
    const scelta = (chiave, voci) => {
      const s = el("select", { disabled: ferma, onchange: (e) => cambia({ [chiave]: e.target.value }) },
        ...Object.entries(voci).map(([value, textContent]) => el("option", { value, textContent })));
      s.value = r[chiave];
      return s;
    };
    const dissolvenza = (chiave) => el("input", { type: "number", min: 0, max: n, value: r[chiave], disabled: ferma,
      onchange: (e) => cambia({ [chiave]: e.target.value || 0 }) });
    const d = el("details", { className: "rifiniture", open: this.aperte.has(v.nome), ontoggle: (e) => this.aperte[e.target.open ? "add" : "delete"](v.nome) },
      el("summary", { textContent: "Rifiniture" }),
      riga("Colore", scelta("colore", COLORI), "Porta luce e colori della clip su quelli del film"),
      riga("Grana", scelta("grana", GRANE), "Aggiunge la grana che manca alla clip"),
      v.ritmo_diverso ? riga("Movimento", scelta("movimento", MOVIMENTI), "La clip ha un ritmo diverso dal film. Netto sceglie i frame più vicini, Fluido costruisce quelli intermedi") : "",
      riga("Dissolvenza iniziale (frame)", dissolvenza("sfuma_inizio"), "Passa gradualmente dal film alla clip"),
      riga("Dissolvenza finale (frame)", dissolvenza("sfuma_fine"), "Torna gradualmente dalla clip al film"));
    return d;
  }

  // --- montaggio ----------------------------------------------------------------------------------------------

  async #monta(dati) {
    try {
      const { tolte } = await invia(`/api/film/${this.film.id}/montaggio`, dati);
      const nomi = this.versioni.filter((v) => tolte.includes(v.nome)).map((v) => `versione ${v.numero}`);
      if (nomi.length) avvisa(`Ha preso il posto di: ${nomi.join(", ")}.`);
    } catch (e) { avvisa(e.message); }
    this.aggiorna();
  }

  #disegnaMontaggio({ montaggio, versioni, esportazione: e }) {
    const usate = montaggio.map((n) => versioni.find((v) => v.nome === n)).filter(Boolean), { tempo } = this.contesto;
    $("tab-montaggio").textContent = usate.length ? `Montaggio (${usate.length})` : "Montaggio";
    $("elenco-montaggio").replaceChildren(...usate.map((v) => el("article", { className: "versione" },
      el("div", { className: "testa" }, el("strong", { textContent: `Da ${tempo(v.da)} a ${tempo(v.a)}` }), el("span", { textContent: `Versione ${v.numero}` })),
      el("p", { className: "prompt", textContent: v.prompt, title: v.prompt }),
      el("div", { className: "azioni" },
        el("button", { textContent: "Guarda", title: "Riproduce il punto con un po' di contesto", onclick: () => this.contesto.guarda(v) }),
        el("button", { textContent: "Togli", onclick: () => this.#monta({ togli: v.nome }) })))));
    if (!usate.length) $("elenco-montaggio").append(el("p", { className: "tenue", textContent: "Nelle versioni pronte premi «Usa nel film»: le sostituzioni compariranno qui e nel player." }));
    const inCorso = e?.stato === "in corso";
    $("esportazione").hidden = !usate.length || inCorso;
    $("stato-esportazione").replaceChildren(...this.#esito(e, inCorso));
  }

  #esito(e, inCorso) {
    if (!e || e.stato === "annullata") return [];
    if (e.stato === "errore") return [el("p", { className: "errore", textContent: e.errore })];
    if (inCorso) {
      const barra = el("progress", { value: e.avanzamento });
      barra.setAttribute("aria-label", "Esportazione");
      const mancano = e.avanzamento > 0.03 && e.trascorsi > 3 ? (e.trascorsi * (1 - e.avanzamento)) / e.avanzamento : null;
      return [el("p", { textContent: e.file }), barra,
        el("p", { className: "tenue", textContent: `${e.fase}, ${Math.round(e.avanzamento * 100)}%${mancano ? `, ancora circa ${this.contesto.durata(mancano)}` : ""}` }),
        el("button", { textContent: "Annulla", onclick: (x) => { x.target.disabled = true; invia(`/api/film/${this.film.id}/esporta/annulla`).catch((y) => avvisa(y.message)); } })];
    }
    return [el("p", {}, el("strong", { textContent: e.file })),
      el("p", { className: "tenue", textContent: `Pronto in ${this.contesto.durata(e.secondi)} e verificato: ${e.completa ? "fuori dalle parti sostituite somiglia all'originale, ricodificato." : "fuori dai punti toccati è identico all'originale."}` }),
      e.nota ? el("p", { className: "tenue", textContent: `È stato ricodificato tutto il film. ${e.nota}` }) : "",
      el("button", { textContent: "Mostra nel Finder", onclick: () => invia("/api/mostra", { file: e.file }).catch((x) => avvisa(x.message)) })];
  }

  async #esporta() {
    try { await invia(`/api/film/${this.film.id}/esporta`, { nome: $("nome-file").value, completa: $("completa").checked }); }
    catch (e) { avvisa(e.message); }
    this.aggiorna();
  }
}

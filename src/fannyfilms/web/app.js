import { $, api, avvisa, durata, el, invia, migliaia } from "/web/comune.js";
import { Ascolto } from "/web/ascolto.js";
import { Confronto } from "/web/confronto.js";
import { Esporta } from "/web/esporta.js";
import { Innesti } from "/web/innesti.js";
import { Lettore } from "/web/lettore.js";
import { Pannello } from "/web/pannello.js";
import { Spezzoni } from "/web/spezzoni.js";
import { Suono } from "/web/suono.js";
import { Timeline } from "/web/timeline.js";

let film = null, selezione = null, attesaImmagini = null;

function tempo(frame, decimali = 2) {
  const t = (frame * film.fps[1]) / film.fps[0] + 1e-6, s = Math.floor(t), due = (n) => String(n).padStart(2, "0");
  const ore = Math.floor(s / 3600), minuti = Math.floor(s / 60) % 60;
  const coda = decimali ? "." + String(Math.floor((t - s) * 100)).padStart(2, "0") : "";
  return (ore ? `${ore}:${due(minuti)}` : minuti) + `:${due(s % 60)}${coda}`;
}

// --- posizione e riproduzione -----------------------------------------------------------------------------------

function mostraFrame(n) {
  timeline.mostra(n, motore().inRiproduzione || mostraFrame.segui);
  $("tempo").textContent = tempo(n);
  $("numero").textContent = `frame ${migliaia.format(n)} di ${migliaia.format(film.frame - 1)}`;
  suono.descrivi();
  ricorda();
}

function mostraStato(attivo) {
  document.body.classList.toggle("in-riproduzione", attivo);
  $("play").setAttribute("aria-label", attivo ? "Ferma" : "Riproduci");
}

const innesti = new Innesti($("schermo"), $("video")), ascolto = new Ascolto($("video"));
const lettore = new Lettore($("video"), (n) => { innesti.segui(n, lettore.inRiproduzione && !confronto.aperto); if (!confronto.aperto) mostraFrame(n); }, (s) => { if (!confronto.aperto) mostraStato(s); });
const confronto = new Confronto($("confronto"), { frame: mostraFrame, stato: mostraStato, chiuso: () => chiudiConfronto() });
const motore = () => (confronto.aperto ? confronto : lettore); // chi risponde ai comandi

function confronta(da, a, versioni) {
  lettore.video.pause();
  seleziona({ a: da, b: a });
  timeline.inquadra(da, a);
  confronto.apri(film, copia(film.id), da, a, versioni.map((v) => ({ ...v, src: pannello.src(v) })));
}

function mostraMontaggio(si) {
  innesti.visibili = si;
  $("mostra-montaggio").setAttribute("aria-pressed", si);
  innesti.segui(lettore.frame, lettore.inRiproduzione);
  ascolto.mostra(si);
}

// Il pulsante che mostra l'originale serve solo se qualcosa è cambiato, nelle immagini o nel suono.
function cambiamenti(quanti) {
  Object.assign(cambiamenti, quanti);
  $("mostra-montaggio").hidden = !cambiamenti.video && !cambiamenti.audio;
}

// Riproduce un punto con un po' di contesto.
function rivedi(da, a) {
  if (confronto.aperto) chiudiConfronto();
  mostraMontaggio(true);
  seleziona(null);
  const margine = Math.round((1.5 * film.fps[0]) / film.fps[1]), x = Math.max(0, da - margine), y = Math.min(film.frame - 1, a + margine);
  timeline.inquadra(x, y);
  lettore.riproduci(x, y);
  if (document.activeElement?.matches("button:not(:focus-visible)")) document.activeElement.blur(); // così la barra spaziatrice mette in pausa
}

function chiudiConfronto(n = confronto.frame) {
  confronto.chiudi();
  lettore.vai(n);
}

const copia = (id) => `/api/film/${id}/copia.mp4`;

const timeline = new Timeline($("striscia"), $("panoramica"), {
  vai: (n) => { if (confronto.aperto && (n < confronto.da || n > confronto.a)) chiudiConfronto(n); else motore().vai(n); },
  seleziona: (s) => { if (confronto.aperto) chiudiConfronto(); seleziona(s); }, tempo, vista: () => { scriviZoom(); ricorda(); },
  inquadratura: (n) => seleziona(inquadratura(n)),
});

const pannello = new Pannello({
  tempo, confronta, salva: (v) => esporta.apri(v),
  riusaSpezzone: (v) => spezzoni.riusa(v),
  cambiato: ({ montaggio, versioni, esportazione }) => {
    esporta.segui(montaggio.length, esportazione);
    const usate = versioni.filter((v) => montaggio.includes(v.nome) && v.marca).map((v) => ({ da: v.da, a: v.a, src: pannello.src(v) }));
    innesti.carica(film, usate);
    timeline.innesta(usate);
    cambiamenti({ video: usate.length });
    if (!lettore.inRiproduzione) innesti.segui(lettore.frame, false);
  },
  guarda: (v) => rivedi(v.da, v.a),
  seleziona: (s, vai) => { if (confronto.aperto) chiudiConfronto(); seleziona(s); if (vai) { timeline.inquadra(s.a, s.b); salta(s.a); } },
});

const esporta = new Esporta({ tempo, aggiorna: () => pannello.aggiorna(), selezione: () => selezione, audio: () => suono.stato });
const suono = new Suono({
  tempo, frame: () => motore().frame, scheda: (nome) => pannello.scheda(nome), esporta: () => esporta.apri(null, true),
  ferma: () => { if (motore().inRiproduzione) motore().alterna(); }, ascolta: (m) => rivedi(m.da, m.a),
  cambiato: ({ zone, modifiche }) => { ascolto.carica(film, zone); timeline.mostraOnda(null, zone); cambiamenti({ audio: modifiche.length }); esporta.aggiornaAudio(); },
  onda: (livelli, zone, nota) => timeline.mostraOnda(livelli, zone, nota),
});
const spezzoni = new Spezzoni({
  tempo, film: () => film, frame: () => motore().frame, scheda: (nome) => pannello.scheda(nome),
  suoni: (file) => (film ? suono.porta(file) : avvisa("Apri prima un film.")),
  seleziona: (s, vai) => { if (confronto.aperto) chiudiConfronto(); seleziona(s); if (vai) timeline.inquadra(s.a, s.b); },
  creata: async ({ tolte }) => { pannello.annunciaTolte(tolte); await pannello.aggiorna(); mostraMontaggio(true); pannello.scheda("versioni"); },
});

function salta(n) { // da tastiera e pulsanti: la timeline segue il frame
  if (!film) return;
  mostraFrame.segui = true;
  motore().vai(n);
  mostraFrame.segui = false;
}

// Primo e ultimo frame dell'inquadratura che contiene n.
function inquadratura(n) {
  const i = film.tagli.findIndex((t) => t > n);
  return { a: (i < 0 ? film.tagli.at(-1) : film.tagli[i - 1]) ?? 0, b: (i < 0 ? film.frame : film.tagli[i]) - 1 };
}

function stacco(verso) {
  const n = motore().frame;
  if (confronto.aperto) return salta(verso > 0 ? confronto.a : confronto.da);
  salta(verso > 0 ? film.tagli.find((t) => t > n) ?? film.frame - 1 : film.tagli.findLast((t) => t < n) ?? 0);
}

function scriviZoom() {
  const p = timeline.passo, k = film.miniature.passo, s = p / k;
  $("zoom-testo").textContent = timeline.intero ? "film intero" : p === 1 ? "ogni frame" : p < k ? `ogni ${p} frame` : s < 60 ? `ogni ${s === 1 ? "secondo" : s + " secondi"}` : `ogni ${s === 60 ? "minuto" : s / 60 + " minuti"}`;
  $("zoom-piu").disabled = timeline.livello === 0;
  $("zoom-meno").disabled = timeline.intero;
}

// --- selezione --------------------------------------------------------------------------------------------------

function seleziona(nuova) {
  selezione = nuova;
  timeline.seleziona(nuova);
  pannello.seleziona(nuova);
  spezzoni.seleziona(nuova);
  suono.seleziona(nuova);
  if (lettore.ciclo && nuova) lettore.ciclo = nuova;
  $("selezione-vuota").hidden = !!nuova;
  $("selezione-piena").hidden = !nuova;
  ricorda();
  clearTimeout(attesaImmagini);
  if (!nuova) return;
  const { a, b } = nuova, n = b - a + 1, dentro = film.tagli.filter((t) => t > a && t <= b).length, piano = inquadratura(a);
  $("campo-a").value = a;
  $("campo-b").value = b;
  $("tempo-a").textContent = tempo(a);
  $("tempo-b").textContent = tempo(b);
  const secondi = ((n * film.fps[1]) / film.fps[0]).toLocaleString("it", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  $("durata").textContent = `${secondi} s, ${migliaia.format(n)} frame`;
  $("nota-stacchi").textContent = dentro ? `Contiene ${dentro === 1 ? "uno stacco" : dentro + " stacchi"}`
    : piano.a === a && piano.b === b ? "Inquadratura intera" : "Dentro una sola inquadratura";
  for (const [lato, f] of [["a", a], ["b", b]]) if ($(`immagine-${lato}`).dataset.frame !== String(f)) $(`immagine-${lato}`).classList.add("attesa");
  attesaImmagini = setTimeout(() => { mostraOriginale("a", a); mostraOriginale("b", b); }, 200);
}

function mostraOriginale(lato, frame) { // a piena qualità, dal film vero
  const img = $(`immagine-${lato}`);
  if (img.dataset.frame === String(frame)) return img.classList.remove("attesa");
  img.dataset.frame = frame;
  img.onload = () => img.classList.remove("attesa");
  img.onerror = () => { delete img.dataset.frame; avvisa("Non riesco a leggere il frame dal film originale: è stato spostato?"); };
  img.src = `/api/film/${film.id}/originali/${frame}.jpg`;
}

function segna(lato) {
  if (!film) return;
  if (confronto.aperto) chiudiConfronto();
  const n = lettore.frame;
  if (lato === "a") seleziona({ a: n, b: selezione && selezione.b >= n ? selezione.b : n });
  else seleziona({ a: selezione && selezione.a <= n ? selezione.a : n, b: n });
}

for (const lato of ["a", "b"]) {
  const campo = $(`campo-${lato}`);
  campo.addEventListener("change", () => {
    const n = Number(campo.value.replace(/[.\s]/g, ""));
    if (!Number.isInteger(n) || n < 0 || n >= film.frame) {
      avvisa(`Scrivi un numero di frame da 0 a ${film.frame - 1}.`);
      return seleziona(selezione);
    }
    seleziona(lato === "a" ? { a: n, b: Math.max(n, selezione.b) } : { a: Math.min(n, selezione.a), b: n });
    salta(n);
  });
  campo.addEventListener("keydown", (e) => { if (e.key === "Enter") campo.blur(); });
  $(`vai-${lato}`).onclick = () => salta(selezione[lato]);
}

// --- stato ricordato tra una visita e l'altra ---------------------------------------------------------------------

function ricorda() {
  clearTimeout(ricorda.timer);
  ricorda.timer = setTimeout(() => {
    if (!film) return;
    localStorage.setItem("ultimo", film.id);
    localStorage.setItem(film.id, JSON.stringify({ frame: motore().frame, selezione, passo: timeline.intero ? null : timeline.passo, inizio: timeline.inizio }));
  }, 300);
}

async function apri(id) {
  const nuovo = await api(`/api/film/${id}`);
  clearTimeout(ricorda.timer);
  if (confronto.aperto) confronto.chiudi();
  film = nuovo;
  let prima = {};
  try { prima = JSON.parse(localStorage.getItem(id)) ?? {}; } catch { /* stato illeggibile: si riparte da zero */ }
  $("nome-film").textContent = document.title = film.nome;
  $("dati-film").textContent = `${tempo(film.frame, 0)}, ${film.larghezza}×${film.altezza}, ${(film.fps[0] / film.fps[1]).toLocaleString("it", { maximumFractionDigits: 3 })} fps${film.convertito ? ", copia convertita" : ""}`;
  $("dati-film").title = film.convertito ? `Il file originale ${film.convertito}: lavori su una copia adatta, l'originale non è cambiato.` : "";
  document.documentElement.style.setProperty("--proporzioni", film.proporzioni);
  for (const lato of ["a", "b"]) { delete $(`immagine-${lato}`).dataset.frame; $(`immagine-${lato}`).removeAttribute("src"); }
  timeline.carica(film, `/api/film/${id}`, prima);
  lettore.carica(film, copia(id));
  esporta.carica(film);
  pannello.carica(film);
  cambiamenti({ video: 0, audio: 0 });
  ascolto.carica(film, []);
  suono.carica(film);
  const s = prima.selezione;
  seleziona(s && s.a >= 0 && s.b < film.frame && s.a <= s.b ? s : null);
  lettore.vai(prima.frame ?? 0);
  scriviZoom();
  $("libreria").close();
  if (!film.originale_presente) avvisa("Il film originale non è più al suo posto: puoi guardarlo, ma non leggerne i frame a piena qualità.");
}

// --- libreria e importazione --------------------------------------------------------------------------------------

const elemento = (tag, testo = "", className = "") => el(tag, { textContent: testo, className });

async function mostraLibreria() {
  const elenco = await api("/api/film");
  $("elenco").replaceChildren(...elenco.map(voce));
  if (!elenco.length) $("elenco").append(elemento("li", "Nessun film nella cartella del progetto."));
  $("chiudi-libreria").hidden = !film;
  if (!$("libreria").open) $("libreria").showModal();
}

function voce(f) {
  const li = elemento("li"), azione = elemento("button", f.importato ? "Apri" : "Importa");
  const nota = elemento("small", f.importato ? durata(f.durata) : "Da importare");
  li.append(elemento("strong", f.nome), nota, azione);
  if (f.importato) azione.onclick = () => apri(f.id).catch((e) => avvisa(e.message));
  else azione.onclick = () => importa(f.percorso, li).catch((e) => avvisa(e.message));
  if (f.importazione) segui(f.importazione, li);
  return li;
}

async function importa(percorso, li) {
  const { id } = await invia("/api/importazioni", { percorso });
  await segui(id, li);
}

async function segui(id, li) {
  const barra = elemento("progress"), nota = li.querySelector("small"), azione = li.querySelector("button"), via = Date.now();
  nota.replaceWith(barra);
  barra.setAttribute("aria-label", "Importazione");
  const testo = elemento("small");
  barra.after(testo);
  azione.textContent = "Annulla";
  azione.onclick = () => {
    azione.disabled = true;
    api(`/api/importazioni/${id}`, { method: "DELETE" }).catch((e) => avvisa(e.message));
  };
  for (;;) {
    const s = await api(`/api/importazioni/${id}`);
    if (s.stato === "pronto") return apri(id);
    if (s.stato !== "in corso") {
      await mostraLibreria();
      if (s.errore) avvisa(s.errore);
      return;
    }
    if (s.avanzamento) barra.value = s.avanzamento;
    const mancano = s.avanzamento > 0.03 ? ((Date.now() - via) / 1000) * (1 / s.avanzamento - 1) : null;
    testo.textContent = (s.fase ? `${s.fase}. ` : "") + `${Math.round(s.avanzamento * 100)}%` + (mancano ? `, ancora circa ${durata(mancano)}` : "");
    await new Promise((ok) => setTimeout(ok, 500));
  }
}

$("scegli-file").onclick = async () => {
  try {
    const { percorsi: [percorso] } = await invia("/api/scegli", { cosa: "film" });
    if (!percorso) return;
    const li = voce({ nome: percorso.split("/").pop(), percorso, importato: false });
    $("elenco").prepend(li);
    await importa(percorso, li);
  } catch (e) { avvisa(e.message); }
};

// --- comandi ------------------------------------------------------------------------------------------------------

const comandi = {
  "stacco-prima": () => stacco(-1), "stacco-dopo": () => stacco(1),
  "frame-prima": () => salta(motore().frame - 1), "frame-dopo": () => salta(motore().frame + 1),
  play: () => motore().alterna(), "segna-a": () => segna("a"), "segna-b": () => segna("b"),
  inquadratura: () => { if (confronto.aperto) chiudiConfronto(); seleziona(inquadratura(lettore.frame)); },
  "zoom-piu": () => timeline.zoom(1), "zoom-meno": () => timeline.zoom(-1),
  "mostra-montaggio": () => mostraMontaggio(!innesti.visibili),
  "riproduci-selezione": () => confronto.aperto ? confronto.alterna() : lettore.riproduci(selezione.a, selezione.b),
  "inquadra-selezione": () => selezione && timeline.inquadra(selezione.a, selezione.b),
  "cancella-selezione": () => confronto.aperto ? chiudiConfronto() : seleziona(null),
};
for (const [id, azione] of Object.entries(comandi)) $(id).onclick = () => film && azione();
$("apri-libreria").onclick = () => mostraLibreria().catch((e) => avvisa(e.message));
$("chiudi-libreria").onclick = () => $("libreria").close();
$("libreria").addEventListener("cancel", (e) => { if (!film) e.preventDefault(); });

const tasti = {
  " ": "play", k: "play", i: "segna-a", o: "segna-b", x: "inquadratura", z: "inquadra-selezione", m: "mostra-montaggio", Escape: "cancella-selezione",
  ArrowUp: "stacco-prima", ArrowDown: "stacco-dopo", "+": "zoom-piu", "=": "zoom-piu", "-": "zoom-meno",
};
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() === "s" && (e.metaKey || e.ctrlKey) && film) { e.preventDefault(); return esporta.apri(); }
  if (!film || document.querySelector("dialog[open]") || e.target.matches("input, textarea, select")) return;
  if (e.metaKey || e.ctrlKey) { // gli appunti lavorano sull'audio, a meno che non ci sia del testo selezionato
    const comando = { x: "taglia", c: "copia", v: "incolla", z: "annulla" }[e.key.toLowerCase()];
    if (!comando || e.shiftKey || e.altKey || String(getSelection())) return;
    e.preventDefault();
    return suono[comando]();
  }
  const secondo = Math.round(film.fps[0] / film.fps[1]);
  const passi = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (passi) salta(motore().frame + passi * (e.shiftKey ? secondo : 1));
  else if (confronto.aperto && /^\d$/.test(e.key)) confronto.mostra(e.key === "0" ? null : e.key - 1);
  else if (e.key === "Home") salta(confronto.aperto ? confronto.da : 0);
  else if (e.key === "End") salta(confronto.aperto ? confronto.a : film.frame - 1);
  else {
    const id = tasti[e.key] ?? tasti[e.key.toLowerCase()];
    if (!id || (e.key === " " && e.target.matches("button"))) return;
    comandi[id]();
  }
  e.preventDefault();
});

try {
  const elenco = await api("/api/film"), ultimo = elenco.find((f) => f.importato && f.id === localStorage.getItem("ultimo"));
  await (ultimo ? apri(ultimo.id) : mostraLibreria());
} catch (e) { avvisa(e.message); }

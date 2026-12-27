export const $ = (id) => document.getElementById(id);
export const migliaia = new Intl.NumberFormat("it", { useGrouping: "always" });

export function el(tag, proprieta = {}, ...figli) {
  const e = Object.assign(document.createElement(tag), proprieta);
  e.append(...figli);
  return e;
}

// Il nome di una scheda, con quante cose contiene.
export function conta(id, nome, quante) {
  $(id).replaceChildren(nome, ...(quante ? [" ", el("small", { textContent: quante })] : []));
}

export async function api(indirizzo, opzioni = {}) {
  const r = await fetch(indirizzo, opzioni), dati = await r.json();
  if (!r.ok) throw new Error(dati.errore ?? `Errore ${r.status}`);
  return dati;
}

export function invia(indirizzo, dati = {}) {
  return api(indirizzo, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(dati) });
}

export function durata(s) {
  const m = Math.floor(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : m ? `${m} min ${Math.round(s % 60)} s` : `${s < 10 && s % 1 ? s.toLocaleString("it", { maximumFractionDigits: 1 }) : Math.round(s)} s`;
}

export function avvisa(testo, buono = false) {
  // Una finestra aperta coprirebbe l'avviso: lo si sposta lì dentro.
  (document.querySelector("dialog[open]") ?? document.body).append($("avviso"));
  $("avviso").classList.toggle("buono", buono);
  $("avviso").textContent = testo;
  $("avviso").hidden = false;
  clearTimeout(avvisa.timer);
  avvisa.timer = setTimeout(() => ($("avviso").hidden = true), 6000);
}

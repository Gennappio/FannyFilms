export const $ = (id) => document.getElementById(id);
export const migliaia = new Intl.NumberFormat("it", { useGrouping: "always" });

export function el(tag, proprieta = {}, ...figli) {
  const e = Object.assign(document.createElement(tag), proprieta);
  e.append(...figli);
  return e;
}

export async function api(indirizzo, opzioni = {}) {
  const r = await fetch(indirizzo, opzioni), dati = await r.json();
  if (!r.ok) throw new Error(dati.errore ?? `Errore ${r.status}`);
  return dati;
}

export function invia(indirizzo, dati = {}) {
  return api(indirizzo, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(dati) });
}

export function avvisa(testo) {
  $("avviso").textContent = testo;
  $("avviso").hidden = false;
  clearTimeout(avvisa.timer);
  avvisa.timer = setTimeout(() => ($("avviso").hidden = true), 6000);
}

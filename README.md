# FannyFilms

Sostituisce un pezzo di un film MKV con una clip generata da Higgsfield. L'originale non viene mai modificato:
tutto finisce nella cartella `lavoro/`.

Servono `ffmpeg` e `uv`. Per generare servono anche le credenziali: copia `.env.example` in `.env` e compila le due righe.

## L'app

`uv run fannyfilms app` apre l'app nel browser. Funziona solo su questo computer; in rete va soltanto quello che si
sceglie di generare (i frame o lo spezzone selezionati e la descrizione, verso Higgsfield).

1. **Scegli il pezzo.** Si importa il film una volta sola e si selezionano i frame sulla timeline.
2. **Genera.** Tre punti di partenza: il primo frame, il primo e l'ultimo, oppure lo spezzone da modificare. Il pulsante
   riporta il costo totale; se al momento dell'invio il prezzo è salito, non parte nulla. Fino a quattro versioni per volta.
3. **Confronta.** Originale e versioni in sincrono; un clic (o i tasti `1`-`9`, `0` per tutte) ne ingrandisce una.
4. **Usa nel film.** La sostituzione compare nel player e in verde sulla timeline; `M` alterna film e montaggio.
5. **Esporta.** Il nuovo MKV finisce in `lavoro/esportati/`, con tutte le tracce, i sottotitoli e i capitoli originali.

Le versioni eliminate vanno in `lavoro/cestino/`, perché sono state pagate.

### Selezione

L'importazione crea in `lavoro/film/` una copia leggera con gli stessi identici frame dell'originale, le miniature e
l'elenco degli stacchi (per un film di quasi tre ore: circa 3 minuti e 1,3 GB). Quella cartella si può cancellare: basta reimportare.

| Gesto | Effetto |
|---|---|
| clic, oppure trascinamento sul righello | va a quel frame |
| trascinamento sulle miniature | seleziona; i bordi si agganciano agli stacchi (con Alt no) |
| trascinamento dei bordi gialli | corregge la selezione |
| doppio clic, `X` | seleziona l'inquadratura intera |
| `I` `O` | inizio e fine della selezione dal frame corrente |
| `←` `→`, con Maiusc | un frame, un secondo |
| `↑` `↓` | stacco precedente, successivo |
| `+` `-` o pizzico, `Z` | ingrandimento, ingrandisce la selezione |
| Spazio, Esc | riproduce o ferma, annulla la selezione |

### Rifiniture

Ogni versione ha le sue, si cambiano quando si vuole e non costano nulla: anteprima ed esportazione passano dallo stesso calcolo.

- **Colore**: porta luce e colori della clip su quelli del film, misurandoli sugli stessi frame. Nelle clip vere il primo
  frame (e l'ultimo, se fissato) esce più scuro di circa due livelli su 255 e i successivi no: la correzione segue questo andamento.
- **Grana**: aggiunge solo quella che manca rispetto al film; oppure leggera o marcata, a scelta.
- **Movimento**, se la clip ha un ritmo diverso dal film (per esempio 30 fps): *netto* sceglie i frame più vicini, *fluido*
  costruisce quelli intermedi. Il fluido toglie gli scatti ma può sbavare sui movimenti rapidi.
- **Dissolvenze** iniziale e finale, in frame.

### Esportazione

Quella normale ricodifica solo dal keyframe prima a quello dopo ogni sostituzione e copia tutto il resto senza toccarlo.
Alla fine confronta i dati compressi, uguali byte per byte fuori da quei tratti, e l'immagine attorno alle giunzioni; il file
prende il nome definitivo solo se il controllo riesce. Su un film di quasi tre ore con tre sostituzioni: circa 40 secondi.

*Ricodifica tutto il film* è l'alternativa se un lettore ha problemi nelle giunzioni: per lo stesso film richiede più di
un'ora. Parte da sola quando il film non si può tagliare (formati diversi da HEVC e H.264, o struttura non prevista).

I numeri "Dal frame" e "Al frame" sono quelli da usare con `--da` e `--a` nei comandi qui sotto, sullo stesso file.

## Comandi

| Comando | Cosa fa | Spende |
|---|---|---|
| `uv run fannyfilms ritaglia film.mkv --da 0:45:00 --durata 120` | estratto breve, senza ricodifica | no |
| `uv run fannyfilms provini film.mkv --da 1:00 --a 1:20` | miniature numerate per scegliere i frame | no |
| `uv run fannyfilms prepara film.mkv --da 1200 --a 1319 --modo estremi --prompt "…"` | estrae i frame e mostra il costo | no |
| `uv run fannyfilms genera NOME --max-usd 0.50` | stima, invia e scarica la clip | **sì** |
| `uv run fannyfilms definitiva NOME` | prepara il 1080p di una bozza riuscita (poi serve `genera`) | no |
| `uv run fannyfilms riprendi NOME` | riprende un lavoro già inviato | no |
| `uv run fannyfilms inserisci NOME [NOME…]` | crea e verifica il nuovo MKV, più un prima/dopo in MP4 | no |

Modi: `inizio` (primo frame + prompt), `estremi` (dal primo all'ultimo frame), `modifica` (cambia lo spezzone esistente).
Con `--modello` si sceglie il modello: `wan3` (predefinito, il più economico, da 2 s) o `kling45` per partire da frame;
`omni` (predefinito, il più economico, 3–10 s), `happywan` o `happywanprime` (da 4 s) per `modifica`. `definitiva` vale solo per le bozze `kling45`.
`--da` e `--a` accettano numeri di frame o tempi, estremi compresi.

`inserisci` ricodifica tutto il video: per un film intero conviene esportare dall'app.

Limiti attuali: solo SDR, progressivo, a frequenza costante nel tratto sostituito; al massimo 45 secondi per sostituzione.
L'audio resta quello del film.

Test (non usano la rete né il credito): `uv run pytest -n auto`

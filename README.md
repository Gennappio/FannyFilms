# FannyFilms

Sostituisce un pezzo di un film con una clip generata da Higgsfield o con un proprio video, e ne modifica l'audio.
L'originale non viene mai modificato: tutto finisce nella cartella `lavoro/`.

Servono `ffmpeg` e `uv`. Per generare servono anche le credenziali: copia `.env.example` in `.env` e compila le due righe.

## L'app

`uv run fannyfilms app` apre l'app nel browser. Funziona solo su questo computer; in rete va soltanto quello che si
sceglie di generare (i frame o lo spezzone selezionati e la descrizione, verso Higgsfield).

1. **Scegli il pezzo.** Si importa il film una volta sola e si selezionano i frame sulla timeline.
2. **Genera.** Tre punti di partenza: il primo frame, il primo e l'ultimo, oppure lo spezzone da modificare. Il pulsante
   riporta il costo totale; se al momento dell'invio il prezzo è salito, non parte nulla. Fino a quattro versioni per volta.
   Oppure usa **un tuo video**, dalla scheda *Spezzoni*: non costa nulla e non esce dal computer.
3. **Confronta.** Originale e versioni in sincrono; un clic (o i tasti `1`-`9`, `0` per tutte) ne ingrandisce una.
4. **Usa nel film.** La sostituzione compare nel player e in verde sulla timeline; `M` alterna film e montaggio.
5. **Esporta.** Il pulsante *Esporta film…* in alto a destra (o `⌘S`) salva il film intero in un file nuovo: si scelgono
   nome, formato e cartella. Le sostituzioni invece si salvano da sole, e si ritrovano riaprendo l'app.

Per salvare **un solo spezzone** c'è *Salva…* accanto a ogni versione, anche se non è nel film: il pezzo com'è nel film, con
l'audio originale di quel punto, oppure il file arrivato da Higgsfield così com'è.

Le versioni eliminate vanno in `lavoro/cestino/`, perché sono state pagate.

### Formati

**In entrata** vanno bene MKV, MP4, MOV, AVI, WebM, TS, M2TS, MPG, WMV, FLV e gli altri che ffmpeg sa leggere. Quando
serve, all'importazione si prepara una copia adatta in `lavoro/materiale/` e l'app lo dice: succede con video interlacciati, HDR
(diventano SDR), a frequenza variabile, ruotati o in codec vecchi. In quel caso anche l'esportazione parte dalla copia.

**In uscita**:

| Formato | Video | Audio e sottotitoli |
|---|---|---|
| MKV | come l'originale | tutto, com'è |
| MP4 | come l'originale; si apre con QuickTime, telefoni e TV | gli audio che l'MP4 non accetta diventano AAC |
| MP4 H.264 | tutto ricodificato, per dispositivi vecchi | AAC, al massimo 5.1 |
| MOV ProRes 422 | tutto ricodificato, per i programmi di montaggio; file molto grande | audio non compresso |

Negli ultimi tre i sottotitoli di testo restano, quelli a immagini (come i PGS dei Blu-ray) no: la finestra elenca cosa resta fuori.

### I tuoi video

Nella scheda *Spezzoni* si importano uno o più video, anche trascinandoli sulla finestra. Di ognuno si sceglie da dove comincia e:

- la **velocità**: quella del video (se finisce prima della selezione, il resto del film non cambia), oppure adattata alla
  durata della selezione;
- l'**immagine**: riempie l'inquadratura tagliando i bordi in più, oppure intera, con bande nere se le proporzioni sono diverse.

L'app ne tiene una copia: il file originale si può spostare. Poi lo spezzone è una versione come le altre, con confronto e rifiniture.

### L'audio del film

Sotto le miniature c'è la forma d'onda. Si seleziona un pezzo sulla timeline e dalla scheda *Audio* (o dalla tastiera) si può:

- **tagliare** (`⌘X`): il suono va negli appunti e al suo posto resta il silenzio. Niente si sposta: il resto rimane a tempo
  con le immagini;
- **copiare** (`⌘C`) e **incollare** (`⌘V`): si incolla dal punto in cui si è; se si è dentro la selezione, dal suo inizio e
  al massimo fino alla sua fine. La scheda dice sempre da dove;
- **importare** un suono da un file (MP3, M4A, WAV, FLAC e altri), anche trascinandolo sulla finestra, e incollarlo nel film;
- **esportare** l'audio della selezione o di tutto il film in M4A, MP3 o WAV, nella lingua che si sceglie.

Quello che si incolla sta al posto dell'audio del film oppure insieme. Ogni modifica si riascolta e si toglie quando si vuole;
`⌘Z` annulla l'ultima. Valgono per tutte le lingue: un pezzo del film incollato altrove resta in ciascuna nella sua lingua.
Nell'app si sente la prima traccia, in stereo; i file esportati tengono tutti i canali.

Esportando in MKV, con audio AC3, E-AC3 o AAC si ricomprimono solo i pochi istanti toccati e il resto resta identico byte per
byte. Con gli altri tipi (DTS, TrueHD, MP3…) si riscrive l'intera traccia in FLAC, senza perdita: il file può pesare di più.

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
| `⌘X` `⌘C` `⌘V` `⌘Z` | taglia, copia, incolla l'audio; annulla l'ultima modifica all'audio |

### Rifiniture

Ogni versione ha le sue, si cambiano quando si vuole e non costano nulla: anteprima ed esportazione passano dallo stesso calcolo.

- **Colore**: porta luce e colori della clip su quelli del film, misurandoli sugli stessi frame. Nelle clip vere il primo
  frame (e l'ultimo, se fissato) esce più scuro di circa due livelli su 255 e i successivi no: la correzione segue questo andamento.
- **Grana**: aggiunge solo quella che manca rispetto al film; oppure leggera o marcata, a scelta.
- **Movimento**, se la clip ha un ritmo diverso dal film (per esempio 30 fps): *netto* sceglie i frame più vicini, *fluido*
  costruisce quelli intermedi. Il fluido toglie gli scatti ma può sbavare sui movimenti rapidi.
- **Dissolvenze** iniziale e finale, in frame.

### Esportazione

Quella normale (MKV e MP4) ricodifica solo dal keyframe prima a quello dopo ogni sostituzione e copia tutto il resto senza toccarlo.
Alla fine confronta i dati compressi, uguali byte per byte fuori da quei tratti, e l'immagine attorno alle giunzioni; il file
prende il nome definitivo solo se il controllo riesce. Controlla anche che nel file l'audio stia accanto alle immagini che
accompagna: se è scritto lontano c'è, ma i lettori restano muti. Su un film di quasi tre ore con tre sostituzioni: circa 40 secondi.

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

`inserisci` ricodifica tutto il video: per un film intero conviene esportare dall'app. I comandi lavorano sul file così com'è,
senza la conversione che l'app fa all'importazione: vogliono film SDR, progressivi e a frequenza costante nel tratto sostituito.

Limiti attuali: una sostituzione cambia solo le immagini, anche con un proprio video (il suo audio va
importato a parte, da un file audio);
le modifiche all'audio si fanno nell'app, non dai comandi; non si regola il volume; una clip generata copre al
massimo 45 secondi (un proprio video quanto si vuole); si esporta in SDR.

Test (non usano la rete né il credito): `uv run pytest -n auto`

"""Comandi da terminale."""

import argparse
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import higgsfield as hf
from . import lavori, modelli
from .ff import ErroreFilm
from .film import Film, provini, ritaglia
from .montaggio import confronta_immagini, confronto, frame_della_clip, inserisci, misura, verifica
from .ritocco import prepara_toppa

def main(argv=None, radice=None, api=None):
    radice = Path(radice or Path.cwd())
    lavoro = radice / "lavoro"
    p = argparse.ArgumentParser(prog="fannyfilms", description=__doc__)
    sub = p.add_subparsers(dest="comando", required=True)

    c = sub.add_parser("ritaglia", help="crea un estratto breve senza ricodifica")
    c.add_argument("film")
    c.add_argument("--da", required=True, help="es. 0:45:00")
    c.add_argument("--durata", type=float, default=120, help="secondi")

    c = sub.add_parser("provini", help="foglio di miniature numerate")
    c.add_argument("film")
    c.add_argument("--da", default="0")
    c.add_argument("--a")

    c = sub.add_parser("prepara", help="estrae i frame e mostra il costo; non spende")
    c.add_argument("film")
    c.add_argument("--da", required=True, help="numero di frame o tempo")
    c.add_argument("--a", required=True, help="numero di frame o tempo (compreso)")
    c.add_argument("--modo", choices=lavori.MODI, required=True)
    c.add_argument("--prompt", required=True)
    c.add_argument("--modello", help=f"da immagine: {', '.join(modelli.IMMAGINE)}; per 'modifica': "
                                     f"{', '.join(modelli.VIDEO)} (di base il più economico)")
    c.add_argument("--risoluzione", choices=["480p", "720p", "1080p"], help="di base la più bassa del modello")
    c.add_argument("--nome", help="nome del lavoro")

    c = sub.add_parser("genera", help="invia a Higgsfield: SPENDE credito")
    c.add_argument("nome")
    c.add_argument("--max-usd", required=True, help="tetto: oltre questa cifra non invia")

    c = sub.add_parser("definitiva", help="prepara la versione 1080p di una bozza riuscita; non spende")
    c.add_argument("nome")

    c = sub.add_parser("riprendi", help="riprende l'attesa di un lavoro già inviato")
    c.add_argument("nome")

    c = sub.add_parser("inserisci", help="crea il nuovo MKV e lo verifica")
    c.add_argument("nomi", nargs="+")

    c = sub.add_parser("app", help="apre il visualizzatore nel browser")
    c.add_argument("--porta", type=int, default=8765)
    c.add_argument("--senza-browser", action="store_true")

    a = p.parse_args(argv)
    lavoro.mkdir(parents=True, exist_ok=True)
    azione = globals()[f"_{a.comando}"]
    if a.comando in ("genera", "riprendi"):
        azione(a, lavoro, api or hf.Higgsfield(*hf.credenziali(radice)))
    else:
        azione(a, lavoro)


def _app(a, lavoro):
    from .server import avvia_server  # qui: gli altri comandi non hanno bisogno del server

    avvia_server(lavoro.parent, a.porta, apri_browser=not a.senza_browser)


def _ritaglia(a, lavoro):
    uscita = lavoro / f"estratto-{re.sub(r'[^0-9]+', '', a.da)}.mkv"
    ritaglia(a.film, a.da, a.durata, uscita)
    film = Film.apri(uscita, lavoro / "cache")
    print(f"Estratto: {uscita} ({len(film.tempi)} frame a {float(film.fps):.3f} fps)")


def _provini(a, lavoro):
    film = Film.apri(a.film, lavoro / "cache")
    da = film.frame_da_tempo(a.da)
    fine = film.frame_da_tempo(a.a) if a.a else len(film.tempi) - 1
    print(f"Provini: {provini(film, lavoro / f'provini-{film.percorso.stem}-{da}-{fine}.jpg', da, fine)}")


def _prepara(a, lavoro):
    film = Film.apri(a.film, lavoro / "cache")
    da, fine = film.frame_da_tempo(a.da), film.frame_da_tempo(a.a)
    scheda, voce = lavori.prepara(film, lavoro, da, fine, a.modo, a.prompt, a.modello, a.risoluzione, a.nome)
    s, nome, n = lavori.leggi(scheda), scheda.parent.name, fine - da + 1
    print(f"Lavoro: {nome}\n  {lavori.MODI[a.modo]}, modello {s['modello']} a {s['risoluzione']}\n"
          f"  frame {da}-{fine} ({n} frame, {n / float(film.fps):.2f} s), area {s['riquadro'][0]}x{s['riquadro'][1]}")
    if voce["accelerazione"]:
        print(f"  La clip durerà {voce['secondi']} s: verrà accelerata {voce['accelerazione']:.2f}x.")
        if voce["termina_a"]:
            print(f"  Per evitarlo termina al frame {voce['termina_a']}.")
    _dove_generare(nome, voce["costo"])


def _definitiva(a, lavoro):
    scheda, costo = lavori.prepara_definitiva(lavori.trova(lavoro, a.nome))
    print(f"Lavoro: {scheda.parent.name}")
    _dove_generare(scheda.parent.name, costo)


def _dove_generare(nome, costo):
    print(f"  Costo da listino: ${costo}\nPer generare: fannyfilms genera \"{nome}\" --max-usd {costo}")


def _genera(a, lavoro, api):
    scheda = lavori.trova(lavoro, a.nome)
    try:
        tetto = Decimal(a.max_usd)
    except InvalidOperation:
        raise ErroreFilm("--max-usd deve essere un numero, per esempio 0.50") from None
    print("Preparo l'invio…")
    [s] = lavori.genera([scheda], api, tetto)
    print(f"Inviato: costo stimato ${s['costo_usd']}, richiesta {s['richiesta']}")
    _concludi(scheda, api)


def _riprendi(a, lavoro, api):
    scheda = lavori.trova(lavoro, a.nome)
    lavori.riprendi(scheda, api)
    _concludi(scheda, api)


def _concludi(scheda: Path, api):
    clip = api.attendi(scheda, scheda.parent / "generato.mp4")
    m = misura(clip)
    print(f"Scaricato: {clip}\n  {m['larghezza']}x{m['altezza']}, {float(m['fps']):.3f} fps, {m['frame']} frame, "
          f"{m['codec']} {m['pix_fmt']}, matrice {m['matrice']}, audio: {'sì' if m['audio'] else 'no'}")
    print(f"Per reinserirlo: fannyfilms inserisci \"{scheda.parent.name}\"")


def _inserisci(a, lavoro):
    schede = [lavori.trova(lavoro, n) for n in a.nomi]
    dati = [json.loads(s.read_text()) for s in schede]
    if len({d["film"] for d in dati}) != 1:
        raise ErroreFilm("I lavori appartengono a film diversi.")
    film, toppe = Film.apri(dati[0]["film"], lavoro / "cache"), []
    for scheda, d in zip(schede, dati):
        cartella = scheda.parent
        clip = lavori.clip(scheda, d)
        if not clip.exists():
            raise ErroreFilm(f"'{cartella.name}' non ha ancora una clip generata.")
        toppa, m = prepara_toppa(scheda, film, cartella / "toppa.mkv")
        toppe.append(toppa)
        relazione = {k: str(v) if k == "fps" else v for k, v in m.items()}
        for nome, quale in (("primo", 0), ("ultimo", m["frame"] - 1)):
            if nome == "ultimo" and d["modo"] == "inizio" or d["modo"] == lavori.SPEZZONE:
                continue
            relazione[f"aderenza_{nome}_frame"] = confronta_immagini(
                cartella / f"{nome}.png", frame_della_clip(clip, m, quale, cartella / f"generato-{nome}.png"))
        (cartella / "relazione.json").write_text(json.dumps(relazione, indent=2))
        print(f"{cartella.name}:")
        for k, v in relazione.items():
            print(f"  {k}: {v}")
    destinazione = schede[0].parent
    print("Creo il nuovo MKV…")
    nuovo = Film.apri(inserisci(film, toppe, destinazione / "montato.mkv"), lavoro / "cache")
    esito = verifica(film, nuovo, toppe, destinazione)
    for k, v in esito.items():
        print(f"  {k}: {v}")
    for t, scheda in zip(toppe, schede):
        print(f"Prima/dopo: {confronto(film, nuovo.percorso, t.a, t.b, scheda.parent / 'confronto.mp4')}")
    print(f"MKV: {nuovo.percorso}")
    if not esito["ok"]:
        raise ErroreFilm("La verifica ha trovato differenze fuori dalle parti sostituite: non usare questo file.")


def avvia():
    try:
        main()
    except ErroreFilm as e:
        sys.exit(f"Errore: {e}")
    except KeyboardInterrupt:
        sys.exit("\nInterrotto. Un lavoro già inviato si recupera con 'riprendi'.")

"""Applicazioni e listino da file CSV, e abbinamento delle commesse alle applicazioni.

Come nel gestionale: l'**applicazione** è la macro area (Gepadial, Lurto, Integrazioni…, nel codice `Prodotto`);
il **prodotto** è la voce del listino, cioè un modulo dell'applicazione o l'applicazione stessa (nel codice `Articolo`).

- `applicazioni.csv` (nome; alias; descrizione; attivo): l'applicazione si riconosce dal nome; alias separati da virgola.
- `listino.csv` (codice; descrizione; applicazione; unita; prezzo; iva; note; attivo): il prodotto si riconosce dal
  codice; l'applicazione si indica col nome o con un alias.
- Abbinamento: il nome o un alias dell'applicazione cercato nel titolo e nella descrizione delle commesse che non ne
  hanno una; le proposte vanno in un file da rivedere (colonna conferma: si / no / ?) e si applicano solo quelle
  confermate.

Gli import sono ripetibili: aggiornano chi c'è già con i valori del file e non cancellano niente (le applicazioni e i
prodotti che mancano dal file si segnalano soltanto). Senza `scrivi` sono una prova a vuoto. Si accettano anche i
file con le intestazioni di prima («prodotto» al posto di «applicazione»).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from pmo.db.models import Articolo, Pratica, Prodotto
from pmo.services import file_csv

COLONNE_PRODOTTI = ["nome", "alias", "descrizione", "attivo"]
COLONNE_LISTINO = ["codice", "descrizione", "applicazione", "unita", "prezzo", "iva", "note", "attivo"]
COLONNE_ABBINAMENTI = ["commessa", "titolo", "cliente", "applicazione", "alternative", "trovato_in", "conferma"]

ALIAS_PRODOTTI = {"applicazione": "nome", "nome applicazione": "nome", "prodotto": "nome", "nome prodotto": "nome", "alias": "alias", "sinonimi": "alias", "attivo": "attivo"}
ALIAS_LISTINO = {
    "codice articolo": "codice", "articolo": "codice", "codice prodotto": "codice", "modulo": "codice",
    "prodotto": "applicazione", "area": "applicazione",
    "unità": "unita", "unita di misura": "unita", "unità di misura": "unita", "um": "unita",
    "prezzo di listino": "prezzo", "prezzo listino": "prezzo", "prezzo (€)": "prezzo", "prezzo unitario": "prezzo",
    "iva %": "iva", "aliquota iva": "iva", "aliquota": "iva",
}
ALIAS_ABBINAMENTI = {"codice": "commessa", "commessa": "commessa", "codice commessa": "commessa", "prodotto": "applicazione"}


@dataclass
class Esito:
    nuovi: list[str] = field(default_factory=list)
    aggiornati: list[str] = field(default_factory=list)  # «chiave: cosa cambia»
    invariati: int = 0
    scartate: list[tuple[int, str]] = field(default_factory=list)
    assenti_dal_file: list[str] = field(default_factory=list)


def _cambi(oggetto: object, valori: dict[str, object]) -> list[str]:
    return [k for k, v in valori.items() if getattr(oggetto, k) != v]


def _applica(oggetto: object, valori: dict[str, object]) -> None:
    for k, v in valori.items():
        setattr(oggetto, k, v)


# --- prodotti ------------------------------------------------------------------------------------------------------


def importa_prodotti(session: Session, percorso: Path, *, scrivi: bool) -> Esito:
    esito = Esito()
    esistenti = {p.nome.lower(): p for p in session.scalars(select(Prodotto)).all()}
    visti: set[str] = set()
    for n, d in file_csv.leggi_tabella(percorso, ALIAS_PRODOTTI, obbligatorie=("nome",)):
        nome = d.get("nome", "")
        if not nome:
            esito.scartate.append((n, "nome vuoto"))
            continue
        if nome.lower() in visti:
            esito.scartate.append((n, f"«{nome}» ripetuto"))
            continue
        attivo = file_csv.sino(d.get("attivo", ""))
        if attivo is None:
            esito.scartate.append((n, f"{nome}: attivo «{d['attivo']}» non è sì o no"))
            continue
        visti.add(nome.lower())
        valori = {"nome": nome, "alias": file_csv.elenco(d.get("alias", "")), "descrizione": d.get("descrizione", ""), "attivo": attivo}
        prodotto = esistenti.get(nome.lower())  # stesso nome a meno delle maiuscole: si aggiorna anche la grafia
        if prodotto is None:
            esito.nuovi.append(nome)
            if scrivi:
                session.add(Prodotto(**valori))
        elif cambi := _cambi(prodotto, valori):
            esito.aggiornati.append(f"{prodotto.nome}: {', '.join(cambi)}")
            if scrivi:
                _applica(prodotto, valori)
        else:
            esito.invariati += 1
    esito.assenti_dal_file = sorted(p.nome for k, p in esistenti.items() if k not in visti)
    if scrivi:
        session.flush()
    return esito


def esporta_prodotti(session: Session, percorso: Path) -> int:
    prodotti = session.scalars(select(Prodotto).order_by(Prodotto.nome)).all()
    file_csv.scrivi_tabella(
        percorso,
        COLONNE_PRODOTTI,
        [{"nome": p.nome, "alias": ", ".join(p.alias or []), "descrizione": p.descrizione, "attivo": "si" if p.attivo else "no"} for p in prodotti],
    )
    return len(prodotti)


# --- listino -------------------------------------------------------------------------------------------------------


def _prodotti_per_nome(session: Session) -> dict[str, Prodotto]:
    """Nome e alias (in minuscolo) → prodotto."""
    mappa: dict[str, Prodotto] = {}
    for p in session.scalars(select(Prodotto)).all():
        for voce in [*(p.alias or []), p.nome]:  # il nome vince su un alias uguale di un altro prodotto
            mappa[voce.strip().lower()] = p
    return mappa


def importa_listino(session: Session, percorso: Path, *, scrivi: bool) -> Esito:
    esito = Esito()
    prodotti = _prodotti_per_nome(session)
    esistenti = {a.codice.lower(): a for a in session.scalars(select(Articolo)).all()}
    visti: set[str] = set()
    for n, d in file_csv.leggi_tabella(percorso, ALIAS_LISTINO, obbligatorie=("codice",)):
        codice = d.get("codice", "")
        if not codice:
            esito.scartate.append((n, "codice vuoto"))
            continue
        if codice.lower() in visti:
            esito.scartate.append((n, f"{codice} ripetuto"))
            continue
        try:
            prezzo = file_csv.decimale(d.get("prezzo", ""))
            iva = file_csv.decimale(d.get("iva", ""))
        except file_csv.ErroreFile as exc:
            esito.scartate.append((n, f"{codice}: {exc}"))
            continue
        attivo = file_csv.sino(d.get("attivo", ""))
        if attivo is None:
            esito.scartate.append((n, f"{codice}: attivo «{d['attivo']}» non è sì o no"))
            continue
        prodotto = None
        if d.get("applicazione"):
            prodotto = prodotti.get(d["applicazione"].lower())
            if prodotto is None:
                esito.scartate.append((n, f"{codice}: applicazione «{d['applicazione']}» sconosciuta (aggiungila prima a applicazioni.csv)"))
                continue
        visti.add(codice.lower())
        valori = {
            "descrizione": d.get("descrizione", ""),
            "prodotto_id": prodotto.id if prodotto else None,
            "unita": d.get("unita", ""),
            "prezzo_listino": prezzo.quantize(Decimal("0.01")) if prezzo is not None else None,
            "aliquota_iva": iva,
            "note": d.get("note", ""),
            "attivo": attivo,
        }
        articolo = esistenti.get(codice.lower())
        if articolo is None:
            esito.nuovi.append(f"{codice} · {valori['descrizione'][:60]}")
            if scrivi:
                session.add(Articolo(codice=codice, **valori))
        elif cambi := _cambi(articolo, valori):
            esito.aggiornati.append(f"{articolo.codice}: {', '.join(cambi)}")
            if scrivi:
                _applica(articolo, valori)
        else:
            esito.invariati += 1
    esito.assenti_dal_file = sorted(a.codice for k, a in esistenti.items() if k not in visti)
    if scrivi:
        session.flush()
    return esito


def esporta_listino(session: Session, percorso: Path) -> int:
    articoli = session.scalars(select(Articolo).options(selectinload(Articolo.prodotto)).order_by(Articolo.codice)).all()
    file_csv.scrivi_tabella(
        percorso,
        COLONNE_LISTINO,
        [
            {
                "codice": a.codice, "descrizione": a.descrizione, "applicazione": a.prodotto.nome if a.prodotto else "",
                "unita": a.unita, "prezzo": file_csv.numero_testo(a.prezzo_listino), "iva": file_csv.numero_testo(a.aliquota_iva),
                "note": a.note, "attivo": "si" if a.attivo else "no",
            }
            for a in articoli
        ],
    )
    return len(articoli)


# --- abbinamento commesse → applicazione -------------------------------------------------------------------------------


def _parole(testo: str) -> list[str]:
    s = unicodedata.normalize("NFKD", testo or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).split()


def _posizione(termine: list[str], parole: list[str]) -> int | None:
    """Dove compare il termine nel testo, per parole intere. L'ultima parola di un termine lungo almeno 5 lettere
    vale anche come inizio di parola («gepadial» trova «GepadialWeb»); un termine di più parole si trova anche
    scritto attaccato («T-MED» e «TMED»)."""
    if not termine:
        return None
    k = len(termine)
    for i in range(len(parole) - k + 1):
        if parole[i : i + k - 1] == termine[:-1]:
            ultima, parola = termine[-1], parole[i + k - 1]
            if parola == ultima or (len(ultima) >= 5 and parola.startswith(ultima)):
                return i
    if k > 1:
        unito = "".join(termine)
        for i, parola in enumerate(parole):
            if parola == unito or (len(unito) >= 5 and parola.startswith(unito)):
                return i
    return None


@dataclass
class Proposta:
    pratica: Pratica
    prodotti: list[Prodotto]  # in ordine di comparsa: il primo è la proposta
    trovato_in: str  # titolo, descrizione o ""


def proponi_prodotti(session: Session, *, anche_con_prodotto: bool = False) -> list[Proposta]:
    termini = [
        (p, _parole(voce))
        for p in session.scalars(select(Prodotto).where(Prodotto.attivo.is_(True))).all()
        for voce in [p.nome, *(p.alias or [])]
    ]
    query = select(Pratica).options(selectinload(Pratica.cliente)).order_by(Pratica.codice)
    if not anche_con_prodotto:
        query = query.where(Pratica.prodotto_id.is_(None))
    proposte = []
    for pratica in session.scalars(query).all():
        trovati, dove = {}, ""
        for campo in ("titolo", "descrizione"):
            parole = _parole(getattr(pratica, campo) or "")
            for prodotto, termine in termini:
                pos = _posizione(termine, parole)
                if pos is not None and (prodotto.id not in trovati or pos < trovati[prodotto.id][0]):
                    trovati[prodotto.id] = (pos, prodotto)
            if trovati:
                dove = campo
                break
        ordinati = [p for _, p in sorted(trovati.values(), key=lambda x: x[0])]
        proposte.append(Proposta(pratica, ordinati, dove))
    return proposte


def scrivi_proposte(proposte: list[Proposta], percorso: Path) -> None:
    righe = []
    for pr in proposte:
        p = pr.pratica
        principale = pr.prodotti[0].nome if pr.prodotti else ""
        conferma = "" if not pr.prodotti else ("si" if len(pr.prodotti) == 1 and pr.trovato_in == "titolo" else "?")
        righe.append({
            "commessa": p.codice, "titolo": p.titolo, "cliente": p.cliente.nome if p.cliente else "",
            "applicazione": principale, "alternative": ", ".join(x.nome for x in pr.prodotti[1:]),
            "trovato_in": pr.trovato_in or "-", "conferma": conferma,
        })
    file_csv.scrivi_tabella(percorso, COLONNE_ABBINAMENTI, righe)


def applica_abbinamenti(session: Session, percorso: Path, *, scrivi: bool) -> Esito:
    """Assegna l'applicazione alle commesse con conferma «si» (e un'applicazione indicata); le altre righe si saltano."""
    esito = Esito()
    prodotti = _prodotti_per_nome(session)
    for n, d in file_csv.leggi_tabella(percorso, ALIAS_ABBINAMENTI, obbligatorie=("commessa", "applicazione", "conferma")):
        if file_csv.sino(d.get("conferma", ""), predefinito=False) is not True or not d.get("applicazione"):
            continue
        pratica = session.scalar(select(Pratica).where(Pratica.codice == d["commessa"]))
        if pratica is None:
            esito.scartate.append((n, f"commessa {d['commessa']} inesistente"))
            continue
        prodotto = prodotti.get(d["applicazione"].lower())
        if prodotto is None:
            esito.scartate.append((n, f"{pratica.codice}: applicazione «{d['applicazione']}» sconosciuta"))
            continue
        if pratica.prodotto_id == prodotto.id:
            esito.invariati += 1
            continue
        prima = pratica.prodotto.nome if pratica.prodotto else None
        (esito.aggiornati if prima else esito.nuovi).append(f"{pratica.codice} → {prodotto.nome}" + (f" (era {prima})" if prima else ""))
        if scrivi:
            pratica.prodotto = prodotto
    if scrivi:
        session.flush()
    return esito

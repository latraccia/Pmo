"""Chi segue cosa, con file CSV da aprire in Excel.

- `clienti_commerciali.csv`: il commerciale di riferimento di ogni cliente (le commesse del cliente lo ereditano);
- `commesse_responsabili.csv`: responsabile e sostituto di ogni commessa aperta.

Il file esportato contiene la situazione attuale: si corregge e si reimporta, con una prova a vuoto prima. Una persona
si indica con l'email, con la parte prima della @ («fnicoletti»), con il nome o con il cognome; una cella vuota toglie l'assegnazione.
Le commesse chiuse e annullate non sono nel file e non si toccano.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from pmo.db.models import STATI_TERMINALI, Cliente, Pratica, StatoVerifica, User
from pmo.services import file_csv

COLONNE_CLIENTI = ["cliente", "tipo", "commesse_aperte", "applicazioni", "commerciale"]
COLONNE_COMMESSE = ["commessa", "titolo", "cliente", "applicazione", "tipo", "fase", "commerciale", "responsabile", "sostituto"]
ALIAS_CLIENTI = {"nome": "cliente", "nome cliente": "cliente", "commerciale di riferimento": "commerciale"}
ALIAS_COMMESSE = {"codice": "commessa", "codice commessa": "commessa"}


@dataclass
class EsitoAssegnazioni:
    cambiate: list[str] = field(default_factory=list)
    invariate: int = 0
    scartate: list[tuple[int, str]] = field(default_factory=list)


def _chiavi(u: User) -> set[str]:
    """Email, parte prima della @, nome completo, cognome, «nome cognome» e «cognome nome» (primo nome e ultima parola)."""
    parole = (u.nome or "").lower().split()
    chiavi = {u.email.lower(), u.email.split("@")[0].lower(), " ".join(parole)}
    if len(parole) >= 2:
        nome, cognome = parole[0], parole[-1]
        chiavi |= {cognome, f"{nome} {cognome}", f"{cognome} {nome}", " ".join(parole[1:] + parole[:1])}
    return chiavi


class Persone:
    """Trova un utente attivo dall'email, dalla parte prima della @, dal nome o dal cognome (maiuscole e spazi non
    contano). Un cognome condiviso da due persone è ambiguo: serve il nome o l'email."""

    def __init__(self, session: Session):
        self.per_chiave: dict[str, User | None] = {}
        for u in session.scalars(select(User).where(User.attivo.is_(True))).all():
            for chiave in _chiavi(u):
                if not chiave:
                    continue
                # due persone con la stessa chiave (lo stesso nome): la chiave non basta, serve l'email
                self.per_chiave[chiave] = None if chiave in self.per_chiave and self.per_chiave[chiave] is not u else u

    def trova(self, testo: str) -> tuple[User | None, str | None]:
        """(utente, errore); cella vuota = (None, None)."""
        chiave = " ".join((testo or "").lower().split())
        if not chiave:
            return None, None
        if chiave not in self.per_chiave:
            return None, f"«{testo}» non è un utente attivo"
        utente = self.per_chiave[chiave]
        if utente is None:
            return None, f"«{testo}» è ambiguo: usa l'email"
        return utente, None


def _nome(u: User | None) -> str:
    return u.email if u is not None else ""


def _aperte(session: Session):  # noqa: ANN202
    return session.scalars(
        select(Pratica)
        .options(selectinload(Pratica.cliente).selectinload(Cliente.commerciale), selectinload(Pratica.prodotto),
                 selectinload(Pratica.responsabile), selectinload(Pratica.sostituto))
        .where(Pratica.stato.notin_([s.value for s in STATI_TERMINALI]), Pratica.stato_verifica != StatoVerifica.RIFIUTATO.value)
        .order_by(Pratica.codice)
    ).all()


# --- commerciali dei clienti ------------------------------------------------------------------------------------


def esporta_commerciali(session: Session, percorso: Path) -> int:
    per_cliente: dict[int, list[Pratica]] = {}
    for p in _aperte(session):
        if p.cliente_id:
            per_cliente.setdefault(p.cliente_id, []).append(p)
    clienti = session.scalars(select(Cliente).options(selectinload(Cliente.commerciale)).where(Cliente.attivo.is_(True))).all()
    clienti = sorted(clienti, key=lambda c: (-len(per_cliente.get(c.id, [])), c.nome.lower()))
    righe = []
    for c in clienti:
        commesse = per_cliente.get(c.id, [])
        app = Counter(p.prodotto.nome for p in commesse if p.prodotto)
        righe.append({
            "cliente": c.nome, "tipo": c.tipo, "commesse_aperte": len(commesse),
            "applicazioni": ", ".join(n for n, _ in app.most_common(3)), "commerciale": _nome(c.commerciale),
        })
    file_csv.scrivi_tabella(percorso, COLONNE_CLIENTI, righe)
    return len(righe)


def importa_commerciali(session: Session, percorso: Path, *, scrivi: bool) -> EsitoAssegnazioni:
    esito = EsitoAssegnazioni()
    persone = Persone(session)
    clienti = {c.nome.lower(): c for c in session.scalars(select(Cliente)).all()}
    for n, d in file_csv.leggi_tabella(percorso, ALIAS_CLIENTI, obbligatorie=("cliente", "commerciale")):
        cliente = clienti.get((d.get("cliente") or "").strip().lower())
        if cliente is None:
            esito.scartate.append((n, f"cliente «{d.get('cliente')}» inesistente"))
            continue
        utente, errore = persone.trova(d.get("commerciale", ""))
        if errore:
            esito.scartate.append((n, f"{cliente.nome}: {errore}"))
            continue
        nuovo = utente.id if utente else None
        if cliente.commerciale_user_id == nuovo:
            esito.invariate += 1
            continue
        esito.cambiate.append(f"{cliente.nome}: {_nome(cliente.commerciale) or '-'} → {_nome(utente) or '-'}")
        if scrivi:
            cliente.commerciale = utente
    if scrivi:
        session.flush()
    return esito


# --- responsabili delle commesse --------------------------------------------------------------------------------


def esporta_responsabili(session: Session, percorso: Path) -> int:
    righe = [
        {
            "commessa": p.codice, "titolo": p.titolo, "cliente": p.cliente.nome if p.cliente else "",
            "applicazione": p.prodotto.nome if p.prodotto else "", "tipo": "interna" if p.interna else p.tipo, "fase": p.stato,
            "commerciale": _nome(p.commerciale), "responsabile": _nome(p.responsabile), "sostituto": _nome(p.sostituto),
        }
        for p in _aperte(session)
    ]
    file_csv.scrivi_tabella(percorso, COLONNE_COMMESSE, righe)
    return len(righe)


def importa_responsabili(session: Session, percorso: Path, *, scrivi: bool) -> EsitoAssegnazioni:
    esito = EsitoAssegnazioni()
    persone = Persone(session)
    pratiche = {p.codice: p for p in _aperte(session)}
    for n, d in file_csv.leggi_tabella(percorso, ALIAS_COMMESSE, obbligatorie=("commessa", "responsabile", "sostituto")):
        pratica = pratiche.get((d.get("commessa") or "").strip())
        if pratica is None:
            esito.scartate.append((n, f"commessa {d.get('commessa')} inesistente o chiusa"))
            continue
        responsabile, errore_r = persone.trova(d.get("responsabile", ""))
        sostituto, errore_s = persone.trova(d.get("sostituto", ""))
        if errore_r or errore_s:
            esito.scartate.append((n, f"{pratica.codice}: {errore_r or errore_s}"))
            continue
        if responsabile is not None and sostituto is not None and responsabile.id == sostituto.id:
            esito.scartate.append((n, f"{pratica.codice}: responsabile e sostituto sono la stessa persona"))
            continue
        nuovi = (responsabile.id if responsabile else None, sostituto.id if sostituto else None)
        if (pratica.responsabile_user_id, pratica.sostituto_user_id) == nuovi:
            esito.invariate += 1
            continue
        esito.cambiate.append(f"{pratica.codice}: responsabile {_nome(responsabile) or '-'}, sostituto {_nome(sostituto) or '-'}")
        if scrivi:
            pratica.responsabile = responsabile
            pratica.sostituto = sostituto
    if scrivi:
        session.flush()
    return esito

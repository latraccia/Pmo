"""Utenti: eliminazione e import da file.

Eliminare un utente non cancella niente del lavoro fatto: i riferimenti a lui (responsabile, sostituto, chi ha creato
o confermato qualcosa) restano vuoti, la cronologia resta. Non si elimina sé stessi né chi possiede una casella
collegata (prima si scollega la casella o la si assegna a un altro).

Il file degli utenti è un CSV (Excel: «CSV UTF-8» o «CSV delimitato dal separatore di elenco») con le colonne
email, nome, ruolo, team; il ruolo vuoto vale «operativo»; i team sono separati da virgola o barra verticale.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from pmo.db.base import Base
from pmo.db.models import Account, Team, User
from pmo.permessi import ETICHETTE_RUOLO, Ruolo, ruolo_valido
from pmo.services import file_csv


class ErroreUtenti(ValueError):
    pass


def elimina_utente(session: Session, persona: User, chi: User) -> None:
    if persona.id == chi.id:
        raise ErroreUtenti("Non puoi eliminare te stesso.")
    caselle = session.scalars(select(Account.email).where(Account.owner_user_id == persona.id)).all()
    if caselle:
        raise ErroreUtenti(f"{persona.email} possiede la casella {', '.join(caselle)}: scollegala o assegnala a un altro prima di eliminarlo.")
    # ogni colonna che punta a users.id: le appartenenze si cancellano, gli altri riferimenti restano vuoti
    for tabella in Base.metadata.sorted_tables:
        for colonna in tabella.columns:
            if not any(fk.column.table.name == "users" for fk in colonna.foreign_keys) or tabella.name == "users":
                continue
            if colonna.primary_key or not colonna.nullable:
                session.execute(delete(tabella).where(colonna == persona.id))
            else:
                session.execute(update(tabella).where(colonna == persona.id).values({colonna.name: None}))
    session.expire_all()
    session.delete(session.get(User, persona.id))
    session.flush()


# --- import ------------------------------------------------------------------------------------------------------------

ALIAS_COLONNE = {
    "email": "email", "e-mail": "email", "mail": "email", "indirizzo": "email",
    "nome": "nome", "nome e cognome": "nome", "nominativo": "nome", "cognome e nome": "nome",
    "ruolo": "ruolo", "team": "team", "teams": "team", "gruppo": "team", "gruppi": "team",
}
RUOLI_PER_ETICHETTA = {v.lower(): k for k, v in ETICHETTE_RUOLO.items()}


@dataclass
class RigaUtente:
    riga: int
    email: str
    nome: str
    ruolo: str
    team: list[str]


@dataclass
class EsitoImport:
    nuovi: list[RigaUtente] = field(default_factory=list)
    aggiornati: list[RigaUtente] = field(default_factory=list)
    scartate: list[tuple[int, str]] = field(default_factory=list)
    team_mancanti: set[str] = field(default_factory=set)


def leggi_utenti(percorso: Path) -> tuple[list[RigaUtente], list[tuple[int, str]]]:
    try:
        tabella = file_csv.leggi_tabella(percorso, ALIAS_COLONNE, obbligatorie=("email",))
    except file_csv.ErroreFile as exc:
        raise ErroreUtenti(str(exc)) from exc
    utenti, scartate, viste = [], [], set()
    for n, d in tabella:
        email = d.get("email", "").lower()
        if "@" not in email or " " in email:
            scartate.append((n, f"email non valida «{email}»"))
            continue
        if email in viste:
            scartate.append((n, f"{email} ripetuta"))
            continue
        testo_ruolo = d.get("ruolo", "")
        ruolo = ruolo_valido(testo_ruolo) or (Ruolo(RUOLI_PER_ETICHETTA[testo_ruolo.lower()]) if testo_ruolo.lower() in RUOLI_PER_ETICHETTA else None)
        if testo_ruolo and ruolo is None:
            scartate.append((n, f"{email}: ruolo «{testo_ruolo}» sconosciuto (validi: {', '.join(r.value for r in Ruolo)})"))
            continue
        team = file_csv.elenco(d.get("team", ""))
        viste.add(email)
        utenti.append(RigaUtente(n, email, d.get("nome", ""), (ruolo or Ruolo.OPERATIVO).value, team))
    return utenti, scartate


def importa_utenti(session: Session, utenti: list[RigaUtente], *, scrivi: bool, aggiorna: bool = False) -> EsitoImport:
    """Crea gli utenti che mancano (e li mette nei team indicati). Quelli che ci sono già si toccano solo con
    `aggiorna`: nome e ruolo dal file, team aggiunti (mai tolti)."""
    esito = EsitoImport()
    team_per_nome = {t.nome.lower(): t for t in session.scalars(select(Team)).all()}
    for r in utenti:
        squadre = []
        for nome in r.team:
            t = team_per_nome.get(nome.lower())
            if t is None:
                esito.team_mancanti.add(nome)
            else:
                squadre.append(t)
        u = session.scalar(select(User).where(User.email == r.email))
        if u is None:
            esito.nuovi.append(r)
            if scrivi:
                u = User(email=r.email, nome=r.nome or r.email, ruolo=r.ruolo, attivo=True, riceve_digest=True)
                session.add(u)
                u.teams = squadre
        else:
            nuovi_team = [t for t in squadre if t not in u.teams]
            if not aggiorna or ((r.nome or u.nome) == u.nome and r.ruolo == u.ruolo and not nuovi_team):
                continue  # senza --aggiorna, o già uguale al file
            esito.aggiornati.append(r)
            if scrivi:
                u.nome = r.nome or u.nome
                u.ruolo = r.ruolo
                u.teams = [*u.teams, *nuovi_team]
    if scrivi:
        session.flush()
    return esito

"""Scelta della commessa a cui unire una commessa o collegare una mail o un documento.

Al posto del codice scritto a mano, la finestra «Scegli la commessa» mostra le commesse con i dati per
riconoscerle. In cima vanno le suggerite, con il motivo:

- **stessa conversazione**: commesse che hanno già mail dello stesso thread Gmail;
- **stesso mittente**: commesse che hanno già mail dello stesso indirizzo esterno;
- **stesso cliente**: commesse del cliente della commessa, della mail (dal dominio o da un referente) o del
  documento.

Le proposte si possono scegliere: due commesse proposte dalla stessa conversazione si uniscono prima di
confermarle.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session, selectinload

from pmo.config import Settings, get_settings
from pmo.db.models import (
    Cliente,
    ContattoCliente,
    Documento,
    Evento,
    Messaggio,
    Pratica,
    StatoPratica,
    StatoVerifica,
    TipoFonte,
    User,
)
from pmo.ingest.catalogo import Catalogo
from pmo.permessi import elemento_visibile, filtra_pratiche, pratica_visibile

LIMITE = 40
CHIUSE = (StatoPratica.CHIUSA.value,)
MOTIVI = {"thread": "Stessa conversazione", "mittente": "Stesso mittente", "cliente": "Stesso cliente"}
PER = ("pratica", "messaggio", "documento")


@dataclass
class Contesto:
    """Cosa si sta collegando: serve a escludere la commessa stessa e a suggerire quelle vicine."""

    escludi_id: int | None = None
    cliente_id: int | None = None
    thread: tuple[int, str] | None = None  # (casella, thread Gmail)
    mittente: str | None = None


@dataclass
class Voce:
    pratica: Pratica
    mail: int = 0
    eventi: int = 0
    ultime_mail: list[str] = field(default_factory=list)
    motivi: list[str] = field(default_factory=list)

    @property
    def etichette_motivi(self) -> list[str]:
        return [MOTIVI[m] for m in self.motivi]


def _interno(email: str, settings: Settings) -> bool:
    dominio = email.rsplit("@", 1)[-1].lower()
    return any(dominio == d.lower() or dominio.endswith("." + d.lower()) for d in settings.internal_domains)


def _cliente_degli_indirizzi(session: Session, indirizzi: list[str], settings: Settings) -> int | None:
    esterni = [i for i in indirizzi if i and "@" in i and not _interno(i, settings)]
    if not esterni:
        return None
    clienti = list(session.scalars(select(Cliente).options(selectinload(Cliente.contatti))))
    catalogo = Catalogo(clienti=clienti, prodotti=[], team=[], pratiche=[], domini_interni=list(settings.internal_domains))
    for indirizzo in esterni:
        if (cliente := catalogo.cliente_per_dominio(indirizzo)) is not None:
            return cliente.id
    return None


def contesto_per(session: Session, utente: User, per: str, elemento_id: int | None, settings: Settings | None = None) -> Contesto:
    """Il contesto dell'elemento da collegare, se l'utente lo vede; altrimenti un contesto vuoto."""
    settings = settings or get_settings()
    if per == "pratica" and elemento_id:
        pratica = session.get(Pratica, elemento_id)
        if pratica is not None and pratica_visibile(session, pratica, utente):
            return Contesto(escludi_id=pratica.id, cliente_id=pratica.cliente_id)
    elif per == "messaggio" and elemento_id:
        m = session.get(Messaggio, elemento_id)
        if m is not None and elemento_visibile(session, m, utente):
            indirizzi = [m.from_email or "", *(m.to_emails or []), *(m.cc_emails or [])]
            mittente = (m.from_email or "").lower() or None
            return Contesto(
                escludi_id=m.pratica_id,
                cliente_id=(m.pratica.cliente_id if m.pratica else None) or _cliente_degli_indirizzi(session, indirizzi, settings),
                thread=(m.account_id, m.gmail_thread_id) if m.gmail_thread_id else None,
                mittente=mittente if mittente and not _interno(mittente, settings) else None,
            )
    elif per == "documento" and elemento_id:
        d = session.get(Documento, elemento_id)
        if d is not None and elemento_visibile(session, d, utente):
            autore = (d.ultimo_autore or "").lower()
            return Contesto(
                escludi_id=d.pratica_id,
                cliente_id=(d.pratica.cliente_id if d.pratica else None) or _cliente_degli_indirizzi(session, [autore], settings),
            )
    return Contesto()


def _filtro_testo(q: str):  # noqa: ANN202
    """Ogni parola deve comparire nel codice, nel titolo, nel cliente o in un suo referente."""
    condizioni = []
    for parola in q.split()[:6]:
        like = f"%{parola}%"
        condizioni.append(
            or_(
                Pratica.codice.ilike(like),
                Pratica.titolo.ilike(like),
                Pratica.descrizione.ilike(like),
                Pratica.cliente.has(Cliente.nome.ilike(like)),
                exists().where(
                    ContattoCliente.cliente_id == Pratica.cliente_id,
                    or_(ContattoCliente.nome.ilike(like), ContattoCliente.email.ilike(like)),
                ),
            )
        )
    return and_(*condizioni)


def _ids_suggeriti(session: Session, contesto: Contesto) -> dict[int, list[str]]:
    motivi: dict[int, list[str]] = {}

    def aggiungi(ids, motivo: str) -> None:  # noqa: ANN001
        for pid in ids:
            if pid and pid != contesto.escludi_id and motivo not in motivi.setdefault(pid, []):
                motivi[pid].append(motivo)

    if contesto.thread:
        account_id, thread = contesto.thread
        aggiungi(session.scalars(select(Messaggio.pratica_id).where(Messaggio.account_id == account_id, Messaggio.gmail_thread_id == thread).distinct()), "thread")
    if contesto.mittente:
        aggiungi(session.scalars(select(Messaggio.pratica_id).where(func.lower(Messaggio.from_email) == contesto.mittente).distinct()), "mittente")
    if contesto.cliente_id:
        aggiungi(session.scalars(select(Pratica.id).where(Pratica.cliente_id == contesto.cliente_id)), "cliente")
    return motivi


def cerca(
    session: Session,
    utente: User,
    contesto: Contesto,
    *,
    q: str = "",
    proposte: bool = True,
    chiuse: bool = False,
    limite: int = LIMITE,
) -> tuple[list[Voce], list[Voce]]:
    """Le commesse che l'utente può scegliere: prima le suggerite (con il motivo), poi le altre, dalle più
    recenti. Le annullate non si scelgono mai, le chiuse e le proposte solo se richiesto."""
    query = filtra_pratiche(select(Pratica), utente).where(Pratica.stato != StatoPratica.ANNULLATA.value)
    if contesto.escludi_id:
        query = query.where(Pratica.id != contesto.escludi_id)
    if not proposte:
        query = query.where(Pratica.stato_verifica == StatoVerifica.CONFERMATO.value)
    if not chiuse:
        query = query.where(Pratica.stato.notin_(CHIUSE))
    if q.strip():
        query = query.where(_filtro_testo(q.strip()))
    query = query.options(selectinload(Pratica.cliente), selectinload(Pratica.responsabile))
    motivi = _ids_suggeriti(session, contesto)

    suggerite: list[Pratica] = []
    if motivi:
        suggerite = list(session.scalars(query.where(Pratica.id.in_(motivi))))
        peso = {"thread": 0, "mittente": 1, "cliente": 2}
        suggerite.sort(key=lambda p: str(p.ultimo_evento_at or p.created_at or ""), reverse=True)
        suggerite.sort(key=lambda p: min(peso[m] for m in motivi[p.id]))  # stabile: a parità, la più recente
        suggerite = suggerite[:limite]
    altre = list(
        session.scalars(
            query.where(Pratica.id.notin_([p.id for p in suggerite]) if suggerite else True)
            .order_by(Pratica.ultimo_evento_at.desc().nulls_last(), Pratica.codice.desc())
            .limit(max(0, limite - len(suggerite)))
        )
    )
    voci = {p.id: Voce(pratica=p, motivi=motivi.get(p.id, [])) for p in suggerite + altre}
    _completa(session, voci)
    return [voci[p.id] for p in suggerite], [voci[p.id] for p in altre]


def _completa(session: Session, voci: dict[int, Voce]) -> None:
    """Numero di mail ed eventi e oggetto delle ultime due mail, con tre query per tutto l'elenco."""
    if not voci:
        return
    ids = list(voci)
    for pid, n in session.execute(select(Messaggio.pratica_id, func.count()).where(Messaggio.pratica_id.in_(ids)).group_by(Messaggio.pratica_id)):
        voci[pid].mail = n
    for pid, n in session.execute(
        select(Evento.pratica_id, func.count()).where(Evento.pratica_id.in_(ids), Evento.fonte_tipo != TipoFonte.SISTEMA.value).group_by(Evento.pratica_id)
    ):
        voci[pid].eventi = n
    for pid, oggetto in session.execute(select(Messaggio.pratica_id, Messaggio.subject).where(Messaggio.pratica_id.in_(ids)).order_by(Messaggio.data.desc())):
        if len(voci[pid].ultime_mail) < 2 and oggetto:
            voci[pid].ultime_mail.append(oggetto)

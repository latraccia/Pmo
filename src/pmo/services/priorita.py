"""Priorità della commessa: P1 critica … P5 manutenzione.

- Le manutenzioni stanno in P5, e così le commesse interne (ordini interni di La Traccia).
- Le forniture si classificano in automatico dall'età della commessa (giorni dalla data di inizio): P4 appena aperte,
  P3 dopo `giorni_media`, P2 dopo `giorni_alta`. P1 non viene mai assegnata in automatico: è un segnale che dà una
  persona.
- Chi ha il permesso la imposta a mano, con un motivo obbligatorio: da quel momento il calcolo automatico non la tocca
  più, finché non si torna all'automatico. Ogni cambio manuale resta nella cronologia della commessa.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from pmo.db.base import utcnow
from pmo.db.models import PRIORITA, STATI_TERMINALI, Pratica, TipoEvento, TipoPratica, User
from pmo.services.impostazioni import get_impostazione

CHIAVE_IMPOSTAZIONI = "priorita"
DEFAULT_SOGLIE = {"giorni_media": 60, "giorni_alta": 120}


class ErrorePriorita(ValueError):
    """Livello sconosciuto o motivo mancante."""


def soglie(session: Session) -> dict[str, int]:
    cfg = {**DEFAULT_SOGLIE, **get_impostazione(session, CHIAVE_IMPOSTAZIONI)}
    media = max(1, int(cfg.get("giorni_media") or DEFAULT_SOGLIE["giorni_media"]))
    alta = max(media + 1, int(cfg.get("giorni_alta") or DEFAULT_SOGLIE["giorni_alta"]))
    return {"giorni_media": media, "giorni_alta": alta}


def priorita_automatica(
    tipo: str, data_inizio: date | None, soglie_: dict[str, int], oggi: date | None = None, *, interna: bool = False
) -> str:
    if interna or tipo == TipoPratica.MANUTENZIONE:
        return "p5"
    if data_inizio is None:
        return "p4"
    giorni = ((oggi or date.today()) - data_inizio).days
    if giorni >= soglie_["giorni_alta"]:
        return "p2"
    if giorni >= soglie_["giorni_media"]:
        return "p3"
    return "p4"


def applica_automatica(session: Session, pratica: Pratica, *, oggi: date | None = None, soglie_: dict[str, int] | None = None) -> bool:
    """Ricalcola la priorità di una commessa automatica; True se è cambiata. Le manuali non si toccano."""
    if pratica.priorita_manuale:
        return False
    nuova = priorita_automatica(pratica.tipo, pratica.data_apertura, soglie_ or soglie(session), oggi, interna=pratica.interna)
    if nuova == pratica.priorita:
        return False
    pratica.priorita = nuova
    return True


def ricalcola_tutte(session: Session, *, oggi: date | None = None) -> dict[str, int]:
    """Il giro periodico: le commesse aperte e automatiche salgono di livello man mano che invecchiano."""
    s = soglie(session)
    contatori = {"controllate": 0, "cambiate": 0}
    for pratica in session.scalars(
        select(Pratica).where(Pratica.priorita_manuale.is_(False), Pratica.stato.notin_([x.value for x in STATI_TERMINALI]))
    ).all():
        contatori["controllate"] += 1
        if applica_automatica(session, pratica, oggi=oggi, soglie_=s):
            contatori["cambiate"] += 1
    session.flush()
    return contatori


def imposta(session: Session, pratica: Pratica, livello: str, motivo: str, utente: User) -> None:
    """Priorità scelta a mano: serve il motivo; resta ferma finché non si torna all'automatico."""
    livello = (livello or "").strip().lower()
    motivo = (motivo or "").strip()
    if livello not in PRIORITA:
        raise ErrorePriorita("Livello di priorità non valido.")
    if not motivo:
        raise ErrorePriorita("Indica il motivo del cambio di priorità.")
    vecchia = pratica.priorita
    pratica.priorita = livello
    pratica.priorita_manuale = True
    pratica.priorita_motivo = motivo[:1000]
    pratica.priorita_user_id = utente.id
    pratica.priorita_at = utcnow()
    _registra(session, pratica, vecchia, livello, motivo, utente, manuale=True)


def torna_automatica(session: Session, pratica: Pratica, utente: User) -> None:
    vecchia = pratica.priorita
    pratica.priorita_manuale = False
    pratica.priorita_motivo = ""
    pratica.priorita_user_id = utente.id
    pratica.priorita_at = utcnow()
    applica_automatica(session, pratica)
    _registra(session, pratica, vecchia, pratica.priorita, "Torna al calcolo automatico.", utente, manuale=False)


def _registra(session: Session, pratica: Pratica, vecchia: str, nuova: str, motivo: str, utente: User, *, manuale: bool) -> None:
    from pmo.services.pratiche import aggiungi_evento  # import qui: pratiche importa questo modulo

    aggiungi_evento(
        session,
        pratica,
        tipo=TipoEvento.NOTA,
        titolo=f"Priorità: {vecchia.upper()} → {nuova.upper()} ({PRIORITA.get(nuova, nuova)})" if vecchia != nuova else f"Priorità confermata: {nuova.upper()}",
        descrizione=motivo,
        created_by_user_id=utente.id,
        aggiorna_stato=False,
        dati={"priorita_da": vecchia, "priorita_a": nuova, "manuale": manuale},
    )

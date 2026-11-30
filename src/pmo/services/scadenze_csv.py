"""Revisione delle commesse con la scadenza passata, con un file CSV da aprire in Excel.

Le commesse importate dal gestionale portano la loro data di scadenza: quando è passata e la commessa è ancora aperta,
o il lavoro è finito e la commessa va chiusa, o il contratto è stato rinnovato e la scadenza va spostata. Il file
elenca le commesse scadute (non interne, non chiuse) con un suggerimento; nella colonna `azione` si scrive:

- `chiudi` (la commessa passa a «chiusa»), `annulla` (passa ad «annullata»);
- `proroga` con la nuova data in `nuova_scadenza` (AAAA-MM-GG o GG/MM/AAAA);
- niente: la commessa resta com'è.

Si applica con una prova a vuoto prima; ogni cambio resta nella cronologia della commessa.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from pmo.db.models import STATI_TERMINALI, Pratica, StatoPratica, StatoVerifica, TipoEvento, TipoFonte
from pmo.services import file_csv
from pmo.services import pratiche as svc

COLONNE = [
    "commessa", "titolo", "cliente", "tipo", "applicazione", "fase", "scadenza", "giorni_scaduta", "ultimo_evento",
    "ordine_interno", "suggerimento", "azione", "nuova_scadenza", "note",
]
ALIAS = {"codice": "commessa", "codice commessa": "commessa", "nuova scadenza": "nuova_scadenza"}
AZIONI = {"chiudi": StatoPratica.CHIUSA, "annulla": StatoPratica.ANNULLATA}


@dataclass
class EsitoScadenze:
    chiuse: list[str] = field(default_factory=list)
    annullate: list[str] = field(default_factory=list)
    prorogate: list[str] = field(default_factory=list)
    invariate: int = 0
    scartate: list[tuple[int, str]] = field(default_factory=list)


def commesse_scadute(session: Session, oggi: date | None = None) -> list[Pratica]:
    oggi = oggi or date.today()
    pratiche = session.scalars(
        select(Pratica)
        .options(selectinload(Pratica.cliente), selectinload(Pratica.prodotto))
        .where(
            Pratica.data_scadenza < oggi,
            Pratica.stato.notin_([s.value for s in STATI_TERMINALI]),
            Pratica.stato_verifica != StatoVerifica.RIFIUTATO.value,
        )
        .order_by(Pratica.data_scadenza, Pratica.codice)
    ).all()
    return [p for p in pratiche if not p.interna]


def suggerimento(pratica: Pratica, oggi: date) -> str:
    giorni = (oggi - pratica.data_scadenza).days
    if pratica.tipo == "manutenzione":
        return "manutenzione scaduta: rinnovata? proroga con la nuova scadenza, altrimenti chiudi"
    if giorni > 365:
        return "fornitura scaduta da più di un anno: probabilmente da chiudere"
    return "fornitura scaduta di recente: verificare se il lavoro è finito"


def esporta(session: Session, percorso: Path, oggi: date | None = None) -> int:
    oggi = oggi or date.today()
    righe = []
    for p in commesse_scadute(session, oggi):
        righe.append({
            "commessa": p.codice, "titolo": p.titolo, "cliente": p.cliente.nome if p.cliente else "",
            "tipo": p.tipo, "applicazione": p.prodotto.nome if p.prodotto else "", "fase": p.stato,
            "scadenza": p.data_scadenza.isoformat(), "giorni_scaduta": (oggi - p.data_scadenza).days,
            "ultimo_evento": p.ultimo_evento_at.date().isoformat() if p.ultimo_evento_at else "",
            "ordine_interno": (p.riferimenti or {}).get("ordine_interno", ""), "suggerimento": suggerimento(p, oggi),
            "azione": "", "nuova_scadenza": "", "note": "",
        })
    file_csv.scrivi_tabella(percorso, COLONNE, righe)
    return len(righe)


def _data(testo: str) -> date | None:
    testo = (testo or "").strip()
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(testo, formato).date()
        except ValueError:
            continue
    return None


def applica(session: Session, percorso: Path, *, scrivi: bool, user_id: int | None = None) -> EsitoScadenze:
    esito = EsitoScadenze()
    for n, d in file_csv.leggi_tabella(percorso, ALIAS, obbligatorie=("commessa", "azione")):
        azione = (d.get("azione") or "").strip().lower()
        if not azione:
            esito.invariate += 1
            continue
        pratica = svc.trova_per_codice(session, d.get("commessa"))
        if pratica is None:
            esito.scartate.append((n, f"commessa {d.get('commessa')} inesistente"))
            continue
        nota = (d.get("note") or "").strip()
        if azione in AZIONI:
            if scrivi:
                motivo = "Revisione delle commesse scadute" + (f": {nota}" if nota else "")
                svc.cambia_stato(session, pratica, AZIONI[azione], motivo=motivo, user_id=user_id, fonte_tipo=TipoFonte.MANUALE)
            (esito.chiuse if azione == "chiudi" else esito.annullate).append(pratica.codice)
        elif azione == "proroga":
            nuova = _data(d.get("nuova_scadenza", ""))
            if nuova is None:
                esito.scartate.append((n, f"{pratica.codice}: per la proroga serve la nuova scadenza (AAAA-MM-GG)"))
                continue
            if scrivi:
                vecchia = pratica.data_scadenza
                pratica.data_scadenza = nuova
                svc.aggiungi_evento(
                    session, pratica, tipo=TipoEvento.NOTA,
                    titolo=f"Scadenza prorogata: {vecchia.strftime('%d/%m/%Y') if vecchia else '-'} → {nuova.strftime('%d/%m/%Y')}",
                    descrizione=nota, created_by_user_id=user_id, aggiorna_stato=False,
                )
            esito.prorogate.append(f"{pratica.codice} → {nuova.isoformat()}")
        else:
            esito.scartate.append((n, f"{pratica.codice}: azione «{azione}» sconosciuta (chiudi, annulla, proroga o vuoto)"))
    if scrivi:
        session.flush()
    return esito

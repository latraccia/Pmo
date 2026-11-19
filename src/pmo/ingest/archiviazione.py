"""Giro dell'archivio: i file in coda (allegati di mail, file Drive) vengono riscaricati e scritti nella cartella
della commessa sul Drive condiviso; poi, per quelli già sincronizzati da Drive per desktop, si ritrova il link web.

Lo scaricamento dipende dalla fonte, come per le letture delle righe: un dizionario fonte → funzione.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from googleapiclient.errors import HttpError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from pmo.config import Settings, get_settings
from pmo.connectors.archivio import Archivio, ArchivioNonDisponibile, crea_archivio
from pmo.connectors.drive import FOLDER_MIME
from pmo.db.base import utcnow
from pmo.db.models import Account, ArchivioFile, Documento, Messaggio, Pratica, StatoArchivio, SyncRun
from pmo.ingest.classifier import ErroreClassificazione
from pmo.ingest.scaricamento import Clienti, errore_google
from pmo.ingest.serie_errori import MOTIVO_INTERRUZIONE, SERIE_ERRORI_MAX
from pmo.services import archivio as svc

log = logging.getLogger(__name__)

MAX_TENTATIVI = 3
MAX_DA_COLLEGARE = 30


def _da_mail(voce: ArchivioFile, clienti: Clienti, settings: Settings) -> tuple[str, bytes]:
    messaggio = voce.messaggio
    if messaggio is None:
        raise ErroreClassificazione("La mail d'origine non c'è più", temporaneo=False)
    try:
        return voce.nome or "allegato", clienti.gmail.get_attachment(messaggio.gmail_message_id, voce.attachment_id)
    except HttpError as exc:
        raise errore_google(exc, f"Allegato {voce.nome}") from exc


def _da_drive(voce: ArchivioFile, clienti: Clienti, settings: Settings) -> tuple[str, bytes]:
    documento = voce.documento
    if documento is None:
        raise ErroreClassificazione("Il documento Drive d'origine non c'è più", temporaneo=False)
    google = documento.mime_type.startswith("application/vnd.google-apps.")
    try:
        dati = clienti.drive.scarica(documento.drive_file_id, documento.mime_type)
    except HttpError as exc:
        raise errore_google(exc, documento.nome) from exc
    nome = documento.nome + (".pdf" if google and not documento.nome.lower().endswith(".pdf") else "")  # Google Docs esportati in PDF
    return nome, dati


SCARICA: dict[str, Callable[[ArchivioFile, Clienti, Settings], tuple[str, bytes]]] = {"mail": _da_mail, "drive": _da_drive}


def archivia_voce(session: Session, voce: ArchivioFile, archivio: Archivio, clienti: Clienti, settings: Settings) -> None:
    if (voce.dimensione or 0) > settings.archivio_max_mb * 1024 * 1024:
        raise ErroreClassificazione(f"{voce.nome}: file oltre {settings.archivio_max_mb} MB", temporaneo=False)
    scarica = SCARICA.get(voce.fonte)
    if scarica is None:
        raise ErroreClassificazione(f"Fonte {voce.fonte}: connettore non disponibile", temporaneo=False)
    nome, dati = scarica(voce, clienti, settings)
    try:
        svc.scrivi(session, voce, archivio, nome, dati)
    except ArchivioNonDisponibile as exc:
        raise ErroreClassificazione(str(exc), temporaneo=True) from exc
    except OSError as exc:
        raise ErroreClassificazione(f"Scrittura nell'archivio non riuscita: {exc}", temporaneo=True) from exc


def collega_web(session: Session, drive, limite: int = MAX_DA_COLLEGARE) -> int:  # noqa: ANN001
    """Ritrova su Drive (in sola lettura) i file archiviati che non hanno ancora il link: si cerca la cartella della
    commessa per nome, poi il file per MD5 nella sua sottocartella. Un file non ancora sincronizzato si ritrova al
    giro dopo. Restituisce quanti link ha trovato."""
    voci = session.scalars(
        select(ArchivioFile)
        .where(ArchivioFile.stato == StatoArchivio.FATTO, ArchivioFile.web_view_link.is_(None), ArchivioFile.percorso != "")
        .order_by(ArchivioFile.id)
        .limit(limite)
    ).all()
    trovati = 0
    cartelle: dict[str, dict | None] = {}
    contenuti: dict[str, list[dict]] = {}

    def contenuto(cartella_id: str) -> list[dict]:
        if cartella_id not in contenuti:
            contenuti[cartella_id] = drive.contenuto(cartella_id)
        return contenuti[cartella_id]

    for voce in voci:
        percorso = Path(voce.percorso)
        nome_cartella, nome_sotto = percorso.parent.parent.name, percorso.parent.name
        if nome_cartella not in cartelle:
            trovate = drive.cartelle_con_nome(nome_cartella)
            cartelle[nome_cartella] = trovate[0] if trovate else None
        cartella = cartelle[nome_cartella]
        if cartella is None:
            continue
        pratica = session.get(Pratica, voce.pratica_id)
        if pratica is not None and not pratica.archivio_url and cartella.get("webViewLink"):
            pratica.archivio_url = cartella["webViewLink"]
        sotto = next((f for f in contenuto(cartella["id"]) if f.get("mimeType") == FOLDER_MIME and f.get("name") == nome_sotto), None)
        if sotto is None:
            continue
        file = next((f for f in contenuto(sotto["id"]) if f.get("md5Checksum") == voce.md5), None)
        if file is None:
            continue
        voce.drive_file_id, voce.web_view_link = file["id"], file.get("webViewLink")
        for doppione in session.scalars(select(ArchivioFile).where(ArchivioFile.pratica_id == voce.pratica_id, ArchivioFile.hash == voce.hash, ArchivioFile.stato == StatoArchivio.SALTATO)):
            doppione.drive_file_id, doppione.web_view_link = voce.drive_file_id, voce.web_view_link
        trovati += 1
    return trovati


def elabora_archiviazioni(
    session: Session,
    account: Account,
    settings: Settings | None = None,
    *,
    archivio: Archivio | None = None,
    clienti: Clienti | None = None,
    limite: int | None = None,
) -> SyncRun | None:
    """I file in coda che vengono da mail o documenti di questa casella, poi i link dei file già archiviati. Senza
    cartella d'archivio configurata non fa niente."""
    settings = settings or get_settings()
    archivio = archivio or crea_archivio(settings)
    if archivio is None:
        return None
    in_attesa = session.scalars(
        select(ArchivioFile)
        .outerjoin(Messaggio, ArchivioFile.messaggio_id == Messaggio.id)
        .outerjoin(Documento, ArchivioFile.documento_id == Documento.id)
        .where(ArchivioFile.stato == StatoArchivio.IN_ATTESA, or_(Messaggio.account_id == account.id, Documento.account_id == account.id))
        .order_by(ArchivioFile.id)
        .limit(limite or settings.archivio_per_giro)
    ).all()
    da_collegare = session.scalar(select(ArchivioFile.id).where(ArchivioFile.stato == StatoArchivio.FATTO, ArchivioFile.web_view_link.is_(None)).limit(1))
    if not in_attesa and da_collegare is None:
        return None
    clienti = clienti or Clienti(account, settings)
    run = SyncRun(account_id=account.id, tipo="archivio")
    session.add(run)
    session.commit()
    contatori = {"file": 0, "archiviati": 0, "doppioni": 0, "errori": 0, "collegati": 0}
    serie: list[ArchivioFile] = []
    for voce in in_attesa:
        contatori["file"] += 1
        try:
            archivia_voce(session, voce, archivio, clienti, settings)
        except Exception as exc:  # noqa: BLE001 - un file che non si archivia non ferma gli altri
            if not isinstance(exc, ErroreClassificazione):
                log.exception("Archiviazione %s non riuscita", voce.id)
                exc = ErroreClassificazione(f"Errore inatteso: {exc}", temporaneo=False)
            session.rollback()
            voce = session.get(ArchivioFile, voce.id)
            run = session.get(SyncRun, run.id)
            contatori["errori"] += 1
            run.errori = [*run.errori, str(exc)]
            voce.tentativi += 1
            voce.errore = str(exc)[:1000]
            if not exc.temporaneo or voce.tentativi >= MAX_TENTATIVI:
                voce.stato = StatoArchivio.ERRORE
            serie = [*serie, voce] if exc.temporaneo else []
            session.commit()
            if len(serie) >= SERIE_ERRORI_MAX:
                for v in serie:  # non era colpa dei file (archivio o Google non raggiungibili): il tentativo non conta
                    v.tentativi = max(0, v.tentativi - 1)
                    v.stato = StatoArchivio.IN_ATTESA
                run.errori = [*run.errori, MOTIVO_INTERRUZIONE]
                session.commit()
                break
            continue
        serie = []
        contatori["archiviati" if voce.stato == StatoArchivio.FATTO else "doppioni"] += 1
        session.commit()
    try:
        contatori["collegati"] = collega_web(session, clienti.drive)
        session.commit()
    except Exception as exc:  # noqa: BLE001 - il link è una comodità: si riprova al giro dopo
        session.rollback()
        log.warning("Link dei file d'archivio non ritrovati: %s", exc)
    run = session.get(SyncRun, run.id)
    run.contatori = contatori
    run.stato = "ok" if contatori["errori"] == 0 else "errore"
    run.finished_at = utcnow()
    session.commit()
    return run

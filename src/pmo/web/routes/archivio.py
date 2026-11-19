"""Archivio della commessa: caricare un file, archiviare una mail o un documento, creare la cartella, riprovare.

I file stanno nella cartella della commessa sul Drive condiviso (vedi pmo.services.archivio). Archiviare richiede
di poter modificare la commessa; vedere l'archivio, solo di vedere la commessa.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from pmo.config import get_settings
from pmo.connectors.archivio import ArchivioNonDisponibile, crea_archivio
from pmo.db.models import ArchivioFile, Documento, Messaggio, User
from pmo.permessi import Azione, carica_pratica_visibile, elemento_visibile, pratica_visibile
from pmo.services import archivio as svc
from pmo.web.deps import flash, get_db, redirect, richiede, verifica_csrf

router = APIRouter()
Db = Annotated[Session, Depends(get_db, scope="function")]
modifica = richiede(Azione.MODIFICARE_PRATICA)


def _archivio_o_avviso(request: Request):  # noqa: ANN202
    archivio = crea_archivio(get_settings())
    if archivio is None:
        flash(request, "L'archivio non è configurato: manca la cartella (PMO_ARCHIVIO_CARTELLA).", "errore")
    return archivio


def _documenti(pratica_id: int):  # noqa: ANN202
    return redirect(f"/pratiche/{pratica_id}#documenti")


@router.post("/pratiche/{pratica_id}/archivio/carica", dependencies=[Depends(verifica_csrf)])
async def carica(
    request: Request,
    pratica_id: int,
    session: Db,
    file: UploadFile = File(...),
    categoria: str = Form("altro"),
    provenienza: str = Form("nostro"),
    utente: User = Depends(modifica),
):
    pratica = carica_pratica_visibile(session, pratica_id, utente)
    archivio = _archivio_o_avviso(request)
    if archivio is None:
        return _documenti(pratica.id)
    settings = get_settings()
    dati = await file.read(settings.archivio_max_mb * 1024 * 1024 + 1)
    if not file.filename or not dati:
        flash(request, "Scegli il file da caricare.", "errore")
        return _documenti(pratica.id)
    if len(dati) > settings.archivio_max_mb * 1024 * 1024:
        flash(request, f"Il file supera {settings.archivio_max_mb} MB.", "errore")
        return _documenti(pratica.id)
    try:
        voce = svc.carica(
            session, pratica, archivio, nome=file.filename, mime=file.content_type or "", dati=dati, categoria=categoria, provenienza=provenienza, user_id=utente.id
        )
    except (ArchivioNonDisponibile, OSError) as exc:
        session.rollback()
        flash(request, f"File non archiviato: {exc}", "errore")
        return _documenti(pratica.id)
    if voce.stato == "saltato":
        flash(request, voce.errore, "avviso")
    else:
        flash(request, f"«{voce.nome}» archiviato in {voce.categoria.capitalize()}: il link a Drive arriva dopo la sincronizzazione.")
    return _documenti(pratica.id)


@router.post("/pratiche/{pratica_id}/archivio/cartella", dependencies=[Depends(verifica_csrf)])
def crea_cartella(request: Request, pratica_id: int, session: Db, utente: User = Depends(modifica)):
    pratica = carica_pratica_visibile(session, pratica_id, utente)
    archivio = _archivio_o_avviso(request)
    if archivio is not None:
        try:
            cartella = archivio.cartella_commessa(pratica)
            flash(request, f"Cartella d'archivio pronta: {cartella.name}.")
        except (ArchivioNonDisponibile, OSError) as exc:
            flash(request, str(exc), "errore")
    return _documenti(pratica.id)


@router.post("/messaggi/{messaggio_id}/archivia", dependencies=[Depends(verifica_csrf)])
def archivia_messaggio(request: Request, messaggio_id: int, session: Db, categoria: str = Form("altro"), utente: User = Depends(modifica)):
    messaggio = session.get(Messaggio, messaggio_id)
    if messaggio is None or messaggio.pratica is None or not elemento_visibile(session, messaggio, utente):
        raise HTTPException(status_code=404, detail="Mail non trovata")
    if _archivio_o_avviso(request) is not None:
        voci = svc.accoda_messaggio(session, messaggio.pratica, messaggio, categoria=categoria, user_id=utente.id)
        if voci:
            flash(request, f"{len(voci)} allegati in coda per l'archivio: li copia il prossimo giro di sincronizzazione.")
        else:
            flash(request, "La mail non ha allegati da archiviare.", "avviso")
    return redirect(f"/pratiche/{messaggio.pratica_id}#messaggi")


@router.post("/documenti/{documento_id}/archivia", dependencies=[Depends(verifica_csrf)])
def archivia_documento(request: Request, documento_id: int, session: Db, categoria: str = Form("altro"), utente: User = Depends(modifica)):
    documento = session.get(Documento, documento_id)
    if documento is None or documento.pratica is None or not elemento_visibile(session, documento, utente):
        raise HTTPException(status_code=404, detail="Documento non trovato")
    if _archivio_o_avviso(request) is not None:
        svc.accoda(session, documento.pratica, categoria=categoria, provenienza="nostro", documento=documento, user_id=utente.id)
        flash(request, "Documento in coda per l'archivio: lo copia il prossimo giro di sincronizzazione.")
    return _documenti(documento.pratica_id)


@router.post("/archivio/{voce_id}/riprova", dependencies=[Depends(verifica_csrf)])
def riprova(request: Request, voce_id: int, session: Db, utente: User = Depends(modifica)):
    voce = session.get(ArchivioFile, voce_id)
    if voce is None or not pratica_visibile(session, voce.pratica, utente):
        raise HTTPException(status_code=404, detail="File non trovato")
    svc.riprova(voce)
    flash(request, "Il file sarà archiviato al prossimo giro di sincronizzazione.")
    return _documenti(voce.pratica_id)

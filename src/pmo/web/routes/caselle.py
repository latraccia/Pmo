"""Caselle collegate: collegamento OAuth, cartelle Drive monitorate, sincronizzazione manuale."""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from pmo.config import get_settings
from pmo.connectors.drive import FOLDER_MIME, DriveClient, PercorsoNonTrovato, estrai_folder_id
from pmo.connectors.gmail import GmailClient
from pmo.connectors.google_oauth import (
    GoogleNonConfigurato,
    completa_collegamento,
    credentials_per_account,
    salva_token,
    url_collega_casella,
)
from pmo.db.models import Account, SyncRun, Team, User, WatchedFolder
from pmo.permessi import Azione, casella_visibile, filtra_caselle, puo
from pmo.services.sync import account_in_sincronizzazione, esegui_regole_tutto, sincronizza_account
from pmo.web.deps import (
    flash,
    get_db,
    pagina_per,
    redirect,
    render,
    richiede,
    utente_corrente,
    verifica_csrf,
)

log = logging.getLogger(__name__)
router = APIRouter()


def _carica(session: Session, account_id: int, utente: User, *, modifica: bool = False) -> Account:
    """La casella, se l'utente la vede (propria o del suo team). Per modificarla bisogna esserne il proprietario
    oppure poter gestire tutte le caselle."""
    account = session.get(Account, account_id)
    if account is None or not casella_visibile(account, utente):
        raise HTTPException(status_code=404, detail="Casella non trovata")
    if modifica and account.owner_user_id != utente.id and not puo(utente, Azione.GESTIRE_CASELLE):
        raise HTTPException(status_code=403, detail="Solo il proprietario o un amministratore può modificare la casella")
    return account


@router.get("/caselle")
def elenco(request: Request, session: Session = Depends(get_db, scope="function"), utente: User = Depends(utente_corrente)):
    settings = get_settings()
    accounts = session.scalars(
        filtra_caselle(select(Account), utente)
        .options(selectinload(Account.watched_folders), selectinload(Account.owner), selectinload(Account.team))
        .order_by(Account.email)
    ).all()
    run_per_account: dict[int, list[SyncRun]] = {}
    for run in session.scalars(select(SyncRun).where(SyncRun.account_id.isnot(None)).order_by(SyncRun.started_at.desc()).limit(60)).all():
        lista = run_per_account.setdefault(run.account_id, [])
        if len(lista) < 4:
            lista.append(run)
    return render(
        request,
        "caselle/elenco.html",
        utente,
        accounts=accounts,
        run_per_account=run_per_account,
        google=settings.google_configured,
        in_sync={a.id: account_in_sincronizzazione(a.id) for a in accounts},
        teams=session.scalars(select(Team).where(Team.attivo.is_(True)).order_by(Team.nome)).all() if puo(utente, Azione.GESTIRE_CASELLE) else [],
        modificabili={a.id for a in accounts if a.owner_user_id == utente.id or puo(utente, Azione.GESTIRE_CASELLE)},
    )


@router.post("/caselle/collega", dependencies=[Depends(verifica_csrf)])
def collega(request: Request, login_hint: str = Form(""), utente: User = Depends(utente_corrente)):
    try:
        url, state = url_collega_casella(login_hint=login_hint or utente.email)
    except GoogleNonConfigurato as exc:
        flash(request, str(exc), "errore")
        return redirect("/caselle")
    request.session["oauth_state_account"] = state
    return redirect(url)


@router.get("/caselle/callback")
def callback(request: Request, session: Session = Depends(get_db, scope="function"), utente: User = Depends(utente_corrente)):
    state = request.session.pop("oauth_state_account", None)
    if not state or request.query_params.get("state") != state:
        flash(request, "Sessione OAuth non valida: riprovare.", "errore")
        return redirect("/caselle")
    try:
        claims, token = completa_collegamento(str(request.url), state)
    except Exception as exc:  # noqa: BLE001
        log.exception("Collegamento casella fallito")
        flash(request, f"Collegamento fallito: {exc}", "errore")
        return redirect("/caselle")
    email = claims["email"]
    account = session.scalar(select(Account).where(Account.email == email))
    if account is None:
        account = Account(email=email, display_name=claims.get("nome") or email, owner_user_id=utente.id)
        session.add(account)
    elif account.owner_user_id is None:
        account.owner_user_id = utente.id
    salva_token(account, token)
    account.attivo = True
    account.last_error = None
    try:
        profilo = GmailClient(credentials_per_account(account)).profile()
        if not account.gmail_history_id:
            account.gmail_history_id = None  # la prima sincronizzazione usa la finestra temporale
        account.display_name = account.display_name or profilo.get("emailAddress", email)
    except Exception as exc:  # noqa: BLE001
        log.warning("Profilo Gmail non leggibile per %s: %s", email, exc)
    session.flush()
    flash(request, f"Casella {email} collegata. Aggiungi le cartelle Drive da monitorare e avvia la prima sincronizzazione.")
    return redirect("/caselle")


@router.post("/caselle/{account_id}/modifica", dependencies=[Depends(verifica_csrf)])
def modifica(
    request: Request,
    account_id: int,
    query_filter: str = Form(""),
    sync_gmail: str = Form(""),
    sync_drive: str = Form(""),
    attivo: str = Form(""),
    team_id: str | None = Form(None),
    session: Session = Depends(get_db, scope="function"),
    utente: User = Depends(utente_corrente),
):
    account = _carica(session, account_id, utente, modifica=True)
    account.query_filter = query_filter.strip()[:500]
    account.sync_gmail = bool(sync_gmail)
    account.sync_drive = bool(sync_drive)
    account.attivo = bool(attivo)
    # Solo chi gestisce tutte le caselle le assegna a un team (il campo, per gli altri, non è nel modulo).
    if team_id is not None and puo(utente, Azione.GESTIRE_CASELLE):
        team = session.get(Team, int(team_id)) if team_id.strip().isdigit() else None
        account.team_id = team.id if team is not None else None
    flash(request, "Impostazioni della casella aggiornate.")
    return redirect("/caselle")


@router.post("/caselle/{account_id}/cartelle", dependencies=[Depends(verifica_csrf)])
def aggiungi_cartella(request: Request, account_id: int, cartella: str = Form(...), ricorsivo: str = Form("1"), session: Session = Depends(get_db, scope="function"), utente: User = Depends(utente_corrente)):
    account = _carica(session, account_id, utente, modifica=True)
    if not cartella.strip():
        flash(request, "Indica il link, l'ID o il percorso su G: della cartella.", "errore")
        return redirect("/caselle")
    try:
        drive = DriveClient(credentials_per_account(account))
        folder_id = drive.cartella_da_percorso(cartella) or estrai_folder_id(cartella)
        meta = drive.get_file(folder_id)
    except PercorsoNonTrovato as exc:
        flash(request, f"Cartella non trovata su Drive: {exc}", "errore")
        return redirect("/caselle")
    except Exception as exc:  # noqa: BLE001
        log.warning("Cartella %r non accessibile: %s", cartella, exc)
        flash(request, "Cartella non accessibile: controlla il link e che la casella possa aprirla su Drive.", "errore")
        return redirect("/caselle")
    if meta.get("mimeType") != FOLDER_MIME:
        flash(request, f"«{meta.get('name')}» è un file, non una cartella.", "errore")
        return redirect("/caselle")
    esistente = session.scalar(select(WatchedFolder).where(WatchedFolder.account_id == account.id, WatchedFolder.drive_folder_id == folder_id))
    if esistente is not None:
        esistente.attivo = True
        esistente.nome = meta.get("name", esistente.nome)
    else:
        session.add(WatchedFolder(account_id=account.id, drive_folder_id=folder_id, nome=meta.get("name", ""), ricorsivo=bool(ricorsivo)))
    flash(request, f"Cartella '{meta.get('name')}' monitorata.")
    return redirect("/caselle")


@router.post("/caselle/{account_id}/cartelle/{folder_id}/elimina", dependencies=[Depends(verifica_csrf)])
def elimina_cartella(request: Request, account_id: int, folder_id: int, session: Session = Depends(get_db, scope="function"), utente: User = Depends(utente_corrente)):
    account = _carica(session, account_id, utente, modifica=True)
    folder = session.get(WatchedFolder, folder_id)
    if folder is None or folder.account_id != account.id:
        raise HTTPException(status_code=404)
    session.delete(folder)
    flash(request, "Cartella rimossa dal monitoraggio (i documenti già importati restano).")
    return redirect("/caselle")


def _sync_in_background(account_id: int, completa: bool, giorni: int | None) -> None:
    try:
        esito = sincronizza_account(account_id, completa=completa, giorni=giorni)
        esegui_regole_tutto()
        log.info("Sincronizzazione manuale account %s: %s", account_id, esito)
    except Exception:  # noqa: BLE001
        log.exception("Sincronizzazione manuale fallita per account %s", account_id)


@router.post("/caselle/{account_id}/sync", dependencies=[Depends(verifica_csrf)])
def sync(
    request: Request,
    account_id: int,
    background: BackgroundTasks,
    completa: str = Form(""),
    giorni: str = Form(""),
    session: Session = Depends(get_db, scope="function"),
    utente: User = Depends(utente_corrente),
):
    account = _carica(session, account_id, utente)
    if not account.collegato:
        flash(request, "La casella non è collegata.", "errore")
        return redirect("/caselle")
    if account_in_sincronizzazione(account.id):
        flash(request, "Sincronizzazione già in corso.", "avviso")
        return redirect("/caselle")
    background.add_task(_sync_in_background, account.id, bool(completa), int(giorni) if giorni.strip().isdigit() else None)
    flash(request, f"Sincronizzazione di {account.email} avviata in background: ricarica la pagina tra qualche minuto.")
    return redirect("/caselle")


@router.post("/caselle/{account_id}/scollega", dependencies=[Depends(verifica_csrf)])
def scollega(request: Request, account_id: int, session: Session = Depends(get_db, scope="function"), utente: User = Depends(utente_corrente)):
    account = _carica(session, account_id, utente, modifica=True)
    account.token_cifrato = None
    account.scopes = []
    account.attivo = False
    flash(request, f"Casella {account.email} scollegata: i token sono stati eliminati.")
    return redirect("/caselle")


@router.get("/caselle/{account_id}/esecuzioni")
def esecuzioni(request: Request, account_id: int, session: Session = Depends(get_db, scope="function"), utente: User = Depends(utente_corrente)):
    account = _carica(session, account_id, utente)
    filtro = SyncRun.account_id == account.id
    conteggi = {
        "totale": session.scalar(select(func.count(SyncRun.id)).where(filtro)) or 0,
        "ok": session.scalar(select(func.count(SyncRun.id)).where(filtro, SyncRun.stato == "ok")) or 0,
        "errore": session.scalar(select(func.count(SyncRun.id)).where(filtro, SyncRun.stato == "errore")) or 0,
    }
    pagina = pagina_per(request, conteggi["totale"], 30)
    runs = session.scalars(select(SyncRun).where(filtro).order_by(SyncRun.started_at.desc()).offset(pagina.offset).limit(pagina.per_pagina)).all()
    return render(request, "caselle/esecuzioni.html", utente, account=account, runs=runs, pagina=pagina, conteggi=conteggi)


@router.post("/caselle/{account_id}/elimina", dependencies=[Depends(verifica_csrf)])
def elimina(request: Request, account_id: int, session: Session = Depends(get_db, scope="function"), utente: User = Depends(richiede(Azione.GESTIRE_CASELLE))):
    account = session.get(Account, account_id)
    if account is None:
        raise HTTPException(status_code=404)
    session.delete(account)
    flash(request, f"Casella {account.email} eliminata con i suoi messaggi e documenti importati.")
    return redirect("/caselle")

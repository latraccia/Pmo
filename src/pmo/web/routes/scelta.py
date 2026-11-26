"""Elenco delle commesse per la finestra «Scegli la commessa» (pmo.js): un frammento HTML caricato mentre si scrive.

Restituisce solo righe da scegliere: l'azione (unire, collegare, spostare) la fa poi il modulo con la sua rotta, che
ricontrolla codice e visibilità.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from pmo.db.models import User
from pmo.services import scelta_commessa as svc
from pmo.web.deps import get_db, templates, utente_corrente

router = APIRouter()


@router.get("/commesse/scelta")
def scelta(
    request: Request,
    per: str = "",
    id: int | None = None,  # noqa: A002 - nome del parametro nell'URL
    q: str = "",
    proposte: str = "1",
    chiuse: str = "0",
    session: Session = Depends(get_db, scope="function"),
    utente: User = Depends(utente_corrente),
):
    contesto = svc.contesto_per(session, utente, per, id) if per in svc.PER else svc.Contesto()
    suggerite, altre = svc.cerca(session, utente, contesto, q=q[:120], proposte=proposte == "1", chiuse=chiuse == "1")
    return templates.TemplateResponse(
        request,
        "_scelta_risultati.html",
        {"suggerite": suggerite, "altre": altre, "q": q, "cliente_noto": contesto.cliente_id is not None},
        headers={"Cache-Control": "no-store"},
    )

"""I client Google di una casella e gli errori di Google, comuni ai giri che riscaricano file: le letture delle righe
(pmo.ingest.estrazione_righe) e l'archivio della commessa (pmo.ingest.archiviazione)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from googleapiclient.errors import HttpError

from pmo.config import Settings
from pmo.db.models import Account
from pmo.ingest.classifier import ErroreClassificazione


class Clienti:
    """I client Google dell'account, creati solo se servono (e una volta sola per giro)."""

    def __init__(self, account: Account, settings: Settings, *, gmail: Callable | None = None, drive: Callable | None = None):
        self.account, self.settings = account, settings
        self._fabbriche = {"gmail": gmail, "drive": drive}
        self._creati: dict[str, Any] = {}

    def _crea(self, tipo: str) -> Any:
        if tipo not in self._creati:
            fabbrica = self._fabbriche[tipo]
            if fabbrica is None:
                from pmo.connectors.google_oauth import credentials_per_account

                creds = credentials_per_account(self.account, self.settings)
                if tipo == "gmail":
                    from pmo.connectors.gmail import GmailClient

                    self._creati[tipo] = GmailClient(creds)
                else:
                    from pmo.connectors.drive import DriveClient

                    self._creati[tipo] = DriveClient(creds)
            else:
                self._creati[tipo] = fabbrica(self.account)
        return self._creati[tipo]

    @property
    def gmail(self) -> Any:
        return self._crea("gmail")

    @property
    def drive(self) -> Any:
        return self._crea("drive")


def errore_google(exc: HttpError, cosa: str) -> ErroreClassificazione:
    stato = getattr(getattr(exc, "resp", None), "status", 0) or 0
    return ErroreClassificazione(f"{cosa}: errore Google {stato}", temporaneo=stato == 429 or stato >= 500)

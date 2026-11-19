"""L'archivio delle commesse come cartella sul disco: di norma un Drive condiviso mappato da Google Drive per desktop
(G:\\Drive condivisi\\Sanita\\Archivio commesse). Il programma scrive file normali, Drive per desktop li sincronizza:
nessuna API in scrittura, nessun costo, nessun permesso Google in più.

Struttura: <radice>\\<codice> – <titolo>\\Specifiche|Verbali|Altro. La cartella si ritrova dal codice, così una
commessa rinominata non ne crea un'altra.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from pmo.db.models import ETICHETTE_CATEGORIA_ARCHIVIO, Pratica

VIETATI = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NOME_CARTELLA = 80
MAX_NOME_FILE = 150


class ArchivioNonDisponibile(Exception):
    """La cartella radice non c'è: Drive per desktop chiuso, disco non mappato, percorso sbagliato."""


@dataclass
class FileSalvato:
    percorso: Path
    dimensione: int
    sha256: str
    md5: str


def pulisci(nome: str, massimo: int) -> str:
    """Un nome valido per Windows (e per Drive): niente caratteri vietati, niente punti o spazi in coda."""
    nome = VIETATI.sub("_", nome or "").strip()
    nome = re.sub(r"\s+", " ", nome)
    if len(nome) > massimo:
        radice, est = os.path.splitext(nome)
        nome = radice[: massimo - len(est)].rstrip() + est if len(est) < 12 else nome[:massimo]
    return nome.rstrip(". ") or "senza nome"


def impronte(dati: bytes) -> tuple[str, str]:
    return hashlib.sha256(dati).hexdigest(), hashlib.md5(dati, usedforsecurity=False).hexdigest()


class Archivio:
    def __init__(self, radice: str | Path):
        self.radice = Path(radice)

    def disponibile(self) -> bool:
        return self.radice.is_dir()

    def _controlla(self) -> None:
        if not self.disponibile():
            raise ArchivioNonDisponibile(f"Cartella d'archivio non raggiungibile: {self.radice} (Drive per desktop è attivo?)")

    def nome_cartella(self, pratica: Pratica) -> str:
        return pulisci(f"{pratica.codice} – {pratica.titolo}", MAX_NOME_CARTELLA)

    def cartella_commessa(self, pratica: Pratica, *, crea: bool = True) -> Path | None:
        """La cartella della commessa, ritrovata dal codice (anche se il titolo è cambiato) o creata con le
        sottocartelle."""
        self._controlla()
        esistente = next((p for p in self.radice.iterdir() if p.is_dir() and (p.name == pratica.codice or p.name.startswith(pratica.codice + " "))), None)
        if esistente is None and not crea:
            return None
        cartella = esistente or self.radice / self.nome_cartella(pratica)
        for etichetta in ETICHETTE_CATEGORIA_ARCHIVIO.values():
            (cartella / etichetta).mkdir(parents=True, exist_ok=True)
        return cartella

    def salva(self, pratica: Pratica, categoria: str, nome: str, dati: bytes) -> FileSalvato:
        """Scrive il file nella sottocartella. Prima in un file temporaneo nascosto, poi lo rinomina: Drive non
        sincronizza mai un file a metà. Lo stesso file già presente con lo stesso nome non viene duplicato; un
        nome già usato da un file diverso diventa «nome (2).pdf»."""
        cartella = self.cartella_commessa(pratica) / ETICHETTE_CATEGORIA_ARCHIVIO.get(categoria, "Altro")
        sha, md5 = impronte(dati)
        nome = pulisci(nome, MAX_NOME_FILE)
        radice, est = os.path.splitext(nome)
        destinazione, n = cartella / nome, 1
        while destinazione.exists():
            if impronte(destinazione.read_bytes())[0] == sha:
                return FileSalvato(destinazione, len(dati), sha, md5)
            n += 1
            destinazione = cartella / f"{radice} ({n}){est}"
        temporaneo = cartella / f".~pmo-{sha[:12]}.tmp"
        temporaneo.write_bytes(dati)
        os.replace(temporaneo, destinazione)
        return FileSalvato(destinazione, len(dati), sha, md5)


def crea_archivio(settings) -> Archivio | None:  # noqa: ANN001
    cartella = (getattr(settings, "archivio_cartella", "") or "").strip()
    return Archivio(cartella) if cartella else None

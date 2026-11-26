"""Lettura e scrittura dei file CSV delle anagrafiche (utenti, prodotti, listino, abbinamenti).

I file si aprono e si salvano con Excel: si accettano «CSV UTF-8» e «CSV delimitato dal separatore di elenco»
(cp1252), con punto e virgola, virgola o tabulazione. Si scrivono in UTF-8 con BOM e punto e virgola, così Excel
li apre con le lettere accentate giuste.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation
from pathlib import Path


class ErroreFile(ValueError):
    pass


def testo_file(percorso: Path) -> str:
    dati = percorso.read_bytes()
    for codifica in ("utf-8-sig", "cp1252"):
        try:
            return dati.decode(codifica)
        except UnicodeDecodeError:
            continue
    raise ErroreFile(f"{percorso.name}: codifica del file non riconosciuta")


def leggi_tabella(percorso: Path, alias: dict[str, str], obbligatorie: tuple[str, ...] = ()) -> list[tuple[int, dict[str, str]]]:
    """Le righe non vuote del file come (numero di riga, {colonna: valore}); le intestazioni passano per `alias`
    (minuscole, senza spazi ai lati), le colonne sconosciute restano col loro nome."""
    testo = testo_file(percorso)
    try:
        dialetto = csv.Sniffer().sniff(testo[:4096], delimiters=";,\t")
    except csv.Error:
        dialetto = csv.excel
        dialetto.delimiter = ";"
    righe = list(csv.reader(io.StringIO(testo), dialetto))
    if not righe:
        raise ErroreFile(f"{percorso.name}: file vuoto")
    intestazione = [alias.get(c.strip().lower(), c.strip().lower()) for c in righe[0]]
    mancanti = [c for c in obbligatorie if c not in intestazione]
    if mancanti:
        raise ErroreFile(f"{percorso.name}: manca la colonna {', '.join(mancanti)}")
    uscita = []
    for n, r in enumerate(righe[1:], start=2):
        d = {k: (v or "").strip() for k, v in zip(intestazione, r, strict=False)}
        if any(d.values()):
            uscita.append((n, d))
    return uscita


def scrivi_tabella(percorso: Path, colonne: list[str], righe: list[dict[str, object]]) -> None:
    percorso.parent.mkdir(parents=True, exist_ok=True)
    with percorso.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=colonne, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for r in righe:
            w.writerow({k: "" if v is None else v for k, v in r.items()})


def elenco(valore: str) -> list[str]:
    """«a, b | c» → ["a", "b", "c"]."""
    return [v.strip() for v in (valore or "").replace("|", ",").split(",") if v.strip()]


def decimale(valore: str) -> Decimal | None:
    """Numero scritto all'italiana o all'inglese: «1.200,50», «1200,5», «1200.50 €». Vuoto → None."""
    pulito = (valore or "").strip().replace("€", "").replace("%", "").replace(" ", "")
    if not pulito:
        return None
    if "," in pulito and "." in pulito:
        pulito = pulito.replace(".", "").replace(",", ".")
    elif "," in pulito:
        pulito = pulito.replace(",", ".")
    try:
        return Decimal(pulito)
    except InvalidOperation as exc:
        raise ErroreFile(f"numero non valido «{valore}»") from exc


def numero_testo(valore: Decimal | None) -> str:
    """Il contrario di `decimale`, per i file da riaprire con Excel: virgola decimale, niente migliaia."""
    if valore is None:
        return ""
    testo = f"{valore:f}"
    if "." in testo:
        testo = testo.rstrip("0").rstrip(".")
    return testo.replace(".", ",")


SI = {"si", "sì", "s", "yes", "y", "x", "1", "true", "vero", "ok"}
NO = {"no", "n", "0", "false", "falso"}


def sino(valore: str, predefinito: bool | None = True) -> bool | None:
    """«si»/«no» (e simili); vuoto → `predefinito`; altro → None (da segnalare)."""
    testo = (valore or "").strip().lower()
    if not testo:
        return predefinito
    if testo in SI:
        return True
    if testo in NO:
        return False
    return None

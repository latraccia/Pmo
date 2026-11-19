"""Archivio della commessa: cosa si archivia, la coda dei file da copiare e i caricamenti fatti a mano.

Si archiviano i documenti di lavoro: **specifiche** (del cliente o nostre) e **verbali** (riunioni, collaudi, SAL,
consegne), più quello che qualcuno archivia a mano in **Altro**. Offerte e ordini no: di loro restano il riferimento
alla fonte e le righe (fase 2b).

Il percorso di un file:

1. un evento confermato di una categoria da archiviare mette in coda gli allegati della sua mail, o il suo file
   Drive (`accoda_da_evento`); dalla commessa si può archiviare a mano una mail o un documento (`accoda`) oppure
   caricare un file dal PC, che viene scritto subito (`carica`);
2. il giro di sincronizzazione scarica i file in coda e li scrive nella cartella della commessa sul Drive condiviso
   (pmo.ingest.archiviazione), poi ne ritrova il link web quando Drive per desktop li ha sincronizzati;
3. lo stesso file (stesso contenuto) nella stessa commessa si archivia una volta sola.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from pmo.config import Settings, get_settings
from pmo.connectors.archivio import Archivio, crea_archivio, impronte
from pmo.db.base import utcnow
from pmo.db.models import (
    ETICHETTE_CATEGORIA_ARCHIVIO,
    ArchivioFile,
    CategoriaArchivio,
    Documento,
    Evento,
    Messaggio,
    Pratica,
    StatoArchivio,
    TipoEvento,
)

CATEGORIA_PER_EVENTO: dict[str, str] = {
    TipoEvento.SPECIFICHE_RICEVUTE: CategoriaArchivio.SPECIFICHE,
    TipoEvento.SPECIFICHE_INVIATE: CategoriaArchivio.SPECIFICHE,
    TipoEvento.RIUNIONE: CategoriaArchivio.VERBALI,
    TipoEvento.SAL: CategoriaArchivio.VERBALI,
    TipoEvento.COLLAUDO: CategoriaArchivio.VERBALI,
    TipoEvento.SAL_FIRMATO: CategoriaArchivio.VERBALI,
    TipoEvento.CONSEGNA_EFFETTUATA: CategoriaArchivio.VERBALI,
}
PROVENIENZA_PER_EVENTO = {TipoEvento.SPECIFICHE_RICEVUTE: "cliente", TipoEvento.SPECIFICHE_INVIATE: "nostro"}
IMMAGINE_PICCOLA = 100 * 1024  # loghi e immagini delle firme: non sono documenti
PROVENIENZE = ("cliente", "nostro")


def attivo(settings: Settings | None = None) -> bool:
    return crea_archivio(settings or get_settings()) is not None


def categoria_valida(categoria: str) -> str:
    return categoria if categoria in ETICHETTE_CATEGORIA_ARCHIVIO else CategoriaArchivio.ALTRO


def allegati_da_archiviare(messaggio: Messaggio) -> list[dict]:
    """Gli allegati veri della mail, riscaricabili da Gmail: si scartano le immagini piccole (loghi, firme)."""
    return [
        a
        for a in messaggio.attachments or []
        if a.get("attachment_id") and not ((a.get("mime_type") or "").startswith("image/") and (a.get("size") or 0) < IMMAGINE_PICCOLA)
    ]


def provenienza_mail(messaggio: Messaggio | None, settings: Settings | None = None) -> str:
    """Una mail scritta da noi porta documenti nostri; il resto viene dal cliente."""
    if messaggio is None or not messaggio.from_email:
        return "cliente"
    domini = {d.lower() for d in (settings or get_settings()).internal_domains}
    return "nostro" if messaggio.from_email.rsplit("@", 1)[-1].lower() in domini else "cliente"


# --- coda ------------------------------------------------------------------------------------------------------


def accoda(
    session: Session,
    pratica: Pratica,
    *,
    categoria: str,
    provenienza: str,
    messaggio: Messaggio | None = None,
    allegato: dict | None = None,
    documento: Documento | None = None,
    evento_id: int | None = None,
    user_id: int | None = None,
) -> ArchivioFile:
    """Mette in coda un allegato di una mail o un file Drive. La stessa origine nella stessa commessa non si accoda
    due volte: si restituisce quella già presente."""
    if (messaggio is None) == (documento is None):
        raise ValueError("Serve una mail con il suo allegato oppure un documento Drive.")
    attachment_id = (allegato or {}).get("attachment_id", "") if messaggio is not None else ""
    query = select(ArchivioFile).where(ArchivioFile.pratica_id == pratica.id)
    if messaggio is not None:
        query = query.where(ArchivioFile.messaggio_id == messaggio.id, ArchivioFile.attachment_id == attachment_id)
    else:
        query = query.where(ArchivioFile.documento_id == documento.id)
    esistente = session.scalars(query).first()
    if esistente is not None:
        return esistente
    voce = ArchivioFile(
        pratica_id=pratica.id,
        categoria=categoria_valida(categoria),
        provenienza=provenienza if provenienza in PROVENIENZE else "cliente",
        fonte="mail" if messaggio is not None else "drive",
        messaggio_id=messaggio.id if messaggio is not None else None,
        attachment_id=attachment_id,
        documento_id=documento.id if documento is not None else None,
        evento_id=evento_id,
        nome=(allegato or {}).get("filename", "") if messaggio is not None else documento.nome,
        mime=(allegato or {}).get("mime_type", "") if messaggio is not None else documento.mime_type,
        dimensione=(allegato or {}).get("size") if messaggio is not None else documento.dimensione,
        created_by_user_id=user_id,
    )
    session.add(voce)
    session.flush()
    return voce


def accoda_messaggio(session: Session, pratica: Pratica, messaggio: Messaggio, *, categoria: str, provenienza: str | None = None, evento_id: int | None = None, user_id: int | None = None) -> list[ArchivioFile]:
    provenienza = provenienza or provenienza_mail(messaggio)
    return [
        accoda(session, pratica, categoria=categoria, provenienza=provenienza, messaggio=messaggio, allegato=a, evento_id=evento_id, user_id=user_id)
        for a in allegati_da_archiviare(messaggio)
    ]


def accoda_da_evento(session: Session, evento: Evento, settings: Settings | None = None) -> list[ArchivioFile]:
    """Un evento confermato di specifiche o di verbale: i suoi file vanno nell'archivio della commessa."""
    categoria = CATEGORIA_PER_EVENTO.get(evento.tipo)
    if categoria is None or not attivo(settings) or evento.pratica is None:
        return []
    if evento.messaggio_id:
        messaggio = session.get(Messaggio, evento.messaggio_id)
        if messaggio is None:
            return []
        provenienza = PROVENIENZA_PER_EVENTO.get(evento.tipo) or provenienza_mail(messaggio, settings)
        return accoda_messaggio(session, evento.pratica, messaggio, categoria=categoria, provenienza=provenienza, evento_id=evento.id)
    if evento.documento_id:
        documento = session.get(Documento, evento.documento_id)
        if documento is None:
            return []
        provenienza = PROVENIENZA_PER_EVENTO.get(evento.tipo) or "nostro"  # un file del nostro Drive
        return [accoda(session, evento.pratica, categoria=categoria, provenienza=provenienza, documento=documento, evento_id=evento.id)]
    return []


def evento_rimosso(session: Session, evento: Evento) -> int:
    """Scartato l'evento, i suoi file non ancora archiviati escono dalla coda. Quelli già scritti restano: dal
    Drive condiviso non si cancella niente in automatico."""
    voci = session.scalars(
        select(ArchivioFile).where(ArchivioFile.evento_id == evento.id, ArchivioFile.stato.in_([StatoArchivio.IN_ATTESA, StatoArchivio.ERRORE]))
    ).all()
    for voce in voci:
        session.delete(voce)
    session.flush()
    return len(voci)


def riprova(voce: ArchivioFile) -> None:
    voce.stato = StatoArchivio.IN_ATTESA
    voce.tentativi = 0
    voce.errore = ""


# --- scrittura ---------------------------------------------------------------------------------------------------


def gemello(session: Session, voce: ArchivioFile, sha256: str) -> ArchivioFile | None:
    """Lo stesso contenuto già archiviato nella stessa commessa."""
    return session.scalars(
        select(ArchivioFile).where(
            ArchivioFile.pratica_id == voce.pratica_id,
            ArchivioFile.hash == sha256,
            ArchivioFile.stato == StatoArchivio.FATTO,
            ArchivioFile.id != voce.id,
        )
    ).first()


def scrivi(session: Session, voce: ArchivioFile, archivio: Archivio, nome: str, dati: bytes) -> None:
    """Scrive il file nella cartella della commessa, a meno che lo stesso contenuto ci sia già: allora la voce
    è un doppione e non si scrive niente."""
    sha256, md5 = impronte(dati)
    voce.hash, voce.md5, voce.dimensione = sha256, md5, len(dati)
    voce.archiviato_at, voce.errore = utcnow(), ""
    uguale = gemello(session, voce, sha256)
    if uguale is not None:
        voce.stato = StatoArchivio.SALTATO
        voce.percorso = uguale.percorso
        voce.drive_file_id, voce.web_view_link = uguale.drive_file_id, uguale.web_view_link
        voce.errore = f"Stesso file già archiviato come «{uguale.nome}»."
        return
    salvato = archivio.salva(voce.pratica, voce.categoria, nome, dati)
    voce.nome = salvato.percorso.name
    voce.stato = StatoArchivio.FATTO
    voce.percorso = str(salvato.percorso)


def carica(
    session: Session,
    pratica: Pratica,
    archivio: Archivio,
    *,
    nome: str,
    mime: str,
    dati: bytes,
    categoria: str,
    provenienza: str,
    user_id: int | None = None,
) -> ArchivioFile:
    """Un file caricato dal PC: si scrive subito nella cartella della commessa."""
    voce = ArchivioFile(
        pratica_id=pratica.id,
        categoria=categoria_valida(categoria),
        provenienza=provenienza if provenienza in PROVENIENZE else "nostro",
        fonte="caricato",
        nome=nome,
        mime=mime,
        created_by_user_id=user_id,
    )
    session.add(voce)
    session.flush()
    scrivi(session, voce, archivio, nome, dati)
    session.flush()
    return voce


# --- lettura per le pagine ---------------------------------------------------------------------------------------


def file_di(session: Session, pratica: Pratica) -> list[ArchivioFile]:
    return list(session.scalars(select(ArchivioFile).where(ArchivioFile.pratica_id == pratica.id).order_by(ArchivioFile.created_at.desc(), ArchivioFile.id.desc())))


def per_categoria(voci: list[ArchivioFile]) -> dict[str, list[ArchivioFile]]:
    """Le voci archiviate (fatte) divise per sottocartella, nell'ordine Specifiche, Verbali, Altro."""
    gruppi: dict[str, list[ArchivioFile]] = {c: [] for c in ETICHETTE_CATEGORIA_ARCHIVIO}
    for v in voci:
        if v.stato == StatoArchivio.FATTO:
            gruppi.setdefault(v.categoria, []).append(v)
    return gruppi


def archiviati_per_origine(voci: list[ArchivioFile]) -> tuple[set[int], set[int]]:
    """Gli id delle mail e dei documenti che hanno già file nell'archivio (o in coda): non serve «Archivia»."""
    return {v.messaggio_id for v in voci if v.messaggio_id}, {v.documento_id for v in voci if v.documento_id}

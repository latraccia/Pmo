"""Archivio della commessa: cosa si archivia dagli eventi, il giro che copia i file nella cartella (una cartella
temporanea al posto del Drive condiviso), doppioni, errori, link a Drive, pagine e permessi."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pmo.connectors.archivio import Archivio, impronte
from pmo.db.models import (
    Account,
    ArchivioFile,
    Cliente,
    Documento,
    Messaggio,
    StatoArchivio,
    StatoMessaggio,
    TipoEvento,
)
from pmo.ingest.archiviazione import elabora_archiviazioni
from pmo.ingest.classifier import ErroreClassificazione
from pmo.ingest.scaricamento import Clienti
from pmo.services import archivio as svc_arch
from pmo.services import pratiche as svc
from pmo.services.seed import carica_seed

SPEC = b"%PDF-1.4 specifiche di integrazione HL7"
SPEC2 = b"%PDF-1.4 tracciato record"
VERBALE = b"%PDF-1.4 verbale di collaudo"


class GmailFinto:
    def __init__(self, allegati: dict):
        self.allegati = allegati

    def get_attachment(self, message_id, attachment_id):
        dati = self.allegati[attachment_id]
        if isinstance(dati, Exception):
            raise dati
        return dati


class DriveFinto:
    """Scarica i file d'origine e, per i link, vede la cartella d'archivio come la vedrebbe Drive."""

    def __init__(self, file: dict | None = None, radice: Path | None = None):
        self.file, self.radice = file or {}, radice

    def scarica(self, file_id, mime_type=""):
        return self.file[file_id]

    def cartelle_con_nome(self, nome):
        cartella = self.radice / nome if self.radice else None
        return [{"id": str(cartella), "name": nome, "webViewLink": f"https://drive/{nome}"}] if cartella and cartella.is_dir() else []

    def contenuto(self, cartella_id):
        voci = []
        for p in Path(cartella_id).iterdir():
            if p.is_dir():
                voci.append({"id": str(p), "name": p.name, "mimeType": "application/vnd.google-apps.folder"})
            else:
                voci.append({"id": "id-" + p.name, "name": p.name, "md5Checksum": impronte(p.read_bytes())[1], "webViewLink": f"https://drive/file/{p.name}"})
        return voci


@pytest.fixture
def radice(tmp_path, settings, monkeypatch):
    cartella = tmp_path / "Archivio commesse"
    cartella.mkdir()
    monkeypatch.setattr(settings, "archivio_cartella", str(cartella))
    return cartella


@pytest.fixture
def mondo(db):
    account = Account(email="comm@latraccia.it", token_cifrato="x")
    cliente = Cliente(nome="ASL Novara")
    db.add_all([account, cliente])
    db.flush()
    pratica = svc.crea_pratica(db, "Integrazione SIRMET: ASL/Novara", cliente=cliente)
    return {"account": account, "pratica": pratica}


def _mail(db, account, allegati, mittente="ced@asl.it", mid="m1") -> Messaggio:
    m = Messaggio(
        account_id=account.id, gmail_message_id=mid, gmail_thread_id="t1", subject="Specifiche integrazione", from_email=mittente,
        data=datetime.now(UTC), stato=StatoMessaggio.CLASSIFICATO, has_attachments=True,
        attachments=[{"filename": n, "mime_type": t, "size": s, "attachment_id": a} for n, t, s, a in allegati],
    )
    db.add(m)
    db.flush()
    return m


def _evento(db, pratica, tipo, messaggio=None, documento=None, chiave="k1"):
    return svc.aggiungi_evento(
        db, pratica, tipo=tipo, titolo=str(tipo), chiave=chiave,
        messaggio_id=messaggio.id if messaggio else None, documento_id=documento.id if documento else None,
    )


def _clienti(account, settings, gmail=None, drive=None) -> Clienti:
    return Clienti(account, settings, gmail=lambda a: gmail or GmailFinto({}), drive=lambda a: drive or DriveFinto())


ALLEGATI_SPEC = [
    ("Specifiche HL7.pdf", "application/pdf", 50_000, "a1"),
    ("Tracciato.pdf", "application/pdf", 40_000, "a2"),
    ("image001.png", "image/png", 4_000, "logo"),  # il logo della firma: non si archivia
]


def test_specifiche_dalla_mail_archiviate(db, settings, radice, mondo):
    acc, pratica = mondo["account"], mondo["pratica"]
    _evento(db, pratica, TipoEvento.SPECIFICHE_RICEVUTE, _mail(db, acc, ALLEGATI_SPEC))
    voci = db.query(ArchivioFile).order_by(ArchivioFile.id).all()
    assert [(v.nome, v.categoria, v.provenienza, v.stato) for v in voci] == [
        ("Specifiche HL7.pdf", "specifiche", "cliente", "in_attesa"),
        ("Tracciato.pdf", "specifiche", "cliente", "in_attesa"),
    ]
    drive = DriveFinto(radice=radice)
    run = elabora_archiviazioni(db, acc, settings, clienti=_clienti(acc, settings, gmail=GmailFinto({"a1": SPEC, "a2": SPEC2}), drive=drive))
    assert run.contatori["archiviati"] == 2 and run.contatori["collegati"] == 2
    cartella = radice / f"{pratica.codice} – Integrazione SIRMET_ ASL_Novara"  # caratteri vietati da Windows ripuliti
    assert {p.name for p in cartella.iterdir()} == {"Specifiche", "Verbali", "Altro"}
    assert (cartella / "Specifiche" / "Specifiche HL7.pdf").read_bytes() == SPEC
    assert not list(cartella.rglob(".~pmo-*"))  # nessun file temporaneo lasciato
    db.refresh(voci[0])
    assert voci[0].stato == StatoArchivio.FATTO and voci[0].web_view_link == "https://drive/file/Specifiche HL7.pdf"
    assert pratica.archivio_url == f"https://drive/{cartella.name}"
    # la commessa rinominata ritrova la stessa cartella dal codice
    pratica.titolo = "Altro titolo"
    assert Archivio(radice).cartella_commessa(pratica) == cartella


def test_doppioni_mail_e_drive_e_nomi_uguali(db, settings, radice, mondo):
    acc, pratica = mondo["account"], mondo["pratica"]
    mail = _mail(db, acc, ALLEGATI_SPEC[:1])
    _evento(db, pratica, TipoEvento.SPECIFICHE_RICEVUTE, mail)
    doc = Documento(account_id=acc.id, drive_file_id="d1", nome="Specifiche HL7 copia.pdf", mime_type="application/pdf", pratica_id=pratica.id, dimensione=50_000)
    db.add(doc)
    db.flush()
    _evento(db, pratica, TipoEvento.SPECIFICHE_INVIATE, documento=doc, chiave="k2")
    clienti = _clienti(acc, settings, gmail=GmailFinto({"a1": SPEC}), drive=DriveFinto({"d1": SPEC}, radice))
    run = elabora_archiviazioni(db, acc, settings, clienti=clienti)
    assert run.contatori["archiviati"] == 1 and run.contatori["doppioni"] == 1
    gemello = db.query(ArchivioFile).filter_by(documento_id=doc.id).one()
    assert gemello.stato == StatoArchivio.SALTATO and "già archiviato" in gemello.errore and gemello.provenienza == "nostro"
    assert len(list(radice.rglob("*.pdf"))) == 1
    # stesso nome ma contenuto diverso: non si sovrascrive
    salvato = Archivio(radice).salva(pratica, "specifiche", "Specifiche HL7.pdf", SPEC2)
    assert salvato.percorso.name == "Specifiche HL7 (2).pdf"
    # riaccodare la stessa mail non crea altre voci
    svc_arch.accoda_messaggio(db, pratica, mail, categoria="specifiche")
    assert db.query(ArchivioFile).count() == 2


def test_cosa_si_archivia_dagli_eventi(db, settings, radice, mondo):
    acc, pratica = mondo["account"], mondo["pratica"]
    _evento(db, pratica, TipoEvento.ORDINE_RICEVUTO, _mail(db, acc, ALLEGATI_SPEC[:1], mid="ordine"), chiave="o")
    _evento(db, pratica, TipoEvento.OFFERTA_INVIATA, _mail(db, acc, ALLEGATI_SPEC[1:2], mid="offerta"), chiave="f")
    assert db.query(ArchivioFile).count() == 0  # offerte e ordini: solo riferimento e righe
    verbale = _mail(db, acc, [("Verbale.pdf", "application/pdf", 9000, "v1")], mittente="tecnico@latraccia.it", mid="col")
    _evento(db, pratica, TipoEvento.COLLAUDO, verbale, chiave="c")
    voce = db.query(ArchivioFile).one()
    assert (voce.categoria, voce.provenienza) == ("verbali", "nostro")  # scritto da noi


def test_errori_tentativi_riprova_e_evento_scartato(db, settings, radice, mondo):
    acc, pratica = mondo["account"], mondo["pratica"]
    evento = _evento(db, pratica, TipoEvento.SPECIFICHE_RICEVUTE, _mail(db, acc, ALLEGATI_SPEC[:1]))
    voce = db.query(ArchivioFile).one()
    gmail = GmailFinto({"a1": ErroreClassificazione("Gmail non raggiungibile", temporaneo=True)})
    for _ in range(3):
        elabora_archiviazioni(db, acc, settings, clienti=_clienti(acc, settings, gmail=gmail))
    db.refresh(voce)
    assert voce.stato == StatoArchivio.ERRORE and voce.tentativi == 3
    svc_arch.riprova(voce)
    assert voce.stato == StatoArchivio.IN_ATTESA and voce.tentativi == 0
    # scartato l'evento, il file non ancora archiviato esce dalla coda
    svc.rifiuta_evento(db, evento)
    assert db.query(ArchivioFile).count() == 0


def test_cartella_non_raggiungibile_resta_in_coda(db, settings, radice, mondo, monkeypatch):
    acc, pratica = mondo["account"], mondo["pratica"]
    _evento(db, pratica, TipoEvento.SPECIFICHE_RICEVUTE, _mail(db, acc, ALLEGATI_SPEC[:1]))
    monkeypatch.setattr(settings, "archivio_cartella", str(radice / "non-esiste"))  # Drive per desktop chiuso
    elabora_archiviazioni(db, acc, settings, clienti=_clienti(acc, settings, gmail=GmailFinto({"a1": SPEC})))
    voce = db.query(ArchivioFile).one()
    assert voce.stato == StatoArchivio.IN_ATTESA and voce.tentativi == 1 and "non raggiungibile" in voce.errore


def test_senza_archivio_non_si_accoda(db, settings, mondo):
    acc, pratica = mondo["account"], mondo["pratica"]
    _evento(db, pratica, TipoEvento.SPECIFICHE_RICEVUTE, _mail(db, acc, ALLEGATI_SPEC[:1]))
    assert db.query(ArchivioFile).count() == 0
    assert elabora_archiviazioni(db, acc, settings) is None


# --- pagine ----------------------------------------------------------------------------------------------------


@pytest.fixture
def client(db):
    from pmo.web.app import create_app

    carica_seed(db)
    with TestClient(create_app(), follow_redirects=False) as c:
        yield c


def _login(client, email: str) -> str:
    client.cookies.clear()
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/auth/dev", data={"email": email, "csrf_token": csrf, "next": "/"}).status_code == 303
    return csrf


def test_pagine_carica_archivia_e_permessi(client, db, settings, radice, mondo):
    from pmo.db.models import User

    acc, pratica = mondo["account"], mondo["pratica"]
    mail = _mail(db, acc, ALLEGATI_SPEC)
    mail.pratica_id = pratica.id
    db.add(User(email="op@latraccia.it", nome="Op", ruolo="operativo"))
    db.commit()
    csrf = _login(client, "admin@latraccia.it")
    pagina = client.get(f"/pratiche/{pratica.id}").text
    assert "Archivio <em>della commessa</em>" in pagina and f'action="/messaggi/{mail.id}/archivia"' in pagina
    # caricamento dal PC: scritto subito in Verbali
    r = client.post(
        f"/pratiche/{pratica.id}/archivio/carica",
        data={"csrf_token": csrf, "categoria": "verbali", "provenienza": "nostro"},
        files={"file": ("Verbale riunione.pdf", VERBALE, "application/pdf")},
    )
    assert r.status_code == 303 and r.headers["location"].endswith("#documenti")
    assert (next(radice.iterdir()) / "Verbali" / "Verbale riunione.pdf").read_bytes() == VERBALE
    pagina = client.get(f"/pratiche/{pratica.id}").text
    assert "Verbale riunione.pdf" in pagina and "in sincronizzazione su Drive" in pagina
    # stesso file di nuovo: non duplicato
    client.post(f"/pratiche/{pratica.id}/archivio/carica", data={"csrf_token": csrf, "categoria": "verbali"}, files={"file": ("copia.pdf", VERBALE, "application/pdf")})
    assert len(list(radice.rglob("*.pdf"))) == 1
    # Archivia una mail: i suoi allegati veri in coda nella cartella scelta
    assert client.post(f"/messaggi/{mail.id}/archivia", data={"csrf_token": csrf, "categoria": "specifiche"}).status_code == 303
    assert db.query(ArchivioFile).filter_by(messaggio_id=mail.id, categoria="specifiche").count() == 2
    # Revisione: le archiviazioni non riuscite, con Riprova
    voce = db.query(ArchivioFile).filter_by(messaggio_id=mail.id).first()
    voce.stato, voce.errore = "errore", "Allegato non trovato"
    db.commit()
    assert "Allegato non trovato" in client.get("/revisione?scheda=archivio").text
    assert client.post(f"/archivio/{voce.id}/riprova", data={"csrf_token": csrf}).status_code == 303
    db.expire_all()
    assert db.get(ArchivioFile, voce.id).stato == "in_attesa"
    # l'operativo non carica né archivia
    csrf_op = _login(client, "op@latraccia.it")
    r = client.post(f"/pratiche/{pratica.id}/archivio/carica", data={"csrf_token": csrf_op}, files={"file": ("x.pdf", b"x", "application/pdf")})
    assert r.status_code in (403, 404)
    assert client.post(f"/messaggi/{mail.id}/archivia", data={"csrf_token": csrf_op}).status_code in (403, 404)


def test_archivio_non_configurato_nella_pagina(client, db, mondo):
    db.commit()
    _login(client, "admin@latraccia.it")
    assert "Archivio non configurato" in client.get(f"/pratiche/{mondo['pratica'].id}").text

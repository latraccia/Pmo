"""La stessa mail in più caselle, lo stesso file in una cartella condivisa: si legge e si paga una volta sola.

La prima casella che importa la mail ne ha l'originale; nelle altre è una copia (stesso Message-ID) che non va a
Claude, non crea eventi e segue il collegamento dell'originale.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pmo.connectors.drive import FileDrive
from pmo.connectors.gmail import MessaggioParsato
from pmo.db.models import Account, Documento, Messaggio, StatoMessaggio, WatchedFolder
from pmo.ingest import drive_sync
from pmo.ingest.filters import FiltriRumore
from pmo.ingest.gmail_sync import importa_messaggi, pratica_del_thread
from pmo.services import pratiche as svc


def _mail(gmail_id: str, thread: str, message_id: str | None, mittente: str = "asl@asl.it", oggetto: str = "Richiesta offerta") -> MessaggioParsato:
    return MessaggioParsato(
        gmail_message_id=gmail_id, gmail_thread_id=thread, labels=["INBOX"], subject=oggetto, from_name="", from_email=mittente,
        to=["op@latraccia.it", "resp@latraccia.it"], cc=[], data=datetime(2026, 11, 30, 9, tzinfo=UTC), snippet="", body_text="testo",
        message_id_header=message_id,
    )


def _caselle(db):
    a = Account(email="op@latraccia.it", token_cifrato="x")
    b = Account(email="resp@latraccia.it", token_cifrato="x")
    db.add_all([a, b])
    db.flush()
    return a, b


def test_la_stessa_mail_in_due_caselle_e_una_copia(db, settings):
    a, b = _caselle(db)
    c1 = importa_messaggi(db, a, None, [_mail("g1", "t1", "<abc@asl.it>")], FiltriRumore(), settings)
    c2 = importa_messaggi(db, b, None, [_mail("h1", "u1", "<abc@asl.it>"), _mail("h2", "u2", "<altra@asl.it>")], FiltriRumore(), settings)
    assert c1["nuovi"] == 1 and c2["copie"] == 1 and c2["nuovi"] == 1
    originale = db.query(Messaggio).filter_by(gmail_message_id="g1").one()
    copia = db.query(Messaggio).filter_by(gmail_message_id="h1").one()
    assert copia.copia_di_id == originale.id and copia.stato == StatoMessaggio.IGNORATO and "op@latraccia.it" in copia.motivo
    assert originale.copie == [copia] and copia.originale is originale
    # da classificare restano solo l'originale e la mail che è soltanto nella seconda casella
    assert {m.gmail_message_id for m in db.query(Messaggio).filter_by(stato=StatoMessaggio.NUOVO)} == {"g1", "h2"}


def test_la_mail_inviata_a_un_collega(db, settings):
    """Chi la manda ha la copia tra le inviate, il collega in arrivo: stesso Message-ID, una sola classificazione."""
    a, b = _caselle(db)
    importa_messaggi(db, a, None, [_mail("g1", "t1", "<x@latraccia.it>", mittente="op@latraccia.it")], FiltriRumore(), settings)
    c = importa_messaggi(db, b, None, [_mail("h1", "u1", "<x@latraccia.it>", mittente="op@latraccia.it")], FiltriRumore(), settings)
    assert c["copie"] == 1


def test_senza_message_id_nessun_confronto(db, settings):
    a, b = _caselle(db)
    importa_messaggi(db, a, None, [_mail("g1", "t1", None)], FiltriRumore(), settings)
    c = importa_messaggi(db, b, None, [_mail("h1", "u1", None)], FiltriRumore(), settings)
    assert c["copie"] == 0 and c["nuovi"] == 1


def test_la_risposta_nella_seconda_casella_segue_la_commessa_dell_originale(db, settings):
    a, b = _caselle(db)
    pratica = svc.crea_pratica(db, "Offerta ASL")
    importa_messaggi(db, a, None, [_mail("g1", "t1", "<abc@asl.it>")], FiltriRumore(), settings)
    originale = db.query(Messaggio).filter_by(gmail_message_id="g1").one()
    originale.pratica_id, originale.link_origine, originale.stato = pratica.id, "manuale", StatoMessaggio.CLASSIFICATO
    db.flush()
    # nella seconda casella il thread contiene la copia e una risposta che c'è solo lì
    importa_messaggi(db, b, None, [_mail("h1", "u1", "<abc@asl.it>"), _mail("h2", "u1", "<risp@latraccia.it>", mittente="resp@latraccia.it", oggetto="R: Richiesta offerta")],
                     FiltriRumore(), settings)
    assert pratica_del_thread(db, b.id, "u1") == pratica
    risposta = db.query(Messaggio).filter_by(gmail_message_id="h2").one()
    assert risposta.pratica_id == pratica.id and risposta.link_origine == "thread"
    copia = db.query(Messaggio).filter_by(gmail_message_id="h1").one()
    assert copia.pratica_id is None  # la commessa mostra l'originale una volta sola


class _DriveFinto:
    def __init__(self, files):
        self.files = files

    def walk(self, folder_id, nome="", ricorsivo=True, max_cartelle=3000):  # noqa: ANN001, ARG002
        yield from self.files

    def estratto_testo(self, file, max_chars=4000, max_bytes=8_000_000):  # noqa: ANN001, ARG002
        return "testo"


def test_cartella_condivisa_letta_da_due_caselle(db, monkeypatch):
    a, b = _caselle(db)
    for acc in (a, b):
        db.add(WatchedFolder(account_id=acc.id, drive_folder_id="protocollo", nome="Protocollo"))
    db.commit()
    t = datetime(2026, 11, 1, tzinfo=UTC)
    file = FileDrive(id="f1", nome="Ordine.pdf", mime_type="application/pdf", modified_time=t, created_time=t, size=10,
                     web_view_link="https://drive.google.com/", parent_id="p", percorso="Protocollo/2026", ultimo_autore="x@asl.it")
    monkeypatch.setattr(drive_sync, "credentials_per_account", lambda *a, **k: object())
    monkeypatch.setattr(drive_sync, "DriveClient", lambda creds: _DriveFinto([file]))
    assert drive_sync.sincronizza_drive(db, a).contatori["nuovi_o_modificati"] == 1
    assert drive_sync.sincronizza_drive(db, b).contatori["nuovi_o_modificati"] == 0
    assert db.query(Documento).count() == 1

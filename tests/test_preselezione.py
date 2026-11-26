"""Preselezione delle commesse candidate: riferimenti nel testo, cliente dagli indirizzi, titolo simile."""

from __future__ import annotations

from datetime import UTC, datetime

from pmo.db.models import Account, Cliente, ContattoCliente, Messaggio, StatoMessaggio
from pmo.ingest.catalogo import carica_catalogo
from pmo.ingest.classifier import RisultatoThread
from pmo.ingest.gmail_sync import classifica_messaggi
from pmo.services import pratiche as svc


def _scenario(db):
    vc = Cliente(nome="AZIENDA SANITARIA VERCELLI", alias=["ASL Vercelli"], domini=["aslvc.example"])
    mt = Cliente(nome="AZIENDA SANITARIA LOCALE DI MATERA", alias=["ASM Matera"], domini=["asm.example"])
    db.add_all([vc, mt])
    db.flush()
    db.add(ContattoCliente(cliente_id=mt.id, nome="Rocco", email="rocco@gmail.example"))
    c = {
        "vc_manut": svc.crea_pratica(db, "Assistenza tecnica cartella clinica Nefrologica - RDO MEPA 2881729", cliente=vc, tipo="manutenzione",
                                     origine="gestionale", riferimenti={"ordine_interno": "2026/694", "ordine_precedente": "2025/820", "numero_procedura": "RDO MEPA 2881729"}),
        "vc_forn": svc.crea_pratica(db, "Integrazione LIS Vercelli", cliente=vc, origine="gestionale",
                                    riferimenti={"ordine_interno": "2026/101", "cig": "B1234567CD"}),
        "mt": svc.crea_pratica(db, "Manutenzione Gepadial Matera", cliente=mt, tipo="manutenzione", origine="gestionale",
                               riferimenti={"ordine_interno": "2026/300", "atto": "Delibera n. 1362 del 30/09/2026"}),
        "altro": svc.crea_pratica(db, "Portale telemedicina Basilicata", origine="gestionale", riferimenti={"ordine_interno": "2026/5"}),
    }
    db.commit()
    return c


def test_riferimenti_forti_e_deboli(db, settings):
    c = _scenario(db)
    cat = carica_catalogo(db, settings)
    # numero d'ordine con la parola «ordine» accanto, anche scritto al contrario: forte e univoco
    cand = cat.candidate("Vi trasmettiamo il rinnovo del vostro ordine n. 820/2025 per l'anno prossimo", [])
    assert cand.univoca.pratica.id == c["vc_manut"].id and cand.pratiche[0].id == c["vc_manut"].id
    assert cat.candidate("Ordine 2026/694", []).univoca.pratica.id == c["vc_manut"].id
    # lo stesso numero senza «ordine» vicino è solo un indizio
    debole = cat.candidate("Protocollo 2026/694 del 3 marzo", [])
    assert debole.univoca is None and debole.pratiche[0].id == c["vc_manut"].id
    assert cat.candidate("Rif. RDO 2881729", []).univoca.pratica.id == c["vc_manut"].id
    assert cat.candidate("CIG: B1234567CD", []).univoca.pratica.id == c["vc_forn"].id
    # delibera: forte con numero e data, debole col solo numero
    assert cat.candidate("come da Delibera n. 1362 del 30/09/2026", []).univoca.pratica.id == c["mt"].id
    assert cat.candidate("vedi delibera 1362", []).univoca is None
    # due commesse con riferimenti forti: nessun collegamento automatico, tutte e due candidate
    due = cat.candidate("ordine 2026/694 e CIG B1234567CD", [])
    assert due.univoca is None and {p.id for p in due.pratiche[:2]} == {c["vc_manut"].id, c["vc_forn"].id}


def test_cliente_da_indirizzi_nome_e_titolo(db, settings):
    c = _scenario(db)
    cat = carica_catalogo(db, settings)
    dal_dominio = cat.candidate("Buongiorno, una domanda", ["noi@latraccia.it", "mario@aslvc.example"])
    assert {p.id for p in dal_dominio.pratiche} >= {c["vc_manut"].id, c["vc_forn"].id}
    assert c["mt"].id not in {p.id for p in dal_dominio.pratiche}
    dal_referente = cat.candidate("ciao", ["rocco@gmail.example"])  # indirizzo personale di un referente
    assert [p.id for p in dal_referente.pratiche] == [c["mt"].id]
    dal_nome = cat.candidate("Inoltro la mail dell'ASM Matera", ["collega@latraccia.it"])
    assert dal_nome.pratiche[0].id == c["mt"].id
    dal_titolo = cat.candidate("Oggetto: portale telemedicina, nuove funzioni", [])
    assert dal_titolo.pratiche[0].id == c["altro"].id
    testo = cat.testo_candidate(dal_dominio)
    assert "[gestionale]" in testo and "stesso cliente" in testo and "ordine_interno=2026/694" in testo


class _Finto:
    """Classificatore finto: registra il prompt e collega dove gli si dice."""

    def __init__(self, codice=None):
        self.prompt, self.codice = "", codice

    def classifica_thread(self, catalogo_testo, prompt):
        self.prompt += prompt
        ids = [r.split(" ")[0] for r in prompt.split("--- Messaggio id=")[1:]]
        collegamento = {"collegamento": "esistente", "pratica_codice": self.codice, "confidenza_collegamento": 0.95} if self.codice else {"collegamento": "nessuno", "pratica_codice": None, "confidenza_collegamento": 0}
        return RisultatoThread.model_validate({"messaggi": [{"id": i, "rilevante": True, "motivo": "test", "eventi": [], "riferimenti": [], "pratica_nuova": None, **collegamento} for i in ids]})


def _mail(db, acc, n, oggetto, corpo, da="mario@aslvc.example"):
    m = Messaggio(account_id=acc.id, gmail_message_id=f"g{n}", gmail_thread_id=f"t{n}", subject=oggetto, body_text=corpo,
                  from_email=da, to_emails=["noi@latraccia.it"], data=datetime.now(UTC), stato=StatoMessaggio.NUOVO)
    db.add(m)
    db.flush()
    return m


def test_giro_mail_collega_per_riferimento_e_passa_le_candidate(db, settings):
    c = _scenario(db)
    acc = Account(email="noi@latraccia.it", token_cifrato="x")
    db.add(acc)
    db.flush()
    per_rif = _mail(db, acc, 1, "Rinnovo ordine 2025/820", "In allegato il rinnovo.")
    generica = _mail(db, acc, 2, "Domanda", "Buongiorno, una domanda sul LIS")
    db.commit()

    finto = _Finto()
    classifica_messaggi(db, acc, settings, classificatore=finto, catalogo=carica_catalogo(db, settings))
    db.refresh(per_rif)
    db.refresh(generica)
    assert per_rif.pratica_id == c["vc_manut"].id and per_rif.link_origine == "riferimento"
    assert per_rif.stato == StatoMessaggio.CLASSIFICATO
    # la seconda non ha riferimenti: Claude riceve le commesse del cliente, non quelle degli altri
    candidate = finto.prompt.split("Domanda")[0].split("## Pratiche candidate")[-1]
    assert c["vc_forn"].codice in candidate and c["mt"].codice not in candidate
    assert generica.pratica_id is None

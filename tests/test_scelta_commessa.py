"""Finestra «Scegli la commessa»: ricerca, suggerimenti, unione tra proposte e collegamento delle mail."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pmo.db.models import (
    Account,
    Cliente,
    ContattoCliente,
    Evento,
    Messaggio,
    StatoMessaggio,
    StatoPratica,
    Team,
    User,
)
from pmo.services import pratiche as svc
from pmo.services import scelta_commessa as scelta
from pmo.services.seed import carica_seed


@pytest.fixture
def client(db):
    from pmo.web.app import create_app

    carica_seed(db)
    with TestClient(create_app(), follow_redirects=False) as c:
        yield c


def _login(client: TestClient, email: str = "admin@latraccia.it") -> str:
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/auth/dev", data={"email": email, "csrf_token": csrf, "next": "/"}).status_code == 303
    return csrf


def _mail(db, casella, n, *, pratica=None, thread="t1", da="mario@enteal.example", oggetto=None, giorni=0):
    m = Messaggio(
        account_id=casella.id, gmail_message_id=f"g{n}", gmail_thread_id=thread, subject=oggetto or f"Mail {n}",
        from_email=da, to_emails=["noi@latraccia.it"], data=datetime.now(UTC) - timedelta(days=giorni),
        stato=StatoMessaggio.DA_RIVEDERE, pratica_id=pratica.id if pratica else None,
    )
    db.add(m)
    db.flush()
    return m


@pytest.fixture
def scenario(db):
    """Ente Alfa Sanità con due commesse proposte dalla stessa conversazione, una confermata, una chiusa e una annullata;
    un'altra azienda; una mail nuova della stessa conversazione ancora da collegare."""
    alfa, beta = Team(nome="Alfa"), Team(nome="Beta")
    db.add_all([alfa, beta])
    db.flush()
    db.add(User(email="op@latraccia.it", nome="Op", ruolo="operativo", teams=[beta]))
    if db.scalar(select(User).where(User.email == "admin@latraccia.it")) is None:
        db.add(User(email="admin@latraccia.it", nome="Admin", ruolo="amministratore"))
    novara = Cliente(nome="Ente Alfa Sanità", domini=["enteal.example"])
    vercelli = Cliente(nome="Ente Beta Salute", domini=["entebe.example"])
    db.add_all([novara, vercelli])
    db.flush()
    db.add(ContattoCliente(cliente_id=vercelli.id, nome="Giulia Bianchi", email="giulia.bianchi@entebe.example"))
    casella = Account(email="noi@latraccia.it", token_cifrato="x", team_id=alfa.id)
    db.add(casella)
    db.flush()
    c = {
        "p1": svc.crea_pratica(db, "Gepadial integrazione LIS", cliente=novara, stato_verifica="proposto", team_id=alfa.id),
        "p2": svc.crea_pratica(db, "Integrazione LIS Gepadial test", cliente=novara, stato_verifica="proposto", team_id=alfa.id),
        "conf": svc.crea_pratica(db, "Manutenzione Gepadial 2026", cliente=novara, team_id=alfa.id),
        "chiusa": svc.crea_pratica(db, "Vecchia fornitura", cliente=novara, stato=StatoPratica.CHIUSA, team_id=alfa.id),
        "annullata": svc.crea_pratica(db, "Doppione annullato", cliente=novara, stato=StatoPratica.ANNULLATA, team_id=alfa.id),
        "vercelli": svc.crea_pratica(db, "Cartella clinica dialisi", cliente=vercelli, team_id=alfa.id),
    }
    _mail(db, casella, 1, pratica=c["p1"], oggetto="Test LIS falliti")
    _mail(db, casella, 2, pratica=c["p2"], oggetto="Ripetere i test di connettività", giorni=1)
    svc.aggiungi_evento(db, c["p2"], tipo="riunione", titolo="Call di progetto", stato_verifica="proposto", messaggio_id=2)
    c["nuova"] = _mail(db, casella, 3, oggetto="Nuova data per la call")
    c["altra"] = _mail(db, casella, 4, thread="t9", da="ufficio@altro-ente.it", oggetto="Altro")
    db.commit()
    return c


def _admin(db):
    return db.scalar(select(User).where(User.email == "admin@latraccia.it"))


def test_suggerite_dalla_conversazione_e_dal_cliente(db, scenario):
    contesto = scelta.contesto_per(db, _admin(db), "messaggio", scenario["nuova"].id)
    suggerite, altre = scelta.cerca(db, _admin(db), contesto)
    codici = [v.pratica.codice for v in suggerite]
    # prima le commesse della stessa conversazione (dalla più recente), poi le altre dello stesso cliente
    assert codici[:2] == [scenario["p2"].codice, scenario["p1"].codice] or codici[:2] == [scenario["p1"].codice, scenario["p2"].codice]
    assert scenario["conf"].codice in codici
    voce = next(v for v in suggerite if v.pratica.id == scenario["p1"].id)
    assert {"Stessa conversazione", "Stesso mittente", "Stesso cliente"} <= set(voce.etichette_motivi)
    assert voce.mail == 1 and voce.ultime_mail == ["Test LIS falliti"]
    # chiuse e annullate non si propongono; Vercelli sta tra le altre
    tutti = codici + [v.pratica.codice for v in altre]
    assert scenario["chiusa"].codice not in tutti and scenario["annullata"].codice not in tutti
    assert scenario["vercelli"].codice in [v.pratica.codice for v in altre]


def test_filtri_e_ricerca(db, scenario):
    admin = _admin(db)
    contesto = scelta.contesto_per(db, admin, "pratica", scenario["p1"].id)

    def codici(**kw):
        s, a = scelta.cerca(db, admin, contesto, **kw)
        return [v.pratica.codice for v in s + a]

    assert scenario["p1"].codice not in codici()  # la commessa stessa non si sceglie
    assert scenario["p2"].codice not in codici(proposte=False)
    assert scenario["chiusa"].codice in codici(chiuse=True)
    assert scenario["annullata"].codice not in codici(chiuse=True)
    assert codici(q="lis test") == [scenario["p2"].codice]  # tutte le parole, in qualunque campo
    assert codici(q="alfa manutenzione") == [scenario["conf"].codice]  # anche il nome del cliente
    assert codici(q="giulia.bianchi") == [scenario["vercelli"].codice]  # e i referenti
    assert codici(q=scenario["vercelli"].codice.lower()) == [scenario["vercelli"].codice]


def test_elenco_nella_finestra_e_visibilita(client, scenario):
    _login(client)
    r = client.get(f"/commesse/scelta?per=messaggio&id={scenario['nuova'].id}&q=")
    assert r.status_code == 200 and "Suggerite" in r.text and "Stessa conversazione" in r.text
    assert f'value="{scenario["p1"].codice}"' in r.text and "Proposta" in r.text and "Test LIS falliti" in r.text
    client.cookies.clear()
    _login(client, "op@latraccia.it")  # team Beta: le commesse di Alfa non le vede, nemmeno tra le suggerite
    r = client.get(f"/commesse/scelta?per=messaggio&id={scenario['nuova'].id}")
    assert r.status_code == 200 and scenario["p1"].codice not in r.text and "Nessuna commessa" in r.text


def test_unire_due_proposte_dalla_revisione(client, db, scenario):
    csrf = _login(client)
    pagina = client.get("/revisione?scheda=pratiche").text
    assert "data-scelta" in pagina and "PMO-AAAA-NNNN" not in pagina
    p1, p2 = scenario["p1"], scenario["p2"]
    r = client.post(f"/pratiche/{p2.id}/unisci", data={"csrf_token": csrf, "codice": p1.codice, "ritorno": "/revisione?scheda=pratiche"})
    assert r.status_code == 303 and r.headers["location"] == "/revisione?scheda=pratiche"
    db.expire_all()
    assert p2.stato == StatoPratica.ANNULLATA and p1.stato_verifica == "proposto"
    assert {m.subject for m in p1.messaggi} == {"Test LIS falliti", "Ripetere i test di connettività"}
    assert db.query(Evento).filter_by(pratica_id=p1.id, tipo="riunione").one().stato_verifica == "proposto"
    # una commessa annullata non è una destinazione
    r = client.post(f"/pratiche/{scenario['conf'].id}/unisci", data={"csrf_token": csrf, "codice": p2.codice})
    db.expire_all()
    assert scenario["conf"].stato != StatoPratica.ANNULLATA


def test_collegare_una_mail_a_una_proposta_non_conferma_gli_eventi(client, db, scenario):
    csrf = _login(client)
    assert "data-scelta" in client.get("/revisione?scheda=messaggi").text
    nuova = scenario["nuova"]
    svc.aggiungi_evento(db, scenario["p1"], tipo="riunione", titolo="Nuova call", stato_verifica="proposto", messaggio_id=nuova.id)
    db.commit()
    r = client.post(f"/messaggi/{nuova.id}/collega", data={"csrf_token": csrf, "codice": scenario["p2"].codice, "ritorno": "/revisione?scheda=messaggi"})
    assert r.status_code == 303
    db.expire_all()
    assert nuova.pratica_id == scenario["p2"].id
    assert db.query(Evento).filter_by(messaggio_id=nuova.id).one().stato_verifica == "proposto"
    # su una commessa confermata invece l'evento si conferma
    client.post(f"/messaggi/{nuova.id}/collega", data={"csrf_token": csrf, "codice": scenario["conf"].codice})
    db.expire_all()
    assert db.query(Evento).filter_by(messaggio_id=nuova.id).one().stato_verifica == "confermato"


def test_dettaglio_commessa_usa_la_finestra(client, scenario):
    _login(client)
    pagina = client.get(f"/pratiche/{scenario['p1'].id}").text
    assert "PMO-AAAA-NNNN" not in pagina
    assert f'data-azione="/pratiche/{scenario["p1"].id}/unisci"' in pagina
    assert 'id="pmo-scelta"' in pagina

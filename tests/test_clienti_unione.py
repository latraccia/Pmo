"""Clienti: possibili doppioni, unione con le commesse, domini imparati dalle mail, anagrafica letta dai documenti."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pmo.db.models import (
    Account,
    Cliente,
    ContattoCliente,
    DominioOsservato,
    Messaggio,
    Offerta,
    StatoMessaggio,
    User,
)
from pmo.services import clienti as svc
from pmo.services import pratiche as pratiche_svc
from pmo.services.seed import carica_seed

INTERNI = ["latraccia.it"]


def test_possibili_doppioni(db):
    a = Cliente(nome="ASL Vercelli", domini=["aslvc.example"])
    b = Cliente(nome="AZIENDA SANITARIA VERCELLI")
    c = Cliente(nome="ASL Roma 2")
    d = Cliente(nome="ASL Roma 4")
    e = Cliente(nome="Ente X", partita_iva="IT01234567890")
    f = Cliente(nome="Ospedale Y", partita_iva="01234567890")
    g = Cliente(nome="Azienda Z", domini=["aslvc.example"])
    db.add_all([a, b, c, d, e, f, g])
    db.flush()
    coppie = {(frozenset({x.a.nome, x.b.nome}), x.motivo.split(" ")[0]) for x in svc.possibili_doppioni(db)}
    assert (frozenset({"ASL Vercelli", "AZIENDA SANITARIA VERCELLI"}), "stesse") in coppie
    assert (frozenset({"Ente X", "Ospedale Y"}), "stessa") in coppie  # stessa partita IVA, con o senza IT
    assert (frozenset({"ASL Vercelli", "Azienda Z"}), "stesso") in coppie  # stesso dominio
    assert not any(frozenset({"ASL Roma 2", "ASL Roma 4"}) == k for k, _ in coppie)
    assert svc.possibili_doppioni(db)[0].forza == 3  # la partita IVA prima di tutto


def test_unione_porta_commesse_referenti_domini_e_osservazioni(db):
    resta = Cliente(nome="AZIENDA SANITARIA VERCELLI", domini=["aslvc.example"])
    va = Cliente(nome="ASL Vercelli", alias=["Vercelli"], domini=["asl.vercelli.example"], pec="asl@pec.example")
    db.add_all([resta, va])
    db.flush()
    db.add_all([
        ContattoCliente(cliente_id=resta.id, nome="Anna", email="anna@aslvc.example"),
        ContattoCliente(cliente_id=va.id, nome="Anna bis", email="anna@aslvc.example"),
        ContattoCliente(cliente_id=va.id, nome="Bruno", email="bruno@aslvc.example"),
        DominioOsservato(dominio="nuovo.example", cliente_id=va.id, conteggio=2),
        DominioOsservato(dominio="nuovo.example", cliente_id=resta.id, conteggio=1),
    ])
    p = pratiche_svc.crea_pratica(db, "Cartella dialisi", cliente=va)
    offerta = Offerta(pratica_id=p.id, cliente_id=va.id, numero="OFF-1")
    db.add(offerta)
    db.flush()
    admin = User(email="a@latraccia.it", nome="Anna Admin", ruolo="amministratore")
    db.add(admin)
    db.flush()
    svc.unisci_clienti(db, va, resta, admin)
    db.commit()
    db.expire_all()
    assert db.scalar(select(Cliente).where(Cliente.nome == "ASL Vercelli")) is None
    assert p.cliente_id == resta.id and offerta.cliente_id == resta.id
    assert sorted(c.email for c in resta.contatti) == ["anna@aslvc.example", "bruno@aslvc.example"]
    assert set(resta.domini) == {"aslvc.example", "asl.vercelli.example"} and set(resta.alias) == {"ASL Vercelli", "Vercelli"}
    assert resta.pec == "asl@pec.example" and "unito il cliente «ASL Vercelli» da Anna Admin" in resta.note
    oss = db.scalars(select(DominioOsservato)).all()
    assert [(o.dominio, o.cliente_id, o.conteggio) for o in oss] == [("nuovo.example", resta.id, 3)]


def _mail(db, acc, n, da, *, a=("noi@latraccia.it",), da_noi=False):
    m = Messaggio(account_id=acc.id, gmail_message_id=f"g{n}", gmail_thread_id=f"t{n}", subject="x", from_email=da,
                  to_emails=list(a), data=datetime.now(UTC), stato=StatoMessaggio.DA_RIVEDERE, inviato_da_noi=da_noi)
    db.add(m)
    db.flush()
    return m


def test_domini_osservati_e_proposte(db):
    novara = Cliente(nome="ASL Novara")
    bari = Cliente(nome="ASL Bari")
    noto = Cliente(nome="ASL Noto", domini=["asl.noto.example"])
    db.add_all([novara, bari, noto])
    acc = Account(email="noi@latraccia.it", token_cifrato="x")
    db.add(acc)
    db.flush()
    for n in range(3):
        assert svc.osserva_dominio(db, _mail(db, acc, n, f"p{n}@asl.novara.example"), novara, INTERNI) == "asl.novara.example"
    # le nostre mail: conta il destinatario esterno; i domini generici, interni e già noti no
    assert svc.osserva_dominio(db, _mail(db, acc, 10, "io@latraccia.it", a=["x@asl.novara.example"], da_noi=True), novara, INTERNI) == "asl.novara.example"
    assert svc.osserva_dominio(db, _mail(db, acc, 11, "mario@gmail.com"), novara, INTERNI) is None
    assert svc.osserva_dominio(db, _mail(db, acc, 12, "collega@latraccia.it"), novara, INTERNI) is None
    assert svc.osserva_dominio(db, _mail(db, acc, 13, "y@asl.noto.example"), novara, INTERNI) is None
    # un partner che scrive per due clienti
    svc.osserva_dominio(db, _mail(db, acc, 20, "a@partner.example"), novara, INTERNI)
    svc.osserva_dominio(db, _mail(db, acc, 21, "b@partner.example"), bari, INTERNI)
    proposti = svc.domini_proposti(db)
    assert [(p.osservazione.dominio, p.osservazione.conteggio, p.altri_clienti) for p in proposti][0] == ("asl.novara.example", 4, 0)
    assert all(p.altri_clienti == 1 for p in proposti if p.osservazione.dominio == "partner.example")
    novara_oss = proposti[0].osservazione
    svc.conferma_dominio(db, novara_oss)
    assert "asl.novara.example" in novara.domini and novara_oss.stato == "confermato"
    assert all(p.osservazione.dominio != "asl.novara.example" for p in svc.domini_proposti(db))


def test_anagrafica_dai_documenti(db):
    cliente = Cliente(nome="ASL Novara", pec="vecchia@pec.example")
    altro = Cliente(nome="AOU Novara", partita_iva="01521330033")
    db.add_all([cliente, altro])
    db.flush()
    avvisi = svc.completa_anagrafica(db, cliente, {
        "ragione_sociale": "Azienda Sanitaria Locale di Novara", "partita_iva": "IT 01521330033", "codice_fiscale": "01521330033",
        "indirizzo": "Viale Roma 7", "citta": "Novara", "pec": "protocollo@pec.asl.novara.example", "codice_sdi": "uf1234",
        "email": "non-una-mail",
    })
    assert cliente.ragione_sociale == "Azienda Sanitaria Locale di Novara" and cliente.partita_iva == "01521330033"
    assert cliente.codice_sdi == "UF1234" and cliente.email == ""  # i valori non validi non entrano
    assert cliente.pec == "vecchia@pec.example"  # non si sovrascrive: si segnala
    assert any("PEC nel documento" in a for a in avvisi) and any("anche del cliente «AOU Novara»" in a for a in avvisi)
    assert "dal documento letto aggiunti" in cliente.note
    assert svc.completa_anagrafica(db, cliente, {"ragione_sociale": "Cooperativa EDP La Traccia", "partita_iva": "00000000000"})[0].startswith("Nel documento")


# --- pagine ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def client(db):
    from pmo.web.app import create_app

    carica_seed(db)
    with TestClient(create_app(), follow_redirects=False) as c:
        yield c


def _login(client, email):
    client.cookies.clear()
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/auth/dev", data={"email": email, "csrf_token": csrf, "next": "/"}).status_code == 303
    return csrf


def test_pagine_unione_e_domini(client, db):
    for email, ruolo in (("boss@latraccia.it", "amministratore"), ("op@latraccia.it", "operativo")):
        db.add(User(email=email, nome=email, ruolo=ruolo))
    corto = Cliente(nome="ASL Asti Prova")
    lungo = Cliente(nome="AZIENDA SANITARIA LOCALE ASTI PROVA")
    db.add_all([corto, lungo])
    acc = Account(email="noi@latraccia.it", token_cifrato="x")
    db.add(acc)
    db.flush()
    p = pratiche_svc.crea_pratica(db, "Manutenzione Asti", cliente=lungo)
    m = _mail(db, acc, 1, "rup@asl.asti.example")
    db.commit()
    corto_id, lungo_id = corto.id, lungo.id

    csrf = _login(client, "boss@latraccia.it")
    pagina = client.get("/clienti").text
    assert "Possibili doppioni" in pagina and "ASL Asti Prova" in pagina
    # collegare a mano una mail insegna il dominio
    client.post(f"/messaggi/{m.id}/collega", data={"csrf_token": csrf, "codice": p.codice})
    pagina = client.get("/clienti").text
    assert "Domini email da confermare" in pagina and "asl.asti.example" in pagina
    oss = db.scalar(select(DominioOsservato).where(DominioOsservato.dominio == "asl.asti.example"))
    client.post(f"/clienti/domini/{oss.id}/conferma", data={"csrf_token": csrf})
    db.expire_all()
    assert "asl.asti.example" in db.get(Cliente, lungo_id).domini
    # unione dalla scheda
    assert "Unisci questo cliente in" in client.get(f"/clienti/{corto_id}").text
    r = client.post(f"/clienti/{corto_id}/unisci", data={"csrf_token": csrf, "destinazione_id": str(lungo_id)})
    assert r.status_code == 303 and r.headers["location"] == f"/clienti/{lungo_id}"
    db.expire_all()
    assert db.get(Cliente, corto_id) is None and "ASL Asti Prova" in db.get(Cliente, lungo_id).alias

    csrf = _login(client, "op@latraccia.it")
    assert "Unisci questo cliente in" not in client.get(f"/clienti/{lungo_id}").text
    assert client.post(f"/clienti/{lungo_id}/unisci", data={"csrf_token": csrf, "destinazione_id": "1"}).status_code == 403

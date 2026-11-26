"""Priorità della commessa: P1-P5, calcolo automatico per le forniture, modifica a mano con motivo."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pmo.db.models import Evento, Pratica, User
from pmo.services import pratiche as svc
from pmo.services import priorita as prio
from pmo.services.impostazioni import set_impostazione
from pmo.services.seed import carica_seed

OGGI = date(2026, 11, 26)
SOGLIE = {"giorni_media": 60, "giorni_alta": 120}


def test_calcolo_automatico():
    def calcola(tipo, giorni):
        return prio.priorita_automatica(tipo, OGGI - timedelta(days=giorni) if giorni is not None else None, SOGLIE, OGGI)

    assert calcola("manutenzione", 400) == "p5"
    assert calcola("fornitura", None) == "p4"
    assert [calcola("fornitura", g) for g in (0, 59, 60, 119, 120, 900)] == ["p4", "p4", "p3", "p3", "p2", "p2"]


def test_nuove_commesse_automatiche_e_ricalcolo(db):
    vecchia = svc.crea_pratica(db, "Fornitura vecchia", data_apertura=date.today() - timedelta(days=200))
    nuova = svc.crea_pratica(db, "Fornitura nuova")
    manut = svc.crea_pratica(db, "Manutenzione", tipo="manutenzione", data_apertura=date.today() - timedelta(days=500))
    assert (vecchia.priorita, nuova.priorita, manut.priorita) == ("p2", "p4", "p5")
    assert not vecchia.priorita_manuale

    # passa il tempo: la nuova sale, la vecchia scelta a mano resta dov'è
    admin = User(email="a@latraccia.it", ruolo="amministratore")
    db.add(admin)
    db.flush()
    prio.imposta(db, vecchia, "p4", "Il cliente ha sospeso il progetto", admin)
    esito = prio.ricalcola_tutte(db, oggi=date.today() + timedelta(days=70))
    assert nuova.priorita == "p3" and vecchia.priorita == "p4" and esito["cambiate"] == 1

    # le soglie si cambiano dalle impostazioni
    set_impostazione(db, "priorita", {"giorni_media": 10, "giorni_alta": 20})
    prio.ricalcola_tutte(db, oggi=date.today() + timedelta(days=25))
    assert nuova.priorita == "p2"


def test_modifica_a_mano_con_motivo_e_ritorno_all_automatico(db):
    admin = User(email="a@latraccia.it", nome="Anna", ruolo="amministratore")
    db.add(admin)
    p = svc.crea_pratica(db, "Fornitura", data_apertura=date.today() - timedelta(days=90))
    assert p.priorita == "p3"
    with pytest.raises(prio.ErrorePriorita):
        prio.imposta(db, p, "p1", "  ", admin)
    with pytest.raises(prio.ErrorePriorita):
        prio.imposta(db, p, "urgentissima", "motivo", admin)
    prio.imposta(db, p, "p1", "Fermo macchina in dialisi", admin)
    assert (p.priorita, p.priorita_manuale, p.priorita_motivo, p.priorita_user_id) == ("p1", True, "Fermo macchina in dialisi", admin.id)
    evento = db.scalar(select(Evento).where(Evento.pratica_id == p.id, Evento.titolo.like("Priorità:%")))
    assert evento.titolo == "Priorità: P3 → P1 (Critica)" and evento.descrizione == "Fermo macchina in dialisi"
    prio.torna_automatica(db, p, admin)
    assert p.priorita == "p3" and not p.priorita_manuale and p.priorita_motivo == ""


# --- interfaccia e permessi ----------------------------------------------------------------------------------------


@pytest.fixture
def client(db):
    from pmo.web.app import create_app

    carica_seed(db)
    with TestClient(create_app(), follow_redirects=False) as c:
        yield c


def _login(client: TestClient, email: str) -> str:
    client.cookies.clear()
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/auth/dev", data={"email": email, "csrf_token": csrf, "next": "/"}).status_code == 303
    return csrf


@pytest.fixture
def commessa(db):
    for email, ruolo in (("boss@latraccia.it", "amministratore"), ("comm@latraccia.it", "commerciale"), ("amm@latraccia.it", "amministrazione"), ("op@latraccia.it", "operativo")):
        if db.scalar(select(User).where(User.email == email)) is None:
            db.add(User(email=email, nome=email.split("@")[0], ruolo=ruolo))
    db.flush()
    comm = db.scalar(select(User).where(User.email == "comm@latraccia.it"))
    op = db.scalar(select(User).where(User.email == "op@latraccia.it"))
    p = svc.crea_pratica(db, "Fornitura cartella clinica", responsabile_user_id=comm.id, sostituto_user_id=op.id)
    svc.crea_pratica(db, "Manutenzione annuale", tipo="manutenzione", responsabile_user_id=comm.id)
    db.commit()
    return p


def test_commerciale_cambia_la_priorita(client, db, commessa):
    csrf = _login(client, "comm@latraccia.it")
    pagina = client.get(f"/pratiche/{commessa.id}").text
    assert 'data-apri="pmo-priorita"' in pagina and "P4 · Bassa" in pagina and "calcolata in automatico" in pagina
    r = client.post(f"/pratiche/{commessa.id}/priorita", data={"csrf_token": csrf, "livello": "p2", "motivo": ""})
    assert r.status_code == 303
    db.expire_all()
    assert commessa.priorita == "p4"  # senza motivo non cambia
    client.post(f"/pratiche/{commessa.id}/priorita", data={"csrf_token": csrf, "livello": "p2", "motivo": "Collaudo a gennaio"})
    db.expire_all()
    assert commessa.priorita == "p2" and commessa.priorita_manuale
    pagina = client.get(f"/pratiche/{commessa.id}").text
    assert "impostata a mano" in pagina and "Collaudo a gennaio" in pagina and "Torna al calcolo automatico" in pagina
    client.post(f"/pratiche/{commessa.id}/priorita", data={"csrf_token": csrf, "automatica": "1"})
    db.expire_all()
    assert commessa.priorita == "p4" and not commessa.priorita_manuale


@pytest.mark.parametrize("email", ["amm@latraccia.it", "op@latraccia.it"])
def test_amministrazione_e_operativo_non_la_cambiano(client, db, commessa, email):
    csrf = _login(client, email)
    pagina = client.get(f"/pratiche/{commessa.id}")
    assert pagina.status_code == 200 and 'data-apri="pmo-priorita"' not in pagina.text and "P4 · Bassa" in pagina.text
    r = client.post(f"/pratiche/{commessa.id}/priorita", data={"csrf_token": csrf, "livello": "p1", "motivo": "x"})
    assert r.status_code == 403
    db.expire_all()
    assert commessa.priorita == "p4"


def test_elenco_filtra_e_ordina_per_priorita(client, db, commessa):
    _login(client, "boss@latraccia.it")
    solo_p5 = client.get("/pratiche?priorita=p5").text
    assert "Manutenzione annuale" in solo_p5 and "Fornitura cartella clinica" not in solo_p5
    ordinate = client.get("/pratiche?ordina=priorita").text
    assert ordinate.index("Fornitura cartella clinica") < ordinate.index("Manutenzione annuale")
    # il modulo di modifica non ha più la priorità: si cambia solo con il motivo
    assert 'name="priorita"' not in client.get(f"/pratiche/{commessa.id}").text


def test_soglie_dalle_impostazioni(client, db, commessa):
    csrf = _login(client, "boss@latraccia.it")
    assert "Giorni per P2" in client.get("/impostazioni?scheda=priorita").text
    commessa.data_apertura = date.today() - timedelta(days=30)
    db.commit()
    r = client.post("/impostazioni/priorita", data={"csrf_token": csrf, "giorni_media": "10", "giorni_alta": "20"})
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Pratica, commessa.id).priorita == "p2"
    client.post("/impostazioni/priorita", data={"csrf_token": csrf, "giorni_media": "30", "giorni_alta": "10"})
    db.expire_all()
    assert prio.soglie(db) == {"giorni_media": 10, "giorni_alta": 20}  # soglie incoerenti rifiutate

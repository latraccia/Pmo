"""Utenti: eliminazione senza perdere il lavoro fatto, import da file CSV."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from pmo.db.models import Account, Evento, Pratica, Team, User
from pmo.services import pratiche as pratiche_svc
from pmo.services import utenti as svc


def test_eliminazione(db):
    admin = User(email="a@latraccia.it", ruolo="amministratore")
    mario = User(email="mario@latraccia.it", ruolo="commerciale")
    casella = User(email="cas@latraccia.it")
    team = Team(nome="Sanità", membri=[mario])
    db.add_all([admin, mario, casella, team])
    db.flush()
    db.add(Account(email="cas@latraccia.it", owner_user_id=casella.id, token_cifrato="x"))
    p = pratiche_svc.crea_pratica(db, "Fornitura", responsabile_user_id=mario.id, created_by_user_id=mario.id)
    pratiche_svc.aggiungi_evento(db, p, tipo="nota", titolo="Nota di Mario", created_by_user_id=mario.id)
    db.commit()
    pid, mid = p.id, mario.id

    with pytest.raises(svc.ErroreUtenti):
        svc.elimina_utente(db, admin, admin)
    with pytest.raises(svc.ErroreUtenti, match="casella"):
        svc.elimina_utente(db, casella, admin)
    svc.elimina_utente(db, mario, admin)
    db.commit()
    assert db.get(User, mid) is None
    p = db.get(Pratica, pid)
    assert p.responsabile_user_id is None and p.created_by_user_id is None
    assert db.scalar(select(Evento).where(Evento.titolo == "Nota di Mario")).created_by_user_id is None
    assert db.scalar(select(Team).where(Team.nome == "Sanità")).membri == []


def test_import_da_csv(db, tmp_path):
    db.add_all([Team(nome="Sanità"), User(email="gia@latraccia.it", nome="Già", ruolo="operativo")])
    db.commit()
    f = tmp_path / "utenti.csv"
    f.write_bytes(
        "Email;Nome e cognome;Ruolo;Team\n"
        "Rossi@LaTraccia.it;Mario Rossi;Commerciale;Sanità\n"
        "bianchi@latraccia.it;Anna Bianchi;;Sanità, Inesistente\n"
        "gia@latraccia.it;Già Presente;direzione;Sanità\n"
        "sbagliata;X;;\n"
        "verdi@latraccia.it;Luca Verdi;capo;\n"
        "\n".encode("cp1252")
    )
    righe, scartate = svc.leggi_utenti(f)
    assert [r.email for r in righe] == ["rossi@latraccia.it", "bianchi@latraccia.it", "gia@latraccia.it"]
    assert righe[0].ruolo == "commerciale" and righe[1].ruolo == "operativo" and righe[1].team == ["Sanità", "Inesistente"]
    assert [n for n, _ in scartate] == [5, 6]

    prova = svc.importa_utenti(db, righe, scrivi=False)
    assert len(prova.nuovi) == 2 and prova.team_mancanti == {"Inesistente"}
    assert db.scalar(select(User).where(User.email == "rossi@latraccia.it")) is None
    svc.importa_utenti(db, righe, scrivi=True)
    db.commit()
    rossi = db.scalar(select(User).where(User.email == "rossi@latraccia.it"))
    assert rossi.nome == "Mario Rossi" and [t.nome for t in rossi.teams] == ["Sanità"]
    assert db.scalar(select(User).where(User.email == "gia@latraccia.it")).ruolo == "operativo"  # senza --aggiorna non si tocca
    svc.importa_utenti(db, righe, scrivi=True, aggiorna=True)
    db.commit()
    gia = db.scalar(select(User).where(User.email == "gia@latraccia.it"))
    assert gia.ruolo == "direzione" and [t.nome for t in gia.teams] == ["Sanità"]

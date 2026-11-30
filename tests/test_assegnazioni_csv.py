"""Commerciale dei clienti e responsabili delle commesse da CSV; il commerciale vede le commesse dei suoi clienti."""

from __future__ import annotations

from sqlalchemy import select

from pmo.db.models import Cliente, Pratica, Team, User
from pmo.permessi import filtra_pratiche
from pmo.services import assegnazioni_csv as a
from pmo.services import file_csv
from pmo.services import pratiche as svc


def _riscrivi(percorso, modifica):  # noqa: ANN001
    righe = percorso.read_text(encoding="utf-8-sig").splitlines()
    intestazione = righe[0].split(";")
    nuove = [righe[0]]
    for r in righe[1:]:
        campi = dict(zip(intestazione, r.split(";"), strict=False))
        modifica(campi)
        nuove.append(";".join(campi[c] for c in intestazione))
    percorso.write_text("\n".join(nuove) + "\n", encoding="utf-8-sig")


def test_commerciali_e_visibilita(db, tmp_path):
    alfa = Team(nome="Alfa")
    db.add(alfa)
    db.flush()
    comm = User(email="mrossi@latraccia.it", nome="Mario Rossi", ruolo="commerciale")
    db.add(comm)
    asl, altro = Cliente(nome="ASL Uno"), Cliente(nome="ASL Due")
    db.add_all([asl, altro])
    db.flush()
    sua = svc.crea_pratica(db, "Commessa ASL Uno", cliente=asl, team_id=alfa.id)
    svc.crea_pratica(db, "Commessa ASL Due", cliente=altro, team_id=alfa.id)
    db.commit()
    assert db.scalars(filtra_pratiche(select(Pratica.id), comm)).all() == []  # non è nel team

    f = tmp_path / "commerciali.csv"
    assert a.esporta_commerciali(db, f) == 2
    _riscrivi(f, lambda c: c.update(commerciale="mrossi" if c["cliente"] == "ASL Uno" else "Sconosciuto"))
    prova = a.importa_commerciali(db, f, scrivi=False)
    assert len(prova.cambiate) == 1 and len(prova.scartate) == 1 and asl.commerciale_user_id is None
    a.importa_commerciali(db, f, scrivi=True)
    db.commit()
    assert sua.commerciale.email == "mrossi@latraccia.it"  # la commessa eredita il commerciale del cliente
    assert db.scalars(filtra_pratiche(select(Pratica.id), comm)).all() == [sua.id]


def test_responsabili(db, tmp_path):
    db.add_all([User(email="anna@latraccia.it", nome="Anna Bianchi", ruolo="responsabile"), User(email="luca@latraccia.it", nome="Luca Verdi", ruolo="operativo")])
    p1 = svc.crea_pratica(db, "Prima")
    p2 = svc.crea_pratica(db, "Seconda")
    chiusa = svc.crea_pratica(db, "Chiusa", stato="chiusa")
    db.commit()
    f = tmp_path / "responsabili.csv"
    assert a.esporta_responsabili(db, f) == 2  # le chiuse non ci sono
    assert chiusa.codice not in f.read_text(encoding="utf-8-sig")

    def scegli(c):  # noqa: ANN001
        if c["commessa"] == p1.codice:
            c.update(responsabile="Anna Bianchi", sostituto="luca@latraccia.it")
        else:
            c.update(responsabile="luca", sostituto="LUCA@latraccia.it")  # stessa persona: scartata

    _riscrivi(f, scegli)
    esito = a.importa_responsabili(db, f, scrivi=True)
    db.commit()
    assert len(esito.cambiate) == 1 and "stessa persona" in esito.scartate[0][1]
    assert (p1.responsabile.email, p1.sostituto.email) == ("anna@latraccia.it", "luca@latraccia.it") and p2.responsabile is None
    assert a.importa_responsabili(db, f, scrivi=False).invariate == 1  # rilanciato: niente da cambiare
    assert {r["commessa"] for _, r in file_csv.leggi_tabella(f, a.ALIAS_COMMESSE)} == {p1.codice, p2.codice}


def test_persone_dal_cognome(db):
    from pmo.db.models import User
    from pmo.services.assegnazioni_csv import Persone

    db.add_all([
        User(email="rlaudadio@latraccia.it", nome="Roberto Laudadio", ruolo="commerciale"),
        User(email="egravela@latraccia.it", nome="Emanuele Claudio Gravela", ruolo="direzione"),
        User(email="vgravela@latraccia.it", nome="Vito Domenico Gravela", ruolo="direzione"),
    ])
    db.flush()
    persone = Persone(db)
    assert persone.trova("Laudadio")[0].email == "rlaudadio@latraccia.it"
    assert persone.trova("laudadio roberto")[0].email == "rlaudadio@latraccia.it"
    assert persone.trova("gravela emanuele")[0].email == "egravela@latraccia.it"
    assert persone.trova("Emanuele Gravela")[0].email == "egravela@latraccia.it"
    assert "ambiguo" in persone.trova("gravela")[1]

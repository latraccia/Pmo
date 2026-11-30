"""Riepilogo giornaliero personale: ognuno riceve solo ciò che lo riguarda.

- le sue commesse: responsabile, sostituto, commerciale del cliente;
- le commesse senza responsabile né sostituto vanno ai responsabili (ruolo) del loro team;
- le verifiche delle caselle che possiede;
- chi non ha niente non riceve la mail (direzione e coordinatori guardano l'applicazione).
"""

from __future__ import annotations

import pytest

from pmo.db.models import Account, Cliente, Sollecito, StatoSollecito, Team, User
from pmo.services import digest as modulo_digest
from pmo.services import pratiche as svc
from pmo.services.digest import componi_digest, destinatari_digest, invia_digest
from pmo.services.impostazioni import set_impostazione


@pytest.fixture
def scenario(db):
    alfa, beta = Team(nome="Alfa"), Team(nome="Beta")
    db.add_all([alfa, beta])
    db.flush()
    op = User(email="op@latraccia.it", nome="Op", ruolo="operativo", teams=[alfa])
    resp = User(email="resp@latraccia.it", nome="Resp", ruolo="responsabile", teams=[alfa])
    comm = User(email="comm@latraccia.it", nome="Comm", ruolo="commerciale")
    ceo = User(email="ceo@latraccia.it", nome="Ceo", ruolo="direzione")
    spento = User(email="spento@latraccia.it", nome="Spento", ruolo="direzione", attivo=False)
    db.add_all([op, resp, comm, ceo, spento])
    db.flush()
    asl = Cliente(nome="ASL del commerciale", commerciale_user_id=comm.id)
    casella = Account(email="op@latraccia.it", owner_user_id=op.id, token_cifrato="x")
    db.add_all([asl, casella])
    db.flush()
    pratiche = {
        "di_op": svc.crea_pratica(db, "Commessa di Op", team_id=alfa.id, responsabile_user_id=op.id),
        "senza_nessuno": svc.crea_pratica(db, "Commessa Alfa senza responsabile", team_id=alfa.id),
        "del_cliente": svc.crea_pratica(db, "Commessa del cliente seguito", team_id=beta.id, cliente=asl, responsabile_user_id=ceo.id),
        "beta": svc.crea_pratica(db, "Commessa Beta riservata", team_id=beta.id),
    }
    proposta = svc.crea_pratica(db, "Proposta dalla casella di Op", team_id=beta.id, account_id=casella.id, stato_verifica="proposto")
    for p in pratiche.values():
        db.add(Sollecito(pratica_id=p.id, regola="r", chiave=f"{p.id}:r", gravita="critico", titolo=f"Sollecito {p.titolo}", stato=StatoSollecito.APERTO))
    db.commit()
    return {"op": op, "resp": resp, "comm": comm, "ceo": ceo, "proposta": proposta, **pratiche}


def _titoli(contenuto) -> set[str]:  # noqa: ANN001
    return {s.pratica.titolo for s in contenuto.solleciti}


def test_ognuno_riceve_le_sue_commesse(db, settings, scenario):
    di_op = componi_digest(db, settings, utente=scenario["op"])
    assert _titoli(di_op) == {"Commessa di Op"} and di_op.contatori["pratiche_proposte"] == 1  # proposta dalla sua casella
    assert _titoli(componi_digest(db, settings, utente=scenario["resp"])) == {"Commessa Alfa senza responsabile"}
    assert _titoli(componi_digest(db, settings, utente=scenario["comm"])) == {"Commessa del cliente seguito"}  # tramite il cliente
    # la direzione è responsabile di una commessa: riceve quella, non tutto ciò che può vedere
    assert _titoli(componi_digest(db, settings, utente=scenario["ceo"])) == {"Commessa del cliente seguito"}


def test_chi_non_ha_niente_non_riceve_la_mail(db, settings, scenario):
    scenario["del_cliente"].responsabile_user_id = None
    db.commit()
    esito = invia_digest(
        db, settings, destinatari=["OP@latraccia.it", "ceo@latraccia.it", "lista@esterno.it", "spento@latraccia.it"], solo_anteprima=True
    )
    assert esito["destinatari"] == ["op@latraccia.it"] and esito["senza_novita"] == ["ceo@latraccia.it"]
    assert esito["esclusi"] == ["lista@esterno.it", "spento@latraccia.it"]
    assert "Commessa Beta riservata" not in esito["anteprime"]["op@latraccia.it"]


def test_una_mail_per_destinatario(db, settings, scenario, monkeypatch):
    spedite: list[tuple[list[str], str]] = []
    monkeypatch.setattr(modulo_digest, "_invia_smtp", lambda _s, destinatari, contenuto: spedite.append((destinatari, contenuto.testo)))
    con_smtp = settings.model_copy(update={"smtp_host": "smtp.prova"})
    esito = invia_digest(db, con_smtp, destinatari=["op@latraccia.it", "resp@latraccia.it", "comm@latraccia.it"])
    assert esito["inviato"] and esito["canale"] == "smtp" and esito["inviati"] == ["op@latraccia.it", "resp@latraccia.it", "comm@latraccia.it"]
    per_destinatario = dict((d[0], testo) for d, testo in spedite)
    assert "Commessa di Op" in per_destinatario["op@latraccia.it"] and "Commessa di Op" not in per_destinatario["resp@latraccia.it"]
    notificati = {s.pratica.titolo for s in db.query(Sollecito).all() if s.notificato_il is not None}
    assert notificati == {"Commessa di Op", "Commessa Alfa senza responsabile", "Commessa del cliente seguito"}


def test_nessuno_con_novita_nessun_errore(db, settings, scenario):
    esito = invia_digest(db, settings, destinatari=["spento@latraccia.it"])
    assert not esito["inviato"] and "Nessun destinatario" in esito["errore"]
    db.query(Sollecito).delete()
    db.commit()
    esito = invia_digest(db, settings, destinatari=["resp@latraccia.it"])
    assert not esito["inviato"] and "errore" not in esito and esito["senza_novita"] == ["resp@latraccia.it"]


def test_senza_canale_di_invio_nessun_sollecito_risulta_notificato(db, settings, scenario):
    esito = invia_digest(db, settings, destinatari=["op@latraccia.it"])
    assert not esito["inviato"] and "Nessun canale" in esito["errore"]
    assert all(s.notificato_il is None for s in db.query(Sollecito).all())


def test_la_notifica_va_a_chi_la_ha_attiva_e_a_nessun_altro(db, settings, scenario):
    """I destinatari sono solo gli utenti attivi con la notifica email attiva; una vecchia lista salvata non conta."""
    for u in (scenario["resp"], scenario["comm"], scenario["ceo"]):
        u.riceve_digest = False
    set_impostazione(db, "digest", {"attivo": True, "destinatari": ["ceo@latraccia.it", "lista@esterno.it"]})
    db.commit()
    assert destinatari_digest(db, settings) == ["op@latraccia.it"]
    esito = invia_digest(db, settings, solo_anteprima=True)
    assert esito["destinatari"] == ["op@latraccia.it"] and esito["esclusi"] == []

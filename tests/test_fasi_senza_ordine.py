"""Senza ordine una commessa non va oltre l'offerta: né quando la propone l'IA né quando arrivano eventi successivi."""

from __future__ import annotations

from pmo.db.models import Cliente, StatoPratica, TipoEvento
from pmo.ingest.catalogo import carica_catalogo
from pmo.ingest.classifier import PraticaProposta
from pmo.ingest.linker import crea_pratica_proposta
from pmo.services import pratiche as svc


def _proposta(titolo, stato):
    return PraticaProposta(titolo=titolo, cliente=None, prodotto=None, descrizione="-", stato_iniziale=stato)


def test_la_proposta_senza_ordine_nasce_bozza(db, settings):
    catalogo = carica_catalogo(db, settings)
    idea = crea_pratica_proposta(db, _proposta("Sperimentazione ambulatorio AI", "specifiche"), catalogo, account_id=None)
    offerta = crea_pratica_proposta(db, _proposta("Offerta integrazione LIS", "offerta"), catalogo, account_id=None)
    ordinata = crea_pratica_proposta(db, _proposta("Ordine MEPA cartella", "specifiche"), catalogo, account_id=None, con_ordine=True)
    assert (idea.stato, offerta.stato, ordinata.stato) == ("bozza", "offerta", "specifiche")


def test_senza_ordine_gli_eventi_non_superano_l_offerta(db):
    asl = Cliente(nome="ASL Prova", tipo="sanita")
    db.add(asl)
    db.flush()
    p = svc.crea_pratica(db, "Integrazione senza ordine", cliente=asl, stato=StatoPratica.BOZZA)
    svc.aggiungi_evento(db, p, tipo=TipoEvento.SPECIFICHE_INVIATE, titolo="Specifiche inviate")
    svc.aggiungi_evento(db, p, tipo=TipoEvento.SVILUPPO_AVVIATO, titolo="Sviluppo avviato")
    assert p.stato == StatoPratica.BOZZA
    svc.aggiungi_evento(db, p, tipo=TipoEvento.OFFERTA_INVIATA, titolo="Offerta inviata")
    assert p.stato == StatoPratica.OFFERTA
    svc.aggiungi_evento(db, p, tipo=TipoEvento.ORDINE_RICEVUTO, titolo="Ordine ricevuto")
    svc.aggiungi_evento(db, p, tipo=TipoEvento.SPECIFICHE_RICEVUTE, titolo="Specifiche ricevute")
    assert p.stato == StatoPratica.SPECIFICHE  # con l'ordine si va avanti come sempre

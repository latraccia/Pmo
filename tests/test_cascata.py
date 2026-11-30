"""Cascata dei modelli: il primo (economico) decide solo i thread semplici e sicuri, gli altri passano al principale."""

from __future__ import annotations

from types import SimpleNamespace

from pmo.config import Settings
from pmo.ingest.classifier import (
    ClassificatoreClaude,
    RisultatoThread,
    istantanea_uso,
    risposta_sicura,
    uso_del_giro,
)


def _messaggio(**kw):
    base = {
        "id": "m1", "rilevante": True, "motivo": "-", "collegamento": "esistente", "pratica_codice": "PMO-2026-0001",
        "pratica_nuova": None, "confidenza_collegamento": 0.9, "eventi": [], "riferimenti": [],
    }
    return {**base, **kw}


def _risultato(*messaggi):
    return RisultatoThread.model_validate({"messaggi": list(messaggi)})


class _Cliente:
    """Risponde per modello; conta le chiamate."""

    def __init__(self, risposte: dict[str, RisultatoThread]):
        self.beta = self
        self.messages = self
        self.risposte = risposte
        self.modelli: list[str] = []

    def parse(self, **kwargs):
        self.modelli.append(kwargs["model"])
        uso = SimpleNamespace(input_tokens=100, output_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(parsed_output=self.risposte[kwargs["model"]], usage=uso, stop_reason="end_turn", stop_details=None)


def _classificatore(risposte, **impostazioni):
    cliente = _Cliente(risposte)
    settings = Settings(_env_file=None, anthropic_api_key="x", **{"claude_model": "opus", "claude_model_primo": "haiku", **impostazioni})
    return ClassificatoreClaude(settings, client=cliente), cliente


def test_risposta_sicura():
    assert risposta_sicura(_risultato(_messaggio()), 0.8)
    assert risposta_sicura(_risultato(_messaggio(rilevante=False, collegamento="nessuno", pratica_codice=None)), 0.8)
    assert not risposta_sicura(_risultato(_messaggio(confidenza_collegamento=0.7)), 0.8)
    assert not risposta_sicura(_risultato(_messaggio(collegamento="nuova", pratica_codice=None)), 0.8)
    assert not risposta_sicura(_risultato(_messaggio(pratica_codice=None)), 0.8)
    ordine = {"tipo": "ordine_ricevuto", "data": None, "titolo": "Ordine", "descrizione": "-", "importo_eur": 100.0, "scadenza": None, "confidenza": 0.9}
    assert not risposta_sicura(_risultato(_messaggio(eventi=[ordine])), 0.8)
    riunione = {**ordine, "tipo": "riunione", "importo_eur": None}
    assert risposta_sicura(_risultato(_messaggio(eventi=[riunione])), 0.8)
    # basta un messaggio incerto nel thread perché decida il principale
    assert not risposta_sicura(_risultato(_messaggio(), _messaggio(id="m2", confidenza_collegamento=0.5)), 0.8)


def test_thread_semplice_lo_decide_il_primo_modello():
    semplice = _risultato(_messaggio())
    cls, cliente = _classificatore({"haiku": semplice, "opus": _risultato(_messaggio(pratica_codice="PMO-2026-0002"))})
    prima = istantanea_uso(cls)
    assert cls.classifica_thread("catalogo", "prompt").messaggi[0].pratica_codice == "PMO-2026-0001"
    assert cliente.modelli == ["haiku"]
    giro = uso_del_giro(cls, prima)
    assert giro["cascata"] == {"primo": 1, "promossi": 0} and giro["token_primo"]["chiamate"] == 1 and giro["token"]["chiamate"] == 0


def test_commessa_nuova_passa_al_principale():
    nuova = _messaggio(collegamento="nuova", pratica_codice=None, confidenza_collegamento=0.95, pratica_nuova={
        "titolo": "ASL - integrazione", "cliente": "ASL", "prodotto": None, "descrizione": "-", "stato_iniziale": "bozza"})
    principale = _risultato(_messaggio(pratica_codice="PMO-2026-0009"))
    cls, cliente = _classificatore({"haiku": _risultato(nuova), "opus": principale})
    assert cls.classifica_thread("catalogo", "prompt").messaggi[0].pratica_codice == "PMO-2026-0009"
    assert cliente.modelli == ["haiku", "opus"] and cls.cascata == {"primo": 0, "promossi": 1}


def test_cascata_spenta():
    cls, cliente = _classificatore({"opus": _risultato(_messaggio())}, **{"claude_model_primo": ""})
    cls.classifica_thread("catalogo", "prompt")
    assert cliente.modelli == ["opus"]


def test_messaggio_mancante_nella_risposta_passa_al_principale():
    assert not risposta_sicura(_risultato(_messaggio()), 0.8, {"m1", "m2"})
    prompt = "--- Messaggio id=m1 (RICEVUTO) ---\ntesto\n--- Messaggio id=m2 (RICEVUTO) ---\naltro"
    principale = _risultato(_messaggio(), _messaggio(id="m2"))
    cls, cliente = _classificatore({"haiku": _risultato(_messaggio()), "opus": principale})
    assert len(cls.classifica_thread("catalogo", prompt).messaggi) == 2
    assert cliente.modelli == ["haiku", "opus"]

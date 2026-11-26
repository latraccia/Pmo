"""Import degli ordini aperti dal gestionale: lettura dell'export, unioni dei clienti, commesse create una volta sola."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from pmo.db.models import Cliente, ContattoCliente, Pratica
from pmo.services import import_ordini as imp
from pmo.services import pratiche as svc

INTESTAZIONE = [
    "NumeroOrdine", "DataOrdine", "E' stato generatodall' ordine", "Ha Generato l' ordine", "TipoOrdine",
    "Descrizione Ordine", "ImportoOrdine", "Sponsor", "Cliente", "Centro Di CostoResponsabile", "Commerciale",
    "Stato Ordine", "Data Fine", "Data Inizio", "DettaglioOrdine", "Anno",
]


def _csv(percorso, righe):
    def q(v):
        return '"' + v.replace('"', '""') + '"'

    testo = "\n".join(";".join(q(c) for c in r) for r in [INTESTAZIONE, *righe])
    percorso.write_bytes(testo.encode("cp1252"))
    return percorso


def _riga(numero, descrizione, cliente, *, padre="-", tipo="Manut.", importo="1.500,00", sponsor=None, fine="31/12/2026", commerciale="-"):
    return [numero, "10/01/2026", padre, "-", tipo, descrizione, importo, sponsor or cliente, cliente, "Sanita'", commerciale, "0", fine, "01/01/2026", numero.split("/")[1].rstrip("-"), numero[:4]]


APERTI = [
    _riga("2026/10-", "Manutenzione Gepadial - Delibera n. 125 del 03/02/2026 - CIG B1234567CD", "Azienda ULSS 6 Euganea", padre="2025/5", commerciale="ROSSI MARIO -  100,00"),
    _riga("2026/11-", "Integrazione LIS città", "ETRURIA MEDICA S.R.L.", padre="2025/6", tipo="Forn.", importo="-", fine="-"),
    _riga("2026/12-", "Fornitura Gepadial web per ASST GARDA (Desenzano)", "COOPERATIVA EDP LA TRACCIA A R.L.", tipo="Forn."),
    _riga("2026/13-", "Supporto commerciale 2026", "COOPERATIVA EDP LA TRACCIA A R.L."),
    _riga("2026/14-", "Manutenzione RECUP - ORDINE REVOCATO", "ASL Rieti"),
    _riga("2026/15-", "Teleassistenza", "U.S.L. N. 2 LUCCA", sponsor="Azienda USL Toscana Nordovest"),
    _riga("2026/16-", "Manutenzione cartella", "POLICLINICO SAN MATTEO - PAVIA", fine="30/06/2026", sponsor="GADOMED S.R.L."),
]
STORICO = [
    _riga("2025/5-", "Manutenzione Gepadial", "AZIENDA ULSS 17 ESTE", padre="2024/1"),
    _riga("2024/1-", "Manutenzione Gepadial", "ULSS 17 ESTE - Euganea vecchia"),
    _riga("2025/6-", "Integrazione LIS", "Editions S.r.l."),
]


def _analisi(tmp_path, clienti_pmo=()):
    aperti = imp.leggi_csv(_csv(tmp_path / "aperti.csv", APERTI))
    storico = imp.leggi_csv(_csv(tmp_path / "storico.csv", STORICO))
    return imp.analizza(aperti, storico, list(clienti_pmo), oggi=date(2026, 11, 26))


def test_lettura_e_riferimenti(tmp_path):
    an = _analisi(tmp_path)
    assert [n for n, _ in an.scartati] == ["2026/14"]  # revocato
    o = next(o for o in an.ordini if o.numero == "2026/10")
    assert o.importo == Decimal("1500.00") and o.padre == "2025/5" and o.commerciale == "ROSSI MARIO"
    assert o.fine == date(2026, 12, 31) and o.tipo_pratica == "manutenzione"
    rif = imp.riferimenti_da_descrizione(o.descrizione)
    assert rif["cig"] == "B1234567CD" and rif["atto"].startswith("Delibera n. 125 del 03/02/2026")
    assert next(o for o in an.ordini if o.numero == "2026/11").importo is None
    assert [o.numero for o in an.scaduti] == ["2026/16"]
    assert {o.numero for o in an.interni} == {"2026/12", "2026/13"}


def test_proposte_di_unione(tmp_path):
    an = _analisi(tmp_path, clienti_pmo=["Policlinico San Matteo Pavia", "ASL Roma 2"])
    proposte = {(d.tipo, d.da_unire, d.nome_attuale): d.conferma for d in an.proposte}
    # dai rinnovi: stesso luogo → certa; nomi senza nulla in comune → da confermare
    assert proposte[("cliente", "AZIENDA ULSS 17 ESTE", "Azienda ULSS 6 Euganea")] == "?"
    assert proposte[("cliente", "ULSS 17 ESTE - Euganea vecchia", "Azienda ULSS 6 Euganea")] == "si"
    assert proposte[("cliente", "Editions S.r.l.", "ETRURIA MEDICA S.R.L.")] == "?"
    # sponsor ente pubblico sì, società intermediaria no
    assert proposte[("cliente", "U.S.L. N. 2 LUCCA", "Azienda USL Toscana Nordovest")] == "?"
    assert not any(d.nome_attuale == "GADOMED S.R.L." for d in an.proposte)
    # cliente già creato dalle mail con un nome simile; ASL Roma 2 no
    assert proposte[("cliente", "Policlinico San Matteo Pavia", "POLICLINICO SAN MATTEO - PAVIA")] == "?"
    assert not any(d.da_unire == "ASL Roma 2" for d in an.proposte)
    # ordine interno fatto per conto di un ente
    assert proposte[("ordine", "2026/12", "ASST GARDA")] == "?"


def test_file_delle_decisioni_conserva_le_scelte(tmp_path):
    an = _analisi(tmp_path)
    file = tmp_path / "decisioni.csv"
    imp.scrivi_decisioni(file, an.proposte)
    letti = imp.leggi_decisioni(file)
    for d in letti:
        d.conferma = "no"
    imp.scrivi_decisioni(file, letti)
    di_nuovo = imp.unisci_decisioni(imp.leggi_decisioni(file), an.proposte)
    assert len(di_nuovo) == len(an.proposte) and all(d.conferma == "no" for d in di_nuovo)


def test_import_crea_commesse_e_unisce_i_clienti(db, tmp_path):
    vecchio = Cliente(nome="Policlinico San Matteo Pavia", domini=["sanmatteo.example"])
    db.add(vecchio)
    db.flush()
    db.add(ContattoCliente(cliente_id=vecchio.id, nome="Anna", email="anna@sanmatteo.example"))
    dalle_mail = svc.crea_pratica(db, "Richiesta assistenza", cliente=vecchio, stato_verifica="proposto")
    db.commit()

    an = _analisi(tmp_path, clienti_pmo=[vecchio.nome])
    decisioni = imp.unisci_decisioni([], an.proposte)
    for d in decisioni:
        if d.da_unire in ("Policlinico San Matteo Pavia", "AZIENDA ULSS 17 ESTE") or d.tipo == "ordine":
            d.conferma = "si"
    esito = imp.esegui(db, an, decisioni)
    db.commit()

    assert esito.commesse_create == 6 and esito.clienti_uniti == [("Policlinico San Matteo Pavia", "POLICLINICO SAN MATTEO - PAVIA")]
    pavia = db.scalar(select(Cliente).where(Cliente.nome == "POLICLINICO SAN MATTEO - PAVIA"))
    assert "sanmatteo.example" in pavia.domini and "Policlinico San Matteo Pavia" in pavia.alias
    assert [c.email for c in pavia.contatti] == ["anna@sanmatteo.example"]
    db.refresh(dalle_mail)
    assert dalle_mail.cliente_id == pavia.id
    assert db.scalar(select(Cliente).where(Cliente.nome == "Policlinico San Matteo Pavia")) is None

    importate = {p.riferimenti["ordine_interno"]: p for p in db.scalars(select(Pratica).where(Pratica.origine == "gestionale"))}
    p = importate["2026/10"]
    assert p.tipo == "manutenzione" and p.stato == "ordine" and p.importo_ordine == Decimal("1500.00")
    assert p.data_scadenza == date(2026, 12, 31) and p.data_apertura == date(2026, 1, 1)
    assert p.riferimenti["ordine_precedente"] == "2025/5" and p.riferimenti["cig"] == "B1234567CD"
    assert "Commerciale: ROSSI MARIO" in p.note
    assert set(p.cliente.alias) >= {"AZIENDA ULSS 17 ESTE"}
    assert importate["2026/12"].cliente.nome == "ASST GARDA"  # cliente indicato nel file delle decisioni
    interno = importate["2026/13"].cliente
    assert interno.nome == imp.NOME_LA_TRACCIA and interno.tipo == "interno"
    assert importate["2026/15"].riferimenti["sponsor"] == "Azienda USL Toscana Nordovest"
    assert importate["2026/15"].cliente.nome == "U.S.L. N. 2 LUCCA"  # unione con lo sponsor non confermata

    # rilanciato non duplica: aggiorna
    esito2 = imp.esegui(db, an, decisioni)
    db.commit()
    assert esito2.commesse_create == 0 and esito2.commesse_aggiornate == 6
    assert db.query(Pratica).filter_by(origine="gestionale").count() == 6

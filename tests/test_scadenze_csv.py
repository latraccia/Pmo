"""Revisione delle commesse scadute con un CSV: chiudi, annulla, proroga."""

from __future__ import annotations

from datetime import date

from pmo.db.models import Cliente, StatoPratica
from pmo.services import file_csv, scadenze_csv
from pmo.services import pratiche as svc

OGGI = date(2026, 11, 27)


def test_esporta_e_applica(db, tmp_path):
    asl = Cliente(nome="ASL Scadenze", tipo="sanita")
    noi = Cliente(nome="La Traccia", tipo="interno")
    db.add_all([asl, noi])
    db.flush()
    vecchia = svc.crea_pratica(db, "Fornitura 2019", cliente=asl, stato=StatoPratica.ORDINE, data_scadenza=date(2019, 12, 31))
    canone = svc.crea_pratica(db, "Manutenzione 2026", cliente=asl, stato=StatoPratica.ORDINE, tipo="manutenzione", data_scadenza=date(2026, 7, 31))
    sbagliata = svc.crea_pratica(db, "Altra", cliente=asl, stato=StatoPratica.ORDINE, data_scadenza=date(2026, 1, 31))
    svc.crea_pratica(db, "Interna scaduta", cliente=noi, stato=StatoPratica.ORDINE, data_scadenza=date(2020, 1, 1))
    svc.crea_pratica(db, "Non scaduta", cliente=asl, stato=StatoPratica.ORDINE, data_scadenza=date(2027, 1, 1))
    db.flush()

    f = tmp_path / "scadute.csv"
    assert scadenze_csv.esporta(db, f, OGGI) == 3  # niente interne né non scadute
    righe = {r["commessa"]: r for _, r in file_csv.leggi_tabella(f, scadenze_csv.ALIAS)}
    assert "più di un anno" in righe[vecchia.codice]["suggerimento"] and "rinnovata" in righe[canone.codice]["suggerimento"]

    testo = f.read_text(encoding="utf-8-sig").splitlines()
    rivisto = [testo[0]]
    for riga in testo[1:]:
        campi = riga.split(";")
        if campi[0] == vecchia.codice:
            campi[11] = "chiudi"
        elif campi[0] == canone.codice:
            campi[11], campi[12] = "proroga", "31/07/2027"
        elif campi[0] == sbagliata.codice:
            campi[11] = "proroga"  # manca la data
        rivisto.append(";".join(campi))
    f.write_text("\n".join(rivisto) + "\n", encoding="utf-8-sig")

    prova = scadenze_csv.applica(db, f, scrivi=False)
    assert prova.chiuse == [vecchia.codice] and len(prova.prorogate) == 1 and [n for n, _ in prova.scartate] == [3]  # file ordinato per scadenza
    assert vecchia.stato == StatoPratica.ORDINE  # prova a vuoto
    scadenze_csv.applica(db, f, scrivi=True)
    assert vecchia.stato == StatoPratica.CHIUSA and canone.data_scadenza == date(2027, 7, 31)
    assert any("Scadenza prorogata" in e.titolo for e in canone.eventi)

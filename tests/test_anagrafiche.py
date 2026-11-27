"""Prodotti e listino da CSV, abbinamento delle commesse ai prodotti."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from pmo.db.models import Articolo, Pratica, Prodotto
from pmo.services import anagrafiche as svc
from pmo.services import file_csv
from pmo.services import pratiche as pratiche_svc


def _scrivi(percorso, testo, codifica="utf-8-sig"):
    percorso.write_bytes(testo.encode(codifica))
    return percorso


def test_prodotti_import_ripetibile_ed_esporta(db, tmp_path):
    db.add(Prodotto(nome="Vecchio"))
    db.add(Prodotto(nome="Gepadial", alias=["GEPADIAL"], descrizione="Dialisi"))
    db.commit()
    f = _scrivi(tmp_path / "p.csv", "Prodotto;Alias;Descrizione;Attivo\nGepadial;GEPADIAL, Teledial | GepaWeb;Dialisi;si\nLURTO;MATCH-IT;Trapianti;\nX;;;forse\nlurto;;;\n", "cp1252")

    prova = svc.importa_prodotti(db, f, scrivi=False)
    assert prova.nuovi == ["LURTO"] and prova.aggiornati == ["Gepadial: alias"]
    assert [n for n, _ in prova.scartate] == [4, 5] and prova.assenti_dal_file == ["Vecchio"]
    assert db.scalar(select(Prodotto).where(Prodotto.nome == "LURTO")) is None

    svc.importa_prodotti(db, f, scrivi=True)
    db.commit()
    assert db.scalar(select(Prodotto).where(Prodotto.nome == "Gepadial")).alias == ["GEPADIAL", "Teledial", "GepaWeb"]
    di_nuovo = svc.importa_prodotti(db, f, scrivi=True)
    assert not di_nuovo.nuovi and not di_nuovo.aggiornati and di_nuovo.invariati == 2

    out = tmp_path / "esportati.csv"
    assert svc.esporta_prodotti(db, out) == 3
    assert "Gepadial;GEPADIAL, Teledial, GepaWeb;Dialisi;si" in out.read_text(encoding="utf-8-sig")


def test_listino(db, tmp_path):
    db.add(Prodotto(nome="Gepadial", alias=["GepaWeb"]))
    db.commit()
    f = _scrivi(
        tmp_path / "l.csv",
        "codice;descrizione;prodotto;unità;prezzo;iva;note;attivo\n"
        "GPD-LIC;Licenza Gepadial web;GepaWeb;licenza;1.200,50 €;22;;si\n"
        "GPD-GG;Giornata di assistenza;Gepadial;gg;650;22%;;\n"
        "ALTRO;Senza prodotto;;;;;;no\n"
        "BAD;Prezzo sbagliato;;;dodici;;;\n"
        "ZZ;Prodotto che manca;Inesistente;;;;;\n",
    )
    esito = svc.importa_listino(db, f, scrivi=True)
    db.commit()
    assert len(esito.nuovi) == 3 and [n for n, _ in esito.scartate] == [5, 6]
    lic = db.scalar(select(Articolo).where(Articolo.codice == "GPD-LIC"))
    assert lic.prezzo_listino == Decimal("1200.50") and lic.aliquota_iva == Decimal("22") and lic.prodotto.nome == "Gepadial"
    assert db.scalar(select(Articolo).where(Articolo.codice == "ALTRO")).attivo is False
    assert svc.importa_listino(db, f, scrivi=False).invariati == 3

    out = tmp_path / "listino.csv"
    svc.esporta_listino(db, out)
    testo = out.read_text(encoding="utf-8-sig")
    assert testo.startswith("codice;descrizione;applicazione;unita;")  # come nel gestionale; «prodotto» si accetta ancora
    assert "GPD-LIC;Licenza Gepadial web;Gepadial;licenza;1200,5;22;;si" in testo


def test_posizione_dei_termini():
    p = svc._parole
    assert svc._posizione(p("Gepadial"), p("Integrazione GepadialWeb con SIRMET")) == 1
    assert svc._posizione(p("T-MED"), p("Fornitura TMED suite")) == 1
    assert svc._posizione(p("TMED"), p("Fornitura T-MED suite")) is None  # un termine di una parola non si spezza
    assert svc._posizione(p("BUR"), p("Burocrazia regionale")) is None  # termini corti solo a parola intera
    assert svc._posizione(p("LURTO CT"), p("Manutenzione LURTO CT e LURTO CRT")) == 1


def test_abbinamento_commesse(db, tmp_path):
    gepa = Prodotto(nome="Gepadial", alias=["Teledial"])
    lurto = Prodotto(nome="LURTO", alias=["MATCH-IT"])
    gedon = Prodotto(nome="GEDON")
    db.add_all([gepa, lurto, gedon])
    db.flush()
    a = pratiche_svc.crea_pratica(db, "Manutenzione GepadialWeb ASL 3")
    b = pratiche_svc.crea_pratica(db, "Assistenza sistema trapianti (LURTO-GEDON)")
    c = pratiche_svc.crea_pratica(db, "Ricetta dematerializzata")
    d = pratiche_svc.crea_pratica(db, "Contratto annuale", descrizione="Licenze Teledial")
    e = pratiche_svc.crea_pratica(db, "Manutenzione MATCH-IT/LURTO")
    db.commit()

    proposte = {p.pratica.codice: p for p in svc.proponi_prodotti(db)}
    assert [x.nome for x in proposte[a.codice].prodotti] == ["Gepadial"]
    assert [x.nome for x in proposte[b.codice].prodotti] == ["LURTO", "GEDON"]
    assert proposte[c.codice].prodotti == []
    assert proposte[d.codice].trovato_in == "descrizione"
    assert [x.nome for x in proposte[e.codice].prodotti] == ["LURTO"]  # nome e alias dello stesso prodotto: uno solo

    f = tmp_path / "abbinamenti.csv"
    svc.scrivi_proposte(list(proposte.values()), f)
    righe = {r["commessa"]: r for _, r in file_csv.leggi_tabella(f, svc.ALIAS_ABBINAMENTI)}
    assert righe[a.codice]["conferma"] == "si" and righe[b.codice]["conferma"] == "?" and righe[b.codice]["alternative"] == "GEDON"
    assert righe[d.codice]["conferma"] == "?" and righe[c.codice]["conferma"] == ""

    # l'utente sceglie GEDON per b e conferma; c resta senza prodotto
    testo = f.read_text(encoding="utf-8-sig").splitlines()
    rivisto = [r.replace(";LURTO;GEDON;titolo;?", ";GEDON;;titolo;si") for r in testo]
    _scrivi(f, "\n".join(rivisto) + "\n")
    prova = svc.applica_abbinamenti(db, f, scrivi=False)
    assert len(prova.nuovi) == 3 and db.get(Pratica, a.id).prodotto_id is None
    svc.applica_abbinamenti(db, f, scrivi=True)
    db.commit()
    assert db.get(Pratica, a.id).prodotto.nome == "Gepadial"
    assert db.get(Pratica, b.id).prodotto.nome == "GEDON"
    assert db.get(Pratica, d.id).prodotto_id is None  # conferma «?»: saltata
    assert svc.proponi_prodotti(db)[0].pratica.id in {c.id, d.id}  # restano solo quelle senza prodotto

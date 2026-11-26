"""Import una tantum degli ordini aperti dal gestionale (export CSV): una commessa per ordine, con i clienti puliti.

Il file degli ordini aperti crea le commesse; il file storico (facoltativo, tutti gli ordini dal 1997) serve solo a
riconoscere i clienti che hanno cambiato nome: seguendo i rinnovi («generato dall'ordine») lo stesso contratto passa
da un'anagrafica vecchia a quella attuale.

Le unioni dei clienti non si fanno a occhio: la prova a vuoto scrive un file di decisioni (CSV, si apre con Excel)
con una riga per ogni unione proposta e la colonna «conferma» (si / no / ?). Le unioni certe, ricavate dai rinnovi,
partono con «si»; quelle dubbie con «?». L'import vero applica solo le righe confermate. Lo stesso file serve a dare
il cliente vero agli ordini intestati a La Traccia per conto di un ente (tipo «ordine»).
"""

from __future__ import annotations

import csv
import difflib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from pmo.db.models import (
    Cliente,
    Offerta,
    Pratica,
    StatoPratica,
    TipoPratica,
)
from pmo.services import pratiche as svc_pratiche

ORIGINE = "gestionale"
NOME_LA_TRACCIA = "COOPERATIVA EDP LA TRACCIA A R.L."
ENCODING_EXPORT = "cp1252"  # l'export del gestionale è in Windows-1252
COLONNE_DECISIONI = ["tipo", "nome_attuale", "da_unire", "motivo", "conferma"]
SOGLIA_SIMILI = 0.86

C_NUMERO = "NumeroOrdine"
C_DATA = "DataOrdine"
C_PADRE = "E' stato generatodall' ordine"
C_FIGLIO = "Ha Generato l' ordine"
C_TIPO = "TipoOrdine"
C_DESCRIZIONE = "Descrizione Ordine"
C_IMPORTO = "ImportoOrdine"
C_SPONSOR = "Sponsor"
C_CLIENTE = "Cliente"
C_COMMERCIALE = "Commerciale"
C_STATO = "Stato Ordine"
C_FINE = "Data Fine"
C_INIZIO = "Data Inizio"
OBBLIGATORIE = (C_NUMERO, C_DATA, C_TIPO, C_DESCRIZIONE, C_IMPORTO, C_CLIENTE)


class ErroreImport(ValueError):
    """Il file non ha il formato atteso."""


# --- lettura del file ------------------------------------------------------------------------------------------------


def _vuoto(v: str | None) -> bool:
    return v is None or v.strip() in ("", "-")


def _testo(v: str | None) -> str:
    return "" if _vuoto(v) else " ".join(v.split())


def numero_ordine(v: str) -> str:
    """«2026/752-» → «2026/752»."""
    return v.strip().rstrip("-").strip()


def importo(v: str | None) -> Decimal | None:
    """«2.800,00» → 2800.00; «-» o vuoto → None."""
    if _vuoto(v):
        return None
    try:
        return Decimal(v.strip().replace(".", "").replace(",", "."))
    except InvalidOperation:
        return None


def data_it(v: str | None) -> date | None:
    if _vuoto(v):
        return None
    try:
        return datetime.strptime(v.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def leggi_csv(percorso: Path) -> list[dict[str, str]]:
    with percorso.open(encoding=ENCODING_EXPORT, newline="") as f:
        righe = list(csv.reader(f, delimiter=";"))
    if not righe:
        raise ErroreImport(f"{percorso.name}: file vuoto")
    intestazione = [c.strip() for c in righe[0]]
    mancanti = [c for c in OBBLIGATORIE if c not in intestazione]
    if mancanti:
        raise ErroreImport(f"{percorso.name}: mancano le colonne {', '.join(mancanti)}")
    return [dict(zip(intestazione, r, strict=False)) for r in righe[1:] if any(c.strip() for c in r)]


# --- riferimenti nella descrizione ----------------------------------------------------------------------------------

_RIF = [
    ("cig", re.compile(r"\bCIG[\s:.n°]*([A-Z0-9]{10})\b", re.I)),
    ("numero_procedura", re.compile(r"\b((?:RDO|ODA|TD|Trattativa diretta)\s*(?:MEPA)?\s*(?:n\.?|nr\.?|n°)?\s*\d{5,})", re.I)),
    ("atto", re.compile(r"\b((?:Delibera(?:zione)?|Determina(?:zione)?|Det\.|Del\.)\s*(?:n\.?|nr\.?|n°)?\s*[\w/.-]*\d[\w/.-]*(?:\s+del\s+\d{1,2}/\d{1,2}/\d{2,4})?)", re.I)),
    ("numero_contratto", re.compile(r"\bContratto\s*(?:n\.?|nr\.?)?\s*(\d[\w/.-]*)", re.I)),
]


def riferimenti_da_descrizione(testo: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for chiave, rx in _RIF:
        trovati = [" ".join(m.group(1).split()).rstrip(".-") for m in rx.finditer(testo)]
        if trovati:
            out[chiave] = "; ".join(dict.fromkeys(trovati))
    return out


# --- nomi dei clienti ------------------------------------------------------------------------------------------------

_SIGLE = {
    "azienda": "az", "aziende": "az", "azienza": "az", "ospedaliera": "osp", "ospedaliero": "osp", "sanitaria": "san",
    "sanitario": "san", "universitaria": "univ", "universitario": "univ", "provinciale": "prov", "locale": "loc",
    "unita": "u", "territoriale": "terr",
}
_VUOTE = {"s", "p", "a", "r", "l", "srl", "spa", "di", "della", "del", "dei", "delle", "de", "e", "la", "il", "lo", "per"}


def chiave_nome(nome: str) -> str:
    s = unicodedata.normalize("NFKD", nome.replace("�", "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(_SIGLE.get(w, w) for w in s.split() if w not in _VUOTE)


_GENERICHE = {
    "az", "osp", "san", "loc", "prov", "u", "terr", "univ", "asl", "usl", "ausl", "ulss", "asp", "asst", "ao",
    "aou", "ats", "ast", "asm", "n", "nr", "ss", "l", "socio", "regionale", "salute", "ospedale", "presidio", "policlinico",
    "non", "piu", "uso", "utilizzare", "assistenza", "tutela", "unico", "sistema", "servizio", "dipartimento",
}


def parole_proprie(nome: str) -> set[str]:
    """Le parole che distinguono un ente (luoghi, nomi), senza le sigle e i termini comuni a tutte le aziende sanitarie."""
    return {w for w in chiave_nome(nome).split() if w not in _GENERICHE and not w.isdigit() and len(w) > 2}


def simili(a: str, b: str) -> float:
    ka, kb = chiave_nome(a), chiave_nome(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    # numeri diversi (ASL Roma 2 / Roma 4, ULSS 6 / ULSS 9) vogliono dire enti diversi
    if set(re.findall(r"\d+", ka)) != set(re.findall(r"\d+", kb)):
        return 0.0
    return difflib.SequenceMatcher(None, ka, kb).ratio()


# --- decisioni (file CSV rivisto dall'utente) ------------------------------------------------------------------------


@dataclass
class Decisione:
    tipo: str  # cliente | ordine
    nome_attuale: str
    da_unire: str  # nome da unire, oppure numero d'ordine per tipo «ordine»
    motivo: str
    conferma: str  # si | no | ?

    @property
    def chiave(self) -> tuple[str, str, str]:
        return (self.tipo, self.nome_attuale.strip().lower() if self.tipo == "cliente" else "", self.da_unire.strip().lower())

    @property
    def confermata(self) -> bool:
        return self.conferma.strip().lower() in ("si", "sì", "s", "x", "1")


def leggi_decisioni(percorso: Path) -> list[Decisione]:
    if not percorso.exists():
        return []
    with percorso.open(encoding="utf-8-sig", newline="") as f:
        return [
            Decisione(*(r.get(c, "") or "" for c in COLONNE_DECISIONI))
            for r in csv.DictReader(f, delimiter=";")
            if (r.get("tipo") or "").strip() in ("cliente", "ordine") and (r.get("da_unire") or "").strip()
        ]


def scrivi_decisioni(percorso: Path, decisioni: list[Decisione]) -> None:
    percorso.parent.mkdir(parents=True, exist_ok=True)
    with percorso.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(COLONNE_DECISIONI)
        for d in decisioni:
            w.writerow([d.tipo, d.nome_attuale, d.da_unire, d.motivo, d.conferma])


def unisci_decisioni(esistenti: list[Decisione], nuove: list[Decisione]) -> list[Decisione]:
    """Le righe già nel file restano come le ha lasciate l'utente; si aggiungono solo le proposte nuove."""
    viste = {d.chiave for d in esistenti}
    viste_ordini = {d.da_unire.strip().lower() for d in esistenti if d.tipo == "ordine"}
    out = list(esistenti)
    for d in nuove:
        if d.chiave in viste or (d.tipo == "ordine" and d.da_unire.strip().lower() in viste_ordini):
            continue
        viste.add(d.chiave)
        out.append(d)
    return out


# --- analisi ---------------------------------------------------------------------------------------------------------


@dataclass
class OrdineGestionale:
    numero: str
    data: date | None
    padre: str
    tipo: str
    descrizione: str
    importo: Decimal | None
    sponsor: str
    cliente: str
    commerciale: str
    inizio: date | None
    fine: date | None

    @property
    def interno(self) -> bool:
        return self.cliente.upper().startswith("COOPERATIVA EDP LA TRACCIA")

    @property
    def revocato(self) -> bool:
        return "REVOCAT" in self.descrizione.upper()

    @property
    def tipo_pratica(self) -> str:
        return TipoPratica.MANUTENZIONE if self.tipo.lower().startswith("manut") else TipoPratica.FORNITURA


def _ordine(r: dict[str, str]) -> OrdineGestionale:
    commerciale = re.sub(r"\s*-\s*[\d.,\s]*$", "", _testo(r.get(C_COMMERCIALE)))
    return OrdineGestionale(
        numero=numero_ordine(r[C_NUMERO]),
        data=data_it(r.get(C_DATA)),
        padre="" if _vuoto(r.get(C_PADRE)) else numero_ordine(r[C_PADRE]),
        tipo=_testo(r.get(C_TIPO)),
        descrizione=_testo(r.get(C_DESCRIZIONE)),
        importo=importo(r.get(C_IMPORTO)),
        sponsor=_testo(r.get(C_SPONSOR)),
        cliente=_testo(r.get(C_CLIENTE)),
        commerciale=commerciale,
        inizio=data_it(r.get(C_INIZIO)),
        fine=data_it(r.get(C_FINE)),
    )


@dataclass
class Analisi:
    ordini: list[OrdineGestionale] = field(default_factory=list)
    scartati: list[tuple[str, str]] = field(default_factory=list)  # (numero, motivo)
    proposte: list[Decisione] = field(default_factory=list)
    oggi: date = field(default_factory=date.today)

    @property
    def scaduti(self) -> list[OrdineGestionale]:
        return [o for o in self.ordini if o.fine and o.fine < self.oggi]

    @property
    def interni(self) -> list[OrdineGestionale]:
        return [o for o in self.ordini if o.interno]


_SOCIETA = re.compile(r"\b(s\.?\s?p\.?\s?a|s\.?\s?r\.?\s?l|socio unico|spa|srl)\b\.?", re.I)
_PER_ENTE = re.compile(r"\bper\s+((?:ASST|ULSS|ASL|AUSL|ASP|AO|AOU|ASUR|AST|ATS|Azienda|Ospedale|Policlinico)\b[^-(),;]*)", re.I)


def analizza(righe_aperti: list[dict[str, str]], righe_storico: list[dict[str, str]] | None, clienti_pmo: list[str], oggi: date | None = None) -> Analisi:
    an = Analisi(oggi=oggi or date.today())
    visti: set[str] = set()
    for r in righe_aperti:
        o = _ordine(r)
        if not o.numero:
            an.scartati.append(("?", "numero d'ordine mancante"))
        elif o.numero in visti:
            an.scartati.append((o.numero, "numero ripetuto nel file"))
        elif o.revocato:
            an.scartati.append((o.numero, "ordine revocato"))
        elif not o.cliente:
            an.scartati.append((o.numero, "cliente mancante"))
        else:
            visti.add(o.numero)
            an.ordini.append(o)

    # 1) rinomine certe: risalendo i rinnovi nello storico, il contratto era intestato a un altro nome
    attuali = sorted({o.cliente for o in an.ordini if not o.interno})
    rinomine: dict[str, set[str]] = defaultdict(set)
    if righe_storico:
        storico = {numero_ordine(r[C_NUMERO]): r for r in righe_storico if not _vuoto(r.get(C_NUMERO))}
        for o in an.ordini:
            if o.interno:
                continue
            padre, giro = o.padre, set()
            while padre and padre in storico and padre not in giro:
                giro.add(padre)
                vecchio = _testo(storico[padre].get(C_CLIENTE))
                if vecchio and vecchio != o.cliente and not vecchio.upper().startswith("COOPERATIVA EDP LA TRACCIA"):
                    rinomine[o.cliente].add(vecchio)
                padre = "" if _vuoto(storico[padre].get(C_PADRE)) else numero_ordine(storico[padre][C_PADRE])
    for attuale, vecchi in sorted(rinomine.items()):
        for v in sorted(vecchi):
            # se i nomi non si somigliano per niente potrebbe essere un passaggio di contratto: da confermare
            certa = bool(parole_proprie(attuale) & parole_proprie(v))
            an.proposte.append(Decisione("cliente", attuale, v, "rinnovo dello stesso contratto", "si" if certa else "?"))

    # 2) sponsor ente pubblico diverso dal cliente: spesso è l'azienda che lo ha assorbito. Da confermare; le società
    #    (S.p.A., S.r.l.) sono intermediari e restano solo nei riferimenti della commessa.
    for o in an.ordini:
        if o.sponsor and o.sponsor != o.cliente and not o.interno and not _SOCIETA.search(o.sponsor) and not o.sponsor.upper().startswith("COOPERATIVA EDP LA TRACCIA"):
            an.proposte.append(Decisione("cliente", o.sponsor, o.cliente, f"sponsor dell'ordine {o.numero}", "?"))

    # 3) clienti già nel PMO (creati dalle mail) con un nome simile a quello del gestionale: da confermare
    for nome in clienti_pmo:
        if nome in attuali or nome.upper().startswith("COOPERATIVA EDP LA TRACCIA"):
            continue
        migliore = max(attuali, key=lambda a: simili(a, nome), default=None)
        if migliore and simili(migliore, nome) >= SOGLIA_SIMILI:
            an.proposte.append(Decisione("cliente", migliore, nome, "cliente già nel PMO con nome simile", "?"))
            continue
        # nome breve del PMO («ASL Vercelli») tutto contenuto nel nome lungo del gestionale («AZIENDA SANITARIA VERCELLI»)
        proprie = parole_proprie(nome)
        if proprie:
            for a in attuali:
                if proprie <= parole_proprie(a):
                    an.proposte.append(Decisione("cliente", a, nome, "cliente già nel PMO, nome breve", "?"))

    # 4) ordini intestati a La Traccia per conto di un ente scritto nella descrizione
    for o in an.interni:
        m = _PER_ENTE.search(o.descrizione)
        if m and o.tipo_pratica == TipoPratica.FORNITURA:
            an.proposte.append(Decisione("ordine", m.group(1).strip(), o.numero, "cliente finale nella descrizione", "?"))
    return an


# --- scrittura -------------------------------------------------------------------------------------------------------


@dataclass
class Esito:
    commesse_create: int = 0
    commesse_aggiornate: int = 0
    clienti_creati: int = 0
    clienti_uniti: list[tuple[str, str]] = field(default_factory=list)
    alias_aggiunti: int = 0
    ordini_cliente_cambiato: list[tuple[str, str]] = field(default_factory=list)


def _cliente(session: Session, nome: str, cache: dict[str, Cliente], esito: Esito, *, tipo: str = "sanita") -> Cliente:
    chiave = nome.strip().lower()
    if chiave in cache:
        return cache[chiave]
    cliente = session.scalar(select(Cliente).where(Cliente.nome == nome.strip()))
    if cliente is None:
        cliente = Cliente(nome=nome.strip()[:255], ragione_sociale=nome.strip()[:255], tipo=tipo)
        session.add(cliente)
        session.flush()
        esito.clienti_creati += 1
    cache[chiave] = cliente
    return cliente


def unisci_clienti(session: Session, sorgente: Cliente, destinazione: Cliente) -> None:
    """Porta commesse, offerte e referenti della sorgente nella destinazione, ne eredita domini e alias e la cancella."""
    if sorgente.id == destinazione.id:
        return
    session.execute(update(Pratica).where(Pratica.cliente_id == sorgente.id).values(cliente_id=destinazione.id))
    session.execute(update(Offerta).where(Offerta.cliente_id == sorgente.id).values(cliente_id=destinazione.id))
    email_note = {c.email.lower() for c in destinazione.contatti if c.email}
    for contatto in list(sorgente.contatti):
        sorgente.contatti.remove(contatto)  # altrimenti la cancellazione del cliente se lo porta via
        if contatto.email and contatto.email.lower() in email_note:
            session.delete(contatto)
        else:
            destinazione.contatti.append(contatto)
    destinazione.domini = list(dict.fromkeys([*(destinazione.domini or []), *(sorgente.domini or [])]))
    destinazione.alias = list(dict.fromkeys([*(destinazione.alias or []), sorgente.nome, *(sorgente.alias or [])]))
    for campo in ("partita_iva", "codice_fiscale", "indirizzo", "citta", "telefono", "email", "pec", "codice_oracle", "codice_vte"):
        if not getattr(destinazione, campo) and getattr(sorgente, campo):
            setattr(destinazione, campo, getattr(sorgente, campo))
    if destinazione.team_id is None:
        destinazione.team_id = sorgente.team_id
    session.flush()
    session.expire(destinazione, ["pratiche"])
    session.expire(sorgente, ["pratiche"])
    session.delete(sorgente)
    session.flush()


def _aggiungi_alias(cliente: Cliente, nome: str) -> bool:
    if nome.strip().lower() == cliente.nome.lower() or nome in (cliente.alias or []):
        return False
    cliente.alias = [*(cliente.alias or []), nome]
    return True


def esegui(session: Session, an: Analisi, decisioni: list[Decisione], *, team_id: int | None = None) -> Esito:
    esito = Esito()
    cache: dict[str, Cliente] = {}
    confermate = [d for d in decisioni if d.confermata]

    # unioni di clienti: la sorgente, se esiste già nel PMO, confluisce nel nome attuale; il vecchio nome resta alias
    for d in (d for d in confermate if d.tipo == "cliente"):
        dest = _cliente(session, d.nome_attuale, cache, esito)
        sorgente = session.scalar(select(Cliente).where(Cliente.nome == d.da_unire.strip()))
        if sorgente is not None and sorgente.id != dest.id:
            unisci_clienti(session, sorgente, dest)
            cache.pop(d.da_unire.strip().lower(), None)
            esito.clienti_uniti.append((d.da_unire, d.nome_attuale))
        if _aggiungi_alias(dest, d.da_unire.strip()):
            esito.alias_aggiunti += 1
    rinominati = {d.da_unire.strip().lower(): d.nome_attuale for d in confermate if d.tipo == "cliente"}
    cliente_ordine = {d.da_unire.strip(): d.nome_attuale for d in confermate if d.tipo == "ordine" and d.nome_attuale.strip()}

    esistenti = {
        (p.riferimenti or {}).get("ordine_interno"): p
        for p in session.scalars(select(Pratica).where(Pratica.origine == ORIGINE)).all()
    }
    for o in an.ordini:
        nome = cliente_ordine.get(o.numero) or o.cliente
        nome = rinominati.get(nome.lower(), nome)
        if o.numero in cliente_ordine:
            esito.ordini_cliente_cambiato.append((o.numero, nome))
        interno = o.interno and o.numero not in cliente_ordine
        cliente = _cliente(session, NOME_LA_TRACCIA if interno else nome, cache, esito, tipo="interno" if interno else "sanita")
        riferimenti = {"ordine_interno": o.numero, **({"ordine_precedente": o.padre} if o.padre else {}), **riferimenti_da_descrizione(o.descrizione)}
        if o.sponsor and o.sponsor != o.cliente:
            riferimenti["sponsor"] = o.sponsor
        note = "\n".join(
            x for x in (
                f"Importata dal gestionale: ordine {o.numero}" + (f" del {o.data:%d/%m/%Y}" if o.data else "") + ".",
                f"Commerciale: {o.commerciale}." if o.commerciale else "",
                "Ordine interno di La Traccia." if interno else "",
            ) if x
        )
        pratica = esistenti.get(o.numero)
        if pratica is not None:
            pratica.cliente = cliente
            pratica.importo_ordine = o.importo
            pratica.data_scadenza = o.fine
            pratica.riferimenti = {**(pratica.riferimenti or {}), **riferimenti}
            esito.commesse_aggiornate += 1
            continue
        pratica = svc_pratiche.crea_pratica(
            session,
            o.descrizione[:300] or f"Ordine {o.numero}",
            descrizione=o.descrizione if len(o.descrizione) > 300 else "",
            cliente=cliente,
            tipo=o.tipo_pratica,
            stato=StatoPratica.ORDINE,
            origine=ORIGINE,
            team_id=team_id,
            data_scadenza=o.fine,
            riferimenti=riferimenti,
            importo_ordine=o.importo,
            data_apertura=o.inizio or o.data,
        )
        pratica.note = note
        esito.commesse_create += 1
    session.flush()
    return esito


# --- resoconto -------------------------------------------------------------------------------------------------------


def resoconto(an: Analisi, decisioni: list[Decisione], clienti_pmo: list[str]) -> str:
    confermate = [d for d in decisioni if d.confermata]
    rinominati = {d.da_unire.strip().lower(): d.nome_attuale for d in confermate if d.tipo == "cliente"}
    cliente_ordine = {d.da_unire.strip(): d.nome_attuale for d in confermate if d.tipo == "ordine" and d.nome_attuale.strip()}
    finali: Counter[str] = Counter()
    for o in an.ordini:
        if o.interno and o.numero not in cliente_ordine:
            finali[NOME_LA_TRACCIA] += 1
        else:
            nome = cliente_ordine.get(o.numero) or o.cliente
            finali[rinominati.get(nome.lower(), nome)] += 1
    noti = {n.lower() for n in clienti_pmo}
    nuovi = [n for n in finali if n.lower() not in noti]
    tipi = Counter(o.tipo_pratica for o in an.ordini)
    dubbie = [d for d in decisioni if d.conferma.strip() == "?"]
    r = [
        f"Ordini letti: {len(an.ordini) + len(an.scartati)}  →  commesse da creare: {len(an.ordini)} "
        f"({tipi[TipoPratica.MANUTENZIONE]} manutenzioni, {tipi[TipoPratica.FORNITURA]} forniture)",
        f"  senza importo: {sum(o.importo is None for o in an.ordini)}; senza data fine: {sum(o.fine is None for o in an.ordini)}; "
        f"data fine già passata: {len(an.scaduti)}; interni La Traccia: {len(an.interni)}",
        f"Clienti: {len(finali)} (nuovi da creare: {len(nuovi)}, già nel PMO: {len(finali) - len(nuovi)})",
        f"Unioni confermate: {sum(d.tipo == 'cliente' for d in confermate)} clienti, {len(cliente_ordine)} ordini con cliente indicato",
        f"Decisioni ancora da prendere («?»): {len(dubbie)}",
    ]
    if an.scartati:
        r.append("Scartati:")
        r += [f"  {n}: {m}" for n, m in an.scartati]
    if dubbie:
        r.append("Da decidere nel file:")
        r += [f"  [{d.tipo}] {d.da_unire}  →  {d.nome_attuale or '(indicare il cliente)'}   ({d.motivo})" for d in dubbie]
    return "\n".join(r)

"""Clienti: confronto dei nomi, possibili doppioni, unione di due clienti, domini email imparati dalle mail.

I nomi degli enti sanitari cambiano (accorpamenti, nuove sigle) e arrivano scritti in modi diversi dal gestionale,
dalle mail e dal seed: qui si riconoscono quelli che sono probabilmente lo stesso ente, e si uniscono portando con sé
commesse, offerte, referenti, domini e alias.

I domini email dei clienti si imparano dalle mail collegate con certezza a una commessa: ogni collegamento è
un'osservazione (dominio → cliente); il dominio diventa una proposta da confermare. Un dominio visto su clienti diversi
è di un partner o di un fornitore che scrive per più enti, e non si propone.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from pmo.db.base import utcnow
from pmo.db.models import Cliente, DominioOsservato, Messaggio, Offerta, Pratica, User
from pmo.ingest.filters import dominio as dominio_di

# --- nomi --------------------------------------------------------------------------------------------------------------

_SIGLE = {
    "azienda": "az", "aziende": "az", "azienza": "az", "ospedaliera": "osp", "ospedaliero": "osp", "sanitaria": "san",
    "sanitario": "san", "universitaria": "univ", "universitario": "univ", "provinciale": "prov", "locale": "loc",
    "unita": "u", "territoriale": "terr",
}
_VUOTE = {"s", "p", "a", "r", "l", "srl", "spa", "di", "della", "del", "dei", "delle", "de", "e", "la", "il", "lo", "per"}
_GENERICHE = {
    "az", "osp", "san", "loc", "prov", "u", "terr", "univ", "asl", "usl", "ausl", "ulss", "asp", "asst", "ao",
    "aou", "ats", "ast", "asm", "n", "nr", "ss", "l", "socio", "regionale", "salute", "ospedale", "presidio", "policlinico",
    "non", "piu", "uso", "utilizzare", "assistenza", "tutela", "unico", "sistema", "servizio", "dipartimento",
    "citta", "irccs", "fondazione", "benefit", "societa", "hospital", "clinica", "casa", "cura",
}


def chiave_nome(nome: str) -> str:
    s = unicodedata.normalize("NFKD", (nome or "").replace("�", "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(_SIGLE.get(w, w) for w in s.split() if w not in _VUOTE)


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


# --- possibili doppioni ------------------------------------------------------------------------------------------------

SOGLIA_DOPPIONE = 0.86


@dataclass
class Doppione:
    a: Cliente
    b: Cliente
    motivo: str
    forza: int  # 3 stessa partita IVA, 2 stesso dominio, 1 nome

    @property
    def chiave(self) -> tuple[int, int]:
        return (min(self.a.id, self.b.id), max(self.a.id, self.b.id))


# Il tipo di ente: un'azienda ospedaliera e l'azienda sanitaria territoriale della stessa città sono enti diversi.
_OSPEDALIERE = {"osp", "ao", "aou", "aoup", "univ", "policlinico", "ospedale", "irccs", "fondazione", "presidio"}
_TERRITORIALI = {"asl", "usl", "ausl", "ulss", "asp", "asm", "loc", "prov", "terr", "ats", "ast", "asst"}


def _tipo_ente(nome: str) -> str | None:
    parole = set(chiave_nome(nome).split())
    if parole & _OSPEDALIERE and not parole & _TERRITORIALI:
        return "ospedaliera"
    if parole & _TERRITORIALI and not parole & _OSPEDALIERE:
        return "territoriale"
    return None


def _stesso_nome(n: str, m: str) -> str | None:
    """Perché due nomi sembrano lo stesso ente, oppure None."""
    pn, pm = parole_proprie(n), parole_proprie(m)
    if set(re.findall(r"\d+", chiave_nome(n))) != set(re.findall(r"\d+", chiave_nome(m))):
        return None  # ASL Roma 2 / Roma 4
    if pn and pm and not pn & pm:
        return None  # nessuna parola propria in comune (Catania / Catanzaro)
    tn, tm = _tipo_ente(n), _tipo_ente(m)
    if tn and tm and tn != tm:
        return None  # AO Parma / AUSL Parma
    if simili(n, m) >= SOGLIA_DOPPIONE:
        return "nome quasi uguale"
    piccolo, grande = (pn, pm) if len(pn) <= len(pm) else (pm, pn)
    if piccolo and piccolo <= grande and len(grande - piccolo) == 0:
        return "stesse parole nel nome" if pn == pm else "un nome contiene l'altro"
    return None


def _nomi(c: Cliente) -> list[str]:
    return [c.nome, *(c.alias or [])]


def doppioni_di(cliente: Cliente, altri: list[Cliente]) -> list[Doppione]:
    trovati: dict[int, Doppione] = {}
    piva = (cliente.partita_iva or "").strip().upper().removeprefix("IT")
    domini = {d.lower() for d in cliente.domini or []}
    for o in altri:
        if o.id == cliente.id or not o.attivo or (cliente.tipo == "interno") != (o.tipo == "interno"):
            continue
        motivo, forza = None, 0
        if piva and piva == (o.partita_iva or "").strip().upper().removeprefix("IT"):
            motivo, forza = f"stessa partita IVA {piva}", 3
        elif domini & {d.lower() for d in o.domini or []}:
            motivo, forza = f"stesso dominio email {sorted(domini & {d.lower() for d in o.domini or []})[0]}", 2
        else:
            for n in _nomi(cliente):
                for m in _nomi(o):
                    motivo = _stesso_nome(n, m)
                    if motivo:
                        forza = 1
                        break
                if motivo:
                    break
        if motivo:
            trovati[o.id] = Doppione(cliente, o, motivo, forza)
    return sorted(trovati.values(), key=lambda d: (-d.forza, d.b.nome.lower()))


def possibili_doppioni(session: Session, limite: int = 50) -> list[Doppione]:
    clienti = list(session.scalars(select(Cliente).where(Cliente.attivo.is_(True)).order_by(Cliente.nome)).all())
    visti: set[tuple[int, int]] = set()
    out: list[Doppione] = []
    for c in clienti:
        for d in doppioni_di(c, clienti):
            if d.chiave not in visti:
                visti.add(d.chiave)
                out.append(d)
    out.sort(key=lambda d: (-d.forza, d.a.nome.lower()))
    return out[:limite]


# --- unione ------------------------------------------------------------------------------------------------------------

CAMPI_DA_COMPLETARE = (
    "ragione_sociale", "partita_iva", "codice_fiscale", "indirizzo", "citta", "telefono", "email", "pec", "codice_oracle",
    "codice_vte", "codice_sdi",
)


def unisci_clienti(session: Session, sorgente: Cliente, destinazione: Cliente, utente: User | None = None) -> None:
    """Porta commesse, offerte, referenti e domini osservati della sorgente nella destinazione, ne eredita domini, alias
    e dati mancanti e la cancella. Il nome della sorgente resta come alias, così le mail che lo usano la ritrovano."""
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
    # domini osservati: si sommano a quelli della destinazione
    for oss in session.scalars(select(DominioOsservato).where(DominioOsservato.cliente_id == sorgente.id)).all():
        gemello = session.scalar(
            select(DominioOsservato).where(DominioOsservato.cliente_id == destinazione.id, DominioOsservato.dominio == oss.dominio)
        )
        if gemello is None:
            oss.cliente_id = destinazione.id
        else:
            gemello.conteggio += oss.conteggio
            if oss.stato == "confermato" or gemello.stato == "confermato":
                gemello.stato = "confermato"
            session.delete(oss)
    destinazione.domini = list(dict.fromkeys([*(destinazione.domini or []), *(sorgente.domini or [])]))
    destinazione.alias = [
        a for a in dict.fromkeys([*(destinazione.alias or []), sorgente.nome, *(sorgente.alias or [])]) if a.lower() != destinazione.nome.lower()
    ]
    for campo in CAMPI_DA_COMPLETARE:
        if hasattr(destinazione, campo) and not getattr(destinazione, campo) and getattr(sorgente, campo, None):
            setattr(destinazione, campo, getattr(sorgente, campo))
    if destinazione.team_id is None:
        destinazione.team_id = sorgente.team_id
    chi = f" da {utente.nome or utente.email}" if utente is not None else ""
    nota = f"{date.today():%d/%m/%Y}: unito il cliente «{sorgente.nome}»{chi}."
    destinazione.note = f"{destinazione.note}\n{nota}".strip() if destinazione.note else nota
    session.flush()
    session.expire(destinazione, ["pratiche"])
    session.expire(sorgente, ["pratiche"])
    session.delete(sorgente)
    session.flush()


# --- domini imparati dalle mail ----------------------------------------------------------------------------------------

DOMINI_GENERICI = {
    "gmail.com", "googlemail.com", "libero.it", "hotmail.com", "hotmail.it", "outlook.com", "outlook.it", "live.com", "live.it",
    "yahoo.com", "yahoo.it", "icloud.com", "me.com", "alice.it", "tin.it", "virgilio.it", "tiscali.it", "fastwebnet.it",
    "email.it", "inwind.it", "aruba.it", "pec.it", "legalmail.it", "postecert.it", "arubapec.it", "pec.aruba.it",
    "cert.legalmail.it", "google.com", "microsoft.com", "teams.microsoft.com", "zoom.us",
}


def _dominio_cliente(session: Session, dominio: str) -> bool:
    """True se il dominio (o un suo dominio padre) è già di un cliente."""
    for (domini,) in session.execute(select(Cliente.domini)).all():
        for d in domini or []:
            d = d.lower()
            if dominio == d or dominio.endswith("." + d):
                return True
    return False


def _generico(dominio: str) -> bool:
    return dominio in DOMINI_GENERICI or dominio.startswith("pec.") or ".pec." in dominio or dominio.endswith(".pec.it")


def osserva_dominio(session: Session, messaggio: Messaggio, cliente: Cliente | None, domini_interni: list[str]) -> str | None:
    """Annota il dominio esterno di una mail collegata con certezza a una commessa del cliente. Restituisce il dominio
    annotato (None se non ce n'è uno utile)."""
    if cliente is None or cliente.tipo == "interno":
        return None
    indirizzi = list(messaggio.to_emails or []) + list(messaggio.cc_emails or []) if messaggio.inviato_da_noi else [messaggio.from_email]
    for email in indirizzi:
        dom = dominio_di(email)
        if not dom or any(dom == d or dom.endswith("." + d) for d in domini_interni) or _generico(dom):
            continue
        if _dominio_cliente(session, dom):
            return None
        oss = session.scalar(select(DominioOsservato).where(DominioOsservato.dominio == dom, DominioOsservato.cliente_id == cliente.id))
        if oss is None:
            oss = DominioOsservato(dominio=dom, cliente_id=cliente.id, conteggio=0, stato="proposto")
            session.add(oss)
        oss.conteggio += 1
        oss.ultimo_at = utcnow()
        session.flush()
        return dom
    return None


@dataclass
class DominioProposto:
    osservazione: DominioOsservato
    altri_clienti: int  # >0: lo stesso dominio è stato visto anche su altri clienti (probabile partner)


def domini_proposti(session: Session, cliente_id: int | None = None) -> list[DominioProposto]:
    """Le osservazioni ancora da decidere; quelle di un dominio visto su più clienti sono segnalate, non proposte."""
    tutte = session.scalars(select(DominioOsservato).where(DominioOsservato.stato == "proposto")).all()
    per_dominio: dict[str, set[int]] = {}
    for o in session.scalars(select(DominioOsservato).where(DominioOsservato.stato != "scartato")).all():
        per_dominio.setdefault(o.dominio, set()).add(o.cliente_id)
    out = [
        DominioProposto(o, len(per_dominio.get(o.dominio, set()) - {o.cliente_id}))
        for o in tutte
        if (cliente_id is None or o.cliente_id == cliente_id) and not _dominio_cliente(session, o.dominio)
    ]
    out.sort(key=lambda p: (p.altri_clienti > 0, -p.osservazione.conteggio, p.osservazione.dominio))
    return out


def conferma_dominio(session: Session, oss: DominioOsservato) -> None:
    cliente = session.get(Cliente, oss.cliente_id)
    if cliente is not None and oss.dominio not in (cliente.domini or []):
        cliente.domini = [*(cliente.domini or []), oss.dominio]
    oss.stato = "confermato"
    # lo stesso dominio proposto per altri clienti non ha più senso
    session.execute(
        update(DominioOsservato)
        .where(DominioOsservato.dominio == oss.dominio, DominioOsservato.id != oss.id, DominioOsservato.stato == "proposto")
        .values(stato="scartato")
    )
    session.flush()


def scarta_dominio(session: Session, oss: DominioOsservato) -> None:
    oss.stato = "scartato"
    session.flush()



# --- anagrafica letta da offerte e ordini ------------------------------------------------------------------------------

ETICHETTE_ANAGRAFICA = {
    "ragione_sociale": "ragione sociale", "partita_iva": "partita IVA", "codice_fiscale": "codice fiscale",
    "indirizzo": "indirizzo", "citta": "città", "pec": "PEC", "email": "email", "codice_sdi": "codice SDI",
}


def _normalizza(campo: str, valore: str) -> str:
    v = " ".join(str(valore or "").split())
    if campo == "partita_iva":
        v = re.sub(r"[^0-9]", "", v.upper().removeprefix("IT"))
        return v if len(v) == 11 else ""
    if campo == "codice_fiscale":
        v = re.sub(r"[^0-9A-Z]", "", v.upper())
        return v if len(v) in (11, 16) else ""
    if campo == "codice_sdi":
        v = re.sub(r"[^0-9A-Z]", "", v.upper())
        return v if len(v) in (6, 7) else ""
    if campo in ("pec", "email"):
        v = v.lower()
        return v if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", v) else ""
    return v[:255]


def completa_anagrafica(session: Session, cliente: Cliente | None, dati: dict | None) -> list[str]:
    """Riempie i campi vuoti del cliente con i dati letti da un'offerta o da un ordine; non sovrascrive niente.
    Restituisce gli avvisi: valori diversi da quelli già presenti, partita IVA di un altro cliente."""
    if cliente is None or not dati or cliente.tipo == "interno":
        return []
    if "traccia" in str(dati.get("ragione_sociale") or "").lower():
        return ["Nel documento i dati del cliente sono quelli di La Traccia: anagrafica non aggiornata."]
    avvisi: list[str] = []
    compilati: list[str] = []
    for campo, etichetta in ETICHETTE_ANAGRAFICA.items():
        letto = _normalizza(campo, dati.get(campo) or "")
        if not letto:
            continue
        attuale = (getattr(cliente, campo) or "").strip()
        if not attuale:
            setattr(cliente, campo, letto)
            compilati.append(etichetta)
        elif _normalizza(campo, attuale).lower() != letto.lower() and campo in ("partita_iva", "codice_fiscale", "pec", "codice_sdi"):
            avvisi.append(f"Cliente «{cliente.nome}»: {etichetta} nel documento {letto}, in anagrafica {attuale}.")
    piva = _normalizza("partita_iva", dati.get("partita_iva") or "")
    if piva:
        altro = session.scalar(select(Cliente).where(Cliente.partita_iva == piva, Cliente.id != cliente.id))
        if altro is not None:
            avvisi.append(f"La partita IVA {piva} è anche del cliente «{altro.nome}»: forse sono lo stesso ente (vedi Clienti, possibili doppioni).")
    if compilati:
        nota = f"{date.today():%d/%m/%Y}: dal documento letto aggiunti {', '.join(compilati)}."
        cliente.note = f"{cliente.note}\n{nota}".strip() if cliente.note else nota
        session.flush()
    return avvisi

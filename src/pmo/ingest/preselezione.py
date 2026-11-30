"""Preselezione delle commesse candidate per una mail o un documento, prima di chiamare Claude.

Con centinaia di commesse aperte (gli ordini del gestionale) non si possono mandare tutte al classificatore: per
ogni thread si scelgono le poche che contano.

1. riferimenti citati nel testo: numero d'ordine interno o precedente, CIG, numero di procedura MEPA (RDO, ODA),
   delibera o determina, numero d'ordine del cliente. Un riferimento «forte» che porta a una sola commessa basta a
   collegare la mail senza chiedere a Claude a quale commessa appartiene (Claude la legge comunque per gli eventi);
2. le commesse del cliente riconosciuto dagli indirizzi (referenti e domini);
3. le commesse dei clienti nominati nel testo (nome o alias, anche i nomi vecchi del gestionale);
4. per riempire, le commesse con attività più recente (le proposte nate dalle mail, di solito).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from pmo.db.models import Cliente, Pratica

# Le candidate si pagano a ogni thread (non sono in cache): poche e pertinenti. L'elenco breve di tutte le commesse
# aperte sta comunque nel catalogo in cache, quindi una commessa fuori da qui resta collegabile.
MAX_CANDIDATE = 25
MAX_RECENTI = 5
MAX_SIMILI = 5
MAX_TESTO = 60_000

_ANNO_NUM = re.compile(r"^(\d{4})\s*/\s*(\d{1,5})$")
_NUMERO_ATTO = re.compile(r"(?:n\.?|nr\.?|n°)?\s*([\w/.-]*\d[\w/.-]*)(?:\s+del\s+(\d{1,2}/\d{1,2}/\d{2,4}))?", re.I)
_PAROLE_ATTO = r"(?:delib\w*|determ\w*|det\.|del\.|provvedimento)"
_CIFRE_LUNGHE = re.compile(r"\d{5,}")


@dataclass
class Corrispondenza:
    pratica: Pratica
    motivo: str  # «ordine 2026/752», «CIG B1234567CD», ...
    forte: bool


@dataclass
class Candidate:
    pratiche: list[Pratica] = field(default_factory=list)
    motivi: dict[int, list[str]] = field(default_factory=dict)
    univoca: Corrispondenza | None = None  # riferimento forte che porta a una sola commessa
    clienti: list[Cliente] = field(default_factory=list)

    def aggiungi(self, pratica: Pratica, motivo: str | None = None) -> None:
        if pratica.id not in self.motivi:
            self.pratiche.append(pratica)
            self.motivi[pratica.id] = []
        if motivo and motivo not in self.motivi[pratica.id]:
            self.motivi[pratica.id].append(motivo)


@dataclass
class _Regola:
    rx: re.Pattern[str]
    pratica: Pratica
    motivo: str
    forte: bool


def _regole_riferimento(pratica: Pratica) -> list[_Regola]:
    regole: list[_Regola] = []
    for chiave, valore in (pratica.riferimenti or {}).items():
        for v in str(valore or "").split(";"):
            v = v.strip()
            if not v:
                continue
            if chiave in ("ordine_interno", "ordine_precedente"):
                m = _ANNO_NUM.match(v)
                if not m:
                    continue
                anno, num = m.groups()
                # «ordine 2026/752», «ord. n. 752/2026»: forte se accanto c'è la parola ordine; altrimenti solo indizio
                vicino = rf"ord(?:ine)?\.?\s*(?:n\.?|nr\.?|n°)?\s*(?:{anno}\s*/\s*{num}|{num}\s*/\s*{anno})\b"
                regole.append(_Regola(re.compile(vicino, re.I), pratica, f"ordine {v}", True))
                regole.append(_Regola(re.compile(rf"\b(?:{anno}\s*/\s*{num}|{num}\s*/\s*{anno})\b"), pratica, f"ordine {v}", False))
            elif chiave == "cig" and re.fullmatch(r"[A-Z0-9]{10}", v, re.I):
                regole.append(_Regola(re.compile(rf"\b{re.escape(v)}\b", re.I), pratica, f"CIG {v}", True))
            elif chiave in ("numero_procedura", "numero_ordine", "numero_contratto", "protocollo"):
                for cifre in _CIFRE_LUNGHE.findall(v):
                    forte = chiave in ("numero_procedura", "numero_ordine")
                    regole.append(_Regola(re.compile(rf"(?<![\d/]){cifre}(?![\d/])"), pratica, f"{chiave.replace('_', ' ')} {cifre}", forte))
            elif chiave == "atto":
                m = _NUMERO_ATTO.search(re.sub(rf"^\s*{_PAROLE_ATTO}\s*", "", v, flags=re.I))
                if not m or not re.search(r"\d", m.group(1)):
                    continue
                numero, data = m.group(1).strip("./-"), m.group(2)
                regole.append(_Regola(re.compile(rf"{_PAROLE_ATTO}[^\n]{{0,25}}?(?<![\w/]){re.escape(numero)}(?![\w/])", re.I), pratica, f"atto {numero}", False))
                if data:
                    regole.append(_Regola(
                        re.compile(rf"{_PAROLE_ATTO}[^\n]{{0,25}}?(?<![\w/]){re.escape(numero)}(?![\w/])[^\n]{{0,15}}{re.escape(data)}", re.I),
                        pratica, f"atto {numero} del {data}", True,
                    ))
    return regole


class Preselettore:
    """Costruito una volta per giro dal catalogo; `candidate()` per ogni thread o gruppo di documenti."""

    def __init__(self, pratiche: list[Pratica], clienti: list[Cliente], *, cliente_per_indirizzo, e_interno) -> None:  # noqa: ANN001
        self.pratiche = pratiche
        self.cliente_per_indirizzo = cliente_per_indirizzo
        self.e_interno = e_interno
        self.regole = [r for p in pratiche for r in _regole_riferimento(p)]
        self.per_cliente: dict[int, list[Pratica]] = {}
        for p in pratiche:
            if p.cliente_id is not None:
                self.per_cliente.setdefault(p.cliente_id, []).append(p)
        # nomi e alias dei clienti esterni, i più lunghi prima (un nome corto non deve vincere su uno più preciso)
        nomi: list[tuple[str, Cliente]] = []
        for c in clienti:
            if c.tipo == "interno":
                continue
            for n in [c.nome, *(c.alias or [])]:
                n = (n or "").strip()
                if len(n) >= 6:
                    nomi.append((n, c))
        nomi.sort(key=lambda x: -len(x[0]))
        self.nomi = [(re.compile(rf"(?<!\w){re.escape(n)}(?!\w)", re.I), c) for n, c in nomi]
        self._parole_titoli: dict[int, set[str]] | None = None
        self._peso: dict[str, float] = {}

    def simili_per_titolo(self, testo: str, quante: int = MAX_SIMILI) -> list[tuple[Pratica, float]]:
        """Commesse con parole del titolo poco comuni che compaiono nel testo (pesate: più è rara, più conta)."""
        if self._parole_titoli is None:
            self._parole_titoli = {p.id: _parole(p.titolo) for p in self.pratiche}
            frequenza: dict[str, int] = {}
            for parole in self._parole_titoli.values():
                for w in parole:
                    frequenza[w] = frequenza.get(w, 0) + 1
            n = max(1, len(self.pratiche))
            self._peso = {w: math.log((n + 1) / f) for w, f in frequenza.items()}
        nel_testo = _parole(testo)
        punteggi = []
        for p in self.pratiche:
            comuni = self._parole_titoli[p.id] & nel_testo
            punteggio = sum(self._peso.get(w, 0) for w in comuni)
            if len(comuni) >= 2 or punteggio >= 3:
                punteggi.append((p, punteggio))
        punteggi.sort(key=lambda x: -x[1])
        return punteggi[:quante]

    def corrispondenze(self, testo: str) -> list[Corrispondenza]:
        testo = testo[:MAX_TESTO]
        trovate: dict[tuple[int, str], Corrispondenza] = {}
        for r in self.regole:
            if r.rx.search(testo):
                chiave = (r.pratica.id, r.motivo)
                if chiave not in trovate or r.forte:
                    trovate[chiave] = Corrispondenza(r.pratica, r.motivo, r.forte)
        return list(trovate.values())

    def candidate(self, testo: str, indirizzi: Iterable[str], *, limite: int = MAX_CANDIDATE) -> Candidate:
        c = Candidate()
        corrispondenze = self.corrispondenze(testo)
        forti = {x.pratica.id: x for x in corrispondenze if x.forte}
        if len(forti) == 1:
            c.univoca = next(iter(forti.values()))
        for x in sorted(corrispondenze, key=lambda x: not x.forte):
            c.aggiungi(x.pratica, x.motivo)

        clienti: list[Cliente] = []
        for email in indirizzi:
            if email and not self.e_interno(email):
                cliente = self.cliente_per_indirizzo(email)
                if cliente is not None and cliente not in clienti:
                    clienti.append(cliente)
        for rx, cliente in self.nomi:
            if cliente not in clienti and rx.search(testo[:MAX_TESTO]):
                clienti.append(cliente)
        c.clienti = clienti
        for cliente in clienti:
            for p in sorted(self.per_cliente.get(cliente.id, []), key=_ordine_pratica):
                if len(c.pratiche) >= limite:
                    break
                c.aggiungi(p, "stesso cliente")

        # parole rare in comune tra il testo (l'inizio: oggetto e prime righe) e il titolo delle commesse
        for p, _ in self.simili_per_titolo(testo[:3000]):
            if len(c.pratiche) >= limite:
                break
            c.aggiungi(p, "titolo simile")

        recenti = 0
        for p in sorted(self.pratiche, key=lambda p: (p.ultimo_evento_at is None, -(p.ultimo_evento_at.timestamp() if p.ultimo_evento_at else 0))):
            if len(c.pratiche) >= limite or recenti >= MAX_RECENTI:
                break
            if p.ultimo_evento_at is None or p.id in c.motivi:
                continue
            c.aggiungi(p, "attività recente")
            recenti += 1
        return c


_VUOTE = {
    "della", "delle", "dello", "degli", "dalla", "nella", "nelle", "sulla", "presso", "relativo", "relativa", "fornitura",
    "manutenzione", "servizio", "servizi", "sistema", "software", "azienda", "sanitaria", "ospedaliera", "progetto",
    "attivita", "attività", "anno", "anni", "ordine", "offerta", "richiesta", "integrazione", "gestione", "cartella",
    "clinica", "assistenza", "licenza", "licenze", "modulo", "invio", "oggetto", "inoltro",
}


def _parole(testo: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ù0-9]{5,}", (testo or "").lower()) if w not in _VUOTE and not w.isdigit()}


def _ordine_pratica(p: Pratica) -> tuple:
    # prima le confermate con attività recente, poi per priorità e data di inizio
    return (
        p.stato_verifica != "confermato",
        p.ultimo_evento_at is None,
        -(p.ultimo_evento_at.timestamp() if p.ultimo_evento_at else 0),
        p.priorita or "p9",
        -(p.data_apertura.toordinal() if p.data_apertura else 0),
    )

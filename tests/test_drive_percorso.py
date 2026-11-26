"""Cartella monitorata indicata con il percorso del disco di Drive per desktop (G:\\Drive condivisi\\...)."""

from __future__ import annotations

import re

import pytest

from pmo.connectors.drive import FOLDER_MIME, DriveClient, PercorsoNonTrovato, parti_percorso


def test_parti_percorso():
    assert parti_percorso(r"G:\Drive condivisi\Sanita\Archivio commesse\OFFERTE\.") == ("condivisi", ["Sanita", "Archivio commesse", "OFFERTE"])
    assert parti_percorso(r'"H:\Il mio Drive\Lavoro\"') == ("mio", ["Lavoro"])
    assert parti_percorso("G:/Shared drives/Sanita") == ("condivisi", ["Sanita"])
    assert parti_percorso("https://drive.google.com/drive/folders/abcdefghijkl") is None
    assert parti_percorso(r"C:\Documenti\offerte") is None


class _Richiesta:
    def __init__(self, risposta):
        self.risposta = risposta

    def execute(self):
        return self.risposta


class _Servizio:
    """Un Drive finto: un Drive condiviso «Sanita» con Archivio commesse/OFFERTE, l'Altro con l'apostrofo."""

    drive = {"id": "drv1", "name": "Sanita"}
    cartelle = {("drv1", "Archivio commesse"): "c1", ("c1", "OFFERTE"): "c2", ("root", "Dell'ente"): "c3"}

    def drives(self):
        return self

    def files(self):
        return self

    def list(self, q, **_):
        if "in parents" not in q:
            nome = re.search(r"name = '(.*)'", q).group(1)
            return _Richiesta({"drives": [self.drive] if nome == self.drive["name"] else []})
        assert f"mimeType = '{FOLDER_MIME}'" in q
        padre, nome = re.search(r"'([^']+)' in parents and name = '((?:[^'\\]|\\.)*)'", q).groups()
        trovato = self.cartelle.get((padre, nome.replace("\\'", "'")))
        return _Richiesta({"files": [{"id": trovato, "name": nome}] if trovato else []})


@pytest.fixture
def drive():
    client = DriveClient.__new__(DriveClient)
    client.service = _Servizio()
    return client


def test_cartella_da_percorso(drive):
    assert drive.cartella_da_percorso(r"G:\Drive condivisi\Sanita\Archivio commesse\OFFERTE\.") == "c2"
    assert drive.cartella_da_percorso(r"G:\Il mio Drive\Dell'ente") == "c3"
    assert drive.cartella_da_percorso("https://drive.google.com/drive/folders/abcdefghijkl") is None


def test_percorso_inesistente(drive):
    with pytest.raises(PercorsoNonTrovato, match="«Vendite» non trovato"):
        drive.cartella_da_percorso(r"G:\Drive condivisi\Vendite\Ordini")
    with pytest.raises(PercorsoNonTrovato, match="«ORDINI» non trovata in «Archivio commesse»"):
        drive.cartella_da_percorso(r"G:\Drive condivisi\Sanita\Archivio commesse\ORDINI")

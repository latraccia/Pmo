# Architettura

## Obiettivo

Dare una visione unica di ogni pratica (stima → offerta → ordine → specifiche → sviluppo → consegna → fatturazione) ricostruendola da mail e documenti, con un identificativo condiviso, una cronologia verificabile e solleciti automatici. Prima fase: caselle personali e Drive delle persone del team. Fasi successive: casella di reparto, SIA, VTE.

## Componenti

```
Gmail / Drive (per casella)        Claude (structured outputs)
        │                                   ▲
        ▼                                   │
 connectors/ ──► ingest/gmail_sync ──► ingest/classifier ──► ingest/linker ──► pratiche / eventi
                 ingest/drive_sync        (catalogo cacheato)                       │
                                                                                    ▼
                                                             rules/engine ──► solleciti ──► digest
                                                                                    │
                                                                   web/ (FastAPI + Jinja)  cli.py  scheduler.py
```

- **connectors/google_oauth.py** – due flussi OAuth con lo stesso client: login (OpenID) e collegamento casella (`gmail.readonly`, `drive.readonly`, opzionale `gmail.send`, `access_type=offline`). Il refresh token è cifrato con Fernet.
- **connectors/gmail.py** – ricerca per finestra (`after:` + esclusioni), lettura incrementale con `history.list` (ripiego sulla finestra se il history id è scaduto), lettura in batch, parsing MIME (testo, HTML→testo, allegati), invio.
- **connectors/drive.py** – visita in ampiezza delle cartelle monitorate, estratto testuale (export dei formati Google, PDF/DOCX scaricati e letti con pypdf/python-docx).
- **ingest/filters.py** – pulizia (citazioni rimosse, inoltri mantenuti) e filtri anti-rumore configurabili: categorie Gmail, mittenti automatici, newsletter (`List-Unsubscribe` da domini esterni), oggetti da e-commerce e corrieri. Un tag pratica nell'oggetto vince sempre.
- **ingest/catalogo.py** – il contesto dato al modello: clienti (con alias e domini), applicazioni, team, pratiche aperte (fino a 200, le più attive).
- **ingest/classifier.py** – `client.beta.messages.parse` con schema Pydantic (`RisultatoThread`, `RisultatoDocumenti`), `output_config.effort`, prompt caching sui due blocchi di sistema (istruzioni e catalogo), fallback server-side in caso di rifiuto, gestione di `stop_reason` e degli errori API. `ClassificatoreNullo` quando `PMO_AI_ENABLED=false`.
- **ingest/linker.py** – applica i risultati: collegamento (esistente/nuova/nessuno), creazione di pratiche proposte (con deduplica per titolo), eventi idempotenti per chiave `email:<account>:<id>:<tipo>`, soglie di confidenza.
- **services/pratiche.py** – dominio: codici progressivi per anno, creazione, eventi, avanzamento di stato (solo in avanti, mai per eventi proposti), aggiornamento importi e scadenze, conferma/rifiuto, unione di doppioni.
- **rules/engine.py** – valuta le regole su ogni pratica confermata; i solleciti hanno chiave `<pratica>:<regola>`: aggiornati se persistono, risolti dal sistema se cessano, riaperti se ricompaiono, silenziabili con snooze.
- **services/ordini.py**, **services/verifica_ordini.py** – offerte con revisioni, ordini a righe, residui e importi della commessa; verifica dell'ordine contro l'offerta con regole fisse e deroghe (dettagli in [regole.md](regole.md#verifica-dellordine-contro-lofferta)).
- **services/digest.py** – notifica email: riepilogo giornaliero via Gmail API (se una casella ha lo scope di invio) o SMTP, all'indirizzo di ogni utente attivo con la notifica attiva; una mail per utente, filtrata secondo il suo ruolo e i suoi team.
- **services/sync.py** – orchestrazione con lock per casella; usata da CLI, scheduler e pulsante "Sincronizza ora".
- **web/** – interfaccia server-side in italiano: cruscotto, pratiche (elenco, dettaglio con cronologia e fonti, scheda), solleciti, coda di revisione, caselle e cartelle, clienti, impostazioni (regole, filtri, applicazioni, listino, utenti con la notifica email, team).

## Modello dati

**Nomi.** Come nel gestionale, nell'interfaccia, nei CSV e nelle istruzioni a Claude l'**applicazione** è la macro area (Gepadial, Lurto, Integrazioni…) e il **prodotto** è la voce del listino (un modulo dell'applicazione, o l'applicazione stessa se non ha moduli). Nel codice e nel database i nomi sono rimasti quelli di prima: la tabella `prodotti` (classe `Prodotto`) contiene le **applicazioni**, la tabella `articoli` (classe `Articolo`) i **prodotti** del listino. Si potranno allineare al passaggio a PostgreSQL.

| Tabella | Contenuto |
|---|---|
| `users` | persone abilitate: un ruolo ciascuna (vedi sotto), notifica email sì/no (`riceve_digest`) |
| `teams`, `team_membri` | gruppi di lavoro; un utente può stare in più team |
| `accounts` | caselle collegate: token cifrato, scope, filtro Gmail, segnalibri (`gmail_history_id`, date di sync), `team_id` per le caselle di team |
| `watched_folders` | cartelle Drive monitorate per casella |
| `clienti`, `prodotti` | anagrafiche con alias e domini email (migliorano la classificazione); i clienti hanno anche ragione sociale, P.IVA, codici Oracle e VTE e un team di riferimento |
| `contatti_cliente` | referenti di un cliente; il loro indirizzo aiuta a riconoscere le mail del cliente |
| `pratiche` | codice, titolo, cliente, applicazione (`prodotto_id`), team, responsabile e sostituto, stato e `stato_dal`, importi (stima/offerta/ordine/fatturato), scadenza, riferimenti JSON (numero ordine, CIG, protocollo, id SIA/VTE…), `stato_verifica` (confermata/proposta), origine |
| `articoli` | listino di vendita, cioè i prodotti: codice univoco, descrizione, applicazione (`prodotto_id`), unità, prezzo di listino, IVA, attivo. Le righe di offerte e ordini possono indicare il prodotto (`articolo_id`) e ne copiano i dati |
| `offerte`, `revisioni_offerta`, `righe_offerta` | offerte della commessa, ciascuna con il suo cliente (obbligatorio), con le revisioni (bozza, inviata, accettata, rifiutata, superata), le condizioni e le righe (modulo, quantità, prezzo, sconto, IVA; importo netto calcolato) |
| `ordini`, `righe_ordine` | ordini della commessa con le righe; conformità all'offerta (esito della verifica in JSON), parziale, deroga (motivo, autore, data), avanzamento, attesa (chi aspetta chi e perché), chiave di idempotenza per gli ordini nati dagli eventi |
| `estrazioni` | letture delle righe da un documento con Claude: fonte (mail, Drive, protocollo), mail o documento d'origine, ordine o revisione d'offerta di destinazione, stato (in attesa, fatta, non riletta, errore), tentativi, file letti con hash sha256, risultato (testata, righe, avvisi), modello e token. È insieme la coda e il registro: le righe lette ne portano l'`estrazione_id` |
| `archivio_file` | file nell'archivio della commessa sul Drive condiviso: categoria (specifiche, verbali, altro), provenienza (cliente, nostro), fonte (mail con l'allegato, Drive, caricato), evento d'origine, nome, hash sha256 e MD5, percorso sul disco, stato (da archiviare, archiviato, doppione, errore), tentativi, link Drive. È insieme la coda e l'elenco; `pratiche.archivio_url` è il link della cartella |
| `allocazioni_righe` | quanto di una riga d'offerta copre una riga d'ordine (automatica o manuale): da qui il residuo |
| `ordini_messaggi` | mail collegate agli ordini: una mail può riguardare più ordini |
| `eventi` | cronologia: tipo, data, titolo, descrizione, fonte (email/drive/manuale/sistema) con id e URL, importo, scadenza, confidenza, `stato_verifica` |
| `messaggi` | mail importate: intestazioni, corpo troncato, allegati (metadati + testo estratto), stato (nuovo/classificato/da_rivedere/ignorato/errore), pratica e origine del collegamento (tag/thread/ai/manuale), esito della classificazione; `copia_di_id` se la stessa mail (stesso Message-ID) è già stata importata da un'altra casella |
| `documenti` | file Drive: percorso, tipo, estratto, stato, pratica |
| `regole`, `solleciti` | configurazione delle regole e solleciti generati |
| `sync_runs` | storico delle esecuzioni con contatori (anche token usati) ed errori |
| `sequenze_codici`, `impostazioni` | progressivi per anno; impostazioni modificabili dall'interfaccia |

## Ruoli, team e visibilità

Le regole stanno in `src/pmo/permessi.py` e valgono per interfaccia web e server MCP.

| Ruolo | Vede | Può fare |
|---|---|---|
| `amministratore` | tutto | tutto, compresi configurazione, utenti, team e caselle di tutti |
| `direzione` | tutto | gestire commesse, offerte, ordini e clienti, chiudere, assegnare, approvare deroghe; niente configurazione tecnica |
| `amministrazione` | tutto | consultare, modificare gli importi, gestire i clienti, annotare, gestire i solleciti |
| `responsabile` | i propri team | creare, modificare, confermare, unire, cambiare fase, chiudere, assegnare team/responsabile/sostituto, gestire i clienti, gestire offerte e ordini, approvare deroghe |
| `commerciale` | i propri team | creare, modificare, confermare, cambiare fase (non chiudere né annullare), gestire i clienti, gestire offerte e ordini, approvare deroghe |
| `operativo` | i propri team | annotare (note ed eventi, collegare mail e documenti), gestire i solleciti |

Chi non vede tutto vede una pratica se: è del suo team; ne è responsabile, sostituto o autore; oppure la pratica è senza team ed è nata da una casella che vede (la propria o una del suo team). Le mail e i documenti si vedono se arrivano da una casella visibile o sono collegati a una pratica visibile. Una pratica nuova prende il team della casella da cui nasce, oppure l'unico team del proprietario della casella (o di chi la crea a mano); se è ambiguo resta "senza team" e si assegna dall'elenco.

## Stati e transizioni

Fasi ordinate: `bozza → stima → offerta → ordine → specifiche → sviluppo → consegna → fatturazione → chiusa`; stati fuori sequenza: `sospesa`, `annullata`.

Un evento confermato porta la pratica alla fase che implica (tabella `FASE_PER_EVENTO` in `db/models.py`) solo se è successiva a quella attuale. I cambi di stato manuali sono sempre possibili e tracciati come eventi di sistema.

## Flusso di una sincronizzazione

1. `sincronizza_gmail`: elenco id (history o finestra) → esclusione di quelli già noti → lettura in batch → parsing → filtri → salvataggio (`nuovo` o `ignorato`) → pre-collegamento per tag o thread → aggiornamento segnalibri.
2. `sincronizza_drive`: per ogni cartella monitorata, file nuovi o modificati → estratto → salvataggio → pre-collegamento per tag nel nome/percorso.
3. `classifica_messaggi`: messaggi `nuovo` raggruppati per thread → prompt con storia del thread e pratica pre-collegata → chiamata al modello → `collega_messaggio`. Errori temporanei: nuovo tentativo al giro successivo (massimo 3). Commit per thread.
4. `classifica_documenti`: a gruppi di 8 → `collega_documento`.
5. `elabora_estrazioni` (`ingest/estrazione_righe.py`): le letture in coda di questa casella, accodate quando un evento ordine o offerta è stato confermato → scaricamento dei file (allegato Gmail, file Drive; i documenti Google esportati in PDF) → file già letti (stesso hash) saltati → `EstrattoreClaude` (PDF come blocchi `document`, listino e offerta di riferimento nel system in cache, schema `DocumentoLetto`) → `services/estrazioni.applica_risultato`: righe proposte, testata, verifica. Errori temporanei: nuovo tentativo al giro successivo (massimo 3); dopo errori consecutivi il giro si ferma senza consumare tentativi.
6. `elabora_archiviazioni` (`ingest/archiviazione.py`): i file in coda per l'archivio (allegati e documenti degli eventi di specifiche e verbali confermati, o archiviati a mano) → scaricamento → stesso contenuto già archiviato nella commessa: doppione, non scritto → scrittura nella cartella della commessa (`connectors/archivio.py`: file temporaneo poi rinominato) → link web ritrovato in sola lettura su Drive (cartella per nome, file per MD5) quando Drive per desktop l'ha sincronizzato. Senza `PMO_ARCHIVIO_CARTELLA` non fa niente.
7. `esegui_regole`: aggiorna i solleciti.

## Decisioni e limiti

- **Determinismo prima dell'IA**: tag, thread, filtri e regole sono codice; l'IA propone, le persone confermano quando la confidenza è bassa. Ogni evento conserva la fonte.
- **Sola lettura su Google**: nessuna etichetta o modifica viene scritta nelle caselle.
- **Una istanza**: lo scheduler in-process e il lock di sincronizzazione presuppongono un solo processo applicativo (più worker uvicorn avvierebbero più scheduler). Per scalare: `pmo scheduler` in un processo separato e `PMO_SCHEDULER_ENABLED=false` nel web.
- **Più caselle, una mail**: la stessa mail (stesso Message-ID) ricevuta in più caselle, o inviata a un collega, è importata in ognuna, ma solo la prima è l'originale; le altre sono copie (`ignorato`, `copia_di_id`) che non vanno al modello, non creano eventi e per il collegamento del thread contano come l'originale. Allo stesso modo un file Drive già letto da un'altra casella (cartella condivisa) non viene letto di nuovo.
- **Finestra iniziale**: la prima importazione è limitata a `PMO_SYNC_WINDOW_DAYS`; il backlog di classificazione viene smaltito `PMO_MAX_MESSAGES_PER_RUN` messaggi per giro.

## Evoluzione verso la proposta completa

| Richiesta | Come si innesta |
|---|---|
| Casella di reparto `coordinamentosanita@` sempre in copia | si collega come una casella qualsiasi; essendo in copia su tutto, diventa la fonte principale e le caselle personali servono per ciò che non la include |
| Identificativo unico in mail, cartelle, SIA, VTE | il codice `PMO-AAAA-NNNN` è già il perno; i campi `riferimenti.id_sia` e `riferimenti.id_vte` legano i sistemi esterni |
| Cronologia eventi gestita nel SIA | gli eventi hanno chiave e fonte: esportabili verso il SIA o importabili da esso con un connettore dedicato (stesso schema di `Evento`) |
| Eliminare la ricopiatura SIA → VTE | il contenuto strutturato dell'ordine (importo, riferimenti, cliente, prodotto) è già estratto: un connettore VTE può usarlo per precompilare |
| Oggetti mail strutturati | il tag è la parte obbligatoria; si può aggiungere una convenzione `[PMO-…][CLIENTE][FASE]` senza cambiare il codice |

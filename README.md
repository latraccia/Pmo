# PANificator 360

Applicazione di La Traccia per seguire pratiche e ordini (nel codice e nei comandi resta il nome tecnico `pmo`).

Tracciabilità delle pratiche dalla **stima** all'**offerta**, all'**ordine**, alle **specifiche**, allo **sviluppo**, alla **consegna** e alla **fatturazione**, costruita a partire da ciò che già esiste: la posta Gmail e il Google Drive delle persone che seguono i progetti. Ogni pratica ha un identificativo univoco (`PMO-AAAA-NNNN`), una cronologia di eventi con il collegamento alla fonte (mail o documento) e un insieme di **solleciti automatici** (ordine senza specifiche, scadenze vicine o superate, consegnato ma non fatturato, fatturato diverso dall'ordinato, pratica ferma).

Il sistema nasce dalla proposta "tracciabilità ordini e solleciti automatici" e ne realizza la prima fase: una o più caselle personali (la propria e, ad esempio, quella del coordinatore tecnico), nessuna dipendenza da SIA, VTE o dalla casella di reparto. L'architettura è pensata per aggiungerli dopo (vedi [docs/architettura.md](docs/architettura.md)).

## Come funziona

1. **Caselle collegate.** Ogni persona collega la propria casella Google con OAuth (Gmail e Drive in sola lettura). I token sono salvati cifrati. Si possono collegare più caselle.
2. **Importazione.** Il sistema legge i messaggi nuovi (prima volta: una finestra di 120 giorni, poi in modo incrementale) e i file delle cartelle Drive scelte. Filtri deterministici scartano subito il rumore (notifiche, acquisti, newsletter). Il testo dei PDF allegati (ordini, offerte) viene estratto.
3. **Collegamento certo.** Un messaggio con il tag `[PMO-2026-0012]` nell'oggetto, o un messaggio di un thread già collegato, viene assegnato alla pratica senza bisogno dell'intelligenza artificiale.
4. **Classificazione con Claude.** Per tutto il resto il modello riceve il catalogo (clienti, prodotti, team, pratiche aperte) e il thread, e restituisce un JSON validato: pertinenza, pratica (esistente o nuova), eventi estratti con date, importi, scadenze e riferimenti (numero ordine, CIG, protocollo). Niente viene applicato alla cieca: le pratiche nuove e i collegamenti incerti finiscono nella **coda di revisione**; gli eventi con confidenza bassa restano "proposti" finché una persona non li conferma.
5. **Stato e cronologia.** Gli eventi confermati avanzano automaticamente lo stato della commessa (mai all'indietro) e aggiornano importi, scadenze e riferimenti. Nell'interfaccia la pratica si chiama **commessa**; codici, indirizzi delle pagine e comandi restano `pratica`/`pratiche`.
6. **Offerte e ordini a righe.** Ogni commessa ha offerte (con revisioni) e ordini, fatti di righe con codice, descrizione, quantità, prezzo, sconto e IVA. Le righe si scelgono dal **listino di vendita** (*Impostazioni → Listino*, oppure la sezione `articoli` di `config/seed.yaml`): codice, descrizione, prezzo e IVA dell'articolo vengono copiati nella riga e restano modificabili; le righe libere restano possibili. Un ordine si verifica contro l'offerta con regole fisse: riferimenti, righe non previste, quantità oltre il residuo, prezzi fuori tolleranza, condizioni. L'esito è *conforme*, *scostamenti* o *non determinabile*; un ordine che non copre tutta l'offerta è *parziale* e il resto rimane residuo. Un ordine con scostamenti si accetta solo con una **deroga** motivata. L'ordine ricevuto riconosciuto dall'IA diventa un ordine, e l'offerta inviata o accettata un'offerta (una sola per numero, anche se arriva da mail, Drive e protocollo), senza duplicati se il documento viene riletto; l'importo ordinato della commessa è la somma degli ordini. Ogni offerta ha un **cliente obbligatorio** (di norma quello della commessa). Offerte e ordini di tutte le commesse visibili sono nelle pagine **Offerte** e **Ordini** del menu.
7. **Righe lette dai documenti.** Quando un ordine o un'offerta viene confermato, Claude legge il PDF (o il Word) allegato alla mail o archiviato su Drive e ne trascrive testata e righe. Le righe arrivano **proposte**: sostituiscono la riga "Da dettagliare", non toccano mai righe scritte o confermate, si abbinano al listino per codice e fanno partire la verifica dell'ordine. Controlli sui numeri (quantità × prezzo, somma contro il totale) segnalano le letture dubbie. Nella pagina dell'ordine o dell'offerta si confermano le righe e si aggiungono al listino le voci nuove (o si abbinano a una voce esistente). Lo stesso file arrivato da più fonti non viene riletto. Le letture non riuscite sono in *Revisione → Letture non riuscite*.
8. **Archivio della commessa.** Specifiche (del cliente e nostre), verbali (riunioni, collaudi, SAL, consegne) e altri documenti di lavoro si archiviano nella cartella della commessa su un Drive condiviso: `<cartella d'archivio>\PMO-2026-0002 – titolo\Specifiche|Verbali|Altro`. Gli allegati arrivano da soli quando si conferma un evento di specifiche o di verbale; dalla commessa (vista *Documenti*) si carica un file dal PC o si archivia una mail o un documento. Offerte e ordini non si copiano: restano il riferimento alla fonte e le righe. Il programma scrive sul disco del Drive condiviso mappato da Google Drive per desktop (`PMO_ARCHIVIO_CARTELLA`, per esempio `G:\Drive condivisi\Sanita\Archivio commesse`), senza costi né permessi Google in più; il link per aprire il file su Drive arriva al giro dopo la sincronizzazione. Lo stesso file nella stessa commessa si archivia una volta sola; le archiviazioni non riuscite sono in *Revisione*.
9. **Solleciti.** Dopo ogni sincronizzazione le regole producono i solleciti, che si risolvono da soli quando la condizione cessa. Chi ha la **notifica email** attiva (si sceglie per ciascun utente in Impostazioni → Utenti e ruoli) riceve ogni mattina, al proprio indirizzo email, un riepilogo personale: i solleciti delle commesse di cui è responsabile, sostituto o commerciale (tramite il cliente) e le verifiche delle sue caselle. Le commesse senza responsabile né sostituto vanno ai responsabili del loro team; chi non ha niente non riceve la mail, e il quadro completo si guarda nell'applicazione.

## Requisiti

- Python 3.12 o superiore (oppure Docker).
- Un database: SQLite per provare, PostgreSQL per l'uso reale (va bene anche un progetto Supabase).
- Un client OAuth Google del Workspace `latraccia.it` ([docs/setup-google.md](docs/setup-google.md)).
- Una chiave API Anthropic.

## Installazione rapida

```bash
git clone <questo repository> pmo && cd pmo
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
pmo gen-keys            # incolla PMO_SECRET_KEY e PMO_ENCRYPTION_KEY nel file .env
```

Compila in `.env` almeno `PMO_GOOGLE_CLIENT_ID`, `PMO_GOOGLE_CLIENT_SECRET`, `ANTHROPIC_API_KEY`, `PMO_BASE_URL` e, in produzione, `PMO_DATABASE_URL`. Poi:

```bash
pmo init-db             # crea lo schema e le regole predefinite
pmo seed                # carica clienti, applicazioni e team da config/seed.yaml (modificabile)
pmo serve               # interfaccia su http://localhost:8000
```

Con Docker: `docker compose up -d` (PostgreSQL incluso, scheduler attivo), dopo aver preparato `.env`.

## Primi passi nell'interfaccia

1. **Accedi con Google** con un indirizzo del dominio ammesso. Il primo utente che entra diventa amministratore (oltre a quelli in `PMO_ADMIN_EMAILS`); gli altri entrano come *operativi*.
2. **Team e ruoli.** In *Impostazioni → Team* crea i gruppi di lavoro e aggiungi le persone; in *Impostazioni → Utenti e ruoli* assegna a ciascuno il ruolo (amministratore, direzione, amministrazione, responsabile, commerciale, operativo). Direzione e amministrazione vedono tutte le pratiche; gli altri solo quelle dei propri team. Dettagli in [docs/architettura.md](docs/architettura.md#ruoli-team-e-visibilità).
3. **Caselle → Collega con Google.** Autorizza la tua casella. Poi aggiungi le cartelle Drive da monitorare incollandone l'URL (ad esempio le cartelle Offerte, Ordini e le cartelle per cliente).
4. **Sincronizza ora.** La prima importazione legge la finestra configurata (`PMO_SYNC_WINDOW_DAYS`); se ci sono molti messaggi, i successivi vengono elaborati ai giri seguenti (al massimo `PMO_MAX_MESSAGES_PER_RUN` per volta). Da riga di comando: `pmo sync`.
5. **Revisione.** Conferma o scarta le pratiche proposte, collega a mano le mail che l'IA non ha saputo assegnare, verifica gli eventi proposti nel dettaglio di ogni pratica.
6. **Da oggi in poi** metti il tag della pratica nell'oggetto delle mail (nel dettaglio c'è il pulsante *Copia oggetto mail*): quelle mail vengono collegate senza ambiguità, anche se arrivano in copia ad altre caselle collegate.
7. **Solleciti e notifiche email.** La pagina Solleciti mostra cosa sta scivolando; ogni sollecito si può prendere in carico, risolvere o silenziare per N giorni. La notifica email (nel codice e nei comandi si chiama ancora "digest") parte ogni mattina se lo scheduler è attivo (`PMO_SCHEDULER_ENABLED=true`) oppure con `pmo digest`, e va solo agli utenti attivi che l'hanno attiva.

## Convenzione per l'oggetto delle mail

```
[PMO-2026-0012] Banca degli Occhi – offerta economica rimodulata
```

Il tag può stare ovunque nell'oggetto e sopravvive ai "Re:" e agli inoltri. Lo stesso codice può essere usato nel nome della cartella Drive della pratica: i file che lo contengono nel nome o nel percorso vengono collegati automaticamente.

## Riga di comando

| Comando | Cosa fa |
|---|---|
| `pmo init-db` | crea/aggiorna lo schema (Alembic) e le regole predefinite |
| `pmo seed [--file]` | carica anagrafiche da `config/seed.yaml` |
| `pmo serve` | avvia l'interfaccia web |
| `pmo sync [--account EMAIL] [--completa] [--giorni N] [--no-classifica]` | importa, classifica, esegue le regole |
| `pmo classifica` | classifica solo ciò che è in attesa (senza scaricare) |
| `pmo estrai-prova FILE... [--offerta]` | fa leggere a Claude le righe di un PDF o Word e stampa il risultato, senza scrivere nel database (per provare su documenti veri) |
| `pmo regole` | ricalcola i solleciti |
| `pmo digest [--anteprima] [--a EMAIL]` | invia o mostra le notifiche email (riepilogo giornaliero) |
| `pmo stato` | riepilogo numerico |
| `pmo scheduler` | esegue lo scheduler in primo piano (alternativa a `PMO_SCHEDULER_ENABLED`) |
| `pmo caselle collega` | collega una casella dal terminale (apre il browser) |
| `pmo caselle cartella EMAIL URL` | aggiunge una cartella Drive da monitorare |
| `pmo utenti aggiungi EMAIL [--ruolo R]` | abilita un utente (`--admin` equivale a `--ruolo amministratore`) |
| `pmo utenti importa [FILE] [--aggiorna] [--scrivi]` | crea gli utenti di `data/import/utenti.csv` che mancano (con `--aggiorna` anche nome, ruolo e team di chi c'è già; senza `--scrivi` è una prova a vuoto) |
| `pmo team crea NOME` · `pmo team aggiungi NOME EMAIL` · `pmo team togli NOME EMAIL` · `pmo team elenco` | gestisce i team |
| `pmo applicazioni esporta\|importa [FILE] [--scrivi]` | le applicazioni (macro aree: Gepadial, Lurto…) da e verso `data/import/applicazioni.csv` |
| `pmo applicazioni abbina [FILE] [--applica] [--scrivi]` | propone l'applicazione di ogni commessa in un CSV da rivedere, poi assegna quelle confermate |
| `pmo clienti commerciali [FILE] [--applica] [--scrivi]` | il commerciale di riferimento di ogni cliente, da `data/import/clienti_commerciali.csv`: le commesse del cliente lo ereditano |
| `pmo commesse responsabili [FILE] [--applica] [--scrivi]` | responsabile e sostituto delle commesse aperte, da `data/import/commesse_responsabili.csv` |
| `pmo commesse scadute [FILE] [--applica] [--scrivi]` | le commesse aperte con la scadenza passata: nella colonna azione `chiudi`, `annulla` o `proroga` |
| `pmo listino esporta\|importa [FILE] [--scrivi]` | i prodotti del listino (i moduli delle applicazioni) da e verso `data/import/listino.csv` |
| `pmo gen-keys` | genera le chiavi per `.env` |
| `pmo mcp [--scrittura]` | avvia il server MCP (stdio) per collegare l'applicazione a Claude |

## Collegare Claude (MCP)

`pmo mcp` espone pratiche, solleciti e coda di revisione a Claude Desktop e Claude Code tramite il Model Context Protocol: si può chiedere "quali ordini sono senza specifiche?" o "riassumi la pratica PMO-2026-0042". Parte in sola lettura, gira sul proprio PC e non apre porte di rete. Per Claude Code c'è un plugin con il collegamento e le skill per consultare i dati: `claude plugin marketplace add <cartella del progetto>` e `claude plugin install pmo-la-traccia@la-traccia` (o, da GitHub, `/plugin install pmo-la-traccia --marketplace egravela/Pmo`). Configurazione, strumenti disponibili e note sulla sicurezza in [docs/mcp.md](docs/mcp.md).

## Regole di sollecito

Soglie e gravità sono modificabili da *Impostazioni → Regole*. Dettagli in [docs/regole.md](docs/regole.md).

| Regola | Condizione predefinita |
|---|---|
| Ordine senza specifiche | stato "ordine" da più di 15 giorni senza specifiche ricevute/inviate |
| Stima non inviata | stato "stima" da più di 7 giorni senza stima inviata |
| Offerta senza risposta | stato "offerta" da più di 30 giorni |
| Scadenza vicina / superata | scadenza entro 7 giorni / già passata |
| Consegnato ma non fatturato | stato "consegna" da più di 30 giorni |
| Fatturato diverso dall'ordinato | differenza oltre 1% (o 1 €) |
| Ordine diverso dall'offerta | ordine verificato con scostamenti e senza deroga; i parametri sono anche la tolleranza della verifica (1% o 1 €) |
| Pratica ferma | nessun evento da più di 30 giorni |
| Elementi da verificare | pratica o eventi proposti dall'IA in attesa da più di 3 giorni |

## Costi e scelta del modello

La classificazione usa Claude con structured outputs e prompt caching (il catalogo è condiviso tra le chiamate dello stesso giro). Le mail passano da una **cascata**: `PMO_CLAUDE_MODEL_PRIMO` (predefinito `claude-haiku-5-5`, molto più economico) classifica per primo ogni thread, e la sua risposta vale solo se è sicura (`PMO_CASCATA_SOGLIA`, 0,8) e semplice: mail irrilevanti o collegate a una commessa esistente, senza commesse nuove né eventi di offerte, ordini, fatture, consegne o collaudi. Tutto il resto lo decide `PMO_CLAUDE_MODEL`. Ogni giro registra i token dei due modelli e quanti thread ha deciso ciascuno. Prima di arrivare a Claude il testo delle mail perde le avvertenze legali, i separatori e i link ripetuti, e l'elenco delle commesse candidate di ogni thread è limitato a 25. Con il modello predefinito `claude-opus-5-5` un thread costa indicativamente pochi centesimi; il primo giro su 120 giorni di posta è il più costoso, poi si lavora solo sui messaggi nuovi. Per ridurre i costi: `PMO_CLAUDE_MODEL=claude-sonnet-5-5` o `claude-haiku-5-5`, una finestra iniziale più corta, filtri più stretti (Impostazioni → Filtri) o un filtro Gmail per casella (ad esempio per escludere etichette personali). L'uso di token è registrato in ogni esecuzione (Caselle → Storico esecuzioni). La lettura delle righe dai documenti manda il PDF a Claude (`PMO_ESTRAZIONE_EFFORT=medium`): con Opus 5.5 un ordine di qualche pagina costa indicativamente 3-8 centesimi; si legge solo il documento di un ordine o di un'offerta confermati, e una volta sola. Per spenderne meno `PMO_CLAUDE_MODEL_ESTRAZIONE=claude-sonnet-5-5`; per spegnerla `PMO_ESTRAZIONE_RIGHE=false`.

## Sicurezza

- Login solo con Google e domini ammessi; CSRF su tutte le azioni; sessioni firmate.
- Token OAuth cifrati con Fernet (`PMO_ENCRYPTION_KEY`), scope in sola lettura salvo `PMO_GMAIL_SEND_SCOPE`.
- Ogni utente ha un ruolo e appartiene a uno o più team: vede le pratiche dei propri team (direzione e amministrazione tutte), le proprie caselle e quelle dei suoi team. I controlli valgono sia nell'interfaccia sia nel server MCP (`src/pmo/permessi.py`).
- Il corpo delle mail viene salvato troncato (`PMO_BODY_MAX_CHARS`) per la revisione e il contesto dell'IA; gli allegati non vengono conservati, solo un estratto testuale.

## Sviluppo

```bash
pip install -e ".[dev]"
ruff check src tests
pytest
```

I test usano SQLite e un classificatore finto: non chiamano Google né Anthropic. Con `PMO_DEV_LOGIN=true` si entra con la sola email, utile in locale.

Su Windows, per lavorare in locale basta un doppio clic su `avvia_sviluppo.bat`: usa `.venv` senza attivarlo, lavora su `data\prova.sqlite` (alla prima volta una copia di `data\pmo.sqlite`), aggiorna lo schema, avvia il server su http://localhost:8010 con il login di sviluppo e apre il browser. Il server riparte da solo quando cambiano codice, template, CSS o JavaScript (`pmo serve --reload`); le modifiche a `.env` richiedono di riaprire il batch.

## Struttura del progetto

```
src/pmo/
  config.py            impostazioni (variabili PMO_*)
  db/                  modelli SQLAlchemy, sessioni
  connectors/          OAuth Google, Gmail, Drive
  ingest/              filtri, catalogo, classificatore Claude, collegamento, sincronizzazioni
  rules/               regole di sollecito e motore
  services/            pratiche ed eventi, codici, digest, seed, orchestrazione
  web/                 FastAPI, template Jinja, CSS
  cli.py, scheduler.py, mcp_server.py
alembic/               migrazioni
plugins/               plugin di Claude Code (collegamento MCP e skill); .claude-plugin/ è il marketplace
config/seed.yaml       anagrafiche iniziali
docs/                  architettura, setup Google, regole
tests/
```

Documentazione: [docs/architettura.md](docs/architettura.md) · [docs/setup-google.md](docs/setup-google.md) · [docs/regole.md](docs/regole.md) · [docs/mcp.md](docs/mcp.md).

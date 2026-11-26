# js_bundle_grabber

Tool da riga di comando che prende l'output di [katana](https://github.com/projectdiscovery/katana) (una lista di URL) ed estrae e scarica i bundle JavaScript in una directory locale, in parallelo e con retry. Opzionalmente può filtrare per nome del sito e scaricare anche tutti i file non-JS in una cartella separata.

## Funzionalità

- Estrae gli URL `.js` direttamente dalla lista (ignora query string e fragment).
- Con `--scan-html` scandisce anche le pagine HTML della lista cercando tag `<script src="...">` aggiuntivi.
- Con `--only` scarica solo i file il cui URL/nome contiene il nome del sito indicato.
- Con `--dump-all` scarica tutti gli URL della lista: i `.js` nella cartella principale, gli altri file in una cartella separata.
- Download paralleli, retry, gestione del rate limiting (HTTP 429), supporto proxy (es. Burp), Referer personalizzato.
- Nomi file univoci (`host__nome__hash.ext`) per evitare collisioni tra domini e percorsi diversi.
- Genera un `report.json` con l'esito di ogni download.

## Requisiti

- Python 3.10+
- `requests`

```bash
pip install requests
```

## Uso rapido

```bash
# 1. crawl con katana (-jc = JS crawling)
katana -u https://target.com -jc -silent -o urls.txt

# 2. scarica i bundle JS
python3 js_bundle_grabber.py -i urls.txt -o ./bundles
```

L'input può essere passato anche da stdin:

```bash
cat urls.txt | python3 js_bundle_grabber.py -o ./bundles
```

## Opzioni

| Opzione | Descrizione | Default |
|---|---|---|
| `-i`, `--input` | File con la lista di URL (uno per riga). Se omesso legge da stdin. | stdin |
| `-o`, `--output` | Directory dove salvare i bundle JS. **Obbligatorio.** | — |
| `--only NOME` | Include solo gli URL che contengono `NOME` (case-insensitive). Ripetibile. | disattivato |
| `--dump-all` | Scarica anche i file non-JS, in una cartella separata. | disattivato |
| `--other-dir DIR` | Cartella per i file non-JS con `--dump-all`. | `<output>/other` |
| `--scan-html` | Scansiona le pagine HTML della lista per trovare ulteriori `<script src>`. | disattivato |
| `--workers N` | Download paralleli. | `10` |
| `--timeout S` | Timeout HTTP in secondi. | `15` |
| `--retries N` | Tentativi per file. | `2` |
| `--insecure` | Disabilita la verifica dei certificati TLS. | disattivato |
| `--proxy URL` | Proxy HTTP/S, es. `http://127.0.0.1:8080`. | — |
| `--referer URL` | Header `Referer` (utile contro l'hotlink protection dei CDN). | — |
| `--delay S` | Pausa in secondi prima di ogni richiesta. | `0` |
| `--report NOME` | Nome del file di report JSON (salvato in `--output`). | `report.json` |

## `--only`: filtrare per sito

Con `--only <nome sito>` vengono scaricati solo i file il cui URL (host + path + query) contiene il nome indicato, senza distinzione tra maiuscole e minuscole. Poiché l'host fa parte del nome del file salvato, il filtro coincide con quello che vedi nei nomi dei file in output.

```bash
# solo file che contengono "wolt"
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --only wolt

# più termini (basta che ne contenga uno): ripeti l'opzione
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --only wolt --only woltcdn
```

Il filtro si applica a tutto ciò che viene scaricato: bundle diretti, bundle scoperti con `--scan-html` e, se attivo, anche i file di `--dump-all`.

## `--dump-all`: scaricare tutto

Con `--dump-all` vengono scaricati **tutti** gli URL della lista:

- i file `.js` vanno in `--output`;
- tutti gli altri (HTML, CSS, immagini, font, JSON, ecc.) vanno in `--other-dir` (di default `<output>/other`).

```bash
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --dump-all
```

Struttura risultante:

```
bundles/
├── cdn.example.com__main__a1b2c3d4.js
├── example.com__vendor__e5f6a7b8.js
├── report.json
└── other/
    ├── example.com__logo__11223344.png
    ├── example.com__style__55667788.css
    └── example.com__index__99aabbcc
```

Cartella separata a scelta:

```bash
python3 js_bundle_grabber.py -i urls.txt -o ./js --dump-all --other-dir ./altri_file
```

Combinato con il filtro per sito:

```bash
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --dump-all --only wolt
```

## Report

Al termine viene scritto `report.json` in `--output`, con una voce per ogni file:

```json
{
  "url": "https://cdn.example.com/main.js",
  "kind": "js",
  "status": "ok",
  "http_status": 200,
  "bytes": 123456,
  "saved_to": "bundles/cdn.example.com__main__a1b2c3d4.js"
}
```

- `kind`: `js` oppure `other` (quest'ultimo solo con `--dump-all`).
- `status`: `ok` o `error`; in caso di errore sono presenti `http_status` ed `error`.

## Esempi

```bash
# Con Burp come proxy, senza verifica TLS
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --proxy http://127.0.0.1:8080 --insecure

# CDN con hotlink protection e rate limiting
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --referer https://target.com/ --delay 0.5 --workers 5

# Crawl senza -jc: cerca i <script src> nelle pagine, solo per il sito "target"
python3 js_bundle_grabber.py -i urls.txt -o ./bundles --scan-html --only target
```

## Note

- Gli URL duplicati nella lista vengono rimossi prima del download.
- Con `--dump-all` il numero di file può essere molto alto: valuta `--only`, `--workers` e `--delay` per non sovraccaricare il target.
- Usa il tool solo su sistemi per cui hai l'autorizzazione a testare.

#!/usr/bin/env python3
"""
js_bundle_grabber.py

Da una lista di URL crawlati con katana:
  1. estrae gli URL dei bundle JavaScript
     - diretti (URL che terminano in .js nella lista stessa)
     - opzionalmente, referenziati via <script src="..."> dentro le pagine
       HTML presenti nella lista (utile se non hai lanciato katana con -jc)
  2. (opzionale) filtra solo gli URL che contengono il nome del sito (--only)
  3. scarica i bundle nella directory indicata, in parallelo, con retry
  4. (opzionale) con --dump-all scarica anche tutti i file NON js,
     salvandoli in una cartella separata
  5. produce un report JSON con esito di ogni download

Uso tipico:
    katana -u https://target.com -jc -silent -o urls.txt
    python3 js_bundle_grabber.py -i urls.txt -o ./bundles

Solo i file del sito "wolt":
    python3 js_bundle_grabber.py -i urls.txt -o ./bundles --only wolt

Tutto (js + non js, i non-js in ./bundles/other):
    python3 js_bundle_grabber.py -i urls.txt -o ./bundles --dump-all

Dipendenze:
    pip install requests
"""

import argparse
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse, urljoin

try:
    import requests
except ImportError:
    sys.exit("Manca 'requests'. Installa con: pip install requests")

SCRIPT_SRC_RE = re.compile(
    r'<script[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_STEM_LEN = 80


def read_urls(path: str | None) -> list[str]:
    """Legge gli URL da file o da stdin, uno per riga."""
    if path:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    else:
        text = sys.stdin.read()
    urls = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    return urls


def is_js_url(url: str) -> bool:
    """True se il path dell'URL termina in .js (ignora query/fragment)."""
    path = urlparse(url).path
    return path.lower().endswith(".js")


def matches_only(url: str, only: list[str] | None) -> bool:
    """True se non c'è filtro, oppure se l'URL contiene almeno uno dei termini
    di --only (case-insensitive). Il match avviene su host + path + query,
    quindi coincide con quello che finisce nel nome del file salvato."""
    if not only:
        return True
    low = url.lower()
    return any(term.lower() in low for term in only)


def looks_like_html_page(url: str) -> bool:
    """Euristica: consideriamo 'pagina scansionabile' tutto ciò che non ha
    già un'estensione di asset statico nota (js, css, immagini, font, ecc.)."""
    static_ext = (
        ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
        ".woff", ".woff2", ".ttf", ".eot", ".ico", ".pdf", ".zip", ".map",
        ".json", ".mp4", ".webm",
    )
    path = urlparse(url).path.lower()
    return not path.endswith(static_ext)


def extract_js_from_html(html: str, base_url: str) -> set[str]:
    """Estrae URL di script .js da un blob HTML, risolvendo i path relativi."""
    found = set()
    for src in SCRIPT_SRC_RE.findall(html):
        abs_url = urljoin(base_url, src)
        if is_js_url(abs_url):
            found.add(abs_url)
    return found


def scan_pages_for_js(
    urls: list[str], session: requests.Session, timeout: int, workers: int
) -> set[str]:
    """Fa GET sulle pagine HTML candidate e ne estrae eventuali script .js."""
    found: set[str] = set()

    def fetch(u: str):
        try:
            r = session.get(u, timeout=timeout)
            ctype = r.headers.get("Content-Type", "")
            if "html" in ctype or ctype == "":
                return u, extract_js_from_html(r.text, u)
        except requests.RequestException:
            pass
        return u, set()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(fetch, u) for u in urls]
        for fut in as_completed(futures):
            _, js_urls = fut.result()
            found |= js_urls

    return found


def safe_filename(url: str) -> str:
    """Genera un nome file leggibile ma univoco per l'URL.
    Per i .js l'estensione è sempre .js; per gli altri file viene mantenuta
    quella originale (se presente)."""
    parsed = urlparse(url)
    base = Path(parsed.path).name
    if is_js_url(url):
        if not base:
            base = "bundle.js"
    elif not base:
        base = "index"

    digest = hashlib.sha1(url.encode()).hexdigest()[:8]
    stem = Path(base).stem[:MAX_STEM_LEN] or "file"
    suffix = Path(base).suffix[:12]  # evita estensioni anomale/lunghissime
    # host + hash brevi per evitare collisioni tra domini/percorsi diversi
    host = re.sub(r"[^A-Za-z0-9._-]", "_", parsed.netloc)
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem)
    suffix = re.sub(r"[^A-Za-z0-9.]", "", suffix)
    return f"{host}__{stem}__{digest}{suffix}"


def download_one(
    url: str,
    out_dir: Path,
    session: requests.Session,
    timeout: int,
    retries: int,
    delay: float = 0.0,
    kind: str = "js",
) -> dict:
    dest = out_dir / safe_filename(url)
    last_err = None
    last_status = None
    for attempt in range(1, retries + 1):
        try:
            if delay:
                time.sleep(delay)
            r = session.get(url, timeout=timeout, stream=True)
            last_status = r.status_code
            if r.status_code == 200:
                dest.write_bytes(r.content)
                return {
                    "url": url,
                    "kind": kind,
                    "status": "ok",
                    "http_status": r.status_code,
                    "bytes": len(r.content),
                    "saved_to": str(dest),
                }
            else:
                last_err = f"HTTP {r.status_code}"
                if r.status_code == 429:
                    time.sleep(1.5 * attempt)
        except requests.RequestException as e:
            last_err = str(e)
    return {
        "url": url,
        "kind": kind,
        "status": "error",
        "http_status": last_status,
        "error": last_err,
        "saved_to": None,
    }


def main():
    ap = argparse.ArgumentParser(
        description="Estrae e scarica bundle JS da una lista di URL crawlati con katana."
    )
    ap.add_argument(
        "-i", "--input",
        help="File con lista URL (uno per riga). Se omesso, legge da stdin.",
    )
    ap.add_argument(
        "-o", "--output", required=True,
        help="Directory dove salvare i bundle JS scaricati.",
    )
    ap.add_argument(
        "--only", action="append", metavar="NOME_SITO",
        help="Includi solo gli URL/file che contengono questo nome "
             "(case-insensitive, es: --only wolt). Ripetibile: "
             "--only wolt --only woltcdn.",
    )
    ap.add_argument(
        "--dump-all", action="store_true",
        help="Scarica TUTTI gli URL della lista: i .js vanno in --output, "
             "gli altri file in --other-dir.",
    )
    ap.add_argument(
        "--other-dir",
        help="Directory per i file non-js con --dump-all "
             "(default: <output>/other).",
    )
    ap.add_argument(
        "--scan-html", action="store_true",
        help="Scansiona anche le pagine HTML della lista alla ricerca di "
             "ulteriori <script src=...>.js (più lento, ma più completo).",
    )
    ap.add_argument("--workers", type=int, default=10, help="Download paralleli (default: 10).")
    ap.add_argument("--timeout", type=int, default=15, help="Timeout HTTP in secondi (default: 15).")
    ap.add_argument("--retries", type=int, default=2, help="Tentativi per file (default: 2).")
    ap.add_argument("--insecure", action="store_true", help="Disabilita verifica certificati TLS.")
    ap.add_argument("--proxy", help="Proxy HTTP/S, es: http://127.0.0.1:8080 (utile con Burp).")
    ap.add_argument(
        "--referer",
        help="Header Referer da inviare (utile contro hotlink protection sui CDN, "
             "es: https://wolt.com/).",
    )
    ap.add_argument(
        "--delay", type=float, default=0.0,
        help="Pausa in secondi prima di ogni richiesta (per evitare rate limiting).",
    )
    ap.add_argument("--report", default="report.json", help="Nome file report JSON (default: report.json).")
    args = ap.parse_args()

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    other_dir = None
    if args.dump_all:
        other_dir = Path(args.other_dir) if args.other_dir else out_dir / "other"
        other_dir.mkdir(parents=True, exist_ok=True)

    all_urls = list(dict.fromkeys(read_urls(args.input)))  # dedup mantenendo l'ordine
    if not all_urls:
        sys.exit("Nessun URL in input.")

    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    session.verify = not args.insecure
    if args.proxy:
        session.proxies.update({"http": args.proxy, "https": args.proxy})
    if args.referer:
        session.headers.update({"Referer": args.referer})

    print(f"[*] URL totali in input : {len(all_urls)}")
    if args.only:
        print(f"[*] Filtro --only       : {', '.join(args.only)}")

    direct_js = {u for u in all_urls if is_js_url(u)}
    print(f"[*] Bundle .js diretti  : {len(direct_js)}")

    discovered_js: set[str] = set()
    if args.scan_html:
        candidate_pages = [u for u in all_urls if looks_like_html_page(u)]
        print(f"[*] Pagine da scansionare per <script src>: {len(candidate_pages)}")
        discovered_js = scan_pages_for_js(candidate_pages, session, args.timeout, args.workers)
        new_found = discovered_js - direct_js
        print(f"[*] Nuovi bundle trovati via scan HTML: {len(new_found)}")

    js_urls = sorted(direct_js | discovered_js)
    other_urls: list[str] = []
    if args.dump_all:
        other_urls = sorted(u for u in all_urls if not is_js_url(u))

    # filtro --only (vale sia per i js sia per gli altri file)
    if args.only:
        js_before, other_before = len(js_urls), len(other_urls)
        js_urls = [u for u in js_urls if matches_only(u, args.only)]
        other_urls = [u for u in other_urls if matches_only(u, args.only)]
        print(
            f"[*] Dopo --only         : js {len(js_urls)}/{js_before}"
            + (f", altri {len(other_urls)}/{other_before}" if args.dump_all else "")
        )

    if not js_urls and not other_urls:
        sys.exit("[!] Nessun file da scaricare (lista vuota o filtro --only troppo restrittivo).")

    print(f"[*] Bundle JS da scaricare : {len(js_urls)}  -> {out_dir.resolve()}")
    if args.dump_all:
        print(f"[*] Altri file da scaricare: {len(other_urls)}  -> {other_dir.resolve()}")

    # lista unificata di job: (url, cartella, tipo)
    jobs = [(u, out_dir, "js") for u in js_urls]
    jobs += [(u, other_dir, "other") for u in other_urls]
    total = len(jobs)

    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = {
            ex.submit(
                download_one, u, d, session, args.timeout, args.retries, args.delay, k
            ): u
            for (u, d, k) in jobs
        }
        for i, fut in enumerate(as_completed(futures), 1):
            res = fut.result()
            results.append(res)
            tag = res["kind"].upper().ljust(5)
            if res["status"] == "ok":
                print(f"  [{i}/{total}] OK  {tag} {res['url']}")
            else:
                detail = f"{res.get('http_status') or ''} {res.get('error') or ''}".strip()
                print(f"  [{i}/{total}] ERR {tag} {res['url']}  ({detail})")

    ok = [r for r in results if r["status"] == "ok"]
    err = [r for r in results if r["status"] == "error"]

    report_path = out_dir / args.report
    report_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n=== Riepilogo ===")
    print(f"Scaricati con successo: {len(ok)}"
          + (f" (js: {sum(r['kind']=='js' for r in ok)}, altri: {sum(r['kind']=='other' for r in ok)})"
             if args.dump_all else ""))
    print(f"Falliti               : {len(err)}")
    print(f"Report salvato in     : {report_path}")


if __name__ == "__main__":
    main()

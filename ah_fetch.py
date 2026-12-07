"""Holt Auktionsdaten von Blizzard und speichert jeden neuen Stand als gzip-Datei.

Nur Standardbibliothek. Kennt die Datenbank nicht.
Zugang nur aus BLIZZARD_CLIENT_ID und BLIZZARD_CLIENT_SECRET.

Aufruf:
  py ah_fetch.py --out raw --houses 113     Stand von Haus 113 holen
  py ah_fetch.py --list                     alle Häuser mit Namen anzeigen
"""
import argparse
import base64
import gzip
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

TOKEN_URL = "https://oauth.battle.net/token"
NAMESPACE = "dynamic-forever-eu"
KINDS = {"item": "", "commodity": "/commodities"}


def http_get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def get_token(client_id, client_secret):
    auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    req = urllib.request.Request(
        TOKEN_URL, data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Token-Abruf fehlgeschlagen: HTTP {e.code}") from None
    except Exception as e:
        raise RuntimeError(f"Token-Abruf fehlgeschlagen: {type(e).__name__}") from None


def _api(region, path):
    return f"https://{region}.api.blizzard.com{path}?namespace={NAMESPACE}"


def _headers(token):
    return {"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"}


def _unzip(headers, body):
    return gzip.decompress(body) if headers.get("content-encoding", "").lower() == "gzip" else body


def _name(x):
    n = x.get("name")
    if isinstance(n, dict):
        return n.get("de_DE") or n.get("en_US") or next(iter(n.values()), "")
    return n or ""


def list_houses_full(token, region, ruleset):
    status, headers, body = http_get(_api(region, f"/data/wow/ruleset/{ruleset}/auctions/"), _headers(token))
    if status != 200:
        raise RuntimeError(f"Hausliste: HTTP {status}")
    data = json.loads(_unzip(headers, body))
    # shortcut: nimmt die erste Liste von Objekten mit "id", Form der Antwort ist nicht belegt
    for v in data.values():
        if isinstance(v, list) and v and all(isinstance(x, dict) and "id" in x for x in v):
            return [(int(x["id"]), _name(x)) for x in v]
    raise RuntimeError("Hausliste: keine Liste mit id gefunden, Schlüssel: " + ", ".join(data))


def list_houses(token, region, ruleset):
    return [i for i, _ in list_houses_full(token, region, ruleset)]


def snapshot_path(out, house, kind, data_at):
    d = data_at.astimezone(timezone.utc)
    return out / f"{d:%Y/%m/%d}" / f"h{house}_{kind}_{d:%Y%m%dT%H%M%SZ}.json.gz"


def store_snapshot(out, house, kind, status, headers, body):
    e = {"house": house, "kind": kind, "status": status, "last_modified": headers.get("last-modified"),
         "bytes": len(body), "stored": False, "error": None}
    if status != 200:
        e["error"] = f"http_{status}"
        return e
    try:
        raw = _unzip(headers, body)
        json.loads(raw)
    except (OSError, EOFError, ValueError, zlib.error):
        e["error"] = "invalid_json"
        return e
    try:
        data_at = parsedate_to_datetime(headers["last-modified"])
    except (KeyError, TypeError, ValueError):
        e["error"] = "no_last_modified"
        return e
    path = snapshot_path(out, house, kind, data_at)
    try:
        if path.exists():
            if gzip.decompress(path.read_bytes()):  # leere oder kaputte Datei zählt nicht als gespeichert
                return e
    except (OSError, EOFError, zlib.error):
        pass
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(body if headers.get("content-encoding", "").lower() == "gzip" else gzip.compress(raw))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name != "nt":  # Windows kann einen Ordner nicht mit os.open öffnen
            dfd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    except OSError:
        tmp.unlink(missing_ok=True)
        e["error"] = "write_failed"
        return e
    e["stored"] = True
    return e


def _get_with_retry(url, headers):
    for attempt in range(3):
        try:
            status, h, body = http_get(url, headers)
        except (OSError, http.client.HTTPException):
            status, h, body = 0, {}, b""
        if not (status in (0, 429) or status >= 500) or attempt == 2:
            return status, h, body
        time.sleep(5 * 2 ** attempt)


def poll(token, region, ruleset, houses, out):
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for house in houses:
        for kind, suffix in KINDS.items():
            url = _api(region, f"/data/wow/ruleset/{ruleset}/auctions/{house}{suffix}")
            status, h, body = _get_with_retry(url, _headers(token))
            e = store_snapshot(out, house, kind, status, h, body)
            e["polled_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            entries.append(e)
            with open(out / "fetch_log.jsonl", "a") as f:
                f.write(json.dumps(e) + "\n")
    return entries


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--region", default="eu")
    ap.add_argument("--ruleset", type=int, default=1)
    ap.add_argument("--houses", default="all")
    ap.add_argument("--list", action="store_true", help="Häuser mit Namen anzeigen, nichts speichern")
    a = ap.parse_args(argv)
    if not a.list and not a.out:
        ap.error("--out fehlt")
    cid, secret = os.environ.get("BLIZZARD_CLIENT_ID"), os.environ.get("BLIZZARD_CLIENT_SECRET")
    if not cid or not secret:
        print("BLIZZARD_CLIENT_ID und BLIZZARD_CLIENT_SECRET fehlen", file=sys.stderr)
        return 1
    try:
        token = get_token(cid, secret)
        if a.list:
            for i, n in list_houses_full(token, a.region, a.ruleset):
                print(f"{i}\t{n}")
            return 0
        houses = list_houses(token, a.region, a.ruleset) if a.houses == "all" else [int(x.split(":")[0]) for x in a.houses.split(",")]  # "113:Horde:PvP" -> 113
    except (RuntimeError, ValueError) as ex:
        print(ex, file=sys.stderr)
        return 1
    entries = poll(token, a.region, a.ruleset, houses, Path(a.out))
    for e in entries:
        if e["error"]:
            print(f"Haus {e['house']} {e['kind']}: {e['error']}", file=sys.stderr)
    return 0 if any(e["error"] is None for e in entries) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

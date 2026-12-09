#!/usr/bin/env python3
"""Weekly for-sale check: RentCast active sale listings in Hot Springs, matched to Garland
parcels by address, flagged when Property Hunter already holds a warning sign on that parcel
(back taxes, vacant register, cleanup lien, code case, estate owner, foreclosure notice).

    python3 tools/listings_watch.py            # fetch, match, save, push new hits to phone
    python3 tools/listings_watch.py --dry-run  # match the last saved pull, no API calls, no push

Money guard: RentCast's free plan is 50 requests a month and bills $0.20 for each one past
that. Every request is counted in data/listings/usage.json per calendar month and the run
refuses to make a request that would go past CAP (45). Listing data stays local (not
published): RentCast's data is licensed to the account holder.
"""
from __future__ import annotations

import json, os, sys, urllib.parse, urllib.request
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hunter import db                                          # noqa: E402
from hunter.normalize import normalize_address                 # noqa: E402

CAP = 45
PAGE = 500
DIR = ROOT / "data" / "listings"
USAGE = DIR / "usage.json"
KEY = ROOT / "data" / "rentcast_key"
SEARCHES = [{"city": "Hot Springs", "state": "AR"}]           # 1,023 listings = 3 requests (12-08)
GARLAND = "05051"
SIGNALS = {
    "signal:tax_delinquent": "back taxes", "tax_delinquent": "back taxes",
    "signal:vacant_structure": "on the City's vacant-building list",
    "signal:vacant_per_lien_record": "vacant per City lien record",
    "signal:cleanup_lien": "City cleanup/demolition lien",
    "signal:code_case_open": "open code-enforcement case",
    "signal:code_case_history": "past code-enforcement case",
    "signal:estate_owner": "owner looks like an estate/heirs",
    "foreclosure_notice": "foreclosure sale notice",
    "tax_sale_bidding": "in the State tax sale",
}


def log(*a):
    print(datetime.now().strftime("%Y-%m-%d %H:%M"), *a, flush=True)


def usage_left() -> int:
    u = json.loads(USAGE.read_text()) if USAGE.exists() else {}
    return CAP - u.get(date.today().strftime("%Y-%m"), 0)


def count_request():
    u = json.loads(USAGE.read_text()) if USAGE.exists() else {}
    m = date.today().strftime("%Y-%m")
    u[m] = u.get(m, 0) + 1
    USAGE.write_text(json.dumps(u, indent=1))


def fetch_all() -> list[dict] | None:
    key = KEY.read_text().strip()
    out: list[dict] = []
    for s in SEARCHES:
        off = 0
        while True:
            if usage_left() <= 0:
                log(f"STOPPED: monthly cap of {CAP} requests reached; not calling RentCast (keeps the bill at $0)")
                return None
            q = urllib.parse.urlencode({**s, "status": "Active", "limit": PAGE, "offset": off})
            req = urllib.request.Request(f"https://api.rentcast.io/v1/listings/sale?{q}", headers={"X-Api-Key": key, "Accept": "application/json"})
            count_request()
            with urllib.request.urlopen(req, timeout=90) as r:
                page = json.loads(r.read())
            if not isinstance(page, list):
                log("RentCast error:", page)
                return None
            out += page
            if len(page) < PAGE:
                break
            off += PAGE
    return out


def match(listings: list[dict]) -> tuple[list[dict], int]:
    hits, matched = [], 0
    fields = list(SIGNALS)
    for x in listings:
        if x.get("countyFips") and "05" + x["countyFips"] != GARLAND:
            continue
        rows = db.q("SELECT id, parcel_id, owner_name, total_value FROM properties WHERE county_fips=? AND address_norm=? AND excluded=0 LIMIT 3",
                    (GARLAND, normalize_address(x.get("addressLine1") or "")))
        if len(rows) != 1:
            continue
        matched += 1
        r = rows[0]
        ev = db.q(f"SELECT field, value FROM evidence WHERE property_id=? AND superseded_by IS NULL AND field IN ({','.join('?' * len(fields))})", (r["id"], *fields))
        if r["owner_name"] and "estate_owner" not in (db.q("SELECT distress_json FROM properties WHERE id=?", (r["id"],))[0]["distress_json"] or ""):
            ev = [e for e in ev if e["field"] != "signal:estate_owner"]      # stale pre-12-08 rows
        if not ev:
            continue
        hits.append({"id": x["id"], "address": x.get("formattedAddress"), "price": x.get("price"), "type": x.get("propertyType"),
                     "days_on_market": x.get("daysOnMarket"), "parcel": r["parcel_id"], "owner": r["owner_name"], "appraised": r["total_value"],
                     "flags": sorted({SIGNALS[e["field"]] for e in ev}), "detail": {e["field"]: str(e["value"])[:120] for e in ev},
                     "office": (x.get("listingOffice") or {}).get("name"), "mls": x.get("mlsNumber")})
    hits.sort(key=lambda h: (-len(h["flags"]), h["price"] or 0))
    return hits, matched


def push(title: str, body: str):
    try:
        topic = (Path.home() / "AI-Labs/ops/.ntfy-topic").read_text().strip()
        req = urllib.request.Request("https://ntfy.sh/" + topic, data=body.encode(), headers={"Title": title, "Tags": "house"})
        urllib.request.urlopen(req, timeout=20).read()
        log("pushed:", title)
    except Exception as e:
        log("push failed:", repr(e))


def main(dry=False):
    DIR.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    if dry:
        raw = sorted(DIR.glob("rentcast-hot-springs-*.json"))[-1]
        listings = json.loads(raw.read_text())
    else:
        listings = fetch_all()
        if listings is None:
            return 1
        (DIR / f"rentcast-hot-springs-{today}.json").write_text(json.dumps(listings))
    hits, matched = match(listings)
    prev_file = DIR / "flagged-latest.json"
    prev = {h["id"] for h in json.loads(prev_file.read_text())} if prev_file.exists() else set()
    new = [h for h in hits if h["id"] not in prev]
    log(f"{len(listings)} listings, {matched} matched a Garland parcel, {len(hits)} flagged, {len(new)} new; {usage_left()} requests left this month")
    if dry:
        for h in hits:
            log(h["price"], h["address"], h["flags"])
        return 0
    (DIR / f"flagged-{today}.json").write_text(json.dumps(hits, indent=1))
    prev_file.write_text(json.dumps(hits, indent=1))
    if new:
        lines = [f"${h['price']:,} {h['address'].split(',')[0]}: {', '.join(h['flags'])}" for h in new[:6]]
        push(f"{len(new)} new for-sale house{'s' if len(new) != 1 else ''} with a warning sign", "\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(dry="--dry-run" in sys.argv))

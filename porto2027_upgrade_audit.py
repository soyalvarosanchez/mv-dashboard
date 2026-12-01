#!/usr/bin/env python3
"""
MVU 2027 Porto — [Upgrade] ticket audit. READ-ONLY: cancels nothing.

For every valid "[Upgrade]" registration, find the original ticket held by
the same person (same attendee email, name as fallback) and classify the
match. Log shows only aggregates (no PII); details go to a private CSV
artifact.
"""

import csv, os, sys, unicodedata
from collections import Counter, defaultdict
import requests

CLIENT_ID     = os.environ["BIZZABO_CLIENT_ID"]
CLIENT_SECRET = os.environ["BIZZABO_CLIENT_SECRET"]
ACCOUNT_ID    = os.environ.get("BIZZABO_ACCOUNT_ID", "129966")
EVENT_ID      = (os.environ.get("PORTO_EVENT_ID") or "").strip()
OUT           = "porto2027_upgrade_audit.csv"


def get_token():
    r = requests.post(
        "https://api.bizzabo.com/api/v2/iam/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "client_credentials", "client_id": CLIENT_ID,
              "client_secret": CLIENT_SECRET, "account_id": ACCOUNT_ID,
              "audience": "https://api.bizzabo.com/api"},
        timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def get(token, url, **params):
    r = requests.get(url, headers={"Authorization": f"Bearer {token}",
                                   "Accept": "application/json"},
                     params=params, timeout=30)
    return r


def find_event(token):
    """List account events and pick the MVU 2027 / Porto one."""
    found = []
    for base in ("https://api.bizzabo.com/v1/events", "https://api.bizzabo.com/v2/events"):
        page = 0
        while page < 20:
            r = get(token, base, page=page, size=100)
            if not r.ok:
                print(f"  {base} → HTTP {r.status_code}")
                break
            data = r.json()
            content = data.get("content", data if isinstance(data, list) else [])
            for e in content:
                found.append((str(e.get("id")), e.get("name") or e.get("title") or "",
                              e.get("startDate") or ""))
            tp = (data.get("page") or {}).get("totalPages") or data.get("totalPages") or 1
            page += 1
            if not content or page >= tp:
                break
        if found:
            break
    cands = [e for e in found if "2027" in e[1] or "porto" in e[1].lower()]
    print(f"Events listed: {len(found)}. Candidates with 2027/Porto:")
    for e in cands:
        print(f"  {e[0]}  {e[1]}  ({e[2]})")
    mvu = [e for e in cands if "mindvalley u" in e[1].lower() or "mvu" in e[1].lower()]
    if len(mvu) == 1:
        return mvu[0][0]
    sys.exit("Could not pick a single MVU 2027 event — set PORTO_EVENT_ID.")


def fetch_all(token, event_id):
    regs, page = [], 0
    while True:
        r = get(token, f"https://api.bizzabo.com/v2/events/{event_id}/registrations",
                size=100, page=page)
        r.raise_for_status()
        data = r.json()
        content = data.get("content", [])
        regs.extend(content)
        tp = data.get("totalPages")
        if not content or len(content) < 100 or (tp and page >= tp - 1):
            break
        page += 1
    return regs


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ASCII", "ignore").decode()
    return " ".join(s.lower().split())


def holder_email(r):
    return ((r.get("properties") or {}).get("email") or "").strip().lower()


def buyer_email(r):
    return ((r.get("billingAddress") or {}).get("email") or "").strip().lower()


def holder_name(r):
    p = r.get("properties") or {}
    return f"{(p.get('firstName') or '').strip()} {(p.get('lastName') or '').strip()}".strip()


def is_upgrade(r):
    return "[upgrade]" in (r.get("ticketName") or "").lower()


def tier(r):
    t = (r.get("ticketName") or "").lower()
    if "super early" in t:
        return "SEB"
    if "early" in t:
        return "EB"
    return "OTHER"


def main():
    token = get_token()
    event_id = EVENT_ID or find_event(token)
    print(f"\nUsing event {event_id}")
    ev = get(token, f"https://api.bizzabo.com/v1/events/{event_id}")
    if ev.ok:
        print(f"Event name: {ev.json().get('name')}")

    regs = fetch_all(token, event_id)
    if regs:
        print(f"Registration fields: {sorted(regs[0].keys())}")
        print(f"properties keys: {sorted((regs[0].get('properties') or {}).keys())}")
    print(f"\nFetched {len(regs)} registrations")
    print("Validity:", dict(Counter((r.get('validity') or '?') for r in regs)))

    valid = [r for r in regs if (r.get("validity") or "").lower() == "valid"]

    print("\nValid registrations by ticket type (count · face price · total charged):")
    by_type = defaultdict(list)
    for r in valid:
        by_type[(r.get("ticketId"), r.get("ticketName"))].append(r)
    for (tid, name), rs in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
        prices = sorted({r.get("price") for r in rs if r.get("price") is not None})
        charged = sum(float(r.get("charge") or 0) for r in rs)
        print(f"  {len(rs):4d}  [{tid}] {name}  · price {prices} · charged {charged:,.2f}")

    print("\nAll ticket types incl. cancelled/invalid:")
    for k, v in Counter((r.get("ticketName"), r.get("validity")) for r in regs).most_common():
        print(f"  {v:4d}  {k[0]}  [{k[1]}]")

    upgrades = [r for r in valid if is_upgrade(r)]
    originals = [r for r in valid if not is_upgrade(r)]
    by_email, by_name = defaultdict(list), defaultdict(list)
    for r in originals:
        if holder_email(r):
            by_email[holder_email(r)].append(r)
        if holder_name(r):
            by_name[norm(holder_name(r))].append(r)

    rows, status_count = [], Counter()
    used_orig = Counter()
    for u in upgrades:
        em, nm = holder_email(u), norm(holder_name(u))
        cands = by_email.get(em, []) if em else []
        how = "email"
        if not cands and nm:
            cands, how = by_name.get(nm, []), "name"
        ebs = [c for c in cands if tier(c) in ("SEB", "EB")]
        if not cands:
            status = "NO_ORIGINAL"
        elif len(ebs) == 1 and how == "email":
            status = "OK"
        elif len(ebs) == 1 and how == "name":
            status = "NAME_ONLY_MATCH"
        elif len(ebs) > 1:
            status = "MULTIPLE_EB_ORIGINALS"
        else:
            status = "ORIGINAL_NOT_EB"
        status_count[status] += 1
        for c in ebs or cands:
            used_orig[c.get("id")] += 1
        orig = (ebs or cands)
        rows.append({
            "status": status, "match_by": how if cands else "",
            "holder_name": holder_name(u), "holder_email": em,
            "upgrade_reg_id": u.get("id"), "upgrade_order_id": u.get("orderId"),
            "upgrade_ticket": u.get("ticketName"), "upgrade_charge": u.get("charge"),
            "upgrade_buyer_email": buyer_email(u),
            "n_candidate_originals": len(cands),
            "orig_reg_ids": ";".join(str(c.get("id")) for c in orig),
            "orig_order_ids": ";".join(str(c.get("orderId")) for c in orig),
            "orig_tickets": ";".join(c.get("ticketName") or "" for c in orig),
            "orig_holder_names": ";".join(holder_name(c) for c in orig),
            "orig_buyer_emails": ";".join(buyer_email(c) for c in orig),
            "orig_charges": ";".join(str(c.get("charge")) for c in orig),
        })

    print(f"\nValid [Upgrade] registrations: {len(upgrades)}")
    print("Match status:", dict(status_count))
    shared = sum(1 for v in used_orig.values() if v > 1)
    print(f"Original tickets claimed by >1 upgrade: {shared}")

    eb_orig = [r for r in originals if tier(r) in ("SEB", "EB")]
    up_emails = {holder_email(u) for u in upgrades if holder_email(u)}
    print(f"\nValid SEB/EB (non-upgrade) tickets: {len(eb_orig)} "
          f"(SEB {sum(tier(r)=='SEB' for r in eb_orig)}, EB {sum(tier(r)=='EB' for r in eb_orig)})")
    print(f"  of which holder also has an [Upgrade]: {sum(holder_email(r) in up_emails for r in eb_orig)}")

    # Also: cancelled/invalid upgrades, for context
    inv_up = [r for r in regs if is_upgrade(r) and (r.get('validity') or '').lower() != 'valid']
    print(f"Non-valid [Upgrade] registrations: {len(inv_up)}")

    with open(OUT, "w", newline="") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(sorted(rows, key=lambda x: (x["status"] != "OK", x["status"], x["holder_name"])))
    print(f"\nWrote {len(rows)} rows to {OUT}")

    # Full export of every registration (valid + invalid) for offline matching.
    # Encrypted by the workflow before upload — the repo is public.
    with open("porto2027_all_regs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["reg_id", "order_id", "ticket_id", "ticket_name", "validity",
                    "ticket_status", "payment_status", "price", "charge", "discount",
                    "currency", "created", "registration_date", "swapped",
                    "holder_first", "holder_last", "holder_email",
                    "buyer_first", "buyer_last", "buyer_email"])
        for r in regs:
            p_, b = r.get("properties") or {}, r.get("billingAddress") or {}
            w.writerow([r.get("id"), r.get("orderId"), r.get("ticketId"), r.get("ticketName"),
                        r.get("validity"), r.get("ticketStatus"), r.get("paymentStatus"),
                        r.get("price"), r.get("charge"), r.get("discount"), r.get("currency"),
                        r.get("created"), r.get("registrationDate"), r.get("swapped"),
                        p_.get("firstName"), p_.get("lastName"), p_.get("email"),
                        b.get("firstName"), b.get("lastName"), b.get("email")])
    print(f"Wrote {len(regs)} rows to porto2027_all_regs.csv")


if __name__ == "__main__":
    main()

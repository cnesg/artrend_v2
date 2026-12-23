"""Auction-house result collectors (internal use; results stay publishable=0).

Every house module exposes

    HOUSE: str                                  # display name, e.g. "Christie's", "서울옥션"
    def harvest(f: Fetcher, since: dt.date, until: dt.date) -> Iterator[dict]

yielding one dict per lot of every sale that ENDED between `since` and `until` (inclusive) with these keys:

    house, sale_id, sale_name, location, sale_date (YYYY-MM-DD, the lot's own sale day),
    lot_number (str), artist (str|None), title (str|None), medium (str|None),
    est_low, est_high (float|None, native currency), currency (ISO, e.g. "USD", "KRW"),
    price (float|None, native), price_basis ("hammer" | "premium"), status ("sold" | "unsold" | "withdrawn"),
    url (lot or sale page), sale_sold_n, sale_offered_n (int|None; houses that list sold lots only report the sale counts)

The caller (auction_harvest.py) owns storage, FX and the run record. Modules never write files or databases.
"""
from __future__ import annotations

KEYS = ("house", "sale_id", "sale_name", "location", "sale_date", "lot_number", "artist", "title", "medium",
        "est_low", "est_high", "currency", "price", "price_basis", "status", "url", "sale_sold_n", "sale_offered_n")


def lot(**kw) -> dict:
    """A lot row with every contract key present (missing ones None)."""
    unknown = set(kw) - set(KEYS)
    if unknown:
        raise KeyError(f"unknown lot keys: {sorted(unknown)}")
    return {k: kw.get(k) for k in KEYS}

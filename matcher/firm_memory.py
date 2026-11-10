"""
Firm memory — what the firm's OTHER clients confirmed for the same caption.

Every client's confirmed mappings (data/clients/<CIN>/mappings.json, see
matcher.memory) are a record of a CS deciding "this caption, on this
statement, is this element". Read across clients, a caption every one of them
filed the same way is evidence for a new client's line — a proposal source
and a confidence signal, never a decision: nothing here is filed until this
client's CS confirms the line.

Read-only. Skipped: the current client (its own memory already outranks
everything), exclusions ("not filed" is not a mapping), records written
before statements were part of the key, and positional review labels (a
repeated caption or unnamed total keyed by its workbook row — another
client's row 45 means nothing here), and anything not confirmed by hand (provenance source "manual"). Captions only: no figure is
read.
"""

import os
import re
import json
import logging

from matcher.memory import ClientMemory

# app.services.review_labels' suffix for a caption that repeats in a statement
_POSITIONAL = re.compile(r" · [A-Z]+ row \d+\)?$")


class FirmMemory:
    def __init__(self, clients_root: str, db, skip_cin: str = None):
        self.clients_root = clients_root
        self.db = db
        self.skip_cin = skip_cin
        self._index = None                  # {memory key: {cin: element}}

    def _load(self) -> dict:
        index = {}
        try:
            cins = sorted(os.listdir(self.clients_root))
        except OSError:
            return index
        for cin in cins:
            path = os.path.join(self.clients_root, cin, "mappings.json")
            if cin == self.skip_cin or not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    maps = json.load(f).get("mappings", {})
                # only what a CS confirmed row by row: a bulk "confirm all
                # green" (source "matcher") is the model's pick unread, and
                # counting it would let the AI agree with itself
                mine = {key: rec["element"] for key, rec in maps.items()
                        if rec.get("section") and rec.get("element")
                        and (rec.get("provenance") or {}).get("source") == "manual"
                        and not _POSITIONAL.search(rec.get("label", ""))}
            except Exception:           # another client's unreadable memory
                logging.getLogger(__name__).warning(   # must not stop this filing
                    "firm memory: skipped unreadable %s", path)
                continue                # all of a file or none of it
            for key, element in mine.items():
                index.setdefault(key, {})[cin] = element
        return index

    def lookup(self, label: str, section: str, side: str = None):
        """(element, number of clients) when every other client that confirmed
        this caption on this statement chose the same element and it can sit
        on the row; else None. One client is enough to PROPOSE; backing a
        green needs matcher.confidence.FIRM_MIN_CLIENTS (see services._grade)."""
        if self._index is None:
            self._index = self._load()
        by_client = self._index.get(ClientMemory._key(label, section), {})
        elements = set(by_client.values())
        if len(elements) != 1:
            return None
        element = elements.pop()
        from app.services import element_fits_row   # lazy: services imports matcher
        if element_fits_row(self.db, element, section, side):
            return None
        return element, len(by_client)

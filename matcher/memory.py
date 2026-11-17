"""
Per-client mapping memory — deterministic layer that outranks the model.

Guardrail 4: if a client has a *confirmed* mapping for a normalized
line-item label, the LLM is never called. Year-two filings collapse to
near-deterministic replays of last year's confirmed decisions.

Guardrail 8: every decision is stored with provenance — source
(memory|matcher|manual), computed confidence, model + prompt hash, UTC
timestamp, and who confirmed it — and an append-only audit_log preserves
the full history for CS-liability defense and matcher-regression debugging.

Store: data/clients/<CIN>/mappings.json. Keys are "<statement>|<normalized
label>" so a mapping keeps matching across spacing/case/punctuation
variation, and the same caption on two statements ("Trade payables" on the
balance sheet AND in the cash flow) are two decisions, not one. Records
written before statements were part of the key (caption only) are offered
as an amber proposal on the balance sheet / P&L where the element's period
type fits — never in the cash flow — and file nothing until re-confirmed.

A company files its standalone and its consolidated statements separately
(two AOC-4 filings). The standalone decisions are the file's top level, as
they always were; the consolidated ones live under its "consolidated" key —
mappings, exclusions, derived totals, classifications and their audit log —
so a consolidated line never matches, overwrites or is filed from a
standalone confirmation. twin() reads the other nature's decisions: a
proposal source, never a confirmation (app.services.process_filing).
"""

import os
import json
import tempfile
from datetime import datetime, timezone

from matcher.normalize import normalize_label

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_CLIENTS = os.path.join(REPO_ROOT, "data", "clients")

SCHEMA_VERSION = "1.0"
VALID_SOURCES = {"memory", "matcher", "manual"}
STANDALONE = "standalone"
NATURES = (STANDALONE, "consolidated")      # a filing's nature of report (app.db)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ClientMemory:
    """Confirmed line-item -> element mappings for one client (by CIN).

    If `db` is provided, confirm() validates the element against taxonomy.db
    and refuses (LookupError) to store one that does not resolve — the
    memory can never become a back door for a non-existent element.
    """

    def __init__(self, cin: str, clients_root: str = DATA_CLIENTS, db=None,
                 nature: str = STANDALONE):
        if not cin:
            raise ValueError("cin is required")
        if nature not in NATURES:
            raise ValueError(f"unknown nature of report {nature!r}")
        self.cin = cin
        self.clients_root = clients_root
        self.db = db
        self.nature = nature
        self.dir = os.path.join(clients_root, cin)
        self.path = os.path.join(self.dir, "mappings.json")
        self._root = self._load()
        # every read and write below goes through _data: this nature's store
        self._data = self._root if nature == STANDALONE else self._root.setdefault(nature, {})
        for key in ("mappings", "classifications", "audit_log"):
            self._data.setdefault(key, [] if key == "audit_log" else {})

    def twin(self) -> "ClientMemory":
        """This company's decisions for its OTHER statements (standalone <->
        consolidated), to read from — what the CS confirmed there."""
        return ClientMemory(self.cin, self.clients_root, self.db,
                            nature=next(n for n in NATURES if n != self.nature))

    # ---- persistence ---------------------------------------------------
    def _load(self) -> dict:
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data.setdefault("cin", self.cin)
            data.setdefault("mappings", {})
            data.setdefault("classifications", {})
            data.setdefault("audit_log", [])
            return data
        return {"cin": self.cin, "version": SCHEMA_VERSION,
                "mappings": {}, "classifications": {}, "audit_log": []}

    def save(self):
        """Atomic write: temp file in the same dir, then os.replace. Only this
        nature's store is written from memory; the other's is taken from the
        file as it is now, so a save on one filing never puts back an older
        copy of the other's decisions.
        # ponytail: no lock — two saves of the SAME nature at once still race
        # (as before natures); a file lock if two people work one filing."""
        disk = self._load()
        if self.nature == STANDALONE:
            root = {k: v for k, v in self._root.items() if k not in NATURES}
            root.update({n: disk[n] for n in NATURES if n in disk and n != STANDALONE})
        else:
            root = {**disk, self.nature: self._data}
        self._root = root
        if self.nature == STANDALONE:
            self._data = root            # the same dict: later writes land in what is saved
        os.makedirs(self.dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(root, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    # ---- lookup (the deterministic fast path) --------------------------
    @staticmethod
    def _key(label: str, section: str = None) -> str:
        k = normalize_label(label)
        return f"{section}|{k}" if (section and k) else k

    _LEGACY_PERIOD = {"BS": "instant", "PL": "duration"}

    def _legacy(self, store: dict, label: str, section: str):
        """A caption-only record (pre-statement keys), only where it can't be
        the other statement's decision: BS/PL with a fitting period type."""
        rec = store.get(normalize_label(label))
        want = self._LEGACY_PERIOD.get(section)
        if rec is None or want is None:
            return None
        el = rec.get("element")
        if el and self.db is not None:
            e = self.db.element(el)
            if e is None or e["period_type"] != want:
                return None
        return rec

    def lookup(self, label: str, section: str = None, legacy: bool = False) -> dict:
        """Confirmed mapping record for a line of a statement, or None.
        Normalization-insensitive. legacy=True also returns a caption-only
        record from before statement keys (where it fits) — as a PROPOSAL
        only: such records were made without knowing the statement (and many
        by the old bulk confirm of amber rows), so they are never filed until
        the CS confirms the line again."""
        maps = self._data["mappings"]
        if not section:
            return maps.get(normalize_label(label))
        if self._key(label, section) in self._data.get("excluded", {}):
            return None                    # "not filed" on this statement wins
        rec = maps.get(self._key(label, section))
        if rec is None and legacy:
            rec = self._legacy(maps, label, section)
        return rec

    def element_for(self, label: str, section: str = None) -> str:
        rec = self.lookup(label, section)
        return rec["element"] if rec else None

    def has(self, label: str, section: str = None) -> bool:
        return self.lookup(label, section) is not None

    # ---- mutation ------------------------------------------------------
    def confirm(self, label: str, element: str, *, source: str = "manual",
                confidence: str = None, model: str = None,
                prompt_hash: str = None, confirmed_by: str = None,
                timestamp: str = None, save: bool = True,
                section: str = None, combine: bool = False) -> dict:
        """Record a confirmed mapping with full provenance. combine: the CS
        chose to file this line ADDED to another line of the same statement
        already confirmed under the same element (one fact, the sum)."""
        key = self._key(label, section)
        if not key:
            raise ValueError(f"label normalizes to empty: {label!r}")
        if source not in VALID_SOURCES:
            raise ValueError(f"source must be one of {VALID_SOURCES}")
        if self.db is not None and self.db.element(element) is None:
            raise LookupError(
                f"refusing to store mapping to {element!r}: not in taxonomy.db")
        ts = timestamp or _utc_now_iso()
        provenance = {
            "source": source,
            "confidence": confidence,
            "model": model,
            "prompt_hash": prompt_hash,
            "timestamp": ts,
            "confirmed_by": confirmed_by,
        }
        record = {"label": label, "element": element, "provenance": provenance}
        if section:
            record["section"] = section
        if combine:
            record["combine"] = True
        self._data["mappings"][key] = record
        self._data.get("excluded", {}).pop(key, None)    # a mapping supersedes it
        self._data["audit_log"].append(
            {"action": "confirm", "key": key, "label": label,
             "element": element, "provenance": provenance})
        if save:
            self.save()
        return record

    def exclude(self, label: str, *, confirmed_by: str, reason: str = "",
                timestamp: str = None, save: bool = True,
                section: str = None) -> dict:
        """Record a CS decision that a statement line is NOT filed (a working
        column's total, a duplicate subtotal…). Kept apart from mappings so it
        can never be read as one; audited; confirming the line later clears
        it. Generation treats an excluded line as resolved, an unconfirmed
        one as a blocker."""
        key = self._key(label, section)
        if not normalize_label(label):
            raise ValueError(f"label normalizes to empty: {label!r}")
        if not confirmed_by:
            raise ValueError("an exclusion needs the CS's name (confirmed_by)")
        rec = {"label": label, "reason": reason,
               "provenance": {"source": "manual", "confirmed_by": confirmed_by,
                              "timestamp": timestamp or _utc_now_iso()}}
        self._data.setdefault("excluded", {})[key] = rec
        self._data["mappings"].pop(key, None)
        self._data["audit_log"].append({"action": "exclude", "key": key,
                                        "label": label, "reason": reason,
                                        "provenance": rec["provenance"]})
        if save:
            self.save()
        return rec

    def confirm_derived(self, element: str, *, confirmed_by: str, values: dict = None,
                        timestamp: str = None, save: bool = True) -> dict:
        """The CS's decision that a required total the workbook doesn't print
        (e.g. TaxExpense) is filed as the sum of its confirmed parts (calc
        linkbase). Per client — it holds across years — and audited."""
        if not confirmed_by:
            raise ValueError("a derived total needs the CS's name (confirmed_by)")
        if self.db is not None and self.db.element(element) is None:
            raise LookupError(f"refusing to derive {element!r}: not in taxonomy.db")
        rec = {"source": "manual", "confirmed_by": confirmed_by,
               "timestamp": timestamp or _utc_now_iso(), "values": values or {}}
        derived = self._data.setdefault("derived", {})
        # the latest confirmation is what the screens show; every value-set
        # stays confirmed for the year it was made in (a second year's
        # confirmation must not unconfirm the first — Skynet 2023-24/2024-25)
        hist = self._data.setdefault("derived_history", {}).setdefault(element, [])
        if derived.get(element) and not any(
                h.get("values") == derived[element].get("values") for h in hist):
            hist.append(derived[element])
        derived[element] = rec
        if not any(h.get("values") == rec["values"] for h in hist):
            hist.append(rec)
        self._data["audit_log"].append({"action": "confirm_derived",
                                        "element": element, "provenance": rec})
        if save:
            self.save()
        return rec

    def derived_confirmed(self, element: str, values: dict = None) -> bool:
        """Confirmed — and, given the values computed now, for exactly those
        values (a derived total that changed needs confirming again). Each
        year's confirmed value-set stays valid, so confirming the next year
        does not unconfirm the last."""
        rec = self._data.get("derived", {}).get(element)
        if rec is None:
            return False
        if values is None or rec.get("values") == values:
            return True
        return any(h.get("values") == values
                   for h in self._data.get("derived_history", {}).get(element, []))

    def exclusion(self, label: str, section: str = None):
        """The CS's 'not filed' record — reason and who recorded it — or None.
        Shown on Review and at sign-off: a line left out of the filing is a
        decision the CS must be able to read back, with why."""
        ex = self._data.get("excluded", {})
        return ex.get(self._key(label, section) if section else normalize_label(label))

    def is_excluded(self, label: str, section: str = None) -> bool:
        return self.exclusion(label, section) is not None

    def remove(self, label: str, *, confirmed_by: str = None,
               timestamp: str = None, save: bool = True,
               section: str = None) -> bool:
        """Forget a mapping (e.g. CS corrected it). Recorded in the audit log."""
        key = self._key(label, section)
        rec = self._data["mappings"].pop(key, None)
        if rec is None:
            if self._data.get("excluded", {}).pop(key, None) is None:
                return False
            rec = {"element": None}                       # un-exclude
        self._data["audit_log"].append(
            {"action": "remove", "key": key, "label": label,
             "element": rec["element"],
             "provenance": {"timestamp": timestamp or _utc_now_iso(),
                            "confirmed_by": confirmed_by}})
        if save:
            self.save()
        return True

    # ---- dimensional classifications (note line -> axis members) -------
    def confirm_classification(self, label: str, element: str, members: dict, *,
                               confirmed_by: str = None, timestamp: str = None,
                               save: bool = True) -> dict:
        """Record a confirmed dimensional classification: a note line's element
        + one member per axis. Fails closed if the element or any member is
        absent from taxonomy.db."""
        key = normalize_label(label)
        if not key:
            raise ValueError(f"label normalizes to empty: {label!r}")
        if self.db is not None:
            bad = ([element] if self.db.element(element) is None else [])
            bad += [m for m in members.values()
                    if self.db.element(m.split(":")[-1]) is None]
            if bad:
                raise LookupError(f"absent from taxonomy.db: {bad}")
        ts = timestamp or _utc_now_iso()
        rec = {"label": label, "element": element, "members": dict(members),
               "provenance": {"source": "manual", "timestamp": ts,
                              "confirmed_by": confirmed_by}}
        self._data.setdefault("classifications", {})[key] = rec
        self._data["audit_log"].append(
            {"action": "classify", "key": key, "label": label,
             "element": element, "members": dict(members),
             "provenance": rec["provenance"]})
        if save:
            self.save()
        return rec

    def classification_lookup(self, label: str) -> dict:
        return self._data.get("classifications", {}).get(normalize_label(label))

    def classifications(self) -> dict:
        return dict(self._data.get("classifications", {}))

    # ---- introspection -------------------------------------------------
    def all(self) -> dict:
        """All confirmed mappings keyed by normalized label (copy)."""
        return dict(self._data["mappings"])

    @property
    def audit_log(self) -> list:
        return list(self._data["audit_log"])

    def __len__(self):
        return len(self._data["mappings"])

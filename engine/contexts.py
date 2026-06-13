"""
Data-driven context generation (HANDOFF Section 4.3).

The legacy build hardcoded Syed Modern's 125–160 contexts. Here contexts are
DERIVED from:
  - reporting periods: D_CY, I_CY, D_PY, I_PY, I_PPY;
  - explicit dimensional requirements pulled from taxonomy.db (axis_members);
  - typed dimensions (directors/auditors/related parties) supplied from the
    client profile.

Each Context exposes signature(), in the exact shape the diff harness emits,
so a generated context can be compared directly to a real filed one.
"""

from datetime import date
from dataclasses import dataclass, field
from typing import List, Optional, Tuple, Union

from engine.namespaces import resolve_qname, split_qname, CIN_SCHEME


@dataclass(frozen=True)
class ExplicitDim:
    axis: str        # QName, e.g. "in-gaap:ClassesOfShareCapitalAxis"
    member: str      # QName, e.g. "in-gaap:EquityShares1Member"


@dataclass(frozen=True)
class TypedDim:
    axis: str        # QName
    domain: str      # QName of the typed-domain element
    value: str       # the typed value (e.g. director index "1")


@dataclass
class ReportingPeriod:
    cy_start: date
    cy_end: date
    py_start: date
    py_end: date
    ppy_end: date    # opening instant for the previous year


@dataclass
class Context:
    id: str
    entity_cin: str
    period: Tuple                       # ("instant", date) | ("duration", start, end)
    dims: Tuple = ()                    # ExplicitDim / TypedDim
    entity_scheme: str = CIN_SCHEME

    def is_dimensional(self) -> bool:
        return bool(self.dims)

    def signature(self) -> Tuple:
        """(period_sig, frozenset(dim_sigs)) — identical structure to
        tests/regression/diff_instances._context_signatures, so generated and
        filed contexts compare directly."""
        kind = self.period[0]
        if kind == "instant":
            per = ("instant", _iso(self.period[1]))
        else:
            per = ("duration", _iso(self.period[1]), _iso(self.period[2]))
        dim_sigs = set()
        for d in self.dims:
            if isinstance(d, ExplicitDim):
                dim_sigs.add(("explicit", resolve_qname(d.axis),
                              resolve_qname(d.member)))
            else:
                dim_sigs.add(("typed", resolve_qname(d.axis),
                              resolve_qname(d.domain), str(d.value)))
        return (per, frozenset(dim_sigs))


def _iso(d) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


# ---------------------------------------------------------------- base
def base_periods(rp: ReportingPeriod) -> dict:
    return {
        "D_CY": ("duration", rp.cy_start, rp.cy_end),
        "I_CY": ("instant", rp.cy_end),
        "D_PY": ("duration", rp.py_start, rp.py_end),
        "I_PY": ("instant", rp.py_end),
        "I_PPY": ("instant", rp.ppy_end),
    }


def generate_base_contexts(rp: ReportingPeriod, cin: str) -> List[Context]:
    """The 5 standard period contexts every filing needs."""
    return [Context(id=k, entity_cin=cin, period=p)
            for k, p in base_periods(rp).items()]


# ---------------------------------------------------------------- explicit dims
def generate_explicit_dim_contexts(db, axis_qname: str, base_id: str,
                                   period: Tuple, cin: str,
                                   members: Optional[List[str]] = None
                                   ) -> List[Context]:
    """One context per member of `axis_qname`, at the given base period.
    Members come from taxonomy.db (axis_members) unless an explicit subset is
    passed. Member QNames are taken from the DB — never invented."""
    _, axis_local = split_qname(axis_qname)
    member_locals = members if members is not None else db.axis_members(axis_local)
    contexts = []
    for m in member_locals:
        e = db.element(m)
        if e is None:
            raise LookupError(f"axis member {m!r} not in taxonomy.db")
        contexts.append(Context(
            id=f"{m}_{base_id}", entity_cin=cin, period=period,
            dims=(ExplicitDim(axis=axis_qname, member=e["qname"]),)))
    return contexts


# ---------------------------------------------------------------- typed dims
def generate_typed_dim_contexts(db, axis_qname: str, base_id: str,
                                period: Tuple, cin: str,
                                values: List[Union[str, int]]) -> List[Context]:
    """One context per typed value (e.g. one per director). The typed domain
    is resolved from taxonomy.db via the axis's typed_domain_ref."""
    _, axis_local = split_qname(axis_qname)
    axis = db.element(axis_local)
    if axis is None:
        raise LookupError(f"axis {axis_qname!r} not in taxonomy.db")
    domain_local = axis.get("typed_domain_ref")
    if not domain_local:
        raise LookupError(f"axis {axis_qname!r} has no typed_domain_ref")
    domain = db.typed_domain(domain_local)
    if domain is None:
        raise LookupError(f"typed domain {domain_local!r} not in taxonomy.db")
    contexts = []
    for v in values:
        contexts.append(Context(
            id=f"{domain_local}_{axis_local}_{v}_{base_id}",
            entity_cin=cin, period=period,
            dims=(TypedDim(axis=axis_qname, domain=domain["qname"],
                           value=str(v)),)))
    return contexts

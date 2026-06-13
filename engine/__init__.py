"""XBRL instance engine (Phase 3).

Pure, DB-verified emission: contexts are derived data-driven from reporting
periods + the taxonomy's own dimensions; every emitted element, period type,
and unit is checked against taxonomy.db before it can appear in the output.
Ported from legacy/xbrl_generator per HANDOFF Section 4 (no module-level
state, mapping removed from the engine, dimensions in xbrli:scenario).
"""

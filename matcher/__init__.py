"""Constrained-retrieval matcher (Phase 2).

Pipeline: per-client memory (deterministic) -> retrieval over taxonomy.db
-> constrained LLM classification (choice by index only) -> computed
confidence. The LLM never free-generates an element name; every element
used anywhere must resolve in taxonomy.db.
"""

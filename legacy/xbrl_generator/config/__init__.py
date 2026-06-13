"""Configuration module for XBRL Generator."""

from .namespaces import (
    NAMESPACES,
    DEFAULT_TAXONOMY_URL,
    CIN_SCHEME,
    get_namespace,
    get_prefixed_name,
    parse_prefixed_name,
    build_nsmap,
)

__all__ = [
    "NAMESPACES",
    "DEFAULT_TAXONOMY_URL", 
    "CIN_SCHEME",
    "get_namespace",
    "get_prefixed_name",
    "parse_prefixed_name",
    "build_nsmap",
]

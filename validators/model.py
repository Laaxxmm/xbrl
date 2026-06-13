"""Validation finding + report model."""

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class Severity(str, Enum):
    ERROR = "error"        # blocks generation (fail closed, Guardrail 7)
    WARNING = "warning"    # "look at this"
    INFO = "info"


@dataclass
class Finding:
    code: str                       # machine-readable rule id
    severity: Severity
    message: str                    # plain-English, jump-to-fix friendly
    element: Optional[str] = None
    context_id: Optional[str] = None
    detail: dict = field(default_factory=dict)


@dataclass
class ValidationReport:
    findings: List[Finding] = field(default_factory=list)

    def add(self, code, severity, message, element=None, context_id=None, **detail):
        self.findings.append(Finding(code, severity, message, element,
                                     context_id, detail))

    def extend(self, findings):
        self.findings.extend(findings)

    @property
    def errors(self):
        return [f for f in self.findings if f.severity == Severity.ERROR]

    @property
    def warnings(self):
        return [f for f in self.findings if f.severity == Severity.WARNING]

    @property
    def infos(self):
        return [f for f in self.findings if f.severity == Severity.INFO]

    @property
    def is_clean(self) -> bool:
        """No ERROR-severity findings — safe to generate."""
        return not self.errors

    def codes(self) -> set:
        return {f.code for f in self.findings}

    def summary(self) -> str:
        return (f"{len(self.errors)} errors, {len(self.warnings)} warnings, "
                f"{len(self.infos)} info")

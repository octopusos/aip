"""Evidence Store — immutable audit records per AIP-1 §3.4."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from aip_runtime.models import Evidence


class EvidenceStore:
    """Append-only evidence store.

    AIP-1 §3.4.1 guarantees:
    - Immutable: records cannot be modified after creation.
    - Complete: every invocation produces exactly one record.
    - Auditable: enough info to answer who/what/when/why/cost.
    """

    def __init__(self) -> None:
        self._records: dict[str, Evidence] = {}  # evidence_id → Evidence

    def record(self, evidence: Evidence) -> None:
        """Append an evidence record. Raises if evidence_id already exists."""
        if evidence.evidence_id in self._records:
            raise ValueError(
                f"Evidence {evidence.evidence_id} already exists (immutability violated)"
            )
        self._records[evidence.evidence_id] = evidence

    def get(self, evidence_id: str) -> Evidence | None:
        return self._records.get(evidence_id)

    def get_by_invocation(self, invocation_id: str) -> Evidence | None:
        for ev in self._records.values():
            if ev.invocation_id == invocation_id:
                return ev
        return None

    def query(
        self,
        *,
        capability_id: str = "",
        actor_id: str = "",
        status: str = "",
        risk_tier: str = "",
        limit: int = 100,
    ) -> list[Evidence]:
        """Query evidence records with optional filters."""
        results = []
        for ev in self._records.values():
            if capability_id and ev.capability_id != capability_id:
                continue
            if actor_id and ev.actor.actor_id != actor_id:
                continue
            if status and ev.status != status:
                continue
            if risk_tier and ev.risk_tier != risk_tier:
                continue
            results.append(ev)
            if len(results) >= limit:
                break
        return results

    def count(self) -> int:
        return len(self._records)

    @staticmethod
    def compute_digest(data: dict[str, Any]) -> str:
        """Compute SHA-256 digest of a dict for input_digest / output_digest."""
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
        h = hashlib.sha256(canonical.encode()).hexdigest()
        return f"sha256:{h}"

"""Capability Registry — resolves capability IDs with version resolution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aip_runtime.models import Capability, ExecutionBinding, Lifecycle


class CapabilityRegistry:
    """In-memory capability registry with version resolution per AIP-1 §3.1.5."""

    def __init__(self) -> None:
        # key: (capability_id, version)
        self._capabilities: dict[tuple[str, str], Capability] = {}

    def register(self, capability: Capability) -> None:
        """Register a capability. Overwrites if same id+version exists."""
        key = (capability.capability_id, capability.version)
        self._capabilities[key] = capability

    def get(self, capability_id: str, version: str = "") -> Capability | None:
        """Resolve a capability per AIP-1 §3.1.5.

        If version is provided: exact match.
        If version is omitted: latest non-deprecated active version.
        """
        if version:
            return self._capabilities.get((capability_id, version))

        # Find all versions of this capability
        candidates = [
            cap for (cid, _), cap in self._capabilities.items()
            if cid == capability_id and cap.lifecycle.status != "deprecated"
        ]
        if not candidates:
            return None

        # Prefer active > staged > shadow
        status_priority = {"active": 0, "staged": 1, "shadow": 2}
        candidates.sort(
            key=lambda c: (
                status_priority.get(c.lifecycle.status, 99),
                -c.major_version,
                -c.minor_version,
            )
        )
        return candidates[0]

    def list_all(self) -> list[Capability]:
        """Return all registered capabilities."""
        return list(self._capabilities.values())

    def unregister(self, capability_id: str, version: str) -> bool:
        """Remove a capability. Returns True if it existed."""
        key = (capability_id, version)
        if key in self._capabilities:
            del self._capabilities[key]
            return True
        return False

    def load_from_json(self, path: str | Path) -> Capability:
        """Load a capability from a JSON file and register it."""
        with open(path) as f:
            data = json.load(f)
        cap = _capability_from_dict(data)
        self.register(cap)
        return cap

    def load_directory(self, directory: str | Path) -> list[Capability]:
        """Load all .json files from a directory as capabilities."""
        directory = Path(directory)
        loaded = []
        for p in sorted(directory.glob("*.json")):
            try:
                loaded.append(self.load_from_json(p))
            except (json.JSONDecodeError, KeyError):
                continue
        return loaded


def _capability_from_dict(data: dict[str, Any]) -> Capability:
    """Parse a capability JSON dict into a Capability dataclass."""
    execution = None
    if "execution" in data:
        ex = data["execution"]
        execution = ExecutionBinding(
            type=ex.get("type", "internal"),
            endpoint=ex.get("endpoint", ""),
            method=ex.get("method", ""),
            config=ex.get("config", {}),
        )

    lifecycle = Lifecycle()
    if "lifecycle" in data:
        lc = data["lifecycle"]
        lifecycle = Lifecycle(
            status=lc.get("status", "active"),
            promoted_at=lc.get("promoted_at"),
            deprecated_at=lc.get("deprecated_at"),
            successor=lc.get("successor"),
        )

    return Capability(
        capability_id=data["capability_id"],
        version=data["version"],
        description=data.get("description", ""),
        risk_tier=data["risk_tier"],
        input_schema=data.get("input_schema", {}),
        output_schema=data.get("output_schema", {}),
        owner=data.get("owner", ""),
        tags=tuple(data.get("tags", [])),
        constraints=data.get("constraints", {}),
        auth_requirements=data.get("auth_requirements", {}),
        execution=execution,
        lifecycle=lifecycle,
    )

from __future__ import annotations

from didwhat.adapters.agy import AgyAdapter
from didwhat.adapters.base import BaseAdapter
from didwhat.adapters.claude import ClaudeAdapter
from didwhat.adapters.codex import CodexAdapter
from didwhat.adapters.dsh import DshAdapter
from didwhat.adapters.opencode import OpenCodeAdapter, ZCodeAdapter
from didwhat.adapters.orca import OrcaAdapter
from didwhat.adapters.pi import PiAdapter
from didwhat.models import SourceDescriptor

ADAPTER_REGISTRY: dict[str, type[BaseAdapter]] = {
    "codex": CodexAdapter,
    "opencode": OpenCodeAdapter,
    "zcode": ZCodeAdapter,
    "dsh": DshAdapter,
    "pi": PiAdapter,
    "agy": AgyAdapter,
    "claude": ClaudeAdapter,
    "orca": OrcaAdapter,
}


def create_adapter(descriptor: SourceDescriptor) -> BaseAdapter | None:
    if not descriptor.adapted:
        return None
    cls = ADAPTER_REGISTRY.get(descriptor.tool)
    if cls is None:
        return None
    return cls(descriptor)

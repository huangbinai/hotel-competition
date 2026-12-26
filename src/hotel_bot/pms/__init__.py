"""Pluggable PMS adapter layer (Phase 1 embedded SQLite implementation)."""

from .adapter import EmbeddedPmsAdapter, PmsAdapter

__all__ = ["EmbeddedPmsAdapter", "PmsAdapter"]

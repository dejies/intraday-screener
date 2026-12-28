"""The strategies and their registry: a new one is a class with a `key`, registered here and given defaults in config.py."""
from .base import Answer, SetupStrategy
from .breakouts import MorningBreakout, VolumeBreakout
from .pullback import PullbackContinuation

REGISTRY = {c.key: c for c in (MorningBreakout, PullbackContinuation, VolumeBreakout)}


def create_all() -> dict[str, SetupStrategy]:
    return {k: c() for k, c in REGISTRY.items()}


__all__ = ["Answer", "SetupStrategy", "REGISTRY", "create_all", "MorningBreakout", "PullbackContinuation", "VolumeBreakout"]

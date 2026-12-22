"""Stop-loss and target levels: a plugin of the screener, OFF until you switch it on.

For every listed stock with a direction it suggests an entry, a stop-loss, one or two targets, the RRR and a confidence
score, by five stop-loss and four target methods, chosen by hand or automatically. Suggestions only: it never places,
changes or cancels an order. It reads the screener's shared data and changes nothing in it. See docs/risk-levels.md.
"""
from .plugin import RiskManagementPlugin

__all__ = ["RiskManagementPlugin"]

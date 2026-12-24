"""News Intelligence: which news events matter, which NSE-listed companies they may concern and whether the market reacts.

A plugin of the screener, switched on and off while the app runs (NEWS_ENABLED). Rules, not a language model: everything
runs on this computer and nothing about you is sent anywhere. It never places an order. See docs/news-intelligence.md.
"""
from .plugin import NewsIntelligencePlugin

__all__ = ["NewsIntelligencePlugin"]

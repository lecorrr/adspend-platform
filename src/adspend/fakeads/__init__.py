"""A local stand-in for the Google Ads, Meta, TikTok and NBU APIs, serving synthetic results.

The connectors cannot tell it from the real APIs: same paths, same JSON, same error envelopes.
"""

from adspend.fakeads.app import Failures, create_app

__all__ = ["Failures", "create_app"]

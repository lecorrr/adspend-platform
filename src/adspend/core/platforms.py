from enum import StrEnum


class Platform(StrEnum):
    GOOGLE_ADS = "google_ads"
    META = "meta"
    TIKTOK = "tiktok"

    @property
    def label(self) -> str:
        """The platform's name as people write it, for pages and invoices."""
        return _LABELS[self]


_LABELS = {Platform.GOOGLE_ADS: "Google Ads", Platform.META: "Meta", Platform.TIKTOK: "TikTok"}

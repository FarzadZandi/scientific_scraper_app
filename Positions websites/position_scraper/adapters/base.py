"""Adapter base class."""
from __future__ import annotations

import re
from collections import Counter

from ..http import Http
from ..models import Position
from ..profile import TYPE_TITLE, Profile, classify, fold

DOCTORAL_TYPES = ("PhD", "Predoc", "WiMi (PhD possible)")


class Adapter:
    kind = "base"

    def __init__(self, source: dict, http: Http, profile: Profile, settings: dict, log=print):
        self.source = source
        self.params = source.get("params") or {}
        self.http = http
        self.profile = profile
        self.settings = settings
        self.log = log
        self.sid = source["id"]
        self.sname = source.get("name", self.sid)
        # what the site listed and why ads were left out before a Position was made (shown per source)
        self.listed: int | None = None
        self.dropped: Counter = Counter()

    def fetch(self) -> list[Position]:
        raise NotImplementedError

    # helpers -----------------------------------------------------------
    def drop(self, reason: str, n: int = 1):
        if n > 0:
            self.dropped[reason] += n

    def pos(self, **kw) -> Position:
        return Position(source_id=self.sid, source_name=self.sname, **kw)

    def looks_relevant(self, text: str, need_type: bool = True) -> bool:
        """Cheap pre-filter before fetching a detail page: PhD-type words and any field term."""
        t = fold(text.replace("-", " ").replace("_", " "))
        type_ok = any(re.search(x, t) for _, pats in TYPE_TITLE[:2] for x in pats) or \
            bool(re.search(r"\bpromotion\b", t))
        field_ok = any(rx.search(t) for _, _, rx in self.profile.terms)
        return field_ok and (type_ok or not need_type)

    def looks_doctoral(self, text: str) -> bool:
        """A title (or the words of an ad's address) that names a doctoral post, a predoc or a German research post
        that usually allows a doctorate. Such ads are opened in the order of their fit, and listed even when their
        page is not opened (ranking instead of keep-or-drop)."""
        t = " ".join(text.replace("-", " ").replace("_", " ").split())
        typ = classify(Position(source_id=self.sid, source_name=self.sname, title=t, url=""))
        return typ in DOCTORAL_TYPES or bool(re.search(r"\b(promotionsstellen?|promotionsstelle|doktorand\w*)\b", fold(t)))

    def rank(self, texts: list[str]) -> list[float]:
        """Fit of each title to the field (words engine, before any ad page is opened); 1/0 by keyword without a
        fit scorer."""
        fit = getattr(self.profile, "fit", None)
        if fit is not None:
            return fit.rank_titles(texts)
        return [1.0 if any(rx.search(fold(t)) for _, _, rx in self.profile.terms) else 0.0 for t in texts]

    @property
    def max_details(self) -> int:
        return int(self.params.get("max_details", self.settings.get("max_details_per_source", 60)))

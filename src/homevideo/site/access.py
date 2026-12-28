"""Who may see what on the family site.

Every item can carry a rule an admin chose (``Store.visibility``), keyed
``scene:<scene id>``, ``photo:<faces.db media id>``, ``media:<movie/series/
episode id>``, ``doc:<id>`` or ``recipe:<folder name>``:

- ``private``: only the logins listed (the admin who set it);
- ``logins``: the chosen logins and the admin who set it;
- ``family``: every login.

Without a rule, tape scenes and movies/series are for everyone, and photos,
documents and recipes only for admins. A login that may not see an item gets no hint of
it: the item is left out of lists, counts and covers, and its URLs answer 404.

A photo, document or recipe can belong to a login (``Store.owners``): what someone in
the family added is theirs. Its owner alone chooses who else sees it, and without a rule
it is private. The keeper (``Store.keeper``: whoever looks after the server, and could open
its files there anyway) sees it whatever the rule says, and the page says so by name
wherever it says "private". Any other admin sees it only when it is shared with them.

People can carry a rule too (``person:<faces.db person id>``; no rule = everyone).
A login left out of it is never sent that person: not their name on a video, photo
or document, not their faces, page or place in the family tree (``App.hidden_people``).
The videos and photos they are in stay as visible as their own rules say.

A login can be for movies and TV shows only (``users.movies_only``). Then nothing else
here is theirs to see, whatever a rule says: what is shared with everyone is shared with
the family, not with them. ``Access`` answers so for each item, and before that the
request handler refuses every address that isn't one of theirs (``web/moviesonly.py``).
"""

from __future__ import annotations

# Kinds of item whose default (no rule) is "everyone"; any other kind defaults
# to admins only.
OPEN_KINDS = ("scene", "media", "person")


class Access:
    """One login's view of the visibility rules (made per request)."""

    def __init__(self, rules: dict[str, dict], user: dict | None,
                 owners: dict[str, str] | None = None, keeper: str | None = None,
                 store=None, state: int | None = None, deleted=()):
        self.rules = rules
        self.owners = owners or {}
        self.deleted = deleted  # (by its owner: nobody's to see, theirs neither)
        self.keeper = keeper
        self.user = user or {}
        self.username = self.user.get("username")
        self.movies_only = bool(self.user.get("movies_only"))
        self.admin = bool(self.user.get("is_admin")) and not self.movies_only
        # (``state``: `Store.visibility_state` from before the rules were read.)
        self._store, self._state, self._latest = store, state, (None, {})

    def came_since(self, item: str) -> bool:
        """Whether an item that is nobody's by these rules became somebody's after they
        were read: a request can list something that was added while it was running,
        and without its owner it would look like any admin's to see."""
        if self._store is None:
            return False
        now = self._store.visibility_state()
        if now is not None and now == self._state:
            return False
        if now is None or now != self._latest[0]:
            self._latest = (now, self._store.owners())
        return item in self._latest[1]

    def allowed(self, rule: dict) -> bool:
        return rule["level"] == "family" or self.username in (rule.get("logins") or [])

    def can_see(self, item: str) -> bool:
        if item in self.deleted or self.movies_only and not item.startswith("media:"):
            return False
        rule, owner = self.rules.get(item), self.owners.get(item)
        if owner is not None:
            return (self.username is not None and self.username in (owner, self.keeper)
                    or rule is not None and self.allowed(rule))
        if rule is not None:
            return self.allowed(rule)
        kind = item.split(":", 1)[0]
        return kind in OPEN_KINDS or self.admin and not self.came_since(item)

    def may_share(self, item: str) -> bool:
        """Whether this login chooses who sees the item: its owner, or an admin when
        it is nobody's."""
        owner = self.owners.get(item)
        if item in self.deleted or self.movies_only:
            return False
        return self.admin and not self.came_since(item) if owner is None else self.username == owner

    def scene(self, sid: str) -> bool:
        return self.can_see(f"scene:{sid}")

    def photo(self, media_id: int) -> bool:
        return self.can_see(f"photo:{media_id}")

    def media(self, item_id: str) -> bool:
        return self.can_see(f"media:{item_id}")

    def hidden_scenes(self) -> frozenset[str]:
        """Scene ids this login may not see (only scenes with a rule can be; for a
        ``movies_only`` login it is all of them: ask that first)."""
        return frozenset(item[6:] for item, rule in self.rules.items()
                         if item.startswith("scene:") and not self.allowed(rule))

    def hidden_persons(self) -> frozenset[int]:
        """faces.db person ids this login may not see (only people with a rule can be)."""
        return frozenset(int(item[7:]) for item, rule in self.rules.items()
                         if item.startswith("person:") and item[7:].isdigit()
                         and not self.allowed(rule))

    def rule(self, item: str) -> dict | None:
        """The rule on an item, for whoever may set it; None for anyone else."""
        if not self.may_share(item):
            return None
        rule = self.rules.get(item)
        if rule is None and item in self.owners:
            return {"level": "private", "logins": [self.username]}
        return rule and {"level": rule["level"], "logins": rule["logins"]}

"""How the server is doing (homevideo.site.status), for admins. One part of ``App``
(homevideo.site.app)."""

from __future__ import annotations

from pathlib import Path

from .. import understanding
from ..status import NO_ANSWER, NOTES, Asking, disks, job_state, last_backup, measure, read_notes


class ServerStatus:
    """The Manage page's Server tab."""

    def _kept(self) -> list[tuple[str, Path]]:
        """Where the library is kept: (what, folder)."""
        media = self.media
        lists = [("videos", self.library.folders()),
                 ("photos", self.photos and self.photos.roots),
                 ("documents", self.items and self.items.roots),
                 ("recipes", self.recipes and self.recipes.roots),
                 ("movies and TV", media and [media.own.root]),
                 ("uploads", self.uploads and [self.uploads.root]),
                 ("light versions", media and media.streams and [media.streams.root]),
                 ("phone copies", media and media.downloads and media.downloads.root and [media.downloads.root])]
        return [(what, Path(folder)) for what, folders in lists for folder in folders or ()]

    def server_status(self) -> dict:
        """GET /api/admin/status: ``disks`` (``status.disks``) and ``away``, what is kept
        where nothing answered; ``backup`` (None: not set up; {"away": true}: can't be
        read now); ``jobs``; ``busy``: titles being converted, copies and uploads waiting, and
        the added photos this login may see whose faces were not looked for yet (``faces``:
        {"waiting", "failed", "trouble"}; None: that is off)."""
        here = Path(self.store.path).resolve().parent
        notes = read_notes(here / NOTES)
        kept, streams = self._kept(), self.media and self.media.streams
        jobs = [j for j in notes.get("jobs") or [] if isinstance(j, dict)] if isinstance(notes.get("jobs"), list) else []
        backup = notes.get("backup") if isinstance(notes.get("backup"), str) else None
        ask = {"own": lambda: measure(here)}
        ask |= {f"disk {folder}": lambda folder=folder: measure(folder) for _, folder in kept}
        ask |= {f"job {n}": lambda job=job: job_state(job) for n, job in enumerate(jobs)}
        if backup:
            ask["backup"] = lambda: last_backup(Path(backup))
        if self.uploads:
            ask["uploads"] = lambda: ([u["stage"] for u in self.uploads.listed()], self.uploads.importer())
        if streams:
            ask["streams"] = lambda: self._found(streams.making())
        if self.media and self.media.downloads:
            ask["copies"] = self._copies
        said = {k: None if v is NO_ANSWER else v for k, v in self._asking(ask).items()}
        faces, new_faces = None, self.added and self.added.new_faces
        if new_faces:
            sees = self.photo_test()
            left = [given_up for mid, given_up in new_faces.waiting().items() if sees(mid)]
            faces = {"waiting": left.count(False), "failed": left.count(True), "trouble": new_faces.trouble}
        found = [(what, said[f"disk {folder}"]) for what, folder in kept]
        stages, importer = said.get("uploads") or ([], None)
        copying, waiting = said.get("copies") or ([], 0)
        return {
            "storage": str(notes.get("storage") or "Storage"),
            "disks": disks([(what, m) for what, m in found if m], said["own"]),
            "away": list(dict.fromkeys(what for what, m in found if not m)),
            "backup": (said["backup"] or {"away": True}) if backup else None,
            "jobs": [said[f"job {n}"] or {"name": str(job.get("name") or "A job"), "state": "unknown",
                                          "started": None, "ended": None} for n, job in enumerate(jobs)],
            "busy": {"streams": self._titles(said.get("streams") or []),
                     "copies": self._titles(copying), "copies_waiting": waiting,
                     "uploads": {s: stages.count(s) for s in ("sending", "ready", "working", "stopped")},
                     "importer": importer, "faces": faces},
        }

    def understood(self) -> dict:
        """GET /api/admin/understanding: how much of the library each tool has read
        (homevideo.site.understanding), by kind: {"at", "readers": [{"reader", "kinds":
        {kind: {"total", "read", "nothing": read, with nothing in it, "failed"}}}]}. Only
        what this login may see is counted. ``readers`` is empty while there is no record;
        ``warming``: the photos are still being gathered."""
        path = understanding.beside(self.store.path)
        if not path.is_file():
            return {"at": None, "readers": []}
        found = understanding.coverage(path)
        self.library.refresh()
        photos = self.visible_photos(wait=False)
        keys = {understanding.TAPE: [f"scene:{sid}" for sid, s in self.visible_scenes() if not s.get("blank")],
                understanding.CLIP: [f"photo:{p['id']}" for p in photos if p.get("clip")],
                understanding.PHOTO: [f"photo:{p['id']}" for p in photos if not p.get("clip")],
                understanding.PAPER: [i["key"] for i in self.visible_items() if i["kind"] == "document"]}
        out = []
        for reader, kinds in understanding.READERS.items():
            states = found["readers"][reader]
            counts = {}
            for kind in kinds:
                if keys[kind]:
                    said = [states.get(k) for k in keys[kind]]
                    counts[kind] = {"total": len(said), "read": said.count("done") + said.count("nothing"),
                                    "nothing": said.count("nothing"), "failed": said.count("failed")}
            if counts:
                out.append({"reader": reader, "kinds": counts})
        return {"at": found["at"], "readers": out,
                **({"warming": True} if self.photos and not self.photos.ready() else {})}

    def _copies(self) -> tuple[list, int]:
        """The phone copies being made, and how many wait. Only while ``Asking``: what
        knows is locked while another request looks for a copy on its disk."""
        ids, waiting = self.media.downloads.busy()
        return self._found(ids), waiting

    def _found(self, ids: list[str]) -> list[tuple[str, dict | None, dict | None]]:
        """(id, the item, its show). Only while ``Asking``: an extra is looked up in its
        movie's folder."""
        items = [(item_id, self.media.item(item_id)) for item_id in ids]
        return [(item_id, item, self.media.item(item["series"]) if item and item.get("series") else None)
                for item_id, item in items]

    def _titles(self, found: list[tuple[str, dict | None, dict | None]]) -> list[str]:
        """What these movies, episodes and extras are called, for this login (one it may
        not see, or that is gone, is only "something")."""
        out = []
        for item_id, item, show in found:
            out.append("something" if not item or not self.media_visible(item_id, item)
                       else f"{show['title']}: {item['title']}" if show else item["title"])
        return out

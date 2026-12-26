"""The library's map: where each video and photo was taken.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations


class Map:
    """Points for the map."""

    def map_payload(self) -> dict:
        """GET /api/map: what the page needs to put the library on a map. The page
        already holds every item it may show; this adds where they are:

        * ``towns``: {area: [lat, lon]} for the areas on the videos this login may
          see that the town list (serve --places) knows; a video with only an area
          stands on its town's middle, marked approximate on the page;
        * ``photos``: {media id: [lat, lon]} the GPS point read from a photo's (or
          phone video's) own file by photo-places, for every photo this login may
          see (a photo shared with someone may show
          them where it was taken on the map; the grid's town filter and the info
          panel's point stay for admins);
        * ``tiles``: whether the site serves map pictures (serve --map-tiles), and
          ``credit``, the line the map must show for them.

        A video's own map point (its "GPS" edit) is already in /api/library."""
        towns = {}
        for area in self.used_places():
            at = self.places.locate(area)
            if at is not None:
                towns[area] = [round(at[0], 4), round(at[1], 4)]
        acc = self.access()
        admin = acc is None or acc.admin
        photos = {}
        seen = self.visible_photos(wait=False) if self.photos_on() else []
        if seen:
            points = self.store.photo_points()
            for p in seen:
                at = points.get(p["id"])
                if at is not None:
                    photos[p["id"]] = [round(at[0], 5), round(at[1], 5)]
        if admin and seen:
            # Admins' photo rows carry their town as their area: those towns are
            # placed too (a row whose own point is missing still stands there);
            # only the towns of photos this login may see.
            by_photo = self.store.photo_towns()
            mine = {by_photo[p["id"]] for p in seen if p["id"] in by_photo}
            for town in mine - set(towns):
                at = self.places.locate(town)
                if at is not None:
                    towns[town] = [round(at[0], 4), round(at[1], 4)]
        out = {"towns": towns, "photos": photos, "tiles": self.tiles is not None,
               "credit": self.tiles.credit if self.tiles is not None else ""}
        if self.photos_on() and not self.photos.ready():
            out["warming"] = True  # photos still being gathered: ask again shortly
        return out

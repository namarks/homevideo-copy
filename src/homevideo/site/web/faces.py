"""Changes to faces on a video: naming one, drawing a box, naming look-alikes.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations


class FaceEdits:
    """Changes to faces."""

    def face_edit(self, parts: list[str], user: dict):
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        if self.app.faces is None and parts != ["api", "faces", "undo"]:
            # (Undo also takes back People-page renames, which need no faces.)
            return self.error(404, "faces are not set up on this site")
        data = self.read_json()
        if data is None:
            return
        who = user["username"]
        if parts == ["api", "faces", "undo"]:
            batch = str(data.get("batch") or "")
            owners = set()
            if self.app.faces is not None:
                with self.app.faces.connect() as db:
                    owners = {r[0] for r in db.execute(
                        "SELECT username FROM face_history WHERE batch = ? UNION "
                        "SELECT username FROM person_history WHERE batch = ? UNION "
                        "SELECT username FROM edit_history WHERE batch = ?",
                        (batch, batch, batch))}
            # (A batch the faces database knows is listed in Recent changes: the
            # People lists put back below follow it.)
            follows = batch if owners else None
            renamed = self.app.people_undo.get(batch)
            if renamed:
                owners.add(renamed["user"])
            if not owners or self.app.out_of_reach(batch=batch):
                return self.error(404, "nothing to undo")
            if owners != {who} and not user["is_admin"]:
                return self.error(403, "you can only undo your own changes")
            undone, faces = 0, []
            before = self.app.people_index()  # who was called what, before this
            if self.app.faces is not None:
                try:
                    undone = self.app.faces.undo(batch, who)
                except RuntimeError as exc:
                    return self.error(409, str(exc))
                # Faces this undo gave a name back to (e.g. undoing a correction).
                with self.app.faces.connect() as db:
                    ids = {r[0] for r in db.execute(
                        "SELECT DISTINCT face_id FROM face_history WHERE batch = ?",
                        (batch,))}
                    # A rename touches no face rows, but every face of the person
                    # (including ones named after the rename) now carries the old name.
                    ids |= {r[0] for r in db.execute(
                        "SELECT f.id FROM face f JOIN person_history h "
                        "ON f.person_id = h.person_id WHERE h.batch = ? "
                        "AND f.deleted_at IS NULL", (batch,))}
                faces = [f for f in map(self.app.faces.face, sorted(ids)) if f]
            scene = self.app.visible_scene(str(data.get("scene") or ""))
            out = {"undone": undone}
            back = [f["name"] for f in faces if f["name"]]
            others = []
            if renamed:  # a rename on the People page: put the People lists back
                self.app.people_undo.pop(batch, None)
                others = self.app.undo_rename(renamed, who, follows)
                back.append(renamed["old"])
                out["items_changed"] = len(renamed.get("items", []))
            if scene is not None and self.app.faces is not None:
                self.app.sync_people(scene["id"], scene, who, back, follows)
            # A group naming (or the People page) may have reached other videos too.
            synced = self.app.sync_paths({f["path"] for f in faces}, who, back,
                                         skip=scene["id"] if scene else None, follows=follows)
            if self.app.photos is not None:  # a photo's faces show the undo at once
                self.app.photos.refresh_paths({f["path"] for f in faces})
            # (People who share a name may be told apart another way again.)
            others = others + [s for s in self.app.shown_many(
                self.app.labels_moved(before, who, follows))
                if all(s["id"] != o["id"] for o in others)]
            seen = {s["id"] for s in synced}
            out["others"] = synced + [s for s in others if s["id"] not in seen]
            if scene is not None:
                out["scene"] = self.app.shown_out(scene)
                out["scene"]["comments"] = self.app.store.comments().get(scene["id"], [])
                out["scene"]["on_faces"] = self.app.scene_names(scene)
            return self.send_json(out)
        if parts == ["api", "faces", "group"]:
            return self.face_group(data, user)
        if parts[:2] == ["api", "scenes"]:
            sid = parts[2]
        else:
            sid = str(data.get("scene") or "")
        scene = self.app.visible_scene(sid)
        if scene is None:
            return self.error(404, "no such scene")
        name = data.get("name")
        if name is not None:
            name = " ".join(str(name).split())[:80]
            if not name:
                return self.error(400, "a name is needed")
            # The spelling everyone already uses wins ("gilbert" -> "Gilbert"), and a
            # maiden or other name means that person.
            name = self.app.spelling(name, scene)
        group = None
        try:
            if parts[:2] == ["api", "scenes"]:  # a box drawn by a person
                box = data.get("box")
                if not (isinstance(box, list) and len(box) == 4):
                    return self.error(400, "box must be [x1, y1, x2, y2] (fractions)")
                if data.get("frame_ms") is not None:
                    if not scene.get("_video"):
                        return self.error(400, "this scene has no video file")
                    media, frame_ms = str(scene["_video"]), int(data["frame_ms"])
                    kind = "video"
                else:
                    stills = self.app.still_paths(scene)
                    i = data.get("still")
                    if not isinstance(i, int) or not 0 <= i < len(stills):
                        return self.error(400, "no such still")
                    media, frame_ms, kind = stills[i], None, "image"
                    self.app.still_media(media)
                face_id, batch = self.app.faces.add_face(media, box, who, name=name,
                                                         frame_ms=frame_ms, media_kind=kind)
            else:
                if len(parts) != 3 or not parts[2].isdigit():
                    return self.error(404, "not found")
                before = self.app.face_scene(scene, int(parts[2]))
                if before is None:
                    return self.error(404, "no such face on this video")
                face_id = int(parts[2])
                if data.get("remove"):  # a wrong box: take it away (Undo puts it back)
                    batch = self.app.faces.remove_face(face_id, who)
                    self.app.sync_people(sid, scene, who, [], batch)
                    shown = self.app.shown_out(scene)
                    shown["comments"] = self.app.store.comments().get(sid, [])
                    shown["on_faces"] = self.app.scene_names(scene)
                    return self.send_json({"removed": face_id, "batch": batch, "scene": shown})
                # The unnamed group of look-alikes it was in, if any.
                group = before["person_id"] if before["person_id"] and not before["name"] else None
                batch = (self.app.faces.assign(face_id, name, who) if name
                         else self.app.faces.reject(face_id, who))
        except KeyError:  # taken away meanwhile (a wrong box)
            return self.error(404, "no such face on this video")
        except (ValueError, TypeError) as exc:
            return self.error(400, str(exc))
        face = self.app.faces.face(face_id)  # its name as stored, after any merge
        self.app.sync_people(sid, scene, who, [face["name"]] if face["name"] else [], batch)
        shown = self.app.shown_out(scene)
        shown["comments"] = self.app.store.comments().get(sid, [])
        shown["on_faces"] = self.app.scene_names(scene)
        out = {"face": self.app.public_face(face), "batch": batch, "scene": shown}
        if face["name"]:
            # Name it once: offer the same person's other faces too.
            out["similar"] = self.app.look_alikes(scene, face, group)
            elsewhere = self.app.group_elsewhere(scene, group)
            if elsewhere:
                out["elsewhere"] = elsewhere
        return self.send_json(out)

    def face_group(self, data: dict, user: dict):
        """Name several faces at once: look-alikes in this video (``ids``), or the
        rest of an unnamed group across the family videos (``group``)."""
        who = user["username"]
        scene = self.app.visible_scene(str(data.get("scene") or ""))
        if scene is None:
            return self.error(404, "no such scene")
        name = " ".join(str(data.get("name") or "").split())[:80]
        if not name:
            return self.error(400, "a name is needed")
        name = self.app.spelling(name, scene)
        if data.get("group") is not None:
            try:
                group = int(data["group"])
            except (TypeError, ValueError):
                return self.error(400, "group must be a number")
            faces = self.app.faces.unnamed_group(group)
            homes = self.app.scenes_for_paths(f["path"] for f in faces)
            # Only faces on OTHER family videos (as offered by group_elsewhere):
            # the group may also hold photos, and this video's faces were offered
            # one by one, so one left unticked must stay unnamed.
            faces = [f for f in faces
                     if any(sid != scene["id"] for sid in homes.get(f["path"], []))]
        else:
            ids = data.get("ids")
            if not (isinstance(ids, list) and ids and all(isinstance(i, int) for i in ids)):
                return self.error(400, "ids must be a list of face numbers")
            faces = []
            for i in ids[:500]:
                f = self.app.face_scene(scene, i)
                if f is None:
                    return self.error(404, f"face {i} is not on this video")
                if f["locked"] and f["name"]:
                    continue  # someone already named it: leave theirs
                faces.append(f)
        if not faces:
            return self.error(409, "nothing left to name")
        batch = self.app.faces.assign([f["id"] for f in faces], name, who, reason="group")
        stored = self.app.faces.face(faces[0]["id"])["name"]
        self.app.sync_people(scene["id"], scene, who, [stored], batch)
        others = self.app.sync_paths({f["path"] for f in faces}, who, [stored], skip=scene["id"],
                                     follows=batch)
        shown = self.app.shown_out(scene)
        shown["comments"] = self.app.store.comments().get(scene["id"], [])
        shown["on_faces"] = self.app.scene_names(scene)
        return self.send_json({"batch": batch, "named": len(faces), "name": stored,
                               "scene": shown, "others": others})

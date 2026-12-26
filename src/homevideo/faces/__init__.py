"""Faces without Immich: find faces, fingerprint them and keep names in our own SQLite.

- ``engine``: InsightFace buffalo_l (SCRFD detector + ArcFace fingerprint) run
  through onnxruntime, natively on the Mac (Core ML when it is available).
- ``store``: the faces database (``faces.db``) the family site reads and writes:
  media, faces with boxes and fingerprints, people, and a history of every
  name change so any of them can be undone.
- ``immich_export``: a read-only snapshot of Immich's Postgres (people, faces,
  boxes, fingerprints, assets) into a SQLite file.
- ``importer``: snapshot -> faces.db, one person per name, hand work locked.

Only ``engine`` needs third-party packages (onnxruntime, numpy, OpenCV); the
rest is standard library so the site can use the store directly.
"""

"""Family video site: browse, filter, play and annotate the scene videos.

``python -m homevideo.site serve OUT --db FILE`` serves a small web app for
the family: a grid of every scene with combinable filters (people, occasion,
decade, year, tape), a search box that turns "Gilbert birthday 1990s" into those
filters, a scene page with the video, and per-person logins whose edits
(names, dates, titles, comments) are kept in a SQLite file beside it.

It reads the pipeline's own records (``OUT/<tape>/clips.json``) and keyframes,
and streams the scene videos from wherever ``homevideo scenes`` wrote them. It
never writes to those: edits stay in the database until they are exported
(``python -m homevideo.site export-edits``) for the pipeline to apply.

Standard library only, so it runs without the pipeline's heavy dependencies.
"""

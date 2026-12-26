"""The site's own list of movies and TV, with made-up titles, no network and tiny real videos."""

import io
import json
import subprocess
import threading
import time
import urllib.error
import urllib.parse

import pytest

from homevideo.site import titlelookup
from homevideo.site.__main__ import main
from homevideo.site.media import MediaLibrary
from homevideo.site.medialist import FIRST_OWN, ListError, MediaList, describe, differences
from homevideo.site.titlelookup import Lookup, LookupFailed, sort_title
from homevideo.site.uploads import Uploads

from test_site_media import FakeArr, _movie

PICNIC = {"id": 501, "title": "The Long Picnic", "release_date": "1950-06-01", "runtime": 91, "overview": "Ants.",
          "genres": [{"id": 1, "name": "Comedy"}], "vote_average": 7.1, "original_language": "fr",
          "poster_path": "/p.jpg", "backdrop_path": "/b.jpg",
          "release_dates": {"results": [
              {"iso_3166_1": "FR", "release_dates": [{"certification": "U", "type": 3}]},
              {"iso_3166_1": "US", "release_dates": [{"certification": "NR", "type": 5}, {"certification": "", "type": 3},
                                                     {"certification": "PG", "type": 3}]}]}}
TWIN = {"id": 502, "title": "The Long Picnic", "release_date": "1950-09-01", "runtime": 80}
STREET = {"tvdbId": 8, "title": "Picnic Street", "firstAired": "2004-05-01", "runtime": 50, "overview": "A street.",
          "genres": ["Drama"], "rating": {"count": 3, "value": "7.5"}, "originalLanguage": "eng",
          "images": [{"coverType": "Banner", "url": "https://artworks.thetvdb.com/x.jpg"},
                     {"coverType": "Poster", "url": "https://artworks.thetvdb.com/s.jpg"}],
          "episodes": [{"tvdbId": 81, "seasonNumber": 1, "episodeNumber": 1, "title": "The Blanket", "airDate": "2004-05-01"},
                       {"tvdbId": 82, "seasonNumber": 1, "episodeNumber": 2, "title": "The Basket", "runtime": 48},
                       {"tvdbId": 80, "seasonNumber": 0, "episodeNumber": 1, "title": "Making of"}]}
JPEG = b"\xff\xd8\xffpicture"


@pytest.fixture
def web(monkeypatch):
    """TMDB and the source of shows, as far as they are asked here."""
    answers = {"movie/501": PICNIC, "movie/502": TWIN, "shows/en/8": STREET, "search/en/": [STREET],
               "search/movie": {"results": [{"id": 502}, {"id": 501}, {"id": 999}]}}
    asked = []

    def answer(req, timeout=None):
        asked.append(req)
        where = urllib.parse.urlsplit(req.full_url)
        if where.hostname in titlelookup.PICTURE_HOSTS:
            return io.BytesIO(JPEG)
        path = where.path.replace("/3/", "").replace("/v1/tvdb/", "")
        found = answers.get(path)
        if isinstance(found, Exception):
            raise found
        if found is None:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        return io.BytesIO(json.dumps(found).encode())
    monkeypatch.setattr(titlelookup.urllib.request, "urlopen", answer)
    answers["asked"] = asked
    return answers


@pytest.fixture
def own(tmp_path, web):
    for top in ("Movies", "TV"):
        (tmp_path / "library" / top).mkdir(parents=True)
    return MediaList(tmp_path / "movies.db", tmp_path / "library", Lookup("key"))


@pytest.fixture(scope="session")
def video(tmp_path_factory):
    path = tmp_path_factory.mktemp("video") / "a.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1", "-f", "lavfi",
                    "-i", "sine=duration=1", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", str(path)], check=True)
    return path.read_bytes()


def _made(tmp_path, video, name="made.mp4"):
    path = tmp_path / name
    path.write_bytes(video)
    return path


def test_a_movie_from_its_number_to_its_file(own, tmp_path, video):
    movie = own.add_movie(501)
    assert movie["id"] == FIRST_OWN["movie"] and not movie["hasFile"]
    assert (movie["title"], movie["sortTitle"], movie["year"], movie["certification"], movie["runtime"]) == \
        ("The Long Picnic", "long picnic", 1950, "PG", 91)
    assert movie["originalLanguage"] == {"name": "French"}
    assert own.add_movie(501)["id"] == movie["id"]  # (once is enough)
    media = MediaLibrary(None, None, {}, tmp_path / "art", max_age=0, own=own)
    media.refresh()
    assert media.enabled and not media.movies  # nothing to watch yet

    made = _made(tmp_path, video)
    assert own.put_movie(movie["id"], made)["hasFile"] and not made.exists()
    item = media.item("m1001")
    file = tmp_path / "library/Movies/The Long Picnic (1950) [tmdbid-501]/The Long Picnic (1950).mp4"
    assert item["file"]["_path"] == str(file) and file.read_bytes() == video
    assert (item["file"]["video"], item["file"]["audio"], item["file"]["resolution"], item["file"]["hdr"]) == \
        ("h264", "AAC", "64x48", None)
    assert item["file"]["playable"] and item["rating"] == 7.1 and item["art"] == ["poster", "fanart"]
    assert media.art("m1001", "poster") == JPEG and media.art("m1001", "poster") == JPEG
    assert (tmp_path / "art" / "radarr-1001-poster.jpg").read_bytes() == JPEG
    with pytest.raises(ListError, match="already"):
        own.put_movie(movie["id"], _made(tmp_path, video))


def test_two_films_with_one_name_and_year(own, tmp_path, video):
    for number in (501, 502):
        own.put_movie(own.add_movie(number)["id"], _made(tmp_path, video))
    assert sorted(p.name for p in (tmp_path / "library/Movies").iterdir()) == \
        ["The Long Picnic (1950) [tmdbid-501]", "The Long Picnic (1950) [tmdbid-502]"]


def test_a_move_that_was_cut_off(own, tmp_path, video, monkeypatch):
    movie = own.add_movie(501)
    place, name = tmp_path / "library/Movies/The Long Picnic (1950) [tmdbid-501]", "The Long Picnic (1950).mp4"
    place.mkdir()
    # The file arrived but the list was never told: it is taken for what it is.
    (place / name).write_bytes(video)
    assert own.put_movie(movie["id"], tmp_path / "gone.mp4")["movieFile"]["size"] == len(video)
    # Another file with that name is never written over.
    twin = own.add_movie(502)
    other = tmp_path / "library/Movies/The Long Picnic (1950) [tmdbid-502]"
    other.mkdir()
    made = _made(tmp_path, video)
    for theirs in (b"somebody's", video[:-1] + b"?"):  # (also one that is just as long)
        (other / name).write_bytes(theirs)
        with pytest.raises(ListError, match="another"):
            own.put_movie(twin["id"], made)
        assert made.exists() and (other / name).read_bytes() == theirs
    # From another disk: copied, then the first one goes.
    (other / name).unlink()
    monkeypatch.setattr("homevideo.site.medialist.os.rename", lambda *a: (_ for _ in ()).throw(OSError(18, "other disk")))
    assert own.put_movie(twin["id"], made)["hasFile"] and not made.exists()
    assert [p.name for p in other.iterdir()] == [name]


def test_a_library_named_from_where_one_stands(own, tmp_path, video, monkeypatch):
    own.put_movie(own.add_movie(501)["id"], _made(tmp_path, video))
    monkeypatch.chdir(tmp_path / "library")
    library = MediaLibrary(None, None, {}, own=MediaList(own.db, ".", own.lookup))
    library.refresh()
    assert len(library.movies) == 1


def test_two_programs_with_the_same_film(own, tmp_path, video, monkeypatch):
    movie = own.add_movie(501)
    real, results = describe, []
    monkeypatch.setattr("homevideo.site.medialist.describe", lambda path: (time.sleep(0.3), real(path))[1])

    def bring(name):
        other = MediaList(own.db, own.root, own.lookup)
        try:
            results.append(other.put_movie(movie["id"], made[name])["hasFile"])
        except ListError as exc:
            results.append(str(exc))
    made = {n: _made(tmp_path, video, f"{n}.mp4") for n in ("one", "two")}
    threads = [threading.Thread(target=bring, args=(n,)) for n in made]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results, key=str) == ["The Long Picnic is in the library already", True]
    assert sorted(p.exists() for p in made.values()) == [False, True]  # the second one's file is still its own


def test_nothing_goes_in_without_the_library_or_a_picture(own, tmp_path, video):
    movie = own.add_movie(501)
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    with pytest.raises(ListError):
        own.put_movie(movie["id"], broken)
    assert broken.exists() and not list((tmp_path / "library/Movies").rglob("*.mp4"))
    (tmp_path / "library/Movies").rename(tmp_path / "unmounted")
    with pytest.raises(ListError, match="can't be reached"):
        own.put_movie(movie["id"], _made(tmp_path, video))
    assert not (tmp_path / "library/Movies").exists()


def test_episodes_and_what_a_refresh_changes(own, tmp_path, video, web):
    show = own.add_show(8)
    assert show["id"] == FIRST_OWN["show"] and show["title"] == "Picnic Street"
    first, second = own.put_episodes(show["id"], 1, [1, 2], _made(tmp_path, video))
    assert (tmp_path / "library/TV/Picnic Street (2004) [tvdbid-8]/Season 01/Picnic Street - S01E01E02.mp4").exists()
    media = MediaLibrary(None, None, {}, max_age=0, own=own)
    assert [e["id"] for e in media.episodes_of("s1001")] == [f"e{first}", f"e{second}"]
    assert media.episodes[f"e{second}"]["shares"] == f"e{first}"
    assert media.series["s1001"]["_seasons"] == {0: 1, 1: 2} and media.series["s1001"]["_number"] == 8
    for wrong in ((1, [3]), (2, [1]), (1, [])):
        with pytest.raises(ListError, match="no such episode"):
            own.put_episodes(show["id"], *wrong, _made(tmp_path, video))
    with pytest.raises(ListError, match="already"):
        own.put_episodes(show["id"], 1, [2], _made(tmp_path, video))

    # The source moves one, drops one with a video and one without, and has a new one.
    web["shows/en/8"] = STREET | {"overview": "Better.", "episodes": [
        {"tvdbId": 82, "seasonNumber": 1, "episodeNumber": 5, "title": "The Basket"},
        {"tvdbId": 83, "seasonNumber": 2, "episodeNumber": 1, "title": "New"}]}
    assert own.refresh() == {"looked_up": 1, "failed": [], "gone": []}
    now = {e["id"]: (e["seasonNumber"], e["episodeNumber"], e["hasFile"]) for e in own.episodes(show["id"])[0]}
    assert now[first] == (1, 1, True) and now[second] == (1, 5, True) and len(now) == 3
    assert own.shows()[0]["overview"] == "Better."
    # A source that has lost everything, or doesn't answer, changes nothing.
    web["shows/en/8"] = STREET | {"episodes": []}
    own.refresh()
    web["shows/en/8"] = urllib.error.URLError("no route")
    assert len(own.refresh()["failed"]) == 1 and len(own.episodes(show["id"])[0]) == 3


def test_a_video_somebody_deleted(own, tmp_path, video):
    ids = [own.add_movie(n)["id"] for n in (501, 502)]
    paths = [own.put_movie(i, _made(tmp_path, video))["movieFile"]["path"] for i in ids]
    (tmp_path / "library/Movies").rename(tmp_path / "unmounted")
    assert own.forget_missing() == []  # (all of them at once: the share isn't there)
    (tmp_path / "unmounted").rename(tmp_path / "library/Movies")
    (tmp_path / "library" / paths[0]).unlink()
    assert own.forget_missing() == ["Movies/The Long Picnic (1950) [tmdbid-501]/The Long Picnic (1950).mp4"]
    assert [m["hasFile"] for m in own.movies()] == [False, True]
    assert own.put_movie(ids[0], _made(tmp_path, video))["id"] == ids[0]  # and it can come back


def test_a_video_that_was_changed(own, tmp_path, video):
    movie = own.put_movie(own.add_movie(501)["id"], _made(tmp_path, video))
    path = tmp_path / "library/Movies/The Long Picnic (1950) [tmdbid-501]/The Long Picnic (1950).mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", str(tmp_path / "b.mp4")], check=True)
    (tmp_path / "b.mp4").replace(path)
    own.look_again(path)
    after = own.movie(movie["id"])["movieFile"]
    assert after["size"] == path.stat().st_size and not after["mediaInfo"].get("audioCodec")
    assert after["dateAdded"] == movie["movieFile"]["dateAdded"]


def test_what_a_name_could_be(own, tmp_path, web):
    media = MediaLibrary(None, None, {}, own=own)
    own.add_movie(501)
    for stage in ("sending", "ready", "working", "stopped", "added"):
        (tmp_path / "up" / stage).mkdir(parents=True)
    uploads = Uploads(tmp_path / "up")
    found = uploads.search(media, "movie", "The.Long.Picnic.1950.mkv")
    assert [m["id"] for m in found["matches"]] == [502, 501] and found["sure"]  # (999 is gone from TMDB)
    assert found["matches"][1]["minutes"] == 91 and found["matches"][1]["poster"]
    assert uploads.search(media, "tv", "Picnic Street S01E01.mkv")["matches"][0]["id"] == 8
    assert uploads.shows(media) == []
    own.add_show(8)
    assert uploads.shows(media) == [{"id": 8, "title": "Picnic Street", "year": 2004}]
    assert [(e["season"], e["episode"], e["have"]) for e in uploads.episodes(media, 8)["episodes"]] == \
        [(0, 1, False), (1, 1, False), (1, 2, False)]
    years = [urllib.parse.parse_qs(urllib.parse.urlsplit(r.full_url).query).get("year") for r in web["asked"]
             if "search/movie" in r.full_url]
    assert years == [["1950"], None]


def test_the_key_stays_out_of_what_people_read(web):
    web["movie/501"] = urllib.error.URLError("https://api.themoviedb.org/3/movie/501?api_key=secret")
    with pytest.raises(LookupFailed) as no:
        Lookup("secret").movie(501)
    assert "secret" not in str(no.value)
    web["movie/501"] = PICNIC
    Lookup("eyJlong").movie(501)
    assert "eyJlong" not in web["asked"][-1].full_url
    assert web["asked"][-1].get_header("Authorization") == "Bearer eyJlong"
    with pytest.raises(LookupFailed, match="without a TMDB key"):
        Lookup().movie(501)
    assert titlelookup.picture("https://example.com/p.jpg") is None


def test_sort_title():
    assert [sort_title(t) for t in ("The Long Picnic", "Amélie", "A", "The", "An Ant's Life: Two", "?")] == \
        ["long picnic", "amelie", "a", "the", "ants life two", "?"]


def _theirs(tmp_path):
    movies = [_movie(2, "Sintel", "Sintel.mp4") | {"tmdbId": 501, "added": "2026-12-01T00:00:00Z", "monitored": False},
              _movie(5, "Not Yet", "", has_file=False) | {"tmdbId": 502}]
    show = {"id": 1, "tvdbId": 8, "title": "Show", "year": 2020, "runtime": 30, "path": "/media/TV/Show",
            "images": [{"coverType": "poster", "remoteUrl": "https://artworks.thetvdb.com/s.jpg"}],
            "seasons": [{"seasonNumber": 1, "statistics": {"totalEpisodeCount": 3}}]}
    file = {"id": 70, "path": "/media/TV/Show/Season 1/e1.mp4", "size": 500, "dateAdded": "2026-12-11T10:00:00Z",
            "mediaInfo": {"videoCodec": "h264", "audioCodec": "AAC"}}
    episodes = [{"id": 10 + n, "tvdbId": 80 + n, "seasonNumber": 1, "episodeNumber": n, "title": f"Part {n}",
                 "hasFile": n < 3, "episodeFileId": 70 if n < 3 else 0} for n in (1, 2, 3)]
    return MediaLibrary(FakeArr({"movie": movies}),
                        FakeArr({"series": [show], "episode?seriesId=1": episodes, "episodefile?seriesId=1": [file]}),
                        {"/media": tmp_path / "library"}, tmp_path / "art")


def test_taking_over_from_radarr_and_sonarr(own, tmp_path, video):
    theirs = _theirs(tmp_path)
    theirs.sonarr.responses["episode?seriesId=1"][2]["id"] = 200_000  # (they have high numbers too)
    for _ in range(2):  # (again, as long as nothing was added here)
        assert own.copy_from(theirs) == {"movies": 2, "shows": 1, "episodes": 3}
    mine = MediaLibrary(None, None, {}, tmp_path / "art", own=own)
    assert differences(theirs, mine) == []
    assert set(mine.movies) == {"m2"} and set(mine.episodes) == {"e11", "e12"} and mine.episodes["e12"]["shares"] == "e11"
    # Something that differs is told.
    theirs.radarr.responses["movie"][0]["year"] = 2011
    assert differences(theirs, mine) == ["m2 (Sintel): year is 2010, was 2011"]
    # The one Radarr was still waiting for arrives here; what is new gets a number nobody had.
    own.put_movie(5, _made(tmp_path, video))
    assert own.add_show(8)["id"] == 1
    with own._change() as con:
        con.execute("DELETE FROM movie WHERE id=2")
    assert own.add_movie(501)["id"] == 1001
    with pytest.raises(ListError, match="already, so it can't be filled"):
        own.copy_from(theirs)
    assert len(own.movies()) == 2
    # A folder keeps the name it had.
    own.put_episodes(1, 1, [3], _made(tmp_path, video))
    assert (tmp_path / "library/TV/Show/Season 01/Show - S01E03.mp4").exists()


def test_a_path_outside_the_library(own, tmp_path):
    theirs = _theirs(tmp_path)
    theirs.radarr.responses["movie"][0]["path"] = "/elsewhere/Sintel"
    with pytest.raises(ListError):
        own.copy_from(theirs)
    assert own.movies() == []  # all or nothing


def test_the_commands(tmp_path, monkeypatch, capsys, web):
    theirs = _theirs(tmp_path)
    (tmp_path / "library/Movies").mkdir(parents=True)
    monkeypatch.setattr("homevideo.site.media.Arr.get",
                        lambda self, path: (theirs.radarr if "7878" in self.url else theirs.sonarr).responses[path])
    config = {"out_root": str(tmp_path), "db": str(tmp_path / "site.db"), "radarr": "http://127.0.0.1:7878",
              "sonarr": "http://127.0.0.1:8989", "media-path": [f"/media={tmp_path / 'library'}"]}
    (tmp_path / "site.json").write_text(json.dumps(config))
    args = ["--config", str(tmp_path / "site.json")]
    assert main(["refresh-media-list", *args]) == 2
    fill = ["fill-media-list", *args, "--media-list", str(tmp_path / "movies.db"), "--movies-root", str(tmp_path / "library")]
    assert main(fill) == 0
    assert "both lists say the same" in capsys.readouterr().out
    config |= {"media-list": str(tmp_path / "movies.db"), "movies-root": str(tmp_path / "library")}
    (tmp_path / "site.json").write_text(json.dumps(config))
    assert main(["refresh-media-list", *args]) == 0  # (movies wait for a key)
    assert "1 titles looked up" in capsys.readouterr().out
    (tmp_path / "copies").mkdir()
    import sqlite3
    sqlite3.connect(tmp_path / "site.db").execute("CREATE TABLE a(b)")
    assert main(["backup", "--db", str(tmp_path / "site.db"), "--media-list", str(tmp_path / "movies.db"),
                 "--dest", str(tmp_path / "copies")]) == 0
    assert [p for p in (tmp_path / "copies").iterdir() if p.name.startswith("movies-") and p.suffix == ".db"]


def test_describe_says_when_it_cannot(tmp_path):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", str(tmp_path / "a.m4a")], check=True)
    with pytest.raises(ListError, match="no picture"):
        describe(tmp_path / "a.m4a")

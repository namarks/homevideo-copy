"""Family questions in Help label: answers are stored with who and when, nothing else."""

import json
import threading
from http.server import ThreadingHTTPServer

from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo.site.__main__ import main
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store

QUESTIONS = {"questions": [
    {"id": "wedding-year", "ask": "What year was this wedding?", "answer": "year",
     "anchor": "13:1", "also": ["13:2", "99:1"], "current_guess": "1999", "affects": ["13"]},
    {"id": "birthday-which", "ask": "Which birthday is this?",
     "answer": "choice: 12th / 13th / other", "anchor": "nope:1", "also": []},
    {"ask": "no id, ignored"},
]}


def test_questions_and_answers(lib, tmp_path):  # noqa: F811
    qfile = tmp_path / "questions.json"
    qfile.write_text(json.dumps(QUESTIONS))
    db = tmp_path / "site.db"
    store = Store(db)
    store.set_user("walt", "Walt", "testpassword")
    store.set_user("viewer", "Viewer", "testpassword", can_edit=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0),
                                make_handler(App(lib, store, questions=qfile)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        call = _client()
        assert call(base + "/api/questions")[0] == 401
        call(base + "/api/login", "POST", {"username": "walt", "password": "testpassword"})
        assert json.loads(call(base + "/api/library")[2])["questions"] == 2
        data = json.loads(call(base + "/api/questions")[2])
        assert data["answers"] == {}
        first, second = data["questions"]
        assert first == {"id": "wedding-year", "ask": "What year was this wedding?",
                         "answer": "year", "anchor": "13:1", "also": ["13:2"], "guess": "1999"}
        assert second["anchor"] is None and second["guess"] is None
        url = base + "/api/questions/wedding-year"
        assert call(url, "POST", {"answer": " ", "note": ""})[0] == 400
        assert call(base + "/api/questions/nope", "POST", {"answer": "1998"})[0] == 404
        status, _, body = call(url, "POST", {"answer": "1998", "note": "Cousin Peg's wedding"})
        answer = json.loads(body)["answers"]["wedding-year"]
        assert status == 200 and answer["answer"] == "1998" and answer["by_name"] == "Walt"
        call(base + "/api/questions/birthday-which", "POST", {"dont_know": True})
        call(url, "POST", {"answer": "1997"})
        latest = json.loads(call(base + "/api/questions")[2])["answers"]
        assert latest["wedding-year"]["answer"] == "1997" and latest["birthday-which"]["dont_know"]
        # Answers change no video.
        assert json.loads(call(base + "/api/edits")[2]) == {}
        viewer = _client()
        viewer(base + "/api/login", "POST", {"username": "viewer", "password": "testpassword"})
        assert viewer(url, "POST", {"answer": "2000"})[0] == 403
    finally:
        httpd.shutdown()
    out = tmp_path / "answers.json"
    assert main(["export-answers", "--db", str(db), "-o", str(out)]) == 0
    history = json.loads(out.read_text())
    assert [a["answer"] for a in history["wedding-year"]] == ["1998", "1997"]
    assert history["wedding-year"][0]["note"] == "Cousin Peg's wedding"
    assert history["birthday-which"][0]["by"] == "walt"


def test_no_questions_file(lib, tmp_path):  # noqa: F811
    app = App(lib, Store(tmp_path / "site.db"))
    assert app.questions() == []
    broken = tmp_path / "q.json"
    broken.write_text("{not json")
    assert App(lib, Store(tmp_path / "site2.db"), questions=broken).questions() == []


def test_questions_about_hidden_videos_are_left_out(lib, tmp_path):  # noqa: F811
    qfile = tmp_path / "questions.json"
    qfile.write_text(json.dumps(QUESTIONS))
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.set_user("walt", "Walt", "testpassword")
    for sid in ("13:1", "13:2"):
        store.set_visibility(f"scene:{sid}", "private", [], "ben")
    store.add_answer("wedding-year", "1998", "", False, "ben")
    app = App(lib, store, questions=qfile)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        walt = _client()
        walt(base + "/api/login", "POST", {"username": "walt", "password": "testpassword"})
        data = json.loads(walt(base + "/api/questions")[2])
        # The wedding question is only about hidden videos; one tied to no video stays.
        assert [q["id"] for q in data["questions"]] == ["birthday-which"]
        assert data["answers"] == {}
        assert walt(base + "/api/questions/wedding-year", "POST", {"answer": "1"})[0] == 404
        # Answering a question he may see doesn't hand back answers he may not.
        answered = json.loads(walt(base + "/api/questions/birthday-which", "POST",
                                   {"answer": "Ben"})[2])
        assert list(answered["answers"]) == ["birthday-which"]
        ben = _client()
        ben(base + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
        assert len(json.loads(ben(base + "/api/questions")[2])["questions"]) == 2
    finally:
        httpd.shutdown()

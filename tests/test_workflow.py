import hashlib
import json
import shutil
import sys

import pytest
from PIL import Image, ImageDraw, ImageFont

import workspace as workflow
from analysis_engine import Analyzer, VisionOCR
from finder import create_app
from workspace import Workspace

BOX = [0.1, 0.2, 0.2, 0.25]
OTHER = [0.58, 0.2, 0.2, 0.25]
ORIGIN = "http://127.0.0.1:8765"
HEADERS = {"Origin": ORIGIN, "X-Race-Photo-Finder": "1"}


class SyntheticAnalyzer:
    preview = Analyzer.preview

    def __init__(self):
        self.photos = {}
        self.bib_calls = []
        self.face_calls = []

    def bib(self, preview, bib):
        name = self.photos[preview.stem]
        self.bib_calls.append(name)
        if name in {"solo", "group", "no-face"}:
            return [{"text": bib, "confidence": 0.92, "exact": True, "box": BOX}]
        return []

    def faces(self, preview):
        name = self.photos[preview.stem]
        if name == "group":
            return [{"box": BOX, "vector": [1]}, {"box": OTHER, "vector": [2]}]
        if name == "solo":
            return [{"box": BOX, "vector": [1]}]
        return []

    def best(self, preview, reference):
        self.face_calls.append(self.photos[preview.stem])
        return (0.8 if reference == [2] else 0.6, BOX)


@pytest.fixture
def project(tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    analyzer = SyntheticAnalyzer()
    for index, name in enumerate(("group", "solo", "no-face", "runner")):
        path = photos / (name + ".png")
        Image.new("RGB", (150, 140), (100, 75, index * 20)).save(path)
        analyzer.photos[hashlib.sha256(path.read_bytes()).hexdigest()] = name
    shutil.copyfile(photos / "group.png", photos / "identical.png")
    (photos / "broken.jpg").write_bytes(b"intentionally corrupt synthetic input")
    (photos / "linked.png").symlink_to(photos / "group.png")
    return Workspace(state, photos, analyzer)


def access(workspace):
    client = create_app(workspace, 8765).test_client()

    def call(action, **values):
        return client.post("/api/" + action, json=values, base_url=ORIGIN, headers=HEADERS)

    def state():
        return client.get("/api/state", base_url=ORIGIN).get_json()

    return client, call, state


def finish(workspace):
    for _ in range(100):
        if not workspace.step():
            return
    pytest.fail("Worker did not make progress.")


def restart(workspace):
    return Workspace(workspace.state, workspace.default_root, workspace.analyzer)


def start(workspace):
    _, call, _ = access(workspace)
    response = call("start", root=str(workspace.default_root), bib="6042")
    assert response.status_code == 200


def test_draft_restart_multiface_checkpoint_download_review_clear(project):
    client, call, state = access(project)
    assert call("draft", root=str(project.default_root), bib="6042").status_code == 200
    project = restart(project)
    client, call, state = access(project)
    assert state()["bib"] == "6042"
    start(project)
    assert project.step()  # Inventory.
    assert project.step()  # The corrupt file fails independently.
    assert project.step()  # One valid photo receives a durable OCR checkpoint.
    assert state()["counts"]["bib_done"] == 2

    project = restart(project)
    client, call, state = access(project)
    assert state()["counts"]["bib_done"] == 2
    finish(project)
    results = {photo["name"]: photo for photo in state()["results"]}
    assert list(results) == ["group.png", "no-face.png", "solo.png"]
    assert project.analyzer.bib_calls.count("group") == 1
    assert state()["counts"]["total"] == 6
    assert state()["counts"]["bib_failed"] == 1
    assert call("choose", id=results["no-face.png"]["id"]).status_code == 200
    finish(project)
    assert state()["phase"] == "choose"
    assert "No face" in state()["notice"]

    group = results["group.png"]
    assert call("choose", id=group["id"]).status_code == 200
    finish(project)
    project = restart(project)
    client, call, state = access(project)
    assert state()["phase"] == "pick"
    assert state()["options"] == [BOX, OTHER]
    assert "vector" not in json.dumps(state())
    assert call("face", index=1).status_code == 200
    assert project.step()
    assert state()["counts"]["face_done"] == 1
    project = restart(project)
    client, call, state = access(project)
    finish(project)
    assert state()["phase"] == "review"
    results = state()["results"]
    assert len(results) == 4
    assert next(p for p in results if p["reference"])["face"] == OTHER
    runner = next(p for p in results if p["name"] == "runner.png")
    assert runner["score"] == 0.8
    assert call("review", id=runner["id"], review="confirmed").status_code == 200
    project = restart(project)
    client, call, state = access(project)
    assert next(p for p in state()["results"] if p["name"] == "runner.png")["review"] == "confirmed"

    path = project.default_root / "runner.png"
    for mode in ("original", "download"):
        with client.get(f"/photo/{runner['id']}/{mode}", base_url=ORIGIN) as response:
            assert response.data == path.read_bytes()
            assert response.content_length == path.stat().st_size
            if mode == "download":
                assert response.headers["Content-Disposition"] == "attachment; filename=runner.png"

    assert call("clear").status_code == 200
    finish(project)
    assert state()["phase"] == "setup"
    assert state()["bib"] == ""
    assert not list(project.previews.iterdir())
    with project.database() as db:
        assert db.execute("SELECT count(*) FROM photo_content").fetchone()[0] == 0
    assert path.is_file()
    assert client.get(f"/photo/{runner['id']}/original", base_url=ORIGIN).status_code == 404


def test_refresh_move_preserves_reference_then_invalidates_missing_reference(project):
    client, call, state = access(project)
    start(project)
    finish(project)
    solo = next(p for p in state()["results"] if p["name"] == "solo.png")
    assert call("choose", id=solo["id"]).status_code == 200
    finish(project)
    assert state()["phase"] == "review"
    previous = project.default_root / "solo.png"
    moved = previous.with_name("moved.png")
    previous.rename(moved)
    assert client.get(f"/photo/{solo['id']}/original", base_url=ORIGIN).status_code == 410
    assert call("refresh").status_code == 200
    finish(project)
    match = next(p for p in state()["results"] if p["reference"])
    assert match["name"] == moved.name
    prior = moved.read_bytes()
    moved.unlink()
    assert call("refresh").status_code == 200
    finish(project)
    assert state()["phase"] == "choose"
    assert "reference photo moved or changed" in state()["notice"]
    moved.write_bytes(prior)
    prior_bib_calls = project.analyzer.bib_calls.copy()
    prior_face_calls = project.analyzer.face_calls.copy()
    assert call("refresh").status_code == 200
    finish(project)
    assert state()["phase"] == "review"
    assert any(photo["reference"] and photo["name"] == moved.name for photo in state()["results"])
    assert project.analyzer.bib_calls == prior_bib_calls
    assert project.analyzer.face_calls == prior_face_calls


def test_reconciliation_keeps_review_and_reuses_results_by_file_contents(project):
    _, call, state = access(project)
    start(project)
    finish(project)
    candidates = {photo["name"]: photo for photo in state()["results"]}
    assert call("choose", id=candidates["solo.png"]["id"]).status_code == 200
    finish(project)
    candidates = {photo["name"]: photo for photo in state()["results"]}
    assert call("review", id=candidates["runner.png"]["id"], review="confirmed").status_code == 200
    assert call("review", id=candidates["group.png"]["id"], review="rejected").status_code == 200
    previous_score = candidates["runner.png"]["score"]
    photos = project.default_root
    moved = photos / "moved"
    moved.mkdir()
    for filename in ("runner.png", "group.png", "identical.png"):
        (photos / filename).rename(moved / filename)
    replacement = photos / "runner.png"
    Image.new("RGB", (150, 140), (170, 62, 23)).save(replacement)
    digest = hashlib.sha256(replacement.read_bytes()).hexdigest()
    project.analyzer.photos[digest] = "replacement"
    bib_calls = project.analyzer.bib_calls.copy()
    face_calls = project.analyzer.face_calls.copy()

    assert call("refresh").status_code == 200
    assert project.step()
    project = restart(project)
    _, _, state = access(project)
    assert state()["phase"] == "bib"
    finish(project)
    candidates = {photo["name"]: photo for photo in state()["results"]}
    assert candidates["moved/runner.png"]["review"] == "confirmed"
    assert candidates["moved/runner.png"]["score"] == previous_score
    assert candidates["moved/group.png"]["review"] == "rejected"
    assert "moved/identical.png" not in candidates
    assert candidates["runner.png"]["review"] is None
    assert project.analyzer.bib_calls == bib_calls + ["replacement"]
    assert project.analyzer.face_calls == face_calls + ["replacement"]


def test_schema_upgrade_preserves_existing_review(project):
    _, call, state = access(project)
    start(project)
    finish(project)
    solo = next(photo for photo in state()["results"] if photo["name"] == "solo.png")
    assert call("choose", id=solo["id"]).status_code == 200
    finish(project)
    runner = next(photo for photo in state()["results"] if photo["name"] == "runner.png")
    assert call("review", id=runner["id"], review="confirmed").status_code == 200

    # Recreate the original path-bound schema with a completed review.
    with project.database(write=True) as db:
        for column, kind in (
            ("bib", "TEXT"),
            ("score", "REAL"),
            ("face", "TEXT"),
            ("review", "TEXT"),
        ):
            db.execute(f"ALTER TABLE photo ADD COLUMN {column} {kind}")
            db.execute(
                f"UPDATE photo SET {column}=(SELECT {column} FROM photo_content "
                "WHERE photo_content.digest=photo.digest)"
            )
        db.execute("DROP TABLE photo_content")
        db.execute("PRAGMA user_version = 1")
    project = restart(project)
    _, _, state = access(project)
    assert state()["phase"] == "review"
    result = next(photo for photo in state()["results"] if photo["name"] == "runner.png")
    assert result["review"] == "confirmed"
    assert result["score"] == runner["score"]


def test_analysis_version_rebuilds_reusable_input(project, monkeypatch):
    start(project)
    finish(project)
    monkeypatch.setattr(workflow, "ANALYSIS_VERSION", workflow.ANALYSIS_VERSION + 1)
    project = restart(project)
    _, _, state = access(project)
    assert state()["phase"] == "reconfigure"
    finish(project)
    assert state()["phase"] == "choose"
    assert state()["bib"] == "6042"
    assert "Analysis updated" in state()["notice"]


def test_analysis_version_preserves_draft_folder(project, monkeypatch, tmp_path):
    _, call, _ = access(project)
    album = tmp_path / "alternate"
    album.mkdir()
    assert call("draft", root=str(album), bib="").status_code == 200
    monkeypatch.setattr(workflow, "ANALYSIS_VERSION", workflow.ANALYSIS_VERSION + 1)
    project = restart(project)
    finish(project)
    _, call, state = access(project)
    assert state()["phase"] == "setup"
    assert state()["root"] == str(album)
    assert state()["default_root"] == str(project.default_root)
    assert call("clear").status_code == 200
    finish(project)
    assert state()["root"] == str(project.default_root)


def test_entrypoint_serves_only_the_built_browser_assets(project):
    client, _, _ = access(project)
    with client.get("/", base_url=ORIGIN) as page:
        assert b'src="/assets/app.js"' in page.data
        assert b'href="/assets/style.css"' in page.data
    with client.get("/assets/app.js", base_url=ORIGIN) as script:
        assert script.status_code == 200
        assert "javascript" in script.mimetype
    with client.get("/assets/style.css", base_url=ORIGIN) as style:
        assert style.status_code == 200
        assert style.mimetype == "text/css"
    assert client.get("/assets/app.ts", base_url=ORIGIN).status_code == 404
    assert client.get("/assets/style.scss", base_url=ORIGIN).status_code == 404


def test_http_controls_and_symlink_swap(project, tmp_path):
    client, call, state = access(project)
    assert client.get("/api/state", base_url="http://example.test").status_code == 403
    assert client.post("/api/clear", json={}, base_url=ORIGIN).status_code == 403
    assert call("draft", root="photos", bib="6042").status_code == 200
    assert call("start", root="photos", bib="6042").status_code == 409
    assert call("start", root=str(project.state), bib="6042").status_code == 409
    start(project)
    finish(project)
    solo = next(p for p in state()["results"] if p["name"] == "solo.png")
    source = project.default_root / "solo.png"
    other = tmp_path / "outside.png"
    source.rename(other)
    source.symlink_to(other)
    assert client.get(f"/photo/{solo['id']}/download", base_url=ORIGIN).status_code == 410
    assert client.get("/", base_url=ORIGIN).headers["Cross-Origin-Resource-Policy"] == "same-origin"


@pytest.mark.skipif(sys.platform != "darwin", reason="Native Vision requires macOS.")
def test_actual_apple_ocr_reads_upper_left_and_respects_token_boundaries(tmp_path):
    picture = tmp_path / "fixture.jpg"
    image = Image.new("RGB", (1100, 750), "white")
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 110)
    draw = ImageDraw.Draw(image)
    draw.text((125, 95), "6042", font=font, fill="black")
    draw.text((540, 450), "160423", font=font, fill="black")
    image.save(picture, quality=95)
    vision = VisionOCR(tmp_path)
    try:
        hits = vision.bib(picture, "6042")
        assert not vision.bib(picture, "042")
    finally:
        vision.close()
    assert hits and hits[0]["exact"]
    assert hits[0]["text"] == "6042"
    assert 0.08 < hits[0]["box"][0] < 0.21
    assert 0.10 < hits[0]["box"][1] < 0.24

"""Persistent single-session race photo workflow."""

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import threading
from contextlib import contextmanager
from pathlib import Path

from analysis_engine import fingerprint, open_original

ANALYSIS_VERSION = 1
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp"}
BUSY = {"inventory", "bib", "inspect", "faces", "clear", "reconfigure"}
MIN_SIMILARITY = 0.36
PHOTO_JOIN = "photo LEFT JOIN photo_content USING (digest)"
PHOTO_FIELDS = (
    "photo.*, photo_content.bib, photo_content.score, photo_content.face, photo_content.review"
)


class Invalid(ValueError):
    pass


class Workspace:
    def __init__(self, state, default_root, analyzer):
        self.state = state
        self.default_root = default_root
        self.analyzer = analyzer
        self.previews = state / "previews"
        self.previews.mkdir(mode=0o700, exist_ok=True)
        self.wakeup = threading.Event()
        self.stop = threading.Event()
        with self.database(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in {0, 1, 2}:
                raise RuntimeError("This database requires a newer Race Photo Finder.")
            if version == 0:
                db.execute("CREATE TABLE session (id INTEGER PRIMARY KEY CHECK (id=1), data TEXT)")
                db.execute(
                    """CREATE TABLE photo (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, signature TEXT,
                    digest TEXT, bib_done INTEGER DEFAULT 0, bib_error TEXT,
                    face_done INTEGER DEFAULT 0, face_error TEXT
                    )"""
                )
                db.execute("CREATE INDEX content ON photo(digest)")
                db.execute("INSERT INTO session VALUES (1, ?)", (json.dumps(self.fresh()),))
            if version < 2:
                db.execute(
                    """CREATE TABLE photo_content (
                    digest TEXT PRIMARY KEY, bib_ready INTEGER DEFAULT 0, bib TEXT,
                    face_ready INTEGER DEFAULT 0, score REAL, face TEXT, review TEXT
                    )"""
                )
                if version == 1:
                    db.execute(
                        """INSERT INTO photo_content
                        (digest, bib_ready, bib, face_ready, score, face, review)
                        SELECT digest,
                            max(bib_done=1 AND bib_error IS NULL),
                            max(CASE WHEN bib_done=1 AND bib_error IS NULL THEN bib END),
                            max(face_done=1 AND face_error IS NULL),
                            max(CASE WHEN face_done=1 AND face_error IS NULL THEN score END),
                            max(CASE WHEN face_done=1 AND face_error IS NULL THEN face END),
                            max(review)
                        FROM photo WHERE digest IS NOT NULL GROUP BY digest"""
                    )
                    for column in ("bib", "score", "face", "review"):
                        db.execute(f"ALTER TABLE photo DROP COLUMN {column}")
                db.execute("PRAGMA user_version = 2")
            session = self.session(db)
            if session["version"] != ANALYSIS_VERSION and session["phase"] != "clear":
                self.save(db, session, phase="reconfigure", resume=session["phase"])

    @contextmanager
    def database(self, *, write=False):
        db = sqlite3.connect(self.state / "work.sqlite3", timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA secure_delete = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def fresh(self):
        return {
            "phase": "setup",
            "root": str(self.default_root),
            "bib": "",
            "notice": "",
            "version": ANALYSIS_VERSION,
            "reference": None,
            "selection": None,
            "inspect_id": None,
            "options": [],
            "resume": None,
        }

    @staticmethod
    def session(db):
        return json.loads(db.execute("SELECT data FROM session WHERE id=1").fetchone()[0])

    @staticmethod
    def save(db, session, **changes):
        session.update(changes)
        db.execute("UPDATE session SET data = ? WHERE id=1", (json.dumps(session),))

    def folder(self, value):
        try:
            root = Path(value).expanduser()
            if not root.is_absolute():
                raise Invalid("Enter an absolute photo folder path or use Choose folder.")
            root = root.resolve(strict=True)
            if not root.is_dir():
                raise Invalid("Choose a directory containing photos.")
        except (OSError, RuntimeError):
            raise Invalid("The folder is missing or inaccessible.") from None
        if (
            root == root.parent
            or root.is_relative_to(self.state)
            or self.state.is_relative_to(root)
        ):
            # The default project photos directory and external folders both sit outside state.
            raise Invalid("Choose a photo folder separate from the app’s state directory.")
        return str(root)

    def action(self, name, body):
        with self.database(write=True) as db:
            session = self.session(db)
            phase = session["phase"]
            if name == "clear":
                self.save(db, session, phase="clear", notice="")
            elif phase in BUSY:
                raise Invalid("Wait for the current step to complete.")
            elif name in {"draft", "start"} and phase == "setup":
                root, bib = body.get("root"), body.get("bib")
                if not isinstance(root, str) or not isinstance(bib, str) or len(root) > 4096:
                    raise Invalid("Enter a folder and bib number.")
                if name == "start":
                    if not re.fullmatch(r"[0-9]{1,10}", bib):
                        raise Invalid("Enter a bib number with 1–10 digits.")
                    root = self.folder(root)
                self.save(
                    db,
                    session,
                    root=root,
                    bib=bib[:10],
                    phase="inventory" if name == "start" else "setup",
                    notice="",
                )
            elif name == "refresh":
                if phase == "setup":
                    raise Invalid("Start a bib search first.")
                db.execute(
                    "UPDATE photo SET bib_done=0, bib_error=NULL WHERE bib_error IS NOT NULL"
                )
                db.execute(
                    "UPDATE photo SET face_done=0, face_error=NULL WHERE face_error IS NOT NULL"
                )
                next_phase = session["resume"] if phase == "paused" else None
                if next_phase not in {"clear", "reconfigure"}:
                    next_phase = "inventory"
                self.save(
                    db,
                    session,
                    phase=next_phase,
                    notice="",
                    inspect_id=None,
                    options=[],
                    resume=None,
                )
            elif name == "choose" and phase in {"choose", "pick", "review"}:
                photo = self.lookup(db, body.get("id"))
                if not photo["bib"]:
                    raise Invalid("Select a bib candidate as your reference.")
                self.save(
                    db, session, phase="inspect", inspect_id=photo["id"], notice="", options=[]
                )
            elif name == "back" and phase in {"pick", "review"}:
                self.save(db, session, phase="choose", inspect_id=None, notice="", options=[])
            elif name == "face" and phase == "pick":
                index = body.get("index")
                if type(index) is not int or not 0 <= index < len(session["options"]):
                    raise Invalid("Choose a face inside a blue box.")
                photo = self.lookup(db, session["inspect_id"])
                self.select_face(db, session, photo, session["options"][index])
            elif name == "review" and phase == "review":
                photo = self.lookup(db, body.get("id"))
                review = body.get("review")
                if review not in {None, "confirmed", "rejected"}:
                    raise Invalid("Choose Confirm, Reject or Undo.")
                if not photo["digest"]:
                    raise Invalid("This photo needs a successful scan before review.")
                db.execute(
                    "UPDATE photo_content SET review=? WHERE digest=?", (review, photo["digest"])
                )
            else:
                raise Invalid("This action is unavailable at the current step.")
        self.wakeup.set()

    @staticmethod
    def lookup(db, photo_id):
        if type(photo_id) is int:
            photo = db.execute(
                f"SELECT {PHOTO_FIELDS} FROM {PHOTO_JOIN} WHERE id=?", (photo_id,)
            ).fetchone()
            if photo:
                return photo
        raise Invalid("This photo is no longer in the scan. Refresh the folder.")

    def select_face(self, db, session, photo, face):
        db.execute("UPDATE photo SET face_done=0, face_error=NULL")
        db.execute("UPDATE photo_content SET face_ready=0, score=NULL, face=NULL, review=NULL")
        selection = {"id": photo["id"], "digest": photo["digest"], "box": face["box"]}
        self.save(
            db,
            session,
            phase="faces",
            reference=face["vector"],
            selection=selection,
            options=[],
            notice="",
            inspect_id=None,
        )

    def inventory(self, session):
        root = Path(self.folder(session["root"]))
        if str(root) != session["root"]:
            raise Invalid(
                "The photo folder was replaced. Clear the search and choose a folder again."
            )
        entries = {}
        inaccessible = 0

        def on_error(error):
            nonlocal inaccessible
            if error.filename == str(root):
                raise error
            inaccessible += 1

        for current, directories, names in root.walk(on_error=on_error, follow_symlinks=False):
            directories[:] = [name for name in directories if not name.startswith(".")]
            for name in names:
                path = current / name
                if name.startswith(".") or path.suffix.lower() not in IMAGE_TYPES:
                    continue
                try:
                    metadata = path.stat(follow_symlinks=False)
                    if stat.S_ISREG(metadata.st_mode):
                        entries[str(path.relative_to(root))] = fingerprint(metadata)
                except OSError:
                    inaccessible += 1
        return entries, inaccessible

    def preview_path(self, digest):
        return self.previews / f"{digest}.jpg"

    def prepare(self, session, photo):
        with open_original(session["root"], photo["name"], photo["signature"]) as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
            preview = self.preview_path(digest)
            if not preview.is_file():
                file.seek(0)
                self.analyzer.preview(file, preview)
            if fingerprint(os.fstat(file.fileno())) != photo["signature"]:
                raise OSError("Original changed while scanning.")
        return digest, preview

    def guard(self, db, session):
        return self.session(db)["phase"] == session["phase"]

    def synchronize(self, session):
        entries, inaccessible = self.inventory(session)
        with self.database(write=True) as db:
            if not self.guard(db, session):
                return
            known = db.execute("SELECT name, signature FROM photo").fetchall()
            missing = 0
            for photo in known:
                signature = entries.get(photo["name"])
                if signature == photo["signature"]:
                    entries.pop(photo["name"])
                else:
                    db.execute("DELETE FROM photo WHERE name=?", (photo["name"],))
                    missing += 1
            db.executemany(
                "INSERT INTO photo(name, signature) VALUES (?, ?)", sorted(entries.items())
            )
            notices = [session["notice"]] if session["notice"] else []
            if missing:
                notices.append(
                    f"{missing} previously indexed photos moved, changed or disappeared."
                )
            if inaccessible:
                notices.append(f"{inaccessible} entries could not be read.")
            self.save(db, session, phase="bib", notice=" ".join(notices))

    def bib_step(self, session, photo):
        digest, hit, error = None, None, None
        try:
            digest, preview = self.prepare(session, photo)
            with self.database() as db:
                cached = db.execute(
                    "SELECT bib FROM photo_content WHERE digest=? AND bib_ready=1",
                    (digest,),
                ).fetchone()
            if cached:
                hit = cached["bib"]
            else:
                hits = self.analyzer.bib(preview, session["bib"])
                hit = json.dumps(hits[0]) if hits else None
        except Exception as exc:
            error = photo_error(exc)
        with self.database(write=True) as db:
            if self.guard(db, session):
                if digest is not None:
                    db.execute(
                        """INSERT INTO photo_content(digest, bib_ready, bib) VALUES (?, ?, ?)
                        ON CONFLICT(digest) DO UPDATE SET bib_ready=excluded.bib_ready, bib=excluded.bib
                        WHERE excluded.bib_ready=1 AND photo_content.bib_ready=0""",
                        (digest, int(error is None), hit),
                    )
                db.execute(
                    "UPDATE photo SET digest=?, bib_done=1, bib_error=? WHERE id=?",
                    (digest, error, photo["id"]),
                )

    def end_bib(self, db, session):
        selection = session["selection"]
        if selection:
            row = db.execute(
                "SELECT id FROM photo WHERE digest=? ORDER BY id=? DESC, id LIMIT 1",
                (selection["digest"], selection["id"]),
            ).fetchone()
            if row:
                self.save(db, session, phase="faces", selection={**selection, "id": row["id"]})
                return
            message = "Your reference photo moved or changed. Restore it or choose a new bib photo."
            self.save(db, session, phase="choose", notice=message)
        else:
            self.save(db, session, phase="choose")

    def inspect_step(self, session, photo):
        try:
            _, preview = self.prepare(session, photo)
            faces = self.analyzer.faces(preview)
            notice = "" if faces else "No face found in that photo. Choose another bib photo."
        except Exception as exc:
            faces = []
            notice = photo_error(exc)
        with self.database(write=True) as db:
            if self.guard(db, session):
                if len(faces) == 1:
                    self.select_face(db, session, photo, faces[0])
                elif faces:
                    self.save(db, session, phase="pick", options=faces, notice="")
                else:
                    self.save(
                        db, session, phase="choose", options=[], notice=notice, inspect_id=None
                    )

    def face_step(self, session, photo):
        score, box, error = None, None, None
        try:
            if photo["digest"] is None:
                raise OSError("Original or preview is unavailable.")
            with self.database() as db:
                cached = db.execute(
                    "SELECT score, face FROM photo_content WHERE digest=? AND face_ready=1",
                    (photo["digest"],),
                ).fetchone()
            if cached:
                score, box = cached["score"], cached["face"]
            else:
                _, preview = self.prepare(session, photo)
                score, coordinates = self.analyzer.best(preview, session["reference"])
                box = json.dumps(coordinates) if coordinates else None
        except Exception as exc:
            error = photo_error(exc)
        with self.database(write=True) as db:
            if self.guard(db, session):
                if error is None:
                    db.execute(
                        """UPDATE photo_content SET face_ready=1, score=?, face=?
                        WHERE digest=? AND face_ready=0""",
                        (score, box, photo["digest"]),
                    )
                db.execute(
                    "UPDATE photo SET face_done=1, face_error=? WHERE id=?",
                    (error, photo["id"]),
                )

    def clear(self, session):
        # No supplied source path is used by cleanup.
        if self.previews.exists():
            shutil.rmtree(self.previews)
        self.previews.mkdir(mode=0o700)
        with self.database(write=True) as db:
            if self.guard(db, session):
                db.execute("DELETE FROM photo")
                db.execute("DELETE FROM photo_content")
                params = self.fresh()
                if session["phase"] == "reconfigure":
                    params.update(
                        root=session["root"],
                        bib=session["bib"],
                        phase="setup" if session["resume"] == "setup" else "inventory",
                        notice="Analysis updated. Previous detections must be rebuilt.",
                    )
                self.save(db, session, **params)

    def step(self):
        with self.database(write=True) as db:
            session = self.session(db)
            phase = session["phase"]
            if phase not in BUSY:
                return False
            photo = None
            if phase == "bib":
                photo = db.execute(
                    "SELECT * FROM photo WHERE bib_done=0 ORDER BY id LIMIT 1"
                ).fetchone()
                if photo is None:
                    self.end_bib(db, session)
                    return True
            elif phase == "inspect":
                photo = self.lookup(db, session["inspect_id"])
            elif phase == "faces":
                photo = db.execute(
                    "SELECT * FROM photo WHERE face_done=0 ORDER BY id LIMIT 1"
                ).fetchone()
                if photo is None:
                    self.save(db, session, phase="review")
                    return True
        if phase == "inventory":
            self.synchronize(session)
        elif phase == "bib":
            self.bib_step(session, photo)
        elif phase == "inspect":
            self.inspect_step(session, photo)
        elif phase == "faces":
            self.face_step(session, photo)
        else:
            self.clear(session)
        return True

    def work(self):
        while not self.stop.is_set():
            self.wakeup.clear()
            try:
                if self.step():
                    continue
            except (OSError, Invalid) as exc:
                with self.database(write=True) as db:
                    session = self.session(db)
                    if session["phase"] in BUSY:
                        self.save(
                            db,
                            session,
                            phase="paused",
                            notice=(
                                str(exc)
                                if isinstance(exc, Invalid)
                                else "Work stopped. Check that the folder or state is accessible, then retry."
                            ),
                            resume=session["phase"],
                        )
            except Exception:
                logging.error(
                    "The worker stopped unexpectedly. Restart Race Photo Finder to retry."
                )
                return
            self.wakeup.wait(0.75)

    def view(self, limit, show_low, review_filter):
        with self.database() as db:
            session = self.session(db)
            phase = session["phase"]
            counts = db.execute(
                f"""SELECT count(*) total, coalesce(sum(bib_done),0) bib_done,
                coalesce(sum(face_done),0) face_done, count(bib_error) bib_failed,
                count(face_error) face_failed,
                count(CASE WHEN face_done=1 AND score IS NULL AND face_error IS NULL THEN 1 END)
                no_face FROM {PHOTO_JOIN}"""
            ).fetchone()
            errors = db.execute(
                "SELECT name, bib_error, face_error FROM photo "
                "WHERE bib_error IS NOT NULL OR face_error IS NOT NULL ORDER BY name LIMIT 25"
            ).fetchall()
            inspect_id = session["inspect_id"]
            reference = self.lookup(db, inspect_id) if phase == "pick" else None
            result = [card(reference)] if reference else []
            total_candidates = len(result)
            if phase in {"choose", "bib", "faces", "review"}:
                ranks = (
                    ["(score IS NULL) ASC", "score DESC"] if phase in {"faces", "review"} else []
                )
                ranks += [
                    "coalesce(json_extract(bib, '$.exact'),0) DESC",
                    "coalesce(json_extract(bib, '$.confidence'),0) DESC",
                    "name ASC",
                ]
                available = (
                    "(bib IS NOT NULL OR score>=? OR review IS NOT NULL)"
                    if phase in {"faces", "review"}
                    else "(bib IS NOT NULL AND ? IS NOT NULL)"
                )
                selection = session["selection"]
                preferred = 0 if selection is None else selection["id"]
                order = ", ".join(ranks)
                filter_sql = {
                    "all": "1",
                    "unreviewed": "review IS NULL",
                    "confirmed": "review='confirmed'",
                    "rejected": "review='rejected'",
                }[review_filter if phase == "review" else "all"]
                candidates = (
                    f"WITH ranked AS (SELECT {PHOTO_FIELDS}, ROW_NUMBER() OVER "
                    f"(PARTITION BY digest ORDER BY (id=?) DESC, {order}) AS duplicate "
                    f"FROM {PHOTO_JOIN} WHERE {available} AND {filter_sql}) "
                    "SELECT * FROM ranked WHERE duplicate=1"
                )
                threshold = -1.0 if show_low else MIN_SIMILARITY
                total_candidates = db.execute(
                    f"SELECT count(*) FROM ({candidates})", (preferred, threshold)
                ).fetchone()[0]
                result = [
                    card(photo, selection)
                    for photo in db.execute(
                        f"{candidates} ORDER BY {order} LIMIT ?",
                        (preferred, threshold, limit),
                    )
                ]
            return {
                "phase": phase,
                "root": session["root"],
                "default_root": str(self.default_root),
                "bib": session["bib"],
                "notice": session["notice"],
                "counts": dict(counts),
                "options": [face["box"] for face in session["options"]] if phase == "pick" else [],
                "results": result,
                "total_candidates": total_candidates,
                "errors": [dict(error) for error in errors],
            }


def photo_error(exc):
    if isinstance(exc, TimeoutError):
        return "Analysis timed out. Refresh the folder to retry."
    if isinstance(exc, OSError):
        return "Photo is unavailable or could not be decoded. Check the file and refresh."
    return "Analysis failed. Refresh the folder to retry."


def card(photo, selection=None):
    selected = selection and photo["digest"] == selection["digest"]
    return {
        "id": photo["id"],
        "name": photo["name"],
        "bib": json.loads(photo["bib"] or "null"),
        "face": selection["box"] if selected else json.loads(photo["face"] or "null"),
        "score": None if selected else photo["score"],
        "reference": bool(selected),
        "review": photo["review"],
    }

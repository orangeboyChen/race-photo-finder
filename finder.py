"""Start Race Photo Finder on this Mac."""

import argparse
import fcntl
import mimetypes
import os
import subprocess
import sys
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from waitress import serve

from analysis_engine import SOURCE, Analyzer, model_paths, open_original
from workspace import Invalid, Workspace

WEB = SOURCE / "web"
WEB_DIST = WEB / "dist"
WEB_ASSETS = {"app.js", "style.css"}


def create_app(workspace, port):
    app = Flask(__name__, static_folder=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    picker_lock = threading.Lock()
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024

    @app.before_request
    def local_only():
        if request.host not in hosts:
            abort(403)
        if request.method == "POST" and (
            request.headers.get("Origin") != f"http://{request.host}"
            or request.headers.get("X-Race-Photo-Finder") != "1"
            or not request.is_json
        ):
            abort(403)

    @app.after_request
    def privacy(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'none'"
        )
        return response

    @app.errorhandler(Invalid)
    def invalid(error):
        return jsonify(error=str(error)), 409

    @app.get("/")
    def index():
        return send_from_directory(WEB, "index.html")

    @app.get("/assets/<name>")
    def assets(name):
        if name not in WEB_ASSETS:
            abort(404)
        return send_from_directory(WEB_DIST, name)

    @app.get("/api/state")
    def state():
        limit = max(1, min(20_000, request.args.get("limit", 48, type=int)))
        review = request.args.get("review", "all")
        if review not in {"all", "unreviewed", "confirmed", "rejected"}:
            abort(400)
        return jsonify(workspace.view(limit, request.args.get("low") == "1", review))

    @app.post("/api/<action>")
    def act(action):
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        if action == "folder":
            if not picker_lock.acquire(blocking=False):
                raise Invalid("A folder picker is already open on the Mac.")
            try:
                return jsonify(folder=workspace.analyzer.vision.choose())
            except (OSError, ValueError, subprocess.SubprocessError):
                raise Invalid(
                    "The Mac folder picker is unavailable. Enter the folder path."
                ) from None
            finally:
                picker_lock.release()
        workspace.action(action, data)
        return jsonify(ok=True)

    @app.get("/photo/<int:photo_id>/<mode>")
    def photo(photo_id, mode):
        if mode not in {"preview", "original", "download"}:
            abort(404)
        with workspace.database() as db:
            session = workspace.session(db)
            if session["phase"] in {"setup", "clear", "reconfigure"}:
                abort(404)
            row = workspace.lookup(db, photo_id)
        try:
            original = open_original(session["root"], row["name"], row["signature"])
        except (OSError, ValueError):
            return jsonify(error="Original moved or changed. Refresh the folder."), 410
        if mode == "preview":
            original.close()
            if row["digest"] is None:
                abort(404)
            preview = workspace.preview_path(row["digest"])
            if not preview.is_file():
                abort(404)
            return send_file(preview, mimetype="image/jpeg", conditional=False)

        name = Path(row["name"]).name
        mime = mimetypes.guess_type(name)[0]
        try:
            response = send_file(
                original,
                mimetype=mime,
                download_name=name,
                as_attachment=mode == "download",
                conditional=False,
            )
            response.content_length = os.fstat(original.fileno()).st_size
        except Exception:
            original.close()
            raise
        return response

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--state-dir", type=Path, default=Path(".race-photo-finder"))
    parser.add_argument("--install-models", action="store_true")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.exit(1, "Race Photo Finder requires macOS with Apple Vision and Xcode tools.\n")
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    if not args.install_models and any(not (WEB_DIST / name).is_file() for name in WEB_ASSETS):
        parser.exit(
            1,
            "Build the browser assets from the checkout with "
            "`bun install --frozen-lockfile` and `bun run build`.\n",
        )

    os.umask(0o077)
    state = args.state_dir.resolve()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = state / ".race-photo-finder-state"
    if not marker.is_file():
        if any(state.iterdir()):
            parser.exit(1, "Choose an empty directory for Race Photo Finder state.\n")
        marker.touch(mode=0o600)
    with (state / "service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "Another Race Photo Finder process is using this state directory.\n")
        try:
            if args.install_models:
                model_paths(state, install=True)
                print("Offline models are ready.")
                return
            photos = Path.cwd() / "photos"
            if state.is_relative_to(photos) or photos.is_relative_to(state):
                raise ValueError(
                    "Choose a state directory separate from the default photos folder."
                )
            photos.mkdir(mode=0o700, exist_ok=True)
            analyzer = Analyzer(state)
            workspace = Workspace(state, photos, analyzer)
            app = create_app(workspace, args.port)
            worker = threading.Thread(target=workspace.work, name="photo-worker", daemon=True)
            worker.start()
            print(f"Open http://127.0.0.1:{args.port} on this Mac.", flush=True)
            try:
                serve(app, host="127.0.0.1", port=args.port, threads=6)
            finally:
                workspace.stop.set()
                workspace.wakeup.set()
                worker.join(timeout=50)
                analyzer.vision.close()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

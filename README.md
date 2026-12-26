# Race Photo Finder

Find your race photos on a Mac. Enter a bib number, choose a photo and the runner’s
face, then review a combined gallery of bib and face candidates in your browser.

## Run locally

You need macOS 14 or later, Apple Silicon, Xcode Command Line Tools (`xcode-select --install`),
[uv](https://docs.astral.sh/uv/getting-started/installation/), and [Bun](https://bun.sh/docs/installation).
The project pins Python 3.13 and uses a project-local virtual environment.
Bun bundles the TypeScript and uses Dart Sass to compile SCSS. The local
Python service serves the built files from the same browser address.

From the checkout:

```sh
mkdir -p photos
bun install --frozen-lockfile
bun run build
uv sync --locked --no-dev
uv run --locked --no-dev finder.py --install-models
uv run --locked --no-dev --offline finder.py
```

Put the original JPEG, PNG or WebP files in `photos/` and open
[127.0.0.1:8765](http://127.0.0.1:8765). The server also creates this folder on
first startup. Use **Choose folder** or enter an absolute path for another folder
on the same Mac. The app scans subfolders and skips hidden entries and symlinks.
Use **Refresh folder / retry** to pick up changes or retry failed files. Use
`--port 8766` if the default port is occupied.

1. Enter the bib digits including leading zeros, then scan. Check the yellow
   box and choose a bib photo that shows the runner.
2. A single detected face advances automatically. If there are multiple faces,
   select a blue box. If there is no visible detection, choose another bib photo.
3. Review the ranking and confirm or reject candidates. The gallery shows each
   byte-identical original once, together with any available bib and face evidence.
   **Open original** opens the unmodified file. **Download** uses the browser’s
   native download with the original filename.

## State and privacy

- One search is saved at a time. Draft fields, the file inventory, completed
  scans, the selected photo or face, and review decisions are persisted. A
  restart resumes the queued phase and redoes an image only if its scan did not
  finish. If scanning was interrupted while listing the folder, enumeration
  restarts before the per-photo checkpoints are reused.
- SQLite and generated previews live under the ignored `.race-photo-finder/`.
  Its contents include source paths and the selected face’s embedding. Treat
  this directory as private and use a separate, app-owned folder when setting
  `--state-dir`. **Clear search** clears the database records and previews.
  It keeps the downloaded public models and leaves the source folder alone.
- The service listens on IPv4 loopback. Folder selection, processing, preview
  and downloads stay on the Mac. The explicit setup commands download
  dependencies and two checksum-verified model files. Scanning and review can
  run offline. Use the app with photo collections you have permission to
  process, since comparing faces uses biometric information.
- After originals move or change, refresh the folder. Byte-identical moves
  retain completed analysis and review decisions, even for the selected
  reference. A same-name replacement with different bytes gets a new scan.
  If the reference disappears, restore it and refresh or choose a different
  bib photo. A change to the analysis version rebuilds cached detections and
  asks for a new reference.

## Analysis and limitations

- [Apple Vision text recognition](https://developer.apple.com/documentation/vision/vnrecognizetextrequest)
  reads the requested numeric token and returns its location. The tool checks
  overlapping tiles when a strong full-image reading is absent. The displayed
  percentage is OCR confidence. Check for visually similar or cropped numbers.
- [Vision face detection](https://developer.apple.com/documentation/vision/vndetectfacerectanglesrequest)
  locates faces. [Vision image feature prints](https://developer.apple.com/documentation/vision/analyzing-image-similarity-with-feature-print)
  measure visual image distance. [Apple LocalAuthentication](https://developer.apple.com/documentation/localauthentication)
  provides device authentication without exposing face data. The documented
  [Apple Intelligence image prompting API](https://developer.apple.com/documentation/foundationmodels/analyzing-images-with-multimodal-prompting)
  analyzes images with generative prompts. The face-ranking pipeline uses the
  dedicated local [YuNet detector](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet)
  and [SFace embeddings](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface)
  so that detection and landmark alignment share the model’s supported input.
  Model weights are downloaded separately from OpenCV Zoo under their upstream terms.
- Face similarity is cosine similarity. The default gallery includes bib
  matches and faces with a score of at least 0.36. **Include low similarity**
  expands it to other detected faces. A score ranks candidates and can be wrong.
  Distance, helmets, motion blur, occlusion and crowded scenes can hurt recall
  or produce false matches. Compare the originals manually.
- HEIC, RAW and video are outside this version’s supported formats. Use JPEG,
  PNG or WebP copies for those files. Windows, Linux and Intel Macs are outside
  the tested support target. Performance and accuracy across full race
  collections have yet to be benchmarked.

## Development

Use `bun install --frozen-lockfile` and `uv sync --locked` to install the locked
dependencies. Run `bun run typecheck` and `bun run build` before testing.
Rerun the build after changing `web/app.ts` or `web/style.scss`. Run
`uv run ruff check .`, `uv run ruff format --check .` and `uv run pytest`.
The suite creates its own synthetic inputs and exercises Apple Vision on Mac
runners. CI runs on pull requests and pushes to `main`. The manual source
archive workflow packages the tracked tree as a workflow artifact.

# Repository instructions

- Use a focused branch and open a pull request. Write English Conventional Commits.
- Manage Python dependencies and commands through uv. Check in the lockfile.
- Keep recognition and photo serving local. The listener must stay on loopback.
  Use Apple Vision for OCR and describe model scores in terms users can verify.
- Preserve per-photo checkpoints, safe restart and clearing the app’s state
  without deleting source photos.
- Keep real images, personal paths, model weights, generated HTML, caches,
  face embeddings and databases out of commits. Generate synthetic test inputs.
  Review staged filenames and content and run a secret scan before pushing.
- Run Ruff, the JavaScript syntax check and pytest. Exercise native Apple
  Vision on macOS. When the user-facing workflow changes, also test it via the
  browser with synthetic photos, including restart and original download.
- CI runs on pull requests and on main. Keep the release workflow manual and
  package only tracked source files. Tagging or publishing requires an explicit request.

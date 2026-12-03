# Changelog / 更新记录

## 1.2.0 (2026-12-03)

- **Optional quality gates** (quick / verify / release), now under the single CLI: `cli.py quality [level]` (plan), `quality run [level]`, `quality approve`, `quality init [--dry-run]`. `management/quality.py` is the engine; running it directly still works.
- **Human approval**: commands run only after a person types `yes` in an interactive terminal (`quality approve`). The approval is a fingerprint of all steps and local programs; any change, or a freshly cloned project, needs a new approval. This is a speed bump against unattended AI runs and foreign configs, not a sandbox.
- **Exit codes**: 0 pass only; 1 failed / timeout / unavailable; 2 configuration error, not enabled or missing level; 3 plan only / needs approval. Results carry a `next` hint.
- **Layered config**: committed `management/quality.json` (shared steps); git-ignored `management/quality.local.json` (per-machine `programs` and extra steps) and `management/quality.state.json` (approval). `quality.example.json` removed; `quality init` drafts from existing `package.json` scripts and reports detected Godot / Unity / Unreal projects.
- **Safer runs**: failure output is the first 1 KB + last 3 KB, ANSI colours and progress redraws removed, secret-looking environment values and common token formats masked; timeouts kill the whole process group/tree; programs are resolved with `shutil.which` and shown in the plan; `cwd` accepts `\` separators and a missing directory is reported in the plan instead of failing it.
- **Upgrade tool**: `.gitignore` rules from the template are merged on every upgrade (whole-file, de-duplicated, existing content and line endings kept); `--apply-git-ignore` removed.
- `QUALITY.md` slimmed to the project contract; engine recipes moved to `docs/质量检查-引擎预设.md` (not copied into projects). `project.json` fields unchanged; templateVersion 1.0.0 / 1.1.0 / 1.2.0 are accepted. The example project was upgraded with the upgrade tool.

## 1.1.0 (2026-10-22)

- **Template upgrade tool** `tools/upgrade_project.py`: `--dry-run` lists differences only; the default run only adds missing files; `--apply-code` backs up old management code/protocol to `management/recovery/upgrade-<time>-from-<old>/`, replaces it, and migrates `templateVersion` in `project.json` (backup, history entry, revision +1). User-editable files (AGENTS.md, PROJECT.md, folder READMEs) are only reported; work files are never touched; refuses to run while the project lock exists.
- **AI CLI** `management/cli.py`: `status`, `add-task`, `add-version`, `submit-review`, `review`, `add-deliverable`, `preview-cleanup`. Uses the local API when the server is running, otherwise takes the same project lock and writes through `core.commit` (validation, history, recovery, atomic write). Write logic moved from `server.py` into shared `core.py`; the server lock is now JSON (includes port) and is released on SIGTERM.
- **Image review comparison**: the review page shows the previous image version of the same task side by side or as an onion-skin overlay slider (png/jpg/jpeg/webp/svg/gif). New read-only `GET /files/<relative path>` serves only regular image files inside the project; rejects traversal, symlinks and hidden files; SVG is served with a sandbox CSP.
- **Cleanup preview**: sorted by size with readable sizes, per-file details, category and total summaries; can generate `90-tmp/cleanup-YYYYMMDD.sh/.bat` containing only reviewable items, requiring typing `DELETE`, never executed automatically and never overwriting an existing script.
- `project.json` fields unchanged; templateVersion 1.0.0 and 1.1.0 are both accepted.
- The example project was upgraded with the upgrade tool.

## 1.0.0

- Initial release: per-project independent template, local workbench (Python standard library server + browser panel), tasks / immutable versions / reviews / deliverables / settlement / sealing, material batches and cleanup preview (no deletion), `tools/init_project.py`, macOS/Windows launchers, optional `project-start-kit` Skill, fictional example project.

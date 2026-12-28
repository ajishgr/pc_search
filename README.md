# PCSearch

PCSearch finds anything on your Windows PC in seconds. Search files and folders across all your drives by name, path, date, size, your own tags and notes, or the text inside them. Everything stays on your computer.

## Run

Requires [uv](https://docs.astral.sh/uv/) and Python 3.15 or newer (tested with 3.15.3; uv downloads it if needed).

```
uv sync                                       # create .venv and install dependencies
uv run pc-search                              # add --minimized to start in the tray
uv run python -m unittest discover -s tests
```

The index lives in `%LOCALAPPDATA%\PCSearch\index.db`. The first launch scans the configured drives in the background; partial results are searchable while it runs.

## Search

Multiple words match in any order across name, folder path and hints. Ranking: exact name > starts with > name > path > hint, with pinned and often-opened files floated up. Too few matches? Approximate matches (swapped/missing letters) are added and labelled.

| Syntax | Meaning |
|---|---|
| `"annual report"` | phrase |
| `-draft` | exclude |
| `*.pdf`, `inv*26`, `?` | wildcard against the file name (include a `\` to match the full path) |
| `re:^inv.*\d+$` | regular expression on the file name |
| `ext:pdf,docx` / `type:images` | extension / type group |
| `size:>10mb`, `size:<500kb`, `size:1mb..5mb` | size |
| `modified:2026`, `2026-03`, `2026-03-15`, `>2026-01-01`, `today`, `yesterday`, `7d` | date |
| `dir:D:\work` / `dir:invoices` | under a folder / parent path contains text |
| `drive:c,d` | drives |
| `is:file` / `is:folder` | kind |
| `content:word` | text inside indexed files (opt-in, see below) |

The filter bar (type, date, size, files/folders, drives) combines with these.

## Features

- **Views:** Search, Recent (grouped by day), Pinned, Hints (missing files are flagged; right-click to re-link).
- **Saved searches** (text + filters) and a **history** dropdown; window layout, columns and filters are remembered.
- **Live updates:** the index follows file changes while the app runs (watchdog), so re-scans are rarely needed.
- **Fast indexing (admin):** reads the NTFS master file table, so a drive indexes in seconds; sizes fill in in the background. Enable in Settings, then Tools > Restart as administrator.
- **Content search:** Settings > Content search, pick folders, then Tools > Index file contents. Text files only, SQLite FTS5.
- **Tools menu:** duplicate finder (size, then 64 KB sample, then full hash; nothing is deleted), folder-size tree, export results to CSV.
- **Details panel** with a preview (image thumbnail, first lines of text files, folder listing). Multi-select; drag results into other apps; Copy path copies all selected.
- **Global hotkey** (default Ctrl+Alt+W, configurable), tray icon, start with Windows, light/dark theme (follows Windows), long-path (>260 chars) support.
- Shortcuts: Ctrl+F/Ctrl+L focus search, Down moves to results, Enter opens, Ctrl+C copies path, Ctrl+1..4 views, F5 re-scan, Esc clears.

## Notes

- Fast indexing needs administrator rights and could only be verified against synthetic MFT data, not a live volume, on the machine it was written on. If it fails it falls back to the normal scan and says so in the status bar.
- Items inside OneDrive-style cloud folders are indexed like any other file; hidden/system files are skipped unless enabled.

## About

PCSearch 1.0, created by Ajish Gopal Rajagopalan. Also shown in the app under Tools > About PCSearch (and the tray menu).

## License

PCSearch's source code is released under the [MIT License](LICENSE). Dependencies
keep their own licenses, including Qt and PySide6 under LGPL v3; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). This repository does not
distribute a prebuilt executable. If you build and redistribute one, include the
applicable notices and comply with the licenses of the components in that build.

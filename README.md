# RKT Music Collection Tools

[Releases](https://github.com/RKTMedia/rkt-music-collection-tools/releases) · [History](CHANGELOG.md) · [Git](https://github.com/RKTMedia/rkt-music-collection-tools/commits/main/) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/RKTMedia/rkt-music-collection-tools/issues/new/choose)

[Русская версия](README.ru.md)

A local workflow for researching and organizing a personal music collection. It combines a review dashboard, browser-assisted search capture, metadata review, authorized-source tracking, optional qBittorrent handoff, and local audio-file inspection. The application stores its working state in a local SQLite database.

## Requirements

- Python 3.10 or later
- Packages listed in `requirements.txt`
- FFmpeg and ffprobe in `PATH` for audio inspection
- qBittorrent and a local configuration only for the optional download workflow

## Windows setup

```bat
install.cmd
start.cmd
```

The dashboard opens at `http://127.0.0.1:8765/`. On first startup, the app creates a new empty database under `data/`; no collection, queue, audio files, or previous database is included in this repository.

You can also start the app manually with `python app.py --open`.

## Optional browser extension

Load the `extension/` folder as an unpacked extension in a Chromium-based browser. It is optional and is used with the local dashboard for browser-assisted capture.

## Optional qBittorrent configuration

Download-related actions require a qBittorrent instance and locally approved records with an authorized source and rights basis. Copy `local_config.example.json` to `local_config.json`, then set your own qBittorrent URL, username, password, save path, and category. The local file is ignored by Git. Alternatively, set `RKT_QBIT_PASSWORD` in the process environment instead of saving the password in the config file.

An optional queue workbook must be named `RKT_MUSIC_SEARCH_QUEUE.xlsx` and placed in the project root before using the import action. Do not commit the workbook, database, exports, or music files: they may contain personal collection data.

## Data and privacy

The database, exports, queue workbooks, local configuration, audio files, and generated reports are intentionally excluded from the public source snapshot. Keep your local `data/` and `local_config.json` private. Review generated exports before sharing them.

## License

RKTMedia-authored code is available under the MIT License. See [LICENSE](LICENSE).

# Third-party notices

PCSearch's own source code is licensed under the MIT License (see [LICENSE](LICENSE)).
This repository distributes source code, not a prebuilt executable. The application
uses the runtime components below when installed and run from source; they keep
their own licenses.

| Component | Version built with | License | Text | Source |
|---|---|---|---|---|
| Qt 6 | 6.12.1 | LGPL v3 | [LGPL-3.0](licenses/LGPL-3.0.txt), [GPL-3.0](licenses/GPL-3.0.txt) | https://download.qt.io/official_releases/qt/ |
| PySide6 (Essentials) and Shiboken6 | 6.12.1 | LGPL v3 | same as above | https://code.qt.io/cgit/pyside/pyside-setup.git/ |
| watchdog | 7.1.1 | Apache 2.0 | [license](licenses/Apache-2.0-watchdog.txt), [copyright](licenses/watchdog-COPYING.txt) | https://github.com/gorakhargosh/watchdog |
| Python | 3.15.3 | PSF License | [license](licenses/Python-LICENSE.txt) | https://www.python.org/downloads/source/ |

Qt, PySide6 and Shiboken6 are used unmodified. Qt itself contains further
third-party code, listed at https://doc.qt.io/qt-6/licenses-used-in-qt.html.

This repository does not include a build script or distribute an executable.
Anyone who builds and distributes one (for example with PyInstaller) must include
the applicable third-party notices and comply with the licenses of the exact
components bundled in that build, including the build tool's own terms.

## Using your own version of Qt or PySide6

You may replace the LGPL libraries with your own versions. Get the PCSearch source,
run `uv sync`, install the versions you want into `.venv` with `uv pip install`,
then start the app with `uv run --no-sync pc-search` so uv does not restore the
locked versions. If you redistribute a build that includes them, check and meet
the applicable LGPL requirements.

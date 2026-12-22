# Third-party notices

PCSearch's own source code is licensed under the MIT License (see [LICENSE](LICENSE)).
This repository distributes source code, not a prebuilt executable. The application
uses the runtime components below when installed and run from source; they keep
their own licenses.

| Component | Version built with | License | Text | Source |
|---|---|---|---|---|
| Qt 6 | 6.12.1 | LGPL v3 | [LGPL-3.0](licenses/LGPL-3.0.txt), [GPL-3.0](licenses/GPL-3.0.txt) | https://download.qt.io/official_releases/qt/ |
| PySide6 (Essentials) and Shiboken6 | 6.12.1 | LGPL v3 | same as above | https://code.qt.io/cgit/pyside/pyside-setup.git/ |
| watchdog | 6.0.0 | Apache 2.0 | [license](licenses/Apache-2.0-watchdog.txt), [copyright](licenses/watchdog-COPYING.txt) | https://github.com/gorakhargosh/watchdog |
| Python | 3.13.17 | PSF License | [license](licenses/Python-LICENSE.txt) | https://www.python.org/downloads/source/ |

Qt, PySide6 and Shiboken6 are used unmodified. Qt itself contains further
third-party code, listed at https://doc.qt.io/qt-6/licenses-used-in-qt.html.

The optional `build.ps1` script uses PyInstaller to create an executable locally.
This repository does not distribute that executable. Anyone who distributes an
executable they build must include the applicable third-party notices and comply
with the licenses of the exact components bundled in that build, including the
PyInstaller bootloader exception terms.

## Using your own version of Qt or PySide6

You may replace the LGPL libraries with your own versions. Get the PCSearch source,
install the versions you want into `.venv`, then either run `run.py` directly or
rebuild the executable with `build.ps1` (see [README.md](README.md)). If you
redistribute that executable, check and meet the applicable LGPL requirements.

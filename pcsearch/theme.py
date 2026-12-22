"""Dark mode, app icon."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap

_default_style = None


def system_prefers_dark():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def apply_theme(app, mode):
    """mode: auto | light | dark."""
    global _default_style
    if _default_style is None:
        _default_style = app.style().objectName()
    dark = mode == "dark" or (mode == "auto" and system_prefers_dark())
    if dark:
        app.setStyle("Fusion")
        p = QPalette()
        c = QColor
        p.setColor(QPalette.ColorRole.Window, c(32, 32, 32))
        p.setColor(QPalette.ColorRole.WindowText, c(230, 230, 230))
        p.setColor(QPalette.ColorRole.Base, c(24, 24, 24))
        p.setColor(QPalette.ColorRole.AlternateBase, c(40, 40, 40))
        p.setColor(QPalette.ColorRole.Text, c(230, 230, 230))
        p.setColor(QPalette.ColorRole.Button, c(48, 48, 48))
        p.setColor(QPalette.ColorRole.ButtonText, c(230, 230, 230))
        p.setColor(QPalette.ColorRole.ToolTipBase, c(48, 48, 48))
        p.setColor(QPalette.ColorRole.ToolTipText, c(230, 230, 230))
        p.setColor(QPalette.ColorRole.Highlight, c(0, 120, 212))
        p.setColor(QPalette.ColorRole.HighlightedText, c(255, 255, 255))
        p.setColor(QPalette.ColorRole.PlaceholderText, c(140, 140, 140))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
            p.setColor(QPalette.ColorGroup.Disabled, role, c(120, 120, 120))
        app.setPalette(p)
    else:
        app.setStyle(_default_style)
        app.setPalette(app.style().standardPalette())


def make_pixmap(size=256):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 103, 192))
    p.drawRoundedRect(QRectF(s * 0.04, s * 0.04, s * 0.92, s * 0.92), s * 0.2, s * 0.2)
    p.setBrush(QColor(255, 255, 255))  # document
    p.drawRoundedRect(QRectF(s * 0.2, s * 0.16, s * 0.42, s * 0.54), s * 0.04, s * 0.04)
    pen = QPen(QColor(0, 103, 192), s * 0.03)
    p.setPen(pen)
    for y in (0.28, 0.38, 0.48):
        p.drawLine(int(s * 0.27), int(s * y), int(s * 0.55), int(s * y))
    p.setBrush(QColor(0, 103, 192, 0))  # magnifier
    p.setPen(QPen(QColor(255, 196, 0), s * 0.07, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(QColor(255, 255, 255, 60))
    p.drawEllipse(QRectF(s * 0.42, s * 0.42, s * 0.28, s * 0.28))
    p.drawLine(int(s * 0.66), int(s * 0.66), int(s * 0.82), int(s * 0.82))
    p.end()
    return pm


def app_icon():
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(make_pixmap(sz))
    return icon

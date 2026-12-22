DEFAULTS = {
    "roots": ["C:\\"],
    "excludes": [
        "C:\\Windows",
        "C:\\Program Files",
        "C:\\Program Files (x86)",
        "C:\\$Recycle.Bin",
        "C:\\System Volume Information",
        "AppData",
    ],
    "include_hidden": False,
    "recent_days": 14,
    "rescan_on_start": False,
    "rescan_hours": 0,
    "close_to_tray": False,
    "first_run_shown": False,
    "live_updates": True,
    "fast_index": False,
    "hotkey": "Ctrl+Alt+W",
    "theme": "auto",
    "content_enabled": False,
    "content_folders": [],
    "content_exts": ["txt", "md", "py", "c", "h", "cpp", "cs", "java", "js", "ts", "json", "xml", "html",
                     "css", "csv", "log", "ini", "yaml", "yml", "toml", "bat", "ps1", "sql", "tex", "rst"],
    "content_max_mb": 2,
    "history": [],
    "ui_state": {},
}


class Settings:
    def __init__(self, db):
        self.db = db

    def get(self, key):
        return self.db.get_setting(key, DEFAULTS[key])

    def set(self, key, value):
        self.db.set_setting(key, value)

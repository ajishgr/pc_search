"""File type groups used by the filters and the type: operator."""

TYPES = {
    "Documents": {"doc", "docx", "pdf", "txt", "rtf", "odt", "md", "xls", "xlsx", "csv",
                  "ppt", "pptx", "epub"},
    "Images": {"jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "tif", "tiff", "heic", "ico"},
    "Videos": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v"},
    "Audio": {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma"},
    "Archives": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"},
    "Code": {"py", "c", "h", "cpp", "hpp", "cs", "java", "js", "ts", "json", "xml", "html",
             "css", "sh", "ps1", "bat", "sql", "yaml", "yml", "toml", "ini"},
}

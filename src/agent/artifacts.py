"""应用生成的本地文件按用户存放。"""
from hashlib import sha256
import os
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

DOWNLOAD_ROOT = Path(__file__).resolve().parents[1] / "download"


def download_directory(user_id: str, root: Path = DOWNLOAD_ROOT) -> Path:
    return root / sha256(user_id.encode("utf-8")).hexdigest()


def valid_filename(name: str) -> bool:
    return (0 < len(name) <= 180 and not name.endswith((" ", "."))
            and all(char not in '<>:"/\\|?*' and ord(char) >= 32 for char in name)
            and not PureWindowsPath(name).is_reserved())


def download_url(filename: str) -> str:
    root_url = os.getenv("PUBLIC_API_BASE_URL", "http://localhost:8000").rstrip("/")
    return f"{root_url}/api/download/{quote(filename, safe='')}"

from __future__ import annotations

import io
import os
import shutil
import stat
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from threading import Lock

_REPOSITORY_ZIP = (
    "https://github.com/MinhSangGDVN/Python-GMDprivateServer/"
    "archive/refs/heads/master.zip"
)
_ARCHIVE_ROOT = "Python-GMDprivateServer-master"
_MAX_ARCHIVE_SIZE = 100 * 1024 * 1024
_MAX_EXPANDED_SIZE = 250 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 10_000
_PROTECTED_ROOTS = {".git", ".env", ".env.lock", "data", ".venv", "venv", "__pycache__"}
_UPDATE_LOCK = Lock()


def _download_archive() -> bytes:
    request = urllib.request.Request(
        _REPOSITORY_ZIP,
        headers={"User-Agent": "Python-GMDprivateServer updater"},
    )
    chunks = []
    total = 0
    with urllib.request.urlopen(request, timeout=60) as response:
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > _MAX_ARCHIVE_SIZE:
                raise RuntimeError("Core update archive exceeds the 100 MiB download limit")
            chunks.append(chunk)
    return b"".join(chunks)


def _protected_path(relative_path: Path) -> bool:
    if relative_path.parts[0].casefold() in _PROTECTED_ROOTS:
        return True
    protected_subpath = tuple(part.casefold() for part in relative_path.parts[:2])
    if protected_subpath == ("tools", "logs"):
        return True
    filename = relative_path.name.casefold()
    if filename.startswith(".env.") and filename != ".env.example":
        return True
    return relative_path.suffix.casefold() in {
        ".db",
        ".sqlite",
        ".sqlite3",
        ".log",
        ".pyc",
    }


def _apply_archive(dest_dir: Path, archive_bytes: bytes) -> int:
    dest_root = dest_dir.resolve()
    copied_files: list[tuple[Path, Path, int]] = []
    total_size = 0

    with tempfile.TemporaryDirectory(prefix="gdps-core-update-") as temporary:
        staging_root = Path(temporary)
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            entries = archive.infolist()
            if len(entries) > _MAX_ARCHIVE_ENTRIES:
                raise RuntimeError("Core update archive contains too many entries")

            for entry in entries:
                name = entry.filename
                if "\\" in name or name.startswith("/"):
                    raise RuntimeError("Core update archive contains an unsafe path")
                parts = PurePosixPath(name).parts
                if (
                    not parts
                    or parts[0] != _ARCHIVE_ROOT
                    or any(part in {"", ".", ".."} for part in parts)
                ):
                    raise RuntimeError("Core update archive has an unexpected path")
                if len(parts) == 1 or entry.is_dir():
                    continue

                relative_path = Path(*parts[1:])
                mode = (entry.external_attr >> 16) & 0xFFFF
                file_type = stat.S_IFMT(mode)
                if file_type and file_type != stat.S_IFREG:
                    raise RuntimeError("Core update archive contains a non-regular file")
                if entry.flag_bits & 0x1:
                    raise RuntimeError("Encrypted files are not allowed in the core update")

                total_size += entry.file_size
                if total_size > _MAX_EXPANDED_SIZE:
                    raise RuntimeError("Core update archive exceeds the 250 MiB expanded size limit")
                if _protected_path(relative_path):
                    continue

                staged_file = staging_root / relative_path
                staged_file.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(entry) as source, staged_file.open("wb") as target:
                    while chunk := source.read(1024 * 1024):
                        written += len(chunk)
                        if written > entry.file_size or written > _MAX_EXPANDED_SIZE:
                            raise RuntimeError("Core update archive entry exceeded its declared size")
                        target.write(chunk)
                if written != entry.file_size:
                    raise RuntimeError("Core update archive entry was incomplete")
                file_mode = mode & 0o777 or 0o644
                copied_files.append((staged_file, relative_path, file_mode))

        if not copied_files:
            raise RuntimeError("Core update archive did not contain any updatable files")

        for staged_file, relative_path, file_mode in copied_files:
            target = dest_root / relative_path
            if not target.parent.resolve().is_relative_to(dest_root):
                raise RuntimeError("Core update target resolves outside the server directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.resolve().is_relative_to(dest_root):
                raise RuntimeError("Core update target resolves outside the server directory")
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{target.name}.update-",
                dir=target.parent,
            )
            os.close(fd)
            temporary_file = Path(temporary_name)
            try:
                shutil.copyfile(staged_file, temporary_file)
                temporary_file.chmod(file_mode)
                temporary_file.replace(target)
            finally:
                temporary_file.unlink(missing_ok=True)

    return len(copied_files)


def update_from_core(dest_dir: Path) -> int:
    with _UPDATE_LOCK:
        return _apply_archive(dest_dir, _download_archive())

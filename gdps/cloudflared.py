from __future__ import annotations

import asyncio
import hashlib
import io
import os
import platform
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from .config import Settings


def _asset_name() -> str:
    system, machine = platform.system(), platform.machine().lower()
    if system == "Linux":
        names = {"x86_64": "linux-amd64", "aarch64": "linux-arm64"}
    elif system == "Darwin":
        names = {"x86_64": "darwin-amd64.tgz", "arm64": "darwin-arm64.tgz"}
    elif system == "Windows":
        names = {"amd64": "windows-amd64.exe", "x86_64": "windows-amd64.exe"}
    else:
        names = {}
    try:
        return "cloudflared-" + names[machine]
    except KeyError as exc:
        raise RuntimeError(f"Unsupported Cloudflared platform: {system} {machine}") from exc


def _binary_path(settings: Settings) -> Path:
    if platform.system() == "Windows" and settings.cloudflared_path.suffix.lower() != ".exe":
        return settings.cloudflared_path.with_suffix(".exe")
    return settings.cloudflared_path


def _download_verified(settings: Settings) -> None:
    if not settings.cloudflared_version or len(settings.cloudflared_sha256) != 64:
        raise RuntimeError(
            "Cloudflared requires CLOUDFLARED_VERSION and a 64-character "
            "CLOUDFLARED_SHA256 from the official release"
        )
    if any(c not in "0123456789abcdef" for c in settings.cloudflared_sha256):
        raise RuntimeError("CLOUDFLARED_SHA256 must contain only hexadecimal characters")

    asset = _asset_name()
    url = (
        "https://github.com/cloudflare/cloudflared/releases/download/"
        f"{settings.cloudflared_version}/{asset}"
    )
    target = _binary_path(settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    is_archive = asset.endswith(".tgz")
    receipt = target.with_name(target.name + ".sha256")
    if target.exists() and (
        (not is_archive and _sha256(target) == settings.cloudflared_sha256)
        or (
            is_archive
            and receipt.exists()
            and receipt.read_text(encoding="ascii").strip() == settings.cloudflared_sha256
        )
    ):
        return

    fd, temp_name = tempfile.mkstemp(prefix="cloudflared-", dir=target.parent)
    os.close(fd)
    temp = Path(temp_name)
    binary_temp: Path | None = None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "GDPS-Python-Server"})
        with urllib.request.urlopen(request, timeout=60) as response, temp.open("wb") as out:
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 100 * 1024 * 1024:
                    raise RuntimeError("Cloudflared download exceeded the 100 MiB size limit")
                out.write(chunk)
        if _sha256(temp) != settings.cloudflared_sha256:
            raise RuntimeError("Downloaded Cloudflared SHA-256 did not match configuration")
        if is_archive:
            fd, binary_temp_name = tempfile.mkstemp(prefix="cloudflared-bin-", dir=target.parent)
            os.close(fd)
            binary_temp = Path(binary_temp_name)
            with tarfile.open(temp, mode="r:gz") as archive:
                binaries = [
                    member
                    for member in archive.getmembers()
                    if Path(member.name).name == "cloudflared" and member.isfile()
                ]
                if len(binaries) != 1 or binaries[0].size <= 0 or binaries[0].size > 100 * 1024 * 1024:
                    raise RuntimeError("Cloudflared archive did not contain exactly one valid binary")
                source = archive.extractfile(binaries[0])
                if source is None:
                    raise RuntimeError("Could not read the Cloudflared binary from its archive")
                with source, binary_temp.open("wb") as out:
                    while chunk := source.read(1024 * 1024):
                        out.write(chunk)
        else:
            binary_temp = temp
        binary_temp.chmod(0o755)
        binary_temp.replace(target)
        if is_archive:
            receipt.write_text(settings.cloudflared_sha256 + "\n", encoding="ascii")
    finally:
        temp.unlink(missing_ok=True)
        if binary_temp is not None:
            binary_temp.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


async def start_tunnel(settings: Settings) -> asyncio.subprocess.Process | None:
    if not settings.cloudflared_enabled:
        return None
    await asyncio.to_thread(_download_verified, settings)
    if not settings.cloudflared_token:
        raise RuntimeError("CLOUDFLARED_ENABLED requires CLOUDFLARED_TOKEN")
    process = await asyncio.create_subprocess_exec(
        str(_binary_path(settings)),
        "tunnel",
        "run",
        "--token",
        settings.cloudflared_token,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await asyncio.sleep(0.25)
    if process.returncode is not None:
        raise RuntimeError(f"Cloudflared exited during startup with code {process.returncode}")
    return process

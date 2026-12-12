from __future__ import annotations

import hashlib
import ipaddress
import math
import re
from collections.abc import Iterable

import aiosqlite

_AUDIO_TRACKS = (
    "Stereo Madness by ForeverBound",
    "Back on Track by DJVI",
    "Polargeist by Step",
    "Dry Out by DJVI",
    "Base after Base by DJVI",
    "Can't Let Go by DJVI",
    "Jumper by Waterflame",
    "Time Machine by Waterflame",
    "Cycles by DJVI",
    "xStep by DJVI",
    "Clutterfunk by Waterflame",
    "Theory of Everything by DJ Nate",
    "Electroman Adventures by Waterflame",
    "Club Step by DJ Nate",
    "Electrodynamix by DJ Nate",
    "Hexagon Force by Waterflame",
    "Blast Processing by Waterflame",
    "Theory of Everything 2 by DJ Nate",
    "Geometrical Dominator by Waterflame",
    "Deadlocked by F-777",
    "Fingerbang by MDK",
    "The Seven Seas by F-777",
    "Viking Arena by F-777",
    "Airborne Robots by F-777",
    "Secret by RobTopGames",
    "Payload by Dex Arson",
    "Beast Mode by Dex Arson",
    "Machina by Dex Arson",
    "Years by Dex Arson",
    "Frontlines by Dex Arson",
    "Space Pirates by Waterflame",
    "Striker by Waterflame",
    "Embers by Dex Arson",
    "Round 1 by Dex Arson",
    "Monster Dance Off by F-777",
)
_GAUNTLETS = (
    "Unknown", "Fire", "Ice", "Poison", "Shadow", "Lava", "Bonus", "Chaos",
    "Demon", "Time", "Crystal", "Magic", "Spike", "Monster", "Doom", "Death",
    "Forest", "Rune", "Force", "Spooky", "Dragon", "Water", "Haunted", "Acid",
    "Witch", "Power", "Potion", "Snake", "Toxic", "Halloween", "Treasure",
    "Ghost", "Spider", "Gem", "Inferno", "Portal", "Strange", "Fantasy",
    "Christmas", "Surprise", "Mystery", "Cursed", "Cyborg", "Castle", "Grave",
    "Temple", "World", "Galaxy", "Universe", "Discord", "Split",
)


def get_audio_track(track_id: int) -> str:
    if 0 <= track_id < len(_AUDIO_TRACKS):
        return _AUDIO_TRACKS[track_id]
    return "Unknown by DJVI"


def get_difficulty(difficulty: int, auto: int, demon: int) -> str:
    if auto:
        return "Auto"
    if demon:
        return "Demon"
    return {
        0: "N/A",
        10: "Easy",
        20: "Normal",
        30: "Hard",
        40: "Harder",
        50: "Insane",
    }.get(difficulty, "Unknown")


def get_diff_from_stars(stars: int) -> dict[str, int | str]:
    mapping = {
        1: (50, 1, 0, "Auto"),
        2: (10, 0, 0, "Easy"),
        3: (20, 0, 0, "Normal"),
        4: (30, 0, 0, "Hard"),
        5: (30, 0, 0, "Hard"),
        6: (40, 0, 0, "Harder"),
        7: (40, 0, 0, "Harder"),
        8: (50, 0, 0, "Insane"),
        9: (50, 0, 0, "Insane"),
        10: (50, 0, 1, "Demon"),
    }
    difficulty, auto, demon, name = mapping.get(stars, (0, 0, 0, f"N/A: {stars}"))
    return {"diff": difficulty, "auto": auto, "demon": demon, "name": name}


def get_length(length: int) -> str:
    return {
        0: "Tiny",
        1: "Short",
        2: "Medium",
        3: "Long",
        4: "XL",
        5: "Platformer",
    }.get(length, "Unknown")


def get_game_version(version: int) -> float | str:
    if version > 17:
        return version / 10
    if version == 11:
        return "1.8"
    if version == 10:
        return "1.7"
    return f"1.{version - 1}"


def get_demon_difficulty(difficulty: int) -> str:
    return {
        3: "Easy",
        4: "Medium",
        5: "Insane",
        6: "Extreme",
    }.get(difficulty, "Hard")


def get_diff_from_name(name: str) -> tuple[int, int, int]:
    return {
        "easy": (10, 0, 0),
        "normal": (20, 0, 0),
        "hard": (30, 0, 0),
        "harder": (40, 0, 0),
        "insane": (50, 0, 0),
        "auto": (50, 0, 1),
        "demon": (50, 1, 0),
    }.get(name.lower(), (0, 0, 0))


def get_gauntlet_name(gauntlet_id: int) -> str:
    if 0 <= gauntlet_id < len(_GAUNTLETS):
        return _GAUNTLETS[gauntlet_id]
    return _GAUNTLETS[0]


def make_time(seconds: int) -> str:
    units = (
        (31_536_000, "year"),
        (2_628_000, "month"),
        (604_800, "week"),
        (86_400, "day"),
        (3_600, "hour"),
        (60, "minute"),
    )
    for divisor, name in units:
        if seconds >= divisor:
            count = math.floor(seconds / divisor)
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def gen_seed2_no_xor(level_string: str | bytes) -> str:
    value = level_string.encode("utf-8") if isinstance(level_string, str) else level_string
    sample = bytearray(b"aaaaa")
    if value:
        stride = max(1, len(value) // 50)
        for index, position in enumerate(range(0, len(value), stride)):
            if index >= 50:
                break
            if index >= len(sample):
                sample.extend(b"a" * (index + 1 - len(sample)))
            sample[index] = value[position]
    return hashlib.sha1(bytes(sample) + b"xI25fpAapCQg").hexdigest()


async def gen_pack(db: aiosqlite.Connection, pack_ids: Iterable[int]) -> str:
    hash_input: list[str] = []
    for pack_id in pack_ids:
        cursor = await db.execute(
            "SELECT ID, stars, coins FROM mappacks WHERE ID=? LIMIT 1", (pack_id,)
        )
        pack = await cursor.fetchone()
        if pack is None:
            raise ValueError(f"Unknown map pack ID: {pack_id}")
        identity = str(int(pack["ID"]))
        hash_input.append(
            f"{identity[0]}{identity[-1]}{int(pack['stars'])}{int(pack['coins'])}"
        )
    return hashlib.sha1(("".join(hash_input) + "xI25fpAapCQg").encode()).hexdigest()


def ip_in_range(address: str, range_spec: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    spec = range_spec.strip()
    if not spec:
        return False
    try:
        if "-" in spec:
            lower_text, upper_text = spec.split("-", 1)
            lower, upper = ipaddress.ip_address(lower_text), ipaddress.ip_address(upper_text)
            return lower.version == ip.version == upper.version and int(lower) <= int(ip) <= int(upper)
        if "/" in spec:
            network_text, mask_text = spec.split("/", 1)
            if "." in network_text and network_text.count(".") < 3:
                octets = network_text.split(".")
                network_text = ".".join(octets + ["0"] * (4 - len(octets)))
            network_address = ipaddress.ip_address(network_text)
            if network_address.version != ip.version:
                return False
            if ip.version == 4 and "." in mask_text:
                mask = int(ipaddress.IPv4Address(mask_text.replace("*", "0")))
                return (int(ip) & mask) == (int(network_address) & mask)
            return ip in ipaddress.ip_network(f"{network_text}/{mask_text}", strict=False)
        if "*" in spec:
            if ip.version != 4:
                return False
            octets = spec.split(".")
            if len(octets) != 4 or any(
                item != "*" and (not item.isascii() or not item.isdigit() or int(item) > 255)
                for item in octets
            ):
                return False
            return all(
                item == "*" or int(item) == actual
                for item, actual in zip(octets, map(int, str(ip).split(".")))
            )
        return False
    except (ValueError, ipaddress.AddressValueError, ipaddress.NetmaskValueError):
        return False


def ipv4_decbin32(address: str) -> str:
    return format(int(ipaddress.IPv4Address(address)), "032b")


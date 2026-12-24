#!/usr/bin/env python3
"""Adapt the 36 CK3 1.21 common_body animations for the CBO Animation rig.

Use local game and mod files only. Dry run by default; --apply creates missing
overrides in CBO Animation, never in the game directory. Python 3.9+.
"""
import argparse
import hashlib
from pathlib import Path
import re
import struct
import sys

REL = Path("gfx/models/portraits/male_body")
ASSET_HASH = "5d0b0591c93992b082e38bd2fd950b8412bfbd587f84af9d779b0c26ba1acfdd"
MESH_HASH = "dfa034a85d09faab2091e42cf9c1fdcfa1176156c1b06a494ea47e3932d6e666"
DONOR_HASH = "4b0ae2a5b9268677dae36d04d9be1fb22bc0edf8606734fa00d97feda3a57a3e"
EXTRA_HASH = "80e9b901e85cc6ad41d129fb56cc1cb0ba11ba726aa7c5c6357cbc4506ab8d84"
DONKEY = "male_body_donkey_riding.anim"
DONKEY_HASH = "4191cd51f64cafaefefadd8ab2ea940703db374169c3eb754c817bd50be105cb".lower()
MARKER = "# CK3 1.21: restore missing vanilla animation mappings"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verified(path, expected):
    data = path.read_bytes()
    require(sha(data) == expected, f"Unexpected file revision: {path}")
    return data


def parse_anim(data):
    pos = 4

    def take(length):
        nonlocal pos
        require(0 <= length <= len(data) - pos, f"Unexpected EOF at {pos}")
        result = data[pos:pos + length]
        pos += length
        return result

    def tag(expected):
        require(take(len(expected)) == expected, f"Invalid tag at {pos}")

    def u32():
        return struct.unpack("<I", take(4))[0]

    def prop(name, kind, count):
        tag(b"!" + bytes([len(name)]) + name + kind)
        require(u32() == count, f"Invalid element count for {name!r}")
        return take(count * 4)

    require(data[:4] == b"@@b@", "Invalid PDX header")
    prop(b"pdxasset", b"i", 2)
    tag(b"[info\0")
    prop(b"fps", b"f", 1)
    frames = struct.unpack("<I", prop(b"sa", b"i", 1))[0]
    tag(b"!\x01ji")
    require(u32() == 1, "Invalid joint count property")
    joint_offset = pos
    joints = u32()
    require(0 < joints < 1000 and frames > 0, "Invalid animation metadata")

    names, flags, offsets = [], [], []
    for _ in range(joints):
        offsets.append(pos)
        tag(b"[[")
        end = data.index(0, pos)
        names.append(take(end - pos).decode("ascii"))
        tag(b"\0")
        tag(b"!\x02sas")
        require(u32() == 1, "Invalid sample flags")
        flag = take(u32())
        require(flag.endswith(b"\0"), "Invalid sample flag terminator")
        flag = flag[:-1]
        require(set(flag) <= set(b"tqs") and len(set(flag)) == len(flag),
                "Unknown or repeated dynamic channel")
        flags.append(flag)
        for name, size in ((b"t", 3), (b"q", 4), (b"s", 3)):
            prop(name, b"f", size)

    sample_offset = pos
    tag(b"[samples\0")
    seen = set()
    while pos < len(data):
        require(data[pos:pos + 2] == b"!\x01", "Invalid samples block")
        channel = data[pos + 2:pos + 3]
        require(channel in (b"t", b"q", b"s") and channel not in seen,
                "Invalid sample channel")
        seen.add(channel)
        dimensions = 4 if channel == b"q" else 3
        prop(channel, b"f", frames * dimensions * sum(channel in f for f in flags))
    require(all(k in seen or not any(k in f for f in flags)
                for k in (b"t", b"q", b"s")), "Missing sample channel")
    require(len(set(names)) == joints, "Duplicate joint names")
    return dict(joints=joints, joint_offset=joint_offset, names=names,
                flags=flags, offsets=offsets, sample=sample_offset, frames=frames)


def reference_block(donor):
    ref = parse_anim(donor)
    require(ref["joints"] == 169, "Expected 169 reference joints")
    require(not any(ref["flags"][134:]), "Extra joints have dynamic tracks")
    extra = donor[ref["offsets"][134]:ref["sample"]]
    require(len(extra) == 3882 and sha(extra) == EXTRA_HASH,
            "Unexpected reference joint block")
    return ref, extra


def adapt(data, ref, extra):
    src = parse_anim(data)
    require(src["joints"] == 134 and src["names"] == ref["names"][:134],
            "Original skeleton count, names or order differ")
    offset = src["sample"]
    result = bytearray(data[:offset] + extra + data[offset:])
    struct.pack_into("<I", result, src["joint_offset"], 169)
    result = bytes(result)
    check = parse_anim(result)
    require(check["names"] == ref["names"], "Generated skeleton differs")
    require(check["frames"] == src["frames"], "Frame count changed")
    require(check["flags"] == src["flags"] + [b""] * 35, "Sample flags changed")
    require(result[check["sample"]:] == data[offset:], "Original samples changed")
    return result


def plan(game, mod):
    source = game / REL
    target = mod / REL
    require(source.resolve() != target.resolve(), "Game and mod directories coincide")
    require(not target.resolve().is_relative_to(game.resolve()),
            "Refusing to write within the game directory")
    asset = verified(target / "male_body.asset", ASSET_HASH)
    verified(target / "male_body.mesh", MESH_HASH)
    donor = verified(target / "male_body_jockey_idle.anim", DONOR_HASH)
    ref, extra = reference_block(donor)
    section = asset.decode("utf-8-sig").split(MARKER, 1)[1].split("\n}", 1)[0]
    names = sorted(set(re.findall(r'type\s*=\s*"(male_body_[A-Za-z0-9_]+\.anim)"', section)))
    require(len(names) == 36 and DONKEY in names, "Expected exactly 36 mappings")
    require(sha(adapt((source / DONKEY).read_bytes(), ref, extra)) == DONKEY_HASH,
            "CK3 1.21 donkey regression self-test failed")

    pending = []
    for name in names:
        original = (source / name).read_bytes()
        patched = adapt(original, ref, extra)
        path = target / name
        if path.exists() or path.is_symlink():
            require(path.is_file() and not path.is_symlink()
                    and path.read_bytes() == patched,
                    f"Existing override differs; refusing to overwrite: {path}")
            print(f"ALREADY VERIFIED: {name}")
        else:
            pending.append((path, patched))
            print(f"VALIDATED: {name} (134 -> 169) SHA256={sha(patched)}")
    return pending


def apply(pending):
    created = []
    try:
        for path, data in pending:
            with path.open("xb") as stream:
                created.append(path)
                stream.write(data)
            require(path.read_bytes() == data, f"Write verification failed: {path}")
    except BaseException:
        for path in reversed(created):
            path.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-dir", required=True, type=Path,
                        help="CK3 game directory (contains gfx/)")
    parser.add_argument("--animation-dir", required=True, type=Path,
                        help="CBO Unofficial Animation directory (contains gfx/)")
    parser.add_argument("--apply", action="store_true", help="Write validated overrides")
    args = parser.parse_args()
    try:
        pending = plan(args.game_dir, args.animation_dir)
        if args.apply:
            apply(pending)
            print(f"Created {len(pending)} files. Existing overrides and game files preserved.")
        else:
            print(f"Dry run: {len(pending)} files would be created. No files changed.")
    except (OSError, ValueError, IndexError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

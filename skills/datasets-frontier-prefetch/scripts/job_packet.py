"""Make one complete numbered packet and an independent copy of each requested source file."""
import argparse
import hashlib
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import tempfile
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
import packet

EXCLUDED = packet.SECRET_FOLDERS | packet.SKIP_FOLDERS | {".cache"}
NAME_SURROGATE = 0x20000000     # bit set in the reparse tags that stand for another path: symlinks, junctions


def checked_path(path, base=None):
    """Check each component below base, a folder already checked, before resolving it. Without base only the last one is
    checked: where the user keeps the project or the job does not matter, unless it is in a folder for secrets.
    Windows junctions are reparse points."""
    if base is None:
        path = path.absolute()
        base = path.parent.resolve()
        if any(p.lower() in packet.SECRET_FOLDERS for p in base.parts):
            raise ValueError("excluded path: in a folder for secrets")
        path = base / path.name
    below = path.relative_to(base).parts
    for part in (*reversed(list(path.parents)[:len(below) - 1]), path):
        if part.name.lower() in EXCLUDED or packet.looks_secret(part.name):
            raise ValueError(f"excluded path: {part.name}")
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        # Cloud placeholders and deduplicated files are reparse points too, but not links. An unknown tag is refused.
        if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                                          and getattr(info, "st_reparse_tag", NAME_SURROGATE) & NAME_SURROGATE):
            raise ValueError(f"link or junction: {part.name}")
    resolved = path.resolve()
    if any(p.lower() in EXCLUDED or packet.looks_secret(p) for p in resolved.parts[-len(below):]):
        raise ValueError("excluded path after resolution")
    return resolved


def read_file(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError(f"expected a regular file with no links: {path.name}")
    if info.st_size > packet.MAX_FILE_BYTES:
        raise ValueError(f"file exceeds {packet.MAX_FILE_BYTES} bytes: {path.name}")
    with path.open("rb") as f:
        if path.resolve() != path or not os.path.samestat(os.fstat(f.fileno()), path.lstat()):
            raise ValueError(f"file changed while reading: {path.name}")    # a link put there after checked_path
        data = f.read(packet.MAX_FILE_BYTES + 1)
    if len(data) != info.st_size:
        raise ValueError(f"file changed while reading: {path.name}")
    return data


def reserved_part(part):
    # Reject Windows device names even if a packet is prepared on another OS.
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def file_list(path):
    names = json.loads(read_file(checked_path(path)).decode("utf-8-sig"))
    if not isinstance(names, list) or not names:
        raise ValueError("--files needs a non-empty JSON list of relative paths")
    seen = set()
    for i, name in enumerate(names, 1):
        if (not isinstance(name, str) or not name.isprintable() or re.search(r'[\\:<>?"*|]', name)
                or any(not p or p.endswith((".", " ")) for p in name.split("/"))):
            raise ValueError(f"invalid relative path at entry {i} in --files")
        if any(reserved_part(p) for p in name.split("/")):
            raise ValueError(f"invalid relative path at entry {i} in --files: Windows reserved device name (aux, con, nul, ...)")
        key = unicodedata.normalize("NFC", name).casefold()     # one file on macOS and Windows
        if key in seen:
            raise ValueError(f"duplicate path: {name}")
        seen.add(key)
    return names


def build(root, files, out, max_bytes):
    root, out = checked_path(root), checked_path(out)
    if not root.is_dir():
        raise ValueError("--root must be a directory")
    if out.exists() or out.is_relative_to(root) or any(p.exists() and p.samefile(root) for p in out.parents):
        raise ValueError("--out must be a new directory outside --root")
    if max_bytes < 1:
        raise ValueError("--max-bytes must be positive")
    names = file_list(files)
    made = [p for p in out.parents if not p.exists()]
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            return write_job(root, names, out, max_bytes)
        except FileNotFoundError:
            if out.parent.exists():
                raise
            # Another run failed and removed the parent both made. What this run makes again is its own to remove.
            made = [p for p in out.parents if p in made or not p.exists()]
            out.parent.mkdir(parents=True, exist_ok=True)
            return write_job(root, names, out, max_bytes)
    except BaseException:
        for folder in made:                                 # a failed run leaves nothing behind
            try:
                folder.rmdir()
            except OSError:                                 # never made, or another run uses it
                pass
        raise


def write_job(root, names, out, max_bytes):
    body, hashes = bytearray(), {}
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "job"
        stage.mkdir(mode=0o700)                             # the rename keeps this mode: sources may be private
        for name in names:
            path = checked_path(root / name, root)
            if not path.is_relative_to(root) or path.relative_to(root).as_posix() != name:      # text: Path ignores case on Windows
                raise ValueError(f"unexpected resolved path: {name} is {path.name if path.is_relative_to(root) else 'outside --root'}")
            for part in (*reversed(list(path.parents)[:len(name.split("/")) - 1]), path):
                # resolve() keeps the typed spelling off Windows; a missing file is left for read_file to report
                # macOS may list a composed name decomposed: one name, as in file_list. Case stays exact.
                if os.path.lexists(part) and unicodedata.normalize("NFC", part.name) not in (
                        unicodedata.normalize("NFC", n) for n in os.listdir(part.parent)):
                    raise ValueError(f"unexpected resolved path: {name} is not the name on disk")
            data = read_file(path)
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError(f"invalid utf-8 in {name}") from exc
            # A CR with no LF, a line separator or a bidi control can show a viewer a header or numbered lines
            # that no file holds: lines are split at LF only.
            odd = re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029\u202a-\u202e\u2066-\u2069]|\r(?!\n)", text)
            if odd:
                which = "a CR with no LF after it" if odd[0] == "\r" else f"U+{ord(odd[0]):04X}"
                raise ValueError(f"binary or control characters in {name}: {which}")
            body.extend(f"### {name}\n".encode())
            for i, line in enumerate(packet.text_lines(text), 1):
                body.extend(f"{i:5}  {line}\n".encode())
                if len(body) > max_bytes:
                    break
            if len(body) > max_bytes:
                raise ValueError(f"numbered packet exceeds --max-bytes {max_bytes} at {name}")
            copy = stage / "src" / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            with copy.open("xb") as f:
                f.write(data)
            hashes[name] = hashlib.sha256(data).hexdigest()
        manifest = dict(files=hashes, packet_sha256=hashlib.sha256(body).hexdigest(), bytes=len(body))
        (stage / "packet.md").write_bytes(body)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        claimed = os.name != "nt"                           # POSIX rename replaces an empty directory: claim the name first
        try:
            if claimed:
                try:
                    out.mkdir()                             # inside the try: Ctrl-C as it returns must not leave it
                except FileExistsError:
                    claimed = False                         # another run holds the name
                    raise
            stage.rename(out)
        except BaseException:
            if claimed:
                try:
                    out.rmdir()
                except OSError:                             # another run put something in it
                    pass
            raise
    return dict(files=len(hashes), bytes=len(body), out=str(out))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--files", type=Path, required=True, help="JSON array of relative paths with forward slashes")
    parser.add_argument("--out", type=Path, required=True, help="New directory outside the source tree")
    parser.add_argument("--max-bytes", type=int, default=300_000, help="Limit on packet.md including numbering (default 300000)")
    args = parser.parse_args()
    try:
        print(json.dumps(build(**vars(args))))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

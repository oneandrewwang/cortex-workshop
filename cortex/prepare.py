"""Prepare a private, editable set of visible turns from one ChatGPT download.

There is deliberately no database argument. Review what reached these files
before importing anything. Nothing here signs in, watches a folder or starts a client.
"""

import argparse
import io
import json
import os
import stat
import tempfile
import zipfile
import zlib
from pathlib import Path

from . import exports
from .capture import SENSITIVE, private_path
from .records import encode

# Separate limits for a large local download and each small reviewed import.
MAX_DOWNLOAD = 4 * 1024**3
MAX_JSON = 1024**3
MAX_OBJECT = 32 * 1024**2
CHUNK = 64 * 1024


def _conversations(stream):
    """Walk a top-level JSON array one object at a time, even on one long line."""
    decoder = json.JSONDecoder(object_pairs_hook=exports._unique)
    pending = ""
    pos = 0

    def peek():
        nonlocal pending, pos
        while True:
            while pos < len(pending) and pending[pos] in " \t\r\n":
                pos += 1
            if pos < len(pending):
                return pending[pos]
            pending = stream.read(CHUNK)
            pos = 0
            if not pending:
                return ""

    if peek() != "[":
        raise ValueError("expected a conversation array")
    pos += 1
    first = True
    while peek() != "]":
        if not first:
            if peek() != ",":
                raise ValueError("missing separator")
            pos += 1
        if peek() != "{":
            raise ValueError("expected a conversation object")
        # Grow geometrically so a large conversation is not repeatedly parsed
        # from the beginning for every small input chunk.
        while True:
            try:
                record, end = decoder.raw_decode(pending, pos)
                break
            except json.JSONDecodeError:
                pending = pending[pos:]
                pos = 0
                room = MAX_OBJECT - len(pending)
                if room <= 0:
                    raise ValueError("conversation too large or incomplete") from None
                chunk = stream.read(min(room, max(CHUNK, len(pending))))
                if not chunk:
                    raise ValueError("incomplete conversation") from None
                pending += chunk
        if len(pending[pos:end].encode("utf-8")) > MAX_OBJECT:
            raise ValueError("conversation too large")
        yield record
        first = False
        pos = end
    pos += 1
    if peek():
        raise ValueError("unexpected trailing data")


def _parts(file, warnings):
    """Read only selected conversation members. Never extract the ZIP."""
    with file.open("rb") as raw:
        if raw.read(2) != b"PK":
            raw.seek(0)
            if os.fstat(raw.fileno()).st_size > MAX_JSON:
                raise ValueError("conversation input too large")
            with io.TextIOWrapper(raw, encoding="utf-8-sig") as stream:
                yield stream
            return
        raw.seek(0)
        with zipfile.ZipFile(raw) as archive:
            parts, start = exports.chatgpt_parts(archive)
            if start == 1:
                warnings.append(
                    "Numbering starts at 1. Check whether part 0 is missing before import."
                )
            if sum(part.file_size for part in parts) > MAX_JSON:
                raise ValueError("conversation members too large")
            for part in parts:
                with (
                    archive.open(part) as source,
                    io.TextIOWrapper(source, encoding="utf-8-sig") as stream,
                ):
                    yield stream


def _review_lines(item, skip_undated):
    lines = []
    flagged = []
    rows, undated = exports.chatgpt_rows([item], skip_undated=skip_undated)
    for row in rows:
        if any("\x00" in value for value in row.values()):
            raise ValueError("invalid text")
        if any(SENSITIVE.search(row[name]) for name in ("thread", "key", "text")):
            flagged.append(len(lines) + 1)
        lines.append(encode({**row, "channels": ["main"]}) + b"\n")
    if sum(map(len, lines)) > exports.MAX_INPUT_BYTES:
        raise ValueError("one conversation exceeds the review limit")
    return lines, flagged, undated


def prepare(file, output, *, skip_invalid=False, skip_undated=False, only=None):
    file = Path(file).expanduser()
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DOWNLOAD:
        raise ValueError("expected a regular export file up to 4 GiB")
    output = Path(output).expanduser()
    if output.name in {"", ".."} or os.path.lexists(output):
        raise ValueError("use a new review directory")
    parent = private_path(output.parent, directory=True)
    output = parent / output.name
    counts = dict(parts=0, conversations=0, empty=0, skipped_invalid=0, messages=0, files=0)
    counts.update(flagged=0, excluded=0, skipped_undated=0, warnings=[])
    selected = set(only or [])
    if any(n < 1 for n in selected):
        raise ValueError("conversation numbers start at 1")
    size = rows = 0
    # Publish the review directory only after validating the last input byte.
    with tempfile.TemporaryDirectory(dir=parent) as staging:
        folder = Path(staging) / "review"
        folder.mkdir(mode=0o700)
        index = folder / "index.tsv"
        index.touch(mode=0o600)
        index.write_text(
            "conversation\tfile\tfirst_line\tlast_line\tflagged_lines\n", encoding="utf-8"
        )
        omissions = folder / "omissions.tsv"

        def note_omission(number, reason, count):
            if not omissions.exists():
                omissions.touch(mode=0o600)
                omissions.write_text("conversation\treason\tcount\n", encoding="utf-8")
            with omissions.open("a", encoding="utf-8") as report:
                report.write(f"{number}\t{reason}\t{count}\n")

        batch = None
        for part in _parts(file, counts["warnings"]):
            counts["parts"] += 1
            for item in _conversations(part):
                counts["conversations"] += 1
                position = counts["conversations"]
                if selected and position not in selected:
                    counts["excluded"] += 1
                    continue
                try:
                    lines, flagged, undated = _review_lines(item, skip_undated)
                except (ValueError, OverflowError) as error:
                    if not skip_invalid:
                        reason = (
                            "Check the export or use --skip-invalid to omit whole conversations."
                        )
                        if isinstance(error, exports.MissingTimestamp):
                            reason = "Missing timestamp. Use --skip-undated to omit only undated messages."
                        raise ValueError(f"invalid conversation {position}. {reason}") from None
                    counts["skipped_invalid"] += 1
                    note_omission(position, "invalid_conversation", 1)
                    continue
                if undated:
                    counts["skipped_undated"] += undated
                    note_omission(position, "undated_messages", undated)
                if not lines:
                    counts["empty"] += 1
                    continue
                weight = sum(map(len, lines))
                if (
                    batch is None
                    or rows + len(lines) > exports.MAX_ROWS
                    or size + weight > exports.MAX_INPUT_BYTES
                ):
                    counts["files"] += 1
                    batch = folder / f"review-{counts['files']:05d}.jsonl"
                    batch.touch(mode=0o600, exist_ok=False)
                    size = rows = 0
                with batch.open("ab") as sink:
                    sink.writelines(lines)
                counts["flagged"] += len(flagged)
                flags = ",".join(str(rows + line) for line in flagged)
                with index.open("a", encoding="utf-8") as listing:
                    listing.write(
                        f"{position}\t{batch.name}\t{rows + 1}\t{rows + len(lines)}\t{flags}\n"
                    )
                rows += len(lines)
                size += weight
                counts["messages"] += len(lines)
        if selected and max(selected) > counts["conversations"]:
            raise ValueError("selected conversation number out of range")
        if not counts["messages"]:
            raise ValueError("no visible turns for review")
        if os.path.lexists(output):
            raise ValueError("review directory already exists")
        folder.rename(output)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="one local ZIP or conversation array")
    parser.add_argument(
        "--out", type=Path, required=True, help="a new directory under an owner-only folder"
    )
    parser.add_argument(
        "--skip-undated",
        action="store_true",
        help="omit and count messages with missing timestamps",
    )
    parser.add_argument(
        "--skip-invalid", action="store_true", help="omit and count entire invalid conversations"
    )
    parser.add_argument(
        "--only",
        type=int,
        nargs="+",
        help="include only these conversation numbers from a previous review of this file",
    )
    args = parser.parse_args()
    try:
        result = prepare(
            args.file,
            args.out,
            skip_invalid=args.skip_invalid,
            skip_undated=args.skip_undated,
            only=args.only,
        )
    except (
        OSError,
        UnicodeError,
        RuntimeError,
        EOFError,
        OverflowError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        parser.exit(
            1,
            "Cannot read the download or write private review files. Check paths, permissions, space and format.\n",
        )
    except ValueError as error:
        parser.exit(1, f"Review stopped. {error}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()

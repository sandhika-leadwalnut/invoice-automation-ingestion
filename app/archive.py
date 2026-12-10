"""
Open zip attachments and hand back the invoice files inside them.

Vendors sometimes send a month's invoices as one zip rather than several
attachments. Before this, the whole email was labelled unreadable and every
invoice in it was invisible - not skipped loudly, just absent.

The rule is the same as for Word documents: unpack at the edge, so everything
downstream still deals in single files and knows nothing about archives. Each
member is then hashed and deduplicated on its own, which means the same PDF
sent loose in January and zipped in February is recognised as one invoice.

A zip is an untrusted file from outside, so the limits below are not
decoration:

  - an archive that expands to far more than it claims is refused outright,
    which is the only defence against a file that unpacks to fill the disk;
  - member names are reduced to a basename, because a name like
    "../../etc/passwd" is legal inside a zip and this one is used as a Drive
    filename;
  - nested archives are not opened. One level is what vendors actually send,
    and recursion is where the interesting attacks live.

Nothing here is silent: every member that is refused comes back in the
`skipped` list so the email is labelled rather than quietly half-processed.
"""
import logging
import os
import zipfile
from io import BytesIO
from typing import List, Tuple

logger = logging.getLogger(__name__)

ARCHIVE_EXTENSIONS = (".zip",)

# One email's worth of invoices, generously. Past this the zip is not an
# invoice bundle and should be looked at by a person.
MAX_MEMBERS = int(os.getenv("ARCHIVE_MAX_MEMBERS", "60"))
MAX_MEMBER_BYTES = int(os.getenv("ARCHIVE_MAX_MEMBER_MB", "25")) * 1024 * 1024
MAX_TOTAL_BYTES = int(os.getenv("ARCHIVE_MAX_TOTAL_MB", "150")) * 1024 * 1024

# A PDF of scanned invoices barely compresses; 100x means the content is
# almost all zeroes, which is what a decompression bomb looks like.
MAX_COMPRESSION_RATIO = int(os.getenv("ARCHIVE_MAX_RATIO", "100"))

# Metadata macOS adds when zipping from Finder. Present in a large share of
# real vendor zips and never an invoice.
_JUNK_PREFIXES = ("__MACOSX/", ".")
_JUNK_NAMES = (".DS_Store", "Thumbs.db")


class ArchiveError(Exception):
    """Raised when an archive cannot be opened at all."""


def is_archive(filename: str) -> bool:
    return bool(filename) and filename.lower().endswith(ARCHIVE_EXTENSIONS)


def _is_junk(name: str) -> bool:
    base = os.path.basename(name)
    if not base or name.endswith("/"):
        return True
    if base in _JUNK_NAMES:
        return True
    return name.startswith("__MACOSX/") or base.startswith("._")


def expand(filename: str, data: bytes) -> Tuple[List[Tuple[str, bytes]], List[str]]:
    """
    (members, skipped) - the files inside the zip, and the names left behind.

    `members` are (safe_filename, bytes) pairs in the order they appear. The
    caller still decides which of them it can read; this only guarantees they
    came out of the archive safely.

    Raises ArchiveError when the archive itself is unusable - corrupt, or
    password protected. That is a failure worth surfacing, not a skip: an
    encrypted zip almost certainly holds the invoice the vendor meant to send.
    """
    members: List[Tuple[str, bytes]] = []
    skipped: List[str] = []

    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ArchiveError(f"{filename!r} is not a readable zip file ({e})")

    with archive:
        entries = [info for info in archive.infolist() if not info.is_dir()]

        declared = sum(info.file_size for info in entries)
        if declared > MAX_TOTAL_BYTES:
            raise ArchiveError(
                f"{filename!r} expands to {declared // (1024 * 1024)} MB, over the "
                f"{MAX_TOTAL_BYTES // (1024 * 1024)} MB limit. Opened by hand."
            )
        if len(data) and declared / max(len(data), 1) > MAX_COMPRESSION_RATIO:
            raise ArchiveError(
                f"{filename!r} claims to expand {declared // max(len(data), 1)}x, "
                f"which no set of invoices does. Refusing to open it."
            )
        if len(entries) > MAX_MEMBERS:
            raise ArchiveError(
                f"{filename!r} holds {len(entries)} files, over the {MAX_MEMBERS} "
                f"limit. This is not an invoice bundle."
            )

        total = 0
        for info in entries:
            name = info.filename
            if _is_junk(name):
                continue

            # The archive is untrusted and this name becomes a Drive filename.
            # Only the basename survives, so no path in a zip can point
            # anywhere.
            safe = os.path.basename(name.replace("\\", "/"))
            if not safe:
                skipped.append(name)
                continue

            if is_archive(safe):
                logger.info("Not opening nested archive %s inside %s", safe, filename)
                skipped.append(safe)
                continue

            if info.file_size > MAX_MEMBER_BYTES:
                logger.warning("%s inside %s is %d MB, too large",
                               safe, filename, info.file_size // (1024 * 1024))
                skipped.append(safe)
                continue

            try:
                content = archive.read(info)
            except RuntimeError as e:
                # zipfile raises this for an encrypted member.
                raise ArchiveError(
                    f"{filename!r} is password protected, so its invoices cannot "
                    f"be read ({e}). Ask the vendor to send it unencrypted."
                )
            except Exception as e:
                logger.error("Could not read %s inside %s: %s", safe, filename, e)
                skipped.append(safe)
                continue

            # The declared sizes above are only a claim; this is what actually
            # came out.
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise ArchiveError(
                    f"{filename!r} unpacked past the "
                    f"{MAX_TOTAL_BYTES // (1024 * 1024)} MB limit."
                )

            members.append((safe, content))

    logger.info("Opened %s: %d file(s) inside, %d skipped",
                filename, len(members), len(skipped))
    return members, skipped

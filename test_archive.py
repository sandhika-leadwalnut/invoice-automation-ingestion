"""
Checks for zip attachment handling. No network, no Gmail, no Drive.

    python test_archive.py

A zip is a file from outside the company, so most of what is checked here is
what happens when one is not what it claims to be.
"""
import io
import zipfile

from app.archive import ArchiveError, MAX_MEMBERS, expand, is_archive
from app.convert import is_supported

PASS, FAIL = "  PASS  ", "  FAIL  "
failures = []


def check(name, condition):
    print(f"{PASS if condition else FAIL}{name}")
    if not condition:
        failures.append(name)


def zipped(entries, **kwargs):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for filename, content in entries:
            z.writestr(filename, content)
    return buf.getvalue()


PDF = b"%PDF-1.4\n" + b"invoice body " * 20


print("\nRecognising archives")
check("a .zip is an archive", is_archive("invoices.zip"))
check("case does not matter", is_archive("Invoices.ZIP"))
check("a .pdf is not", not is_archive("invoice.pdf"))
check("the Gmail poller now accepts .zip", is_supported("invoices.zip"))

print("\nOpening a normal vendor zip")
members, skipped = expand("inv.zip", zipped([
    ("october.pdf", PDF), ("november.pdf", PDF),
]))
check("both invoices come out", len(members) == 2)
check("names are kept", [m[0] for m in members] == ["october.pdf", "november.pdf"])
check("contents are intact", all(m[1] == PDF for m in members))
check("nothing is skipped", skipped == [])

print("\nFolders and macOS noise")
members, skipped = expand("inv.zip", zipped([
    ("invoices/october.pdf", PDF),
    ("__MACOSX/._october.pdf", b"junk"),
    (".DS_Store", b"junk"),
]))
check("the real invoice is found inside a folder", len(members) == 1)
check("the path is reduced to a basename", members[0][0] == "october.pdf")
check("macOS metadata is not reported as a skip", skipped == [])

print("\nHostile names")
members, _ = expand("inv.zip", zipped([("../../../etc/passwd", PDF)]))
check("a traversal path cannot escape", members[0][0] == "passwd")
members, _ = expand("inv.zip", zipped([("..\\..\\windows\\sys.pdf", PDF)]))
check("backslash paths are handled too", members[0][0] == "sys.pdf")

print("\nWhat it refuses")
try:
    expand("broken.zip", b"this is not a zip at all")
    check("a corrupt zip is refused", False)
except ArchiveError as e:
    check("a corrupt zip is refused", "not a readable zip" in str(e))

try:
    # 200 MB of zeroes compresses to almost nothing: a decompression bomb.
    expand("bomb.zip", zipped([("big.pdf", b"\0" * (200 * 1024 * 1024))]))
    check("a decompression bomb is refused", False)
except ArchiveError as e:
    check("a decompression bomb is refused",
          "over the" in str(e) or "expand" in str(e))

try:
    expand("many.zip", zipped([(f"{i}.pdf", PDF) for i in range(MAX_MEMBERS + 5)]))
    check("an absurd number of members is refused", False)
except ArchiveError:
    check("an absurd number of members is refused", True)

print("\nWhat it skips rather than refuses")
members, skipped = expand("inv.zip", zipped([
    ("october.pdf", PDF), ("nested.zip", zipped([("deep.pdf", PDF)])),
]))
check("a nested archive is not opened", len(members) == 1)
check("and is reported", "nested.zip" in skipped)

print("\nThe pipeline's view")
from app.pipeline import prepare_all

ready, skipped = prepare_all("inv.zip", zipped([
    ("october.pdf", PDF), ("summary.xlsx", b"not an invoice"),
]))
check("the PDF is prepared", len(ready) == 1 and ready[0][0] == "october.pdf")
check("a spreadsheet inside the zip is NOT sent on", len(ready) == 1)
check("and is named with its archive", any("summary.xlsx" in s for s in skipped))

ready, skipped = prepare_all("plain.pdf", PDF)
check("a loose PDF still works", len(ready) == 1 and skipped == [])

ready, skipped = prepare_all("broken.zip", b"not a zip")
check("an unopenable zip yields nothing", ready == [])
check("and names the zip so the email is labelled", skipped == ["broken.zip"])

print("\nHashing")
loose = prepare_all("october.pdf", PDF)[0][0]
inzip = prepare_all("inv.zip", zipped([("october.pdf", PDF)]))[0][0]
check("the same invoice hashes the same loose or zipped", loose[2] == inzip[2])

print("\n" + "=" * 58)
if failures:
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print(f"   - {f}")
    raise SystemExit(1)
print("All checks passed.")

#!/usr/bin/env bash
# Write every blob that HEAD can reach to stdout, each with a newline after it.
set -euo pipefail

if [ "$(git rev-parse --is-shallow-repository)" != "false" ]; then
  printf 'Public-content scanning requires a full Git clone.\n' >&2
  exit 2
fi

# A blob can hold NUL bytes, so Python reads the objects. One Git process reads
# all of them. It gets the object IDs from a file, so it ends after the last
# answer and a short one cannot block. It reports a missing object in its output
# and goes on: check every answer.
exec python3 -I - <<'PY'
import subprocess
import sys
import tempfile


def refuse():
    print("Unable to read a reachable Git object.", file=sys.stderr)
    raise SystemExit(2)


listing = subprocess.run(["git", "rev-list", "--objects", "--no-object-names", "HEAD"], stdout=subprocess.PIPE)
if listing.returncode:
    refuse()
ids = tempfile.TemporaryFile()
ids.write(listing.stdout)
ids.seek(0)
with subprocess.Popen(["git", "cat-file", "--batch"], stdin=ids, stdout=subprocess.PIPE) as reader:
    for oid in listing.stdout.split():
        header = reader.stdout.readline().split()
        if len(header) != 3 or header[0] != oid or header[1] not in (b"blob", b"commit", b"tree", b"tag"):
            refuse()
        size = int(header[2])
        # The object and the newline that Git writes after it.
        answer = reader.stdout.read(size + 1)
        if len(answer) != size + 1 or not answer.endswith(b"\n"):
            refuse()
        if header[1] == b"blob":
            sys.stdout.buffer.write(answer)
if reader.returncode:
    refuse()
PY

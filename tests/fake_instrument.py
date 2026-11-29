"""A STUB INSTRUMENT on the host (tests/rules' `probe`): the digest and size of the file it is handed, as its JSON, so its
store target (`store_probe`) records a CPU-only sample through the store step. `fake_instrument.py FILE --json OUT`"""
import hashlib
import json
import sys
from pathlib import Path

read = Path(sys.argv[1]).read_bytes()
out = Path(sys.argv[sys.argv.index("--json") + 1])
out.write_text(json.dumps({"file": sys.argv[1], "bytes": len(read), "sha256": hashlib.sha256(read).hexdigest()},
                          sort_keys=True) + "\n")

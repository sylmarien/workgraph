"""Record what a script node run received in script-run.json, then fail on the first run."""

import json
import os
import sys
from pathlib import Path

store_directory = os.environ.get("WORKGRAPH_STORE")
handoff_file = os.environ.get("WORKGRAPH_HANDOFF")
Path("script-run.json").write_text(
    json.dumps(
        {
            "argv": sys.argv,
            "executable": sys.executable,
            "store": None
            if store_directory is None
            else {path.name: path.read_text() for path in Path(store_directory).iterdir()},
            "handoff": None if handoff_file is None else Path(handoff_file).read_text(),
        }
    )
)
flag = Path("flag")
if not flag.exists():
    flag.touch()
    sys.exit(1)

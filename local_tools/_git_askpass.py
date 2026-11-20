#!/usr/local/bin/python -I
"""Image-owned credential reader; secret values exist only in worker tmpfs."""

import json
import os
from pathlib import Path
import sys

def main():
    prompt = sys.argv[1].lower() if len(sys.argv) == 2 else ""
    if prompt.startswith("username"):
        key = "username"
    elif prompt.startswith("password"):
        key = "password"
    else:
        sys.exit(1)
    credentials = json.loads(Path(os.environ["C_GIT_CREDENTIAL_PATH"]).read_text(encoding="utf-8"))
    print(credentials[key])


if __name__ == "__main__":
    main()

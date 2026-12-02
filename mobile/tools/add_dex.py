"""Injects classes.dex into the linked APK (aapt2 link does not add one)."""

import sys
import zipfile
from pathlib import Path


def main() -> None:
    apk = Path(sys.argv[1])
    dex = Path(sys.argv[2])
    if not dex.exists():
        raise SystemExit(f"missing {dex}")
    with zipfile.ZipFile(apk, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        if "classes.dex" in zf.namelist():
            raise SystemExit("apk already has classes.dex")
        zf.write(dex, "classes.dex")
    print(f"added classes.dex ({dex.stat().st_size} bytes) to {apk.name}")


if __name__ == "__main__":
    main()

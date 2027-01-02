"""Run daily via cron with PostgreSQL client tools and standard PG* variables."""
import os
from pathlib import Path
import subprocess
from datetime import datetime, timezone
import tempfile

def snapshot(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / datetime.now(timezone.utc).strftime("slots-%Y%m%dT%H%M%S%fZ.dump")
    with tempfile.NamedTemporaryFile(dir=directory) as temp:
        subprocess.run(["pg_dump", "-Fc", "--no-owner", "-t", "public.slots"],
                       stdout=temp, check=True)
        subprocess.run(["pg_restore", "--list", temp.name], stdout=subprocess.DEVNULL, check=True)
        os.link(temp.name, target)
    return target

if __name__ == "__main__":
    print(snapshot(Path(os.environ["BACKUP_DIR"])))

"""The job role's credentials, kept in a private file for the save a worker makes once it is stopped.

On AWS Batch a job's role credentials come from the ECS agent (the container-role provider, at
AWS_CONTAINER_CREDENTIALS_RELATIVE_URI or _FULL_URI). Once ECS starts stopping a task (a Spot instance's
two-minute notice, Batch's timeout), its agent stops serving them: a process started after the SIGTERM, such as
the town data push a worker's trap runs, can't get credentials and fails. So a worker resolves them while the
endpoint answers, at its start (save), keeps the copy current while it runs (keep), and only its trap, after a
SIGTERM, points AWS_SHARED_CREDENTIALS_FILE at the copy, while it is good for a while yet (fresh). Every other step
keeps the default chain, which refreshes from the role.

The file is written 0600, under a private directory the worker makes (mktemp -d), and replaced whole, so a reader
never sees half of it. Nothing here prints a key. Credentials from anything but the container role (a person's
own, the environment's keys) aren't copied: the default chain still finds them after a SIGTERM.

  python3 workers/role_credentials.py save FILE    # resolve now; no file unless they're the container role's
  python3 workers/role_credentials.py keep FILE    # save again every KEEP_EVERY seconds, until killed
  python3 workers/role_credentials.py fresh FILE   # exit 0 if FILE's credentials last MARGIN seconds yet
"""

import argparse
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

# The ECS agent's provider, by botocore's name for it: the one that answers no more once the task is stopping.
CONTAINER = "container-role"
# Often enough that the copy is far from its expiry when it's needed, whenever the agent rotated the role's keys.
KEEP_EVERY = 10 * 60
# A push after a SIGTERM may take this long: credentials that run out sooner are left for the default chain.
MARGIN = 15 * 60
EXPIRES = "# expires "


def resolve(session=None):
    """The role's credentials and when they run out (epoch seconds), or None when they aren't the container
    role's (another provider needs no copy) or carry no expiry."""
    if session is None:
        import botocore.session
        session = botocore.session.get_session()
    credentials = session.get_credentials()
    if credentials is None or getattr(credentials, "method", "") != CONTAINER:
        return None
    frozen = credentials.get_frozen_credentials()  # refreshes first if they're about to run out
    expiry = getattr(credentials, "_expiry_time", None)
    if not isinstance(expiry, datetime) or not (frozen.access_key and frozen.secret_key):
        return None
    return frozen, expiry.timestamp()


def write(path: Path, frozen, expires: float, profile: str) -> None:
    """The credentials as a shared credentials file's profile, replacing the file whole, readable by its owner alone."""
    lines = [f"{EXPIRES}{int(expires)}", f"[{profile}]", f"aws_access_key_id = {frozen.access_key}",
             f"aws_secret_access_key = {frozen.secret_key}"]
    if frozen.token:
        lines.append(f"aws_session_token = {frozen.token}")
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".credentials-")  # mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def save(path: Path, session=None, env=os.environ) -> bool:
    """Whether the role's credentials were copied to the file (False: not the container role's, so none needed)."""
    found = resolve(session)
    if found is None:
        return False
    frozen, expires = found
    # The profile the trap's processes read: AWS_PROFILE's if the job names one, else the default.
    write(path, frozen, expires, env.get("AWS_PROFILE") or "default")
    return True


def expires_at(path: Path) -> float | None:
    try:
        with open(path, encoding="utf-8") as f:
            first = f.readline()
    except OSError:
        return None
    if not first.startswith(EXPIRES):
        return None
    try:
        return float(first[len(EXPIRES):].strip())
    except ValueError:
        return None


def fresh(path: Path, now: float | None = None, margin: float = MARGIN) -> bool:
    expires = expires_at(path)
    return expires is not None and expires - (time.time() if now is None else now) > margin


def keep(path: Path, session=None, sleep=time.sleep, rounds: int | None = None, every: float = KEEP_EVERY) -> None:
    n = 0
    while rounds is None or n < rounds:
        sleep(every)
        try:
            save(path, session)
        except Exception as e:  # the endpoint not answering (the task stopping): the copy already saved stays
            print(f"::warning::the job role's credentials couldn't be saved again ({type(e).__name__})", file=sys.stderr)
        n += 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("save", "keep", "fresh"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    if args.command == "fresh":
        return 0 if fresh(args.file) else 1
    if args.command == "keep":
        keep(args.file)
        return 0
    try:
        save(args.file)
    except Exception as e:  # botocore's errors: never their text, which could hold a URI's token
        print(f"::warning::the job role's credentials couldn't be saved for a stop's push ({type(e).__name__})",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

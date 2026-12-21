"""Keep host output neutral, even if the capture database is busy.

A missed callback might have been a privacy command. Pause the entire source
until the operator checks it. Never spool unreviewed callback bodies to disk.
"""

import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

from . import collector
from .adapters import ADAPTERS
from .capture import digest, feed, private_path
from .records import slug
from .store import Store


def marker(path, project, source):
    scope_id = digest([Path(path).name, slug(project), slug(source)])
    return Path(path).with_name("hook-" + scope_id + ".state")


def paused(path, project, source):
    try:
        info = marker(path, project, source).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not stat.S_ISREG(info.st_mode):
        return True
    if info.st_size == 0:
        return False
    # Do not report a failure halfway through a healthy callback.
    import fcntl

    try:
        with marker(path, project, source).open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return os.fstat(stream.fileno()).st_size != 0
    except BlockingIOError:
        return False
    except OSError:
        return True


@contextmanager
def gate(path, project, source):
    import fcntl

    flag = marker(path, project, source)
    fd = os.open(flag, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        private_path(flag)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def run(path, project, source, adapter, stream, *, rearm=False, scope=None):
    path = private_path(path)
    # A programmatic writer uses the generic adapter without a host recipe.
    # Accept exactly the formats the collector can parse.
    if adapter not in ADAPTERS:
        raise ValueError("expected a host adapter")
    with gate(path, project, source) as fd:
        if rearm:
            dropping = adapter == "antigravity" and os.fstat(fd).st_size
            with Store(path, readonly=not dropping) as store:
                feed(store.db, project, source, adapter)
                if dropping:
                    from .antigravity import abandon

                    abandon(store.db, project, source)
        else:
            if os.fstat(fd).st_size:
                return False
            # A crash or DB lock before SQLite records the failure leaves one
            # byte. Only a completed capture or explicit rearm clears it.
            os.write(fd, b"1")
            os.fsync(fd)
            try:
                with Store(path) as store:
                    store.db.execute("PRAGMA busy_timeout=750")
                    collector.hook(store, project, source, adapter, stream, scope=scope)
            except Exception:
                return False
        os.ftruncate(fd, 0)
        os.fsync(fd)
        return True


def main(args):
    rearm = args[:1] == ["--rearm"]
    if rearm:
        args = args[1:]
    try:
        path, project, source, adapter, *scope = args
        if scope and (adapter != "antigravity" or rearm or len(scope) != 2):
            return 1
        completed = run(
            Path(path), project, source, adapter, sys.stdin.buffer, rearm=rearm, scope=scope
        )
        # Custom integrations must know if their host transaction failed.
        # Interactive hooks must still let the user's session continue.
        if adapter == "generic" and not completed:
            return 1
    except Exception:
        # No safe private state file. Signal an installation failure without
        # disclosing a path or the host's input.
        return 1
    if not rearm:
        if adapter == "cursor":
            print('{"continue":true}')
        elif adapter in ("gemini", "antigravity"):
            print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

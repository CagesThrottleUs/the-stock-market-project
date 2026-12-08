#!/usr/bin/env python3
"""Download the Nasdaq TotalView-ITCH 5.0 captures used by this project.

    S112825-v50.txt.gz -> data/functional/functional.txt.gz
    S061226-v50.txt.gz -> data/stress/stress.txt.gz

Nasdaq's server throttles each connection (about 0.3-1 MB/s), so a capture is split
into byte ranges fetched over several connections at once (HTTP Range). Downloads go
to a ``.part`` file; each finished range is recorded in a ``.part.done`` file, so an
interrupted run resumes without fetching those ranges again. The finished file is
checked against its known size before it replaces the target, then decompressed to the
sibling ``.bin`` file (``data/functional/functional.bin``) with ``scripts/decompress.py``
unless ``--no-decompress`` is given. An existing ``.bin`` is kept unless ``--force``.
"""

from __future__ import annotations

import argparse
import http.client
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, Final, final

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import BinaryIO

EMI_HOST: Final = "emi.nasdaq.com"
EMI_PATH: Final = "/ITCH/Nasdaq%20ITCH"
REPO_ROOT: Final = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR: Final = REPO_ROOT / "data"
DECOMPRESS_SCRIPT: Final = Path(__file__).resolve().with_name("decompress.py")
# readinto() blocks until the buffer is full, so this bounds how often a connection
# reports progress and how long a stop request waits.
CHUNK_SIZE: Final = 256 * 1024
# A range unfinished when the run stops is fetched again from its start next time.
SEGMENT_SIZE: Final = 8 * 1024 * 1024
DEFAULT_CONNECTIONS: Final = 6
MAX_ATTEMPTS: Final = 5
RETRY_DELAY_SECONDS: Final = 5.0
# After Ctrl-C, how long the workers get to finish the read they are in.
STOP_GRACE_SECONDS: Final = 3.0
KIB: Final = 1024
TIMEOUT_SECONDS: Final = 60
REPORT_INTERVAL_SECONDS: Final = 0.2
PLAIN_REPORT_INTERVAL_SECONDS: Final = 30.0  # when stderr isn't a terminal
RATE_WINDOW_SECONDS: Final = 10.0
BAR_EIGHTHS: Final = " ▏▎▍▌▋▊▉"
MIN_BAR_WIDTH: Final = 10
SECONDS_PER_MINUTE: Final = 60
SECONDS_PER_HOUR: Final = 3600
USER_AGENT: Final = "the-stock-market-project/get_itch_data"


@dataclass(frozen=True, slots=True)
class Capture:
    """One ITCH capture published on the Nasdaq EMI server."""

    role: str
    remote_name: str
    size: int

    @property
    def path(self) -> str:
        """Request path on the EMI server."""
        return f"{EMI_PATH}/{self.remote_name}"

    @property
    def url(self) -> str:
        """Absolute download URL, for display."""
        return f"https://{EMI_HOST}{self.path}"

    @property
    def segment_count(self) -> int:
        """Number of byte ranges the capture is fetched in."""
        return -(-self.size // SEGMENT_SIZE)

    def segment(self, index: int) -> tuple[int, int]:
        """Return the ``[start, end)`` byte range of segment ``index``."""
        start = index * SEGMENT_SIZE
        return start, min(start + SEGMENT_SIZE, self.size)

    def local_path(self, data_dir: Path) -> Path:
        """Return where this capture lives under ``data_dir``."""
        return data_dir / self.role / f"{self.role}.txt.gz"


CAPTURES: Final = (
    Capture("functional", "S112825-v50.txt.gz", 4_735_308_661),
    Capture("stress", "S061226-v50.txt.gz", 17_894_268_560),
)
ROLES: Final = tuple(capture.role for capture in CAPTURES)


class DownloadError(Exception):
    """Raised when a capture cannot be downloaded or verified."""


class StopRequestedError(Exception):
    """Raised inside a worker when the download is being stopped."""


@final
class Args(argparse.Namespace):
    """Typed view of the parsed command line."""

    # argparse keeps pre-set attributes, so these are the effective defaults.
    roles: Sequence[str] = ()
    data_dir: Path = DEFAULT_DATA_DIR
    force: bool = False
    no_decompress: bool = False
    connections: int = DEFAULT_CONNECTIONS


def log(message: str, end: str = "\n") -> None:
    """Write a status line to stderr."""
    _ = sys.stderr.write(message + end)
    _ = sys.stderr.flush()


def human(size: float) -> str:
    """Format a byte count with binary units."""
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < KIB:
            return f"{size:.1f} {unit}"
        size /= KIB
    return f"{size:.1f} TiB"


def check_disk_space(target_dir: Path, needed: int) -> None:
    """Fail early if ``target_dir`` cannot hold ``needed`` more bytes."""
    free = shutil.disk_usage(target_dir).free
    if free < needed:
        msg = f"need {human(needed)} in {target_dir}, only {human(free)} free"
        raise DownloadError(msg)


def clock(seconds: float) -> str:
    """Format a duration as ``mm:ss`` or ``h:mm:ss``."""
    whole = int(seconds)
    hours, rest = divmod(whole, SECONDS_PER_HOUR)
    minutes, secs = divmod(rest, SECONDS_PER_MINUTE)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def bar(fraction: float, width: int) -> str:
    """Draw a bar ``width`` cells wide, filled to ``fraction`` in eighths of a cell."""
    eighths = int(fraction * width * 8)
    full, part = divmod(eighths, 8)
    if full >= width:
        return "█" * width
    return ("█" * full + BAR_EIGHTHS[part]).ljust(width)


@final
class Progress:
    """Byte counter shared by the workers; the main thread draws it as a bar."""

    def __init__(self, label: str, total: int, received: int) -> None:
        self.label = label
        self.total = total
        self.received = received
        self.first = received
        self.start = time.monotonic()
        self.samples: deque[tuple[float, int]] = deque([(self.start, received)])
        self.tty = sys.stderr.isatty()
        self.last_plain = self.start
        self.lock = threading.Lock()

    def add(self, n: int) -> None:
        """Count ``n`` more bytes written."""
        with self.lock:
            self.received += n

    def rate(self, now: float, received: int) -> float:
        """Bytes per second over the last ``RATE_WINDOW_SECONDS``."""
        self.samples.append((now, received))
        while len(self.samples) > 2 and now - self.samples[1][0] >= RATE_WINDOW_SECONDS:
            _ = self.samples.popleft()
        then, before = self.samples[0]
        return (received - before) / (now - then) if now > then else 0.0

    def due(self, now: float, *, last: bool) -> bool:
        """A terminal is redrawn every time; a log file only every so often."""
        if self.tty or last:
            return True
        return now - self.last_plain >= PLAIN_REPORT_INTERVAL_SECONDS

    def report(self, *, last: bool = False) -> None:
        """Redraw the bar, tqdm style. Off a terminal, print a line now and then."""
        now = time.monotonic()
        with self.lock:
            received = self.received
        rate = self.rate(now, received)
        if not self.due(now, last=last):
            return
        self.last_plain = now
        eta = clock((self.total - received) / rate) if rate else "?"
        fraction = received / self.total
        left = f"{self.label} {100 * fraction:5.1f}%|"
        right = (
            f"| {human(received)}/{human(self.total)} "
            f"[{clock(now - self.start)}<{eta}, {human(rate)}/s]"
        )
        if not self.tty:
            log(f"{left.rstrip('|')} {right.lstrip('| ')}")
            return
        width = max(
            shutil.get_terminal_size().columns - len(left) - len(right) - 1,
            MIN_BAR_WIDTH,
        )
        log(f"\r{left}{bar(fraction, width)}{right}", end="\n" if last else "")


@final
class DoneLog:
    """The ``.part.done`` file: one finished segment index per line."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def load(self) -> set[int]:
        """Return the segment indexes recorded as finished."""
        if not self.path.exists():
            return set()
        # A line without its newline was cut short when the process died; skip it.
        lines = self.path.read_text().split("\n")[:-1]
        return {int(line) for line in lines if line}

    def record(self, indexes: set[int] | list[int]) -> None:
        """Append ``indexes`` as finished. Call only after their bytes are flushed."""
        data = "".join(f"{i}\n" for i in sorted(indexes)).encode()
        with self.lock:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                _ = os.write(
                    fd, data
                )  # one write, so a killed thread can't split a line
            finally:
                os.close(fd)


@dataclass(frozen=True, slots=True)
class Transfer:
    """One capture's download: where it comes from and where it goes."""

    capture: Capture
    part_path: Path
    done: DoneLog


def http_error(capture: Capture, response: http.client.HTTPResponse) -> DownloadError:
    """Build the error for a response that carries no usable body."""
    if response.status == HTTPStatus.OK:
        reason = "the server ignored the Range request"
    else:
        reason = f"HTTP {response.status} {response.reason}"
    return DownloadError(f"{capture.remote_name}: {reason}")


@final
class Worker:
    """One connection that fetches segments from a shared queue."""

    def __init__(
        self, transfer: Transfer, progress: Progress, stop: threading.Event
    ) -> None:
        self.capture = transfer.capture
        self.part_path = transfer.part_path
        self.done = transfer.done
        self.progress = progress
        self.stop = stop
        self.conn: http.client.HTTPSConnection | None = None
        self.buf = bytearray(CHUNK_SIZE)
        self.pos = 0
        self.error: Exception | None = None

    def run(self, queue: SimpleQueue[int]) -> None:
        """Fetch segments until the queue is empty or a stop is requested."""
        try:
            with self.part_path.open("r+b") as out:
                while not self.stop.is_set():
                    try:
                        index = queue.get_nowait()
                    except Empty:
                        return
                    self.fetch_segment(index, out)
                    out.flush()
                    self.done.record([index])
        except StopRequestedError:
            return
        except Exception as exc:  # noqa: BLE001 - handed to the main thread to raise
            self.error = exc
            self.stop.set()
        finally:
            self.disconnect()

    def disconnect(self) -> None:
        """Close the connection; the next request opens a new one."""
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def fetch_segment(self, index: int, out: BinaryIO) -> None:
        """Write segment ``index`` into ``out``, retrying transient failures."""
        self.pos, end = self.capture.segment(index)
        failures = 0
        while self.pos < end:
            before = self.pos
            try:
                self.stream_range(end, out)
            except (OSError, http.client.HTTPException) as exc:
                self.disconnect()
                failures = 0 if self.pos > before else failures + 1
                if failures >= MAX_ATTEMPTS:
                    msg = (
                        f"{self.capture.remote_name} bytes {self.pos}-{end - 1}: {exc}"
                    )
                    raise DownloadError(msg) from exc
                if self.stop.wait(RETRY_DELAY_SECONDS):
                    raise StopRequestedError from exc

    def stream_range(self, end: int, out: BinaryIO) -> None:
        """Request ``[self.pos, end)`` and write what arrives, advancing ``self.pos``."""
        response = self.open_range(end)
        view = memoryview(self.buf)
        while self.pos < end:
            if self.stop.is_set():
                raise StopRequestedError
            n = response.readinto(view[: min(CHUNK_SIZE, end - self.pos)])
            if not n:
                raise http.client.IncompleteRead(b"", end - self.pos)
            _ = out.seek(self.pos)
            _ = out.write(view[:n])
            self.pos += n
            self.progress.add(n)

    def open_range(self, end: int) -> http.client.HTTPResponse:
        """Request ``[self.pos, end)`` and check the response is that range of this file."""
        if self.conn is None:
            self.conn = http.client.HTTPSConnection(EMI_HOST, timeout=TIMEOUT_SECONDS)
        headers = {"User-Agent": USER_AGENT, "Range": f"bytes={self.pos}-{end - 1}"}
        self.conn.request("GET", self.capture.path, headers=headers)
        response = self.conn.getresponse()
        if response.status != HTTPStatus.PARTIAL_CONTENT:
            response.close()
            raise http_error(self.capture, response)
        content_range = response.getheader("Content-Range", "")
        if not content_range.endswith(f"/{self.capture.size}"):
            response.close()
            msg = (
                f"{self.capture.remote_name}: server reports {content_range!r}, "
                f"expected size {self.capture.size}"
            )
            raise DownloadError(msg)
        return response


def prepare_part(transfer: Transfer, *, force: bool) -> set[int]:
    """Make the ``.part`` file full size and return the segments already finished."""
    capture, part_path, done = transfer.capture, transfer.part_path, transfer.done
    if force:
        part_path.unlink(missing_ok=True)
        done.path.unlink(missing_ok=True)
    if not part_path.exists():
        done.path.unlink(missing_ok=True)
        finished: set[int] = set()
    elif done.path.exists():
        finished = done.load()
    else:
        # A .part from a single-connection run: everything before its end is valid.
        written = part_path.stat().st_size
        finished = {
            i for i in range(capture.segment_count) if capture.segment(i)[1] <= written
        }
        done.record(finished)
    with part_path.open("r+b" if part_path.exists() else "wb") as out:
        _ = out.truncate(capture.size)
    return finished


def fetch(transfer: Transfer, finished: set[int], connections: int) -> None:
    """Fetch every segment not in ``finished`` into the ``.part`` file."""
    capture = transfer.capture
    todo = [i for i in range(capture.segment_count) if i not in finished]
    if not todo:
        return
    remaining = sum(end - start for start, end in map(capture.segment, todo))
    check_disk_space(transfer.part_path.parent, remaining)
    if finished:
        log(f"  resuming: {human(capture.size - remaining)} already downloaded")
    progress = Progress(capture.role, capture.size, capture.size - remaining)
    stop = threading.Event()
    workers = [
        Worker(transfer, progress, stop) for _ in range(min(connections, len(todo)))
    ]
    run_workers(workers, todo, progress, stop)
    raise_first_error(workers)
    progress.report(last=True)


def run_workers(
    workers: list[Worker],
    todo: list[int],
    progress: Progress,
    stop: threading.Event,
) -> None:
    """Run ``workers`` over the ``todo`` segments, drawing ``progress`` until they finish."""
    queue: SimpleQueue[int] = SimpleQueue()
    for index in todo:
        queue.put(index)
    # Daemon threads, so a second Ctrl-C or a stuck socket can't hold up the exit.
    threads = [
        threading.Thread(target=w.run, args=(queue,), daemon=True) for w in workers
    ]
    for thread in threads:
        thread.start()
    try:
        while any(thread.is_alive() for thread in threads):
            time.sleep(REPORT_INTERVAL_SECONDS)
            progress.report()
    except KeyboardInterrupt:
        stop.set()
        log("")
        join_briefly(threads)
        raise


def raise_first_error(workers: list[Worker]) -> None:
    """Re-raise, in the main thread, the first error a worker stopped on."""
    errors = [w.error for w in workers if w.error is not None]
    if errors:
        log("")
        raise errors[0]


def join_briefly(threads: list[threading.Thread]) -> None:
    """Give ``threads`` ``STOP_GRACE_SECONDS`` in total to finish their current read."""
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    try:
        for thread in threads:
            thread.join(max(deadline - time.monotonic(), 0))
    except KeyboardInterrupt:
        pass


def download(
    capture: Capture, data_dir: Path, *, force: bool, connections: int
) -> None:
    """Download ``capture`` into ``data_dir``, resuming any partial download."""
    target = capture.local_path(data_dir)
    part_path = target.with_name(target.name + ".part")
    done = DoneLog(part_path.with_name(part_path.name + ".done"))
    transfer = Transfer(capture, part_path, done)
    target.parent.mkdir(parents=True, exist_ok=True)

    if is_complete(target, capture, force=force):
        log(f"skip {capture.role}: {target} already complete")
        return

    log(
        f"{capture.role}: {capture.url} -> {target} ({human(capture.size)}, {connections} connections)"
    )
    finished = prepare_part(transfer, force=force)
    fetch(transfer, finished, connections)

    missing = capture.segment_count - len(done.load())
    actual = part_path.stat().st_size
    if missing or actual != capture.size:
        msg = f"{part_path}: {missing} ranges missing, {actual:,} bytes (expected {capture.size:,}); rerun"
        raise DownloadError(msg)
    _ = part_path.replace(target)
    done.path.unlink()
    log(f"  done: {target}")


def extract(capture: Capture, data_dir: Path, *, force: bool) -> None:
    """Decompress the downloaded ``capture`` into its sibling ``.bin`` file.

    ``decompress.py`` skips an existing ``.bin`` unless ``--force`` and deletes its
    partial output if it is interrupted.
    """
    command = [
        sys.executable,
        str(DECOMPRESS_SCRIPT),
        str(capture.local_path(data_dir)),
    ]
    if force:
        command.append("--force")
    result = subprocess.run(command, check=False)
    if result.returncode:
        msg = f"{DECOMPRESS_SCRIPT.name} failed for {capture.role} (exit {result.returncode})"
        raise DownloadError(msg)


def is_complete(target: Path, capture: Capture, *, force: bool) -> bool:
    """Return True if ``target`` is already a complete download to keep."""
    if force or not target.exists():
        return False
    if target.stat().st_size == capture.size:
        return True
    msg = f"{target} has an unexpected size; use --force to replace it"
    raise DownloadError(msg)


def connection_count(text: str) -> int:
    """Parse ``--connections``: a positive integer."""
    value = int(text)
    if value < 1:
        msg = "must be at least 1"
        raise argparse.ArgumentTypeError(msg)
    return value


def parse_args(argv: Sequence[str] | None = None) -> Args:
    """Parse the command line into :class:`Args`."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _ = parser.add_argument(
        "roles",
        nargs="*",
        choices=ROLES,
        metavar="ROLE",
        help=f"captures to download: {', '.join(ROLES)} (default: all)",
    )
    _ = parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="destination root (default: %(default)s)",
    )
    _ = parser.add_argument(
        "-j",
        "--connections",
        type=connection_count,
        default=DEFAULT_CONNECTIONS,
        help="parallel connections per capture (default: %(default)s)",
    )
    _ = parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="discard existing and partial files and download again",
    )
    _ = parser.add_argument(
        "--no-decompress",
        action="store_true",
        help="keep only the .txt.gz; don't produce the .bin",
    )
    return parser.parse_args(argv, namespace=Args())


def main(argv: Sequence[str] | None = None) -> int:
    """Download the requested captures; return a process exit code."""
    args = parse_args(argv)
    selected = [c for c in CAPTURES if not args.roles or c.role in args.roles]
    try:
        for capture in selected:
            download(
                capture, args.data_dir, force=args.force, connections=args.connections
            )
            if not args.no_decompress:
                extract(capture, args.data_dir, force=args.force)
    except DownloadError as exc:
        log(f"error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("\ninterrupted; rerun to resume")
        sys.exit(130)

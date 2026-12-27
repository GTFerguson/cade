"""PTY lifecycle management with cross-platform support."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, AsyncIterator, Mapping

from backend.errors import PTYError
from backend.models import TerminalSize
from backend.wsl.commands import resolve_command, windows_to_wsl_path
from backend.wsl.health import is_wsl_error, restart_wsl

logger = logging.getLogger(__name__)

# Ensure winpty native binaries (winpty.dll, winpty-agent.exe) can be found
# when running as a frozen PyInstaller bundle
if sys.platform == "win32" and getattr(sys, "frozen", False):
    _meipass = getattr(sys, "_MEIPASS", "")
    _winpty_dir = os.path.join(_meipass, "winpty")
    if os.path.isdir(_winpty_dir):
        os.add_dll_directory(_winpty_dir)
        os.environ["PATH"] = _winpty_dir + os.pathsep + os.environ.get("PATH", "")
        logger.info("Added winpty binary path: %s", _winpty_dir)

if TYPE_CHECKING:
    from collections.abc import Callable


# Variables the packaged backend's own bootloader sets for itself. They name
# the folder this build was unpacked into, which is gone after an upgrade.
_BOOTLOADER_PREFIXES = ("_PYI_", "_MEIPASS")
_LIBRARY_PATH_VARS = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "LIBPATH")


def _without_unpack_dirs(path_list: str) -> str:
    """A search path with every bootloader unpack folder taken out.

    Each in-place upgrade starts the next build with the previous one's
    library path, so folders of builds long gone pile up in it.
    """
    return os.pathsep.join(
        entry
        for entry in path_list.split(os.pathsep)
        if entry and not Path(entry).name.startswith("_MEI")
    )


def shell_environment(base: Mapping[str, str]) -> dict[str, str]:
    """The environment a user's shell should start with.

    The packaged backend runs with its bootloader's variables set and its
    unpack folder at the front of the library path. A shell that inherits
    them hands them to everything run in it: programs load the backend's
    bundled libraries in place of the system's, and `cade-backend` itself
    fails to start once an upgrade has removed the folder they point to.
    The bootloader keeps the library path it found in ``<NAME>_ORIG``, so
    the original is put back.
    """
    env = {
        key: value
        for key, value in base.items()
        if not key.startswith(_BOOTLOADER_PREFIXES)
    }
    unpack_dir = base.get("_PYI_APPLICATION_HOME_DIR") or base.get("_MEIPASS2")
    for name in _LIBRARY_PATH_VARS:
        original = env.pop(f"{name}_ORIG", None)
        if original is not None:
            env[name] = original
        if name in env:
            cleaned = _without_unpack_dirs(env[name])
            if cleaned:
                env[name] = cleaned
            else:
                del env[name]
    if unpack_dir:
        # Anything else pointing into the unpack folder dies with it.
        for key in [k for k, v in env.items() if v.startswith(unpack_dir)]:
            del env[key]
    return env


class BasePTY(ABC):
    """Abstract base class for PTY implementations."""

    scope: str | None = None

    async def _release_scope(self) -> None:
        await _stop_scope(self.scope)
        self.scope = None

    @abstractmethod
    async def spawn(
        self,
        command: str,
        cwd: Path,
        size: TerminalSize,
        env: dict[str, str] | None = None,
    ) -> None:
        """Spawn a new PTY process."""
        ...

    @abstractmethod
    async def read(self) -> AsyncIterator[str]:
        """Read output from the PTY."""
        ...

    @abstractmethod
    async def write(self, data: str) -> None:
        """Write input to the PTY."""
        ...

    @abstractmethod
    async def resize(self, size: TerminalSize) -> None:
        """Resize the PTY."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close the PTY and clean up resources."""
        ...

    @abstractmethod
    def is_alive(self) -> bool:
        """Check if the PTY process is still running."""
        ...

    @property
    def pid(self) -> int:
        """Return the PID of the underlying process, or 0 if unavailable."""
        return 0

    def stop_reading(self) -> None:
        """Ask ``read()`` to end after the chunk in flight, without closing.

        Cancelling the reader task would drop whatever the worker thread
        was in the middle of reading. Before a handoff the reader is stopped
        this way so every chunk already read is published, and whatever is
        still in the kernel's buffer waits for the next program image.
        """

    def handoff_descriptor(self) -> tuple[int, int] | None:
        """``(master_fd, pid)`` for carrying this terminal across an exec, or
        None where descriptors cannot travel (Windows ConPTY)."""
        return None


_SCOPE_PROBE_TIMEOUT_SECONDS = 5
_session_scope_prefix_cache: list[str] | None = None


def session_scope_prefix() -> list[str]:
    """Command prefix that runs a terminal session in its own systemd scope.

    Without it every shell and agent started from a tab lives in the cgroup
    of the app that launched CADE. When memory runs short, systemd-oomd picks
    a whole cgroup to kill, so one heavy agent takes the backend and every
    other session down with it. In its own scope a session is a candidate on
    its own, and the kill is confined to it.

    Empty when there is no usable systemd user manager (macOS, containers,
    a server without a user session); the session then runs as a plain child.
    The answer is probed once, because a failing systemd-run would otherwise
    replace the user's shell with an error message.
    """
    global _session_scope_prefix_cache
    if _session_scope_prefix_cache is not None:
        return _session_scope_prefix_cache

    prefix: list[str] = []
    systemd_run = shutil.which("systemd-run")
    if systemd_run:
        candidate = [
            systemd_run,
            "--user", "--scope", "--quiet",
            # Drop the unit as soon as its last process exits, even on failure.
            "--collect",
            "--description=CADE terminal session",
            "-p", "TimeoutStopSec=5",
            "--",
        ]
        try:
            probe = subprocess.run(
                [*candidate, "true"],
                capture_output=True,
                timeout=_SCOPE_PROBE_TIMEOUT_SECONDS,
            )
            if probe.returncode == 0:
                prefix = candidate
            else:
                logger.info(
                    "Sessions will share CADE's cgroup; systemd-run is unusable: %s",
                    probe.stderr.decode(errors="replace").strip(),
                )
        except (OSError, subprocess.SubprocessError) as e:
            logger.info("Sessions will share CADE's cgroup; systemd-run probe failed: %s", e)

    _session_scope_prefix_cache = prefix
    return prefix


async def _stop_scope(unit: str | None) -> None:
    if not unit or not re.fullmatch(r"cade-terminal-[0-9a-f]{32}\.scope", unit):
        return
    # The leader may already have exited. Its descendants can have new
    # sessions and process groups, but still belong to this terminal's unit.
    try:
        result = await asyncio.to_thread(
            subprocess.run, ["systemctl", "--user", "--no-block", "stop", unit],
            capture_output=True, timeout=5,
        )
        if result.returncode and b"not loaded" not in result.stderr:
            logger.warning("Could not stop %s: %s", unit, result.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not stop %s: %s", unit, exc)


class UnixPTY(BasePTY):
    """Unix PTY implementation using pexpect."""

    def __init__(self) -> None:
        self._process: "pexpect.spawn | None" = None  # type: ignore[name-defined]
        self._read_task: asyncio.Task | None = None
        self._stopping = False

    async def spawn(
        self,
        command: str,
        cwd: Path,
        size: TerminalSize,
        env: dict[str, str] | None = None,
    ) -> None:
        import pexpect

        try:
            spawn_env = shell_environment(os.environ)
            if env:
                spawn_env.update(env)
            spawn_env.setdefault("TERM", "xterm-256color")

            # systemd-run --scope moves itself into the new scope and then
            # execs the command, so the pid, the terminal and the environment
            # are the same as for a direct spawn.
            from backend.terminal.agent_launch import with_cade_rcfile

            argv = with_cade_rcfile(pexpect.split_command_line(command))
            # Only wrap a command that can be found. systemd-run always
            # starts, so a mistyped command would otherwise spawn fine and
            # die inside the scope, hiding the error pexpect raises for it.
            if argv and shutil.which(argv[0], path=spawn_env.get("PATH")):
                prefix = session_scope_prefix()
                if prefix:
                    self.scope = f"cade-terminal-{uuid.uuid4().hex}.scope"
                    argv = [*prefix[:-1], f"--unit={self.scope}", "--", *argv]
            self._process = pexpect.spawn(
                argv[0],
                args=argv[1:],
                cwd=str(cwd),
                dimensions=(size.rows, size.cols),
                encoding="utf-8",
                timeout=None,
                env=spawn_env,
            )
        except Exception as e:
            raise PTYError.spawn_failed(command, str(e)) from e

    async def read(self) -> AsyncIterator[str]:
        import pexpect

        if self._process is None:
            return

        loop = asyncio.get_event_loop()
        self._stopping = False  # a fresh read() loop starts unstopped
        while self.is_alive() and not self._stopping:
            try:
                data = await loop.run_in_executor(None, self._read_chunk)
                if data:
                    yield data
            except pexpect.EOF:
                break
            except pexpect.TIMEOUT:
                continue
            except Exception as e:
                raise PTYError.read_failed(str(e)) from e

        if not self._stopping and not self.is_alive():
            await self._release_scope()

    def stop_reading(self) -> None:
        self._stopping = True

    def handoff_descriptor(self) -> tuple[int, int] | None:
        if self._process is None:
            return None
        return self._process.child_fd, self._process.pid

    def _read_chunk(self) -> str:
        """Blocking read, called in executor."""
        import pexpect

        if self._process is None:
            return ""
        try:
            # Use read_nonblocking to avoid duplicate data from pexpect.before
            # The expect(TIMEOUT) approach was returning the same data repeatedly
            # because pexpect.before is not cleared when no new data arrives
            return self._process.read_nonblocking(size=4096, timeout=0.1)
        except pexpect.TIMEOUT:
            return ""  # No new data available
        except pexpect.EOF:
            return ""

    async def write(self, data: str) -> None:
        if self._process is None:
            raise PTYError.write_failed("PTY not initialized")
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._process.send, data)
        except Exception as e:
            raise PTYError.write_failed(str(e)) from e

    async def resize(self, size: TerminalSize) -> None:
        if self._process is None:
            return
        try:
            self._process.setwinsize(size.rows, size.cols)
        except Exception:
            pass

    async def close(self) -> None:
        if self._process is not None:
            try:
                self._process.close(force=True)
            except Exception:
                pass
            self._process = None
        await self._release_scope()

    def is_alive(self) -> bool:
        return self._process is not None and self._process.isalive()

    @property
    def pid(self) -> int:
        if self._process is not None:
            return self._process.pid
        return 0


_ZOMBIE_STATES = ("Z", "X")


def _is_running(pid: int) -> bool:
    """Whether a process that is not our child exists and has not exited."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            stat = f.read().decode("ascii", "replace")
    except ProcessLookupError:
        # The task was reaped between opening and reading its stat file.
        return False
    except FileNotFoundError:
        if os.path.isdir("/proc/self"):
            return False
        # No /proc on this platform: the signal probe is all there is.
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    except OSError:
        return True
    # The state follows the command name, which is parenthesised and may
    # itself contain spaces and parentheses.
    state = stat.rpartition(")")[2].split()
    return not state or state[0] not in _ZOMBIE_STATES


class InheritedPTY(BasePTY):
    """A PTY whose master descriptor and child came from the previous program
    image of this process.

    When the backend upgrades itself it execs the new binary in place (see
    ``backend.upgrade``). The shells are still children of the same pid and
    their PTY masters are still open, but the pexpect objects that wrapped
    them are gone with the old image. This class drives such a descriptor
    directly: read and write on the fd, ioctl for size, waitpid for
    liveness. ``spawn`` is not supported; the process already exists.
    """

    _READ_SIZE = 4096
    _READ_POLL_SECONDS = 0.1

    def __init__(self, master_fd: int, pid: int) -> None:
        import codecs

        self._fd: int | None = master_fd
        self._pid = pid
        self._exit_status: int | None = None
        self._stopping = False
        # Output can split a multi-byte character across two reads.
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    async def spawn(
        self,
        command: str,
        cwd: Path,
        size: TerminalSize,
        env: dict[str, str] | None = None,
    ) -> None:
        raise PTYError.spawn_failed(command, "an inherited PTY is already running")

    async def read(self) -> AsyncIterator[str]:
        loop = asyncio.get_event_loop()
        self._stopping = False  # a fresh read() loop starts unstopped
        while self._fd is not None and not self._stopping:
            try:
                data = await loop.run_in_executor(None, self._read_chunk)
            except EOFError:
                # A shell can redirect all descriptors before it exits.
                # Keep ownership until exit, close or an upgrade pause.
                if self.is_alive():
                    await asyncio.sleep(self._READ_POLL_SECONDS)
                    continue
                break
            except Exception as e:
                raise PTYError.read_failed(str(e)) from e
            if data:
                yield data
            if not self._stopping and not self.is_alive():
                break

        if not self._stopping and self._fd is not None:
            await self._release_scope()
            # Preserve buffered output without letting a surviving writer
            # keep this reader alive or block the event loop during shutdown.
            for _ in range(16):
                if self._stopping or self._fd is None:
                    break
                try:
                    tail = await loop.run_in_executor(None, self._read_chunk)
                except EOFError:
                    break
                if not tail:
                    break
                yield tail

    def _read_chunk(self) -> str:
        """Blocking read with a short poll, called in executor."""
        import select

        fd = self._fd
        if fd is None:
            raise EOFError
        try:
            ready, _, _ = select.select([fd], [], [], self._READ_POLL_SECONDS)
        except (OSError, ValueError):
            raise EOFError
        if not ready:
            return ""
        try:
            raw = os.read(fd, self._READ_SIZE)
        except OSError:
            # Linux reports EIO on the master once the slave side is closed.
            raise EOFError
        if not raw:
            raise EOFError
        return self._decoder.decode(raw)

    def stop_reading(self) -> None:
        self._stopping = True

    def handoff_descriptor(self) -> tuple[int, int] | None:
        if self._fd is None:
            return None
        return self._fd, self._pid

    async def write(self, data: str) -> None:
        if self._fd is None:
            raise PTYError.write_failed("PTY not initialized")
        payload = data.encode("utf-8")
        loop = asyncio.get_event_loop()
        try:
            await loop.run_in_executor(None, self._write_all, payload)
        except Exception as e:
            raise PTYError.write_failed(str(e)) from e

    def _write_all(self, payload: bytes) -> None:
        fd = self._fd
        if fd is None:
            raise PTYError.write_failed("PTY not initialized")
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            view = view[written:]

    async def resize(self, size: TerminalSize) -> None:
        if self._fd is None:
            return
        import fcntl
        import struct
        import termios

        try:
            packed = struct.pack("HHHH", size.rows, size.cols, 0, 0)
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, packed)
        except OSError:
            pass

    async def close(self) -> None:
        import signal

        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        await self._release_scope()
        if not self.is_alive():
            return
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(self._pid, sig)
            except ProcessLookupError:
                return
            for _ in range(20):
                if not self.is_alive():
                    return
                await asyncio.sleep(0.05)

    def is_alive(self) -> bool:
        if self._exit_status is not None:
            return False
        try:
            pid, status = os.waitpid(self._pid, os.WNOHANG)
        except ChildProcessError:
            # Not our child: a one-file build unpacks itself in a launcher
            # process and runs the backend beneath it, so the shells stay
            # children of the launcher. It never reaps them, and a signal
            # still reaches an exited-but-unreaped process, so that state
            # has to be read rather than probed.
            if _is_running(self._pid):
                return True
            self._exit_status = -1
            return False
        if pid == 0:
            return True
        self._exit_status = status
        return False

    @property
    def pid(self) -> int:
        return self._pid


class WindowsPTY(BasePTY):
    """Windows PTY implementation using pywinpty."""

    def __init__(self) -> None:
        self._pty: "winpty.PTY | None" = None  # type: ignore[name-defined]
        self._closed = False

    def _do_spawn(
        self, pty: "winpty.PTY", exe: str, args: str, cwd: str,  # type: ignore[name-defined]
        env: dict[str, str] | None = None,
    ) -> None:
        """Synchronous spawn helper — called in executor for timeout support.

        pywinpty's ``PTY`` has no env parameter, so the child inherits the
        process environment at CreateProcess time. Apply any per-session
        overrides only for the duration of the spawn and restore them after, so
        one tab's MCP wiring can't leak into the backend or sibling tabs.
        """
        saved: dict[str, str | None] = {}
        try:
            if env:
                for key, value in env.items():
                    saved[key] = os.environ.get(key)
                    os.environ[key] = value
            if args:
                pty.spawn(exe, cwd=cwd, cmdline=args)
            else:
                pty.spawn(exe, cwd=cwd)
        finally:
            for key, prev in saved.items():
                if prev is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = prev

    async def spawn(
        self,
        command: str,
        cwd: Path,
        size: TerminalSize,
        env: dict[str, str] | None = None,
    ) -> None:
        from winpty import PTY, Backend, WinptyError

        is_wsl = "wsl" in command.lower()

        # Resolve the executable to its full path so both backends find it
        exe = resolve_command(command) if is_wsl else command
        if is_wsl:
            logger.info("Resolved executable: %s", exe)

        # Build (backend, exe, args) attempts.
        # pywinpty's PTY.spawn() takes the executable as the first arg
        # and command-line arguments via the cmdline= keyword.
        # Passing the whole string as the first arg causes WinPTY to treat
        # it as a file path, resulting in ERROR_PATH_NOT_FOUND.
        if is_wsl:
            wsl_cwd = windows_to_wsl_path(str(cwd)) or "~"
            # Quote the path — spaces in directory names (e.g. "Dream Decks")
            # break WSL's --cd argument parsing without quotes
            quoted_cwd = f'"{wsl_cwd}"' if " " in wsl_cwd else wsl_cwd
            attempts: list[tuple[int, str, str]] = [
                (Backend.WinPTY, exe, f" --cd {quoted_cwd}"),
                (Backend.ConPTY, exe, f" --cd {quoted_cwd}"),
                (Backend.WinPTY, exe, f" --cd {quoted_cwd} -e bash --login"),
                (Backend.ConPTY, exe, f" --cd {quoted_cwd} -e bash --login"),
                (Backend.WinPTY, exe, " --cd ~"),
                (Backend.ConPTY, exe, " --cd ~"),
            ]
        else:
            # Split exe from args so ConPTY doesn't treat the whole string as a path
            import shlex
            parts = shlex.split(command, posix=False)
            native_exe = parts[0]
            native_args = " ".join(parts[1:]) if len(parts) > 1 else ""
            attempts = [(Backend.ConPTY, native_exe, native_args)]

        loop = asyncio.get_event_loop()
        last_error: str = ""

        for attempt_idx, (backend, attempt_exe, attempt_args) in enumerate(attempts):
            backend_name = "WinPTY" if backend == Backend.WinPTY else "ConPTY"
            logger.info(
                "Attempt %d/%d: backend=%s, exe=%s, args=%s",
                attempt_idx + 1, len(attempts), backend_name,
                attempt_exe, attempt_args.strip(),
            )

            try:
                pty = PTY(size.cols, size.rows, backend)
                logger.debug("PTY created, calling spawn...")

                # Run spawn in executor with timeout — ConPTY can hang
                try:
                    await asyncio.wait_for(
                        loop.run_in_executor(
                            None, self._do_spawn, pty, attempt_exe,
                            attempt_args, str(cwd), env,
                        ),
                        timeout=5.0,
                    )
                except asyncio.TimeoutError:
                    last_error = f"{backend_name} spawn timed out after 5s"
                    logger.warning("%s", last_error)
                    try:
                        pty.close()
                    except Exception:
                        pass
                    continue

                self._pty = pty
                logger.debug("spawn() returned successfully")
            except (WinptyError, Exception) as e:
                last_error = f"{backend_name} spawn exception: {e}"
                logger.warning("%s", last_error)

                if is_wsl and is_wsl_error(str(e)):
                    success, restart_msg = restart_wsl()
                    if success:
                        logger.info("WSL recovered, retrying")
                        try:
                            pty2 = PTY(size.cols, size.rows, backend)
                            await asyncio.wait_for(
                                loop.run_in_executor(
                                    None, self._do_spawn, pty2, attempt_exe,
                                    attempt_args, str(cwd), env,
                                ),
                                timeout=5.0,
                            )
                            self._pty = pty2
                        except Exception as retry_e:
                            last_error = f"Retry after WSL recovery: {retry_e}"
                            logger.warning("%s", last_error)
                            continue
                    else:
                        last_error = f"WSL recovery failed: {restart_msg}"
                        logger.warning("%s", last_error)
                        continue
                else:
                    continue

            # Allow process time to start, then verify it's alive
            await asyncio.sleep(0.5)
            alive = self.is_alive()
            logger.info("After 500ms: is_alive=%s", alive)

            if alive:
                logger.info(
                    "PTY spawned successfully: backend=%s, exe=%s, args=%s",
                    backend_name, attempt_exe, attempt_args.strip(),
                )
                return

            # Process died — capture any output for diagnostics
            error_output = ""
            try:
                error_output = self._pty.read(blocking=False) if self._pty else ""
            except Exception:
                pass

            last_error = f"{backend_name} process died after spawn. Output: {error_output!r}"
            logger.warning("%s", last_error)

        # All attempts exhausted
        raise PTYError.spawn_failed(command, last_error or "All spawn attempts failed")

    async def read(self) -> AsyncIterator[str]:
        if self._pty is None:
            return

        loop = asyncio.get_event_loop()
        while self.is_alive():
            try:
                data = await loop.run_in_executor(None, self._read_chunk)
                if data:
                    yield data
                else:
                    await asyncio.sleep(0.01)
            except Exception as e:
                if not self._closed:
                    raise PTYError.read_failed(str(e)) from e
                break

    def _read_chunk(self) -> str:
        """Blocking read, called in executor."""
        if self._pty is None:
            return ""
        try:
            return self._pty.read(blocking=False)
        except Exception as e:
            logger.warning("PTY read error: %s", e)
            return ""

    async def write(self, data: str) -> None:
        if self._pty is None:
            raise PTYError.write_failed("PTY not initialized")
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._pty.write, data)
        except Exception as e:
            raise PTYError.write_failed(str(e)) from e

    async def resize(self, size: TerminalSize) -> None:
        if self._pty is None:
            return
        try:
            self._pty.set_size(size.cols, size.rows)
        except Exception:
            pass

    async def close(self) -> None:
        self._closed = True
        if self._pty is not None:
            try:
                self._pty.close()
            except Exception:
                pass
            self._pty = None

    def is_alive(self) -> bool:
        if self._pty is None or self._closed:
            return False
        try:
            return self._pty.isalive()
        except Exception:
            return False


class PTYManager:
    """Manages PTY lifecycle with context manager support."""

    def __init__(self) -> None:
        self._pty: BasePTY | None = None
        self._output_callback: Callable[[str], None] | None = None

    async def __aenter__(self) -> PTYManager:
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()

    def _create_pty(self) -> BasePTY:
        """Create platform-appropriate PTY implementation."""
        if sys.platform == "win32":
            return WindowsPTY()
        else:
            return UnixPTY()

    async def spawn(
        self,
        command: str,
        cwd: Path,
        size: TerminalSize | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        """Spawn a new PTY with the given command."""
        if self._pty is not None:
            await self.close()

        self._pty = self._create_pty()
        await self._pty.spawn(command, cwd, size or TerminalSize(), env=env)

    async def read(self) -> AsyncIterator[str]:
        """Read output from PTY as an async iterator."""
        if self._pty is None:
            return
        async for data in self._pty.read():
            yield data

    async def write(self, data: str) -> None:
        """Write input to the PTY."""
        if self._pty is None:
            raise PTYError.write_failed("PTY not spawned")
        await self._pty.write(data)

    async def resize(self, cols: int, rows: int) -> None:
        """Resize the PTY."""
        if self._pty is not None:
            await self._pty.resize(TerminalSize(cols=cols, rows=rows))

    async def close(self) -> None:
        """Close the PTY and clean up resources."""
        if self._pty is not None:
            await self._pty.close()
            self._pty = None

    def is_alive(self) -> bool:
        """Check if the PTY process is still running."""
        return self._pty is not None and self._pty.is_alive()

    @property
    def pid(self) -> int:
        """Return the PID of the underlying process, or 0 if unavailable."""
        if self._pty is not None:
            return self._pty.pid
        return 0

    def stop_reading(self) -> None:
        """End the read loop after the chunk in flight (see BasePTY.stop_reading)."""
        if self._pty is not None:
            self._pty.stop_reading()

    def handoff_descriptor(self) -> tuple[int, int] | None:
        """``(master_fd, pid)`` to carry across an exec, or None if it cannot travel."""
        if self._pty is None:
            return None
        return self._pty.handoff_descriptor()

    def shell_in_foreground(self) -> bool | None:
        """Whether the shell itself holds the terminal, with nothing run in it.

        False while a program started from the shell (an agent, an editor)
        is in the foreground. None where the terminal cannot say: no
        descriptor to ask (Windows), or the shell has gone.
        """
        descriptor = self.handoff_descriptor()
        if descriptor is None:
            return None
        master_fd, pid = descriptor
        try:
            return os.tcgetpgrp(master_fd) == pid
        except OSError:
            return None

    def foreground(self):
        """What is running in the terminal (see backend/terminal/foreground.py)."""
        from backend.terminal.foreground import UNKNOWN, Foreground, describe_foreground

        descriptor = self.handoff_descriptor()
        if descriptor is None:
            return Foreground(UNKNOWN)
        master_fd, pid = descriptor
        try:
            return describe_foreground(pid, os.tcgetpgrp(master_fd))
        except OSError:
            return Foreground(UNKNOWN)

    def shell_cwd(self) -> str | None:
        """The folder the shell is in now, where the platform can say."""
        pid = self.pid
        if not pid:
            return None
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return None

    @property
    def scope(self) -> str | None:
        return self._pty.scope if self._pty is not None else None

    @classmethod
    def adopt(cls, master_fd: int, pid: int, scope: str | None = None) -> PTYManager:
        """Wrap a PTY inherited from the previous program image."""
        manager = cls()
        manager._pty = InheritedPTY(master_fd, pid)
        manager._pty.scope = scope
        return manager

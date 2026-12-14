"""Track trusted CLI descendants across parent exit and POSIX session changes.

The private launch marker follows normal environment inheritance, including
detached children. This is lifecycle bookkeeping for cooperative local tools,
not containment of a program deliberately discarding its ownership environment.
"""

import ctypes
import errno
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

OWNER_VARIABLE = 'WEBSTONE_PROCESS_OWNER'


def bind_parent_lifetime():
    """Stop an isolated multiprocessing worker when its supervisor exits."""
    import multiprocessing
    import threading

    parent = multiprocessing.parent_process()
    if parent is not None:
        def stop_orphan():
            parent.join()
            os._exit(1)

        threading.Thread(target=stop_orphan, daemon=True).start()


def boot_identity():
    """Return a positively verified Linux boot ID, or no reboot evidence."""
    if sys.platform != 'linux':
        return None
    try:
        value = Path('/proc/sys/kernel/random/boot_id').read_text(encoding='ascii').strip()
        return value if str(UUID(value)) == value else None
    except (OSError, ValueError):
        return None


def identity_signals_available():
    if sys.platform == 'linux':
        if (not callable(getattr(os, 'pidfd_open', None))
                or not callable(getattr(signal, 'pidfd_send_signal', None))):
            return False
        try:
            descriptor = os.pidfd_open(os.getpid())
            try:
                signal.pidfd_send_signal(descriptor, 0)
            finally:
                os.close(descriptor)
            return True
        except OSError:
            return False
    if sys.platform == 'darwin':
        return getattr(ctypes.CDLL('libproc.dylib'),
                       'proc_signal_with_audittoken', None) is not None
    return False


def owned_environment(environment=None):
    clock = getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)
    born = time.time() if sys.platform == 'darwin' else time.clock_gettime(clock)
    owner = f'{int(born * 1000):016x}' + uuid4().hex[:16]
    environment = dict(os.environ if environment is None else environment)
    inherited = environment.get(OWNER_VARIABLE, '').split(',')
    environment[OWNER_VARIABLE] = ','.join([value for value in inherited if value] + [owner])
    return owner, environment


def _remaining(deadline, maximum=1):
    remaining = maximum if deadline is None else min(maximum, deadline-time.monotonic())
    if remaining <= 0:
        raise TimeoutError('Process cleanup deadline reached')
    return remaining


def _process_listing(*, timeout=1):
    process = subprocess.Popen(['ps', '-axo', 'pid=,uid=,stat='],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        output, _ = process.communicate(timeout=timeout)
    except BaseException:
        process.kill()
        process.wait()
        raise
    if process.returncode:
        raise OSError('Cannot enumerate processes')
    return output, process.pid


def owned_processes(owner):
    return process_snapshot(owner)[0]


def process_snapshot(owner, *, deadline=None):
    if not re.fullmatch('[a-f0-9]{32}', owner):
        raise ValueError('Invalid process owner')
    if sys.platform == 'darwin':
        return _darwin_snapshot(owner, deadline=deadline)
    if sys.platform != 'linux':
        raise OSError('Unsupported process ownership inspection')
    # A process born before the marker was created cannot have inherited it.
    # Do not inspect unrelated older processes whose environments may be
    # protected (for example a same-user privilege-changing helper).
    earliest_tick = _linux_earliest_tick(owner)
    listing, inspector = _process_listing(timeout=_remaining(deadline))
    found = set()
    complete = True
    for line in listing.splitlines():
        _remaining(deadline)
        pid, uid, state = line.split()
        pid = int(pid)
        if pid == inspector or int(uid) != os.getuid() or state.startswith(b'Z'):
            continue
        try:
            matched = _linux_owned_pid(pid, owner, earliest_tick=earliest_tick)
        except (FileNotFoundError, ProcessLookupError):
            complete = False
            continue
        except OSError:
            complete = False
            continue
        if matched:
            if pid == os.getpid():
                raise OSError('Refusing to stop the cleanup owner')
            found.add(pid)
    _remaining(deadline)
    return found, complete


def _linux_earliest_tick(owner):
    birth_ms = int(owner[:16], 16)
    clock = getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)
    if not 0 < birth_ms <= time.clock_gettime(clock) * 1000 + 1000:
        raise ValueError('Unverifiable process owner birth')
    return int(birth_ms * os.sysconf('SC_CLK_TCK') / 1000) - 1


def _linux_owned_pid(pid, owner, *, earliest_tick=None):
    earliest_tick = _linux_earliest_tick(owner) if earliest_tick is None else earliest_tick
    stat = Path(f'/proc/{pid}/stat').read_bytes().rsplit(b')', 1)[1].split()
    if len(stat) < 20:
        raise OSError('Incomplete process start identity')
    if stat[0] == b'Z' or int(stat[19]) < earliest_tick:
        return False
    environment = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
    prefix, marker = f'{OWNER_VARIABLE}='.encode(), owner.encode()
    return any(value.startswith(prefix) and marker in value[len(prefix):].split(b',')
               for value in environment)


def terminate_process_owner(owner, *, timeout=2):
    """Stop every marked process; observation failures never prove completion."""
    deadline = time.monotonic() + timeout
    empty_observations = 0
    try:
        while True:
            remaining, complete = process_snapshot(owner, deadline=deadline)
            empty_observations = empty_observations + 1 if not remaining and complete else 0
            if empty_observations >= 2:
                return True
            for pid in remaining:
                _remaining(deadline)
                try:
                    _signal_owned_process(pid, owner, deadline=deadline)
                except (FileNotFoundError, ProcessLookupError):
                    pass
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(.01, _remaining(deadline)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _darwin_info(pid, flavor, size):
    library = ctypes.CDLL('libproc.dylib', use_errno=True)
    info = ctypes.create_string_buffer(size)
    function = library.proc_pidinfo
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    function.restype = ctypes.c_int
    # BSDINFO can include zombies: they may retain a PID while pipe-holding
    # children run, but cannot fork or continue acquisition themselves.
    if function(pid, flavor, 1 if flavor == 3 else 0, info, size) != size:
        code = ctypes.get_errno()
        if code in {errno.ESRCH, errno.ENOENT}:
            raise ProcessLookupError(code, 'Process exited')
        raise OSError(code, 'Cannot verify process identity')
    return info


def _darwin_token(pid):
    info = _darwin_info(pid, 17, 56)
    token = (ctypes.c_uint32 * 8)()
    token[5], token[7] = pid, ctypes.c_uint32.from_buffer(info, 32).value
    return token


def _darwin_environment(pid):
    library = ctypes.CDLL(None, use_errno=True)
    query = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    data = ctypes.create_string_buffer(os.sysconf('SC_ARG_MAX'))
    size = ctypes.c_size_t(len(data))
    if library.sysctl(query, 3, data, ctypes.byref(size), None, 0):
        code = ctypes.get_errno()
        if code in {errno.ESRCH, errno.ENOENT}:
            raise ProcessLookupError(code, 'Process exited')
        raise OSError(code, 'Cannot inspect process environment')
    raw = data.raw[:size.value]
    if len(raw) < 4:
        return None
    argc = int.from_bytes(raw[:4], sys.byteorder, signed=True)
    offset = raw.find(b'\0', 4)
    if argc < 0 or offset < 0:
        return None
    while offset < len(raw) and raw[offset] == 0:
        offset += 1
    for _ in range(argc):
        end = raw.find(b'\0', offset)
        if end < 0:
            return None
        offset = end + 1
    values = [value for value in raw[offset:].split(b'\0') if value]
    return values


def _marked_environment(environment, owner):
    prefix = f'{OWNER_VARIABLE}='.encode()
    return any(value.startswith(prefix) and owner.encode() in value[len(prefix):].split(b',')
               for value in environment)


def _darwin_snapshot(owner, *, deadline=None):
    born = int(owner[:16], 16)/1000
    if not 0 < born <= time.time()+1:
        raise ValueError('Unverifiable process owner birth')
    library = ctypes.CDLL('libproc.dylib', use_errno=True)
    listing = library.proc_listpids
    listing.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
    size = listing(4, os.getuid(), None, 0)  # PROC_UID_ONLY
    if size <= 0:
        raise OSError('Cannot enumerate processes')
    pids = (ctypes.c_int * ((size+1024)//ctypes.sizeof(ctypes.c_int)))()
    count = listing(4, os.getuid(), pids, ctypes.sizeof(pids))
    if count <= 0:
        raise OSError('Cannot enumerate processes')
    found, complete = set(), count < ctypes.sizeof(pids)
    for pid in pids[:count//ctypes.sizeof(ctypes.c_int)]:
        _remaining(deadline)
        if pid <= 0 or pid == os.getpid():
            continue
        try:
            info = _darwin_info(pid, 3, 136)  # PROC_PIDTBSDINFO
            status = ctypes.c_uint32.from_buffer(info, 4).value
            uid = ctypes.c_uint32.from_buffer(info, 20).value
            started = (ctypes.c_uint64.from_buffer(info, 120).value
                       + ctypes.c_uint64.from_buffer(info, 128).value/1e6)
            if status == 5 or uid != os.getuid() or started < born-.001:
                continue
            environment = _darwin_environment(pid)
            if environment is None:
                complete = False
            elif _marked_environment(environment, owner):
                found.add(pid)
        except OSError:
            complete = False
    _remaining(deadline)
    return found, complete


def _signal_owned_process(pid, owner, *, deadline=None):
    _remaining(deadline)
    if sys.platform == 'linux':
        # Pin the process before revalidating ownership; PID replacement after
        # that validation cannot redirect the signal to a different process.
        descriptor = os.pidfd_open(pid)
        try:
            if _linux_owned_pid(pid, owner):
                _remaining(deadline)
                signal.pidfd_send_signal(descriptor, signal.SIGKILL)
        finally:
            os.close(descriptor)
    elif sys.platform == 'darwin':
        token = _darwin_token(pid)
        environment = _darwin_environment(pid)
        if environment is None:
            raise OSError('Cannot verify process ownership')
        if _marked_environment(environment, owner):
            _remaining(deadline)
            library = ctypes.CDLL('libproc.dylib', use_errno=True)
            function = getattr(library, 'proc_signal_with_audittoken', None)
            if function is None:
                raise OSError('Identity-safe process signaling is unavailable')
            function.argtypes = [ctypes.c_void_p, ctypes.c_int]
            code = function(ctypes.byref(token), signal.SIGKILL)
            if code == errno.ESRCH:
                raise ProcessLookupError(code, 'Process identity changed')
            if code:
                raise OSError(code, 'Cannot signal owned process')
    else:
        raise OSError('Unsupported process signaling')


def cleanup_runtime():
    """Bind the exact interpreter and shared helper used by a Node transport."""
    from harness.record_io import file_sha256

    return {'python': sys.executable, 'source': str(Path(__file__).resolve()),
            'sha256': file_sha256(Path(__file__)), 'platform':sys.platform,
            'identity_signals':identity_signals_available()}


def terminate_owned_process_tree(process):
    """Stop an owned POSIX session, including detached descendant groups.

    If the process tree cannot be observed, leave the worker alive so the
    caller can quarantine unresolved work instead of claiming it stopped.
    """
    if process is None:
        return True
    owner = getattr(process, '_webstone_owner', None)
    if isinstance(owner, str):
        return terminate_process_owner(owner)
    leader_exited = process.poll() is not None
    if leader_exited:
        # A reaped unmarked leader leaves no retained identity. Its numeric
        # PID/group can now belong to unrelated work; never signal it.
        return False
    if os.name != 'posix':
        return False
    try:
        observed = subprocess.run(
            ['ps', '-axo', 'pid=,ppid=,pgid='], capture_output=True,
            text=True, check=True, timeout=.5,
        )
        rows = [tuple(map(int, line.split())) for line in observed.stdout.splitlines()]
        if any(len(row) != 3 for row in rows):
            return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    parents = {pid: parent for pid, parent, _ in rows}
    groups = {pid: group for pid, _, group in rows}
    if groups.get(process.pid) != process.pid:
        return False
    owned = {pid for pid, group in groups.items() if group == process.pid} | {process.pid}
    while True:
        descendants = {pid for pid, parent in parents.items() if parent in owned}
        expanded = owned | descendants
        if expanded == owned:
            break
        owned = expanded
    owned_groups = {groups[pid] for pid in owned if pid in groups}
    if os.getpgrp() in owned_groups:
        return False
    # Descendants may call setsid (Playwright does this for Chromium). Stop
    # their groups first, then the original worker, preserving its diagnostics.
    for group in sorted(owned_groups, key=lambda value: value == process.pid):
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            return False
    # SIGKILL delivery is asynchronous. Confirm the owned groups are quiescent
    # before releasing the next call; zombies cannot perform physical work.
    deadline = time.monotonic() + .5
    while True:
        try:
            observed = subprocess.run(
                ['ps', '-axo', 'pgid=,stat='], capture_output=True,
                text=True, check=True, timeout=.5,
            )
            survivors = [parts for line in observed.stdout.splitlines()
                         if len(parts := line.split()) == 2
                         and int(parts[0]) in owned_groups
                         and not parts[1].startswith('Z')]
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        if not survivors:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(.01)


class ProcessCleanupError(RuntimeError):
    """An owned worker survived a best-effort kill and may still do work."""


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Expected one process owner')
    print(json.dumps({'complete': terminate_process_owner(sys.argv[1])}))

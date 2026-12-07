"""Observe actual H Python CLI entries and completed calls to H functions."""
import atexit
import dis
import functools
import json
import os
from pathlib import Path
import sys
import threading

_skills = Path(os.environ['H_VALIDATION_SKILLS']).resolve()
_hooks = Path(os.environ['H_VALIDATION_HOOKS']).resolve() if os.getenv('H_VALIDATION_HOOKS') else None
_output = Path(os.environ['H_VALIDATION_PROFILE']) / str(os.getpid())
_seen = set()


@functools.lru_cache(maxsize=512)
def script_name(filename):
    if filename.startswith('<'):
        return None
    path = Path(filename).resolve()
    if _hooks in path.parents:
        return 'hooks/' + path.relative_to(_hooks).as_posix()
    if _skills not in path.parents:
        return None
    rel = path.relative_to(_skills)
    if len(rel.parts) >= 2:
        return rel.as_posix()


def observe(frame, event, arg):
    code = frame.f_code
    if event == 'call':
        if code.co_name != '<module>' or frame.f_globals.get('__name__') != '__main__':
            return
    elif event == 'return':
        # Exclude module/class bodies, comprehensions, suspended generators,
        # and functions unwinding because an exception escaped.
        if (code.co_name.startswith('<') or not code.co_flags & 1
                or dis.opname[code.co_code[frame.f_lasti]] not in ('RETURN_VALUE', 'RETURN_CONST')):
            return
    else:
        return
    script = script_name(code.co_filename)
    if script is not None:
        _seen.add(script)


def save():
    sys.setprofile(None)
    if _seen:
        _output.write_text(json.dumps(sorted(_seen)))


atexit.register(save)
threading.setprofile(observe)
sys.setprofile(observe)

"""Centralized application log, stable error codes, and excepthooks (Qt-free).

Rule for the whole code base: an ``except`` block must re-raise, log at
WARNING or above with context, or return a failure inside an OpResult.
"""
from __future__ import annotations
import faulthandler
import logging
import logging.handlers
import os
import sys
import tempfile
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path

NAME = 'afs'
FORMAT = '%(asctime)s | %(levelname)s | %(threadName)s | %(module)s:%(lineno)d | %(message)s'
_state = {'dir': None, 'notice': None, 'fault': None}


@dataclass
class Failure:
    item: str
    reason: str
    code: str = 'AFS-GEN-000'


@dataclass
class OpResult:
    """Standard result of every batch operation: nothing fails silently."""
    ok: int = 0
    skipped: int = 0
    failed: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def fail(self, item, reason, code='AFS-GEN-000'):
        self.failed.append(Failure(str(item), str(reason), code))
        logger().warning('%s %s: %s', code, item, reason)

    def warn(self, text):
        self.warnings.append(str(text))
        logger().warning(str(text))

    @property
    def status(self):
        return f'completed with {len(self.failed)} failure(s)' if self.failed else 'completed'

    def summary(self, limit=12):
        lines = [f'{self.status.capitalize()}: {self.ok} succeeded, {self.skipped} skipped, {len(self.failed)} failed.']
        lines += [f'  • {f.item}: {f.reason} [{f.code}]' for f in self.failed[:limit]]
        if len(self.failed) > limit:
            lines.append(f'  … and {len(self.failed)-limit} more failures (see the log).')
        lines += ['  ! ' + w for w in self.warnings[:limit]]
        lines += ['  ' + n for n in self.notes]
        return '\n'.join(lines)


def _candidates():
    env = os.environ.get('AFS_LOG_DIR')
    if env:
        yield Path(env)
    base = os.environ.get('LOCALAPPDATA')
    if base:
        yield Path(base) / 'AnimeFrameStudio' / 'logs'
    yield Path.home() / '.animeframestudio' / 'logs'
    yield Path(tempfile.gettempdir()) / 'AnimeFrameStudio_logs'


def setup(directory=None):
    """Create the rotating file log. Falling back is reported, never silent."""
    log = logging.getLogger(NAME)
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    log.setLevel(logging.DEBUG)
    tried = []
    for d in ([Path(directory)] if directory else list(_candidates())):
        try:
            d.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(d / 'app.log', maxBytes=5*1024*1024,
                                                           backupCount=4, encoding='utf-8')
            handler.setFormatter(logging.Formatter(FORMAT))
            log.addHandler(handler)
            _state['dir'] = d
            if tried:
                _state['notice'] = 'AFS-LOG-001 The primary log location is not writable. Using ' + str(d) + ' (' + '; '.join(tried) + ')'
                log.warning(_state['notice'])
            return d
        except OSError as exc:
            tried.append(f'{d}: {exc}')
    log.addHandler(logging.StreamHandler(sys.stderr))
    _state['dir'] = None
    _state['notice'] = 'AFS-LOG-002 No writable log directory was found: ' + '; '.join(tried)
    log.error(_state['notice'])
    return None


def logger(name=''):
    log = logging.getLogger(NAME + ('.' + name if name else ''))
    if not logging.getLogger(NAME).handlers:
        setup()
    return log


def log_dir():
    logger()
    return _state['dir']


def startup_notice():
    return _state['notice']


def format_exception(exc_type, exc, tb):
    return ''.join(traceback.format_exception(exc_type, exc, tb))


def install_excepthooks(report=None):
    """Route uncaught exceptions (main thread, worker threads, native crashes) to the log.

    ``report(text)`` shows the dialog; it is optional so tests can run headless.
    """
    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        text = format_exception(exc_type, exc, tb)
        logger().critical('AFS-UNC-001 Uncaught exception\n%s', text)
        if report:
            try:
                report(text)
            except Exception:
                logger().exception('AFS-UNC-002 Error reporter failed')
    sys.excepthook = hook

    def thread_hook(args):
        hook(args.exc_type, args.exc_value, args.exc_traceback)
    threading.excepthook = thread_hook
    d = log_dir()
    if d:
        try:
            _state['fault'] = (d / 'fatal.log').open('a', encoding='utf-8')
            faulthandler.enable(_state['fault'])
        except (OSError, RuntimeError, ValueError) as exc:
            logger().warning('AFS-LOG-003 Could not enable faulthandler: %s', exc)
    return hook

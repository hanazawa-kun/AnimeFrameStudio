"""No silent errors: every except block in the new modules must raise, log, or record a failure."""
import ast
import logging
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULES = ['app_logging', 'tagging', 'tag_export', 'tag_io', 'project_ops', 'tagging_ui']
REPORTERS = {'warning', 'error', 'exception', 'critical', 'debug', 'info', 'fail', 'warn', 'log', 'append'}


def handler_reports(handler):
    for node in ast.walk(handler):
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')
            if name in REPORTERS or name in ('warn', 'logger'):
                return True
    return False


@pytest.mark.parametrize('module', MODULES)
def test_no_silent_except(module):
    path = ROOT / f'{module}.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    bad = []
    for statement in tree.body:
        for node in ast.walk(statement):
            if not isinstance(node, ast.ExceptHandler) or handler_reports(node):
                continue
            if (module == 'project_ops' and isinstance(statement, ast.FunctionDef)
                    and statement.name == '_inside' and isinstance(node.type, ast.Name)
                    and node.type.id == 'ValueError'):
                continue
            bad.append(node.lineno)
    assert not bad, f'{module}.py: silent except at lines {bad}'


def test_quiet_job_forwards_to_application_log(tmp_path, caplog):
    import studio
    logging.getLogger('afs').propagate = True
    with caplog.at_level(logging.INFO, logger='afs'):
        studio.QuietJob(tmp_path).log('hello from a quiet job')
    assert 'hello from a quiet job' in caplog.text


def test_excepthook_logs_and_reports(tmp_path, monkeypatch):
    import app_logging
    monkeypatch.setattr(sys, 'excepthook', sys.excepthook)
    app_logging.setup(tmp_path)
    seen = []
    hook = app_logging.install_excepthooks(seen.append)
    try:
        raise RuntimeError('boom-test')
    except RuntimeError:
        hook(*sys.exc_info())
    for h in logging.getLogger('afs').handlers:
        h.flush()
    assert seen and 'boom-test' in seen[0]
    assert 'boom-test' in (tmp_path / 'app.log').read_text(encoding='utf-8')


def test_log_dir_fallback_is_reported(tmp_path, monkeypatch):
    import app_logging
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    monkeypatch.setenv('AFS_LOG_DIR', str(blocker / 'sub'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    chosen = app_logging.setup()
    assert chosen == tmp_path / 'local' / 'AnimeFrameStudio' / 'logs'
    assert 'AFS-LOG-001' in app_logging.startup_notice()

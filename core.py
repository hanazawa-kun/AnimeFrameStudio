"""Anime Frame Studio: project storage and cancelable, frame-index based jobs.
All heavy functions are called from a GUI worker, never from a paint handler.
"""
from __future__ import annotations
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import string
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from itertools import chain

from app_logging import logger

VIDEO_EXT = {'.mkv', '.mp4', '.m4v', '.avi', '.mov', '.ts', '.m2ts', '.webm'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS videos(
 id TEXT PRIMARY KEY,path TEXT UNIQUE NOT NULL,season TEXT,episode TEXT,
 guess TEXT,size INTEGER,mtime INTEGER,width INTEGER,height INTEGER,pix_fmt TEXT,
 color TEXT,duration REAL,stream INTEGER,proxy_config TEXT,status TEXT DEFAULT 'new',
 frame_offset INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS frames(
 video TEXT NOT NULL,n INTEGER NOT NULL,proxy TEXT NOT NULL,
 selected INTEGER NOT NULL DEFAULT 0,png TEXT,depth INTEGER,engine TEXT,
 PRIMARY KEY(video,n),FOREIGN KEY(video) REFERENCES videos(id));
CREATE INDEX IF NOT EXISTS selected_idx ON frames(selected,video,n);
CREATE INDEX IF NOT EXISTS png_idx ON frames(video,png);
CREATE TABLE IF NOT EXISTS crops(
 id TEXT PRIMARY KEY,video TEXT,n INTEGER,path TEXT,box TEXT,created TEXT);
CREATE TABLE IF NOT EXISTS characters(
 id TEXT PRIMARY KEY,name TEXT NOT NULL,slug TEXT NOT NULL,hotkey TEXT,
 color TEXT NOT NULL DEFAULT '#60a5fa',sort_order INTEGER NOT NULL DEFAULT 0,
 archived INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS characters_slug ON characters(lower(slug));
CREATE UNIQUE INDEX IF NOT EXISTS characters_name ON characters(lower(name));
CREATE UNIQUE INDEX IF NOT EXISTS characters_hotkey ON characters(hotkey) WHERE hotkey IS NOT NULL AND archived=0;
CREATE TABLE IF NOT EXISTS frame_tags(
 video TEXT NOT NULL,n INTEGER NOT NULL,character TEXT NOT NULL,created TEXT NOT NULL,
 PRIMARY KEY(video,n,character),
 FOREIGN KEY(video,n) REFERENCES frames(video,n) ON DELETE CASCADE,
 FOREIGN KEY(character) REFERENCES characters(id) ON DELETE RESTRICT);
CREATE INDEX IF NOT EXISTS frame_tags_char ON frame_tags(character,video,n);
CREATE TABLE IF NOT EXISTS crop_tags(
 crop TEXT NOT NULL,character TEXT NOT NULL,
 PRIMARY KEY(crop,character),
 FOREIGN KEY(crop) REFERENCES crops(id) ON DELETE CASCADE,
 FOREIGN KEY(character) REFERENCES characters(id) ON DELETE RESTRICT);
CREATE TABLE IF NOT EXISTS crop_tag_custom(
 crop TEXT PRIMARY KEY,FOREIGN KEY(crop) REFERENCES crops(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS export_files(
 dest TEXT PRIMARY KEY,run_id TEXT NOT NULL,video TEXT NOT NULL,n INTEGER NOT NULL,crop TEXT,
 combo_key TEXT NOT NULL,size INTEGER NOT NULL,mtime_ns INTEGER NOT NULL,created TEXT NOT NULL);
'''
SCHEMA_VERSION = '2'
MAX_BACKUPS = 3

def natural_key(s):
    return [int(x) if x.isdigit() else x.casefold() for x in re.split(r'(\d+)', str(s))]

def safe_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(s)).strip(' .')[:65]
    return s or 'untitled'

def guess_episode(name):
    stem = Path(name).stem
    if re.fullmatch(r'\d{1,4}', stem):
        return '', f'{int(stem):02}', 'high: numeric filename'
    m = re.search(r'(?i)\bS(\d{1,2})E(\d{1,4})\b', stem)
    if m:
        return f'S{int(m[1]):02}', f'{int(m[2]):02}', 'high: SxxExx'
    m = re.search(r'\[(\d{1,3})\s*\(([^)]*)\)\]', stem)
    if m and re.search(r'(?i)\bNC\b', m[2]):
        return '', f'{int(m[1]):02}NC', 'medium: NC episode'
    m = re.search(r'\[(\d{1,3})\]', stem)
    if m:
        return '', f'{int(m[1]):02}', 'medium: [episode]'
    m = re.search(r'\s-\s(\d{1,3})(?=\s|\[|\(|$)', stem)
    if m:
        return '', f'{int(m[1]):02}', 'medium: - episode'
    m = re.search(r'(?i)(?<![A-Za-z0-9])(?:episode|ep|e)[ ._-]?(\d{1,4})(?![A-Za-z0-9])', stem)
    if m:
        return '', f'{int(m[1]):02}', 'medium: Ep/E number'
    m = re.search(r'第\s*(\d{1,3})\s*[話话]', stem)
    if m:
        return '', f'{int(m[1]):02}', 'medium: 第N話'
    m = re.search(r'(?i)(?<![A-Za-z0-9])(NCOP|NCED|OVA|OAD|SP|Special)[ ._-]?(\d{1,2})?(?![A-Za-z0-9])', stem)
    if m:
        name = 'SP' if m[1].lower() == 'special' else m[1].upper()
        return '', name + (f'{int(m[2]):02}' if m[2] else ''), 'low: special/extra'
    return '', '', 'manual: unrecognized'

AUTO_LABEL = re.compile(r'(?:SRC[0-9A-Fa-f]{8}|TanpaEpisode)')

def episode_display(label):
    """Folder-friendly episode text: labels starting with a digit get an E prefix (E05, E05NC); names such as
    UNK01, NCOP, OVA02 or Special are kept as they are instead of becoming 'ENCOP' or 'ESRC...'."""
    label = str(label or '').strip()
    if not label:
        return 'UNK'
    return 'E' + label if label[0].isdigit() else label

def _season_labels(c, season, exclude_id):
    return {(r[0] or '').strip().casefold()
            for r in c.execute("SELECT episode FROM videos WHERE id<>? AND COALESCE(season,'')=?", (exclude_id, season or ''))}

def pick_episode_label(c, v):
    """Readable label for a video without one: filename guess if unused in its season, else UNK01, UNK02..."""
    _, guessed, _ = guess_episode(Path(v['path']).name)
    used = _season_labels(c, v.get('season'), v['id'])
    if guessed and guessed.casefold() not in used:
        return guessed
    n = 1
    while f'unk{n:02}' in used:
        n += 1
    return f'UNK{n:02}'


def ensure_episode_labels(root, videos):
    """Assign stable, visible labels to selected sources that lacked an episode."""
    resolved = []
    with connect(root) as c:
        for v in videos:
            v = dict(v)
            if not (v['episode'] or '').strip():
                v['episode'] = pick_episode_label(c, v)
                c.execute('UPDATE videos SET episode=? WHERE id=?', (v['episode'], v['id']))
                resolved.append((Path(v['path']).name, v['episode']))
    return resolved

def repair_auto_labels(root):
    """Replace labels made by older versions (SRC1A2B3C4D, TanpaEpisode) with readable ones.
    Only the label changes: files, frames and tags are untouched; use Reorganize to rename folders."""
    changes = []
    with connect(root) as c:
        found = [dict(r) for r in c.execute('SELECT id,path,season,episode FROM videos')]
        found.sort(key=lambda r: natural_key(r['path']))
        for v in found:
            old = (v['episode'] or '').strip()
            if not AUTO_LABEL.fullmatch(old):
                continue
            new = pick_episode_label(c, v)
            c.execute('UPDATE videos SET episode=?,guess=? WHERE id=?', (new, 'auto: label diperbaiki', v['id']))
            changes.append((Path(v['path']).name, old, new))
    return changes

@contextlib.contextmanager
def connect(root):
    con = sqlite3.connect(str(Path(root) / 'project.sqlite3'), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()

def backup_database(root, tag):
    """Consistent SQLite backup (Connection.backup); keeps the newest MAX_BACKUPS per tag."""
    root = Path(root)
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    dest = root / f'project.sqlite3.bak-{tag}-{stamp}'
    src = sqlite3.connect(str(root / 'project.sqlite3'), timeout=15)
    try:
        out = sqlite3.connect(str(dest))
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    old = sorted(root.glob(f'project.sqlite3.bak-{tag}-*'))
    for stale in old[:-MAX_BACKUPS]:
        try:
            stale.unlink()
        except OSError as exc:
            logger().warning('AFS-DB-004 Could not remove an old backup %s: %s', stale, exc)
    return dest

def _stored_version(db):
    con = sqlite3.connect(str(db), timeout=15)
    try:
        try:
            r = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        except sqlite3.OperationalError:
            return None  # empty or brand-new database without meta table
        return r[0] if r else None
    finally:
        con.close()

def apply_schema(c):
    """Create/upgrade all tables inside ONE transaction; any failure rolls everything back."""
    c.execute('BEGIN IMMEDIATE')
    for statement in [x.strip() for x in SCHEMA.split(';') if x.strip()]:
        c.execute(statement)
    if not any(col[1] == 'frame_offset' for col in c.execute('PRAGMA table_info(videos)')):
        c.execute('ALTER TABLE videos ADD COLUMN frame_offset INTEGER NOT NULL DEFAULT 0')
    c.execute("INSERT OR REPLACE INTO meta VALUES('schema',?)", (SCHEMA_VERSION,))

def init_project(root, title=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    db = root / 'project.sqlite3'
    if db.exists() and db.stat().st_size:
        version = _stored_version(db)
        if version not in (None, '1', '2'):
            raise RuntimeError(f'Project schema {version} is newer than this application supports. Update the application.')
        con = sqlite3.connect(str(db), timeout=15)
        try:
            check = con.execute('PRAGMA quick_check').fetchone()[0]
        finally:
            con.close()
        if check != 'ok':
            backups = sorted(root.glob('project.sqlite3.bak-*'))
            hint = f' Latest backup: {backups[-1].name}.' if backups else ' No backup found.'
            raise RuntimeError(f'AFS-DB-001 Project database failed its integrity check ({check}).{hint}')
        if version == '1':
            made = backup_database(root, 'v1')
            logger().info('AFS-DB-002 Migrating schema 1 -> 2; backup %s', made.name)
    with connect(root) as c:
        apply_schema(c)
        c.execute("INSERT OR IGNORE INTO meta VALUES('title',?)", (title or root.name,))
    for p in ['proxies', 'captures', 'crops', 'logs', 'temp']:
        (root / p).mkdir(exist_ok=True)
    return root

def create_project(parent,name):
    """Create one self-contained anime project below a selected parent directory."""
    validate_folder_component(name)
    parent=Path(parent)
    if not parent.is_dir():
        raise ValueError('Project parent folder not found.')
    if (parent/'project.sqlite3').exists():
        raise ValueError('Choose a parent folder, rather than an existing project folder.')
    root=parent/name
    if root.exists():
        raise FileExistsError(f'Folder {root} already exists. Choose another name or use Open project.')
    root.mkdir()
    return init_project(root,name)

OUTPUT_DEFAULTS = {'proxies':'proxies', 'captures':'captures', 'crops':'crops'}
EPISODE_FOLDER_DEFAULT = '{project} - {season} - {ep}'
OUTPUT_FIELDS = frozenset({'project','season','episode','ep','id'})
LEGACY_EPISODE_TOKEN = 'E{episode}'   # old default; rendered as {ep} so non-numeric labels lose the stray 'E'

def validate_folder_component(name):
    name = str(name)
    if (not name or name != name.strip(' .') or len(name)>100 or
        re.search(r'[<>:"/\\|?*\x00-\x1f]',name) or
        name.upper().split('.')[0] in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}):
        raise ValueError(f'Invalid folder name: {name!r}. Use a single folder name without forbidden Windows characters.')
    return name

def template_sample(template, project='Anime', season='S01', episode='01', vid='abc123'):
    return template.replace(LEGACY_EPISODE_TOKEN, '{ep}').format(
        project=project, season=season, episode=episode, ep=episode_display(episode), id=vid)

def validate_episode_template(template):
    if not template or len(template)>120:
        raise ValueError('Enter an episode folder template (up to 120 characters).')
    try:
        parts=list(string.Formatter().parse(template))
        fields = [field for _,field,_,_ in parts if field is not None]
        if not fields or any(field not in OUTPUT_FIELDS for field in fields):
            raise ValueError('Use at least one of {project}, {season}, {episode}, {ep}, or {id}.')
        if any(conversion or spec for _,field,spec,conversion in parts if field is not None):
            raise ValueError('Format specifiers and conversions are not supported; use plain placeholders.')
        sample = template_sample(template)
    except (ValueError,KeyError,IndexError,AttributeError) as exc:
        raise ValueError('Invalid episode folder template: '+str(exc)) from exc
    validate_folder_component(sample)

def episode_template(root,kind):
    if kind not in OUTPUT_DEFAULTS:
        raise ValueError('Unknown output folder type.')
    saved = rows(root,"SELECT value FROM meta WHERE key=?",('episode_folder_template_'+kind,))
    template = saved[0]['value'] if saved else EPISODE_FOLDER_DEFAULT
    validate_episode_template(template)
    return template

def save_episode_templates(root,templates):
    if set(templates)!=set(OUTPUT_DEFAULTS):
        raise ValueError('Isi ketiga format folder episode.')
    for template in templates.values():validate_episode_template(template)
    with connect(root) as c:
        for kind,template in templates.items():
            c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
                      ('episode_folder_template_'+kind,template))

def _render_episode_folder(template,title,video):
    vid=video.get('id',video.get('video'))
    if not vid:raise ValueError('Video has no ID for its episode folder.')
    # Keep room for the season and episode even when an anime title is long.
    label = safe_name(video['episode'])[:24] if (video['episode'] or '').strip() else ''
    values = dict(project=safe_name(title)[:40],season=safe_name(video['season'] or 'S01')[:16],
                  episode=label or 'UNK',ep=episode_display(label),id=vid)
    name=template.replace(LEGACY_EPISODE_TOKEN,'{ep}').format_map(values)
    # Windows paths and custom templates need a bounded, safe component.
    name=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')[:100].rstrip(' .')
    return validate_folder_component(name)

def episode_folder(root,video,kind):
    """Human-readable directory; disambiguate labels without overwriting an episode."""
    vid=video.get('id',video.get('video'))
    folders=episode_folders(root,kind)
    if vid not in folders:raise ValueError(f'Video does not belong to the project: {vid}')
    return folders[vid]

def episode_folders(root,kind):
    template=episode_template(root,kind)
    title=rows(root,"SELECT value FROM meta WHERE key='title'")[0]['value']
    videos=rows(root,'SELECT id,season,episode FROM videos')
    rendered={v['id']:_render_episode_folder(template,title,v) for v in videos}
    counts={}
    for name in rendered.values():counts[name.casefold()]=counts.get(name.casefold(),0)+1
    result={}
    reserved={name.casefold() for name in rendered.values()}
    for vid,name in sorted(rendered.items()):
        if counts[name.casefold()]>1:
            suffix=' - '+vid
            candidate=name[:100-len(suffix)].rstrip(' .')+suffix
            attempt=2
            while candidate.casefold() in reserved:
                suffix=f' - {vid}_{attempt}'
                candidate=name[:100-len(suffix)].rstrip(' .')+suffix
                attempt+=1
            name=candidate
            reserved.add(name.casefold())
        result[vid]=validate_folder_component(name)
    return result

def extract_episode_filename(filename,prefix='',suffix='',pattern=''):
    """Only update the episode label; never rename the source video on disk."""
    text=Path(filename).stem
    if prefix:
        if not text.startswith(prefix):
            raise ValueError('Prefix does not match the start of the filename.')
        text=text[len(prefix):]
    if suffix:
        if not text.endswith(suffix):
            raise ValueError('Suffix does not match the end of the filename.')
        text=text[:-len(suffix)]
    if pattern:
        try:
            regex=re.compile(pattern)
        except re.error as exc:
            raise ValueError('Invalid regular expression: '+str(exc)) from exc
        match=regex.search(text)
        if match is None:
            raise ValueError('Regular expression did not find an episode label.')
        if 'episode' in regex.groupindex:
            text=match.group('episode')
        elif regex.groups:
            text=match.group(1)
        else:
            text=match.group(0)
    text=text.strip()
    if not text or len(text)>65 or re.search(r'[<>:"/\\|?*\x00-\x1f]',text):
        raise ValueError('Episode label is empty, too long, or contains forbidden Windows characters.')
    return text

def apply_episode_extraction(root,ids,prefix='',suffix='',pattern=''):
    if not ids:
        raise ValueError('Pilih setidaknya satu video.')
    ids=list(dict.fromkeys(ids))
    with connect(root) as c:
        video_rows=[]
        for vid in ids:
            found=c.execute('SELECT id,path FROM videos WHERE id=?',(vid,)).fetchone()
            if found is None:raise ValueError(f'Video not found: {vid}')
            video_rows.append(found)
        # Validate every filename before the first update; rollback on any mismatch.
        prepared=[(extract_episode_filename(Path(v['path']).name,prefix,suffix,pattern),v['id'])
                  for v in video_rows]
        c.executemany("UPDATE videos SET episode=?,guess='manual: ekstrak nama file' WHERE id=?",prepared)
        for key,value in [('extract_prefix',prefix),('extract_suffix',suffix),('extract_regex',pattern)]:
            c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',(key,value))
    return len(prepared)

def output_names(root):
    saved = {r['key']:r['value'] for r in rows(root, "SELECT key,value FROM meta WHERE key LIKE 'output_%'")}
    result = {kind:saved.get('output_'+kind,default) for kind,default in OUTPUT_DEFAULTS.items()}
    validate_output_names(result)
    return result

def validate_output_names(names):
    if set(names)!=set(OUTPUT_DEFAULTS):
        raise ValueError('Isi nama folder Proxy, Capture, dan Cropper.')
    for kind,name in names.items():
        validate_folder_component(name)
    if len({n.casefold() for n in names.values()})!=len(names) or any(n.casefold() in {'logs','temp','project.sqlite3','by_character'} for n in names.values()):
        raise ValueError('Proxy, Capture, and Cropper folder names must be distinct and cannot be logs, temp, or by_character.')

def save_output_names(root,names):
    validate_output_names(names)
    for name in names.values():
        (Path(root)/name).mkdir(parents=True,exist_ok=True)
    with connect(root) as c:
        for kind,name in names.items():
            c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',('output_'+kind,name))

def save_output_configuration(root,names,templates):
    validate_output_names(names)
    if set(templates)!=set(OUTPUT_DEFAULTS):
        raise ValueError('Isi format Proxy, Capture, dan Cropper.')
    for template in templates.values():validate_episode_template(template)
    for name in names.values():(Path(root)/name).mkdir(parents=True,exist_ok=True)
    with connect(root) as c:
        for kind in OUTPUT_DEFAULTS:
            c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',('output_'+kind,names[kind]))
            c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
                      ('episode_folder_template_'+kind,templates[kind]))

def reorganize_outputs(job):
    """Move legacy video folders and rewrite stored relative paths together.

    Preflight collisions and missing files before the first move. Renames stay
    on the project's own filesystem; rollback prior moves if a later step fails.
    """
    root=job.root
    names=output_names(root)
    videos={v['id']:v for v in rows(root,'SELECT id,season,episode FROM videos')}
    targets={(kind,vid):Path(names[kind])/folder
             for kind in names for vid,folder in episode_folders(root,kind).items()}
    groups={}
    sources={}
    with connect(root) as c:
        entries=chain(
            (('proxies',r['video'],r['proxy']) for r in c.execute('SELECT video,proxy FROM frames')),
            (('captures',r['video'],r['png']) for r in c.execute('SELECT video,png FROM frames WHERE png IS NOT NULL')),
            (('crops',r['video'],r['path']) for r in c.execute('SELECT video,path FROM crops')))
        for kind,vid,rel in entries:
            job.check()
            path=Path(rel)
            if path.is_absolute() or '..' in path.parts or len(path.parts)!=3 or vid not in videos:
                raise ValueError(f'Output path is outside the expected project structure: {rel!r}')
            src=path.parent
            dest=targets[(kind,vid)]
            if not (root/path).is_file():
                raise FileNotFoundError(f'Existing image is missing; reorganization canceled: {root/path}')
            if src==dest:continue
            existing=sources.setdefault(src,dest)
            if existing!=dest:
                raise ValueError(f'Source folder is shared by multiple episodes: {src}')
            groups[(kind,vid,src)]=dest
    moves=[]
    dest_claims={}
    for (_,_,src),dest in groups.items():
        job.check()
        if dest in dest_claims and dest_claims[dest]!=src:
            raise FileExistsError(f'Two existing folders would map to the same destination: {dest_claims[dest]} and {src} → {dest}')
        dest_claims[dest]=src
        if not (root/src).is_dir():raise FileNotFoundError(f'Existing folder is missing: {root/src}')
        if (root/dest).exists():
            raise FileExistsError(f'Destination folder already exists; files were not overwritten: {root/dest}')
        if not (root/dest.parent).is_dir():
            raise FileNotFoundError(f'Output parent folder not found: {root/dest.parent}')
        moves.append((src,dest))
    moved=[]
    try:
        for src,dest in moves:
            job.check()
            (root/src).rename(root/dest)
            moved.append((src,dest))
        job.check()
        with connect(root) as c:
            for (kind,vid,src),dest in groups.items():
                old,new=src.as_posix()+'/',dest.as_posix()+'/'
                column={'proxies':'proxy','captures':'png','crops':'path'}[kind]
                table='crops' if kind=='crops' else 'frames'
                c.execute(f'''UPDATE {table} SET {column}=? || substr({column},?)
                    WHERE video=? AND substr({column},1,?)=?''',
                    (new,len(old)+1,vid,len(old),old))
    except BaseException as failure:
        rollback=[]
        for src,dest in reversed(moved):
            try:(root/dest).rename(root/src)
            except OSError as exc:rollback.append(f'{dest} → {src}: {exc}')
        if rollback:
            raise RuntimeError('Reorganization failed and rollback was incomplete: '+str(failure)+'; '+'; '.join(rollback)) from failure
        raise
    job.log(f'Existing output folders reorganized: {len(moves)} folders. PNGs and selections were preserved.')
    return len(moves)

def rows(root, sql, args=()):
    with connect(root) as c:
        return [dict(r) for r in c.execute(sql, args)]

def fingerprint(path):
    s = Path(path).stat()
    return s.st_size, s.st_mtime_ns

def check_source(v):
    try:
        current = fingerprint(v['path'])
    except OSError as exc:
        raise FileNotFoundError(f"Source video is not reachable: {v['path']} ({exc}). "
                                'Reconnect the drive or restore the file; the project keeps its data.') from exc
    if current != (v['size'], v['mtime']):
        raise RuntimeError('Video changed after import. Create a new project for this video version: ' + v['path'])

def ensure_sdr(v):
    if v.get('color') in ('smpte2084', 'arib-std-b67'):
        raise RuntimeError('HDR/PQ/HLG source: tone mapping is unavailable; use an SDR source.')

class Cancelled(Exception):
    pass


class Job:
    def __init__(self, root, label, emit=lambda msg: None):
        self.root = Path(root)
        self.cancel = threading.Event()
        self.emit = emit
        self.lock = threading.Lock()
        self.procs = set()
        stamp = dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S_%f')
        self.log_path = self.root / 'logs' / f'{stamp}_{label}.log'
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_file = self.log_path.open('w', encoding='utf-8', buffering=1)
        self.log('Mulai ' + label)

    def log(self, msg):
        line = f'[{dt.datetime.now():%H:%M:%S}] {msg}'
        with self.lock:
            self.log_file.write(line + '\n')
        self.emit(line)

    def check(self):
        if self.cancel.is_set():
            raise Cancelled('Canceled by user; valid completed results were preserved.')

    def stop(self):
        # Worker polling performs terminate/kill; the GUI only sets an event.
        self.cancel.set()

    def close(self):
        self.log_file.close()

    def run(self, cmd, cwd=None, timeout=None, progress=False, abort_event=None, capture_stderr=False,
            progress_dir=None):
        """Files for stderr/stdout avoid a blocked/full PIPE; poll cancellation."""
        self.check()
        progress_path = None
        cmd = list(cmd)
        if progress:
            progress_path = Path(progress_dir or tempfile.gettempdir()) / ('afs_progress_' + uuid.uuid4().hex + '.txt')
            cmd[1:1] = ['-progress', str(progress_path), '-stats_period', '2']
        self.log('CMD ' + subprocess.list2cmdline([str(x) for x in cmd]))
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            p = subprocess.Popen([str(x) for x in cmd], cwd=cwd, stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=err, creationflags=flags)
            with self.lock:
                self.procs.add(p)
            started, pulse = time.monotonic(), time.monotonic()
            try:
                while p.poll() is None:
                    if self.cancel.wait(.15) or (abort_event and abort_event.is_set()) or (timeout and time.monotonic() - started > timeout):
                        p.terminate()
                        try:
                            p.wait(3)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            p.wait()
                        self.check()
                        if abort_event and abort_event.is_set():
                            raise RuntimeError('Another segment failed; FFmpeg was stopped.')
                        raise TimeoutError(f'Proses melewati batas {timeout} detik')
                    if time.monotonic() - pulse > 10:
                        detail = ''
                        if progress_path and progress_path.exists():
                            try:
                                with progress_path.open('rb') as pf:
                                    pf.seek(0, 2)
                                    pf.seek(max(0, pf.tell()-4096))
                                    values = dict(line.split('=',1) for line in pf.read().decode(errors='replace').splitlines() if '=' in line)
                                detail = f' | output frame {values.get("frame","?").strip()} | speed {values.get("speed","?").strip()}'
                            except OSError:
                                pass
                        self.log(f'Proses aktif {int(time.monotonic()-started)} detik: {Path(str(cmd[0])).name}' + detail)
                        pulse = time.monotonic()
                err.seek(0, 2)
                err.seek(max(0, err.tell() - 12000))
                tail = err.read().decode('utf-8', errors='replace')
                if tail.strip() and not capture_stderr:
                    self.log(tail.strip())
                if p.returncode:
                    raise RuntimeError(f'{Path(str(cmd[0])).name} exit {p.returncode}: {tail[-2500:]}')
                self.check()
                out.seek(0)
                return tail if capture_stderr else out.read()
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                with self.lock:
                    self.procs.discard(p)
                if progress_path:
                    progress_path.unlink(missing_ok=True)

@dataclass(frozen=True)
class Tools:
    ffmpeg: str = 'ffmpeg'
    ffprobe: str = 'ffprobe'
    mpv: str = 'mpv'

@dataclass(frozen=True)
class ProxyOptions:
    interval: int = 1
    divisor: int = 4
    quality: int = 70
    threads: int = 8
    workers: int = 1
    ram_mib: int = 16384

    def content(self):
        return json.dumps(dict(interval=self.interval, divisor=self.divisor,
                               quality=self.quality, pipeline='full-episode-ram-v8'), sort_keys=True)

@dataclass(frozen=True)
class CaptureOptions:
    engine: str = 'mpv'
    depth: int = 8
    compression: int = 9
    threads: int = min(64, os.cpu_count() or 8)
    workers: int = 1


def import_folder(job, folder, recursive, season, tools):
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError('Video folder not found.')
    found = []
    if recursive:
        for base, dirs, files in os.walk(folder):
            job.check()
            dirs.sort(key=natural_key)
            found.extend(Path(base) / f for f in files if Path(f).suffix.lower() in VIDEO_EXT)
    else:
        found = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT]
    found.sort(key=lambda p: natural_key(str(p)))
    added = 0
    failures = []
    for i, path in enumerate(found):
        job.check()
        path = path.resolve()
        if rows(job.root, 'SELECT id FROM videos WHERE path=?', (str(path),)):
            continue
        try:
            raw = job.run([tools.ffprobe, '-v', 'error', '-select_streams', 'v:0',
                           '-show_streams', '-show_format', '-of', 'json', path], timeout=60)
            info = json.loads(raw)
            s = info['streams'][0]
            if s.get('disposition', {}).get('attached_pic'):
                raise ValueError('First video stream is cover art. Remux or choose a source whose primary video is v:0.')
            gs, episode, confidence = guess_episode(path.name)
            size, mtime = fingerprint(path)
            with connect(job.root) as c:
                c.execute('''INSERT INTO videos(id,path,season,episode,guess,size,mtime,
                    width,height,pix_fmt,color,duration,stream) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (uuid.uuid4().hex[:12], str(path), gs or season.strip() or 'S01', episode,
                     confidence, size, mtime, s['width'], s['height'], s.get('pix_fmt', ''),
                     s.get('color_transfer', 'unknown'),
                     float(info.get('format', {}).get('duration', 0) or 0), s['index']))
            added += 1
            job.log(f'Import {i+1}/{len(found)}: {path.name} → {gs or season} E{episode or "?"} ({confidence})')
        except Cancelled:
            raise
        except Exception as e:
            failures.append((path.name, str(e)))
            logger().warning('AFS-IMP-001 Import failed for %s: %s', path, e)
            job.log(f'IMPORT FAILED: {path.name}: {e}')
    job.log(f'{added} new videos; {len(found)} videos found; {len(failures)} failed.')
    if failures:
        job.log('Failed files: ' + '; '.join(f'{n} ({r[:120]})' for n, r in failures))
        job.import_failures = failures
    return added


def valid_webp(path):
    try:
        with open(path, 'rb') as f:
            header = f.read(12)
        return (len(header) == 12 and header[:4] == b'RIFF' and header[8:] == b'WEBP'
                and int.from_bytes(header[4:8], 'little') + 8 == Path(path).stat().st_size)
    except OSError:
        return False


def png_header_data(h):
    if len(h) < 29 or h[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('Invalid PNG data.')
    return int.from_bytes(h[16:20], 'big'), int.from_bytes(h[20:24], 'big'), h[24]


def png_header(path):
    with open(path, 'rb') as f:
        return png_header_data(f.read(29))


def proxy_video(job, v, opts, tools):
    """Start reference-script FFmpeg segments with RAM-backed WebP output."""
    import proxy_stream
    if not (1 <= opts.threads <= 32 and opts.interval >= 1 and opts.divisor >= 1
            and 0 <= opts.quality <= 100 and 256 <= opts.ram_mib <= 65536):
        raise ValueError('Processes: 1–32; interval/divisor: at least 1; quality: 0–100; RAM: 256–65536 MiB.')
    check_source(v)
    ensure_sdr(v)
    old = json.loads(v['proxy_config']) if v['proxy_config'] else None
    if old and old['interval'] != opts.interval:
        raise ValueError('The sampling interval defines source frame indices and cannot change after proxy creation. Use a new project for another interval.')
    out=job.root/output_names(job.root)['proxies']/episode_folder(job.root,v,'proxies')
    cfg=opts.content()
    # Directory renames do not trigger an expensive re-encode of complete proxies.
    force=bool(old and {k:value for k,value in old.items() if k!='output'} != json.loads(cfg))
    if force:
        job.log('Proxy profile changed. Rebuilding images while preserving selections and captured PNGs.')
    if v['status'] in ('proxy completed','proxy selesai') and not force:
        existing=rows(job.root,'SELECT n,proxy FROM frames WHERE video=?',(v['id'],))
        if existing and all(valid_webp(job.root/r['proxy']) for r in existing):
            job.log(f'Skipping complete proxies: {len(existing)} images (source unchanged).')
            return len(existing)
    out.mkdir(parents=True,exist_ok=True)
    with connect(job.root) as c:
        c.execute("UPDATE videos SET status='proxy running' WHERE id=?",(v['id'],))
    count,_=proxy_stream.run(job,v,opts,tools,out,force)
    job.check()
    with connect(job.root) as c:
        c.execute("UPDATE videos SET status='proxy completed',proxy_config=? WHERE id=?",(cfg,v['id']))
    return count


def proxy_queue(job, videos, opts, tools):
    """One episode at a time; segment budget never multiplied by episode count."""
    errors=[]
    for v in videos:
        job.check()
        try:
            proxy_video(job,v,opts,tools)
        except Cancelled:
            with connect(job.root) as c:
                c.execute("UPDATE videos SET status='proxy canceled' WHERE id=?",(v['id'],))
            raise
        except Exception as e:
            errors.append(f'{Path(v["path"]).name}: {e}')
            job.log('Explicit failure: '+errors[-1])
            with connect(job.root) as c:
                c.execute("UPDATE videos SET status='proxy failed; see log' WHERE id=?",(v['id'],))
    if errors:
        raise RuntimeError('\n'.join(errors))
    return len(videos)


def bulk_labels(root, ids, season=None, episode=None, start=None, step=1, padding=2, prefix='', title=None):
    """Single transaction, ordered ids (visible table order) for numbered labels."""
    with connect(root) as c:
        for index,vid in enumerate(ids):
            if season is not None:
                c.execute('UPDATE videos SET season=? WHERE id=?',(season,vid))
            value = episode
            if start is not None:
                value = prefix + str(start+index*step).zfill(padding)
            if value is not None:
                c.execute('UPDATE videos SET episode=? WHERE id=?',(value,vid))
        if title is not None:
            c.execute("UPDATE meta SET value=? WHERE key='title'",(title,))


def selected_videos(root):
    return rows(root,'SELECT v.* FROM videos v WHERE EXISTS(SELECT 1 FROM frames f WHERE f.video=v.id AND f.selected=1)')

def parallel_videos(job, videos, fn, opts, tools):
    errors = []
    # Episode-level parallelism; no time-segment seeks or giant per-frame task list.
    with ThreadPoolExecutor(max_workers=opts.workers) as pool:
        futures = {pool.submit(fn, job, v, opts, tools): v for v in videos}
        for fut in as_completed(futures):
            v = futures[fut]
            try:
                fut.result()
            except Cancelled:
                job.stop()
            except Exception as e:
                errors.append(f'{Path(v["path"]).name}: {e}')
                job.log('GAGAL: ' + errors[-1])
                with connect(job.root) as c:
                    c.execute('UPDATE videos SET status=? WHERE id=?', ('failed; see log', v['id']))
    job.check()
    if errors:
        raise RuntimeError(f'{len(errors)} episodes failed; other episodes were processed.\n' + '\n'.join(errors)[:4000])
    return len(videos)


def selection_expression(nums):
    # Compact consecutive runs keep both expression evaluation and argv bounded.
    groups = []
    first = last = nums[0]
    for n in nums[1:] + [None]:
        if n is not None and n == last + 1:
            last = n
            continue
        groups.append(f'eq(n,{first})' if first == last else f'between(n,{first},{last})')
        first = last = n
    return '+'.join(groups)


def capture_video(job, v, opts, tools):
    check_source(v)
    ensure_sdr(v)
    if not v['episode'].strip():
        resolved = ensure_episode_labels(job.root, [v])
        v = dict(v)
        v['episode'] = resolved[0][1]
        job.log(f'Episode label assigned automatically: {resolved[0][0]} → {v["episode"]}')
    picked = rows(job.root, 'SELECT * FROM frames WHERE video=? AND selected=1 ORDER BY n', (v['id'],))
    pending = []
    for f in picked:
        job.check()
        if f['png'] and f['depth'] == opts.depth and f['engine'] == ('mpv-seek-v1' if opts.engine == 'mpv' else opts.engine):
            p = job.root / f['png']
            try:
                if png_header(p) == (v['width'], v['height'], opts.depth):
                    continue
            except (OSError, ValueError):
                pass
        pending.append(f)
    if not pending:
        job.log(f'No new captures: E{v["episode"]}')
        return 0
    if opts.engine not in ('mpv', 'ffmpeg'):
        raise ValueError('Capture engine must be mpv or FFmpeg.')
    if opts.engine == 'mpv' and not shutil.which(tools.mpv):
        raise RuntimeError('mpv not found. Set the mpv.exe path on the Settings tab or choose FFmpeg on the Capture tab.')
    if opts.depth not in (8,16) or not 1 <= opts.threads <= 64 or not 0 <= opts.compression <= 9:
        raise ValueError('Capture: depth 8/16; parallel processes 1–64; PNG compression 0–9.')
    title = rows(job.root, "SELECT value FROM meta WHERE key='title'")[0]['value']
    if opts.engine == 'mpv':
        import capture_seek
        return capture_seek.run(job,v,pending,opts,tools,title)
    # 500 targets per pass also stays below Windows 32767-character command line limit.
    # Most episode selections fit one pass. Document decode repetition for >500.
    for offset in range(0, len(pending), 500):
        job.check()
        chunk = pending[offset:offset+500]
        nums = [f['n'] for f in chunk]
        expr = selection_expression(nums)
        fmt = 'rgb24' if opts.depth == 8 else 'rgb48be'
        graph = f"trim=end_frame={nums[-1]+1},select='{expr}',format={fmt}"
        with tempfile.TemporaryDirectory(dir=job.root / 'temp', prefix='capture_') as td:
            td = Path(td)
            cmd = [tools.ffmpeg, '-hide_banner', '-loglevel', 'warning', '-nostdin', '-y',
                   '-threads', str(opts.threads), '-noautorotate', '-i', v['path'],
                   '-map', f'0:{v["stream"]}', '-an', '-sn', '-dn', '-map_metadata', '-1',
                   '-filter_threads', str(opts.threads), '-vf', graph, '-fps_mode', 'passthrough',
                   '-c:v', 'png', '-pix_fmt', fmt, '-compression_level', str(opts.compression),
                   '-threads', str(opts.threads), '-frames:v', str(len(nums)),
                   '-start_number', '1', td / '%08d.png']
            job.log(f'Capture {opts.engine} {v["season"]} E{v["episode"]}: {len(nums)} frame, {opts.depth}-bit')
            job.run(cmd, progress=opts.engine == 'ffmpeg')
            files = sorted(td.glob('*.png'), key=lambda p: natural_key(p.name))
            if len(files) != len(nums):
                raise RuntimeError(f'Capture count mismatch ({len(files)}/{len(nums)}); the batch was not saved.')
            for p in files:
                if png_header(p) != (v['width'], v['height'], opts.depth):
                    raise RuntimeError('Output dimensions or bit depth do not match. The batch was not saved.')
            destdir = job.root / output_names(job.root)['captures'] / episode_folder(job.root,v,'captures')
            destdir.mkdir(parents=True, exist_ok=True)
            with connect(job.root) as c:
                for f, p in zip(chunk, files):
                    name = f'{safe_name(title)}_{safe_name(v["season"])}_E{safe_name(v["episode"])}_{v["id"]}_f{f["n"]:08}_{opts.depth}b_{opts.engine}.png'
                    dest = destdir / name
                    os.replace(p, dest)
                    c.execute('UPDATE frames SET png=?,depth=?,engine=? WHERE video=? AND n=?',
                              (dest.relative_to(job.root).as_posix(), opts.depth, opts.engine, v['id'], f['n']))
            job.log(f'Saved {min(offset+500,len(pending))}/{len(pending)} PNGs: E{v["episode"]}')
    return len(pending)


def set_selected(root, keys, value):
    with connect(root) as c:
        c.executemany('UPDATE frames SET selected=? WHERE video=? AND n=?',
                      [(int(value), v, n) for v, n in keys])


def import_selection(job, vid, folder, offset=0):
    """Legacy numeric filenames are explicitly assumed to mean source frame n."""
    values = set()
    for p in Path(folder).iterdir():
        job.check()
        if p.is_file() and p.suffix.lower() in ('.webp', '.png', '.jpg', '.jpeg') and p.stem.isdigit():
            values.add(int(p.stem) + offset)
    hit = 0
    with connect(job.root) as c:
        for n in sorted(values):
            hit += c.execute('UPDATE frames SET selected=1 WHERE video=? AND n=?', (vid, n)).rowcount
    job.log(f'Legacy selection: matched {hit}; unmatched {len(values)-hit}.')
    return hit


def export_manifest(job):
    import csv
    dest = job.root / 'selection_manifest.csv'
    part = dest.with_suffix('.csv.tmp')
    with connect(job.root) as c, part.open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['video_id','source','season','episode','source_frame_zero_based','display_frame_zero_based','proxy','selected','png','depth','engine'])
        for r in c.execute('''SELECT v.id,v.path,v.season,v.episode,f.n,f.n+v.frame_offset,f.proxy,f.selected,f.png,f.depth,f.engine
            FROM frames f JOIN videos v ON v.id=f.video WHERE f.selected=1 OR f.png IS NOT NULL ORDER BY v.path,f.n'''):
            job.check()
            w.writerow(tuple(r))
    os.replace(part, dest)
    return str(dest)


def snapped_box(anchor, point, width, height, snap=4, aspect=None):
    """Exact rational aspect + multiple-of-snap sizes, clamped in original pixels."""
    ax = max(0, min(width, round(anchor[0])))
    ay = max(0, min(height, round(anchor[1])))
    dx, dy = point[0] - ax, point[1] - ay
    sx, sy = (1 if dx >= 0 else -1), (1 if dy >= 0 else -1)
    mw, mh = (width-ax if sx > 0 else ax), (height-ay if sy > 0 else ay)
    if point[0] >= width or point[0] <= 0:
        mw = width
    if point[1] >= height or point[1] <= 0:
        mh = height
    if aspect:
        aw, ah = aspect
        gcd = math.gcd(aw, ah)
        aw, ah = aw // gcd, ah // gcd
        # Both dimensions must be divisible by snap without distorting the ratio.
        unit = math.lcm(snap // math.gcd(aw, snap), snap // math.gcd(ah, snap))
        bw, bh = aw * unit, ah * unit
        k = min(max(abs(dx)/bw, abs(dy)/bh), mw/bw, mh/bh)
        w, h = math.floor(k) * bw, math.floor(k) * bh
    else:
        w = min(round(abs(dx)/snap), mw//snap) * snap
        h = min(round(abs(dy)/snap), mh//snap) * snap
    x, y = ax + sx*w, ay + sy*h
    left,top,right,bottom = int(min(ax,x)),int(min(ay,y)),int(max(ax,x)),int(max(ay,y))
    # Snap controls size; if the pointer reaches an image edge, translate the
    # snapped rectangle the last few pixels so its border can meet that edge.
    if w and point[0]>=width:
        left,right=width-w,width
    elif w and point[0]<=0:
        left,right=0,w
    else:
        left,right=max(0,min(left,width-w)),max(0,min(left,width-w))+w
    if h and point[1]>=height:
        top,bottom=height-h,height
    elif h and point[1]<=0:
        top,bottom=0,h
    else:
        top,bottom=max(0,min(top,height-h)),max(0,min(top,height-h))+h
    return left,top,right,bottom

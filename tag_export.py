"""Export captured PNGs (and their crops) into per-character folders (Qt-free).

* Default app behaviour is untouched: nothing here moves or renames project files.
* Solo frame  -> <dest>/<Character>/
* Multi-character frame -> <dest>/_multi/<A + B>/   (one location per image, no duplicates)
* Untagged images are not exported; they stay in their episode/project folders.
"""
from __future__ import annotations
import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

import core
import tagging
from app_logging import OpResult, logger

MANIFEST = '_export_manifest.json'
MAX_COMBO_NAMES = 4
MAX_COMBO_LEN = 80
WIN_PATH_LIMIT = 259


def default_destination(root):
    return Path(root) / 'by_character'


def combo_folder(chars):
    """chars: character dicts of one image, any order -> (relative folder, combo key)."""
    chars = sorted(chars, key=lambda c: (c['sort_order'], c['id']))
    key = '+'.join(c['id'] for c in chars)
    if len(chars) == 1:
        return chars[0]['slug'], key
    label = ' + '.join(c['slug'] for c in chars)
    if len(chars) > MAX_COMBO_NAMES or len(label) > MAX_COMBO_LEN:
        label = 'combo-' + hashlib.sha1(key.encode()).hexdigest()[:8]
    return f'_multi/{label}', key


def _forbidden(root, dest):
    dest = Path(dest).resolve()
    names = set(core.output_names(root).values()) | {'proxies', 'captures', 'crops', 'logs', 'temp'}
    for n in names:
        base = (Path(root) / n).resolve()
        if dest == base or base in dest.parents:
            return n
    if dest == Path(root).resolve():
        return 'project folder'
    return None


def plan_export(root, dest, video_ids=None, include_crops=True, copy_each=False):
    """Pure read-only planning (also used for the dry-run preview)."""
    root = Path(root)
    chars = {c['id']: c for c in tagging.list_characters(root, True)}
    frame_tags = tagging.all_frame_tags(root)
    items, stats = [], dict(untagged=0, no_png=0, frames=0, crops=0)
    want = set(video_ids) if video_ids else None
    for f in core.rows(root, 'SELECT video,n,png FROM frames WHERE png IS NOT NULL ORDER BY video,n'):
        if want and f['video'] not in want:
            continue
        ids = frame_tags.get((f['video'], f['n']), ())
        if not ids:
            stats['untagged'] += 1
            continue
        items.append(dict(src=f['png'], video=f['video'], n=f['n'], crop=None, ids=ids))
        stats['frames'] += 1
    if include_crops:
        crops = core.rows(root, 'SELECT id,video,n,path FROM crops ORDER BY video,n,created,id')
        state = tagging.crop_tag_state(root, [c['id'] for c in crops]) if crops else {}
        for c in crops:
            if want and c['video'] not in want:
                continue
            ids = state[c['id']][1]
            if not ids:
                stats['untagged'] += 1
                continue
            items.append(dict(src=c['path'], video=c['video'], n=c['n'], crop=c['id'], ids=ids))
            stats['crops'] += 1
    out = []
    dest = Path(dest)
    for it in items:
        folders = []
        if len(it['ids']) == 1 or not copy_each:
            folders.append(combo_folder([chars[i] for i in it['ids']]))
        else:
            folders += [combo_folder([chars[i]]) for i in it['ids']]
        for folder, key in folders:
            out.append(dict(it, folder=folder, key=key, dest=(dest / folder / Path(it['src']).name)))
    return dict(items=out, stats=stats, dest=dest)


def summarize(plan):
    per = {}
    for it in plan['items']:
        per[it['folder']] = per.get(it['folder'], 0) + 1
    s = plan['stats']
    lines = [f"{len(plan['items'])} file ke {len(per)} folder • {s['frames']} PNG, {s['crops']} crop • "
             f"{s['untagged']} belum di-tag (tetap di lokasi asli)"]
    lines += [f'  {n:>6}  {folder}' for folder, n in sorted(per.items())]
    return '\n'.join(lines)


def _same(path, size, mtime_ns):
    try:
        st = Path(path).stat()
    except OSError as exc:
        logger().debug('AFS-EXP-006 stat failed for %s: %s', path, exc)
        return False
    return st.st_size == size and st.st_mtime_ns == mtime_ns


def run_export(job, root, plan, action='copy', prune=True, run_id=None):
    root, dest = Path(root), Path(plan['dest'])
    result = OpResult()
    bad = _forbidden(root, dest)
    if bad:
        raise ValueError(f'Destination cannot be inside {bad}; choose another folder (default: by_character).')
    items = plan['items']
    if os.name == 'nt':
        longest = max((len(str(i['dest'])) for i in items), default=0)
        if longest > WIN_PATH_LIMIT:
            raise ValueError(f'A destination path would be {longest} characters (limit {WIN_PATH_LIMIT}). Choose a shorter destination folder.')
    need = sum((root / i['src']).stat().st_size for i in items if (root / i['src']).exists())
    dest.mkdir(parents=True, exist_ok=True)
    if action == 'copy' and shutil.disk_usage(dest).free < need * 1.02 + 64 * 1024 * 1024:
        raise OSError(f'Not enough free disk space for about {need/2**20:.0f} MiB of copies.')
    run_id = run_id or uuid.uuid4().hex[:10]
    now = datetime.now().isoformat(timespec='seconds')
    with core.connect(root) as c:
        known = {r['dest']: dict(r) for r in c.execute('SELECT * FROM export_files')}
    records, wanted, readme = [], set(), {}
    for i, it in enumerate(items):
        job.check()
        src, out = root / it['src'], it['dest']
        wanted.add(out.as_posix())
        label = f"{it['video']}:{it['n']} {Path(it['src']).name}"
        try:
            size, mtime = src.stat().st_size, src.stat().st_mtime_ns
            core.png_header(src)
        except (OSError, ValueError) as exc:
            result.fail(label, f'source unreadable: {exc}', 'AFS-EXP-001')
            continue
        prev = known.get(out.as_posix())
        if out.exists():
            if prev and prev['combo_key'] == it['key'] and out.stat().st_size == size:
                result.skipped += 1
                records.append((out.as_posix(), run_id, it['video'], it['n'], it['crop'], it['key'], size, out.stat().st_mtime_ns, now))
                continue
            if not prev:
                result.fail(label, f'{out} already exists and was not created by this app; left untouched', 'AFS-EXP-002')
                continue
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + '.part')
        try:
            if action == 'hardlink':
                try:
                    if out.exists():
                        out.unlink()
                    os.link(src, out)
                except OSError as exc:
                    result.warn(f'Hardlink failed ({exc}); copied instead: {out.name}')
                    shutil.copyfile(src, part)
                    os.replace(part, out)
            else:
                shutil.copyfile(src, part)
                if part.stat().st_size != size:
                    raise OSError('size mismatch after copy')
                os.replace(part, out)
            result.ok += 1
            records.append((out.as_posix(), run_id, it['video'], it['n'], it['crop'], it['key'], size, out.stat().st_mtime_ns, now))
            if '/' in it['folder'] and it['folder'].split('/')[-1].startswith('combo-'):
                readme[out.parent] = it['key']
        except OSError as exc:
            result.fail(label, f'could not write {out}: {exc}', 'AFS-EXP-003')
            try:
                part.unlink(missing_ok=True)
            except OSError as clean:
                logger().warning('AFS-EXP-004 Could not remove %s: %s', part, clean)
        if (i + 1) % 200 == 0:
            job.log(f'Export {i+1}/{len(items)}')
    chars = {c['id']: c for c in tagging.list_characters(root, True)}
    for folder, key in readme.items():
        names = ', '.join(chars[k]['name'] for k in key.split('+') if k in chars)
        (folder / 'README.txt').write_text('Characters in this folder: ' + names + '\n', encoding='utf-8')
    removed = 0
    if prune:
        for path, rec in known.items():
            if path in wanted or Path(path).parent != dest and dest not in Path(path).parents:
                continue
            p = Path(path)
            if p.exists():
                if _same(p, rec['size'], rec['mtime_ns']):
                    try:
                        p.unlink()
                        removed += 1
                    except OSError as exc:
                        result.warn(f'Stale copy could not be removed: {p}: {exc}')
                        continue
                else:
                    result.warn(f'Stale copy was modified after export; kept: {p}')
                    continue
            with core.connect(root) as c:
                c.execute('DELETE FROM export_files WHERE dest=?', (path,))
        for d in sorted({Path(p).parent for p in known if Path(p).parent != dest}, key=lambda x: -len(str(x))):
            try:
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
            except OSError as exc:
                logger().debug('AFS-EXP-005 Could not remove empty folder %s: %s', d, exc)
    with core.connect(root) as c:
        c.executemany('INSERT OR REPLACE INTO export_files VALUES(?,?,?,?,?,?,?,?,?)', records)
    manifest = dict(format='anime-frame-studio/export/v1', exported_at=now, run_id=run_id, action=action,
                    files=[dict(path=r[0], video=r[2], frame=r[3], crop=r[4]) for r in records],
                    characters={c['id']: c['name'] for c in chars.values()})
    tmp = dest / (MANIFEST + '.tmp')
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, dest / MANIFEST)
    if removed:
        result.notes.append(f'{removed} salinan lama (dibuat aplikasi) dibersihkan karena tag berubah.')
    result.notes.append(f'Tujuan: {dest}')
    job.log(result.summary())
    return result

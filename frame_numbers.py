"""Stable source indices and adjustable, zero-based displayed frame numbers.

A frame's SQLite key, proxy path and captured PNG always use its source index.
The per-video offset changes only displayed and exchanged numbers.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import tempfile

MAX_FRAME = 999_999_999
FORMAT = 'anime-frame-studio/frame-selection/v1'


def display(source, offset):
    return source + offset


def shift(root, video_ids, delta):
    import core
    if not isinstance(delta, int) or isinstance(delta, bool) or not delta:
        raise ValueError('Enter a nonzero integer shift.')
    ids = list(dict.fromkeys(video_ids))
    if not ids:
        raise ValueError('Select at least one episode.')
    with core.connect(root) as db:
        found = {v['id']: v for v in db.execute('SELECT id,frame_offset FROM videos WHERE id IN (%s)' % ','.join('?' * len(ids)), ids)}
        if len(found) != len(ids):
            raise ValueError('One or more episodes no longer exist.')
        for vid in ids:
            offset = found[vid]['frame_offset'] + delta
            bounds = db.execute('SELECT MIN(n),MAX(n) FROM frames WHERE video=?', (vid,)).fetchone()
            if (bounds[0] is not None and (bounds[0] + offset < 0 or bounds[1] + offset > MAX_FRAME)) or not 0 <= offset <= MAX_FRAME:
                raise ValueError(f'Shift would produce an out-of-range frame number for episode {vid}. No offsets were changed.')
        db.executemany('UPDATE videos SET frame_offset=frame_offset+? WHERE id=?', [(delta, vid) for vid in ids])
    return len(ids)


def _episodes(db):
    return list(db.execute('SELECT id,season,episode,path,frame_offset FROM videos ORDER BY season,episode,id'))


def export_data(root, target, video_ids=None):
    import core
    target = Path(target)
    if target.suffix.lower() not in ('.json', '.txt'):
        raise ValueError('Choose a .json or .txt destination.')
    with core.connect(root) as db:
        episodes = _episodes(db)
        if video_ids is not None:
            ids = set(video_ids)
            if ids - {v['id'] for v in episodes}:
                raise ValueError('One or more episodes no longer exist.')
            episodes = [v for v in episodes if v['id'] in ids]
        records = []
        for v in episodes:
            nums = [r[0] + v['frame_offset'] for r in db.execute('SELECT n FROM frames WHERE video=? AND selected=1 ORDER BY n', (v['id'],))]
            records.append(dict(video_id=v['id'], season=v['season'], episode=v['episode'], source_name=Path(v['path']).name, offset=v['frame_offset'], frames=nums))
    if target.suffix.lower() == '.json':
        payload = json.dumps({'format': FORMAT, 'index_base': 0, 'episodes': records}, ensure_ascii=False, indent=2) + '\n'
    else:
        payload = '# Anime Frame Studio selection v1; displayed frame numbers, zero-based\n# [Season|Episode|video_id] followed by one number per line; empty sections are valid\n'
        for rec in records:
            payload += f'\n[{rec["season"]}|{rec["episode"]}|{rec["video_id"]}]\n'
            payload += ''.join(f'{n}\n' for n in rec['frames'])
    target.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=target.parent, prefix='.frames-', suffix='.tmp', encoding='utf-8', newline='\n', delete=False) as out:
            name = out.name
            out.write(payload)
            out.flush(); os.fsync(out.fileno())
        os.replace(name, target)
    finally:
        if name and os.path.exists(name): os.unlink(name)
    return len(records), sum(len(r['frames']) for r in records)


def parse_file(path):
    path = Path(path)
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError('The import file exceeds 32 MiB.')
    content = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower() == '.json':
        data = json.loads(content)
        if not isinstance(data, dict) or data.get('format') != FORMAT or data.get('index_base') != 0 or not isinstance(data.get('episodes'), list):
            raise ValueError('Unsupported JSON schema or frame index base. Expected Anime Frame Studio selection v1, zero-based.')
        return data['episodes']
    if path.suffix.lower() != '.txt':
        raise ValueError('Only .json and .txt selection files are supported.')
    records = []; current = None
    for lineno, raw in enumerate(content.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'): continue
        if line.startswith('[') and line.endswith(']'):
            parts = line[1:-1].split('|')
            if len(parts) != 3 or not all(parts): raise ValueError(f'Invalid episode header on line {lineno}.')
            current = dict(season=parts[0], episode=parts[1], video_id=parts[2], frames=[])
            records.append(current)
        elif current is None or not re.fullmatch(r'[0-9]+', line):
            raise ValueError(f'Invalid frame number on line {lineno}; use one nonnegative integer per line.')
        else:
            current['frames'].append(int(line))
    if not records: raise ValueError('No episode sections found.')
    return records


def import_data(root, path, mode='add'):
    """Validate every episode and frame before committing any selection changes."""
    import core
    if mode not in ('add', 'replace'): raise ValueError('Invalid import mode.')
    records = parse_file(path)
    if not records: raise ValueError('No episode records found.')
    with core.connect(root) as db:
        videos = {v['id']: v for v in _episodes(db)}
        by_label = {}
        for v in videos.values(): by_label.setdefault((v['season'], v['episode']), []).append(v)
        prepared = []; seen = set(); total = 0
        for rec in records:
            if not isinstance(rec, dict) or not isinstance(rec.get('frames'), list): raise ValueError('Invalid episode record or frame list.')
            vid = rec.get('video_id')
            v = videos.get(vid) if isinstance(vid, str) else None
            if v is None:
                candidates = by_label.get((rec.get('season'), rec.get('episode')), [])
                if len(candidates) != 1: raise ValueError(f'Cannot uniquely match episode {rec.get("season")!r} {rec.get("episode")!r}. No changes were saved.')
                v = candidates[0]
            elif (v['season'], v['episode']) != (rec.get('season'), rec.get('episode')):
                raise ValueError(f'Episode label mismatch for {vid}. No changes were saved.')
            if v['id'] in seen: raise ValueError(f'Duplicate episode section: {v["id"]}.')
            seen.add(v['id'])
            nums = rec['frames']
            if len(nums) != len(set(n for n in nums if type(n) is int)):
                raise ValueError(f'Duplicate frame number in episode {v["episode"]}.')
            source = []
            for n in nums:
                if type(n) is not int or n < 0 or n > MAX_FRAME:
                    raise ValueError(f'Invalid frame number {n!r} in episode {v["episode"]}.')
                s = n - v['frame_offset']
                if s < 0: raise ValueError(f'Frame {n} predates the source in episode {v["episode"]}.')
                source.append(s)
            existing = set()
            for start in range(0, len(source), 800):
                chunk = source[start:start+800]
                if chunk:
                    existing.update(row[0] for row in db.execute('SELECT n FROM frames WHERE video=? AND n IN (%s)' % ','.join('?' * len(chunk)), [v['id'], *chunk]))
            if len(existing) != len(source):
                missing = sorted(set(source) - existing)
                raise ValueError(f'{len(missing)} frame(s) have no proxy in episode {v["episode"]}; first missing displayed number: {missing[0]+v["frame_offset"]}. No changes were saved.')
            prepared.append((v['id'], source)); total += len(source)
        for vid, source in prepared:
            if mode == 'replace': db.execute('UPDATE frames SET selected=0 WHERE video=?', (vid,))
            db.executemany('UPDATE frames SET selected=1 WHERE video=? AND n=?', ((vid, n) for n in source))
    return len(prepared), total

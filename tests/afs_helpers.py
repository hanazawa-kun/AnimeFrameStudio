"""Shared fixtures for Qt-free logic tests (no ffmpeg, no mpv)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core


def fake_png(path, w=64, h=36, depth=8, extra=b''):
    path.parent.mkdir(parents=True, exist_ok=True)
    head = b'\x89PNG\r\n\x1a\n' + (13).to_bytes(4, 'big') + b'IHDR' + w.to_bytes(4, 'big') + h.to_bytes(4, 'big') + bytes([depth, 2, 0, 0, 0])
    path.write_bytes(head + b'\0' * 40 + extra)


def make_project(tmp_path, frames=6, captured=(0, 1, 2, 3)):
    root = core.init_project(tmp_path / 'proj', 'Hyouka')
    src = tmp_path / 'videos'
    src.mkdir()
    video = src / '01.mkv'
    video.write_bytes(b'x' * 10)
    with core.connect(root) as c:
        c.execute('INSERT INTO videos(id,path,season,episode,size,mtime) VALUES(?,?,?,?,?,?)', ('vid1', str(video), 'S01', '01', 10, 1))
        for n in range(frames):
            png = None
            if n in captured:
                png = f'captures/Hyouka - S01 - E01/Hyouka_S01_E01_vid1_f{n:08}.png'
                fake_png(root / png, extra=bytes([n]))
            c.execute('INSERT INTO frames(video,n,proxy,png,depth,selected) VALUES(?,?,?,?,?,1)', ('vid1', n, f'proxies/vid1/p{n}.webp', png, 8 if png else None))
    return root


def add_crop(root, n, name=None, cid=None):
    cid = cid or f'crop{n}'
    rel = f'crops/Hyouka - S01 - E01/{name or f"c{n}"}_cropped.png'
    fake_png(root / rel, 32, 18, extra=bytes([n, 9]))
    with core.connect(root) as c:
        c.execute('INSERT INTO crops VALUES(?,?,?,?,?,?)', (cid, 'vid1', n, rel, '[0,0,32,18]', 'now'))
    return cid, rel

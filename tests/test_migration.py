import sqlite3
import pytest
import core
from afs_helpers import make_project

V1_SCHEMA = '''
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE videos(id TEXT PRIMARY KEY,path TEXT UNIQUE NOT NULL,season TEXT,episode TEXT,guess TEXT,size INTEGER,mtime INTEGER,width INTEGER,height INTEGER,pix_fmt TEXT,color TEXT,duration REAL,stream INTEGER,proxy_config TEXT,status TEXT DEFAULT 'new',frame_offset INTEGER NOT NULL DEFAULT 0);
CREATE TABLE frames(video TEXT NOT NULL,n INTEGER NOT NULL,proxy TEXT NOT NULL,selected INTEGER NOT NULL DEFAULT 0,png TEXT,depth INTEGER,engine TEXT,PRIMARY KEY(video,n),FOREIGN KEY(video) REFERENCES videos(id));
CREATE TABLE crops(id TEXT PRIMARY KEY,video TEXT,n INTEGER,path TEXT,box TEXT,created TEXT);
INSERT INTO meta VALUES('schema','1');INSERT INTO meta VALUES('title','Old');
INSERT INTO videos(id,path,season,episode,size,mtime) VALUES('v','/x/01.mkv','S01','01',1,1);
INSERT INTO frames(video,n,proxy,selected) VALUES('v',0,'p.webp',1);
'''


def old_project(tmp_path):
    root = tmp_path / 'old'; root.mkdir()
    con = sqlite3.connect(str(root / 'project.sqlite3')); con.executescript(V1_SCHEMA); con.commit(); con.close()
    return root


def test_v1_to_v2_keeps_data_and_makes_backup(tmp_path):
    root = old_project(tmp_path)
    core.init_project(root)
    assert core.rows(root, "SELECT value FROM meta WHERE key='schema'")[0]['value'] == '2'
    assert core.rows(root, 'SELECT selected FROM frames')[0]['selected'] == 1
    assert core.rows(root, 'SELECT COUNT(*) c FROM characters')[0]['c'] == 0
    backups = list(root.glob('project.sqlite3.bak-v1-*'))
    assert len(backups) == 1
    old = sqlite3.connect(str(backups[0]))
    assert old.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0] == '1'
    old.close()
    core.init_project(root)                       # reopening v2 must not create another backup
    assert len(list(root.glob('project.sqlite3.bak-v1-*'))) == 1


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    root = old_project(tmp_path)
    monkeypatch.setattr(core, 'SCHEMA', core.SCHEMA + ';CREATE TABLE broken(')
    with pytest.raises(sqlite3.Error):
        core.init_project(root)
    con = sqlite3.connect(str(root / 'project.sqlite3'))
    assert con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0] == '1'
    assert not con.execute("SELECT name FROM sqlite_master WHERE name='characters'").fetchone()
    con.close()


def test_newer_schema_and_corruption_rejected(tmp_path):
    root = make_project(tmp_path)
    with core.connect(root) as c:
        c.execute("UPDATE meta SET value='9' WHERE key='schema'")
    with pytest.raises(RuntimeError, match='newer'):
        core.init_project(root)
    bad = tmp_path / 'bad'; bad.mkdir()
    (bad / 'project.sqlite3').write_bytes(b'SQLite format 3\0' + b'\xff' * 4000)
    with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
        core.init_project(bad)


def test_backup_rotation(tmp_path):
    root = make_project(tmp_path)
    import time
    for _ in range(5):
        core.backup_database(root, 'v1'); time.sleep(1.05)
    assert len(list(root.glob('project.sqlite3.bak-v1-*'))) == core.MAX_BACKUPS

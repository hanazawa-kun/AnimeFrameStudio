import json
from pathlib import Path
import tempfile
import unittest
import core
import frame_numbers as fn

class FrameNumbersTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.root=core.init_project(Path(self.temp.name)/'project')
        with core.connect(self.root) as db:
            for vid, ep in [('a','01'),('b','02')]:
                db.execute('INSERT INTO videos(id,path,season,episode) VALUES(?,?,?,?)',(vid,str(self.root/(vid+'.mkv')),'S01',ep))
                db.executemany('INSERT INTO frames(video,n,proxy,selected) VALUES(?,?,?,?)',((vid,n,f'{n}.webp',int(n==0)) for n in (0,10,20)))
    def tearDown(self):self.temp.cleanup()
    def selected(self,vid):
        with core.connect(self.root) as db:return [r[0] for r in db.execute('SELECT n FROM frames WHERE video=? AND selected=1 ORDER BY n',(vid,))]
    def test_shift_json_roundtrip(self):
        fn.shift(self.root,['a'],10)
        p=Path(self.temp.name)/'frames.json';self.assertEqual(fn.export_data(self.root,p),(2,2))
        self.assertEqual(json.loads(p.read_text())['episodes'][0]['frames'],[10])
        with core.connect(self.root) as db:db.execute('UPDATE frames SET selected=0')
        self.assertEqual(fn.import_data(self.root,p,'replace'),(2,2))
        self.assertEqual(self.selected('a'),[0]);fn.shift(self.root,['a'],-10)
    def test_txt_empty_episode_and_replace(self):
        with core.connect(self.root) as db:db.execute("UPDATE frames SET selected=0 WHERE video='b'")
        p=Path(self.temp.name)/'frames.txt';fn.export_data(self.root,p)
        with core.connect(self.root) as db:db.execute("UPDATE frames SET selected=1 WHERE video='b'")
        fn.import_data(self.root,p,'replace');self.assertEqual(self.selected('b'),[])
    def test_failed_import_and_shift_are_atomic(self):
        p=Path(self.temp.name)/'bad.json';fn.export_data(self.root,p)
        d=json.loads(p.read_text());d['episodes'][0]['frames']=[10];d['episodes'][1]['frames']=[999];p.write_text(json.dumps(d))
        with self.assertRaisesRegex(ValueError,'no proxy'):fn.import_data(self.root,p,'replace')
        self.assertEqual(self.selected('a'),[0])
        with self.assertRaisesRegex(ValueError,'out-of-range'):fn.shift(self.root,['a','b'],-1)
        with core.connect(self.root) as db:self.assertEqual([r[0] for r in db.execute('SELECT frame_offset FROM videos ORDER BY id')],[0,0])
    def test_label_mismatch(self):
        p=Path(self.temp.name)/'bad.json';fn.export_data(self.root,p)
        d=json.loads(p.read_text());d['episodes'][0]['episode']='99';p.write_text(json.dumps(d))
        with self.assertRaisesRegex(ValueError,'mismatch'):fn.import_data(self.root,p)
    def test_migration(self):
        import sqlite3
        root=Path(self.temp.name)/'old';root.mkdir()
        with sqlite3.connect(root/'project.sqlite3') as db:db.execute('CREATE TABLE videos(id TEXT PRIMARY KEY,path TEXT,season TEXT,episode TEXT)')
        core.init_project(root)
        with core.connect(root) as db:self.assertIn('frame_offset',[r[1] for r in db.execute('PRAGMA table_info(videos)')])

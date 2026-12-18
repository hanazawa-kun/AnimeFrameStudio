"""From the repository root, run python -m unittest discover -s tests -p test_ram_capture.py -v."""
import concurrent.futures
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest.mock import patch
import core
import capture_seek
import proxy_stream
import ram_episode

class Pipelines(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.base=Path(self.temp.name)
        self.root=core.init_project(self.base/'project','Anime');self.logs=[]
        self.job=core.Job(self.root,'test',self.logs.append)
        self.source=self.base/'media';self.source.mkdir();self.path=self.source/'Anime - 01.mkv'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i',
            'testsrc2=size=192x108:rate=24:duration=2','-c:v','ffv1','-pix_fmt','yuv420p10le',str(self.path)],check=True)
        core.import_folder(self.job,self.source,False,'S01',core.Tools())
        self.video=core.rows(self.root,'SELECT * FROM videos')[0]
    def tearDown(self):
        self.job.close();self.temp.cleanup()
    def test_shared_ram_ranges_survive_source_removal(self):
        original=self.path.read_bytes()
        with ram_episode.stage_episode(self.job,self.path,256*1024*1024) as (url,size):
            self.path.unlink()
            def fetch(pair):
                a,b=pair
                with urllib.request.urlopen(urllib.request.Request(url,headers={'Range':f'bytes={a}-{b}'}),timeout=5) as r:
                    self.assertEqual(r.status,206);self.assertEqual(r.read(),original[a:b+1])
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(fetch,[(0,31),(100,1000),(500,1600),(size-32,size-1)]))
            with urllib.request.urlopen(url) as r:self.assertEqual(r.read(),original)
            with urllib.request.urlopen(urllib.request.Request(url,headers={'Range':'bytes=-17'})) as r:
                self.assertEqual(r.read(),original[-17:])
    def test_proxy_deferred_publication_and_resume(self):
        publish=proxy_stream._publish_webp
        def observe(data,dest):
            self.assertTrue(any('Episode decoding finished.' in x for x in self.logs))
            return publish(data,dest)
        opts=core.ProxyOptions(threads=4,ram_mib=256)
        with patch.object(proxy_stream,'_publish_webp',side_effect=observe):
            self.assertEqual(core.proxy_video(self.job,self.video,opts,core.Tools()),48)
        frames=core.rows(self.root,'SELECT * FROM frames ORDER BY n')
        self.assertEqual([f['n'] for f in frames],list(range(48)))
        self.assertTrue(all(core.valid_webp(self.root/f['proxy']) for f in frames))
        updated=core.rows(self.root,'SELECT * FROM videos')[0]
        self.assertEqual(core.proxy_video(self.job,updated,opts,core.Tools()),48)
        self.assertTrue(any('Skipping complete proxies' in x for x in self.logs))
        core.set_selected(self.root,[(self.video['id'],n) for n in (0,7,47)],True)
        self.assertEqual(core.capture_video(self.job,updated,core.CaptureOptions(engine='ffmpeg',threads=2),core.Tools()),3)
    def test_ram_overflow_and_cancellation(self):
        budget=proxy_stream.RamBudget(10,self.job,threading.Event());budget.reserve(10)
        with self.assertRaises(MemoryError):budget.reserve(1)
        with self.assertRaises(MemoryError):
            with ram_episode.stage_episode(self.job,self.path,10):pass
        self.job.stop()
        with self.assertRaises(core.Cancelled):
            with ram_episode.stage_episode(self.job,self.path,256*1024*1024):pass
    def test_reference_mpv_command(self):
        self.assertEqual(capture_seek.command('mpv','episode.mkv',4362,24000/1001,8,9,'target'),
            ['mpv','episode.mkv','--no-config','--no-audio','--sub-visibility=no','--vo=image','--vo-image-format=png',
             '--vo-image-png-compression=9','--hr-seek=yes','--start=181.931750','--frames=1',
             '--vo-image-outdir=target','--vf=format=rgb24'])
        self.assertEqual(capture_seek.command('mpv','x',0,24,16,9,'t')[-1],'--vf=format=rgb48')
    def test_capture_parallel_retry_failure_resume(self):
        with core.connect(self.root) as c:
            for n in (0,7,20,47):c.execute('INSERT INTO frames(video,n,proxy,selected) VALUES(?,?,?,1)',(self.video['id'],n,'unused.webp'))
        pending=core.rows(self.root,'SELECT * FROM frames ORDER BY n');sample=self.base/'sample.png'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(self.path),'-frames:v','1','-pix_fmt','rgb24',str(sample)],check=True)
        original_run=self.job.run;active=0;peak=0;lock=threading.Lock();attempts={}
        def simulate(cmd,**kwargs):
            nonlocal active,peak
            if cmd[0]=='ffprobe':return original_run(cmd,**kwargs)
            n=round(float(next(x.split('=',1)[1] for x in cmd if x.startswith('--start=')))*24)
            with lock:active+=1;peak=max(peak,active);attempts[n]=attempts.get(n,0)+1
            try:
                time.sleep(.03)
                if n==20 or (n==7 and attempts[n]==1):raise RuntimeError('simulated mpv failure')
                directory=Path(next(x.split('=',1)[1] for x in cmd if x.startswith('--vo-image-outdir=')))
                shutil.copyfile(sample,directory/'00000001.png');return b''
            finally:
                with lock:active-=1
        opts=core.CaptureOptions(threads=3)
        with patch.object(self.job,'run',side_effect=simulate):
            with self.assertRaisesRegex(RuntimeError,'1 capture frames failed; 3 successful'):
                capture_seek.run(self.job,self.video,pending,opts,core.Tools(),'Anime')
        self.assertGreater(peak,1);self.assertLessEqual(peak,3)
        self.assertEqual(attempts[7],2);self.assertEqual(attempts[20],2)
        saved=core.rows(self.root,'SELECT * FROM frames WHERE png IS NOT NULL')
        self.assertEqual(len(saved),3);self.assertTrue(all(f['engine']=='mpv-seek-v1' for f in saved))
        self.assertFalse(list((self.root/'captures').rglob('.capture_*')))
        core.set_selected(self.root,[(self.video['id'],20)],False)
        self.assertEqual(core.capture_video(self.job,self.video,opts,core.Tools()),0)

if __name__=='__main__':unittest.main()

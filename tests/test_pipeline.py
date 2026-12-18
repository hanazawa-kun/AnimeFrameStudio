"""Integration tests: real ffmpeg + offscreen Qt, small synthetic media only."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import json
import subprocess
import threading
import time
import pytest
import core
from PyQt6.QtGui import QImage, QImageReader, QImageWriter
from PyQt6.QtWidgets import QApplication
from studio import Studio

@pytest.fixture(scope='session')
def qt():
    return QApplication.instance() or QApplication([])

@pytest.fixture
def project(tmp_path):
    root=core.init_project(tmp_path/'project','テスト Anime')
    source=tmp_path/'videos';source.mkdir()
    path=source/'[VCB-Studio] Anime [05][Hi10p_1080p].mkv'
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi',
        '-i','testsrc2=size=192x108:rate=24:duration=2',
        '-fps_mode','passthrough','-c:v','ffv1','-pix_fmt','yuv420p10le',str(path)],check=True)
    job=core.Job(root,'test')
    core.import_folder(job,source,False,'S02',core.Tools())
    v=core.rows(root,'SELECT * FROM videos')[0]
    yield root,job,v
    job.close()

@pytest.mark.parametrize('name,season,ep',[
('[OZR] The Eminence in Shadow - S01E01 (v2) (BD 1080p HEVC Opus) [DF94E169].mkv','S01','01'),
('[VCB-Studio] Mushoku Tensei S2 ~Isekai Ittara Honki Dasu~ [05][Hi10p_1080p][x264_flac].mkv','','05'),
('Osananajimi to wa Love Comedy ni Naranai - 01.mkv','','01'),
('12.mkv','','12'),('Anime 1080p 10bit CRC1234.mkv','',''),
('[VCB-Studio] Mushoku Tensei S2 ~Isekai Ittara Honki Dasu~ [00(NC Ver.)][Hi10p_1080p][x264_flac].mkv','','00NC'),
])
def test_episode(name,season,ep):
    s,e,_=core.guess_episode(name)
    assert (s,e)==(season,ep)

@pytest.mark.parametrize('interval',[1,3])
def test_proxy_capture_exact_cfr(project,qt,interval,tmp_path):
    root,job,v=project
    opt=core.ProxyOptions(interval=interval,threads=2)
    count=core.proxy_video(job,v,opt,core.Tools())
    assert count==(48+interval-1)//interval
    fs=core.rows(root,'SELECT * FROM frames ORDER BY n')
    assert [f['n'] for f in fs]==list(range(0,48,interval))
    targets=[fs[0]['n'],fs[len(fs)//2]['n'],fs[-1]['n']]
    core.set_selected(root,[(v['id'],n) for n in targets],True)
    # Every source frame losslessly converted to RGB8 by a separate reference run.
    ref=tmp_path/'ref';ref.mkdir()
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-i',v['path'],
        '-fps_mode','passthrough','-pix_fmt','rgb24','-start_number','0',str(ref/'%03d.png')],check=True)
    for depth in (8,16):
        core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',depth=depth,threads=2),core.Tools())
        for f in core.rows(root,'SELECT * FROM frames WHERE selected=1 ORDER BY n'):
            p=root/f['png']
            assert core.png_header(p)==(192,108,depth)
            if depth==8:
                a,b=QImage(str(p)),QImage(str(ref/f'{f["n"]:03}.png'))
                assert a==b, f'Frame mismatch at n={f["n"]}'
            else:
                img=QImageReader(str(p)).read()
                assert img.depth()==64
                crop=img.copy(4,4,64,64)
                out=tmp_path/f'crop{f["n"]}.png'
                assert QImageWriter(str(out),b'png').write(crop)
                assert core.png_header(out)==(64,64,16)
                reload=QImage(str(out))
                assert reload==crop
        # Resume capture leaves existing file untouched.
        latest=core.rows(root,'SELECT * FROM frames WHERE png IS NOT NULL ORDER BY n')
        times=[(root/f['png']).stat().st_mtime_ns for f in latest]
        assert core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',depth=depth,threads=2),core.Tools())==0
        assert times==[(root/f['png']).stat().st_mtime_ns for f in latest]
    fresh=core.rows(root,'SELECT * FROM videos')[0]
    assert core.proxy_video(job,fresh,opt,core.Tools())==count
    with pytest.raises(ValueError,match='terkunci'):
        core.proxy_video(job,fresh,core.ProxyOptions(interval=7),core.Tools())
    core.export_manifest(job)
    assert (root/'selection_manifest.csv').is_file()


def test_resume_proxy_gap(project,qt):
    root,job,v=project
    opts=core.ProxyOptions(interval=2,threads=2)
    assert core.proxy_video(job,v,opts,core.Tools())==24
    fs=core.rows(root,'SELECT * FROM frames ORDER BY n')
    first=root/fs[0]['proxy'];mtime=first.stat().st_mtime_ns
    (root/fs[5]['proxy']).unlink()
    (root/fs[-1]['proxy']).write_bytes(b'invalid')
    v=core.rows(root,'SELECT * FROM videos')[0]
    assert core.proxy_video(job,v,opts,core.Tools())==24
    assert first.stat().st_mtime_ns==mtime
    assert all(core.valid_webp(root/f['proxy']) for f in fs)


def test_source_mutation_rejected(project):
    root,job,v=project
    with open(v['path'],'ab') as f:
        f.write(b'changed')
    with pytest.raises(RuntimeError,match='berubah'):
        core.proxy_video(job,v,core.ProxyOptions(),core.Tools())


def test_cancel_process(tmp_path):
    root=core.init_project(tmp_path/'cancel')
    job=core.Job(root,'cancel')
    t=threading.Timer(.3,job.stop);t.start()
    begin=time.monotonic()
    with pytest.raises(core.Cancelled):
        job.run([sys.executable,'-c','import time; time.sleep(60)'])
    assert time.monotonic()-begin<5
    assert not job.procs
    job.close()


def test_crop_geometry():
    for anchor in [(0,0),(400,200),(1919,1079)]:
        for point in [(1920,1080),(-100,-100),(5000,5000),(800,400)]:
            for ratio in [None,(16,9),(3,4),(1,1)]:
                a,b,c,d=core.snapped_box(anchor,point,1920,1080,4,ratio)
                assert 0<=a<=c<=1920 and 0<=b<=d<=1080
                assert (c-a)%4==0 and (d-b)%4==0
                if ratio and c>a:
                    assert (c-a)*ratio[1]==(d-b)*ratio[0]


def test_crop_snap_can_reach_image_edges():
    for snap in (16,32,64):
        for ratio in (None,(16,9)):
            a,b,c,d=core.snapped_box((960,180),(1920,1080),1920,1080,snap,ratio)
            assert c==1920 and d==1080
            assert 0<=a<c and 0<=b<d
            assert (c-a)%snap==0 and (d-b)%snap==0


def test_output_names_are_per_project(tmp_path):
    root=core.init_project(tmp_path/'studio')
    core.save_output_names(root,{'proxies':'Proxy Anime','captures':'Original PNG','crops':'Output Crops'})
    assert core.output_names(root)['crops']=='Output Crops'
    assert (root/'Output Crops').is_dir()
    with pytest.raises(ValueError):core.save_output_configuration(root,
        {'proxies':'New Proxies','captures':'New Captures','crops':'New Crops'},
        {'proxies':'{project}','captures':'{season}/{episode}','crops':'{id}'})
    assert core.output_names(root)['crops']=='Output Crops'
    for bad in ({'proxies':'../invalid','captures':'Captures','crops':'Crops'},
                {'proxies':'A','captures':'a','crops':'Crops'}):
        with pytest.raises(ValueError):core.save_output_names(root,bad)


def test_new_project_creates_own_folder(tmp_path):
    parent=tmp_path/'Ext';parent.mkdir()
    root=core.create_project(parent,'MushokuS1')
    assert root==parent/'MushokuS1'
    assert core.rows(root,"SELECT value FROM meta WHERE key='title'")[0]['value']=='MushokuS1'
    assert (root/'proxies').is_dir() and not (parent/'project.sqlite3').exists()
    with pytest.raises(FileExistsError):core.create_project(parent,'MushokuS1')
    with pytest.raises(ValueError):core.create_project(parent,'../unsafe')


def test_episode_folder_templates_and_collisions(tmp_path):
    root=core.create_project(tmp_path,'MushokuS1')
    with core.connect(root) as c:
        for vid in ('a123','b456'):
            c.execute('INSERT INTO videos(id,path,season,episode,guess,size,mtime) VALUES(?,?,?,?,?,?,?)',
                      (vid,'/source/'+vid+'.mkv','S01','00','manual',0,0))
    first,second=core.rows(root,'SELECT id,season,episode FROM videos ORDER BY id')
    assert core.episode_folder(root,first,'captures')=='MushokuS1 - S01 - E00 - a123'
    assert core.episode_folder(root,second,'captures')=='MushokuS1 - S01 - E00 - b456'
    with pytest.raises(ValueError):core.save_episode_templates(root,{
        'proxies':'{season}/{episode}','captures':'{season} - E{episode}','crops':'{id}'})
    core.save_episode_templates(root,{'proxies':'{project} - {season} - {episode}',
        'captures':'{season} - {episode}','crops':'{id}'})
    assert core.episode_folder(root,first,'crops')=='a123'
    assert core.episode_folder(root,first,'captures')=='S01 - 00 - a123'


def test_filename_extract_literal_regex_and_atomic(tmp_path):
    root=core.create_project(tmp_path,'MushokuS1')
    prefix='[VCB-Studio] Mushoku Tensei S2 ~Isekai Ittara Honki Dasu~ ['
    suffix='(NC Ver.)][Hi10p_1080p][x264_flac]'
    filename=prefix+'00'+suffix+'.mkv'
    assert core.extract_episode_filename(filename,prefix,suffix)=='00'
    assert core.extract_episode_filename(filename,pattern=r'\[(?P<episode>\d{2})\(NC Ver\.\)\]')=='00'
    assert core.extract_episode_filename('foo [12].mkv',pattern=r'\[(\d+)\]')=='12'
    with pytest.raises(ValueError):core.extract_episode_filename(filename,prefix,'wrong')
    with pytest.raises(ValueError):core.extract_episode_filename(filename,pattern='[')
    with core.connect(root) as c:
        for vid,name in [('one',filename),('two','other.mkv')]:
            c.execute('INSERT INTO videos(id,path,season,episode,guess,size,mtime) VALUES(?,?,?,?,?,?,?)',
                      (vid,'/videos/'+name,'S02','old','manual',0,0))
    with pytest.raises(ValueError):core.apply_episode_extraction(root,['one','two'],prefix,suffix)
    assert [r['episode'] for r in core.rows(root,'SELECT episode FROM videos ORDER BY id')]==['old','old']
    assert core.apply_episode_extraction(root,['one'],prefix,suffix)==1
    assert core.rows(root,"SELECT season,episode FROM videos WHERE id='one'")[0]=={'season':'S02','episode':'00'}


def test_gui_create_project_and_extract_episode(tmp_path,qt,project,monkeypatch):
    from studio import QFileDialog,QInputDialog,QDialog,QLineEdit,QDialogButtonBox
    parent=tmp_path/'Ext';parent.mkdir()
    win=Studio();errors=[];win.warn=errors.append
    monkeypatch.setattr(QFileDialog,'getExistingDirectory',lambda *args,**kw:str(parent))
    monkeypatch.setattr(QInputDialog,'getText',lambda *args,**kw:('MushokuS1',True))
    win.new_project();wait_gui(qt,win)
    assert win.root==parent/'MushokuS1'
    assert not (parent/'project.sqlite3').exists()
    assert win.project_recent.findData(str(win.root))>=0
    root,job,video=project
    win.attach_project(root);wait_gui(qt,win)
    with core.connect(root) as c:
        c.execute("UPDATE videos SET episode='OLD'")
    win.refresh_videos()
    assert 'S02: 1' in win.season_summary.toolTip()
    original_exec=QDialog.exec
    def fake_exec(dialog):
        edits=dialog.findChildren(QLineEdit)
        assert len(edits)==3
        edits[0].setText('[VCB-Studio] Anime [')
        edits[1].setText('][Hi10p_1080p]')
        assert dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).isEnabled()
        dialog.accept()
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QDialog,'exec',fake_exec)
    try:win.extract_filename_labels()
    finally:monkeypatch.setattr(QDialog,'exec',original_exec)
    assert core.rows(root,'SELECT episode FROM videos')[0]['episode']=='05'
    assert not errors
    win.close()


def test_renamed_outputs_reach_proxy_capture_and_crop(project,qt):
    root,job,v=project
    core.save_output_names(root,{'proxies':'New Proxies','captures':'New Captures','crops':'New Crops'})
    core.proxy_video(job,v,core.ProxyOptions(interval=24,threads=2),core.Tools())
    f=core.rows(root,'SELECT * FROM frames ORDER BY n')[0]
    assert f['proxy'].startswith('New Proxies/')
    core.set_selected(root,[(v['id'],f['n'])],True)
    core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',depth=8,threads=2),core.Tools())
    f=core.rows(root,'SELECT * FROM frames WHERE n=?',(f['n'],))[0]
    assert f['png'].startswith('New Captures/')
    win=Studio();errors=[];win.warn=errors.append
    win.attach_project(root);wait_gui(qt,win)
    win.tabs.setCurrentIndex(5);win.load_captures();wait_gui(qt,win)
    assert win.output_edits['crops'].text()=='New Crops'
    win.canvas.box=(0,0,64,64)
    win.save_crop();wait_gui(qt,win)
    assert not errors
    assert core.rows(root,'SELECT path FROM crops')[0]['path'].startswith('New Crops/')
    win.close()


def test_template_change_does_not_reencode_complete_proxy(project):
    root,job,v=project
    options=core.ProxyOptions(interval=24,threads=2)
    assert core.proxy_video(job,v,options,core.Tools())==2
    previous=core.rows(root,'SELECT proxy FROM frames ORDER BY n')
    files=[root/r['proxy'] for r in previous]
    before=[p.stat().st_mtime_ns for p in files]
    core.save_episode_templates(root,{'proxies':'{season} - {episode}',
        'captures':core.EPISODE_FOLDER_DEFAULT,'crops':core.EPISODE_FOLDER_DEFAULT})
    fresh=core.rows(root,'SELECT * FROM videos')[0]
    assert core.proxy_video(job,fresh,options,core.Tools())==2
    assert core.rows(root,'SELECT proxy FROM frames ORDER BY n')==previous
    assert [p.stat().st_mtime_ns for p in files]==before
    assert not (root/'proxies'/'S02 - 05').exists()


def test_reorganize_existing_outputs_without_reencoding(project,tmp_path):
    root,job,v=project
    core.proxy_video(job,v,core.ProxyOptions(interval=24,threads=2),core.Tools())
    core.set_selected(root,[(v['id'],0)],True)
    core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',threads=2),core.Tools())
    frame=core.rows(root,'SELECT * FROM frames WHERE n=0')[0]
    existing_proxy=root/Path(frame['proxy']).parent
    existing_capture=root/Path(frame['png']).parent
    legacy_proxy=root/'proxies'/v['id']
    legacy_capture=root/'captures'/v['id']
    existing_proxy.rename(legacy_proxy);existing_capture.rename(legacy_capture)
    legacy_crop=root/'crops'/v['id'];legacy_crop.mkdir()
    (legacy_crop/'old_cropped.png').write_bytes((legacy_capture/Path(frame['png']).name).read_bytes())
    with core.connect(root) as c:
        c.execute("UPDATE frames SET proxy=replace(proxy, ?, ?) WHERE video=?",
                  (existing_proxy.relative_to(root).as_posix()+'/',legacy_proxy.relative_to(root).as_posix()+'/',v['id']))
        c.execute("UPDATE frames SET png=replace(png, ?, ?) WHERE video=?",
                  (existing_capture.relative_to(root).as_posix()+'/',legacy_capture.relative_to(root).as_posix()+'/',v['id']))
        c.execute('INSERT INTO crops VALUES(?,?,?,?,?,?)',
                  ('crop1',v['id'],0,f'crops/{v["id"]}/old_cropped.png','[0,0,20,20]','now'))
    expected=core.episode_folder(root,v,'proxies')
    assert core.reorganize_outputs(job)==3
    frame=core.rows(root,'SELECT * FROM frames WHERE n=0')[0]
    assert frame['proxy'].startswith('proxies/'+expected+'/')
    assert frame['png'].startswith('captures/'+expected+'/')
    assert (root/frame['proxy']).is_file() and (root/frame['png']).is_file()
    crop=core.rows(root,'SELECT path FROM crops')[0]['path']
    assert crop.startswith('crops/'+expected+'/') and (root/crop).is_file()
    assert not legacy_proxy.exists() and not legacy_capture.exists() and not legacy_crop.exists()
    assert core.reorganize_outputs(job)==0


def test_reorganize_collision_does_not_move_anything(project):
    root,job,v=project
    core.proxy_video(job,v,core.ProxyOptions(interval=24,threads=2),core.Tools())
    original=core.rows(root,'SELECT proxy FROM frames ORDER BY n')
    old=root/Path(original[0]['proxy']).parent
    legacy=root/'proxies'/v['id']
    old.rename(legacy)
    with core.connect(root) as c:
        c.execute('UPDATE frames SET proxy=replace(proxy, ?, ?)',
                  (old.relative_to(root).as_posix()+'/',legacy.relative_to(root).as_posix()+'/'))
    old.mkdir();(old/'existing.txt').write_text('jangan timpa')
    with pytest.raises(FileExistsError):core.reorganize_outputs(job)
    assert legacy.exists() and (old/'existing.txt').read_text()=='jangan timpa'
    assert core.rows(root,'SELECT proxy FROM frames ORDER BY n')[0]['proxy'].startswith(f'proxies/{v["id"]}/')


def test_reorganize_rename_failure_restores_prior_folders(project,monkeypatch):
    root,job,v=project
    core.proxy_video(job,v,core.ProxyOptions(interval=24,threads=2),core.Tools())
    core.set_selected(root,[(v['id'],0)],True)
    core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',threads=2),core.Tools())
    frame=core.rows(root,'SELECT proxy,png FROM frames WHERE n=0')[0]
    old_proxy=root/Path(frame['proxy']).parent
    old_capture=root/Path(frame['png']).parent
    legacy_proxy=root/'proxies'/v['id'];legacy_capture=root/'captures'/v['id']
    old_proxy.rename(legacy_proxy);old_capture.rename(legacy_capture)
    with core.connect(root) as c:
        c.execute('UPDATE frames SET proxy=replace(proxy, ?, ?),png=replace(png, ?, ?)',
                  (old_proxy.relative_to(root).as_posix()+'/',legacy_proxy.relative_to(root).as_posix()+'/',
                   old_capture.relative_to(root).as_posix()+'/',legacy_capture.relative_to(root).as_posix()+'/'))
    before=core.rows(root,'SELECT proxy,png FROM frames WHERE n=0')[0]
    original_rename=Path.rename
    def fail_second(self,dest):
        if self==legacy_capture:raise PermissionError('Simulasi file PNG sedang dipakai')
        return original_rename(self,dest)
    monkeypatch.setattr(Path,'rename',fail_second)
    with pytest.raises(PermissionError):core.reorganize_outputs(job)
    assert legacy_proxy.is_dir() and legacy_capture.is_dir()
    assert not old_proxy.exists() and not old_capture.exists()
    assert core.rows(root,'SELECT proxy,png FROM frames WHERE n=0')[0]==before


def wait_gui(app,win,timeout=20):
    until=time.monotonic()+timeout
    while win.task and time.monotonic()<until:
        app.processEvents()
        time.sleep(.01)
    app.processEvents()
    assert win.task is None


def test_gui_gallery_and_crop(project,qt,tmp_path,monkeypatch):
    root,job,v=project
    core.proxy_video(job,v,core.ProxyOptions(interval=3,threads=2),core.Tools())
    core.set_selected(root,[(v['id'],0),(v['id'],24)],True)
    core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',depth=16,threads=2),core.Tools())
    win=Studio()
    # Avoid a modal hang and fail tests on reported worker errors.
    errors=[];win.warn=errors.append
    win.attach_project(root)
    wait_gui(qt,win)
    win.show();qt.processEvents()
    assert win.table.rowCount()==1
    win.tabs.setCurrentIndex(2)
    win.load_gallery(0);wait_gui(qt,win)
    assert len(win.gallery.entries)==16
    win.toggle_frame(win.gallery.entries[1])
    win.writer.flush()
    assert core.rows(root,'SELECT selected FROM frames WHERE n=3')[0]['selected']==1
    win.tabs.setCurrentIndex(5)
    win.load_captures(0);wait_gui(qt,win)
    assert win.current_crop and win.current_crop['depth']==16
    win.canvas.box=(4,4,100,100)
    from studio import QFileDialog
    def dialog_forbidden(*args):
        raise AssertionError('Saving a crop must not open a file dialog')
    monkeypatch.setattr(QFileDialog,'getSaveFileName',dialog_forbidden)
    original=(root/win.current_crop['png']).read_bytes()
    win.save_crop(False);wait_gui(qt,win)
    crops=core.rows(root,'SELECT * FROM crops')
    assert len(crops)==1
    assert '✓ crop ×1' in win.capture_list.item(0).text()
    assert core.png_header(root/crops[0]['path'])==(96,96,16)
    assert Path(crops[0]['path']).name.endswith('_cropped.png')
    win.save_crop(False);wait_gui(qt,win)
    assert len(core.rows(root,'SELECT * FROM crops'))==2
    win.anti_duplicate.setChecked(True)
    win.save_crop(False);wait_gui(qt,win)
    assert len(core.rows(root,'SELECT * FROM crops'))==2
    assert errors and 'ValueError' in errors[-1]
    errors.clear();win.anti_duplicate.setChecked(False)
    win.crop_width.setValue(48);win.crop_height.setValue(40)
    win.apply_crop_size()
    assert win.canvas.box[2]-win.canvas.box[0]==48
    assert win.canvas.box[3]-win.canvas.box[1]==40
    win.align_crop('bottom')
    assert win.canvas.box[3]==win.canvas.ih
    assert (root/win.current_crop['png']).read_bytes()==original
    win.save_crop(False);wait_gui(qt,win)
    saved=core.rows(root,'SELECT path FROM crops')
    assert len(saved)==3 and len({x['path'] for x in saved})==3
    assert all(Path(x['path']).name.endswith('_cropped.png') for x in saved)
    assert not list((root/'crops').rglob('*.tmp'))
    win.save_crop(True);wait_gui(qt,win)
    assert len(core.rows(root,'SELECT path FROM crops'))==4
    assert win.current_crop and win.current_crop['n']==24
    assert (root/win.crop_rows[0]['png']).read_bytes()==original
    win.canvas.box=(4,4,100,100)
    before=core.rows(root,'SELECT path FROM crops')
    real_open=Path.open
    def deny_crop(self,mode='r',*args,**kwargs):
        if mode=='xb' and self.name.endswith('_cropped.png'):
            raise PermissionError('Akses folder crop ditolak (uji)')
        return real_open(self,mode,*args,**kwargs)
    monkeypatch.setattr(Path,'open',deny_crop)
    win.save_crop(True);wait_gui(qt,win)
    assert win.current_crop and win.current_crop['n']==24
    assert core.rows(root,'SELECT path FROM crops')==before
    assert errors and 'PermissionError' in errors[-1]
    errors.clear()
    assert not errors,errors
    win.grab().save(str(tmp_path/'gui.png'))
    win.close()

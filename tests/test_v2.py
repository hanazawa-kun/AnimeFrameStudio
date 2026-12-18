"""v2 regressions: segment boundaries, 16-thread budget, selection integration."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import sys,time,threading,subprocess,shutil
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
import core
import proxy_stream
from studio import Studio,QApplication
from widgets import SelectionWriter
from PyQt6.QtCore import Qt,QPoint
from PyQt6.QtTest import QTest
from test_pipeline import project,qt,wait_gui

@pytest.fixture
def long_video(tmp_path):
    root=core.init_project(tmp_path/'p');folder=tmp_path/'source';folder.mkdir()
    video=folder/'01.mkv'
    # 385 = 12 complete segments of 32 + one partial tail. B-frame reordered codec.
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i',
        'testsrc2=size=160x90:rate=24','-frames:v','385','-vf',
        "setpts='if(lt(N,100),N/(24*TB),(100/24+(N-100)/17)/TB)+2/TB'",
        '-fps_mode','passthrough','-c:v','libx264','-bf','3','-g','48','-pix_fmt','yuv420p',str(video)],check=True)
    job=core.Job(root,'v2-test');core.import_folder(job,folder,False,'S01',core.Tools())
    v=core.rows(root,'SELECT * FROM videos')[0]
    yield root,job,v
    job.close()

@pytest.mark.parametrize('threads,interval',[(8,1),(16,3),(8,7)])
def test_attached_script_vfr_is_used_without_fallback(long_video,threads,interval):
    root,job,v=long_video
    count=core.proxy_video(job,v,core.ProxyOptions(interval=interval,divisor=1,threads=threads),core.Tools())
    frames=core.rows(root,'SELECT * FROM frames ORDER BY n')
    assert count==len(frames)>0
    assert len({f['n'] for f in frames})==count
    assert all(f['n']%interval==0 and core.valid_webp(root/f['proxy']) for f in frames)
    log=job.log_path.read_text(encoding='utf-8')
    assert f'Proxy RAM: {threads}/{threads} FFmpeg paralel' in log
    assert 'no temporary proxy folder' in log
    assert 'Fallback eksplisit' not in log and 'Fallback: FFmpeg tunggal' not in log
    assert '-show_frames' not in log and '-show_packets' not in log


def test_cfr_16_workers_use_attached_command(tmp_path):
    root=core.init_project(tmp_path/'p');folder=tmp_path/'sources';folder.mkdir()
    video=folder/'01.mkv'
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i',
        'testsrc2=size=160x90:rate=24','-frames:v','385',
        '-c:v','libx264','-bf','3','-g','48','-pix_fmt','yuv420p',str(video)],check=True)
    job=core.Job(root,'cfr-sixteen')
    try:
        core.import_folder(job,folder,False,'S01',core.Tools())
        v=core.rows(root,'SELECT * FROM videos')[0]
        result=core.proxy_video(job,v,core.ProxyOptions(threads=16,interval=3,divisor=1),core.Tools())
        records=core.rows(root,'SELECT n,proxy FROM frames ORDER BY n')
        assert len(records)==result==129
        assert [r['n'] for r in records]==list(range(0,385,3))
        log=job.log_path.read_text(encoding='utf-8')
        assert 'Proxy RAM: 16/16 FFmpeg paralel' in log
        assert len([line for line in log.splitlines() if ' mulai: -ss ' in line])==16
        assert 'RAM puncak' in log
        assert 'Fallback' not in log
    finally:
        job.close()


def test_old_project_nc_label_capture(project,qt):
    root,job,v=project
    source=Path(v['path'])
    special=source.parent/'[VCB-Studio] Mushoku Tensei S2 ~Isekai Ittara Honki Dasu~ [00(NC Ver.)][Hi10p_1080p].mkv'
    shutil.copyfile(source,special)
    core.import_folder(job,source.parent,False,'S02',core.Tools())
    v=core.rows(root,'SELECT * FROM videos WHERE path=?',(str(special.resolve()),))[0]
    with core.connect(root) as c:
        c.execute('UPDATE videos SET episode=? WHERE id=?', ('',v['id']))
    v=core.rows(root,'SELECT * FROM videos WHERE id=?',(v['id'],))[0]
    core.proxy_video(job,v,core.ProxyOptions(threads=2),core.Tools())
    core.set_selected(root,[(v['id'],0)],True)
    # An older project with a blank label must capture without the user's traceback.
    core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg',threads=2),core.Tools())
    ep=core.rows(root,'SELECT episode FROM videos WHERE id=?',(v['id'],))[0]['episode']
    assert ep=='00NC'
    assert ep in core.rows(root,'SELECT png FROM frames WHERE n=0 AND video=?',(v['id'],))[0]['png']
    # Exercise the user's GUI route with an already imported, blank episode.
    with core.connect(root) as c:
        c.execute('UPDATE videos SET episode=? WHERE id=?', ('',v['id']))
    win=Studio();errors=[];win.warn=errors.append
    try:
        win.attach_project(root);win.show();wait_gui(qt,win)
        win.engine.setCurrentIndex(0)
        win.run_capture();wait_gui(qt,win)
        assert not errors
        assert core.rows(root,'SELECT episode FROM videos WHERE id=?',(v['id'],))[0]['episode']=='00NC'
    finally:
        win.close();qt.processEvents()


def test_segment_worker_error_visible_and_resume(long_video,monkeypatch):
    root,job,v=long_video;original=proxy_stream._publish_webp
    calls=[]
    def failing(source,dest):
        if dest.name=='p00000033.webp':
            calls.append(str(dest));raise OSError('injected disk error')
        return original(source,dest)
    monkeypatch.setattr(proxy_stream,'_publish_webp',failing)
    with pytest.raises(OSError,match='injected'):
        core.proxy_video(job,v,core.ProxyOptions(divisor=1,threads=16),core.Tools())
    assert len(calls)==1
    assert core.rows(root,'SELECT status FROM videos')[0]['status']!='proxy selesai'
    assert not job.procs
    monkeypatch.setattr(proxy_stream,'_publish_webp',original)
    v=core.rows(root,'SELECT * FROM videos')[0]
    assert core.proxy_video(job,v,core.ProxyOptions(divisor=1,threads=16),core.Tools())==len(core.rows(root,'SELECT n FROM frames'))
    assert len(core.rows(root,'SELECT n FROM frames'))>0


def test_segment_cancel_and_resume(long_video,monkeypatch):
    root,job,v=long_video;original=proxy_stream._publish_webp
    def slow(*a,**kw):time.sleep(.02);return original(*a,**kw)
    monkeypatch.setattr(proxy_stream,'_publish_webp',slow)
    timer=threading.Timer(.25,job.stop);timer.start();begin=time.monotonic()
    with pytest.raises(core.Cancelled):core.proxy_video(job,v,core.ProxyOptions(divisor=1,threads=16),core.Tools())
    timer.join();assert time.monotonic()-begin<6;assert not job.procs
    monkeypatch.setattr(proxy_stream,'_publish_webp',original);job.cancel.clear()
    v=core.rows(root,'SELECT * FROM videos')[0]
    assert core.proxy_video(job,v,core.ProxyOptions(divisor=1,threads=16),core.Tools())==len(core.rows(root,'SELECT n FROM frames'))


def test_legacy_profile_and_bulk_labels(project):
    root,job,v=project
    core.proxy_video(job,v,core.ProxyOptions(),core.Tools())
    core.set_selected(root,[(v['id'],0)],True)
    with core.connect(root) as c:
        c.execute('UPDATE videos SET proxy_config=?',( '{"compression":3,"divisor":4,"interval":1,"quality":70}',))
    v=core.rows(root,'SELECT * FROM videos')[0]
    core.proxy_video(job,v,core.ProxyOptions(quality=40,threads=16),core.Tools())
    assert core.rows(root,'SELECT selected FROM frames WHERE n=0')[0]['selected']==1
    core.bulk_labels(root,[v['id']],season='S03',start=12,padding=3,prefix='OVA',title='New title')
    v=core.rows(root,'SELECT * FROM videos')[0]
    assert (v['season'],v['episode'])==('S03','OVA012')


def test_selection_writer_order_flush(project,qt):
    root,job,v=project;core.proxy_video(job,v,core.ProxyOptions(),core.Tools())
    writer=SelectionWriter(root)
    try:
        for _ in range(200):
            writer.put((v['id'],0),True);writer.put((v['id'],0),False)
        writer.put((v['id'],3),True);writer.flush()
        assert core.rows(root,'SELECT n FROM frames WHERE selected=1')==[{'n':3}]
    finally:
        writer.shutdown();assert writer.wait(2000)


def test_gui_toggle_group_capture_unchecked_and_hotkeys(project,qt):
    root,job,v=project
    source=Path(v['path']);shutil.copyfile(source,source.parent/'02.mkv')
    core.import_folder(job,source.parent,False,'S02',core.Tools())
    vs=core.rows(root,'SELECT * FROM videos ORDER BY episode')
    for item in vs:core.proxy_video(job,item,core.ProxyOptions(),core.Tools())
    win=Studio();errors=[];win.warn=errors.append
    try:
        win.attach_project(root);win.show();wait_gui(qt,win)
        assert win.tabs.count()==7 and not win.no_pages.isChecked()
        assert win.proxy_threads.value()==8
        assert win.quality.value()==70 and win.engine.currentData()=='mpv'
        assert win.png_compression.value()==9 and win.scroll_speed.value()==600
        assert 'Disarankan 8' in win.proxy_threads.toolTip()
        assert '600' in win.scroll_speed.toolTip()
        win.tabs.setCurrentIndex(2);wait_gui(qt,win)
        rect=win.gallery.cell(0)
        QTest.mouseClick(win.gallery.viewport(),Qt.MouseButton.LeftButton,pos=rect.center())
        win.writer.flush();QTest.qWait(60)
        first=win.gallery.entries[0];key=(first['video'],first['n'])
        assert key in win.selected_keys
        assert len(win.selected_gallery.entries)==1
        QTest.mouseClick(win.gallery.viewport(),Qt.MouseButton.LeftButton,pos=rect.center())
        win.writer.flush();QTest.qWait(60)
        assert key not in win.selected_keys and not win.selected_gallery.entries
        win.toggle_frame(first)
        win.gallery_video.setCurrentIndex(1);wait_gui(qt,win)
        win.toggle_frame(win.gallery.entries[1]);win.writer.flush();QTest.qWait(60)
        win.tabs.setCurrentIndex(3);qt.processEvents()
        assert len(win.selected_gallery.groups)==2
        # The old project checkbox must not accidentally suppress Selected captures.
        win.check_all(False);win.engine.setCurrentIndex(0);win.run_capture();wait_gui(qt,win)
        assert len(core.rows(root,'SELECT n FROM frames WHERE png IS NOT NULL'))==2
        assert win.tabs.currentIndex()==5
        assert len(win.crop_rows)==2
        # Deselect removes it from active crop list without deleting master PNG.
        f=next(iter(win.selected_frames.values()));win.toggle_frame(f);win.writer.flush()
        win.load_captures(0);wait_gui(qt,win)
        assert len(win.crop_rows)==1
        assert len(core.rows(root,'SELECT n FROM frames WHERE png IS NOT NULL'))==2
        # Typing a shortcut letter must not activate the corresponding global/tab action.
        win.tabs.setCurrentIndex(6);win.ffmpeg_path.setFocus();win.ffmpeg_path.selectAll()
        QTest.keyClicks(win.ffmpeg_path,'123RSP');assert win.ffmpeg_path.text()=='123RSP'
        assert win.tabs.currentIndex()==6
        # Single-key tab navigation works outside editors.
        win.tabs.setFocus();QTest.keyClick(win.tabs,Qt.Key.Key_3);wait_gui(qt,win)
        assert win.tabs.currentIndex()==2
        assert not errors,errors
    finally:
        if win.task:win.cancel_job();wait_gui(qt,win)
        if win.writer:win.writer.flush()
        win.close();qt.processEvents()


def test_virtual_unpaged_bounded_cache(project,qt):
    root,job,v=project;core.proxy_video(job,v,core.ProxyOptions(),core.Tools())
    # 30,000 metadata rows, one tiny existing proxy reused for the UI scalability fixture.
    with core.connect(root) as c:
        c.executemany('INSERT OR IGNORE INTO frames(video,n,proxy) VALUES(?,?,?)',
            [(v['id'],n,f'proxies/{v["id"]}/p00000000.webp') for n in range(30000)])
    win=Studio();errors=[];win.warn=errors.append
    try:
        win.attach_project(root);win.show();wait_gui(qt,win)
        win.tabs.setCurrentIndex(2);wait_gui(qt,win)
        assert len(win.gallery.entries)==96
        win.no_pages.setChecked(True);wait_gui(qt,win)
        assert len(win.gallery.entries)==30000
        assert win.gallery.verticalScrollBar().maximum()>100000
        win.gallery.ensure_index(29999);qt.processEvents();QTest.qWait(60)
        assert len(win.thumb_cache.cache)<=256 and len(win.thumb_cache.pending)<=48
        assert not errors
    finally:
        if win.task:win.cancel_job();wait_gui(qt,win)
        win.close();qt.processEvents()


def test_ram_budget_applies_backpressure_without_temp_files(project):
    root,job,v=project
    budget=proxy_stream.RamBudget(1024,job,threading.Event())
    budget.reserve(900)
    entered=threading.Event();finished=threading.Event()
    def delayed():
        entered.set()
        budget.reserve(900)
        budget.release(900)
        finished.set()
    worker=threading.Thread(target=delayed);worker.start()
    assert entered.wait(1) and not finished.wait(.1)
    budget.release(900)
    assert finished.wait(2)
    worker.join()
    assert budget.peak<=1024


def test_bulk_dialog_and_single_key_settings(project,qt):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QCheckBox,QLineEdit,QComboBox,QSpinBox,QDialogButtonBox
    root,job,v=project;source=Path(v['path']);shutil.copyfile(source,source.parent/'06.mkv')
    core.import_folder(job,source.parent,False,'S02',core.Tools())
    win=Studio();errors=[];win.warn=errors.append
    try:
        win.attach_project(root);win.show();wait_gui(qt,win)
        win.table.selectAll()
        def edit():
            dialog=QApplication.activeModalWidget()
            checks=dialog.findChildren(QCheckBox);checks[0].setChecked(True);checks[1].setChecked(True)
            edits=dialog.findChildren(QLineEdit)
            # QSpinBox children contain internal QLineEdits; use standalone parent filter.
            edits=[w for w in edits if not isinstance(w.parent(),QSpinBox)]
            edits[0].setText('S09');edits[1].setText('EP');edits[-1].setText('Edited title')
            combos=dialog.findChildren(QComboBox);combos[0].setCurrentIndex(1)
            spinners=dialog.findChildren(QSpinBox)
            spinners[0].setValue(7);spinners[1].setValue(2);spinners[2].setValue(3)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
        QTimer.singleShot(50,edit);win.bulk_edit()
        values=core.rows(root,'SELECT season,episode FROM videos ORDER BY episode')
        assert values==[{'season':'S09','episode':'EP007'},{'season':'S09','episode':'EP009'}]
        assert core.rows(root,"SELECT value FROM meta WHERE key='title'")[0]['value']=='Edited title'
        win.activateWindow();qt.processEvents();win.tabs.setCurrentIndex(1);win.tabs.setFocus();QTest.keyClick(win.tabs,Qt.Key.Key_T)
        assert win.proxy_threads.hasFocus() or win.proxy_threads.isAncestorOf(QApplication.focusWidget())
        assert not errors
    finally:
        if win.task:win.cancel_job();wait_gui(qt,win)
        win.close();qt.processEvents()


def test_crop_paging_boundaries(project,qt):
    root,job,v=project
    core.proxy_video(job,v,core.ProxyOptions(),core.Tools())
    core.set_selected(root,[(v['id'],0)],True)
    core.capture_video(job,v,core.CaptureOptions(engine='ffmpeg'),core.Tools())
    frame=core.rows(root,'SELECT * FROM frames WHERE n=0')[0]
    with core.connect(root) as c:
        c.executemany('INSERT INTO frames(video,n,proxy,selected,png,depth,engine) VALUES(?,?,?,?,?,?,?) '
            'ON CONFLICT(video,n) DO UPDATE SET selected=1,png=excluded.png,depth=8,engine=excluded.engine',
            [(v['id'],n,frame['proxy'],1,frame['png'],8,'ffmpeg') for n in range(97)])
    win=Studio();errors=[];win.warn=errors.append
    try:
        win.attach_project(root);win.show();wait_gui(qt,win)
        win.tabs.setCurrentIndex(5);wait_gui(qt,win)
        win.capture_list.setCurrentRow(95);wait_gui(qt,win)
        win.navigate_crop(1);wait_gui(qt,win)
        assert win.current_crop['n']==96 and win.crop_page==1
        win.navigate_crop(1);wait_gui(qt,win)
        assert win.current_crop['n']==96
        win.navigate_crop(-1);wait_gui(qt,win)
        assert win.current_crop['n']==95 and win.crop_page==0
        assert not errors
    finally:
        if win.task:win.cancel_job();wait_gui(qt,win)
        win.close();qt.processEvents()

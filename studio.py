"""Run: python studio.py -- PyQt6 GUI for Anime Frame Studio."""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import threading
import traceback
import uuid
from datetime import datetime

from PyQt6.QtCore import (Qt, QThread, pyqtSignal, QSize, QRectF, QPointF,
                          QSettings, QLockFile, QUrl, QTimer, QBuffer, QIODevice)
from PyQt6.QtGui import (QImage, QImageReader, QImageWriter, QPixmap, QIcon, QPainter,
                         QPen, QColor, QDesktopServices, QShortcut, QKeySequence)
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QTabWidget, QFileDialog, QMessageBox, QLineEdit, QSpinBox,
    QComboBox, QCheckBox, QTableWidget, QTableWidgetItem, QHeaderView, QListWidget,
    QListWidgetItem, QAbstractItemView, QSplitter, QPlainTextEdit, QProgressBar,
    QFormLayout, QGroupBox, QInputDialog, QSizePolicy, QDialog, QDialogButtonBox)
import app_logging
import core
import frame_numbers
import project_ops
import tag_export
import tag_io
import tagging
from app_logging import OpResult, logger
from tagging_ui import CharacterBar, CharacterDialog, CropTagDialog, ExportDialog
from widgets import VirtualGallery, ThumbnailCache, SelectionWriter, TagWriter, Hotkeys

PAGE_SIZE = 96
THEMES = {
    'Midnight': ('#111827', '#1f2937', '#e5edf7', '#60a5fa', '#374151'),
    'Graphite': ('#191b1f', '#26292f', '#eceff4', '#a5b4fc', '#414651'),
    'OLED': ('#000000', '#101010', '#f3f4f6', '#34d399', '#303030'),
    'Light': ('#f3f6fa', '#ffffff', '#172033', '#2563eb', '#cbd5e1'),
}


def button(text, fn):
    w = QPushButton(text)
    w.clicked.connect(fn)
    w.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed)
    return w


def row(*widgets):
    box = QHBoxLayout()
    for w in widgets:
        if isinstance(w, str):
            box.addWidget(QLabel(w))
        else:
            box.addWidget(w)
    box.addStretch(1)
    return box


def spin(lo, hi, value):
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setValue(value)
    return w


class QuietJob:
    def __init__(self, root):
        self.root = Path(root)
        self.cancel = threading.Event()
    def check(self):
        if self.cancel.is_set():
            raise core.Cancelled('Dibatalkan')
    def stop(self):
        self.cancel.set()
    def close(self):
        pass
    def log(self, msg):
        # Quiet jobs have no per-job file, but warnings/errors must still reach the application log.
        logger('job').info('%s', msg)


class Task(QThread):
    message = pyqtSignal(str)
    result = pyqtSignal(object)
    error = pyqtSignal(str)
    def __init__(self, root, label, fn, logged=True):
        super().__init__()
        self.root, self.label, self.fn, self.logged = root, label, fn, logged
        self.job = None
        self.cancel_event = threading.Event()
    def stop(self):
        self.cancel_event.set()
        if self.job:
            self.job.stop()
    def run(self):
        try:
            self.job = core.Job(self.root, self.label, self.message.emit) if self.logged else QuietJob(self.root)
            self.job.cancel = self.cancel_event
            self.job.check()
            result = self.fn(self.job)
            self.job.log('Selesai ' + self.label)
            self.result.emit(result)
        except core.Cancelled as e:
            self.message.emit(str(e))
        except Exception:
            detail = traceback.format_exc()
            logger('job').error('AFS-JOB-001 Task %r failed\n%s', self.label, detail)
            if self.job:
                self.job.log(detail)
            self.error.emit(detail)
        finally:
            if self.job:
                self.job.close()


class CropCanvas(QWidget):
    changed = pyqtSignal()
    def __init__(self):
        super().__init__()
        self.setMinimumSize(400, 300)
        self.setMouseTracking(True)
        self.pixmap = QPixmap()
        self.iw = self.ih = 0
        self.box = None
        self.history = []
        self.snap = 4
        self.aspect = None
        self.scale = 1
        self.origin = QPointF()
        self.mode = None
        self.anchor = None
        self.old = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip('Drag to draw a rectangle; drag inside to move it or a corner to resize. Press Z to undo.')

    def load(self, image, remember=False):
        old = self.box
        self.iw, self.ih = image.width(), image.height()
        # Preview may be 8-bit; saving separately reloads source at original depth.
        self.pixmap = QPixmap.fromImage(image)
        self.box = old if remember and old and old[2] <= self.iw and old[3] <= self.ih else None
        self.history.clear()
        self.changed.emit()
        self.update()

    def reset(self):
        if self.box:
            self.history.append(self.box)
            self.box = None
            self.changed.emit()
            self.update()

    def undo(self):
        if self.history:
            self.box = self.history.pop()
            self.changed.emit()
            self.update()

    def resizeEvent(self, event):
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor('#080c12'))
        if self.pixmap.isNull():
            p.setPen(QColor('#9ca3af'))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, 'Select a captured PNG to start cropping')
            return
        self.scale = min((self.width()-32)/self.iw, (self.height()-32)/self.ih)
        self.origin = QPointF((self.width()-self.iw*self.scale)/2, (self.height()-self.ih*self.scale)/2)
        target = QRectF(self.origin, QSizeF(self.iw*self.scale, self.ih*self.scale))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(target, self.pixmap, QRectF(self.pixmap.rect()))
        if not self.box:
            return
        x1,y1,x2,y2 = self.box
        rect = QRectF(self.origin.x()+x1*self.scale, self.origin.y()+y1*self.scale,
                      (x2-x1)*self.scale, (y2-y1)*self.scale)
        p.setPen(QPen(QColor('#34d399'), 2))
        p.drawRect(rect)
        p.setPen(QPen(QColor('#f8fafc'), 1, Qt.PenStyle.DashLine))
        for n in (1,2):
            x = rect.left()+rect.width()*n/3
            y = rect.top()+rect.height()*n/3
            p.drawLine(QPointF(x,rect.top()), QPointF(x,rect.bottom()))
            p.drawLine(QPointF(rect.left(),y), QPointF(rect.right(),y))
        p.setPen(QPen(QColor('#34d399'), 2))
        for x,y in [(rect.left(),rect.top()),(rect.right(),rect.top()),(rect.left(),rect.bottom()),(rect.right(),rect.bottom())]:
            p.fillRect(QRectF(x-4,y-4,8,8), QColor('#34d399'))
        p.drawText(QPointF(rect.left(),max(15,rect.top()-8)),f'{x2-x1} × {y2-y1} px')

    def point(self, e):
        return (max(0,min(self.iw,(e.position().x()-self.origin.x())/self.scale)),
                max(0,min(self.ih,(e.position().y()-self.origin.y())/self.scale)))

    def hit(self, point):
        if not self.box:
            return None
        x,y = point
        a,b,c,d = self.box
        margin = 10/self.scale
        for name,cx,cy in [('nw',a,b),('ne',c,b),('sw',a,d),('se',c,d)]:
            if abs(x-cx)<margin and abs(y-cy)<margin:
                return name
        if a<x<c and b<y<d:
            return 'move'
        return None

    def mousePressEvent(self, e):
        if e.button()!=Qt.MouseButton.LeftButton or self.pixmap.isNull():
            return
        self.setFocus()
        self.anchor = self.point(e)
        self.old = self.box
        self.history.append(self.box)
        self.history = self.history[-50:]
        self.mode = self.hit(self.anchor) or 'new'
        if self.mode in ('nw','ne','sw','se'):
            a,b,c,d = self.box
            self.anchor = {'nw':(c,d),'ne':(a,d),'sw':(c,b),'se':(a,b)}[self.mode]

    def mouseMoveEvent(self, e):
        if self.pixmap.isNull():
            return
        point = self.point(e)
        if not self.mode:
            hit = self.hit(point)
            self.setCursor(Qt.CursorShape.SizeAllCursor if hit=='move' else
                           Qt.CursorShape.SizeFDiagCursor if hit in ('nw','se') else
                           Qt.CursorShape.SizeBDiagCursor if hit else Qt.CursorShape.CrossCursor)
            return
        if self.mode=='move':
            a,b,c,d = self.old
            dx = max(-a,min(self.iw-c,round(point[0]-self.anchor[0])))
            dy = max(-b,min(self.ih-d,round(point[1]-self.anchor[1])))
            self.box = (a+dx,b+dy,c+dx,d+dy)
        else:
            self.box = core.snapped_box(self.anchor, point, self.iw,self.ih,self.snap,self.aspect)
        self.changed.emit()
        self.update()

    def mouseReleaseEvent(self, e):
        self.mode = None
        if self.box and (self.box[2]<=self.box[0] or self.box[3]<=self.box[1]):
            self.box = self.old
        self.changed.emit()
        self.update()


# QSizeF is imported here to keep the crop painter's float geometry explicit.
from PyQt6.QtCore import QSizeF


class Studio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings('AnimeFrameStudio', 'Studio')
        self.writer=None
        self.tag_writer=None
        self.characters=[];self.char_by_id={};self.tag_map={};self.tag_undo=[];self.tag_bars=[];self.tag_auto=False
        self.selected_keys=set()
        self.selected_frames={}
        self.sel_undo=[]
        self.thumb_cache=ThumbnailCache()
        self.selection_dirty=False
        self.selection_timer=QTimer(self)
        self.selection_timer.setSingleShot(True)
        self.selection_timer.timeout.connect(self.sync_selected_view)
        self.root = None
        self.lockfile = None
        self.task = None
        self.videos = []
        self.gallery_rows = []
        self.gallery_page = 0
        self.crop_page = 0
        self.crop_rows = []
        self.current_crop = None
        self.loading_table = False
        self.setWindowTitle('Anime Frame Studio • Project → Proxy → Select → Capture → Crop')
        self.resize(1380, 900)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        self.project_label = QLabel('Anime Frame Studio    /    No project open')
        self.project_label.setObjectName('title')
        self.header = QWidget()
        self.header.setLayout(row(self.project_label, button('Create project',self.new_project),button('Open project',self.open_project),button('Delete project…',self.delete_project_action)))
        layout.addWidget(self.header)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs,1)
        self.make_project_tab()
        self.make_proxy_tab()
        self.make_gallery_tab()
        self.make_selected_tab()
        self.make_capture_tab()
        self.make_crop_tab()
        self.make_settings_tab()
        self.make_frames_tab()
        self.progress = QProgressBar()
        self.progress.setRange(0,1)
        self.progress.setValue(0)
        self.status = QLabel('Ready. Create or open a project.')
        self.cancel_button = button('Cancel', self.cancel_job)
        self.cancel_button.setEnabled(False)
        layout.addLayout(row(self.status,self.progress,self.cancel_button))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        self.log.setMaximumHeight(125)
        layout.addWidget(self.log)
        self.apply_theme(self.theme.currentText())
        QApplication.instance().focusChanged.connect(lambda *_:self.update_bars())
        self.hotkeys=Hotkeys(self)
        self.install_hotkeys()
        self.tabs.currentChanged.connect(self.tab_changed)
        self.refresh_bars()

    def shortcut(self,key,fn):
        s = QShortcut(QKeySequence(key),self)
        s.activated.connect(fn)

    def tab(self,name):
        w = QWidget()
        layout = QVBoxLayout(w)
        self.tabs.addTab(w,name)
        return layout

    def make_project_tab(self):
        layout = self.tab('1  Project')
        layout.addWidget(QLabel('Use one project per anime title. Import multiple seasons into the same project. The project folder is created under the selected parent folder.'))
        self.season_default = QLineEdit('S01')
        self.season_default.setMaximumWidth(100)
        self.recursive = QCheckBox('Include subfolders')
        layout.addLayout(row(button('Add video folder',self.add_folder),'Season default',self.season_default,
                             self.recursive,button('Select all',lambda:self.check_all(True)),
                             button('Clear all',lambda:self.check_all(False))))
        layout.addLayout(row(button('Save labels',self.save_labels),button('Bulk edit',self.bulk_edit),
                             button('Extract episode from filename',self.extract_filename_labels),
                             button('Fix auto labels',self.fix_auto_labels),
                             button('Export CSV manifest',self.manifest),button('Open project folder',self.open_root)))
        self.project_recent=QComboBox();self.project_recent.setMinimumWidth(370);self.project_recent.setMaximumWidth(580)
        self.project_recent.setToolTip('Recent projects on this computer. Select one and click Open recent.')
        self.season_summary=QLabel('No episodes yet.')
        layout.addLayout(row('Recent projects',self.project_recent,button('Open recent',self.open_recent_project),self.season_summary))
        self.refresh_recent_projects()
        self.table = QTableWidget(0,9)
        self.table.setHorizontalHeaderLabels(['Use','Season','Episode','Detection','Video','Resolution / format','Proxy','Status','Frame shift'])
        self.table.horizontalHeader().setSectionResizeMode(4,QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setColumnWidth(5,190)
        layout.addWidget(self.table,1)
        layout.addWidget(QLabel('Ctrl/Shift-click rows to bulk edit. The Use checkbox controls the proxy queue only; Capture processes every frame in Selected.'))

    def make_proxy_tab(self):
        layout=self.tab('2  Proxy')
        layout.addWidget(QLabel('The proxy engine splits videos into segments and runs one FFmpeg process per active segment.'))
        group=QGroupBox('Fast proxies');form=QFormLayout(group)
        group.setMaximumWidth(680)
        self.interval=spin(1,1000,int(self.settings.value('interval',1)))
        self.divisor=spin(1,16,int(self.settings.value('divisor',4)))
        self.quality=spin(0,100,int(self.settings.value('proxy_quality_v3',70)))
        self.proxy_threads=spin(1,32,int(self.settings.value('proxy_threads_v2',8)))
        self.interval.setToolTip('1–1000. Recommended: 1, one proxy per video frame. Larger values skip frames.')
        self.divisor.setToolTip('1–16. Recommended: 4, which scales 1920×1080 to 480×270.')
        self.quality.setToolTip('0–100. Recommended: 70 for the libwebp -q:v setting.')
        self.proxy_threads.setToolTip('1–32. Recommended: 8, or 16 on a 20-thread CPU. Short videos may use fewer processes.')
        form.addRow('Sample every N frames',self.interval)
        form.addRow('Width and height divisor',self.divisor)
        form.addRow('WebP quality',self.quality)
        form.addRow('Parallel FFmpeg processes',self.proxy_threads)
        self.proxy_ram=spin(256,65536,int(self.settings.value('proxy_ram_mib',16384)))
        self.proxy_ram.setSingleStep(1024)
        self.proxy_ram.setToolTip('256–65536 MiB. Recommended: 8192–16384 MiB. Includes full source episode plus all encoded WebP results. Storage writes start after decoding. Increase if the episode/results do not fit.')
        form.addRow('Total Proxy RAM budget (MiB)',self.proxy_ram)
        layout.addWidget(group)
        layout.addLayout(row(button('Generate / resume proxies',self.run_proxy)))
        layout.addWidget(QLabel('Automatic mode uses the selected process count; short segments are limited by sample count. CPU decoding and automatic internal threads.\n'
                               'One complete episode is copied to RAM. FFmpeg reads RAM; buffered WebP images are saved after decoding finishes.\n'
                               'The sampling interval locks after the first run. Changing quality or dimensions regenerates proxies and preserves selections.'))
        layout.addStretch()


    def make_gallery_tab(self):
        layout=self.tab('3  Selection')
        layout.addWidget(self.new_bar())
        self.gallery_video=QComboBox();self.gallery_video.setMinimumWidth(430);self.gallery_video.setMaximumWidth(850)
        self.no_pages=QCheckBox('Show entire episode');self.no_pages.setChecked(False)
        self.page_info=QLabel('0 frames');self.jump_frame=spin(0,999999999,0)
        self.jump_frame.setToolTip('0–999,999,999. Jump to the nearest displayed frame number at or after this value.')
        layout.addLayout(row('Episode',self.gallery_video,self.no_pages,button('Refresh',lambda:self.load_gallery(0))))
        self.prev_page_button=button('◀ Page',lambda:self.gallery_next(-1))
        self.next_page_button=button('Page ▶',lambda:self.gallery_next(1))
        layout.addLayout(row(self.prev_page_button,self.page_info,self.next_page_button,'Frame ≥',self.jump_frame,
                             button('Find frame',self.jump_to_frame),button('Import legacy selection',self.import_old_selection)))
        self.sel_mark_info=QLabel('Marked: 0')
        layout.addLayout(row(button('Select page',self.select_page),button('Deselect page',self.deselect_page),
                             button('Select marked',self.select_marked),button('Deselect marked',self.deselect_marked),
                             button('Clear marks',self.clear_marks),button('Deselect episode',self.deselect_episode_action),
                             button('Undo selection',self.undo_selection),self.sel_mark_info))
        self.gallery=VirtualGallery(self.thumb_cache,self.selected_keys)
        self.gallery.toggle.connect(self.toggle_frame)
        self.gallery.set_many.connect(self.set_frames)
        self.gallery.marks_changed.connect(self.update_mark_info)
        self.gallery.preview.connect(self.preview_frame)
        self.gallery.badge_fn=self.frame_badges;self.gallery.focus_changed.connect(self.update_bars)
        layout.addWidget(self.gallery,1)
        layout.addWidget(QLabel('Click toggles; drag over thumbnails to give them all the same state; Shift+click = range; Ctrl+click or Shift+arrows = mark (blue) '
                                'for the buttons above; Ctrl+A marks all. Green border = selected. Right click or Enter previews; Space toggles.'))
        self.gallery_video.currentIndexChanged.connect(lambda _:self.load_gallery(0) if self.root and not self.task else None)
        self.no_pages.toggled.connect(lambda _:self.load_gallery(0) if self.root and not self.task else None)

    def make_selected_tab(self):
        layout=self.tab('4  Selected')
        layout.addWidget(self.new_bar())
        self.selected_info=QLabel('0 selected images')
        layout.addLayout(row(self.selected_info,button('Refresh Selected',self.reload_selection),
                             button('Capture Selected',self.run_capture),button('Export manifest',self.manifest)))
        self.selected_mark_info=QLabel('Marked: 0')
        layout.addLayout(row(button('Deselect marked',self.deselect_marked),button('Deselect episode',self.deselect_episode_action),
                             button('Deselect all',self.deselect_all),button('Clear marks',self.clear_marks),
                             button('Undo selection',self.undo_selection),self.selected_mark_info))
        self.selected_gallery=VirtualGallery(self.thumb_cache,self.selected_keys)
        self.selected_gallery.toggle.connect(self.toggle_frame)
        self.selected_gallery.set_many.connect(self.set_frames)
        self.selected_gallery.marks_changed.connect(self.update_mark_info)
        self.selected_gallery.preview.connect(self.preview_frame)
        self.selected_gallery.badge_fn=self.frame_badges;self.selected_gallery.focus_changed.connect(self.update_bars)
        layout.addWidget(self.selected_gallery,1)
        layout.addWidget(QLabel('Selected frames from all episodes appear together. Click or drag over thumbnails to deselect them; Shift+click = range; '
                                'Ctrl+click = mark several, then Deselect marked (Delete). Deselecting never deletes PNGs or crops.'))


    def make_capture_tab(self):
        layout=self.tab('5  mpv / Capture')
        layout.addWidget(QLabel('Capture processes all frames in Selected, regardless of the project table checkboxes.'))
        group=QGroupBox('Original-frame capture');group.setMaximumWidth(680);form=QFormLayout(group)
        self.engine=QComboBox();self.engine.addItem('FFmpeg • frame index','ffmpeg');self.engine.addItem('mpv • parallel precise seek','mpv')
        self.engine.setCurrentIndex(1)
        self.depth=QComboBox();self.depth.addItems(['8','16'])
        self.png_compression=spin(0,9,9)
        self.png_compression.setToolTip('0–9. Recommended: 9. Smaller lossless PNG files take longer to encode; pixel quality is unchanged.')
        form.addRow('Engine',self.engine);form.addRow('PNG bit depth',self.depth);form.addRow('PNG compression',self.png_compression)
        layout.addWidget(group)
        layout.addLayout(row(button('Capture all Selected',self.run_capture),button('View Selected',lambda:self.tabs.setCurrentIndex(3)),
                             button('Deselect episodes',self.deselect_queue_episodes),
                             button('Open Capture folder',lambda:self.open_output('captures'))))
        self.capture_summary=QLabel('No selection yet.');layout.addWidget(self.capture_summary)
        self.capture_queue=QTableWidget(0,4)
        self.capture_queue.setHorizontalHeaderLabels(['Season','Episode','Selected','PNG available'])
        self.capture_queue.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.capture_queue.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.capture_queue.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.capture_queue.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.capture_queue,1)
        layout.addWidget(QLabel('Ctrl/Shift-click rows in the table, then Deselect episodes to drop every selected frame of those episodes.\n'
                               'Resume skips valid PNGs with matching engine and bit depth. Deselecting never deletes existing PNGs or crops.\n'
                               'mpv uses the supplied script: precise seek to source frame / FPS, one PNG per process.'))


    def make_crop_tab(self):
        layout = self.tab('6  Cropper')
        layout.addWidget(self.new_bar())
        self.crop_video = QComboBox()
        self.crop_info = QLabel('Not loaded')
        self.include_archived=QCheckBox('Include deselected PNGs')
        self.include_archived.toggled.connect(lambda _:self.load_captures(0) if self.root and not self.task else None)
        layout.addWidget(self.include_archived)
        layout.addLayout(row('Episode',self.crop_video,button('Load PNGs',lambda:self.load_captures(0)),
                             button('◀ List',lambda:self.load_captures(self.crop_page-1)),
                             button('List ▶',lambda:self.load_captures(self.crop_page+1)),self.crop_info))
        self.aspect = QComboBox()
        self.aspect.addItems(['Free','1:1','4:3','3:4','16:9','9:16','3:2','2:3','Custom'])
        self.aw,self.ah = spin(1,100,16),spin(1,100,9)
        self.aw.setToolTip('1–100. Recommended: 16 for a custom 16:9 ratio. Applies when Aspect is set to Custom.')
        self.ah.setToolTip('1–100. Recommended: 9 for a custom 16:9 ratio. Applies when Aspect is set to Custom.')
        self.snap = QComboBox()
        self.snap.addItems(['4','8','16','32','64','1'])
        self.remember_box = QCheckBox('Remember rectangle')
        self.remember_box.setChecked(True)
        layout.addLayout(row('Aspect',self.aspect,'W',self.aw,'H',self.ah,'Snap px',self.snap,self.remember_box))
        self.crop_width,self.crop_height=spin(1,16384,960),spin(1,16384,540)
        self.crop_width.setToolTip('1–16384 px. Enter the exact desired size and click Apply size; snap does not round these values.')
        self.crop_height.setToolTip('1–16384 px. Enter the exact desired size and click Apply size; snap does not round these values.')
        self.anti_duplicate=QCheckBox('Prevent identical crops')
        self.anti_duplicate.setToolTip('Off by default. Rejects a crop rectangle already saved for the same frame; other rectangles remain allowed.')
        layout.addLayout(row('Width px',self.crop_width,'Height px',self.crop_height,
                             button('Apply size',self.apply_crop_size),
                             button('Align bottom',lambda:self.align_crop('bottom')),
                             button('Align right',lambda:self.align_crop('right')),
                             self.anti_duplicate))
        layout.addLayout(row(QLabel('Crops are saved as *_cropped.png; the original captured PNG is preserved.'),
                             button('Open Cropper folder',lambda:self.open_output('crops'))))
        split = QSplitter()
        self.capture_list = QListWidget()
        self.capture_list.setMaximumWidth(350)
        self.capture_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.capture_list.setToolTip('Ctrl/Shift-click to highlight several PNGs, then Deselect frames (Delete) to remove them from Selected.')
        self.capture_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.capture_list.currentRowChanged.connect(self.select_capture)
        split.addWidget(self.capture_list)
        self.canvas = CropCanvas()
        split.addWidget(self.canvas)
        split.setStretchFactor(1,1)
        layout.addWidget(split,1)
        self.crop_dimensions = QLabel('Drag to choose a crop area.')
        layout.addWidget(self.crop_dimensions)
        layout.addLayout(row(button('◀ Previous',lambda:self.navigate_crop(-1)),
                             button('Next ▶',lambda:self.navigate_crop(1)),
                             button('Reset rectangle',self.canvas.reset),button('Undo rectangle',self.canvas.undo),
                             button('Tag crop…',self.crop_tag_dialog),button('Deselect frames',self.deselect_crop_frames),
                             button('Save crop',lambda:self.save_crop(False)),
                             button('Save and next',lambda:self.save_crop(True))))
        self.canvas.changed.connect(self.update_crop_info)
        for w in [self.aspect,self.snap]:
            w.currentTextChanged.connect(self.crop_settings)
        self.aw.valueChanged.connect(self.crop_settings)
        self.ah.valueChanged.connect(self.crop_settings)
        self.crop_settings()

    def make_settings_tab(self):
        layout = self.tab('7  Settings')
        self.ffmpeg_path = QLineEdit(str(self.settings.value('ffmpeg','ffmpeg')))
        self.ffprobe_path = QLineEdit(str(self.settings.value('ffprobe','ffprobe')))
        self.mpv_path = QLineEdit(str(self.settings.value('mpv','mpv')))
        for edit in (self.ffmpeg_path,self.ffprobe_path,self.mpv_path):
            edit.setMinimumWidth(340);edit.setMaximumWidth(650)
        form = QFormLayout()
        for title,w in [('FFmpeg',self.ffmpeg_path),('FFprobe',self.ffprobe_path),('mpv',self.mpv_path)]:
            form.addRow(title,row(w,button('Browse .exe',lambda checked=False,w=w:self.pick_exe(w))))
        self.workers = spin(1,4,int(self.settings.value('workers',1)))
        self.threads = spin(1,64,int(self.settings.value('threads',min(64,os.cpu_count() or 8))))
        self.scroll_speed = spin(120,4000,int(self.settings.value('scroll_speed',600)))
        for numeric in (self.workers,self.threads,self.scroll_speed):numeric.setMaximumWidth(190)
        self.scroll_speed.setSuffix(' px/takik')
        self.scroll_speed.setToolTip('120–4000 pixels per mouse wheel notch. Recommended: 480–960; default: 600. Touchpads retain smooth scrolling.')
        self.scroll_speed.valueChanged.connect(self.set_scroll_speed)
        self.set_scroll_speed(self.scroll_speed.value())
        self.workers.setToolTip('1–4. Recommended: 1 for HDDs or 2 for SSDs. Sets the number of episodes captured concurrently.')
        self.threads.setToolTip('1–64. For mpv: simultaneous single-frame capture processes. Recommended: 8–16. For FFmpeg: decoding threads.')
        self.theme = QComboBox()
        self.theme.addItems(THEMES)
        self.theme.setMaximumWidth(220)
        self.theme.setCurrentText(str(self.settings.value('theme','Midnight')))
        self.theme.currentTextChanged.connect(self.apply_theme)
        self.output_edits={kind:QLineEdit() for kind in core.OUTPUT_DEFAULTS}
        self.folder_templates={kind:QLineEdit(core.EPISODE_FOLDER_DEFAULT) for kind in core.OUTPUT_DEFAULTS}
        for kind,label in [('proxies','Proxy folder'),('captures','Capture folder'),('crops','Cropper folder')]:
            edit=self.output_edits[kind]
            edit.setText(core.OUTPUT_DEFAULTS[kind]);edit.setMaximumWidth(300)
            edit.setToolTip('One folder name within the project. Choose distinct names. Save settings to apply to new outputs; existing files stay in place.')
            form.addRow(label,edit)
            template=self.folder_templates[kind]
            template.setMaximumWidth(450)
            template.setToolTip('Episode subfolder template. Default: {project} - {season} - {ep}. Available: {project}, {season}, {episode}, {ep} (E05 for numbers, the label itself for names such as UNK01 or NCOP), {id}. IDs disambiguate duplicate labels.')
            form.addRow('Episode folder format: '+label,template)
        self.folder_example=QLabel()
        for template in self.folder_templates.values():template.textChanged.connect(self.preview_folder_templates)
        self.preview_folder_templates()
        form.addRow('Parallel Capture episodes',self.workers)
        form.addRow('Capture parallel processes / FFmpeg threads',self.threads)
        form.addRow('Gallery scroll speed',self.scroll_speed)
        form.addRow('Theme',self.theme)
        layout.addLayout(form)
        layout.addWidget(self.folder_example)
        layout.addLayout(row(button('HDD / light preset',lambda:self.preset(1,4)),
                             button('SSD / balanced preset',lambda:self.preset(2,4)),
                             button('Save settings',self.save_settings),
                             button('Reorganize existing outputs',self.reorganize_project_outputs),
                             button('Check tools',self.check_tools)))
        layout.addWidget(QLabel('Reorganize recorded episode output folders to the current template without re-encoding. Existing destinations and missing source files abort the operation without overwriting results.'))
        layout.addWidget(QLabel('These settings apply to Capture. Proxy process limits are set on the Proxy tab (default: 8).\n'
                               'Library and filter threads may increase the actual thread count; this is not a CPU utilization limit.\n'
                               'mpv uses timestamp seeking; FFmpeg retains sequential frame-index capture.'))
        layout.addStretch()

    def make_frames_tab(self):
        layout = self.tab('8  Frame Numbers')
        layout.addWidget(QLabel('Displayed frame = source frame + episode shift. Capture and crop retain the source index.'))
        self.frame_scope = QComboBox()
        self.frame_scope.setMinimumWidth(420)
        layout.addLayout(row('Scope', self.frame_scope))
        self.frame_delta = spin(-999999999,999999999,10)
        self.frame_delta.setToolTip('Signed change to the displayed frame numbers of every frame in the selected episodes.')
        layout.addLayout(row('Shift by',self.frame_delta,button('Shift frames',self.shift_frames)))
        self.frame_import_mode = QComboBox()
        self.frame_import_mode.addItem('Add to existing selection','add')
        self.frame_import_mode.addItem('Replace selection in file episodes','replace')
        layout.addLayout(row(button('Export frames',self.export_frames),button('Import frames',self.import_frames),
                             'Import mode',self.frame_import_mode))
        layout.addWidget(QLabel('JSON and TXT include multiple episodes and zero-based displayed frame numbers. '
                                'Export includes empty episodes. Import validates every entry before saving. '
                                'Unmatched or ambiguous episodes and frames without proxies cause an error.'))
        layout.addWidget(QLabel('The shift changes labels only. Existing proxy/PNG/crop filenames remain tied to the source frame. '
                                'Select All episodes or a season to shift an entire season at once.'))
        layout.addStretch()

    def refresh_frame_scope(self):
        if not hasattr(self,'frame_scope'): return
        previous=self.frame_scope.currentData()
        self.frame_scope.blockSignals(True)
        self.frame_scope.clear()
        self.frame_scope.addItem('All episodes',('all',None))
        for season in sorted({v['season'] for v in self.videos},key=core.natural_key):
            self.frame_scope.addItem(f'Season {season}',('season',season))
        for v in self.videos:
            self.frame_scope.addItem(f'{v["season"]} E{v["episode"]} • {Path(v["path"]).name}  (shift {v["frame_offset"]:+d})',('video',v['id']))
        index=self.frame_scope.findData(previous)
        self.frame_scope.setCurrentIndex(max(0,index))
        self.frame_scope.blockSignals(False)

    def scoped_video_ids(self):
        scope,value=self.frame_scope.currentData() or ('all',None)
        return [v['id'] for v in self.videos if scope=='all' or (scope=='season' and v['season']==value) or (scope=='video' and v['id']==value)]

    def frame_offset_for(self,vid):
        return next((v['frame_offset'] for v in self.videos if v['id']==vid),0)

    def frames_changed(self):
        self.gallery.set_entries(self.root,[])
        self.selected_gallery.set_entries(self.root,[])
        self.gallery_rows=[]
        def updated(entries):
            self.install_selection(entries)
            if self.tabs.currentIndex()==2:self.load_gallery(0)
            elif self.tabs.currentIndex()==5:self.load_captures(0)
        self.start_task('refresh frame labels',lambda j:core.rows(j.root,
            'SELECT f.*,v.season,v.episode,v.frame_offset FROM frames f JOIN videos v ON v.id=f.video WHERE f.selected=1'),
            updated,logged=False)

    def shift_frames(self):
        if not self.ready():return
        ids=self.scoped_video_ids();delta=self.frame_delta.value()
        if not ids or not delta:
            self.warn('Choose at least one episode and a nonzero shift.');return
        def completed(count):
            self.status.setText(f'Shifted {count} episode(s) by {delta:+d} frames.')
            self.frames_changed()
        self.start_task('shift frames',lambda j:frame_numbers.shift(j.root,ids,delta),completed,refresh=True)

    def export_frames(self):
        if not self.ready():return
        path,_=QFileDialog.getSaveFileName(self,'Export frame selection',str(self.root/'frame_selection.json'),
                                            'JSON (*.json);;Plain text (*.txt)')
        if not path:return
        ids=self.scoped_video_ids()
        self.start_task('export frames',lambda j:frame_numbers.export_data(j.root,path,ids),
                        lambda result:self.status.setText(f'Exported {result[1]} frames from {result[0]} episode(s): {path}'))

    def import_frames(self):
        if not self.ready():return
        path,_=QFileDialog.getOpenFileName(self,'Import frame selection',str(self.root),
                                            'Frame selection (*.json *.txt)')
        if not path:return
        mode=self.frame_import_mode.currentData()
        def completed(result):
            self.status.setText(f'Imported {result[1]} frames across {result[0]} episode(s).')
            self.frames_changed()
        self.start_task('import frames',lambda j:frame_numbers.import_data(j.root,path,mode),completed,refresh=True)

    def apply_theme(self,name):
        bg,panel,fg,accent,border = THEMES[name]
        self.setStyleSheet(f'''
            QWidget {{background:{bg};color:{fg};font-family:"Segoe UI",sans-serif;font-size:13px;}}
            QLabel#title {{font-size:18px;font-weight:600;padding:9px;}}
            QPushButton {{background:{panel};border:1px solid {border};border-radius:6px;padding:4px 9px;}}
            QPushButton:hover {{border-color:{accent};color:{accent};}}
            QPushButton:disabled {{color:#777;border-color:{border};}}
            QLineEdit,QSpinBox,QComboBox,QPlainTextEdit,QListWidget,QTableWidget {{background:{panel};border:1px solid {border};border-radius:4px;padding:4px;selection-background-color:{accent};selection-color:{bg};}}
            QTableWidget {{alternate-background-color:{bg};}}
            QHeaderView::section {{background:{panel};padding:7px;border:0;border-bottom:1px solid {border};}}
            QTabWidget::pane {{border:1px solid {border};border-radius:6px;}}
            QTabBar::tab {{background:{panel};padding:8px 12px;margin-right:3px;}}
            QTabBar::tab:selected {{color:{accent};border-bottom:3px solid {accent};}}
            QGroupBox {{border:1px solid {border};border-radius:6px;margin-top:18px;padding-top:14px;}}
            QGroupBox::title {{subcontrol-origin:margin;left:12px;color:{accent};}}
            QProgressBar {{border:1px solid {border};border-radius:4px;max-height:18px;text-align:center;}}
            QProgressBar::chunk {{background:{accent};}}
        ''')

    def preset(self,workers,threads):
        self.workers.setValue(workers)
        self.threads.setValue(threads)

    def pick_exe(self,edit):
        path,_ = QFileDialog.getOpenFileName(self,'Select an executable',filter='Executable (*.exe);;All files (*)')
        if path:
            edit.setText(path)

    def pick_folder(self,edit):
        path=QFileDialog.getExistingDirectory(self,'Temporary folder on SSD',edit.text())
        if path:edit.setText(path)

    def set_scroll_speed(self,value):
        self.gallery.set_scroll_speed(value)
        self.selected_gallery.set_scroll_speed(value)
        self.capture_list.verticalScrollBar().setSingleStep(value)

    def tools(self):
        return core.Tools(self.ffmpeg_path.text().strip().strip('"'),self.ffprobe_path.text().strip().strip('"'),self.mpv_path.text().strip().strip('"'))

    def save_settings(self):
        names={kind:w.text() for kind,w in self.output_edits.items()}
        templates={kind:w.text() for kind,w in self.folder_templates.items()}
        try:
            core.validate_output_names(names)
            for template in templates.values():core.validate_episode_template(template)
            if self.root:
                if self.task:raise ValueError('Wait until the current task finishes before changing output folders.')
                core.save_output_configuration(self.root,names,templates)
        except (ValueError,OSError,sqlite3.Error) as e:
            self.warn(str(e));return False
        for key,value in {'ffmpeg':self.ffmpeg_path.text(),'ffprobe':self.ffprobe_path.text(),
            'mpv':self.mpv_path.text(),'workers':self.workers.value(),'threads':self.threads.value(),
            'theme':self.theme.currentText(),'interval':self.interval.value(),'divisor':self.divisor.value(),
            'proxy_quality_v3':self.quality.value(),'proxy_threads_v2':self.proxy_threads.value(),
            'proxy_ram_mib':self.proxy_ram.value(),'scroll_speed':self.scroll_speed.value()}.items():
            self.settings.setValue(key,value)
        self.status.setText('Settings saved.')
        return True

    def preview_folder_templates(self):
        examples=[]
        for kind,edit in self.folder_templates.items():
            try:
                core.validate_episode_template(edit.text())
                sample=core.template_sample(edit.text(),project='MushokuS1',season='S01',episode='00',vid='a1b2c3')
            except ValueError:
                sample='Invalid template'
            examples.append(f'{kind}: {sample}')
        self.folder_example.setText('Example subfolder → '+'  |  '.join(examples))

    def reorganize_project_outputs(self):
        if not self.ready() or not self.save_settings():return
        def finished(count):
            self.thumb_cache.invalidate()
            self.gallery.set_entries(self.root,[])
            self.selected_gallery.set_entries(self.root,[])
            self.capture_list.clear();self.current_crop=None
            self.reload_selection()
            self.log.appendPlainText(f'Reorganization complete: {count} episode folders moved; image paths updated.')
        self.start_task('reorganizing existing outputs',core.reorganize_outputs,finished,refresh=True)

    def warn(self,msg):
        QMessageBox.warning(self,'Anime Frame Studio',msg)

    def ready(self):
        if self.task:
            return False
        if not self.root:
            self.warn('Create or open a project first.')
            return False
        return True

    def new_project(self):
        if self.task:
            return
        parent = QFileDialog.getExistingDirectory(self,'Choose the parent folder for the project (for example: E:\\Dataset\\Ext)',
                                                 str(self.settings.value('project_parent',str(Path.home()))))
        if not parent:
            return
        name,ok = QInputDialog.getText(self,'Anime project name','New project folder name (example: MushokuS1):')
        if not ok:return
        try:
            path=core.create_project(parent,name)
        except (ValueError,OSError) as exc:
            self.warn(str(exc));return
        self.settings.setValue('project_parent',str(Path(parent).resolve()))
        self.attach_project(path)

    def open_project(self):
        path = QFileDialog.getExistingDirectory(self,'Select a folder containing project.sqlite3',
                                                 str(self.settings.value('project_parent',str(Path.home()))))
        if path:
            if not (Path(path)/'project.sqlite3').is_file():
                self.warn('Tidak ditemukan project.sqlite3.')
                return
            self.attach_project(path)

    def refresh_recent_projects(self):
        saved=self.settings.value('recent_projects',[])
        if isinstance(saved,str):saved=[saved] if saved else []
        self.project_recent.clear()
        for raw in saved:
            path=Path(raw)
            if (path/'project.sqlite3').is_file():
                self.project_recent.addItem(f'{path.name}  •  {path}',str(path))
                self.project_recent.setItemData(self.project_recent.count()-1,str(path),Qt.ItemDataRole.ToolTipRole)

    def open_recent_project(self):
        path=self.project_recent.currentData()
        if not path:
            self.warn('No recent projects. Use Open project [F3].');return
        if not (Path(path)/'project.sqlite3').is_file():
            self.warn('Project no longer exists: '+path)
            self.refresh_recent_projects();return
        self.attach_project(path)

    def attach_project(self,path,title=None):
        if self.tag_writer and not self.tag_writer.empty.is_set():
            self.status.setText('Waiting for tags to save before switching projects…')
            QTimer.singleShot(100,lambda:self.attach_project(path,title));return
        if self.tag_writer and self.tag_writer.fault:
            self.warn('Refresh Selected to restore saved tags before switching projects.');return
        if self.writer and not self.writer.empty.is_set():
            self.status.setText('Waiting for selections to save before switching projects…')
            QTimer.singleShot(100,lambda:self.attach_project(path,title));return
        if self.writer and self.writer.fault:
            self.warn('Refresh Selected to restore saved selections before switching projects.');return
        try:
            path = Path(path).resolve()
            if self.root == path:
                return
            lock = QLockFile(str(path/'studio.lock'))
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                self.warn('Proyek sedang dibuka aplikasi lain. Tutup aplikasi tersebut dahulu.')
                return
            core.init_project(path,title)
            if self.lockfile:
                self.lockfile.unlock()
            self.lockfile = lock
            if self.writer:
                self.writer.flush()
                self.writer.shutdown();self.writer.wait(2000)
            self.root = path
            self.settings.setValue('project_parent',str(path.parent))
            recent=self.settings.value('recent_projects',[])
            if isinstance(recent,str):recent=[recent] if recent else []
            self.settings.setValue('recent_projects',[str(path)]+[p for p in recent if p!=str(path)][:19])
            self.refresh_recent_projects()
            index=self.project_recent.findData(str(path))
            if index>=0:self.project_recent.setCurrentIndex(index)
            for kind,name in core.output_names(path).items():
                self.output_edits[kind].setText(name)
                self.folder_templates[kind].setText(core.episode_template(path,kind))
            self.selected_keys.clear();self.selected_frames.clear();self.sel_undo=[]
            self.tag_map={};self.characters=[];self.char_by_id={};self.tag_undo=[]
            if self.tag_writer:
                self.tag_writer.flush();self.tag_writer.shutdown();self.tag_writer.wait(2000)
            self.tag_writer=TagWriter(path)
            self.tag_writer.acknowledged.connect(self.tag_ack)
            self.writer=SelectionWriter(path)
            self.writer.acknowledged.connect(self.selection_ack)
            title = core.rows(path,"SELECT value FROM meta WHERE key='title'")[0]['value']
            self.project_label.setText('Anime Frame Studio    /    '+title)
            self.gallery.set_entries(path,[])
            self.selected_gallery.set_entries(path,[])
            self.capture_list.clear()
            self.gallery_rows=[]
            self.crop_rows=[]
            self.current_crop=None
            self.canvas.pixmap=QPixmap()
            self.canvas.box=None
            self.canvas.update()
            self.refresh_videos()
            self.start_task('loading project',lambda j:self.video_summary(j.root),
                            lambda snapshot:self.after_project_load(snapshot),logged=False)
            self.status.setText(str(path))
        except Exception as e:
            self.warn(str(e))

    def start_task(self,label,fn,callback=None,logged=True,refresh=False):
        if not self.ready():
            return
        self.header.setEnabled(False)
        self.tabs.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.update_bars()
        self.progress.setRange(0,0)
        self.status.setText(label+'…')
        def work(job):
            if self.writer:
                self.writer.flush(job)
            if self.tag_writer:
                self.tag_writer.flush(job)
            result = fn(job)
            return (result,self.video_summary(job.root)) if refresh else result
        task = Task(self.root,label,work,logged)
        self.task = task
        result_box = []
        errors = []
        task.message.connect(self.log.appendPlainText)
        task.result.connect(result_box.append)
        task.error.connect(errors.append)
        def done():
            self.task=None
            self.header.setEnabled(True)
            self.tabs.setEnabled(True)
            self.cancel_button.setEnabled(False)
            self.progress.setRange(0,1)
            self.progress.setValue(1 if result_box else 0)
            outcome=result_box[0][0] if (refresh and result_box) else (result_box[0] if result_box else None)
            if isinstance(outcome,OpResult):
                self.status.setText(f'{label} {outcome.status}')
            else:
                self.status.setText(label+(' completed' if result_box else ' canceled / failed'))
            self.update_bars()
            if refresh:
                if result_box:
                    result,snapshot=result_box[0]
                    result_box[0]=result
                    self.refresh_videos(snapshot)
                else:
                    # A stopped operation can leave a valid prefix; load stats in another worker.
                    self.start_task('loading status',lambda j:self.video_summary(j.root),
                                    lambda snapshot:self.refresh_videos(snapshot),logged=False)
            if errors:
                self.warn(errors[0][-5000:])
            if result_box and callback:
                callback(result_box[0])
            task.deleteLater()
        task.finished.connect(done)
        task.start()

    def cancel_job(self):
        if self.task:
            self.task.stop()
            self.cancel_button.setEnabled(False)
            self.status.setText('Stopping tasks and saving valid indices…')

    def add_folder(self):
        if not self.ready():
            return
        path = QFileDialog.getExistingDirectory(self,'Select the season video folder')
        if not path:
            return
        tools,recursive,season = self.tools(),self.recursive.isChecked(),self.season_default.text()
        def work(j):
            added=core.import_folder(j,path,recursive,season,tools)
            result=OpResult(ok=added)
            for name,reason in getattr(j,'import_failures',[]):result.fail(name,reason,'AFS-IMP-001')
            return result
        self.start_task('impor',work,lambda r:self.show_result('Impor',r) if r.failed else None,refresh=True)

    @staticmethod
    def video_summary(root):
        return core.rows(root,'''SELECT v.*,COUNT(f.n) AS proxies,
            COALESCE(SUM(f.selected),0) AS picked FROM videos v
            LEFT JOIN frames f ON f.video=v.id GROUP BY v.id''')

    def refresh_videos(self,snapshot=None):
        if not self.root:
            return
        checked = self.checked_ids() if self.table.rowCount() else set()
        known = {v['id'] for v in self.videos}
        cached={v['id']:v for v in self.videos}
        self.videos = snapshot if snapshot is not None else core.rows(self.root,'SELECT * FROM videos')
        for v in self.videos:
            v.setdefault('proxies',cached.get(v['id'],{}).get('proxies',0))
            v.setdefault('picked',cached.get(v['id'],{}).get('picked',0))
        self.videos.sort(key=lambda v:(core.natural_key(v['season']),core.natural_key(v['episode']),core.natural_key(v['path'])))
        counts={}
        for v in self.videos:counts[v['season']]=counts.get(v['season'],0)+1
        seasons=', '.join(f'{name}: {count}' for name,count in sorted(counts.items(),key=lambda item:core.natural_key(item[0])))
        compact=', '.join(f'{name}: {count}' for name,count in sorted(counts.items(),key=lambda item:core.natural_key(item[0]))[:4])
        if len(counts)>4:compact+='…'
        self.season_summary.setText(f'{len(self.videos)} video • {len(counts)} season'+(f' • {compact}' if compact else ''))
        self.season_summary.setToolTip('Episodes per season in the current project: '+seasons)
        self.table.setRowCount(len(self.videos))
        for i,v in enumerate(self.videos):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable|Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Checked if v['id'] in checked or v['id'] not in known else Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole,v['id'])
            self.table.setItem(i,0,check)
            vals = [v['season'],v['episode'],v['guess'],Path(v['path']).name,
                    f'{v["width"]}×{v["height"]} {v["pix_fmt"]}',f'{v["proxies"]} / ✓ {v["picked"]}',{'proxy selesai':'proxy complete','proxy berjalan':'proxy running','proxy dihentikan':'proxy canceled','baru':'new'}.get(v['status'],v['status']),f'{v["frame_offset"]:+d}']
            for col,val in enumerate(vals,1):
                item=QTableWidgetItem(str(val))
                if col not in (1,2):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setToolTip(v['path'] if col==4 else str(val))
                self.table.setItem(i,col,item)
        for combo in [self.gallery_video,self.crop_video]:
            previous=combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            if combo is self.crop_video:
                combo.addItem('Semua episode','')
            for v in self.videos:
                combo.addItem(f'{v["season"]} E{v["episode"] or "?"} • {Path(v["path"]).name}',v['id'])
            idx=combo.findData(previous)
            combo.setCurrentIndex(max(0,idx))
            combo.blockSignals(False)
        self.refresh_frame_scope()
        for col in [0,1,2,3,5,6,7,8]:
            self.table.resizeColumnToContents(col)

    def checked_ids(self):
        return {self.table.item(i,0).data(Qt.ItemDataRole.UserRole) for i in range(self.table.rowCount())
                if self.table.item(i,0) and self.table.item(i,0).checkState()==Qt.CheckState.Checked}

    def check_all(self,value):
        for i in range(self.table.rowCount()):
            self.table.item(i,0).setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)

    def save_labels(self):
        if not self.ready():
            return False
        with core.connect(self.root) as c:
            for i in range(self.table.rowCount()):
                vid=self.table.item(i,0).data(Qt.ItemDataRole.UserRole)
                season=self.table.item(i,1).text().strip() or 'S01'
                ep=self.table.item(i,2).text().strip()
                c.execute('UPDATE videos SET season=?,episode=? WHERE id=?',(season,ep,vid))
        self.refresh_videos()
        self.sync_selected_view()
        self.status.setText('Labels saved. Existing output files retain their previous names.')
        return True

    def chosen_videos(self):
        if not self.save_labels():
            return []
        ids=self.checked_ids()
        videos=[v for v in self.videos if v['id'] in ids]
        if not videos:
            self.warn('Centang minimal satu episode di tab Proyek.')
        return videos

    def run_proxy(self):
        videos=self.chosen_videos()
        if not videos:return
        resolved=core.ensure_episode_labels(self.root,videos)
        if resolved:
            ids={v['id'] for v in videos}
            self.refresh_videos()
            videos=[v for v in self.videos if v['id'] in ids]
            self.status.setText('Label episode otomatis: '+', '.join(f'{name} → {ep}' for name,ep in resolved[:3])+'. Periksa di tab Project.')
        opts=core.ProxyOptions(interval=self.interval.value(),divisor=self.divisor.value(),quality=self.quality.value(),
                               threads=self.proxy_threads.value(),ram_mib=self.proxy_ram.value())
        tools=self.tools()
        if not self.save_settings():return
        self.start_task('proxy segments',lambda j:core.proxy_queue(j,videos,opts,tools),
                        lambda _:self.proxy_done(),refresh=True)

    def proxy_done(self):
        self.thumb_cache.invalidate()
        self.load_gallery(0)


    def run_capture(self):
        if not self.save_labels():return
        if not self.selected_keys:
            self.warn('Selected is empty. Select frames on the Selection tab first.');return
        resolved=core.ensure_episode_labels(self.root,core.selected_videos(self.root))
        if resolved:
            self.refresh_videos()
            self.sync_selected_view()
            self.status.setText('Episode label assigned automatically: '+', '.join(f'{label} → {ep}' for label,ep in resolved[:3]))
        opts=core.CaptureOptions(self.engine.currentData(),int(self.depth.currentText()),self.png_compression.value(),
                                 self.threads.value(),self.workers.value())
        tools=self.tools()
        def work(job):
            videos=core.selected_videos(job.root)
            core.parallel_videos(job,videos,core.capture_video,opts,tools)
            return core.rows(job.root,"SELECT f.*,v.season,v.episode,v.frame_offset FROM frames f JOIN videos v ON v.id=f.video WHERE f.selected=1")
        self.start_task('capture-Selected',work,lambda entries:self.capture_done(entries),refresh=True)

    def capture_done(self,entries):
        self.install_selection(entries)
        if self.tabs.currentIndex()==5:self.load_captures(0)
        else:self.tabs.setCurrentIndex(5)


    def page_query(self,vid,picked=False,png=False):
        where=['1=1']
        args=[]
        if vid:
            where.append('f.video=?')
            args.append(vid)
        if picked:
            where.append('f.selected=1')
        if png:
            where.append('f.png IS NOT NULL')
        return ' AND '.join(where),args

    def load_gallery(self,page=None):
        if not self.ready():return
        vid=self.gallery_video.currentData()
        if not vid:return
        page=max(0,self.gallery_page if page is None else page);unpaged=self.no_pages.isChecked()
        def work(job):
            total=core.rows(job.root,'SELECT COUNT(*) AS cnt FROM frames WHERE video=?',(vid,))[0]['cnt']
            p=0 if unpaged else min(page,max(0,(total-1)//PAGE_SIZE))
            sql='SELECT f.*,v.season,v.episode,v.frame_offset FROM frames f JOIN videos v ON v.id=f.video WHERE f.video=? ORDER BY f.n'
            args=[vid]
            if not unpaged:sql+=' LIMIT ? OFFSET ?';args += [PAGE_SIZE,p*PAGE_SIZE]
            return core.rows(job.root,sql,args),total,p
        def show(result):
            found,total,p=result;self.gallery_rows=found;self.gallery_page=p
            self.gallery.set_entries(self.root,found)
            self.prev_page_button.setEnabled(not unpaged and p>0)
            self.next_page_button.setEnabled(not unpaged and (p+1)*PAGE_SIZE<total)
            self.page_info.setText(f'{total:,} frame • '+('scroll entire episode' if unpaged else f'page {p+1}/{max(1,math.ceil(total/PAGE_SIZE))}'))
        self.start_task('loading gallery',work,show,logged=False)


    def gallery_next(self,direction):
        self.load_gallery(self.gallery_page+direction)

    def jump_to_frame(self):
        if not self.ready():return
        vid=self.gallery_video.currentData();n=self.jump_frame.value()-self.frame_offset_for(vid)
        if not vid:return
        if self.no_pages.isChecked():
            import bisect
            index=bisect.bisect_left([f['n'] for f in self.gallery_rows],n)
            self.gallery.ensure_index(index);return
        self.start_task('mencari frame',lambda j:core.rows(j.root,'SELECT COUNT(*) AS cnt FROM frames WHERE video=? AND n<?',(vid,n))[0]['cnt'],
                        lambda count:self.load_gallery(count//PAGE_SIZE),logged=False)


    def confirm(self,text):
        return QMessageBox.question(self,'Konfirmasi',text,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No)==QMessageBox.StandardButton.Yes

    # ---- bulk select / deselect ---------------------------------------------------------------
    def view_for_tab(self):
        return self.selected_gallery if self.tabs.currentIndex()==3 else self.gallery

    def targets(self,view):
        """Marked images, or the focused image when nothing is marked."""
        frames=view.marked_entries()
        if frames:return frames
        current=view.current()
        return [current] if current else []

    def update_mark_info(self):
        for label,view in ((getattr(self,'sel_mark_info',None),self.gallery),(getattr(self,'selected_mark_info',None),self.selected_gallery)):
            if label is not None:label.setText(f'Marked: {len(view.marked)}')

    def clear_marks(self):
        self.view_for_tab().clear_marks()

    def _put_selection(self,frame,value):
        key=(frame['video'],frame['n'])
        if value:
            self.selected_keys.add(key);self.selected_frames[key]=frame
        else:
            self.selected_keys.discard(key);self.selected_frames.pop(key,None)
        self.writer.put(key,bool(value))

    def _selection_changed(self):
        self.gallery.viewport().update()
        self.selected_gallery.viewport().update()
        self.selected_info.setText(f'{len(self.selected_keys):,} images • saving…')
        self.selection_timer.start(30)

    def set_frames(self,frames,value,merge=False):
        """Select or deselect many frames in one step (one undo entry). Returns how many actually changed."""
        if self.task or not self.writer:return 0
        value=bool(value);changes=[]
        for frame in frames:
            if ((frame['video'],frame['n']) in self.selected_keys)==value:continue
            changes.append((frame,not value));self._put_selection(frame,value)
        if not changes:return 0
        if merge and self.sel_undo:self.sel_undo[-1].extend(changes)
        else:
            self.sel_undo.append(changes);del self.sel_undo[:-100]
        self._selection_changed()
        return len(changes)

    def toggle_frame(self,frame):
        self.set_frames([frame],(frame['video'],frame['n']) not in self.selected_keys)

    def undo_selection(self):
        if self.task or not self.writer:return
        if not self.sel_undo:
            self.status.setText('Tidak ada perubahan seleksi yang bisa diurungkan.');return
        changes=self.sel_undo.pop()
        for frame,old in reversed(changes):self._put_selection(frame,old)
        self._selection_changed()
        self.status.setText(f'Diurungkan: {len(changes):,} frame dikembalikan.')

    def _apply_marked(self,view,value):
        frames=self.targets(view)
        if not frames:
            self.status.setText('Tidak ada gambar yang ditandai (Ctrl+klik) atau difokuskan.');return
        n=self.set_frames(frames,value);view.clear_marks()
        self.status.setText(f'{n:,} frame '+('dipilih.' if value else 'di-deselect.')+('' if n else ' (tidak ada perubahan)'))

    def select_marked(self):
        self._apply_marked(self.gallery,True)

    def deselect_marked(self):
        self._apply_marked(self.view_for_tab(),False)

    def select_page(self):
        n=self.set_frames(list(self.gallery.entries),True)
        self.status.setText(f'{n:,} frame dipilih pada daftar ini.')

    def deselect_page(self):
        n=self.set_frames(list(self.gallery.entries),False)
        self.status.setText(f'{n:,} frame di-deselect pada daftar ini.')

    def deselect_videos(self,vids,what):
        frames=[f for f in self.selected_frames.values() if f['video'] in vids]
        if not frames:
            self.status.setText('Tidak ada frame terpilih pada episode itu.');return
        if len(frames)>20 and not self.confirm(f'Deselect {len(frames):,} frame dari {what}?\nPNG dan crop yang sudah ada tidak dihapus. Bisa diurungkan dengan Undo selection.'):return
        n=self.set_frames(frames,False)
        self.status.setText(f'{n:,} frame di-deselect dari {what}.')

    def deselect_episode_action(self):
        if self.tabs.currentIndex()==2:
            vid=self.gallery_video.currentData();vids={vid} if vid else set()
        else:
            vids={f['video'] for f in self.targets(self.selected_gallery)}
        if not vids:
            self.status.setText('Pilih episode, atau fokus/tandai gambar dari episode yang dimaksud.');return
        self.deselect_videos(vids,f'{len(vids)} episode' if len(vids)>1 else 'episode ini')

    def deselect_all(self):
        frames=list(self.selected_frames.values())
        if not frames:
            self.status.setText('Tidak ada frame terpilih.');return
        if not self.confirm(f'Deselect SEMUA {len(frames):,} frame terpilih?\nPNG dan crop yang sudah ada tidak dihapus. Bisa diurungkan dengan Undo selection.'):return
        n=self.set_frames(frames,False)
        self.status.setText(f'{n:,} frame di-deselect.')

    def deselect_queue_episodes(self):
        rows=sorted({i.row() for i in self.capture_queue.selectedItems()})
        vids={self.capture_queue.item(r,0).data(Qt.ItemDataRole.UserRole) for r in rows if self.capture_queue.item(r,0)}-{None}
        if not vids:
            self.status.setText('Pilih satu atau beberapa baris episode pada tabel dahulu (Ctrl/Shift+klik).');return
        self.deselect_videos(vids,f'{len(vids)} episode')

    def deselect_crop_frames(self):
        rows=sorted({self.capture_list.row(i) for i in self.capture_list.selectedItems()})
        frames=[self.crop_rows[r] for r in rows if 0<=r<len(self.crop_rows)]
        if not frames:
            self.status.setText('Sorot satu atau beberapa PNG pada daftar dahulu (Ctrl/Shift+klik).');return
        n=self.set_frames(frames,False)
        if n:
            self.status.setText(f'{n:,} frame di-deselect (PNG dan crop tetap ada).')
            self.load_captures(self.crop_page,rows[0])


    def preview_proxy(self,item):
        self.preview_frame(item)


    def import_old_selection(self):
        if not self.ready():
            return
        vid=self.gallery_video.currentData()
        if not vid:
            self.warn('Select the matching episode first.')
            return
        folder=QFileDialog.getExistingDirectory(self,'Legacy selection folder: numeric filename = source frame index')
        if not folder:
            return
        offset,ok=QInputDialog.getInt(self,'Legacy index offset','Use 0 for the supplied proxy.py, or -1 if numbering starts at 1.\nAn offset cannot repair a legacy seek mapping error.',0,-1000000,1000000)
        if ok:
            self.start_task('importing legacy selection',lambda j:core.import_selection(j,vid,folder,offset),lambda _:self.load_gallery(),refresh=True)

    def load_captures(self,page=0,target_index=0):
        if not self.ready():
            return
        page=max(0,page)
        where,args=self.page_query(self.crop_video.currentData(),picked=not self.include_archived.isChecked(),png=True)
        def work(job):
            total=core.rows(job.root,'SELECT COUNT(*) AS cnt FROM frames f WHERE '+where,args)[0]['cnt']
            p=min(page,max(0,(total-1)//PAGE_SIZE))
            found=core.rows(job.root,'''SELECT f.*,v.season,v.episode,v.frame_offset,
                (SELECT COUNT(*) FROM crops c WHERE c.video=f.video AND c.n=f.n) AS crop_count
                FROM frames f JOIN videos v ON v.id=f.video
                WHERE '''+where+' ORDER BY v.season,v.episode,v.id,f.n LIMIT ? OFFSET ?',args+[PAGE_SIZE,p*PAGE_SIZE])
            return found,total,p
        def show(result):
            found,total,p=result
            self.crop_rows=found
            self.crop_page=p
            self.crop_total=total
            self.capture_list.blockSignals(True)
            self.capture_list.clear()
            for f in found:
                self.capture_list.addItem(self.crop_row_label(f))
            self.capture_list.blockSignals(False)
            self.crop_info.setText(f'{total} PNG • page {p+1}/{max(1,math.ceil(total/PAGE_SIZE))}')
            self.current_crop=None
            if found:
                self.capture_list.setCurrentRow(len(found)-1 if target_index<0 else min(target_index,len(found)-1))
            else:
                self.canvas.pixmap=QPixmap()
                self.canvas.box=None
                self.canvas.update()
        self.start_task('loading PNG list',work,show,logged=False)

    def select_capture(self,index):
        if index<0 or index>=len(self.crop_rows) or not self.ready():
            return
        f=self.crop_rows[index]
        self.current_crop=None
        self.canvas.pixmap=QPixmap();self.canvas.update()
        def work(job):
            reader=QImageReader(str(job.root/f['png']))
            img=reader.read()
            if img.isNull():
                raise RuntimeError(reader.errorString())
            return img
        def show(img):
            self.current_crop=f
            self.canvas.load(img,self.remember_box.isChecked())
            self.update_bars()
        self.start_task('membuka PNG',work,show,logged=False)

    def navigate_crop(self,direction):
        if self.task:return
        i=self.capture_list.currentRow()+direction
        if 0<=i<self.capture_list.count():self.capture_list.setCurrentRow(i)
        elif direction>0 and (self.crop_page+1)*PAGE_SIZE<getattr(self,'crop_total',0):self.load_captures(self.crop_page+1)
        elif direction<0 and self.crop_page>0:self.load_captures(self.crop_page-1,target_index=-1)
        else:self.status.setText('Reached the start or end of the crop list.')


    def crop_settings(self):
        if not hasattr(self,'canvas'):
            return
        text=self.aspect.currentText()
        self.aw.setEnabled(text=='Custom')
        self.ah.setEnabled(text=='Custom')
        self.canvas.aspect=None if text=='Free' else (self.aw.value(),self.ah.value()) if text=='Custom' else tuple(map(int,text.split(':')))
        self.canvas.snap=int(self.snap.currentText())
        # Existing box remains inspectable; rules apply when drawing/resizing the next box.

    def update_crop_info(self):
        b=self.canvas.box
        if b:
            self.crop_width.blockSignals(True);self.crop_height.blockSignals(True)
            self.crop_width.setValue(b[2]-b[0]);self.crop_height.setValue(b[3]-b[1])
            self.crop_width.blockSignals(False);self.crop_height.blockSignals(False)
        self.crop_dimensions.setText(f'Crop: ({b[0]}, {b[1]}) → ({b[2]}, {b[3]}) • {b[2]-b[0]} × {b[3]-b[1]} px'
                                     if b else 'No rectangle. Drag on the image; press Z to undo.')

    def crop_row_label(self,frame):
        suffix=f' • ✓ crop ×{frame["crop_count"]}' if frame.get('crop_count',0) else ''
        names=self.tag_names((frame['video'],frame['n']))
        suffix+=f' • 🏷 {names}' if names else ''
        return f'{frame["season"]} E{frame["episode"]} • f{frame["n"]+frame["frame_offset"]:08} • {frame["depth"]}b{suffix}'

    def apply_crop_size(self):
        if self.canvas.pixmap.isNull():
            self.warn('Load PNGs dahulu.');return
        w,h=self.crop_width.value(),self.crop_height.value()
        if w>self.canvas.iw or h>self.canvas.ih:
            self.warn(f'Maximum image size: {self.canvas.iw} × {self.canvas.ih} px.');return
        old=self.canvas.box
        x,y=(old[0],old[1]) if old else ((self.canvas.iw-w)//2,(self.canvas.ih-h)//2)
        x=max(0,min(x,self.canvas.iw-w));y=max(0,min(y,self.canvas.ih-h))
        self.canvas.history.append(old)
        self.canvas.box=x,y,x+w,y+h
        self.canvas.changed.emit();self.canvas.update()

    def align_crop(self,edge):
        if not self.canvas.box:return
        x,y,r,b=self.canvas.box
        self.canvas.history.append(self.canvas.box)
        if edge=='bottom':
            y,b=self.canvas.ih-(b-y),self.canvas.ih
        else:
            x,r=self.canvas.iw-(r-x),self.canvas.iw
        self.canvas.box=x,y,r,b
        self.canvas.changed.emit();self.canvas.update()

    def save_crop_shortcut(self):
        if self.tabs.currentIndex()==5:
            self.save_crop(False)

    def save_crop(self,next_image=False):
        if not self.ready() or not self.current_crop:
            return
        box=self.canvas.box
        if not box or box[2]<=box[0] or box[3]<=box[1]:
            self.warn('Draw a crop rectangle first.')
            return
        frame=dict(self.current_crop)
        folder=self.root/core.output_names(self.root)['crops']/core.episode_folder(self.root,frame,'crops')
        stem=Path(frame['png']).stem
        prevent_duplicate=self.anti_duplicate.isChecked()
        def work(job):
            if prevent_duplicate and core.rows(job.root,'SELECT id FROM crops WHERE video=? AND n=? AND box=? LIMIT 1',
                                               (frame['video'],frame['n'],json.dumps(box))):
                raise ValueError('This crop rectangle is already saved for this frame. Change it or disable Prevent identical crops.')
            reader=QImageReader(str(job.root/frame['png']))
            image=reader.read()
            if image.isNull():
                raise RuntimeError(reader.errorString())
            del reader
            x,y,r,b=box
            if not (0<=x<r<=image.width() and 0<=y<b<=image.height()):
                raise ValueError('Crop coordinates exceed the image bounds.')
            job.check()
            crop=image.copy(x,y,r-x,b-y)
            encoded=QBuffer()
            if not encoded.open(QIODevice.OpenModeFlag.WriteOnly):
                raise RuntimeError('Could not allocate the PNG crop buffer.')
            writer=QImageWriter(encoded,b'png')
            try:
                if not writer.write(crop):
                    raise RuntimeError(writer.errorString())
            finally:
                del writer
                encoded.close()
            payload=bytes(encoded.data())
            if core.png_header_data(payload)!=(r-x,b-y,frame['depth']):
                raise RuntimeError('Qt changed the PNG bit depth; the crop was not saved.')
            job.check()
            folder.mkdir(parents=True,exist_ok=True)
            number=1
            while True:
                dest=folder/(stem+'_cropped.png' if number==1 else f'{stem}_{number}_cropped.png')
                try:
                    output=dest.open('xb')
                except FileExistsError:
                    number+=1
                    continue
                try:
                    with output:
                        output.write(payload)
                    break
                except BaseException:
                    try:
                        dest.unlink(missing_ok=True)
                    except OSError as cleanup_error:
                        job.log(f'Could not remove an incomplete crop PNG: {dest}: {cleanup_error}')
                    raise
            cid=uuid.uuid4().hex[:12]
            relative=dest.relative_to(job.root).as_posix()
            with core.connect(job.root) as c:
                c.execute('INSERT INTO crops VALUES(?,?,?,?,?,?)',
                          (cid,frame['video'],frame['n'],relative,json.dumps(box),datetime.now().isoformat()))
            job.log('Crop tersimpan: '+str(dest))
            return str(dest)
        def saved(_):
            index=self.capture_list.currentRow()
            if 0<=index<len(self.crop_rows):
                self.crop_rows[index]['crop_count']+=1
                self.capture_list.item(index).setText(self.crop_row_label(self.crop_rows[index]))
                self.current_crop=self.crop_rows[index]
            if next_image:self.navigate_crop(1)
        self.start_task('crop',work,saved)

    def manifest(self):
        if self.save_labels():
            self.start_task('manifest',core.export_manifest,lambda path:self.status.setText('Tersimpan: '+path))

    def open_root(self):
        if self.root:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root)))

    def open_output(self,folder):
        if self.root:
            target=self.root/core.output_names(self.root).get(folder,folder)
            target.mkdir(parents=True,exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def check_tools(self):
        if not self.ready():
            return
        tools=self.tools()
        def work(job):
            reports=[]
            for name,path,arg in [('FFmpeg',tools.ffmpeg,'-version'),('FFprobe',tools.ffprobe,'-version'),('mpv',tools.mpv,'--version')]:
                try:
                    text=job.run([path,arg],timeout=20).decode(errors='replace').splitlines()
                    reports.append(name+': '+(text[0] if text else 'OK'))
                except core.Cancelled:
                    raise
                except Exception as e:
                    reports.append(name+': '+str(e))
            try:
                encoders=job.run([tools.ffmpeg,'-hide_banner','-encoders'],timeout=20).decode(errors='replace')
                reports.append('FFmpeg libwebp: '+('available' if ' libwebp ' in encoders else 'UNAVAILABLE'))
            except core.Cancelled:
                raise
            except Exception as e:
                reports.append('FFmpeg libwebp: '+str(e))
            return '\n'.join(reports)
        self.start_task('checking tools',work,lambda report:QMessageBox.information(self,'Tools',report))

    def after_project_load(self,snapshot):
        self.refresh_videos(snapshot)
        self.reload_selection()
        old=[v for v in self.videos if core.AUTO_LABEL.fullmatch((v['episode'] or '').strip())]
        if old:
            self.log.appendPlainText(f'{len(old)} label episode lama (SRC… / TanpaEpisode) ditemukan. Klik Fix auto labels [L] di tab Project.')
            self.status.setText(f'{len(old)} label episode lama ditemukan • tab Project → Fix auto labels [L]')

    def fix_auto_labels(self):
        if not self.ready() or not self.save_labels():return
        changes=core.repair_auto_labels(self.root)
        self.refresh_videos();self.sync_selected_view()
        if not changes:
            self.status.setText('Tidak ada label otomatis lama (SRC… / TanpaEpisode) yang perlu diperbaiki.');return
        self.log.appendPlainText('Label diperbaiki: '+'; '.join(f'{n}: {a} → {b}' for n,a,b in changes))
        self.status.setText(f'{len(changes)} label diperbaiki. Lanjut: tab Settings → Reorganize existing outputs [X] agar nama folder ikut berubah.')

    def selection_ack(self,batch,error):
        if error:
            self.warn('Could not save selection: '+error+'\nCapture is blocked. Click Refresh Selected to reload saved selections.')
        elif self.writer and self.writer.empty.is_set():
            self.status.setText(f'{len(self.selected_keys)} selections saved.')

    def install_selection(self,entries):
        self.selected_keys.clear()
        self.selected_frames.clear()
        self.sel_undo=[]
        for f in entries:
            key=(f['video'],f['n']);self.selected_keys.add(key);self.selected_frames[key]=f
        latest={(f['video'],f['n']):f for f in entries}
        for frame in self.gallery.entries:
            update=latest.get((frame['video'],frame['n']))
            if update:frame.update(update)
        self.sync_selected_view()
        self.gallery.viewport().update()

    def reload_selection(self):
        if not self.ready():return
        if self.writer and not self.writer.empty.is_set():
            QTimer.singleShot(100,self.reload_selection);return
        if self.tag_writer and not self.tag_writer.empty.is_set():
            QTimer.singleShot(100,self.reload_selection);return
        if self.writer:self.writer.fault=None
        if self.tag_writer:self.tag_writer.fault=None
        def work(j):
            return (core.rows(j.root,'SELECT f.*,v.season,v.episode,v.frame_offset FROM frames f JOIN videos v ON v.id=f.video WHERE f.selected=1'),
                    tagging.list_characters(j.root,True),tagging.all_frame_tags(j.root))
        def show(result):
            entries,chars,tags=result
            self.characters=chars;self.char_by_id={c['id']:c for c in chars};self.tag_map=tags
            self.install_selection(entries);self.refresh_bars()
        self.start_task('loading Selected',work,show,logged=False)

    def sync_selected_view(self):
        if not self.root:return
        rank={v['id']:i for i,v in enumerate(self.videos)}
        entries=sorted(self.selected_frames.values(),key=lambda f:(rank.get(f['video'],999999),f['n']))
        # Labels may have been edited after a frame was selected.
        labels={v['id']:(v['season'],v['episode'],v['frame_offset']) for v in self.videos}
        for f in entries:
            if f['video'] in labels:f['season'],f['episode'],f['frame_offset']=labels[f['video']]
        self.selected_gallery.set_entries(self.root,entries,grouped=True,preserve=True)
        self.selected_info.setText(f'{len(entries):,} images • {len({f["video"] for f in entries})} episode')
        groups={}
        for f in entries:
            g=groups.setdefault(f['video'],[f['season'],f['episode'],0,0])
            g[2]+=1;g[3]+=bool(f['png'])
        self.capture_queue.setRowCount(len(groups))
        for i,(vid,g) in enumerate(groups.items()):
            for col,val in enumerate(g):self.capture_queue.setItem(i,col,QTableWidgetItem(str(val)))
            self.capture_queue.item(i,0).setData(Qt.ItemDataRole.UserRole,vid)
        self.capture_summary.setText(f'{len(entries):,} frames across {len(groups)} episodes. Existing PNGs will be checked for matching engine and bit depth.')
        self.tabs.setTabText(3,f'4  Selected ({len(entries)})')

    def preview_frame(self,frame):
        # Preview does not toggle selection (right click / Enter only).
        dialog=QDialog(self);dialog.setWindowTitle(f'{frame["season"]} E{frame["episode"]} • frame {frame["n"]+frame["frame_offset"]} (source {frame["n"]})')
        layout=QVBoxLayout(dialog);label=QLabel();label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix=QPixmap(str(self.root/frame['proxy']))
        if pix.isNull():label.setText('Proxy missing or damaged; rerun Proxy to restore it.')
        else:label.setPixmap(pix.scaled(1000,650,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.FastTransformation))
        layout.addWidget(label);layout.addWidget(QLabel('Esc = close • preview does not change selection'))
        dialog.resize(1020,710);dialog.exec()

    def tab_changed(self,index):
        self.update_bars()
        if not self.root or self.task:return
        if index==2 and not self.gallery.entries:self.load_gallery(0)
        elif index in (3,4):self.sync_selected_view()
        elif index==5:self.load_captures(0)

    def extract_filename_labels(self):
        if not self.ready():return
        selected={i.row() for i in self.table.selectedIndexes()}
        positions=sorted(selected) if selected else list(range(self.table.rowCount()))
        if not positions:
            self.warn('Import videos first.');return
        videos_by_id={v['id']:v for v in self.videos}
        chosen=[videos_by_id[self.table.item(i,0).data(Qt.ItemDataRole.UserRole)] for i in positions]
        saved={r['key']:r['value'] for r in core.rows(self.root,
               "SELECT key,value FROM meta WHERE key IN ('extract_prefix','extract_suffix','extract_regex')")}
        dialog=QDialog(self);dialog.setWindowTitle(f'Extract episode • {len(chosen)} video');dialog.resize(1000,650)
        layout=QVBoxLayout(dialog);form=QFormLayout()
        prefix=QLineEdit(saved.get('extract_prefix',''))
        suffix=QLineEdit(saved.get('extract_suffix',''))
        regex=QLineEdit(saved.get('extract_regex',''))
        prefix.setPlaceholderText('Literal prefix to remove; exclude the file extension')
        suffix.setPlaceholderText('Literal suffix to remove; exclude the file extension')
        regex.setPlaceholderText(r'Optional: (?P<episode>\d{2}) or (\d{2})')
        for label,edit in [('Remove literal prefix',prefix),('Remove literal suffix',suffix),
                           ('Regex after stripping (optional)',regex)]:form.addRow(label,edit)
        layout.addLayout(form)
        layout.addWidget(QLabel('If no rows are selected, preview all videos. Prefix and suffix must match the filename without its extension. Regex uses the named episode group, first group, or full match. Source files are never renamed.'))
        preview=QTableWidget(0,3)
        preview.setHorizontalHeaderLabels(['Source filename','Detected episode','Status'])
        preview.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(preview,1)
        status=QLabel();layout.addWidget(status)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Apply|QDialogButtonBox.StandardButton.Cancel)
        apply_button=buttons.button(QDialogButtonBox.StandardButton.Apply)
        apply_button.setText('Apply episode labels [Enter]');apply_button.setDefault(True)
        apply_button.clicked.connect(dialog.accept);buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        def update(*_):
            preview.setRowCount(len(chosen));errors=0
            for index,video in enumerate(chosen):
                name=Path(video['path']).name
                try:
                    result=core.extract_episode_filename(name,prefix.text(),suffix.text(),regex.text())
                    outcome='Ready'
                except ValueError as exc:
                    result='—';outcome=str(exc);errors+=1
                for col,val in enumerate((name,result,outcome)):
                    preview.setItem(index,col,QTableWidgetItem(val))
            status.setText(f'{len(chosen)-errors}/{len(chosen)} videos ready; '+
                           (f'{errors} unmatched. Correct the rules first.' if errors else 'Existing season labels are preserved.'))
            apply_button.setEnabled(errors==0)
        for edit in (prefix,suffix,regex):edit.textChanged.connect(update)
        update()
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        if not self.save_labels():return
        try:
            updated=core.apply_episode_extraction(self.root,[v['id'] for v in chosen],
                prefix.text(),suffix.text(),regex.text())
        except ValueError as exc:
            self.warn(str(exc));return
        self.refresh_videos();self.sync_selected_view()
        self.status.setText(f'{updated} episode labels extracted from filenames. Source videos were not renamed.')

    def bulk_edit(self):
        if not self.ready():return
        positions=sorted({i.row() for i in self.table.selectedIndexes()})
        if not positions:
            self.warn('Select episode rows with Ctrl/Shift first.');return
        ids=[self.table.item(i,0).data(Qt.ItemDataRole.UserRole) for i in positions]
        dialog=QDialog(self);dialog.setWindowTitle(f'Bulk edit • {len(ids)} episode');dialog.resize(720,620)
        layout=QVBoxLayout(dialog);form=QFormLayout()
        use_season=QCheckBox('Change season');season=QLineEdit(self.table.item(positions[0],1).text())
        mode=QComboBox();mode.addItems(['Episode: unchanged','Episode: sequential','Episode: same label'])
        start=spin(0,99999,1);step=spin(1,1000,1);padding=spin(1,8,2)
        start.setToolTip('0–99,999. Recommended: 1 for the first selected episode in sequential mode.')
        step.setToolTip('1–1000. Recommended: 1 per selected episode.')
        padding.setToolTip('1–8 digits. Recommended: 2; episode 1 becomes 01.')
        prefix=QLineEdit();same=QLineEdit()
        use_title=QCheckBox('Change project title');title=QLineEdit(core.rows(self.root,"SELECT value FROM meta WHERE key='title'")[0]['value'])
        checked=QComboBox();checked.addItems(['Proxy checkboxes: unchanged','Proxy checkboxes: checked','Proxy checkboxes: unchecked'])
        form.addRow(use_season,season);form.addRow('Episode mode',mode)
        form.addRow('Start / step / digits',row(start,step,padding))
        form.addRow('Number prefix',prefix);form.addRow('Shared episode label',same)
        form.addRow(use_title,title);form.addRow('Proxy queue',checked)
        layout.addLayout(form)
        preview=QTableWidget(0,3);preview.setHorizontalHeaderLabels(['Video','New season','New episode'])
        preview.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);layout.addWidget(preview,1)
        layout.addWidget(QLabel('Sequence follows table row order. Codec and resolution metadata are read-only.\nExisting PNG filenames are preserved; label changes apply to new captures.'))
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Apply|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Apply).setText('Apply [Enter]')
        buttons.button(QDialogButtonBox.StandardButton.Apply).setDefault(True)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        def update(*_):
            preview.setRowCount(len(ids))
            for k,i in enumerate(positions):
                ep=self.table.item(i,2).text()
                if mode.currentIndex()==1:ep=prefix.text()+str(start.value()+k*step.value()).zfill(padding.value())
                elif mode.currentIndex()==2:ep=same.text().strip()
                vals=[self.table.item(i,4).text(),season.text().strip() if use_season.isChecked() else self.table.item(i,1).text(),ep]
                for col,val in enumerate(vals):preview.setItem(k,col,QTableWidgetItem(val))
        for w in [season,prefix,same]:w.textChanged.connect(update)
        for w in [start,step,padding]:w.valueChanged.connect(update)
        use_season.toggled.connect(update);mode.currentIndexChanged.connect(update)
        update()
        for key,widget in [('Alt+S',season),('Alt+E',mode),('Alt+A',start),('Alt+G',step),('Alt+D',padding),
                           ('Alt+P',prefix),('Alt+L',same),('Alt+J',title),('Alt+C',checked)]:
            shortcut=QShortcut(QKeySequence(key),dialog);shortcut.activated.connect(widget.setFocus)
            widget.setToolTip(key+' = focus field')
        for key,widget in [('Alt+U',use_season),('Alt+T',use_title)]:
            shortcut=QShortcut(QKeySequence(key),dialog);shortcut.activated.connect(widget.toggle)
            widget.setToolTip(key+' = toggle')
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        if use_season.isChecked() and not season.text().strip():self.warn('Season cannot be empty.');return
        if use_title.isChecked() and not title.text().strip():self.warn('Project title cannot be empty.');return
        self.save_labels()
        core.bulk_labels(self.root,ids,season=season.text().strip() if use_season.isChecked() else None,
            episode=same.text().strip() if mode.currentIndex()==2 else None,
            start=start.value() if mode.currentIndex()==1 else None,step=step.value(),padding=padding.value(),prefix=prefix.text(),
            title=title.text().strip() if use_title.isChecked() else None)
        self.refresh_videos()
        for i in range(self.table.rowCount()):
            if self.table.item(i,0).data(Qt.ItemDataRole.UserRole) in ids and checked.currentIndex():
                self.table.item(i,0).setCheckState(Qt.CheckState.Checked if checked.currentIndex()==1 else Qt.CheckState.Unchecked)
        if use_title.isChecked():self.project_label.setText('Anime Frame Studio / '+title.text().strip())
        self.sync_selected_view()
        self.status.setText(f'{len(ids)} episode diperbarui sekaligus.')

    def install_hotkeys(self):
        hk=self.hotkeys
        def btn(text,key,tab):
            parent=self.tabs.widget(tab) if tab is not None else self.header
            buttons=[w for w in parent.findChildren(QPushButton) if w.text()==text]
            if len(buttons)!=1:raise ValueError('Hotkey button is ambiguous: '+text)
            w=buttons[0];hk.add(key,text,w.click,tab,w)
        def focus(widget,key,label,tab):
            hk.add(key,label,lambda:widget.setFocus(),tab,widget)
        hk.add('F1','Daftar hotkey',self.show_hotkeys,typing=True)
        btn('Create project','F8',None);btn('Open project','F3',None)
        hk.add('F4','Open project folder',self.open_root,typing=True)
        hk.add('Escape','Cancel operasi',self.cancel_job,typing=True)
        for i in range(8):hk.add(str(i+1),'Tab '+str(i+1),lambda i=i:self.tabs.setCurrentIndex(i))
        for i in range(8):hk.add('Ctrl+'+str(i+1),'Tab '+str(i+1)+' (selalu aktif)',lambda i=i:self.tabs.setCurrentIndex(i),typing=True)
        hk.add('Ctrl+Shift+Delete','Hapus proyek (ke Recycle Bin)',self.delete_project_action)
        hk.add_provider({2,3,5},self.tag_key)
        for text,key in [('Add video folder','A'),('Save labels','S'),('Bulk edit','E'),('Extract episode from filename','F'),('Fix auto labels','L'),('Open recent','O'),('Select all','C'),('Clear all','U'),('Export CSV manifest','X')]:btn(text,key,0)
        focus(self.project_recent,'J','Recent projects',0)
        focus(self.season_default,'N','Season default',0);hk.add('R','Impor rekursif',self.recursive.toggle,0,self.recursive)
        btn('Generate / resume proxies','R',1)
        focus(self.proxy_ram,'M','Buffer RAM Proxy',1)
        for widget,key,label in [(self.interval,'I','Interval'),(self.divisor,'D','Pembagi dimensi'),(self.quality,'Q','Kualitas'),(self.proxy_threads,'T','Thread proxy')]:focus(widget,key,label,1)
        for text,key in [('Refresh','R'),('◀ Page','['),('Page ▶',']'),('Find frame','G'),('Import legacy selection','I')]:btn(text,key,2)
        for text,key in [('Select page','A'),('Deselect page','U'),('Select marked','M'),('Deselect marked','Delete'),('Clear marks','Ctrl+D'),('Undo selection','Z')]:btn(text,key,2)
        hk.add('Ctrl+A','Tandai semua gambar',lambda:self.gallery.mark_all(),2)
        focus(self.gallery_video,'E','Pilih episode',2);focus(self.jump_frame,'J','Nomor frame',2)
        hk.add('P','Tanpa pagination',self.no_pages.toggle,2,self.no_pages)
        for text,key in [('Refresh Selected','R'),('Capture Selected','C'),('Export manifest','X')]:btn(text,key,3)
        for text,key in [('Deselect marked','Delete'),('Deselect episode','E'),('Clear marks','Ctrl+D'),('Undo selection','Z')]:btn(text,key,3)
        hk.add('Ctrl+A','Tandai semua gambar',lambda:self.selected_gallery.mark_all(),3)
        btn('Capture all Selected','R',4);btn('View Selected','G',4);btn('Deselect episodes','D',4);btn('Open Capture folder','O',4)
        for widget,key,label in [(self.engine,'E','Engine'),(self.depth,'B','Bit depth'),(self.png_compression,'C','PNG compression')]:focus(widget,key,label,4)
        for text,key in [('Load PNGs','L'),('◀ List','['),('List ▶',']'),('◀ Previous','Left'),('Next ▶','Right'),
                         ('Reset rectangle','R'),('Undo rectangle','Z'),('Save crop','S'),('Save and next','Space')]:btn(text,key,5)
        for widget,key,label in [(self.crop_video,'E','Episode crop'),(self.aspect,'A','Aspect ratio'),(self.aw,'W','Ratio width'),(self.ah,'H','Ratio height'),(self.snap,'D','Snap'),(self.crop_width,'V','Lebar crop'),(self.crop_height,'B','Tinggi crop')]:focus(widget,key,label,5)
        for text,key in [('Apply size','T'),('Align bottom','J'),('Align right','K'),('Tag crop…','Y'),('Deselect frames','Delete')]:btn(text,key,5)
        hk.add('U','Prevent identical crops',self.anti_duplicate.toggle,5,self.anti_duplicate)
        hk.add('I','Remember rectangle',self.remember_box.toggle,5,self.remember_box)
        hk.add('O','Include deselected PNGs',self.include_archived.toggle,5,self.include_archived)
        btn('Open Cropper folder','F',5)
        for text,key in [('HDD / light preset','H'),('SSD / balanced preset','D'),('Save settings','S'),('Reorganize existing outputs','X'),('Check tools','C')]:btn(text,key,6)
        for widget,key,label in [(self.ffmpeg_path,'F','Path FFmpeg'),(self.ffprobe_path,'V','Path FFprobe'),(self.mpv_path,'M','Path mpv'),
                                 (self.workers,'W','Worker Capture'),(self.threads,'T','Thread Capture'),
                                 (self.scroll_speed,'R','Scroll speed'),(self.theme,'Y','Theme'),
                                 (self.output_edits['proxies'],'P','Proxy folder name'),
                                 (self.output_edits['captures'],'B','Capture folder name'),
                                 (self.output_edits['crops'],'N','Cropper folder name'),
                                 (self.folder_templates['proxies'],'Q','Proxy subfolder template'),
                                 (self.folder_templates['captures'],'U','Capture subfolder template'),
                                 (self.folder_templates['crops'],'I','Cropper subfolder template')]:focus(widget,key,label,6)
        for w,key,label in zip(self.tabs.widget(6).findChildren(QPushButton)[:3],['J','K','L'],['Select an executable FFmpeg','Select an executable FFprobe','Select an executable mpv']):
            hk.add(key,label,w.click,6,w)
        for label,key in [('Shift frames','S'),('Export frames','X'),('Import frames','I')]:btn(label,key,7)
        focus(self.frame_scope,'E','Frame scope',7)
        focus(self.frame_delta,'D','Shift amount',7)
        for text in hk.conflicts:self.log.appendPlainText(text)
        # Display all native navigation shortcuts too; no global letter shortcuts while typing.
        self.native_hotkeys='Gallery: arrows move focus; Space toggles; Enter previews; Home/End jump to ends; PageUp/PageDown scroll.\nGallery (Selection / Selected): click toggles; drag over thumbnails = same state for all; Shift+click = range; Ctrl+click or Shift+arrows = mark (blue); Ctrl+A = mark all; Ctrl+D = clear marks; Delete = deselect marked; Z = undo selection.\nCropper list / Capture table: Ctrl/Shift-click several rows, then Deselect frames / Deselect episodes.\nDialogs: Tab/Shift+Tab move between fields; Enter applies; Esc closes.\nTables: Ctrl/Shift-click selects multiple rows; F2 or double-click edits a cell.'

    def show_hotkeys(self):
        lines=['Single-key shortcuts apply to the active tab. Letters and numbers do not trigger actions while typing or using a dropdown.\n']
        for tab in [None,*range(8)]:
            lines.append('\n'+('GLOBAL' if tab is None else self.tabs.tabText(tab)))
            lines.extend(f'{b["key"]:8}  {b["label"]}' for b in self.hotkeys.bindings if b['tab']==tab)
        lines.append('\nTAGGING (tab Selection / Selected / Cropper)')
        lines.append('1–9      Beri/lepas tag karakter pada gambar yang sedang fokus (numpad juga)')
        lines.append('Shift+1–9 Ganti semua tag dengan karakter itu saja')
        lines.append('0        Hapus semua tag gambar ini')
        lines.append('D        Salin tag dari gambar sebelumnya (Selection / Selected)')
        lines.append('Ctrl+Z   Urungkan tag terakhir')
        lines.append('Ctrl+1–8 Pindah tab (di tab tagging angka polos dipakai untuk karakter)')
        lines.append('\n'+self.native_hotkeys)
        dialog=QDialog(self);dialog.setWindowTitle('Shortcuts • F1');dialog.resize(720,740)
        layout=QVBoxLayout(dialog);text=QPlainTextEdit();text.setReadOnly(True);text.setPlainText('\n'.join(lines));layout.addWidget(text)
        close=button('Tutup [Esc]',dialog.accept);layout.addWidget(close);dialog.exec()

    # ---- character tagging --------------------------------------------------------------------
    def new_bar(self):
        bar=CharacterBar(self);bar.auto.toggled.connect(self.tag_auto_set);self.tag_bars.append(bar);return bar

    def refresh_bars(self):
        for b in self.tag_bars:b.refresh()
        for g in (self.gallery,self.selected_gallery):g.viewport().update()

    def update_bars(self):
        for b in self.tag_bars:b.update_state()

    def tag_auto_set(self,value):
        self.tag_auto=bool(value)
        for b in self.tag_bars:
            b.auto.blockSignals(True);b.auto.setChecked(self.tag_auto);b.auto.blockSignals(False)

    def hotkey_state_text(self):
        if self.tabs.currentIndex() not in (2,3,5):return ''
        if self.task:return 'Hotkey tag: DIJEDA (proses berjalan)'
        if self.hotkeys.typing_now():return 'Hotkey tag: DIJEDA (sedang mengetik/dropdown)'
        return 'Hotkey tag: AKTIF'

    def tag_names(self,key):
        return ', '.join(self.char_by_id[i]['name'] for i in self.tag_map.get(key,()) if i in self.char_by_id)

    def frame_badges(self,frame):
        out=[]
        for i in self.tag_map.get((frame['video'],frame['n']),()):
            ch=self.char_by_id.get(i)
            if ch:out.append((ch['color'],ch['hotkey'] or ch['name'][:1].upper()))
        return out

    def tag_tab_frame(self):
        tab=self.tabs.currentIndex()
        if tab==2:return self.gallery.current()
        if tab==3:return self.selected_gallery.current()
        if tab==5:return self.current_crop
        return None

    def target_tags(self):
        f=self.tag_tab_frame()
        return set(self.tag_map.get((f['video'],f['n']),())) if f else set()

    def tag_apply(self,frame,ids,record=True):
        """Immediate in-memory update; the write itself is queued (absolute state, so order is safe)."""
        if self.task or not self.tag_writer:
            self.status.setText('Tunggu proses selesai sebelum memberi tag.');return False
        if self.tag_writer.fault:
            self.warn('Tag tidak bisa disimpan sebelumnya. Klik Refresh Selected untuk memuat ulang tag tersimpan.');return False
        key=(frame['video'],frame['n']);before=tuple(self.tag_map.get(key,()))
        rank={c['id']:i for i,c in enumerate(self.characters)}
        new=tuple(sorted(set(ids),key=lambda x:rank.get(x,9999)))
        if new==before:return True
        if new:self.tag_map[key]=new
        else:self.tag_map.pop(key,None)
        self.tag_writer.put(key,new)
        if record:
            self.tag_undo.append((key,before,new));del self.tag_undo[:-300]
        self.status.setText(f'Tag: {self.tag_names(key) or "(kosong)"} • menyimpan…')
        self.refresh_tag_views(key)
        return True

    def refresh_tag_views(self,key=None):
        self.update_bars()
        for g in (self.gallery,self.selected_gallery):g.viewport().update()
        for i,f in enumerate(self.crop_rows):
            if key is None or (f['video'],f['n'])==key:
                item=self.capture_list.item(i)
                if item:item.setText(self.crop_row_label(f))

    def tag_advance(self):
        if not self.tag_auto:return
        tab=self.tabs.currentIndex()
        if tab==2:self.gallery.ensure_index(self.gallery.focus_index+1)
        elif tab==3:self.selected_gallery.ensure_index(self.selected_gallery.focus_index+1)
        elif tab==5:self.navigate_crop(1)

    def tag_need_frame(self):
        f=self.tag_tab_frame()
        if not f:self.status.setText('Klik atau arahkan fokus ke sebuah gambar dahulu.')
        return f

    def tag_toggle_id(self,cid):
        f=self.tag_need_frame()
        if not f:return
        ids=self.target_tags()
        ids^={cid}
        if self.tag_apply(f,ids):self.tag_advance()

    def tag_exclusive_id(self,cid):
        f=self.tag_need_frame()
        if f and self.tag_apply(f,{cid}):self.tag_advance()

    def tag_clear(self):
        f=self.tag_need_frame()
        if f and self.tag_apply(f,set()):self.tag_advance()

    def tag_copy_previous(self):
        tab=self.tabs.currentIndex();f=self.tag_need_frame()
        if not f:return
        view=self.gallery if tab==2 else self.selected_gallery if tab==3 else None
        if not view or view.focus_index<1:self.status.setText('Tidak ada gambar sebelumnya.');return
        prev=view.entries[view.focus_index-1]
        if self.tag_apply(f,set(self.tag_map.get((prev['video'],prev['n']),()))):self.tag_advance()

    def tag_undo_last(self):
        if self.task or not self.tag_undo:return
        key,before,_=self.tag_undo.pop()
        frame={'video':key[0],'n':key[1]}
        self.tag_apply(frame,before,record=False)

    def tag_key(self,key,modifiers):
        """Hotkey provider: digits 1-9 map to characters; no dialogs, no confirmations."""
        none=Qt.KeyboardModifier.NoModifier;shift=Qt.KeyboardModifier.ShiftModifier
        tab=self.tabs.currentIndex()
        if Qt.Key.Key_1<=key<=Qt.Key.Key_9 and modifiers in (none,shift):
            digit=str(key-Qt.Key.Key_0)
            ch=next((c for c in self.characters if not c['archived'] and c['hotkey']==digit),None)
            if not self.root:return False
            if not ch:
                self.status.setText(f'Belum ada karakter dengan hotkey {digit}. Tekan ＋ untuk menambah (Ctrl+{digit} pindah tab).');return True
            (self.tag_exclusive_id if modifiers==shift else self.tag_toggle_id)(ch['id']);return True
        if key==Qt.Key.Key_0 and modifiers==none and self.root:self.tag_clear();return True
        if key==Qt.Key.Key_D and modifiers==none and tab in (2,3) and self.root:self.tag_copy_previous();return True
        if key==Qt.Key.Key_Z and modifiers==Qt.KeyboardModifier.ControlModifier and self.root:self.tag_undo_last();return True
        return False

    def tag_ack(self,batch,error):
        if error:
            self.warn('Tag tidak bisa disimpan: '+error+'\nEkspor diblokir sampai Anda klik Refresh Selected.')
        elif self.tag_writer and self.tag_writer.empty.is_set():
            self.status.setText('Tag tersimpan.')

    def tags_reload_characters(self):
        if not self.root:return
        self.characters=tagging.list_characters(self.root,True);self.char_by_id={c['id']:c for c in self.characters}
        self.refresh_bars();self.refresh_tag_views()

    def tags_reload_all(self):
        if self.tag_writer:self.tag_writer.flush()
        self.tag_map=tagging.all_frame_tags(self.root);self.tag_undo=[];self.refresh_tag_views()

    def tag_quick_add(self):
        if not self.ready():return
        name,ok=QInputDialog.getText(self,'Karakter baru','Nama karakter (juga nama folder ekspor):')
        if not ok:return
        try:tagging.add_character(self.root,name)
        except (ValueError,sqlite3.Error) as exc:
            self.warn(str(exc));return
        self.tags_reload_characters()

    def tag_manage(self):
        if not self.ready():return
        CharacterDialog(self).exec()
        self.tags_reload_all();self.tags_reload_characters()

    def crop_tag_dialog(self):
        if not self.ready():return
        if not self.current_crop:
            self.status.setText('Pilih PNG di daftar Cropper dahulu.');return
        if not tagging.crops_of_frame(self.root,self.current_crop['video'],self.current_crop['n']):
            self.status.setText('Frame ini belum punya crop. Crop baru otomatis mewarisi tag frame.');return
        if self.tag_writer:self.tag_writer.flush()
        CropTagDialog(self,self.current_crop).exec()

    def tag_json_export(self):
        if not self.ready():return
        path,_=QFileDialog.getSaveFileName(self,'Ekspor tag karakter','tags.json','JSON (*.json)')
        if not path:return
        self.start_task('ekspor tag',lambda j:tag_io.export_tags(j.root,path),
                        lambda summary:self.status.setText(f"Tag tersimpan: {summary['items']} frame • {path}"))

    def tag_json_import(self):
        if not self.ready():return
        path,_=QFileDialog.getOpenFileName(self,'Impor tag karakter','','JSON (*.json)')
        if not path:return
        try:missing=tag_io.missing_characters(self.root,path)
        except (ValueError,OSError) as exc:
            logger().warning('AFS-TIO-004 Tag import rejected: %s',exc);self.warn(str(exc));return
        on_missing='error'
        if missing:
            answer=QMessageBox.question(self,'Impor tag','Karakter belum ada di proyek ini:\n  '+'\n  '.join(m.get('name','?') for m in missing)+
                '\n\nYes = buat karakter baru • No = lewati tag karakter itu • Cancel = batalkan',
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No|QMessageBox.StandardButton.Cancel)
            if answer==QMessageBox.StandardButton.Cancel:return
            on_missing='create' if answer==QMessageBox.StandardButton.Yes else 'skip'
        box=QMessageBox(self);box.setWindowTitle('Mode impor');box.setText('Gabungkan (Add) atau timpa tag episode yang ada di file (Replace)?')
        add=box.addButton('Add (gabung)',QMessageBox.ButtonRole.AcceptRole);rep=box.addButton('Replace',QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel);box.exec()
        chosen=box.clickedButton()
        if chosen not in (add,rep):return
        mode='add' if chosen is add else 'replace'
        self.start_task('impor tag',lambda j:tag_io.import_tags(j.root,path,mode,on_missing),
                        lambda result:(self.tags_reload_characters(),self.tags_reload_all(),self.show_result('Impor tag',result)))

    def show_result(self,title,result):
        self.log.appendPlainText(result.summary())
        if result.failed or result.warnings:QMessageBox.warning(self,title,result.summary())

    def tag_export_dialog(self):
        if not self.ready():return
        dialog=ExportDialog(self)
        if not dialog.exec():return
        opts=dialog.options();preview=dialog.want_preview
        def work(job):
            plan=tag_export.plan_export(job.root,opts['dest'],opts['video_ids'],opts['include_crops'],opts['copy_each'])
            if preview:return tag_export.summarize(plan)
            if not plan['items']:raise ValueError('Belum ada gambar ber-tag dengan PNG hasil capture untuk diekspor.')
            return tag_export.run_export(job,job.root,plan,opts['action'],opts['prune'])
        def done(result):
            if isinstance(result,str):QMessageBox.information(self,'Pratinjau ekspor per karakter',result[:6000])
            else:self.show_result('Ekspor per karakter',result)
        self.start_task('pratinjau ekspor' if preview else 'ekspor per karakter',work,done)

    # ---- project deletion (Recycle Bin) -----------------------------------------------------
    def delete_project_action(self):
        if self.task:return
        if not self.root:
            self.warn('Buka proyek yang ingin dihapus dahulu.');return
        if not project_ops.trash_available():
            self.warn('Recycle Bin memerlukan paket send2trash:  pip install send2trash\nTidak ada penghapusan permanen.');return
        self.start_task('menghitung isi proyek',lambda j:project_ops.inventory(j.root),self.confirm_delete,logged=False)

    @staticmethod
    def human_size(n):
        for unit in ('B','KB','MB','GB','TB'):
            if n<1024 or unit=='TB':return f'{n:.1f} {unit}' if unit!='B' else f'{n} B'
            n/=1024

    def confirm_delete(self,info):
        lines=[info['root'],'']
        lines+=[f"• {f['name']}: {f['files']:,} file, {self.human_size(f['bytes'])}" for f in info['folders']]
        lines.append(f"• database & cadangan: {self.human_size(info['db_bytes'])}")
        lines.append(f"\n{info['characters']} karakter, {info['tagged_frames']} frame ber-tag, {info['crops']} crop.")
        lines.append('\nVIDEO SUMBER TIDAK DIHAPUS:')
        lines+=['  '+v for v in info['videos'][:5]]
        if len(info['videos'])>5:lines.append(f"  … dan {len(info['videos'])-5} lainnya")
        if info['protected']:lines.append('\nFolder ini dibiarkan karena berisi video sumber: '+', '.join(p['name'] for p in info['protected']))
        if info['unknown']:lines.append('\nItem lain di folder proyek dibiarkan: '+', '.join(info['unknown'][:8]))
        lines.append('\nIsi dikirim ke Recycle Bin (bisa dikembalikan).')
        box=QMessageBox(self);box.setIcon(QMessageBox.Icon.Warning);box.setWindowTitle('Hapus proyek')
        box.setText('Pindahkan proyek ini ke Recycle Bin?');box.setInformativeText('\n'.join(lines))
        trash=box.addButton('Pindahkan ke Recycle Bin',QMessageBox.ButtonRole.DestructiveRole)
        forget=box.addButton('Lepas dari daftar saja',QMessageBox.ButtonRole.ActionRole)
        cancel=box.addButton(QMessageBox.StandardButton.Cancel);box.setDefaultButton(cancel)
        box.exec()
        clicked=box.clickedButton()
        if clicked is forget:
            self.forget_recent(info['root']);self.status.setText('Proyek dilepas dari daftar; file tidak disentuh.');return
        if clicked is not trash:return
        self.release_project_handles()
        root=info['root']
        self.start_task('hapus proyek ke Recycle Bin',lambda j:project_ops.delete_project(root,check=j.check),
                        lambda result:self.after_delete(root,result),logged=False)

    def forget_recent(self,path):
        recent=self.settings.value('recent_projects',[])
        if isinstance(recent,str):recent=[recent] if recent else []
        self.settings.setValue('recent_projects',[p for p in recent if Path(p)!=Path(path)])
        self.refresh_recent_projects()

    def release_project_handles(self):
        """Drop every file handle this process holds on the project (Windows keeps them locked)."""
        if self.writer:self.writer.flush()
        if self.tag_writer:self.tag_writer.flush()
        self.thumb_cache.invalidate();self.thumb_cache.pool.waitForDone(3000)
        self.canvas.pixmap=QPixmap();self.canvas.box=None;self.canvas.update()
        self.gallery.set_entries(self.root,[]);self.selected_gallery.set_entries(self.root,[])
        self.capture_list.clear()
        if self.lockfile:self.lockfile.unlock();self.lockfile=None

    def after_delete(self,root,result):
        self.detach_project()
        self.forget_recent(root)
        self.show_result('Hapus proyek',result)

    def detach_project(self):
        for w in (self.writer,self.tag_writer):
            if w:w.shutdown();w.wait(2000)
        self.writer=None;self.tag_writer=None;self.root=None
        self.selected_keys.clear();self.selected_frames.clear();self.sel_undo=[];self.tag_map={};self.characters=[];self.char_by_id={};self.tag_undo=[]
        self.videos=[];self.gallery_rows=[];self.crop_rows=[];self.current_crop=None
        self.table.setRowCount(0)
        self.gallery.set_entries('.',[]);self.selected_gallery.set_entries('.',[]);self.capture_list.clear()
        self.project_label.setText('Anime Frame Studio    /    No project open')
        self.season_summary.setText('No episodes yet.')
        self.refresh_bars();self.status.setText('Proyek ditutup.')

    def closeEvent(self,event):
        if self.task:
            self.cancel_job()
            self.status.setText('Sedang menghentikan. Tutup lagi setelah proses completed.')
            event.ignore()
            return
        if self.writer and not self.writer.empty.is_set():
            self.status.setText('Waiting for selections to save; close again when finished.')
            event.ignore();return
        if self.tag_writer and not self.tag_writer.empty.is_set():
            self.status.setText('Waiting for tags to save; close again when finished.')
            event.ignore();return
        if self.writer:
            self.writer.shutdown();self.writer.wait(1500)
        if self.tag_writer:
            self.tag_writer.shutdown();self.tag_writer.wait(1500)
        self.save_settings()
        if self.lockfile:
            self.lockfile.unlock()
        QApplication.instance().removeEventFilter(self.hotkeys)
        self.thumb_cache.pool.waitForDone(2000)
        event.accept()


def main():
    app_logging.setup()
    app=QApplication(sys.argv)
    holder={}
    def report(text):
        box=QMessageBox(QMessageBox.Icon.Critical,'Anime Frame Studio','Terjadi kesalahan tak terduga. Detail tercatat di log.\n\nLog: '+str(app_logging.log_dir()),
                        QMessageBox.StandardButton.Ok);box.setDetailedText(text)
        copy=box.addButton('Copy details',QMessageBox.ButtonRole.ActionRole);copy.clicked.connect(lambda:QApplication.clipboard().setText(text))
        opener=box.addButton('Open logs folder',QMessageBox.ButtonRole.ActionRole)
        opener.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(app_logging.log_dir() or '.'))))
        box.exec()
    app_logging.install_excepthooks(report)
    app.setApplicationName('Anime Frame Studio')
    app.setStyle('Fusion')
    win=Studio()
    if app_logging.startup_notice():win.log.appendPlainText(app_logging.startup_notice())
    win.show()
    sys.exit(app.exec())

if __name__=='__main__':
    main()

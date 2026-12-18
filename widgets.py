"""Virtual thumbnail canvas, async selection persistence, and safe contextual hotkeys."""
from __future__ import annotations
from collections import OrderedDict
import bisect
import queue
import threading
from pathlib import Path
from PyQt6.QtCore import (Qt,QObject,pyqtSignal,QThread,QRunnable,QThreadPool,QSize,QRect,QPoint,QEvent,QTimer)
from PyQt6.QtGui import QPainter,QPixmap,QImageReader,QColor,QPen,QKeySequence,QBrush
from PyQt6.QtWidgets import (QAbstractScrollArea,QApplication,QLineEdit,QAbstractSpinBox,QComboBox,
                             QTextEdit,QPlainTextEdit,QTableWidget,QMessageBox)
import core
import tagging
from app_logging import logger

class SelectionWriter(QThread):
    acknowledged=pyqtSignal(object,str)
    noun='Selection'
    def __init__(self,root):
        super().__init__()
        self.root=root
        self.queue=queue.Queue()
        self.empty=threading.Event();self.empty.set()
        self.stop_event=threading.Event()
        self.fault=None
        self.state_lock=threading.Lock();self.outstanding=0
        self.start()
    def put(self,key,value):
        with self.state_lock:
            self.outstanding+=1;self.empty.clear()
            self.queue.put((key,bool(value)))
    def flush(self,job=None):
        while not self.empty.wait(.1):
            if job:job.check()
        if self.fault:
            raise RuntimeError(self.noun+' could not be saved: '+self.fault)
    def run(self):
        while not self.stop_event.is_set() or not self.queue.empty():
            try:item=self.queue.get(timeout=.1)
            except queue.Empty:continue
            batch={item[0]:item[1]};count=1
            while count<512:
                try:key,val=self.queue.get_nowait();batch[key]=val;count+=1
                except queue.Empty:break
            error=''
            try:
                with core.connect(self.root) as c:
                    self.apply(c,batch)
            except Exception as e:
                error=str(e);self.fault=error
                logger('writer').error('AFS-WRT-001 %s write failed: %s',self.noun,e,exc_info=True)
            for _ in range(count):self.queue.task_done()
            self.acknowledged.emit(batch,error)
            # GUI and producer can enqueue concurrently; inspect unfinished_tasks
            # under Queue.mutex to avoid clearing the flush barrier too early.
            with self.state_lock:
                self.outstanding-=count
                if not self.outstanding:self.empty.set()
    def apply(self,c,batch):
        c.executemany('UPDATE frames SET selected=? WHERE video=? AND n=?',
                      [(int(v),*k) for k,v in batch.items()])
    def shutdown(self):
        self.stop_event.set()

class TagWriter(SelectionWriter):
    """Same queue/flush/fault contract as SelectionWriter; values are the absolute tag set of a frame."""
    noun='Tags'
    def put(self,key,value):
        with self.state_lock:
            self.outstanding+=1;self.empty.clear()
            self.queue.put((key,tuple(value)))
    def apply(self,c,batch):
        tagging.set_frame_tags_con(c,batch)

class ThumbSignals(QObject):
    done=pyqtSignal(str,object,int)
class ThumbJob(QRunnable):
    def __init__(self,path,signals,epoch):
        super().__init__();self.path=path;self.signals=signals;self.epoch=epoch
    def run(self):
        reader=QImageReader(self.path)
        size=reader.size()
        if size.isValid():reader.setScaledSize(size.scaled(224,126,Qt.AspectRatioMode.KeepAspectRatio))
        image=reader.read()
        self.signals.done.emit(self.path,image,self.epoch)

class ThumbnailCache(QObject):
    changed=pyqtSignal()
    def __init__(self):
        super().__init__();self.cache=OrderedDict();self.pending=set();self.epoch=0
        self.pool=QThreadPool(self);self.pool.setMaxThreadCount(2)
        self.signals=ThumbSignals();self.signals.done.connect(self.received)
    def get(self,path):
        if path in self.cache:
            self.cache.move_to_end(path);return self.cache[path]
        if path not in self.pending and len(self.pending)<48:
            self.pending.add(path);self.pool.start(ThumbJob(path,self.signals,self.epoch))
        return None
    def received(self,path,image,epoch):
        if epoch!=self.epoch:return
        self.pending.discard(path)
        self.cache[path]=QPixmap.fromImage(image)
        while len(self.cache)>256:self.cache.popitem(last=False)
        self.changed.emit()
    def invalidate(self):
        self.epoch+=1;self.pool.clear();self.pending.clear();self.cache.clear()

class VirtualGallery(QAbstractScrollArea):
    toggle=pyqtSignal(object)
    preview=pyqtSignal(object)
    activated=pyqtSignal(object)
    focus_changed=pyqtSignal()
    set_many=pyqtSignal(list,bool,bool)     # frames, selected value, continues the previous undo step
    marks_changed=pyqtSignal()
    def __init__(self,cache,selected_keys):
        super().__init__();self.cache=cache;self.selected_keys=selected_keys;self.badge_fn=None
        self.marked=set();self.anchor=-1;self.anchor_value=None;self.paint_value=None;self.paint_seen=set();self.last_pos=None
        self.root=Path('.');self.entries=[];self.groups=[];self.grouped=False
        self.columns=1;self.cellw=244;self.cellh=158;self.headerh=34
        self.focus_index=-1;self.show_png=False
        self.scroll_speed=600
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(220)
        self.cache.changed.connect(self.viewport().update)
        self.verticalScrollBar().valueChanged.connect(lambda _:self.viewport().update())
        self.verticalScrollBar().setSingleStep(self.scroll_speed)
    def set_scroll_speed(self,value):
        self.scroll_speed=value
        self.verticalScrollBar().setSingleStep(value)
    def wheelEvent(self,event):
        if event.pixelDelta().y() or not event.angleDelta().y():
            return super().wheelEvent(event)
        steps=event.angleDelta().y()/120
        bar=self.verticalScrollBar()
        bar.setValue(bar.value()-round(steps*self.scroll_speed))
        event.accept()
    def set_entries(self,root,entries,grouped=False,show_png=False,preserve=False):
        scroll=self.verticalScrollBar().value();old_focus=self.focus_index
        self.root=Path(root);self.entries=entries;self.grouped=grouped;self.show_png=show_png
        self.focus_index=min(old_focus,len(entries)-1) if preserve else -1
        valid={(f['video'],f['n']) for f in entries}
        before=len(self.marked)
        self.marked=(self.marked & valid) if preserve else set()
        self.anchor=-1;self.anchor_value=None;self.paint_value=None
        if before!=len(self.marked):self.marks_changed.emit()
        self.groups=[]
        for i,f in enumerate(entries):
            if not self.groups or self.groups[-1]['video']!=f['video']:
                self.groups.append(dict(video=f['video'],start=i,count=0,title=f'{f["season"]}  •  Episode {f["episode"]}'))
            self.groups[-1]['count']+=1
        self.relayout()
        self.verticalScrollBar().setValue(scroll if preserve else 0)
    def relayout(self):
        self.columns=max(1,(self.viewport().width()-16)//self.cellw)
        y=8
        for g in self.groups:
            g['top']=y;g['body']=y+(self.headerh if self.grouped else 0)
            g['bottom']=g['body']+((g['count']+self.columns-1)//self.columns)*self.cellh
            y=g['bottom']+(10 if self.grouped else 0)
        self.verticalScrollBar().setRange(0,max(0,y-self.viewport().height()))
        self.verticalScrollBar().setPageStep(self.viewport().height())
        self.viewport().update()
    def resizeEvent(self,event):
        super().resizeEvent(event);self.relayout()
    def cell(self,index):
        for g in self.groups:
            if g['start']<=index<g['start']+g['count']:
                k=index-g['start']
                return QRect(8+(k%self.columns)*self.cellw,g['body']+(k//self.columns)*self.cellh,
                             self.cellw-10,self.cellh-10)
        return QRect()
    def ensure_index(self,index):
        if not self.entries:return
        self.focus_index=max(0,min(index,len(self.entries)-1));r=self.cell(self.focus_index)
        bar=self.verticalScrollBar()
        if r.top()<bar.value():bar.setValue(r.top())
        elif r.bottom()>bar.value()+self.viewport().height():bar.setValue(r.bottom()-self.viewport().height()+8)
        self.viewport().update();self.focus_changed.emit()
    def current(self):
        return self.entries[self.focus_index] if 0<=self.focus_index<len(self.entries) else None
    # ---- marks (blue highlight) = multi-select for batch buttons -------------------------------
    def marked_entries(self):
        return [f for f in self.entries if (f['video'],f['n']) in self.marked]
    def toggle_mark(self,index):
        if not 0<=index<len(self.entries):return
        key=(self.entries[index]['video'],self.entries[index]['n'])
        self.marked.symmetric_difference_update({key})
        self.viewport().update();self.marks_changed.emit()
    def mark_range(self,lo,hi):
        self.marked.update((f['video'],f['n']) for f in self.entries[lo:hi+1])
        self.viewport().update();self.marks_changed.emit()
    def mark_all(self):
        self.marked={(f['video'],f['n']) for f in self.entries}
        self.viewport().update();self.marks_changed.emit()
    def clear_marks(self):
        if self.marked:
            self.marked=set();self.viewport().update();self.marks_changed.emit()
    def cells_between(self,a,b):
        """Cell indexes under the straight line a->b (viewport points), so a fast drag leaves no gaps."""
        dx,dy=b.x()-a.x(),b.y()-a.y();steps=max(1,int(max(abs(dx),abs(dy))//20));found=[]
        for k in range(1,steps+1):
            i=self.index_at(QPoint(a.x()+dx*k//steps,a.y()+dy*k//steps))
            if i>=0 and i not in found:found.append(i)
        return found
    def index_at(self,point):
        x,y=point.x()-8,point.y()+self.verticalScrollBar().value()
        if x<0:return -1
        col=x//self.cellw
        if col>=self.columns:return -1
        for g in self.groups:
            if g['body']<=y<g['bottom']:
                k=((y-g['body'])//self.cellh)*self.columns+col
                return g['start']+k if k<g['count'] else -1
        return -1
    def paintEvent(self,event):
        p=QPainter(self.viewport());p.fillRect(self.viewport().rect(),self.palette().base())
        top=self.verticalScrollBar().value();bottom=top+self.viewport().height()
        if not self.entries:
            p.setPen(self.palette().text().color());p.drawText(self.viewport().rect(),Qt.AlignmentFlag.AlignCenter,'No images in this list')
            return
        for g in self.groups:
            if g['bottom']<top or g['top']>bottom:continue
            if self.grouped and g['body']>=top:
                p.setPen(QPen(QColor('#667085'),1));p.drawLine(8,g['top']-top,self.viewport().width()-8,g['top']-top)
                p.setPen(self.palette().text().color())
                p.drawText(12,g['top']-top+23,f'{g["title"]}  —  {g["count"]} images')
            first=max(0,(top-g['body'])//self.cellh)*self.columns
            last=min(g['count'],((bottom-g['body'])//self.cellh+1)*self.columns)
            for k in range(first,last):
                index=g['start']+k;f=self.entries[index]
                r=self.cell(index).translated(0,-top)
                key=(f['video'],f['n']);picked=key in self.selected_keys
                p.fillRect(r,QColor('#102c27') if picked else self.palette().alternateBase())
                p.setPen(QPen(QColor('#34d399') if picked else QColor('#475467'),3 if picked else 1));p.drawRect(r.adjusted(1,1,-1,-1))
                if index==self.focus_index:
                    p.setPen(QPen(QColor('#facc15'),1,Qt.PenStyle.DashLine));p.drawRect(r.adjusted(5,5,-5,-5))
                path=str(self.root/(f['png'] if self.show_png else f['proxy']))
                pix=self.cache.get(path)
                area=QRect(r.x()+6,r.y()+6,r.width()-12,122)
                if pix is not None and not pix.isNull():
                    size=pix.size().scaled(area.size(),Qt.AspectRatioMode.KeepAspectRatio)
                    target=QRect(area.center().x()-size.width()//2,area.center().y()-size.height()//2,size.width(),size.height())
                    p.drawPixmap(target,pix)
                else:
                    p.setPen(QColor('#94a3b8'));p.drawText(area,Qt.AlignmentFlag.AlignCenter,'Image missing or damaged' if pix is not None else 'Loading…')
                if key in self.marked:
                    p.fillRect(r,QColor(96,165,250,60))
                    p.setPen(QPen(QColor('#60a5fa'),3));p.drawRect(r.adjusted(3,3,-3,-3))
                p.setPen(QColor('#ecfdf5') if picked else self.palette().text().color())
                label=f'{"◆ " if key in self.marked else ""}{"✓ " if picked else ""}f{f["n"]+f.get("frame_offset",0):08}'
                if not self.grouped:label=f'E{f["episode"]}  '+label
                p.drawText(QRect(r.x()+7,r.y()+128,r.width()-14,18),Qt.AlignmentFlag.AlignLeft,label)
                if self.badge_fn:
                    x=r.right()-8
                    for color,text in reversed(self.badge_fn(f)):
                        x-=18;dot=QRect(x,r.y()+129,16,16)
                        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QBrush(QColor(color)));p.drawEllipse(dot)
                        p.setPen(QColor('#0b1220'));p.drawText(dot,Qt.AlignmentFlag.AlignCenter,text);p.setBrush(Qt.BrushStyle.NoBrush)
    def mousePressEvent(self,event):
        self.setFocus();i=self.index_at(event.position().toPoint())
        if i<0:return
        left=event.button()==Qt.MouseButton.LeftButton;mods=event.modifiers()
        if left and mods & Qt.KeyboardModifier.ControlModifier:
            # Ctrl+click: mark / unmark only; the selection itself is not touched.
            self.focus_index=i;self.anchor=i;self.anchor_value=None;self.paint_value=None
            self.toggle_mark(i);self.focus_changed.emit();return
        if left and mods & Qt.KeyboardModifier.ShiftModifier and 0<=self.anchor<len(self.entries):
            # Shift+click: range from the anchor. After a plain click the range takes the anchor's new
            # state (select or deselect); after a Ctrl+click it marks the range.
            self.focus_index=i;self.paint_value=None;lo,hi=sorted((self.anchor,i))
            self.viewport().update();self.focus_changed.emit()
            if self.anchor_value is None:self.mark_range(lo,hi)
            else:self.set_many.emit(self.entries[lo:hi+1],self.anchor_value,False)
            return
        self.focus_index=i;self.viewport().update();self.focus_changed.emit()
        if left:
            f=self.entries[i];value=(f['video'],f['n']) not in self.selected_keys
            self.anchor=i;self.anchor_value=value
            self.paint_value=value;self.paint_seen={i};self.last_pos=event.position().toPoint()
            self.toggle.emit(f)
        elif event.button()==Qt.MouseButton.RightButton:self.preview.emit(self.entries[i])
    def mouseMoveEvent(self,event):
        if self.paint_value is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return super().mouseMoveEvent(event)
        pos=event.position().toPoint();height=self.viewport().height();bar=self.verticalScrollBar()
        if pos.y()<0:bar.setValue(bar.value()-40)
        elif pos.y()>height:bar.setValue(bar.value()+40)
        pos=QPoint(pos.x(),max(0,min(pos.y(),height-1)))
        new=[i for i in self.cells_between(self.last_pos or pos,pos) if i not in self.paint_seen]
        self.last_pos=pos
        if not new:return
        self.paint_seen.update(new);self.focus_index=new[-1];self.viewport().update();self.focus_changed.emit()
        self.set_many.emit([self.entries[i] for i in new],self.paint_value,True)
    def mouseReleaseEvent(self,event):
        self.paint_value=None;self.paint_seen=set();self.last_pos=None
        super().mouseReleaseEvent(event)
    def mouseDoubleClickEvent(self,event):
        # A double click is two explicit toggles, never an implicit third action.
        self.mousePressEvent(event)
    def keyPressEvent(self,event):
        key=event.key();index=max(0,self.focus_index)
        deltas={Qt.Key.Key_Left:-1,Qt.Key.Key_Right:1,Qt.Key.Key_Up:-self.columns,Qt.Key.Key_Down:self.columns}
        if key in deltas:
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and self.entries:
                if self.anchor<0:self.anchor=index;self.anchor_value=None
                target=max(0,min(index+deltas[key],len(self.entries)-1))
                self.ensure_index(target);lo,hi=sorted((self.anchor,target));self.mark_range(lo,hi);return
            self.ensure_index(index+deltas[key]);return
        if key==Qt.Key.Key_Home:self.ensure_index(0);return
        if key==Qt.Key.Key_End:self.ensure_index(len(self.entries)-1);return
        if key==Qt.Key.Key_Space and self.current():self.toggle.emit(self.current());return
        if key in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and self.current():self.preview.emit(self.current());return
        super().keyPressEvent(event)

class Hotkeys(QObject):
    """Single-key shortcuts are ignored while typing.

    * Tab-specific bindings and providers are evaluated before global ones (tab wins).
    * add() never raises: a conflict is recorded in ``conflicts`` and logged.
    * The numeric keypad counts as the number row.
    """
    def __init__(self,window):
        super().__init__(window);self.window=window;self.bindings=[];self.providers=[];self.conflicts=[]
        QApplication.instance().installEventFilter(self)
    @staticmethod
    def normalize(key,modifiers):
        return (int(key),modifiers & ~Qt.KeyboardModifier.KeypadModifier)
    def add(self,key,label,fn,tab=None,widget=None,typing=False,override=False):
        sequence=QKeySequence(key)[0]
        code=self.normalize(sequence.key(),sequence.keyboardModifiers())
        clash=next((b for b in self.bindings if b['code']==code and (b['tab']==tab or (not override and (b['tab'] is None or tab is None)))),None)
        if clash:
            text=f"Hotkey bentrok: {key} ({label}) dengan {clash['label']}"
            self.conflicts.append(text);logger('hotkeys').warning('AFS-HK-001 %s',text)
            return False
        self.bindings.append(dict(code=code,key=key,label=label,fn=fn,tab=tab,typing=typing))
        if widget:
            existing=widget.toolTip()
            widget.setToolTip((existing+'\n' if existing else '')+label+'  ['+key+']')
            if hasattr(widget,'setText') and widget.metaObject().className()=='QPushButton':
                widget.setText(widget.text()+' ['+key+']')
        return True
    def add_provider(self,tabs,fn):
        """fn(key, modifiers) -> bool handled. Dynamic keys (character digits) live here."""
        self.providers.append((set(tabs),fn))
    def typing_now(self):
        focus=QApplication.focusWidget()
        typing=isinstance(focus,(QLineEdit,QAbstractSpinBox,QTextEdit,QPlainTextEdit))
        if isinstance(focus,(QTextEdit,QPlainTextEdit)) and focus.isReadOnly():typing=False
        if isinstance(focus,QComboBox):typing=True
        return typing
    def eventFilter(self,obj,event):
        if event.type()!=QEvent.Type.KeyPress or event.isAutoRepeat():return False
        if QApplication.activeModalWidget():return False
        active=QApplication.activeWindow()
        if active is not self.window:return False
        typing=self.typing_now()
        tab=self.window.tabs.currentIndex()
        code=self.normalize(event.key(),event.modifiers())
        if not typing and not self.window.task:
            for tabs,fn in self.providers:
                if tab in tabs and fn(event.key(),event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier):
                    event.accept();return True
        for scoped in (True,False):
            for b in self.bindings:
                if b['code']!=code or (b['tab'] is None)==scoped or (b['tab'] is not None and b['tab']!=tab):continue
                if typing and not b['typing']:return False
                if self.window.task and b['key']!='Escape':return False
                b['fn']();event.accept();return True
        return False

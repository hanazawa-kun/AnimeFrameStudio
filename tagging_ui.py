"""Qt widgets for character tagging: the quick bar, the manager, crop-tag editor, and export dialog."""
from __future__ import annotations
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                             QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import core
import tag_export
import tagging
from app_logging import logger


def _btn(text, fn=None):
    b = QPushButton(text)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if fn:
        b.clicked.connect(fn)
    return b


class CharacterBar(QWidget):
    """One-click character buttons shown above the images (Selection, Selected, Cropper)."""
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.buttons = {}
        self.holder = QHBoxLayout()
        self.layout_.addWidget(QLabel('Characters:'))
        self.layout_.addLayout(self.holder)
        self.layout_.addStretch(1)
        self.state = QLabel('')
        self.layout_.addWidget(self.state)
        self.auto = QCheckBox('Auto-advance')
        self.auto.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.auto.setToolTip('Move to the next image after tagging.')
        self.layout_.addWidget(self.auto)
        for text, fn in [('＋', studio.tag_quick_add), ('Manage…', studio.tag_manage), ('Export by character…', studio.tag_export_dialog)]:
            self.layout_.addWidget(_btn(text, fn))

    def refresh(self):
        while self.holder.count():
            item = self.holder.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.buttons = {}
        for ch in self.studio.characters:
            if ch['archived']:
                continue
            b = _btn(f"[{ch['hotkey'] or '–'}] {ch['name']}")
            b.setCheckable(True)
            b.setStyleSheet(f"QPushButton{{border:2px solid {ch['color']};padding:3px 8px;}}QPushButton:checked{{background:{ch['color']};color:#0b1220;}}")
            b.clicked.connect(lambda _=False, cid=ch['id']: self.studio.tag_toggle_id(cid))
            self.holder.addWidget(b)
            self.buttons[ch['id']] = b
        self.update_state()

    def update_state(self):
        ids = self.studio.target_tags()
        for cid, b in self.buttons.items():
            b.blockSignals(True)
            b.setChecked(cid in ids)
            b.blockSignals(False)
        self.state.setText(self.studio.hotkey_state_text())


class CharacterDialog(QDialog):
    """Add / rename / recolor / change hotkey / archive / merge. Changes apply immediately."""
    COLUMNS = ['Color', 'Name', 'Shortcut', 'Frames', 'Archived']

    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.setWindowTitle('Manage characters')
        self.resize(640, 420)
        v = QVBoxLayout(self)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        v.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, fn in [('Add…', self.add), ('Rename…', self.rename), ('Color…', self.recolor), ('Shortcut…', self.hotkey),
                         ('Archive / restore', self.archive), ('Merge into…', self.merge), ('Delete', self.delete)]:
            row.addWidget(_btn(text, fn))
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(_btn('Import profile…', self.import_profile))
        row.addWidget(_btn('Export profile…', self.export_profile))
        row.addWidget(_btn('Export tags (.json)…', lambda: (self.accept(), self.studio.tag_json_export())))
        row.addWidget(_btn('Import tags (.json)…', lambda: (self.accept(), self.studio.tag_json_import())))
        row.addStretch(1)
        row.addWidget(_btn('Close', self.accept))
        v.addLayout(row)
        self.note = QLabel('Use 1–9 as shortcuts. Archived characters keep their tags and are included in exports.')
        v.addWidget(self.note)
        self.fill()

    def fill(self):
        chars = tagging.list_characters(self.studio.root, True)
        counts = tagging.character_counts(self.studio.root)
        self.table.setRowCount(len(chars))
        for i, c in enumerate(chars):
            swatch = QTableWidgetItem('')
            swatch.setBackground(QColor(c['color']))
            swatch.setData(Qt.ItemDataRole.UserRole, c['id'])
            values = [c['name'], c['hotkey'] or '–', str(counts.get(c['id'], 0)), 'Yes' if c['archived'] else '']
            self.table.setItem(i, 0, swatch)
            for j, text in enumerate(values, 1):
                self.table.setItem(i, j, QTableWidgetItem(text))

    def current_id(self):
        r = self.table.currentRow()
        return self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 else None

    def run(self, fn):
        try:
            fn()
        except ValueError as exc:
            logger().info('AFS-TAG-011 Character dialog rejected input: %s', exc)
            self.note.setText('⚠ ' + str(exc))
            return
        self.note.setText('Saved.')
        self.studio.tags_reload_characters()
        self.fill()

    def add(self):
        name, ok = QInputDialog.getText(self, 'New character', 'Character name (also used for the export folder):')
        if ok:
            self.run(lambda: tagging.add_character(self.studio.root, name))

    def rename(self):
        cid = self.current_id()
        if cid:
            old = next(c['name'] for c in tagging.list_characters(self.studio.root, True) if c['id'] == cid)
            name, ok = QInputDialog.getText(self, 'Rename character', 'New name:', text=old)
            if ok:
                self.run(lambda: tagging.update_character(self.studio.root, cid, name=name))

    def recolor(self):
        cid = self.current_id()
        if cid:
            color = QColorDialog.getColor(parent=self)
            if color.isValid():
                self.run(lambda: tagging.update_character(self.studio.root, cid, color=color.name()))

    def hotkey(self):
        cid = self.current_id()
        if cid:
            key, ok = QInputDialog.getItem(self, 'Shortcut', 'Digit 1–9 (leave blank for no shortcut):', ['', *tagging.HOTKEYS], 0, False)
            if ok:
                self.run(lambda: tagging.update_character(self.studio.root, cid, hotkey=key or None))

    def archive(self):
        cid = self.current_id()
        if cid:
            row = next(c for c in tagging.list_characters(self.studio.root, True) if c['id'] == cid)
            self.run(lambda: tagging.set_archived(self.studio.root, cid, not row['archived']))

    def merge(self):
        cid = self.current_id()
        others = [c for c in tagging.list_characters(self.studio.root, True) if c['id'] != cid]
        if cid and others:
            name, ok = QInputDialog.getItem(self, 'Merge characters', 'Move all tags to:', [c['name'] for c in others], 0, False)
            if ok:
                target = next(c['id'] for c in others if c['name'] == name)
                self.run(lambda: tagging.merge_characters(self.studio.root, cid, target))
                self.studio.tags_reload_all()

    def delete(self):
        cid = self.current_id()
        if cid:
            self.run(lambda: tagging.delete_character(self.studio.root, cid))

    def export_profile(self):
        import tag_io
        path, _ = QFileDialog.getSaveFileName(self, 'Export character profile', 'characters.json', 'JSON (*.json)')
        if path:
            self.run(lambda: tag_io.export_profile(self.studio.root, path))

    def import_profile(self):
        import tag_io
        path, _ = QFileDialog.getOpenFileName(self, 'Import character profile', '', 'JSON (*.json)')
        if path:
            self.run(lambda: tag_io.import_profile(self.studio.root, path))


class CropTagDialog(QDialog):
    """Edit tags for every crop of a frame. Clear 'Inherit frame tags' to customize a crop."""
    def __init__(self, studio, frame):
        super().__init__(studio)
        self.studio, self.frame = studio, frame
        self.root = studio.root
        self.setWindowTitle(f"Tag crop • frame {frame['n'] + frame['frame_offset']}")
        self.resize(720, 360)
        self.chars = [c for c in studio.characters if not c['archived']]
        self.crops = tagging.crops_of_frame(self.root, frame['video'], frame['n'])
        v = QVBoxLayout(self)
        v.addWidget(QLabel('New crops inherit the frame tags. Clear "Inherit frame tags" to edit the tags for a crop.'))
        self.table = QTableWidget(len(self.crops), 2 + len(self.chars))
        self.table.setHorizontalHeaderLabels(['Crop', 'Inherit frame tags', *[c['name'] for c in self.chars]])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.table, 1)
        self.fill()
        row = QHBoxLayout()
        for text, fn in [('Inherit on all crops', self.follow_all), ('Copy current tags to all crops', self.freeze), ('Save', self.save)]:
            row.addWidget(_btn(text, fn))
        row.addStretch(1)
        row.addWidget(_btn('Close', self.reject))
        v.addLayout(row)
        self.table.itemChanged.connect(self.on_change)

    def fill(self):
        self.table.blockSignals(True)
        state = tagging.crop_tag_state(self.root, [c['id'] for c in self.crops]) if self.crops else {}
        for i, crop in enumerate(self.crops):
            custom, ids = state[crop['id']]
            name = QTableWidgetItem(Path(crop['path']).name)
            name.setData(Qt.ItemDataRole.UserRole, crop['id'])
            name.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(i, 0, name)
            self.table.setItem(i, 1, self.check(not custom))
            for j, ch in enumerate(self.chars, 2):
                item = self.check(ch['id'] in ids)
                if not custom:
                    item.setFlags(Qt.ItemFlag.ItemIsUserCheckable)
                self.table.setItem(i, j, item)
        self.table.blockSignals(False)

    @staticmethod
    def check(value):
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        item.setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
        return item

    def on_change(self, item):
        if item.column() == 1:
            follow = item.checkState() == Qt.CheckState.Checked
            self.table.blockSignals(True)
            for j in range(2, self.table.columnCount()):
                cell = self.table.item(item.row(), j)
                cell.setFlags(Qt.ItemFlag.ItemIsUserCheckable | (Qt.ItemFlag.ItemIsEnabled if not follow else Qt.ItemFlag.NoItemFlags))
            self.table.blockSignals(False)

    def save(self):
        try:
            for i, crop in enumerate(self.crops):
                if self.table.item(i, 1).checkState() == Qt.CheckState.Checked:
                    tagging.reset_crop_tags(self.root, [crop['id']])
                else:
                    ids = [ch['id'] for j, ch in enumerate(self.chars, 2) if self.table.item(i, j).checkState() == Qt.CheckState.Checked]
                    tagging.set_crop_tags(self.root, crop['id'], ids)
        except (ValueError, OSError) as exc:
            logger().warning('AFS-TAG-010 crop tag save failed: %s', exc)
            QMessageBox.warning(self, 'Tag crop', str(exc))
            return
        self.accept()

    def follow_all(self):
        tagging.reset_crop_tags(self.root, [c['id'] for c in self.crops])
        self.fill()

    def freeze(self):
        tagging.freeze_crop_tags(self.root, self.frame['video'], self.frame['n'])
        self.fill()


class ExportDialog(QDialog):
    """Options for the by-character export. Defaults: copy, include crops, untagged stay where they are."""
    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.setWindowTitle('Export by character')
        self.resize(560, 260)
        form = QFormLayout(self)
        self.scope = QComboBox()
        self.scope.addItem('All episodes', None)
        for v in studio.videos:
            self.scope.addItem(f"{v['season']} E{v['episode']}", v['id'])
        self.dest = QLineEdit(str(tag_export.default_destination(studio.root)))
        browse = _btn('…', self.browse)
        row = QHBoxLayout()
        row.addWidget(self.dest, 1)
        row.addWidget(browse)
        self.action = QComboBox()
        self.action.addItem('Copy (default)', 'copy')
        self.action.addItem('Hard link (saves space; requires the same NTFS volume)', 'hardlink')
        self.crops = QCheckBox('Include crops (inherit frame tags unless overridden)')
        self.crops.setChecked(True)
        self.each = QCheckBox('Export images with multiple tags to each character folder')
        self.prune = QCheckBox('Remove outdated exports created by the app when tags change')
        self.prune.setChecked(True)
        form.addRow('Episode', self.scope)
        form.addRow('Destination folder', row)
        form.addRow('Export method', self.action)
        form.addRow(self.crops)
        form.addRow(self.each)
        form.addRow(self.prune)
        form.addRow(QLabel('Only tagged images are exported.\nThe app leaves the original files in place and does not modify them.'))
        buttons = QDialogButtonBox()
        self.preview_button = buttons.addButton('Preview', QDialogButtonBox.ButtonRole.ActionRole)
        self.run_button = buttons.addButton('Export', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.preview_button.clicked.connect(self.preview)
        self.want_preview = False
        form.addRow(buttons)

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, 'Choose export destination', self.dest.text())
        if path:
            self.dest.setText(path)

    def preview(self):
        self.want_preview = True
        self.accept()

    def options(self):
        vid = self.scope.currentData()
        return dict(dest=Path(self.dest.text().strip()), video_ids=[vid] if vid else None, include_crops=self.crops.isChecked(),
                    copy_each=self.each.isChecked(), action=self.action.currentData(), prune=self.prune.isChecked())

"""图片、字体、LVGL 与颜色工具。"""
import json
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget)
from aibox.core.resources import convert_image, convert_font, color_values
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.ui.dashboard import label
from aibox.ui.panels import OutputPanel, Section, form as compact_form, primary, split
from aibox.ui.task_page import TaskPage


class ResourcesPage(TaskPage):
    def __init__(self):
        super().__init__()
        outer = QVBoxLayout(self)
        inputs = Section('资源参数', 'edit', 'violet')
        layout = inputs.body
        self.tabs = ToolPageTabs()
        layout.addWidget(self.tabs, 1)
        self.fields={}; self._form('image','图片取模',[
            ('source','图片路径','',None),('mode','模式','lvgl9',('raw','lvgl8','lvgl9')),('pixel_format','像素格式','RGB565',('MONO','RGB565','RGB888','ARGB8888')),
            ('endian','RGB565 字节序（LVGL 仅小端）','little',('little','big')),('scan','单色扫描','row',('row','column')),('bit_order','单色位序','msb',('msb','lsb')),
            ('threshold','单色阈值 0–255','128',None),('background','无 Alpha 格式的背景','#FFFFFF',None),('align','彩色行对齐 1/4/8/16/32/64','1',None)])
        self._form('font','字体 / LVGL',[
            ('fonts','字体路径（每行一个，最多8个）','',None),('chars','字符列表','0123456789ABCabc',None),('size','字号（1–128）','24',None),('bpp','位深','4',('1','2','4','8')),
            ('mode','模式','lvgl9',('raw','lvgl8','lvgl9'))])
        self.color = QLineEdit('#FF0000'); color_page=QWidget(); color_layout=QFormLayout(color_page); color_layout.addRow('颜色 #RRGGBB',self.color)
        sample = QHBoxLayout()
        self.swatch = QLabel()
        self.swatch.setFixedSize(82, 48)
        self.color_values = label('', mono=True, tone='rx')
        self.color_values.setWordWrap(True)
        sample.addWidget(self.swatch)
        sample.addWidget(self.color_values, 1)
        color_layout.addRow(sample)
        self.color.textChanged.connect(self._preview_color)
        self._preview_color(self.color.text())
        self.tabs.addTab(color_page, '颜色')
        self.output_options = QWidget()
        options = QVBoxLayout(self.output_options)
        options.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.output_options)
        self.invert=QCheckBox('单色反相（1 表示墨点，反相后相反）'); options.addWidget(self.invert)
        self.name=QLineEdit('asset'); self.format=QComboBox(); self.format.addItems(['c','bin']); self.output_path=QLineEdit()
        form=QFormLayout(); form.addRow('C 标识符',self.name); form.addRow('输出格式',self.format)
        row=QHBoxLayout(); row.addWidget(self.output_path,1); choose=QPushButton('新输出位置…'); choose.clicked.connect(self.choose_output); row.addWidget(choose); form.addRow('输出文件',row); options.addLayout(form)
        note = label('输出会附带 .preview.png 和 .json。raw 字体使用 AIFN 格式，LVGL 字体转换需要 Node.js 和 lv_font_conv。', muted=True)
        note.setWordWrap(True)
        options.addWidget(note)
        actions=QHBoxLayout(); self.run_button=primary(QPushButton('转换 / 计算'), 'play'); self.run_button.clicked.connect(self.run)
        self.cancel_button=QPushButton('取消'); self.cancel_button.clicked.connect(self._cancel.set)
        actions.addWidget(self.run_button); actions.addWidget(self.cancel_button); layout.addLayout(actions)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMaximumHeight(190)
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._preview_image = QPixmap()
        self.preview.installEventFilter(self)
        self.result = QPlainTextEdit()
        panel = OutputPanel('预览与参数', self.result, '转换后查看资源预览、输出路径及格式信息。')
        self.result_colors = self.result.highlighter
        panel.body.insertWidget(1, self.preview)
        outer.addWidget(split(inputs, panel, (11, 9)))
        self.tabs.currentChanged.connect(self._page_changed)
        for key in ('mode', 'pixel_format'):
            self.fields['image'][key].currentTextChanged.connect(self._image_options)
        self._image_options()
        self.activity_changed.connect(self._controls); self._controls()

    def eventFilter(self, obj, event):
        if obj is self.preview and event.type() == QEvent.Resize:
            self._scale_preview()
        return super().eventFilter(obj, event)

    def _scale_preview(self):
        if not self._preview_image.isNull():
            self.preview.setPixmap(self._preview_image.scaled(
                max(1, self.preview.width()), 180, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _page_changed(self, index):
        self.result.clear()
        self._preview_image = QPixmap()
        self.preview.clear()
        self.output_options.setVisible(index != 2)
        self.preview.setVisible(index != 2)
        self._image_options()

    def _image_options(self):
        fields = self.fields['image']
        mode = fields['mode'].currentText()
        fmt = fields['pixel_format'].currentText()
        mono = fmt == 'MONO'
        for key in ('scan', 'bit_order', 'threshold'):
            self._image_form.setRowVisible(fields[key], mono)
        self._image_form.setRowVisible(fields['endian'], fmt == 'RGB565' and mode == 'raw')
        self._image_form.setRowVisible(fields['align'], not mono and mode != 'lvgl8')
        self._image_form.setRowVisible(fields['background'], fmt != 'ARGB8888')
        self.invert.setVisible(self.tabs.currentIndex() == 0 and mono)
        self.fields['image']['pixel_format'].setToolTip(
            '单色仅支持 raw。LVGL 使用小端，v8 仅支持 RGB565 和 ARGB8888。')

    def _image_values(self):
        # Keep the user's other format settings intact when switching modes.
        values = self.values('image')
        mono = values['pixel_format'] == 'MONO'
        values['threshold'] = int(values['threshold']) if mono else 128
        values['invert'] = mono and self.invert.isChecked()
        values['align'] = 1 if mono or values['mode'] == 'lvgl8' else int(values['align'])
        if values['pixel_format'] != 'RGB565' or values['mode'] != 'raw':
            values['endian'] = 'little'
        if values['pixel_format'] == 'ARGB8888':
            values['background'] = '#FFFFFF'
        return values

    def _preview_color(self, value):
        try:
            parsed = color_values(value)
        except ValueError as exc:
            self.swatch.clear()
            self.color_values.setText(str(exc))
            return
        swatch = QPixmap(self.swatch.size())
        swatch.fill(QColor(parsed['hex']))
        self.swatch.setPixmap(swatch)
        r, g, b = parsed['rgb']
        self.color_values.setText(f"RGB  {r}, {g}, {b}      RGB565  {parsed['rgb565']}")

    def _form(self,key,title,definitions):
        page = QWidget()
        form = compact_form()
        page.setLayout(form)
        form.setContentsMargins(8, 8, 8, 8)
        if key == 'image':
            self._image_form = form
        self.fields[key] = {}
        for name,label,default,choices in definitions:
            if choices: field=QComboBox(); field.addItems(choices); field.setCurrentText(default)
            elif name in ('fonts','chars'): field=QPlainTextEdit(default); field.setMaximumHeight(75)
            else: field=QLineEdit(default)
            self.fields[key][name]=field
            if name in ('source','fonts'):
                row=QHBoxLayout(); row.addWidget(field,1); button=QPushButton('选择…'); button.clicked.connect(lambda checked=False,k=key,n=name:self.choose_source(k,n)); row.addWidget(button); form.addRow(label,row)
            else: form.addRow(label,field)
        self.tabs.addTab(page,title)

    def choose_source(self,key,name):
        if name=='fonts':
            files,_=QFileDialog.getOpenFileNames(self,'字体文件','','字体 (*.ttf *.otf *.woff)')
            if files: self.fields[key][name].setPlainText('\n'.join(files))
        else:
            path,_=QFileDialog.getOpenFileName(self,'图片文件','','图片 (*.png *.jpg *.jpeg *.bmp *.gif)')
            if path: self.fields[key][name].setText(path)

    def choose_output(self):
        path,_=QFileDialog.getSaveFileName(self,'生成新资源（不覆盖已有文件）',self.output_path.text(),'资源 (*.%s)'%self.format.currentText())
        if path:
            from pathlib import Path
            self.output_path.setText(path if Path(path).suffix else path+'.'+self.format.currentText())

    def values(self,key):
        result={}
        for name,field in self.fields[key].items():
            result[name]=field.currentText() if isinstance(field,QComboBox) else field.toPlainText() if isinstance(field,QPlainTextEdit) else field.text()
        return result

    def run(self):
        if self.active:return
        try:
            if self.tabs.currentIndex()==2:
                self.result.setPlainText(json.dumps(color_values(self.color.text()),ensure_ascii=False,indent=2)); return
            output=self.output_path.text().strip()
            if not output:raise ValueError('请选择新的输出文件')
            common=dict(output=output,output_format=self.format.currentText(),name=self.name.text(),cancel=self._cancel)
            if self.tabs.currentIndex()==0:
                values = self._image_values()
                action=lambda:convert_image(**values,**common)
            else:
                values=self.values('font'); values['fonts']=[line.strip() for line in values['fonts'].splitlines() if line.strip()]; values['size']=int(values['size']); values['bpp']=int(values['bpp'])
                action=lambda:convert_font(**values,**common)
            self._preview_image = QPixmap()
            self.result.setPlainText('转换中…'); self.preview.clear(); self.start_task(action)
        except (ValueError,TypeError) as exc:self.result.setPlainText(str(exc))

    def on_result(self,result,error):
        if error:self.result.setPlainText(error);return
        summary=dict(result); summary.pop('glyphs',None); self.result.setPlainText(json.dumps(summary,ensure_ascii=False,indent=2))
        self._preview_image = QPixmap(result['preview'])
        self._scale_preview()

    def _controls(self):
        self.run_button.setEnabled(not self.active); self.cancel_button.setEnabled(self.active); self.tabs.setEnabled(not self.active); self.output_options.setEnabled(not self.active)

    def settings(self):
        return dict(image=self.values('image'),font=self.values('font'),color=self.color.text(),name=self.name.text(),format=self.format.currentText(),output=self.output_path.text(),invert=self.invert.isChecked())

    def restore_settings(self,settings):
        if self.active:return
        settings=settings if isinstance(settings,dict) else {}
        for key in self.fields:
            values=settings.get(key,{})
            if not isinstance(values,dict):continue
            for name,field in self.fields[key].items():
                if name not in values:continue
                value=str(values[name])
                if isinstance(field,QComboBox):
                    if field.findText(value)>=0:field.setCurrentText(value)
                elif isinstance(field,QPlainTextEdit):field.setPlainText(value)
                else:field.setText(value)
        self.name.setText(str(settings.get('name','asset'))); self.output_path.setText(str(settings.get('output',''))); self.color.setText(str(settings.get('color','#FF0000')))
        self._preview_image = QPixmap()
        self.format.setCurrentText('bin' if settings.get('format')=='bin' else 'c'); self.invert.setChecked(bool(settings.get('invert',False))); self.result.clear(); self.preview.clear()

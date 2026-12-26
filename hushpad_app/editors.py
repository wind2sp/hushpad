"""편집기 두 가지.

RichEdit  — 서식 메모. 웹·워드에서 복사한 서식을 그대로 붙이고, 이미지·스크린샷·동영상을 넣을 수 있다.
            내용의 '텍스트만' 버전은 항상 함께 저장되어, 밖으로 복사할 때 서식 포함/텍스트만을 고를 수 있다.
CodeEdit  — 텍스트 메모. HTML·JSON·코드를 고칠 때. 붙여넣기는 언제나 텍스트만, 줄 번호·자동 들여쓰기·색 구분.
"""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QEvent, QMimeData, QRect, QRegularExpression, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QDrag, QPixmap, QFont, QFontDatabase, QImage, QKeySequence, QPainter,
                           QSyntaxHighlighter, QTextCharFormat, QAction, QIcon, QTextBlockFormat, QTextCursor, QTextFormat, QTextImageFormat, QTextLayout, QTextLength,
                           QTextListFormat)
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QPlainTextEdit, QTextEdit, QWidget

from . import plat
from .common import DEFAULTS, data_url_to_image, image_to_data_url, mark_private, share_image_files
from .i18n import tr

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".jfif", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico"}


def _dropped_images(src: QMimeData) -> list | None:
    """탐색기에서 끌어온 것이 모두 그림 파일이면 그 경로 목록, 아니면 None."""
    if not src.hasUrls():
        return None
    urls = src.urls()
    files = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
    if files and len(files) == len(urls) and all(f.suffix.lower() in IMAGE_EXT for f in files):
        return files
    return None
_REMOTE_IMG = re.compile(r"<img\b[^>]*\bsrc\s*=\s*[\"']?(?:https?:|file:|//)[^>]*>", re.I)
MAX_DISPLAY_W = 900
MAX_DISPLAY_H = 900   # 세로로 긴 그림(휴대폰 화면 캡처 등)은 이 높이 안으로 줄여 보인다 (원본 해상도는 그대로)

# ---------------------------------------------------------------- 그림 짧은 이름
# 그림은 메모(HTML)에 data URL(수 MB 글자)로 저장된다. 편집기 안에서도 그 긴 이름을 쓰면 Qt가 화면을 그릴 때마다
# 그 글자를 주소로 풀어 그림을 찾느라 큰 그림 하나에도 입력이 버벅인다. 그래서 편집기 안에서는 'hpimg:해시' 짧은 이름을 쓰고,
# 원본 data URL은 여기 둔다 (지우지 않는다: 되돌리기·다른 탭 붙여넣기에 쓰임). 저장·복사할 때 다시 data URL로 바꾼다.
IMG_SCHEME = "hpimg"
IMG_KEY_MIME = "application/x-hushpad-image"
_IMG_DATA: dict[str, str] = {}
_DATA_SRC = re.compile(r"""(\bsrc\s*=\s*)(["'])(data:image/[^"';,]*;base64,[^"']*)\2""", re.I)
_KEY_SRC = re.compile(r"""(\bsrc\s*=\s*)(["'])(hpimg:[0-9a-f]{24})\2""")
_SPACE = re.compile(r"\s")


def image_key(data_url: str) -> str:
    import hashlib
    if _SPACE.search(data_url):              # 밖에서 붙인 HTML은 base64 사이에 줄바꿈이 있기도 하다
        data_url = _SPACE.sub("", data_url)
    key = f"{IMG_SCHEME}:" + hashlib.sha1(data_url.encode("ascii", "ignore")).hexdigest()[:24]
    _IMG_DATA.setdefault(key, data_url)
    return key


def intern_images(html: str) -> str:
    """HTML 속 data URL 그림을 짧은 이름으로."""
    if "data:image" not in html:
        return html
    return _DATA_SRC.sub(lambda m: f'{m.group(1)}"{image_key(m.group(3))}"', html)


def expand_images(html: str) -> str:
    """짧은 이름을 원본 data URL로 (저장·복사용)."""
    if f"{IMG_SCHEME}:" not in html:
        return html
    return _KEY_SRC.sub(lambda m: f'{m.group(1)}"{_IMG_DATA.get(m.group(3), m.group(3))}"', html)


def image_of(name: str, doc=None) -> QImage | None:
    """그림 이름(짧은 이름 또는 data URL)의 원본 그림."""
    if name.startswith(f"{IMG_SCHEME}:"):
        if doc is not None:
            from PySide6.QtGui import QTextDocument
            r = doc.resource(QTextDocument.ImageResource, QUrl(name))
            if isinstance(r, QPixmap) and not r.isNull():
                return r.toImage()
            if isinstance(r, QImage) and not r.isNull():
                return r
        name = _IMG_DATA.get(name, "")
    return data_url_to_image(name)


def set_wrap(ed, on: bool) -> None:
    """자동 줄 바꿈. 서식 메모는 끌 때도 배치 폭은 칸 폭으로 두고 글만 줄을 바꾸지 않는다.
    LineWrapMode.NoWrap이면 배치 폭이 0이라 '칸 폭의 100%'로 맞춘 그림이 크기 0으로 사라진다."""
    if isinstance(ed, QTextEdit):
        from PySide6.QtGui import QTextOption
        ed.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        ed.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere if on else QTextOption.WrapMode.NoWrap)
    else:
        ed.setLineWrapMode(ed.LineWrapMode.WidgetWidth if on else ed.LineWrapMode.NoWrap)


def _mark_own_image(md: QMimeData, key: str) -> None:
    """이 프로그램에서 복사한 그림이라는 표시. Windows에서는 복사한 QMimeData를 그대로 돌려받으므로
    속성으로만 달아 다른 프로그램에 넘어가는 형식을 늘리지 않는다."""
    if plat.IS_WIN:
        md.setProperty(IMG_KEY_MIME, key)
    else:
        md.setData(IMG_KEY_MIME, key.encode("ascii"))


def _own_image_key(md: QMimeData) -> str:
    if md.hasFormat(IMG_KEY_MIME):
        return bytes(md.data(IMG_KEY_MIME)).decode("ascii", "ignore")
    return md.property(IMG_KEY_MIME) or ""


def mono_font(pt: int) -> QFont:
    from .theme import code_families
    f = QFont()
    f.setFamilies(code_families())
    f.setStyleHint(QFont.Monospace)
    f.setPointSize(max(7, pt - 1))
    return f


def keep_font_size(ed, e, pt: int) -> None:
    """앱 스타일의 글자 크기(13px)가 입혀지면 설정한 글자 크기로 되돌린다 (텍스트 편집기·일반 텍스트 보기)."""
    if e.type() in (QEvent.FontChange, QEvent.StyleChange, QEvent.Polish):
        want = mono_font(pt)
        if ed.font().pointSize() != want.pointSize():
            ed.setFont(want)


def body_font(pt: int) -> QFont:
    from .theme import ui_families
    f = QFont()
    f.setFamilies(ui_families())
    f.setPointSize(pt)
    return f


READ_WIDTH = 720
# 오른쪽 클릭 › 글자 색·형광펜 (이름은 locales의 color.*)
TEXT_COLORS = (("red", "#d93025"), ("orange", "#e8710a"), ("green", "#188038"),
               ("blue", "#1a73e8"), ("purple", "#8e24aa"), ("gray", "#80868b"))
MARK_COLORS = (("yellow", "#fff176"), ("green", "#c8e6c9"), ("blue", "#bbdefb"), ("pink", "#f8bbd0"))
MARK_TEXT = "#202124"     # 형광펜 위 글자는 어두운 테마에서도 읽히게 진한 색으로
# 줄 첫머리에 이렇게 쓰고 스페이스를 누르면 목록으로 바뀐다
AUTO_LIST = {"[]": "todo", "[ ]": "todo", "- [ ]": "todo", "[x]": "done", "- [x]": "done",
             "-": "bullet", "*": "bullet", "1.": "number"}
# 오른쪽 클릭 › 글자 크기: 기본 크기에 대한 단계(제목과 같은 방식)라 확대·축소해도 비율이 유지된다
TEXT_SIZES = (("small", -1), ("normal", 0), ("large", 2), ("xlarge", 3))
_SIZE_PROPS = (QTextFormat.FontPointSize, QTextFormat.FontPixelSize)
_BODY_SIZE = re.compile(r"""(<body\b[^>]*?)\bfont-size:\s*[\d.]+p[tx];?""", re.I)
_UNCHECKED = QTextBlockFormat.MarkerType.Unchecked
_CHECKED = QTextBlockFormat.MarkerType.Checked
_NOMARK = QTextBlockFormat.MarkerType.NoMarker

DOC_CSS = ("h1 { font-size: 24px; font-weight: 700; } h2 { font-size: 19px; font-weight: 700; } "
           "h3 { font-size: 16px; font-weight: 600; } p, li { margin-top: 2px; margin-bottom: 2px; }")
_VALUE_RE = re.compile(r"""^\s*(?:export\s+)?["']?[\w.\- ]{1,60}["']?\s*[:=]\s*(.+?)\s*,?\s*$""")


def line_value(line: str) -> str:
    """'KEY=값', '"key": "값",' 같은 줄에서 값만 꺼낸다."""
    m = _VALUE_RE.match(line)
    if not m:
        return ""
    v = m.group(1).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'`":
        v = v[1:-1]
    return v if v and v not in ("{", "[") else ""


class _CopyMixin:
    """Ctrl+C / Ctrl+X 를 창(host)의 복사 함수로 보내 클립보드 보호 옵션을 적용.
    Ctrl+휠·터치패드 두 손가락 벌리기/모으기로 글자 크기 확대·축소."""
    host = None
    _wheel_acc = 0
    _pinch_acc = 0.0

    def wheelEvent(self, e):
        # Windows 정밀 터치패드의 두 손가락 확대·축소도 Ctrl+휠로 들어온다
        if e.modifiers() & Qt.ControlModifier:
            self._wheel_acc += e.angleDelta().y()
            while abs(self._wheel_acc) >= 120:
                step = 1 if self._wheel_acc > 0 else -1
                self._wheel_acc -= 120 * step
                self.host.zoom(step)
            e.accept()
            return
        super().wheelEvent(e)

    def event(self, e):
        # macOS 트랙패드 핀치
        if e.type() == QEvent.NativeGesture and e.gestureType() == Qt.ZoomNativeGesture:
            self._pinch_acc += e.value()
            while abs(self._pinch_acc) >= 0.08:
                step = 1 if self._pinch_acc > 0 else -1
                self._pinch_acc -= 0.08 * step
                self.host.zoom(step)
            return True
        return super().event(e)

    def _copy_keys(self, e) -> bool:
        if e.matches(QKeySequence.Copy):
            self.host.copy_selection(self, plain=False)
            return True
        if e.matches(QKeySequence.Cut):
            if self.textCursor().hasSelection() and not self.isReadOnly():
                self.host.copy_selection(self, plain=False)
                self.textCursor().removeSelectedText()
            return True
        return False


def _free_body_size(html: str) -> str:
    """저장할 때 <body>에 적힌 그때의 기본 글자 크기를 뺀다. 그대로 읽으면 모든 글자가 그 크기로
    고정되어 확대·축소가 듣지 않는다."""
    return _BODY_SIZE.sub(r"\1", html, count=1)


# ====================================================================== 서식 메모
class _SizeZoom(QSyntaxHighlighter):
    """크기가 정해진 글(웹에서 붙인 글 등)도 확대·축소에 맞춰 보이게 한다.
    화면에 그릴 때만 바꾸므로 저장 내용·복사·되돌리기 기록에는 들어가지 않는다."""

    def __init__(self, doc, scale: float):
        super().__init__(doc)
        self.scale = scale

    def highlightBlock(self, text):
        for start, length, z in self._sizes(self.currentBlock()):
            self.setFormat(start, length, z)

    def apply_all(self, scale: float) -> None:
        """문서 전체에 한 번에. rehighlight()는 줄마다 다시 배치해 긴 메모에서 몇 초씩 걸린다."""
        self.scale = scale
        doc = self.document()
        blk = doc.begin()
        changed = False
        while blk.isValid():
            out = []
            for start, length, z in self._sizes(blk):
                r = QTextLayout.FormatRange()
                r.start, r.length, r.format = start, length, z
                out.append(r)
            if out or blk.layout().formats():
                blk.layout().setFormats(out)
                changed = True
            blk = blk.next()
        if changed:
            doc.markContentsDirty(0, doc.characterCount())

    def _sizes(self, blk):
        if self.scale == 1:
            return
        it = blk.begin()
        while not it.atEnd():
            fr = it.fragment()
            f = fr.charFormat()
            if not f.isImageFormat():
                z = QTextCharFormat()
                if f.hasProperty(QTextFormat.FontPixelSize):
                    z.setProperty(QTextFormat.FontPixelSize,
                                  max(1, round(f.intProperty(QTextFormat.FontPixelSize) * self.scale)))
                elif f.hasProperty(QTextFormat.FontPointSize):
                    z.setFontPointSize(f.fontPointSize() * self.scale)
                if z.propertyCount():
                    yield fr.position() - blk.position(), fr.length(), z
            it += 1


class RichEdit(_CopyMixin, QTextEdit):
    play_video = Signal(str)

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.setObjectName("Editor")
        self.setAcceptRichText(True)
        self.document().setDefaultFont(body_font(host.cfg["font_pt"]))
        self.document().setDocumentMargin(4)
        self.document().setDefaultStyleSheet(DOC_CSS)
        self.document().setIndentWidth(20)
        self.view_only = False            # 확대·축소로 다시 그리는 중 (내용이 바뀐 것이 아님)
        self._size_zoom = _SizeZoom(self.document(), self._zoom_scale())
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.setMouseTracking(True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        side = max(24, (self.width() - READ_WIDTH) // 2)   # 읽기 좋은 폭(720px)으로 가운데
        m = self.viewportMargins()
        if m.left() != side:
            self.setViewportMargins(side, 22, side, 0)
        self._sync_width()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync_width()

    def _sync_width(self) -> None:
        """글과 그림을 지금 보이는 칸 폭으로 배치한다. 여백·세로 스크롤 막대가 생기며 칸이 좁아질 때
        Qt가 좁아지기 전 폭으로 배치한 채 두는 일이 있어, 큰 그림의 오른쪽이 잘려 보였다."""
        if self.lineWrapMode() != QTextEdit.LineWrapMode.WidgetWidth:
            return
        for _ in range(3):                          # 배치가 바뀌며 스크롤 막대가 생기거나 없어질 수 있다
            vw = self.viewport().width()
            if vw <= 0 or abs(self.document().textWidth() - vw) < 1:
                return
            self.document().setTextWidth(vw)

    def _zoom_scale(self) -> float:
        return self.host.cfg["font_pt"] / DEFAULTS["font_pt"]

    def apply_zoom(self) -> None:
        """설정의 글자 크기로 다시 그린다."""
        self.view_only = True
        try:
            self.document().setDefaultFont(body_font(self.host.cfg["font_pt"]))
            self._size_zoom.apply_all(self._zoom_scale())
        finally:
            self.view_only = False

    def changeEvent(self, e):
        super().changeEvent(e)
        # 앱 스타일의 글자 크기(13px)가 입혀질 때 Qt가 본문 기본 글꼴까지 그 크기로 바꾸므로 되돌린다
        if e.type() in (QEvent.FontChange, QEvent.StyleChange) and hasattr(self, "_size_zoom"):
            self.view_only = True
            try:
                self.document().setDefaultFont(body_font(self.host.cfg["font_pt"]))
            finally:
                self.view_only = False

    def paintEvent(self, e):
        super().paintEvent(e)

    def retheme(self):
        pass

    # ------------------------------------------------ 그림 이름 (짧은 이름 ↔ data URL)
    def setHtml(self, html: str) -> None:
        self._size_zoom.scale = 1             # 읽는 동안에는 줄마다 하지 않고, 다 읽은 뒤 한 번에
        super().setHtml(intern_images(_free_body_size(html)))
        self._size_zoom.apply_all(self._zoom_scale())

    def toHtml(self) -> str:
        return expand_images(super().toHtml())

    def loadResource(self, rtype, url):
        if url.scheme() == IMG_SCHEME:
            img = image_of(url.toString())
            return QPixmap.fromImage(img) if img is not None else QPixmap()
        return super().loadResource(rtype, url)

    def comfy(self):
        """줄 간격을 넉넉하게 (본문 150%)."""
        from PySide6.QtGui import QTextBlockFormat
        c = QTextCursor(self.document())
        c.select(QTextCursor.Document)
        bf = QTextBlockFormat()
        bf.setLineHeight(150, 1)  # ProportionalHeight
        c.mergeBlockFormat(bf)

    # ------------------------------------------------ 붙여넣기
    def canInsertFromMimeData(self, src: QMimeData) -> bool:
        return src.hasImage() or src.hasUrls() or super().canInsertFromMimeData(src)

    def insertFromMimeData(self, src: QMimeData) -> None:
        # 탐색기에서 끌어온 그림 파일: '일반 텍스트로 붙여넣기'가 켜져 있어도 그림으로 넣는다
        # (예전에는 이때 파일 경로 글자가 들어갔다). 못 읽는 그림도 경로 대신 안내만.
        files = _dropped_images(src)
        if files:
            bad = 0
            for f in files:
                img = QImage(str(f))
                if img.isNull():
                    bad += 1
                else:
                    self.insert_image(img)
            if bad:
                self.host.status(tr("ed.image_unreadable", n=bad))
            return
        if self.host.plain_paste_now():
            self.insert_plain(src.text())
            return
        key = _own_image_key(src)
        if key in _IMG_DATA:
            # 이 프로그램에서 복사한 그림: 이미 가진 원본을 그대로 넣는다 (다시 PNG로 만들지 않아 바로 붙는다)
            self.insert_image_key(key)
            return
        if src.hasImage() and not (src.hasText() and src.text().strip()):
            img = QImage(src.imageData())
            if not img.isNull():
                self.insert_image(img)
                return
        if src.hasHtml():
            md = QMimeData()
            md.setHtml(intern_images(_REMOTE_IMG.sub("", _free_body_size(src.html()))))  # 인터넷 그림 주소는 열 수 없어 빈 칸이 되므로 뺌
            if src.hasText():
                md.setText(src.text())
            super().insertFromMimeData(md)
            if "<img" in md.html().lower():
                c = self.textCursor()
                c.joinPreviousEditBlock()    # 붙여넣기와 한 번에 되돌리기
                self.fit_images()
                c.endEditBlock()
            return
        super().insertFromMimeData(src)

    @staticmethod
    @staticmethod
    def fit_format(fmt: QTextImageFormat) -> bool:
        """큰 그림이 메모 폭을 넘거나 너무 길면 줄여 보이게 한다 (보이는 크기만, 그림 데이터는 원본 그대로).
        폭은 메모 칸 안(최대 100%), 세로로 긴 그림은 높이 MAX_DISPLAY_H 안. 바꿀 것이 있으면 True."""
        w, h = fmt.width(), fmt.height()
        if not (w > 0 and h > 0):
            img = image_of(fmt.name())
            if img is None or img.isNull():
                return False
            dpr = img.devicePixelRatio() or 1
            iw, ih = img.width() / dpr, img.height() / dpr
            w = w if w > 0 else min(iw, MAX_DISPLAY_W)
            h = w * ih / iw if iw else ih
        want_w = round(min(w, w * MAX_DISPLAY_H / h), 1) if h > MAX_DISPLAY_H else round(w, 1)
        want_max = QTextLength(QTextLength.PercentageLength, 100)
        if (fmt.hasProperty(QTextFormat.ImageMaxWidth) and fmt.maximumWidth() == want_max
                and not fmt.hasProperty(QTextFormat.ImageHeight) and abs(fmt.width() - want_w) < 0.5):
            return False
        fmt.setWidth(want_w)
        fmt.setMaximumWidth(want_max)
        # 높이를 정해 두면 폭만 줄고 높이는 그대로라 그림이 찌그러진다. 폭만 두면 Qt가 비율대로 높이를 맞춘다.
        fmt.clearProperty(QTextFormat.ImageHeight)
        return True

    @staticmethod
    def _tight_image_line(block) -> bool:
        """그림만 있는 줄은 줄 간격 100% (150%면 큰 그림 아래에 그림 높이 절반만큼 빈칸이 생긴다)."""
        t = block.text()
        if not t or t.strip("￼"):
            return False
        bf = block.blockFormat()
        if bf.lineHeightType() == 1 and bf.lineHeight() == 100:
            return False
        from PySide6.QtGui import QTextBlockFormat
        nf = QTextBlockFormat()
        nf.setLineHeight(100, 1)   # ProportionalHeight
        QTextCursor(block).mergeBlockFormat(nf)
        return True

    def fit_images(self) -> int:
        """문서 안 모든 그림에 fit_format 적용. 바꾼 개수."""
        doc = self.document()
        n = 0
        block = doc.begin()
        while block.isValid():
            self._tight_image_line(block)
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                f = frag.charFormat()
                if f.isImageFormat():
                    fmt = f.toImageFormat()
                    if self.fit_format(fmt):
                        c = QTextCursor(doc)
                        c.setPosition(frag.position())
                        c.setPosition(frag.position() + frag.length(), QTextCursor.KeepAnchor)
                        c.setCharFormat(fmt)
                        n += 1
                it += 1
            block = block.next()
        return n

    def insert_plain(self, text: str) -> None:
        c = self.textCursor()
        c.insertText(text.replace("\r\n", "\n"), QTextCharFormat())
        self.setTextCursor(c)

    def insert_image(self, img: QImage, href: str = "") -> None:
        key = image_key(image_to_data_url(img))
        self._add_image_resource(key, img)
        self.insert_image_key(key, img, href)

    def _add_image_resource(self, key: str, img: QImage) -> None:
        from PySide6.QtGui import QTextDocument
        self.document().addResource(QTextDocument.ImageResource, QUrl(key), QPixmap.fromImage(img))

    def insert_image_key(self, key: str, img: QImage | None = None, href: str = "") -> None:
        if img is None:
            img = image_of(key, self.document())
            if img is None:
                return
        dpr = img.devicePixelRatio() or 1
        w, h = img.width() / dpr, img.height() / dpr
        disp_w = min(w, MAX_DISPLAY_W)
        fmt = QTextImageFormat()
        fmt.setName(key)
        fmt.setWidth(disp_w)
        fmt.setHeight(h * disp_w / w if w else h)
        if href:
            fmt.setAnchor(True)
            fmt.setAnchorHref(href)
            fmt.setToolTip(tr("ed.play_tip"))
        self.fit_format(fmt)
        c = self.textCursor()
        line_fmt = c.blockFormat()                 # 그림 다음 줄은 원래 줄 간격으로
        c.insertImage(fmt)
        self._tight_image_line(c.block())
        c.insertBlock(line_fmt)
        self.setTextCursor(c)
        self.ensureCursorVisible()

    # ------------------------------------------------ 복사
    def createMimeDataFromSelection(self) -> QMimeData:
        # Qt가 주는 QTextEditMimeData는 나중에 덧붙인 형식(그림·클립보드 보호 표시)을 클립보드로 넘기지 않는다.
        # 그래서 내용을 새 QMimeData에 옮겨 담는다.
        src = super().createMimeDataFromSelection()
        c = self.textCursor()
        names = self._image_names_in_selection(c)
        text = src.text().replace("￼", "")
        md = QMimeData()
        if names and not text.strip():
            # 그림만 골랐으면 그림으로만 복사한다. 글자 칸이 있으면 메신저·메일이 빈 글자를 붙여 넣는다.
            img = image_of(names[0], self.document())
            if img is not None:
                md.setImageData(img)
            if len(names) > 1:
                md.setHtml(expand_images(src.html()))
            elif names[0].startswith(f"{IMG_SCHEME}:"):
                _mark_own_image(md, names[0])       # 이 프로그램에 다시 붙일 때 바로
        else:
            md.setHtml(expand_images(src.html()))
            md.setText(text)
        if self.host.cfg["clip_private"]:
            mark_private(md)
        return md

    def _images_in_selection(self, c: QTextCursor) -> list:
        """선택 안의 그림(동영상 미리보기 포함)을 차례대로."""
        out = []
        for name in self._image_names_in_selection(c):
            img = image_of(name, self.document())
            if img is not None:
                out.append(img)
        return out

    def _image_names_in_selection(self, c: QTextCursor) -> list:
        out = []
        if not c.hasSelection():
            return out
        start, end = c.selectionStart(), c.selectionEnd()
        block = self.document().findBlock(start)
        while block.isValid() and block.position() <= end:
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.position() + frag.length() > start and frag.position() < end:
                    f = frag.charFormat()
                    if f.isImageFormat():
                        out.extend([f.toImageFormat().name()] * min(frag.length(), end - max(start, frag.position())))
                it += 1
            block = block.next()
        return out

    def image_at(self, pos) -> QTextImageFormat | None:
        c = self.cursorForPosition(pos)
        for delta in (1, 0):
            cc = QTextCursor(c)
            if delta:
                if not cc.movePosition(QTextCursor.Right):
                    continue
            f = cc.charFormat()
            if f.isImageFormat():
                return f.toImageFormat()
        return None

    # ------------------------------------------------ 키·마우스
    def keyPressEvent(self, e):
        if self._copy_keys(e):
            return
        mods = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier | Qt.MetaModifier)
        if mods == Qt.ControlModifier and e.key() in (Qt.Key_I, Qt.Key_U):
            (self.toggle_italic if e.key() == Qt.Key_I else self.toggle_underline)()
            return
        if mods == (Qt.ControlModifier | Qt.ShiftModifier) and e.key() == Qt.Key_L:
            self.set_list("todo")
            return
        if e.key() == Qt.Key_Space and not mods and self._auto_list():
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not mods:
            super().keyPressEvent(e)
            # 체크한 할 일 다음에 새로 생긴 줄은 빈 칸으로 시작
            k = self.textCursor()
            if k.block().blockFormat().marker() == _CHECKED and not k.block().text():
                bf = k.blockFormat()
                bf.setMarker(_UNCHECKED)
                k.setBlockFormat(bf)
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        """그림을 한 번 누르면 그 그림을 고른다 (Ctrl+C로 바로 복사할 수 있게)."""
        super().mousePressEvent(e)
        self._drag_from = None
        if e.button() == Qt.LeftButton and not e.modifiers():
            c = self._image_cursor(e.position().toPoint())
            if c is not None:
                self.setTextCursor(c)
                self._drag_from = e.position().toPoint()

    def mouseMoveEvent(self, e):
        """그림을 눌러 끌면 그림 파일로 끌어 나간다 (웹 첨부 칸·탐색기·메일에 바로 놓기).
        복사만 한다. 옮기기로 놓으면 메모에서 그림이 지워지므로."""
        start = getattr(self, "_drag_from", None)
        if start is not None and e.buttons() & Qt.LeftButton:
            if (e.position().toPoint() - start).manhattanLength() >= QApplication.startDragDistance():
                self._drag_from = None
                md = self.createMimeDataFromSelection()
                imgs = self._images_in_selection(self.textCursor())
                # 끌 때만 파일로도 준다 (클립보드에 파일을 넣으면 파일 경로가 글자로도 붙어 메신저에 경로가 들어감)
                urls = share_image_files([_IMG_DATA.get(n, n) for n in
                                          self._image_names_in_selection(self.textCursor())])
                if urls:
                    md.setUrls(urls)
                drag = QDrag(self)
                drag.setMimeData(md)
                if imgs:
                    drag.setPixmap(QPixmap.fromImage(imgs[0]).scaled(
                        160, 160, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                drag.exec(Qt.CopyAction)
                return
            return
        super().mouseMoveEvent(e)

    def _image_cursor(self, pos) -> QTextCursor | None:
        """pos 위치의 그림 한 칸을 고른 커서. 그림이 아니면 None."""
        base = self.cursorForPosition(pos).position()
        for p in (base, base - 1):
            if p < 0:
                continue
            c = QTextCursor(self.document())
            c.setPosition(p)
            left = self.cursorRect(c).left()            # 그림 왼쪽 끝
            if not c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor):
                continue
            f = c.charFormat()
            if f.isImageFormat():
                right = self.cursorRect(c).left()       # 그림 오른쪽 끝 (줄여 보인 크기)
                if right <= left:
                    right = left + (f.toImageFormat().width() or 0)
                if left - 2 <= pos.x() <= right + 2:   # 그림 위를 눌렀을 때만 (옆 빈 곳 제외)
                    return c
        return None

    def mouseDoubleClickEvent(self, e):
        f = self.image_at(e.position().toPoint())
        if f is not None and f.anchorHref().startswith("owvideo:"):
            self.play_video.emit(f.anchorHref().split(":", 1)[1])
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            href = self.anchorAt(e.position().toPoint())
            if href.startswith(("http://", "https://")):
                QDesktopServices.openUrl(QUrl(href))
                return
        super().mouseReleaseEvent(e)

    def contextMenuEvent(self, e):
        # 고른 글 밖을 누르면 누른 자리로 커서를 옮긴다 (그 자리에 서식을 주려고)
        c = self.textCursor()
        hit = self.cursorForPosition(e.pos()).position()
        if not c.hasSelection() or not (c.selectionStart() <= hit <= c.selectionEnd()):
            self.setTextCursor(self.cursorForPosition(e.pos()))
        menu = self.createStandardContextMenu(e.pos())
        f = self.image_at(e.pos())
        if f is None and not self.isReadOnly() and menu.actions():
            self.format_actions(menu, menu.actions()[0])
        if f is not None:
            menu.addSeparator()
            href = f.anchorHref()
            if href.startswith("owvideo:"):
                mid = href.split(":", 1)[1]
                menu.addAction(tr("ed.play"), lambda: self.play_video.emit(mid))
                menu.addAction(tr("ed.save_video"), lambda: self.host.export_video(mid))
            img = image_of(f.name(), self.document())
            if img is not None:
                menu.addAction(tr("ed.copy_image"), lambda: self.host.copy_image(img))
                menu.addAction(tr("ed.save_image"), lambda: self._save_image(img))
        menu.addSeparator()
        menu.addAction(tr("ed.copy_plain") + "\t" + plat.key_label("Ctrl+Shift+C"), lambda: self.host.copy_selection(self, plain=True))
        menu.addAction(tr("act.paste_plain") + "\t" + plat.key_label("Ctrl+Shift+V"), self.host.paste_plain)
        if f is not None:
            menu.addAction(tr("act.clear_fmt"), self.host.clear_format)
        menu.exec(e.globalPos())

    # ------------------------------------------------ 서식 (오른쪽 클릭·단축키)
    def _fmt_target(self) -> QTextCursor:
        """서식을 바꿀 곳: 고른 글, 없으면 커서가 들어 있는 낱말. 낱말 밖이면 선택 없는 커서(다음에 쓸 글)."""
        c = self.textCursor()
        if not c.hasSelection():
            w = QTextCursor(c)
            w.select(QTextCursor.WordUnderCursor)
            if w.hasSelection() and w.selectionStart() < c.position() < w.selectionEnd():
                return w
        return c

    def merge_fmt(self, fmt: QTextCharFormat) -> None:
        c = self._fmt_target()
        if c.hasSelection():
            c.mergeCharFormat(fmt)
        else:
            self.mergeCurrentCharFormat(fmt)

    def fmt_state(self) -> QTextCharFormat:
        c = self._fmt_target()
        if c.hasSelection():
            k = QTextCursor(c)
            k.setPosition(c.selectionStart())
            k.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            return k.charFormat()
        return self.currentCharFormat()

    def toggle_bold(self):
        f = QTextCharFormat()
        f.setFontWeight(QFont.Normal if self.fmt_state().fontWeight() > QFont.Normal else QFont.Bold)
        self.merge_fmt(f)

    def toggle_italic(self):
        f = QTextCharFormat()
        f.setFontItalic(not self.fmt_state().fontItalic())
        self.merge_fmt(f)

    def toggle_underline(self):
        f = QTextCharFormat()
        f.setFontUnderline(not self.fmt_state().fontUnderline())
        self.merge_fmt(f)

    def toggle_strike(self):
        f = QTextCharFormat()
        f.setFontStrikeOut(not self.fmt_state().fontStrikeOut())
        self.merge_fmt(f)

    def set_text_size(self, step: int):
        """고른 글의 크기를 기본 크기에 대한 단계로 (0이면 보통). 웹에서 붙은 고정 크기는 지운다."""
        def sized(f: QTextCharFormat) -> QTextCharFormat:
            for prop in (*_SIZE_PROPS, QTextFormat.FontSizeAdjustment):
                f.clearProperty(prop)
            if step:
                f.setProperty(QTextFormat.FontSizeAdjustment, step)
            return f
        c = self._fmt_target()
        if not c.hasSelection():
            self.setCurrentCharFormat(sized(self.currentCharFormat()))
            return
        start, end = c.selectionStart(), c.selectionEnd()
        runs = []
        blk = self.document().findBlock(start)
        while blk.isValid() and blk.position() < end:
            it = blk.begin()
            while not it.atEnd():
                fr = it.fragment()
                a, b = max(start, fr.position()), min(end, fr.position() + fr.length())
                if a < b and not fr.charFormat().isImageFormat():
                    runs.append((a, b, fr.charFormat()))
                it += 1
            blk = blk.next()
        c.beginEditBlock()
        for a, b, f in runs:
            k = QTextCursor(self.document())
            k.setPosition(a)
            k.setPosition(b, QTextCursor.KeepAnchor)
            k.setCharFormat(sized(f))
        c.endEditBlock()

    def text_size(self):
        """지금 글의 크기 단계. 크기가 따로 정해진 글(웹에서 붙인 글)이면 None."""
        f = self.fmt_state()
        if any(f.hasProperty(p) for p in _SIZE_PROPS):
            return None
        return f.intProperty(QTextFormat.FontSizeAdjustment)

    def set_text_color(self, color):
        """None이면 기본 색(테마를 따름)."""
        if color is None:
            self._clear_char_prop(self._fmt_target(), QTextFormat.ForegroundBrush)
            return
        f = QTextCharFormat()
        f.setForeground(QColor(color))
        self.merge_fmt(f)

    def set_highlight(self, color):
        if color is None:
            self._clear_char_prop(self._fmt_target(), QTextFormat.BackgroundBrush, drop_mark_text=True)
            return
        f = QTextCharFormat()
        f.setBackground(QColor(color))
        if not self.fmt_state().hasProperty(QTextFormat.ForegroundBrush):
            f.setForeground(QColor(MARK_TEXT))
        self.merge_fmt(f)

    def _clear_char_prop(self, c: QTextCursor, prop, drop_mark_text=False):
        """선택 안의 글자마다 서식 하나를 지운다 (mergeCharFormat으로는 지울 수 없어서)."""
        def strip(f: QTextCharFormat) -> QTextCharFormat:
            if drop_mark_text and f.foreground().color().name() == MARK_TEXT:
                f.clearForeground()
            f.clearProperty(prop)
            return f
        if not c.hasSelection():
            self.setCurrentCharFormat(strip(self.currentCharFormat()))
            return
        start, end = c.selectionStart(), c.selectionEnd()
        c.beginEditBlock()
        for pos in range(start, end):
            k = QTextCursor(self.document())
            k.setPosition(pos)
            k.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            if not k.charFormat().isImageFormat():
                k.setCharFormat(strip(k.charFormat()))
        c.endEditBlock()

    @staticmethod
    def _kind_of(blk) -> str:
        """그 줄의 목록 종류: todo / done / bullet / number / ''."""
        m = blk.blockFormat().marker()
        if m == _UNCHECKED:
            return "todo"
        if m == _CHECKED:
            return "done"
        lst = blk.textList()
        if lst is None:
            return ""
        return "number" if lst.format().style() == QTextListFormat.ListDecimal else "bullet"

    def list_kind(self) -> str:
        return self._kind_of(self.textCursor().block())

    def set_list(self, kind: str):
        """고른 줄들(없으면 지금 줄)을 할 일·글머리 기호·번호 목록으로. 이미 그 목록이면 목록을 푼다."""
        c = self.textCursor()
        cur = self.list_kind()
        undo = cur == kind or (kind == "todo" and cur == "done")
        start, end = c.selectionStart(), c.selectionEnd()
        blocks = []
        b = self.document().findBlock(start)
        while b.isValid() and b.position() <= end:
            blocks.append(b)
            b = b.next()
        c.beginEditBlock()
        for blk in blocks:
            lst = blk.textList()
            if undo:
                if lst is not None:
                    lst.remove(blk)
                k = QTextCursor(blk)
                bf = k.blockFormat()
                bf.setMarker(_NOMARK)
                bf.setIndent(0)
                k.setBlockFormat(bf)
                continue
            want_num = kind == "number"
            if lst is not None and (lst.format().style() == QTextListFormat.ListDecimal) != want_num:
                lst.remove(blk)
                lst = None
            if lst is None:
                prev = blk.previous()
                plst = prev.textList() if prev.isValid() else None
                same_kind = {"todo": ("todo", "done"), "done": ("todo", "done")}.get(kind, (kind,))
                if plst is not None and self._kind_of(prev) in same_kind:
                    plst.add(blk)                       # 바로 위 목록에 이어 붙인다
                else:
                    lf = QTextListFormat()
                    lf.setStyle(QTextListFormat.ListDecimal if want_num else QTextListFormat.ListDisc)
                    QTextCursor(blk).createList(lf)
            k = QTextCursor(blk)
            bf = k.blockFormat()
            bf.setMarker(_UNCHECKED if kind == "todo" else _CHECKED if kind == "done" else _NOMARK)
            bf.setLineHeight(150, 1)                  # 본문과 같은 줄 간격 (comfy)
            k.setBlockFormat(bf)
        c.endEditBlock()

    def _auto_list(self) -> bool:
        """줄 첫머리의 '[] '·'- '·'1. ' 같은 글을 목록으로 바꾼다 (스페이스를 누른 순간)."""
        c = self.textCursor()
        if c.hasSelection() or c.block().textList() is not None:
            return False
        kind = AUTO_LIST.get(c.block().text()[:c.positionInBlock()])
        if kind is None:
            return False
        c.beginEditBlock()
        c.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
        c.removeSelectedText()
        c.endEditBlock()
        self.setTextCursor(c)
        self.set_list(kind)
        return True

    @staticmethod
    def _color_icon(color) -> QIcon:
        pm = QPixmap(14, 14)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor("#9aa0a6"))
        if color:
            p.setBrush(QColor(color))
        p.drawRoundedRect(1, 1, 12, 12, 3, 3)
        if not color:
            p.drawLine(3, 11, 11, 3)
        p.end()
        return QIcon(pm)

    def format_actions(self, menu: QMenu, before) -> None:
        """오른쪽 클릭 메뉴 맨 위에 서식 항목들을 넣는다."""
        st = self.fmt_state()
        items = []

        def act(text, slot, keys="", checked=None):
            a = QAction(text + ("\t" + plat.key_label(keys) if keys else ""), menu)
            a.triggered.connect(slot)
            if checked is not None:
                a.setCheckable(True)
                a.setChecked(bool(checked))
            items.append(a)

        def sep():
            a = QAction(menu)
            a.setSeparator(True)
            items.append(a)

        kind = self.list_kind()
        act(tr("fmt.todo"), lambda: self.set_list("todo"), "Ctrl+Shift+L", kind in ("todo", "done"))
        act(tr("fmt.bullets"), lambda: self.set_list("bullet"), "", kind == "bullet")
        act(tr("fmt.numbers"), lambda: self.set_list("number"), "", kind == "number")
        sep()
        act(tr("act.bold"), self.toggle_bold, "Ctrl+B", st.fontWeight() > QFont.Normal)
        act(tr("fmt.italic"), self.toggle_italic, "Ctrl+I", st.fontItalic())
        act(tr("fmt.underline"), self.toggle_underline, "Ctrl+U", st.fontUnderline())
        act(tr("fmt.strike"), self.toggle_strike, "", st.fontStrikeOut())
        zm = QMenu(tr("fmt.size"), menu)
        now = self.text_size()
        for key, step in TEXT_SIZES:
            a = zm.addAction(tr("size." + key), lambda step=step: self.set_text_size(step))
            a.setCheckable(True)
            a.setChecked(step == now)
        items.append(zm.menuAction())
        cm = QMenu(tr("fmt.color"), menu)
        cm.addAction(self._color_icon(None), tr("color.default"), lambda: self.set_text_color(None))
        for key, col in TEXT_COLORS:
            cm.addAction(self._color_icon(col), tr("color." + key), lambda col=col: self.set_text_color(col))
        hm = QMenu(tr("fmt.highlight"), menu)
        hm.addAction(self._color_icon(None), tr("color.none"), lambda: self.set_highlight(None))
        for key, col in MARK_COLORS:
            hm.addAction(self._color_icon(col), tr("color." + key), lambda col=col: self.set_highlight(col))
        items.append(cm.menuAction())
        items.append(hm.menuAction())
        act(tr("act.clear_fmt"), self.host.clear_format)
        sep()
        for a in items:
            menu.insertAction(before, a)

    def _save_image(self, img: QImage):
        fn, _ = QFileDialog.getSaveFileName(self, tr("ed.save_image_title"), "image.png", "PNG (*.png);;JPEG (*.jpg)")
        if fn:
            img.save(fn)


# ====================================================================== 텍스트 메모
class PlainView(QPlainTextEdit):
    """'일반 텍스트로 보기' 화면."""

    def __init__(self, host):
        super().__init__(readOnly=True)
        self.host = host

    def changeEvent(self, e):
        super().changeEvent(e)
        if hasattr(self, "host"):
            keep_font_size(self, e, self.host.cfg["font_pt"])


class _LineArea(QWidget):
    def __init__(self, ed):
        super().__init__(ed)
        self.ed = ed

    def sizeHint(self):
        return QSize(self.ed.line_area_width(), 0)

    def paintEvent(self, e):
        self.ed.paint_lines(e)


class CodeHighlighter(QSyntaxHighlighter):
    """JSON·HTML·코드에 가벼운 색 구분 (내용을 바꾸지 않음)."""

    def __init__(self, doc, dark: bool):
        super().__init__(doc)
        pal = {
            "key": "#7cc4ff" if dark else "#0b5cad",
            "str": "#e6b673" if dark else "#a3410f",
            "num": "#b5e08a" if dark else "#2f7d1f",
            "kw": "#d79cff" if dark else "#8a2bb5",
            "tag": "#ff8f8f" if dark else "#b0182e",
            "attr": "#9fd6c8" if dark else "#1c7a6a",
            "cmt": "#8a8a8a",
        }

        def fmt(c, bold=False, italic=False):
            f = QTextCharFormat()
            f.setForeground(QColor(c))
            if bold:
                f.setFontWeight(QFont.Bold)
            f.setFontItalic(italic)
            return f
        R = QRegularExpression
        self.rules = [
            (R(r"</?[A-Za-z][\w:.-]*|/?>"), fmt(pal["tag"])),
            (R(r"\b[\w:-]+(?==)"), fmt(pal["attr"])),
            (R(r"\b(true|false|null|None|True|False)\b"), fmt(pal["kw"], bold=True)),
            (R(r"(?<![\w.])-?\d+(\.\d+)?([eE][+-]?\d+)?\b"), fmt(pal["num"])),
            (R(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'"), fmt(pal["str"])),
            (R(r"\"(?:[^\"\\]|\\.)*\"(?=\s*:)"), fmt(pal["key"])),
            (R(r"<!--.*?-->|(?<![:\"'\w])//[^\n]*$"), fmt(pal["cmt"], italic=True)),
        ]

    def highlightBlock(self, text):
        if len(text) > 4000:
            return  # 아주 긴 한 줄(압축된 JSON 등)은 색칠하지 않아 느려지지 않게
        for rx, f in self.rules:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), f)


class CodeEdit(_CopyMixin, QPlainTextEdit):
    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.setObjectName("CodeEditor")
        self.setFont(mono_font(host.cfg["font_pt"]))
        self.document().setDocumentMargin(8)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.lines = _LineArea(self)
        self.blockCountChanged.connect(self._update_margin)
        self.updateRequest.connect(self._update_area)
        self.cursorPositionChanged.connect(self._mark_line)
        self._update_margin()
        self.hl = None
        self.retheme()

    def changeEvent(self, e):
        super().changeEvent(e)
        if self.host is not None:
            keep_font_size(self, e, self.host.cfg["font_pt"])

    def retheme(self):
        dark = getattr(self.host, "t", {}).get("dark", self.palette().base().color().lightness() < 128)
        if self.hl is not None:
            self.hl.setDocument(None)
        self.hl = CodeHighlighter(self.document(), dark)
        self.lines.update()

    # 줄 번호
    def line_area_width(self) -> int:
        digits = max(3, len(str(max(1, self.blockCount()))))
        return 22 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_margin(self, *_):
        self.setViewportMargins(self.line_area_width(), 0, 0, 0)

    def _update_area(self, rect, dy):
        if dy:
            self.lines.scroll(0, dy)
        else:
            self.lines.update(0, rect.y(), self.lines.width(), rect.height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cr = self.contentsRect()
        self.lines.setGeometry(QRect(cr.left(), cr.top(), self.line_area_width(), cr.height()))

    def paint_lines(self, e):
        p = QPainter(self.lines)
        t = getattr(self.host, "t", None)
        p.fillRect(e.rect(), QColor(t["gutter"]) if t else self.palette().alternateBase().color())
        if t:
            p.setPen(QColor(t["border_subtle"]))
            p.drawLine(self.lines.width() - 1, e.rect().top(), self.lines.width() - 1, e.rect().bottom())
        cur = self.textCursor().blockNumber()
        p.setFont(self.font())
        block = self.firstVisibleBlock()
        num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        h = round(self.blockBoundingRect(block).height()) if block.isValid() else self.fontMetrics().height()
        while block.isValid() and top <= e.rect().bottom():
            if block.isVisible():
                p.setPen(QColor(t["text"] if num == cur else t["muted"]) if t else self.palette().placeholderText().color())
                p.drawText(0, top, self.lines.width() - 8, h, Qt.AlignRight, str(num + 1))
            block = block.next()
            top += round(self.blockBoundingRect(block).height()) if block.isValid() else h
            num += 1

    def _mark_line(self):
        sel = QTextEdit.ExtraSelection()
        t = getattr(self.host, "t", None)
        c = QColor(t["accent"]) if t else self.palette().highlight().color()
        c.setAlpha(22 if t and t["dark"] else 14)
        sel.format.setBackground(c)
        sel.format.setProperty(QTextFormat.FullWidthSelection, True)
        sel.cursor = self.textCursor()
        sel.cursor.clearSelection()
        self.setExtraSelections([sel])

    # 붙여넣기·복사
    def canInsertFromMimeData(self, src):
        return src.hasText() or src.hasUrls() or src.hasImage()

    def insertFromMimeData(self, src: QMimeData):
        # 탐색기에서 끌어온 파일은 text()가 파일 경로라서 먼저 살핀다 (경로 글자가 들어가지 않게)
        if _dropped_images(src):
            self.host.status(tr("ed.no_image", key=plat.key_label("Ctrl+N")))  # 글 메모에는 그림을 못 넣음
        elif src.hasUrls() and all(u.isLocalFile() for u in src.urls()):
            for u in src.urls():
                if u.isLocalFile():
                    try:
                        self.insertPlainText(Path(u.toLocalFile()).read_text("utf-8", errors="replace"))
                    except OSError:
                        pass
        elif src.hasText():
            self.insertPlainText(src.text().replace("\r\n", "\n"))
        elif src.hasImage():
            self.host.status(tr("ed.no_image", key=plat.key_label("Ctrl+N")))

    def createMimeDataFromSelection(self):
        md = super().createMimeDataFromSelection()
        if self.host.cfg["clip_private"]:
            mark_private(md)
        return md

    def keyPressEvent(self, e):
        if self._copy_keys(e):
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not e.modifiers():
            line = self.textCursor().block().text()
            indent = line[:len(line) - len(line.lstrip(" \t"))]
            before = line[:self.textCursor().positionInBlock()].rstrip()
            if before.endswith(("{", "[", "(")):
                indent += "  " if "\t" not in indent else "\t"
            self.textCursor().insertText("\n" + indent)
            self.ensureCursorVisible()
            return
        if e.key() == Qt.Key_Backtab:
            self._unindent()
            return
        super().keyPressEvent(e)

    def _unindent(self):
        c = self.textCursor()
        c.movePosition(QTextCursor.StartOfBlock)
        line = c.block().text()
        n = 1 if line.startswith("\t") else min(4, len(line) - len(line.lstrip(" ")))
        if n:
            c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, n)
            c.removeSelectedText()

    def contextMenuEvent(self, e):
        menu = self.createStandardContextMenu(e.pos())
        line = self.cursorForPosition(e.pos()).block().text()
        val = line_value(line)
        menu.addSeparator()
        if val:
            short = val if len(val) <= 24 else val[:10] + "…" + val[-6:]
            menu.addAction(tr("ed.copy_value", v=short), lambda: self.host.copy_text(val, tr("ed.copied_value")))
        if line.strip():
            menu.addAction(tr("ed.copy_line"), lambda: self.host.copy_text(line.strip(), tr("ed.copied_line")))
        menu.addSeparator()
        menu.addAction(tr("act.json_pretty"), self.host.json_pretty)
        menu.addAction(tr("act.json_compact"), self.host.json_compact)
        menu.exec(e.globalPos())

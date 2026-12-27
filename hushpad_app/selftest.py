"""--selftest: 화면 없이 핵심 기능을 점검. 결과는 %TEMP%\\hushpad_selftest.txt"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import traceback
from pathlib import Path


def run() -> int:
    from PySide6.QtGui import QImage
    os.environ["HUSHPAD_NO_AUTOSTART"] = "1"   # 점검이 시작 프로그램(레지스트리·LaunchAgent)을 건드리지 않게
    out = Path(tempfile.gettempdir()) / "hushpad_selftest.txt"
    lines, ok = [], True

    def check(name, fn, soft=False):
        """soft=True: 실패해도 전체 결과는 통과 (CI처럼 키체인이 없을 수 있는 환경)."""
        nonlocal ok
        if os.environ.get("HUSHPAD_SELFTEST_VERBOSE"):
            print(f"... {name}", file=sys.stderr, flush=True)   # 강제 종료돼도 어디까지 왔는지 남김
        try:
            r = fn()
            lines.append(f"PASS {name}" + (f" — {r}" if r else ""))
        except Exception as e:
            if soft:
                lines.append(f"WARN {name}: {e!r}")
                return
            ok = False
            lines.append(f"FAIL {name}: {e!r}\n{traceback.format_exc()}")

    from PySide6.QtCore import QMimeData
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)

    from . import crypto, i18n, notepad_import, plat
    from .common import Config, resource
    from .store import Store

    def icons():
        names = ["app.ico", "app.png", "app_small.png"] + (["app.icns"] if plat.IS_MAC else [])
        for n in names:
            p = resource("assets", n)
            assert p.is_file() and p.stat().st_size > 100, p
        return "assets OK"
    check("icon files bundled", icons)

    def platform_layer():
        assert plat.select("win32") == "win" and plat.select("darwin") == "mac" and plat.select("linux") == "base"
        assert plat.NAME == plat.select()
        if not plat.IS_WIN:
            assert "hushpad_app.plat.win" not in sys.modules, "Windows-only module imported"
        return f"{plat.NAME} (keystore {plat.keystore_name or 'none'})"
    check("platform layer", platform_layer)

    def keystore():
        vid = "selftest-" + os.urandom(4).hex()
        k = os.urandom(32)
        crypto.remember_key(vid, k)
        try:
            if plat.IS_WIN or plat.IS_MAC:
                assert crypto.recall_key(vid) == k, "recall failed"
        finally:
            crypto.forget_key(vid)
        assert crypto.recall_key(vid) is None, "forget failed"
        if plat.IS_WIN:
            assert plat._impl.dpapi_unprotect(plat._impl.dpapi_protect(b"secret-123")) == b"secret-123"
        return plat.keystore_name
    check("key cache roundtrip", keystore, soft=not plat.IS_WIN)

    def catalogs():
        import re
        cats = {lg: i18n.catalog(lg) for lg in i18n.SUPPORTED}
        base = set(cats["ko"])
        assert len(base) > 200, f"ko catalog too small ({len(base)})"
        ph = re.compile(r"\{(\w+)")

        def holders(v):
            vals = v.values() if isinstance(v, dict) else [v]
            return {m for x in vals for m in ph.findall(x)}
        for lg, c in cats.items():
            missing, extra = base - set(c), set(c) - base
            assert not missing and not extra, f"{lg}: missing {sorted(missing)[:5]} extra {sorted(extra)[:5]}"
            for k, v in c.items():
                assert holders(v) == holders(cats["ko"][k]), f"{lg}:{k} placeholders differ"
                if isinstance(v, dict):
                    assert "other" in v, f"{lg}:{k} plural without 'other'"
        return f"{len(base)} keys × {len(cats)} languages"
    check("i18n catalogs", catalogs)

    def tr_fallback():
        saved = i18n.current()
        cs = {lg: i18n.catalog(lg) for lg in i18n.SUPPORTED}
        try:
            cs["en"]["__t.en"] = "EN"
            cs["ko"]["__t.en"] = "KO"
            cs["ko"]["__t.ko"] = "KO only"
            i18n.set_language("ja")
            assert i18n.tr("__t.en") == "EN", "no English fallback"
            assert i18n.tr("__t.ko") == "KO only", "no Korean fallback"
            assert i18n.tr("__t.none") == "__t.none"
            i18n.set_language("en")
            assert i18n.tr("st.trashed", n=1).startswith("Moved 1 note ")
            assert "3 notes" in i18n.tr("st.trashed", n=3)
            i18n.set_language("ko")
            assert i18n.tr("note.chars", n=1234) == "1,234자"
            assert i18n.match("ko-KR") == "ko" and i18n.match("zh-Hans-CN") == "zh" and i18n.match("zh-TW") is None
            assert i18n.match("ja_JP") == "ja" and i18n.match("de-DE") is None
        finally:
            for k in ("__t.en", "__t.ko"):
                for c in cs.values():
                    c.pop(k, None)
            i18n.set_language(saved)
        return "lang → en → ko → key"
    check("tr() fallback", tr_fallback)

    tmp = Path(tempfile.mkdtemp(prefix="hsp-selftest-"))

    def vault():
        k = crypto.create_vault(tmp, "pass-word-1")
        assert crypto.unlock_vault(tmp, "pass-word-1") == k
        try:
            crypto.unlock_vault(tmp, "wrong")
            raise AssertionError("wrong passphrase accepted")
        except crypto.BadPassphrase:
            pass
        crypto.change_passphrase(tmp, k, "new-pass-2")
        assert crypto.unlock_vault(tmp, "new-pass-2") == k
        return "create/unlock/change"
    check("vault", vault)

    key = crypto.unlock_vault(tmp, "new-pass-2")
    st = Store(tmp, key)

    def store():
        n = st.create(kind="text", text='{"api_key": "sk-TEST-0000"}')
        raw = (tmp / "notes" / f"{n.id}.own").read_bytes()
        assert b"sk-TEST" not in raw and b"api_key" not in raw, "plaintext on disk"
        n.text += "\nmore"
        st.save(n)
        st2 = Store(tmp, key)
        st2.load_all()
        assert st2.notes[n.id].text.endswith("more")
        st.trash([n.id]); assert st.notes[n.id].deleted
        st.restore([n.id]); assert st.notes[n.id].deleted is None
        mid = st.put_media(b"\0" * 1000)
        assert st.get_media(mid) == b"\0" * 1000
        assert st.history(n.id), "no snapshot"
        st.add_category("업무")
        st.load_categories(); assert "업무" in st.categories
        return f"encrypted file {len(raw)} bytes"
    check("store save/load/encrypt", store)

    def scan():
        a = Store(tmp, key); a.load_all()
        b = Store(tmp, key); b.load_all()
        n = a.create(text="from A")
        changed, removed = b.scan()
        assert n.id in changed, changed
        a.purge([n.id])
        changed, removed = b.scan()
        assert n.id in removed
    check("sync scan between two instances", scan)

    def scan_meta():
        """다른 PC에서 이름·분류·별표·휴지통만 바꿔도(updated 그대로) 켜져 있는 창에 반영되는지."""
        from .window import MainWindow
        from PySide6.QtGui import QIcon
        a = Store(tmp, key); a.load_all()
        b = Store(tmp, key); b.load_all()
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(b, cfg, QIcon())
        w.scan_timer.stop()
        n = a.create(kind="text", text="body", title="old")
        gone = a.create(kind="text", text="gone", title="gone")
        w.scan_remote()
        for x in (n, gone):
            w.open_note(x.id)
        tab = w.tabs.widget(w._tab_index(n.id))
        time.sleep(0.02)
        n.title, n.category, n.starred = "new", "work", True
        a.save(n, touch=False, snapshot=False)
        a.add_category("synced-cat")
        tab.edit.setPlainText("typing here")          # 이 PC에서는 쓰는 중
        count = len(b.notes)
        w.scan_remote()
        m = b.notes[n.id]
        assert (m.title, m.category, m.starred) == ("new", "work", True), m.title
        assert "synced-cat" in b.categories
        assert len(b.notes) == count, "needless conflict copy"
        assert tab.edit.toPlainText() == "typing here" and tab.dirty
        tab.save()
        a.scan()
        assert a.notes[n.id].title == "new" and a.notes[n.id].text == "typing here"
        # 휴지통: 열려 있던 탭이 닫히고, 되살리면 다시 보인다
        a.trash([gone.id])
        w.scan_remote()
        assert b.notes[gone.id].deleted and w._tab_index(gone.id) < 0
        a.restore([gone.id])
        w.scan_remote()
        assert b.notes[gone.id].deleted is None
        # 쓰던 메모가 다른 PC에서 휴지통으로 가면 쓰던 글은 새 메모로 남는다
        tab.edit.setPlainText("keep me")
        a.trash([n.id])
        w.scan_remote()
        assert b.notes[n.id].deleted
        assert any(x.text == "keep me" and x.deleted is None for x in b.notes.values()), "typed text lost"
        assert w.store.scan() == ([], [])
        ids = [n.id, gone.id] + [x.id for x in b.notes.values() if x.text == "keep me"]
        b.purge(ids)
        b.remove_category("synced-cat")
        w.deleteLater()
        return "title/category/star/trash"
    check("sync of title, category and trash", scan_meta)

    def quick_note():
        from .window import MainWindow
        from PySide6.QtGui import QIcon
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        s = Store(tmp, key); s.load_all()
        w = MainWindow(s, cfg, QIcon())
        w.scan_timer.stop()
        w.bring_to_front = lambda: None
        before = set(s.notes)
        w.quick_note()
        empty = w._cur_tab().note.id
        other = w.new_note("rich")
        other.edit.setPlainText("written")      # 다른 탭을 보고 있고, 아직 저장 전
        for _ in range(3):
            w.quick_note()
            assert w._cur_id() == empty, "empty note not reused"
        assert len(set(s.notes) - before) == 2, "extra empty notes"
        w._cur_tab().edit.setPlainText("now used")
        w.quick_note()
        assert w._cur_id() not in (empty, other.note.id), "used note reused"
        assert s.notes[empty].text == "now used"
        s.purge(set(s.notes) - before)
        w.deleteLater()
        return "empty note reused"
    check("quick note hotkey", quick_note)

    def np_parser():
        def uleb(v):
            b = bytearray()
            while True:
                x = v & 0x7F; v >>= 7
                b.append(x | (0x80 if v else 0))
                if not v:
                    return bytes(b)
        txt = "hello 메모"
        data = b"NP" + uleb(0) + uleb(0) + b"\x01" + uleb(3) + uleb(3) + b"\x01\x00\x00" + uleb(1) + b"\x00" \
            + uleb(len(txt)) + txt.encode("utf-16-le") + b"\x01" + b"\0\0\0\0" \
            + uleb(5) + uleb(0) + uleb(1) + "!".encode("utf-16-le") + b"\0\0\0\0"
        r = notepad_import.parse_tab(data)
        assert r and r[0] == "hello! 메모", r
    check("Notepad tab parser", np_parser)

    def editors():
        from .window import MainWindow
        from PySide6.QtGui import QIcon
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        t = w.new_note("rich")
        md = QMimeData()
        md.setHtml("<b>굵은</b> 글")
        md.setText("굵은 글")
        t.edit.insertFromMimeData(md)
        assert "font-weight" in t.edit.toHtml() or "<b>" in t.edit.toHtml()
        w._force_plain = True
        md2 = QMimeData(); md2.setHtml("<i>기울임</i>"); md2.setText("기울임")
        t.edit.insertFromMimeData(md2)
        w._force_plain = False
        img = QImage(40, 20, QImage.Format_RGB32); img.fill(QColor("red"))
        md3 = QMimeData(); md3.setImageData(img)
        t.edit.insertFromMimeData(md3)
        t.dirty = True
        t.save()
        n = st.notes[t.note.id]
        assert "data:image/png;base64" in n.html, "image not stored"
        assert "굵은 글" in n.text and "기울임" in n.text
        code = w.new_note("text")
        code.edit.insertFromMimeData(md)
        assert code.edit.toPlainText() == "굵은 글"
        code.edit.setPlainText('{"a":1,"b":[1,2]}')
        w._json_apply(False)
        assert '\n  "a": 1' in code.edit.toPlainText()
        ids = [t.note.id, code.note.id]
        code.save()
        w.merge_confirm = False
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.No)
        before = len(st.notes)
        w.merge(ids)
        assert len(st.notes) == before + 1
        w.close()
        return "rich/plain/image paste, JSON, merge"
    from . import plat as _plat
    try:
        _auto_before = _plat.autostart_enabled()
    except Exception:
        _auto_before = None
    check("editors", editors)

    def packaged_detection():
        if not plat.IS_WIN:
            assert plat.IS_PACKAGED is False
            return "not Windows → False"
        r = plat._impl.detect_packaged()
        assert isinstance(r, bool) and r == plat.IS_PACKAGED, (r, plat.IS_PACKAGED)
        if "\\WindowsApps\\" not in sys.executable:
            assert r is False, "unpackaged run detected as packaged"
        return f"packaged={r}"
    check("Store package detection", packaged_detection)

    def store_mode_menus():
        """Store 앱 모드: 시작 프로그램 체크 대신 'Windows 설정 열기', 레지스트리는 건드리지 않음."""
        from .window import MainWindow, autostart_allowed
        from PySide6.QtGui import QIcon
        saved = plat.IS_PACKAGED
        plat.IS_PACKAGED = True
        try:
            assert autostart_allowed() is False
            cfg = Config()
            cfg["open_tabs"] = []
            cfg.save = lambda: None
            w = MainWindow(st, cfg, QIcon())
            texts = [a.text() for a in w.findChildren(type(w.a_palette))]
            assert i18n.tr("act.startup_settings") in texts, "no startup-settings action"
            assert getattr(w, "a_autostart", None) is None, "start-up checkbox still shown"
            w.close()
        finally:
            plat.IS_PACKAGED = saved
        return "settings link instead of checkbox"
    check("Store mode menus", store_mode_menus)

    def capture_hide_fallback():
        """오래된 Windows 10·macOS 15+: 자체 캡처 때 창을 숨겼다가 다시 보인다. 그 밖에는 숨기지 않는다."""
        from .window import MainWindow
        from PySide6.QtGui import QIcon
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        w.show()
        saved = plat.CAPTURE_EXCLUDE_WORKS
        try:
            plat.CAPTURE_EXCLUDE_WORKS = True
            assert w._hide_for_capture() == [] and w.isVisible(), "hid windows on a supported OS"
            plat.CAPTURE_EXCLUDE_WORKS = False
            hidden = w._hide_for_capture()
            assert w in hidden and not w.isVisible(), "window not hidden for capture"
            w._restore_after_capture(hidden)
            assert w.isVisible(), "window not restored after capture"
            cfg["hide_from_capture"] = False
            assert w._hide_for_capture() == [], "hid windows although capture hiding is off"
        finally:
            plat.CAPTURE_EXCLUDE_WORKS = saved
            w.close()
        return f"supported here={saved}"
    check("capture hide fallback", capture_hide_fallback)

    def remote_view():
        """원격으로 볼 때 잠깐 보이기: 맞는 암호만 통과, 잠그면 끝, 암호 창은 캡처 숨김 안 함."""
        from .window import MainWindow
        from .dialogs import RemoteViewDialog
        from PySide6.QtGui import QIcon
        import time as _t
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        try:
            assert not w.remote_view_on()
            assert w._verify_pw("new-pass-2") and not w._verify_pw("wrong-pass"), "passphrase check wrong"
            d = RemoteViewDialog(None, w._verify_pw)
            assert d.objectName() == "RemoteViewDialog" and d.minutes() == 30
            d.deleteLater()
            w._rv_until = _t.time() + 60
            w._rv_tick()
            assert w.remote_view_on() and not w.rv_btn.isHidden(), "remote view not on"
            w.lock()
            assert not w.remote_view_on() and w.rv_btn.isHidden(), "lock did not end remote view"
        finally:
            w.close()
        return "passphrase-gated, ends on lock"
    check("remote view", remote_view)

    def image_copy():
        """서식 메모에서 그림만 골라 복사하면 클립보드에 그림으로 들어간다 (글자 자리표 없이)."""
        from .window import MainWindow
        from PySide6.QtGui import QIcon, QColor, QTextCursor
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        try:
            n = st.create(kind="rich", text="<p>x</p>")
            w.open_note(n.id)
            ed = w._cur_tab().edit
            ed.clear()
            ed.insertPlainText("a ")
            img = QImage(40, 30, QImage.Format_RGB32)
            img.fill(QColor("#22aa66"))
            ed.insert_image(img)
            ed.insertPlainText(" b")
            doc = ed.document()
            pos = next(i for i in range(doc.characterCount())
                       if (lambda c: (c.setPosition(i), c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor),
                                      c.charFormat().isImageFormat())[-1])(QTextCursor(doc)))
            c = QTextCursor(doc)
            c.setPosition(pos)
            c.setPosition(pos + 2, QTextCursor.KeepAnchor)       # 그림 + 뒤 줄바꿈까지 끌어 고른 경우
            ed.setTextCursor(c)
            md = ed.createMimeDataFromSelection()
            assert md.hasImage() and not md.text().strip(), "image selection not copied as an image"
            assert not md.hasUrls(), "clipboard copy must not carry file paths"
            from .common import share_image_files
            files = [Path(u.toLocalFile()) for u in share_image_files(ed._images_in_selection(c))]
            assert files and all(f.is_file() and f.suffix == ".png" for f in files), "image not shared as a file"
            from .common import cleanup_share_files
            cleanup_share_files()
            assert not any(f.exists() for f in files), "shared image file not cleaned up"
            c.setPosition(0)
            c.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
            ed.setTextCursor(c)
            md = ed.createMimeDataFromSelection()
            assert "￼" not in md.text() and "a" in md.text() and md.hasHtml(), "mixed selection text wrong"
            if plat.IS_WIN and cfg["clip_private"]:        # Windows 형식 이름으로 확인 (macOS는 표시 이름이 다름)
                assert any("CanIncludeInClipboardHistory" in f for f in md.formats()), "privacy mark lost"
            # 탐색기에서 그림 파일을 끌어 놓기: '일반 텍스트로 붙여넣기'가 켜져 있어도 경로 글자 대신 그림
            from PySide6.QtCore import QMimeData, QUrl
            png = tmp / "drop.png"
            img.save(str(png))
            drop = QMimeData()
            drop.setUrls([QUrl.fromLocalFile(str(png))])
            ed.clear()
            cfg["plain_paste"] = True
            ed.insertFromMimeData(drop)
            cfg["plain_paste"] = False
            assert "drop.png" not in ed.toPlainText() and "<img" in ed.toHtml(), "dropped image became a path"
            t = st.create(kind="text", text="")
            w.open_note(t.id)
            ced = w._cur_tab().edit
            ced.insertFromMimeData(drop)
            assert "drop.png" not in ced.toPlainText(), "image path pasted into text note"
        finally:
            w.close()
        return "image only -> picture (drag: png file), mixed -> html+text"
    check("image copy", image_copy)

    def zoom_and_fit():
        """Ctrl+휠로 글자 확대·축소, 큰 그림은 메모 폭·높이 안으로 줄여 보이고 원본 해상도는 그대로."""
        from .window import MainWindow
        from PySide6.QtGui import QIcon, QColor, QWheelEvent, QTextCursor
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QTextFormat
        from .common import DEFAULTS, image_to_data_url
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        try:
            w.resize(900, 700)
            n = st.create(kind="rich", text="")
            w.open_note(n.id)
            ed = w._cur_tab().edit
            pt = cfg["font_pt"]
            ev = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
                             Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
            ed.wheelEvent(ev)
            assert cfg["font_pt"] == pt + 1, "Ctrl+wheel did not zoom in"
            w._zoom(0)
            assert cfg["font_pt"] == DEFAULTS["font_pt"], "zoom reset failed"
            ed.clear()
            for size in ((3000, 1000), (1000, 3000)):
                img = QImage(*size, QImage.Format_RGB32)
                img.fill(QColor("#3366cc"))
                ed.insert_image(img)
            doc = ed.document()
            doc.setTextWidth(ed.viewport().width())
            fmts = []
            b = doc.begin()
            while b.isValid():
                it = b.begin()
                while not it.atEnd():
                    f = it.fragment().charFormat()
                    if f.isImageFormat():
                        fmts.append(f.toImageFormat())
                    it += 1
                b = b.next()
            assert len(fmts) == 2 and all(f.hasProperty(QTextFormat.ImageMaxWidth) for f in fmts), "image max width not set"
            assert fmts[1].width() <= 900 * 1000 / 3000 + 1, "tall image not limited"
            from .editors import image_of
            assert image_of(fmts[0].name()).width() == 3000, "image resolution changed"
            c = QTextCursor(doc)
            c.setPosition(0)
            c.setPosition(1, QTextCursor.KeepAnchor)
            ed.setTextCursor(c)
            cimg = ed.createMimeDataFromSelection().imageData()
            assert cimg is not None and cimg.width() == 3000, "copied image not at original size"
            # 저장 후 다시 열어도 줄여 보인다 (예전 메모 포함)
            html = ed.toHtml()
            ed.setHtml(html)
            assert ed.fit_images() in (0, 2), "fit on reload failed"
            assert ed.fit_images() == 0, "fit not idempotent"
            # 긴 메모(세로 스크롤)를 다시 열어도 지금 칸 폭으로 배치한다 (좁아지기 전 폭으로 남아 그림 오른쪽이 잘렸다)
            from PySide6.QtWidgets import QApplication
            w.resize(1100, 800)
            w.show()
            long = st.create(kind="rich", text="line\n" * 60)
            w.open_note(long.id)
            c = w._cur_tab().edit.textCursor()
            c.movePosition(QTextCursor.End)
            w._cur_tab().edit.setTextCursor(c)
            w._cur_tab().edit.insert_image(img)
            w._cur_tab().save()
            w.close_tab(w.tabs.currentIndex())
            w.open_note(long.id)
            for _ in range(10):
                QApplication.processEvents()
            ed = w._cur_tab().edit
            assert abs(ed.document().textWidth() - ed.viewport().width()) < 1, "image laid out wider than the note"
            # 자동 줄 바꿈을 꺼도 그림이 칸 안에 보이고, 긴 글줄은 바꾸지 않는다
            from .editors import set_wrap
            set_wrap(ed, False)
            QApplication.processEvents()
            at = ed.toPlainText().index("￼")
            c = ed.textCursor()
            c.setPosition(at)
            left = ed.cursorRect(c).left()
            c.setPosition(at + 1)
            shown = ed.cursorRect(c).left() - left
            assert 0 < shown <= ed.viewport().width(), f"image not visible with wrap off ({shown}px)"
            c.setPosition(0)
            c.insertText("word " * 200)
            assert ed.document().begin().layout().lineCount() == 1, "text wrapped with wrap off"
            # 끌어 낼 때는 메모에 든 원본 바이트 그대로 파일로
            from .common import cleanup_share_files, share_image_files
            import base64
            png = image_to_data_url(img)
            f = Path(share_image_files([png])[0].toLocalFile())
            same = f.read_bytes() == base64.b64decode(png.split(",", 1)[1])
            cleanup_share_files()
            assert same, "dragged file differs from the stored image"
        finally:
            w.close()
        return "Ctrl+wheel zoom, large images fit, resolution kept"
    check("zoom and image fit", zoom_and_fit)

    def text_size():
        """글자 크기: 다시 연 메모·크기가 정해진 글도 실제로 커지는지 그려진 폭으로 본다. 고른 글만 크기 바꾸기."""
        from .window import MainWindow
        from PySide6.QtGui import QIcon, QTextCursor
        cfg = Config()
        cfg["open_tabs"] = []
        cfg["font_pt"] = 11
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        line = "Text size 12"      # 짧게: 글꼴이 없는 빌드 PC에서는 글자가 넓게 그려져 줄이 넘어간다

        def spin():
            for _ in range(5):
                app.processEvents()

        def width(ed):
            c = QTextCursor(ed.document())
            a = ed.cursorRect(c).left()
            c.movePosition(QTextCursor.EndOfBlock)
            return ed.cursorRect(c).left() - a

        def reopen(n):
            t = w._cur_tab()
            t.dirty = True
            t.save()
            w.close_tab(w.tabs.currentIndex())
            w.open_note(n.id)
            spin()
            return w._cur_tab()
        try:
            w.resize(1000, 700)
            w.show()
            fixed = f'<p><span style="font-size:14px">{line}</span></p>'
            for name, kind, html in (("rich", "rich", ""), ("fixed size", "rich", fixed), ("text", "text", "")):
                n = st.create(kind=kind, text=line, html=html)
                w.open_note(n.id)
                spin()
                t = reopen(n)
                a, before = width(t.edit), t.edit.toPlainText() if kind == "text" else t.edit.toHtml()
                w._zoom(7)
                spin()
                assert width(t.edit) > a * 1.4, f"{name}: reopened note did not get larger ({a} -> {width(t.edit)})"
                assert not t.dirty, f"{name}: zoom marked the note as changed"
                big = width(t.edit)
                t = reopen(n)
                assert abs(width(t.edit) - big) <= 2, f"{name}: size setting lost when opened ({big} -> {width(t.edit)})"
                w._zoom(0)
                spin()
                assert abs(width(t.edit) - a) <= 2, f"{name}: reset failed"
                after = t.edit.toPlainText() if kind == "text" else t.edit.toHtml()
                if name != "rich":
                    assert before == after, f"{name}: zoom changed the saved content"
            n = st.create(kind="rich", text=line)
            w.open_note(n.id)
            spin()
            ed = w._cur_tab().edit
            a = width(ed)
            ed.selectAll()
            ed.set_text_size(3)
            spin()
            assert width(ed) > a * 1.7 and ed.text_size() == 3, "selected text did not get larger"
            ed = reopen(n).edit
            ed.selectAll()
            assert width(ed) > a * 1.7 and ed.text_size() == 3, "text size not saved"
            ed.set_text_size(0)
            spin()
            assert abs(width(ed) - a) <= 2 and ed.text_size() == 0, "normal size failed"
            ed.undo()
            spin()
            assert width(ed) > a * 1.7, "undo of text size failed"
        finally:
            w.close()
        return "reopened, fixed-size and plain notes zoom; selected text size saved"
    check("text size", text_size)

    def big_image_speed():
        """큰 그림을 복사해 붙여도 입력이 버벅이지 않는다 (편집기 안에서는 짧은 그림 이름, 저장은 원본 data URL)."""
        import time as _t
        from .window import MainWindow
        from PySide6.QtGui import QIcon, QTextCursor, QKeyEvent
        from PySide6.QtCore import QEvent, Qt
        from .editors import _own_image_key
        from PySide6.QtWidgets import QTextEdit
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        try:
            w.resize(900, 700)
            w.show()
            n = st.create(kind="rich", text="")
            w.open_note(n.id)
            t = w._cur_tab()
            ed = t.edit
            img = QImage(2400, 1600, QImage.Format_RGB32)
            mv = memoryview(img.bits()).cast("B")
            mv[:] = (bytes(range(256)) * (len(mv) // 256 + 1))[:len(mv)]
            ed.insert_image(img)
            assert "data:image" not in QTextEdit.toHtml(ed), "long image name kept inside the editor"
            c = QTextCursor(ed.document())
            c.setPosition(ed.toPlainText().index("￼"))
            c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            ed.setTextCursor(c)
            md = ed.createMimeDataFromSelection()
            assert md.hasImage() and _own_image_key(md), "copied image formats"
            c.movePosition(QTextCursor.End)
            ed.setTextCursor(c)
            t0 = _t.perf_counter()
            ed.insertFromMimeData(md)
            for ch in "abcdefghij":
                ed.keyPressEvent(QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, ch))
                ed.viewport().repaint()
            dt = _t.perf_counter() - t0
            assert dt < 1.0, f"paste + typing took {dt:.2f}s"
            t.dirty = True
            t.save()
            html = st.notes[n.id].html
            assert html.count("data:image/png;base64,") == 2 and "hpimg:" not in html, "saved html lost image data"
            ed.setHtml(html)
            imgs = ed._images_in_selection(_select_all(ed))
            assert len(imgs) == 2 and all(i.convertToFormat(img.format()) == img for i in imgs), "image changed after reload"
        finally:
            w.close()
        return f"paste + 10 keys {dt * 1000:.0f} ms, original kept"

    def _select_all(ed):
        from PySide6.QtGui import QTextCursor
        c = QTextCursor(ed.document())
        c.select(QTextCursor.Document)
        return c
    check("large image paste speed", big_image_speed)

    def formatting_todo_star():
        """오른쪽 클릭 서식·할 일 목록, 별표, 분류 색 (예전 버전과 같은 파일 형식 유지)."""
        from .window import MainWindow
        from PySide6.QtGui import QIcon, QTextCursor, QKeyEvent, QTextBlockFormat, QTextFormat
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtWidgets import QMenu
        cfg = Config()
        cfg["open_tabs"] = []
        cfg.save = lambda: None
        w = MainWindow(st, cfg, QIcon())
        try:
            n = st.create(kind="rich", text="")
            w.open_note(n.id)
            ed = w._cur_tab().edit
            ed.clear()
            for ch in "[] a":
                ed.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Space if ch == " " else 0, Qt.NoModifier, ch))
            assert ed.list_kind() == "todo" and ed.toPlainText() == "a", "'[] ' did not start a to-do"
            ed.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, "\r"))
            assert ed.list_kind() == "todo", "Enter did not continue the to-do list"
            ed.set_list("todo")
            assert ed.list_kind() == "", "to-do toggle off failed"
            ed.insertPlainText("bold me")
            c = ed.textCursor()
            c.movePosition(QTextCursor.StartOfBlock)
            c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            ed.setTextCursor(c)
            ed.toggle_bold()
            ed.set_highlight("#fff176")
            assert ed.fmt_state().fontWeight() > 400 and ed.fmt_state().background().color().name() == "#fff176"
            ed.set_highlight(None)
            assert not ed.fmt_state().hasProperty(QTextFormat.BackgroundBrush), "highlight not removed"
            menu = QMenu()
            menu.addAction("x")
            ed.format_actions(menu, menu.actions()[0])
            assert len(menu.actions()) > 10, "format menu missing"
            first = QTextCursor(ed.document().firstBlock())
            assert first.blockFormat().marker() == QTextBlockFormat.MarkerType.Unchecked
            # 별표·분류 색
            w.toggle_star([n.id])
            assert st.notes[n.id].starred
            st.add_category("work")
            w.set_cat_color("work", "#e5484d")
            st2 = Store(st.folder, st.key)
            st2.load_all()
            assert st2.notes[n.id].starred and st2.cat_colors.get("work") == "#e5484d", "star/color not saved"
            assert isinstance(st2.categories, list), "categories.own format changed"
            w._filter = ("starred",)
            assert [x.id for x in w.filtered_notes()] == [n.id], "starred filter wrong"
            w._filter = ("all",)
            st.remove_category("work")
            assert "work" not in st.cat_colors
        finally:
            w.close()
        return "to-do/bullets/colors via right-click, star, category colors"
    check("formatting, to-do, star", formatting_todo_star)

    def autostart_untouched():
        try:
            now = _plat.autostart_enabled()
        except Exception:
            now = None
        assert now == _auto_before, f"self-test changed start-at-login: {_auto_before} -> {now}"
        return "start-at-login not touched"
    check("autostart untouched by self-test", autostart_untouched)

    def legal_files():
        for n in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
            pth = resource(n)
            assert pth.is_file() and pth.stat().st_size > 100, f"missing {n}"
        lic = resource("licenses")
        assert lic.is_dir() and any(lic.iterdir()), "missing licenses/"
        return "LICENSE, NOTICE, notices, licenses/"
    check("license files bundled", legal_files)

    def recorder_backend():
        from PySide6.QtMultimedia import QMediaRecorder, QMediaFormat  # noqa
        from PySide6.QtMultimediaWidgets import QVideoWidget  # noqa
        return "QtMultimedia OK"
    check("multimedia modules", recorder_backend)

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    out.write_text(("ALL PASS\n" if ok else "SOME FAILED\n") + "\n".join(lines), "utf-8")
    try:
        print(out.read_text("utf-8"))
    except Exception:
        pass
    return 0 if ok else 1

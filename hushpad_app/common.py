"""여러 곳에서 쓰는 작은 도구: 설정, 경로, 클립보드, 캡처 숨김, 이미지 변환.

OS마다 다른 부분(경로·캡처 숨김·클립보드 표시)은 plat 모듈에 있다."""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from . import plat
from .i18n import fmt_ts

APP_NAME = "Hushpad"

# 프로그램 정보 창에 쓰는 만든 곳
ABOUT_COMPANY = {"ko": "나인로우파트너스(주) NINEROW partners", "en": "NINEROW partners Co., Ltd.",
                 "ja": "NINEROW partners Co., Ltd.", "zh": "NINEROW partners Co., Ltd."}
ABOUT_EMAIL = "wind2sp@9rowpar.com"
ABOUT_PERSON = {"ko": "황경진", "en": "Kyeongjin Hwang", "ja": "Kyeongjin Hwang", "zh": "Kyeongjin Hwang"}
APP_ID = "windsp.Hushpad.Notes"

# HUSHPAD_PROFILE 환경 변수를 주면 설정·키·백업을 그 폴더에 둔다 (시험용)
# Windows: %APPDATA%\Hushpad\config.json, %LOCALAPPDATA%\Hushpad
# macOS:   ~/Library/Application Support/Hushpad
LOCAL_DIR = plat.local_dir()
CONFIG_FILE = plat.config_dir() / "config.json"
DEFAULT_DATA_DIR = plat.default_data_dir()


def resource(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)


# ------------------------------------------------------------------ 설정 (이 PC 전용)
DEFAULTS = {
    "data_dir": "",
    "open_tabs": [],
    "current_tab": "",
    "geometry": "",
    "splitter": "",
    "font_pt": 11,
    "wrap": True,
    "plain_paste": False,
    "clip_private": True,       # 복사한 내용을 클립보드 기록(Windows Win+V·클라우드 / macOS 클립보드 관리자)에서 빼기
    "secret_clear_sec": 30,     # 비밀 메모에서 복사하면 n초 뒤 클립보드 비움 (0 = 끔)
    "sort": "updated",
    "capture_delay": 0,
    "video_fps": 12,
    "video_max_sec": 180,
    "language": "system",       # system = 운영체제 언어(지원하지 않으면 영어) / ko / en / ja / zh
    "update_check": True,       # zip판: GitHub 릴리스에서 새 버전 자동 확인 (Store판·macOS판은 쓰지 않음)
    "skip_version": "",         # '이 버전 건너뛰기'를 고른 버전
    "last_version": "",         # 지난번에 켠 버전 (업데이트 뒤 알림용)
}


class Config(dict):
    def __init__(self):
        super().__init__(DEFAULTS)
        try:
            self.update(json.loads(CONFIG_FILE.read_text("utf-8")))
        except Exception:
            pass

    def save(self) -> None:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, CONFIG_FILE)


# ------------------------------------------------------------------ 화면 캡처에서 이 창 숨기기
def exclude_from_capture(widget, on: bool = True) -> bool:
    """이 창을 스크린샷·화면 녹화·화면 공유에서 보이지 않게 한다
    (Windows 10 2004 이상: SetWindowDisplayAffinity / macOS: NSWindow.sharingType)."""
    return plat.exclude_from_capture(widget, on)


# ------------------------------------------------------------------ 클립보드
TOKEN_MIME = "application/x-hushpad-token"


# ---------------------------------------------------------------- 파일로 붙여 넣을 그림
# 그림을 복사·끌어놓기 할 때 임시 PNG 파일도 함께 준다. 파일 첨부만 받는 곳(웹 채팅의 첨부 칸,
# 파일 탐색기, 메일 첨부)에 저장·불러오기 없이 바로 붙여 넣거나 끌어다 놓을 수 있게.
# 암호가 풀린 그림이 디스크에 남으므로 SHARE_KEEP_SEC가 지나면, 그리고 프로그램을 끝낼 때 지운다.
SHARE_DIR = Path(tempfile.gettempdir()).resolve() / "Hushpad-share"
SHARE_KEEP_SEC = 30 * 60


def cleanup_share_files(max_age: float = 0) -> None:
    """임시 그림 파일 지우기 (max_age초보다 오래된 것만, 0이면 모두)."""
    if not SHARE_DIR.is_dir():
        return
    now = time.time()
    for f in SHARE_DIR.iterdir():
        try:
            if not max_age or now - f.stat().st_mtime > max_age:
                f.unlink()
        except OSError:
            pass


_RAW_EXT = {"data:image/png": ".png", "data:image/jpeg": ".jpg", "data:image/jpg": ".jpg", "data:image/gif": ".gif"}


def share_image_files(imgs: list) -> list:
    """그림들을 임시 파일로 저장하고 그 파일 주소(QUrl) 목록을 돌려준다. 실패하면 빈 목록.
    data URL을 주면 메모에 든 원본 바이트를 그대로 쓴다. 다시 압축하면 큰 그림은 1초 넘게 걸려
    그 사이 마우스를 놓으면 끌기가 시작되지 않는다."""
    from PySide6.QtCore import QUrl
    cleanup_share_files(SHARE_KEEP_SEC)
    try:
        SHARE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    urls = []
    for i, img in enumerate(imgs):
        ext, raw = ".png", None
        if isinstance(img, str):
            head, _, body = img.partition(",")
            ext = _RAW_EXT.get(head.split(";", 1)[0].lower(), "")
            if ext:
                raw = base64.b64decode(body)
            else:                                   # 웹에서 붙인 webp 등: 어디서나 받는 PNG로
                ext, img = ".png", data_url_to_image(img)
                if img is None:
                    continue
        name = f"image-{stamp}" + (f"-{i + 1}" if len(imgs) > 1 else "") + ext
        f = SHARE_DIR / name
        n = 2
        while f.exists():
            f = SHARE_DIR / name.replace(ext, f"_{n}{ext}")
            n += 1
        if raw is not None:
            try:
                f.write_bytes(raw)
            except OSError:
                continue
            urls.append(QUrl.fromLocalFile(str(f)))
        elif img.save(str(f), "PNG", 50):
            urls.append(QUrl.fromLocalFile(str(f)))
    return urls


def mark_private(md: QMimeData, strict: bool = False) -> QMimeData:
    """클립보드 기록에 남지 않게 표시 (Windows: Win+V 기록·클라우드 / macOS: 클립보드 관리 프로그램).
    strict=True면 클립보드 감시 프로그램(클립보드 관리자 등)도 무시하도록 표시."""
    return plat.mark_private(md, strict)


def set_clipboard(md: QMimeData, private: bool, strict: bool = False, clear_after: int = 0) -> None:
    if private or strict:
        mark_private(md, strict)
    token = None
    if clear_after > 0:
        token = os.urandom(8).hex().encode()
        md.setData(TOKEN_MIME, QByteArray(token))
    QApplication.clipboard().setMimeData(md)
    if token:
        from PySide6.QtCore import QTimer

        def _clear():
            cur = QApplication.clipboard().mimeData()
            if cur is not None and cur.hasFormat(TOKEN_MIME) and bytes(cur.data(TOKEN_MIME)) == token:
                QApplication.clipboard().clear()
        QTimer.singleShot(clear_after * 1000, _clear)


def text_mime(text: str) -> QMimeData:
    md = QMimeData()
    md.setText(text)
    return md


# ------------------------------------------------------------------ 이미지 <-> data URL
def image_to_data_url(img: QImage, fmt: str = "PNG") -> str:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    # PNG 품질 50 = 압축 단계만 낮춤 (손실 없음). 기본값은 큰 그림에서 몇 초~수십 초 걸려 붙여넣기가 멈춘 듯 보였다.
    img.save(buf, fmt, 50 if fmt.upper() == "PNG" else -1)
    mime = "image/png" if fmt.upper() == "PNG" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(bytes(ba)).decode("ascii")


def data_url_to_image(url: str) -> QImage | None:
    if not url.startswith("data:") or "," not in url:
        return None
    img = QImage()
    img.loadFromData(base64.b64decode(url.split(",", 1)[1]))
    return None if img.isNull() else img


# ------------------------------------------------------------------ 시각 (언어에 맞춰)
def fmt_time(ts: float) -> str:
    now = time.localtime()
    t = time.localtime(ts)
    if t.tm_year == now.tm_year and t.tm_yday == now.tm_yday:
        return fmt_ts(ts, "fmt.hm")
    if t.tm_year == now.tm_year:
        return fmt_ts(ts, "fmt.md_hm")
    return fmt_ts(ts, "fmt.ymd")


def fmt_full(ts: float) -> str:
    return fmt_ts(ts, "fmt.full")


def fmt_stamp(ts: float | None = None, key: str = "fmt.md_hm") -> str:
    """메모 안에 적는 짧은 시각 (예: '📷 캡처 11-15 14:32')."""
    return fmt_ts(time.time() if ts is None else ts, key)

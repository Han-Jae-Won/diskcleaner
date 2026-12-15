"""
폴더/파일 용량 뷰어 & 삭제 도구 (Windows, Python 3.8+, 표준 라이브러리만 사용)

- 폴더를 선택하면 하위 전체를 백그라운드로 스캔해 폴더/파일별 크기를 계산
- [폴더 트리] 크기순 정렬, 부모 대비 비율(%), 파일 수, 수정일 표시
- [큰 파일 TOP] 전체(또는 특정 폴더) 하위의 큰 파일 목록
                이름/확장자, 최소 크기, 오래된 파일(N일 이상 미수정) 필터
- [확장자별] 확장자별 용량/개수 집계 (더블클릭 → 해당 확장자 큰 파일 보기)
- 선택 항목을 휴지통으로 이동(기본) 또는 영구 삭제
  · 휴지통 용량 초과 등으로 영구 삭제될 상황이면 Windows 경고 표시
  · 드라이브 루트/Windows/Program Files/사용자 폴더 등 시스템 폴더 삭제 차단
- 폴더 다시 스캔(F5), 드라이브 여유 공간 표시, CSV 내보내기
- 우클릭 메뉴: 탐색기에서 열기, 경로 복사, 다시 스캔, 큰 파일 찾기, 휴지통, 영구 삭제

실행:  python disk_cleaner.py [시작 폴더]
"""

import csv
import ctypes
import heapq
import os
import queue
import re
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

FILE_ATTRIBUTE_REPARSE_POINT = 0x400


# --------------------------------------------------------------------------
# 데이터 모델
# --------------------------------------------------------------------------
class Node:
    __slots__ = ("name", "path", "is_dir", "size", "files", "mtime",
                 "parent", "children", "errors")

    def __init__(self, name, path, is_dir, parent=None, size=0, mtime=0.0):
        self.name = name
        self.path = path
        self.is_dir = is_dir
        self.size = size
        self.files = 0 if is_dir else 1
        self.mtime = mtime
        self.parent = parent
        self.children = [] if is_dir else None
        self.errors = 0


def format_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


def format_mtime(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""


def is_reparse_point(entry):
    """정션/심볼릭 링크는 따라가지 않는다 (무한 루프 및 중복 계산 방지)."""
    try:
        st = entry.stat(follow_symlinks=False)
        return entry.is_symlink() or bool(
            getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def iter_files(node):
    """node 하위의 모든 파일 노드를 순회 (명시적 스택)."""
    if not node.is_dir:
        yield node
        return
    stack = [node]
    while stack:
        n = stack.pop()
        for c in n.children:
            if c.is_dir:
                stack.append(c)
            else:
                yield c


def ext_of(name):
    ext = os.path.splitext(name)[1].lower()
    return ext if ext else "(확장자 없음)"


# --------------------------------------------------------------------------
# 시스템 폴더 보호
# --------------------------------------------------------------------------
def _norm(p):
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/")


def _protected_dirs():
    env = os.environ
    cands = [env.get("SystemRoot"), env.get("ProgramFiles"),
             env.get("ProgramFiles(x86)"), env.get("ProgramW6432"),
             env.get("ProgramData"), env.get("USERPROFILE"),
             os.path.expanduser("~")]
    sysdrive = env.get("SystemDrive")
    if sysdrive:
        cands += [sysdrive + "\\Users", sysdrive + "\\Users\\Public",
                  sysdrive + "\\System Volume Information", sysdrive + "\\$Recycle.Bin"]
    home = os.path.expanduser("~")
    for sub in ("Desktop", "Documents", "Downloads", "Pictures", "Music",
                "Videos", "AppData", "AppData\\Local", "AppData\\Roaming", "OneDrive"):
        cands.append(os.path.join(home, sub))
    return {_norm(c) for c in cands if c}


PROTECTED_DIRS = _protected_dirs()
SYSTEM_ROOT = _norm(os.environ.get("SystemRoot", "C:\\Windows"))


def protection_check(path):
    """('block', 사유) / ('warn', 사유) / None"""
    p = _norm(path)
    if re.fullmatch(r"[a-z]:", p) or p in ("", "\\"):
        return "block", "드라이브 루트"
    if p in PROTECTED_DIRS:
        return "block", "시스템/사용자 기본 폴더"
    if p.startswith(SYSTEM_ROOT + "\\"):
        return "warn", "Windows 시스템 폴더 내부"
    return None


# --------------------------------------------------------------------------
# 스캐너 (백그라운드 스레드)
# --------------------------------------------------------------------------
class Scanner(threading.Thread):
    def __init__(self, root_path, progress_q):
        super().__init__(daemon=True)
        self.root_path = root_path
        self.q = progress_q
        self.cancelled = threading.Event()
        self.root = None

    def run(self):
        start = time.time()
        name = os.path.basename(self.root_path.rstrip("\\/")) or self.root_path
        try:
            root_mtime = os.stat(self.root_path).st_mtime
        except OSError:
            root_mtime = 0.0
        self.root = Node(name, self.root_path, True, mtime=root_mtime)
        count = 0
        last_report = 0.0
        # 명시적 스택을 사용한 후위(post-order) 순회: 깊은 트리에서도 재귀 한도 문제 없음
        stack = [(self.root, False)]
        while stack:
            if self.cancelled.is_set():
                self.q.put(("cancelled", None))
                return
            node, visited = stack.pop()
            if visited:
                # 자식 크기를 모두 합산
                for c in node.children:
                    node.size += c.size
                    node.files += c.files
                    node.errors += c.errors
                continue
            stack.append((node, True))
            try:
                with os.scandir(node.path) as it:
                    entries = list(it)
            except OSError:
                node.errors += 1
                continue
            for e in entries:
                try:
                    st = e.stat(follow_symlinks=False)
                    if e.is_dir(follow_symlinks=False) and not is_reparse_point(e):
                        child = Node(e.name, e.path, True, node, mtime=st.st_mtime)
                        node.children.append(child)
                        stack.append((child, False))
                    else:
                        node.children.append(
                            Node(e.name, e.path, False, node, st.st_size, st.st_mtime))
                except OSError:
                    node.errors += 1
                count += 1
            now = time.time()
            if now - last_report > 0.2:
                last_report = now
                self.q.put(("progress", (count, node.path)))
        self.q.put(("done", (count, time.time() - start)))


# --------------------------------------------------------------------------
# 삭제 기능
# --------------------------------------------------------------------------
class SHFILEOPSTRUCTW(ctypes.Structure):
    # 32비트 Windows에서는 1바이트 패킹, 64비트는 기본 정렬
    if struct.calcsize("P") == 4:
        _pack_ = 1
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000  # 휴지통에 못 넣고 영구 삭제될 경우 경고 (NOCONFIRMATION 부분 무효화)


def send_to_recycle_bin(path):
    path = os.path.abspath(path)
    if len(path) >= 260:
        raise OSError("경로가 너무 길어(260자 이상) 휴지통으로 이동할 수 없습니다. 영구 삭제를 사용하세요.")
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = path + "\0"  # 이중 NULL 종료 필요
    op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
                 | FOF_WANTNUKEWARNING)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if op.fAnyOperationsAborted:
        raise OSError("사용자가 취소했습니다.")
    if rc != 0:
        raise OSError(f"휴지통 이동 실패 (코드 0x{rc:X}) - 사용 중인 파일이거나 권한이 없습니다.")


def _clear_readonly_and_retry(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def delete_permanently(path):
    if os.path.isdir(path) and not os.path.islink(path):
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_clear_readonly_and_retry)
        else:
            shutil.rmtree(path, onerror=_clear_readonly_and_retry)
    else:
        try:
            os.remove(path)
        except PermissionError:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
class App(tk.Tk):
    COLUMNS = ("size", "percent", "files", "mtime")
    TAB_TREE, TAB_FILES, TAB_EXT = 0, 1, 2

    def __init__(self, start_path=None):
        super().__init__()
        self.title("폴더 용량 관리자")
        self.geometry("1100x700")
        self.minsize(760, 420)

        self.root_node = None
        self.scanner = None
        self.scan_target = None      # None: 전체 스캔 / Node: 해당 폴더만 다시 스캔
        self.q = queue.Queue()
        self.item_to_node = {}
        self.node_to_item = {}
        self.list_item_to_node = {}  # 큰 파일 탭
        self.sort_key = "size"
        self.sort_reverse = True
        self.busy = False
        self.files_scope = None      # 큰 파일 탭 검색 범위 (None = 전체)
        self.files_dirty = True
        self.ext_dirty = True

        self._build_ui()
        if start_path:
            self.path_var.set(start_path)
            self.after(100, self.start_scan)

    # ---------- 레이아웃 ----------
    def _build_ui(self):
        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text="폴더:").pack(side="left")
        self.path_var = tk.StringVar(value=os.path.expanduser("~"))
        entry = ttk.Entry(top, textvariable=self.path_var)
        entry.pack(side="left", fill="x", expand=True, padx=4)
        entry.bind("<Return>", lambda e: self.start_scan())
        ttk.Button(top, text="찾아보기…", command=self.browse).pack(side="left")
        self.scan_btn = ttk.Button(top, text="스캔", command=self.start_scan)
        self.scan_btn.pack(side="left", padx=(4, 0))
        self.cancel_btn = ttk.Button(top, text="취소", command=self.cancel_scan,
                                     state="disabled")
        self.cancel_btn.pack(side="left", padx=(4, 0))

        actions = ttk.Frame(self, padding=(6, 0, 6, 4))
        actions.pack(fill="x")
        self.recycle_btn = ttk.Button(actions, text="🗑 휴지통으로 이동 (Del)",
                                      command=lambda: self.delete_selected(False))
        self.recycle_btn.pack(side="left")
        self.delete_btn = ttk.Button(actions, text="⚠ 영구 삭제 (Shift+Del)",
                                     command=lambda: self.delete_selected(True))
        self.delete_btn.pack(side="left", padx=4)
        ttk.Button(actions, text="탐색기에서 열기",
                   command=self.open_in_explorer).pack(side="left")
        self.rescan_btn = ttk.Button(actions, text="⟳ 다시 스캔 (F5)",
                                     command=self.rescan_selected)
        self.rescan_btn.pack(side="left", padx=4)
        ttk.Button(actions, text="CSV 내보내기",
                   command=self.export_csv).pack(side="left")
        self.sel_label = ttk.Label(actions, text="")
        self.sel_label.pack(side="right")

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=6)
        self.nb.bind("<<NotebookTabChanged>>", self.on_tab_changed)
        self._build_tree_tab()
        self._build_files_tab()
        self._build_ext_tab()

        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="탐색기에서 열기", command=self.open_in_explorer)
        self.menu.add_command(label="경로 복사 (Ctrl+C)", command=self.copy_path)
        self.menu.add_separator()
        self.menu.add_command(label="이 폴더 다시 스캔 (F5)", command=self.rescan_selected)
        self.menu.add_command(label="이 폴더에서 큰 파일 찾기",
                              command=self.find_big_in_selected)
        self.menu.add_separator()
        self.menu.add_command(label="휴지통으로 이동 (Del)",
                              command=lambda: self.delete_selected(False))
        self.menu.add_command(label="영구 삭제 (Shift+Del)",
                              command=lambda: self.delete_selected(True))

        status = ttk.Frame(self, padding=6)
        status.pack(fill="x")
        self.progress = ttk.Progressbar(status, mode="indeterminate", length=150)
        self.progress.pack(side="right")
        self.disk_var = tk.StringVar(value="")
        ttk.Label(status, textvariable=self.disk_var, foreground="#555").pack(
            side="right", padx=8)
        self.status_var = tk.StringVar(value="폴더를 선택하고 [스캔]을 누르세요.")
        ttk.Label(status, textvariable=self.status_var, anchor="w").pack(
            side="left", fill="x", expand=True)

        self.bind("<F5>", lambda e: self.rescan_selected())

    def _bind_common(self, tree):
        tree.bind("<<TreeviewSelect>>", self.on_select)
        tree.bind("<Button-3>", self.on_right_click)
        tree.bind("<Delete>", lambda e: self.delete_selected(False))
        tree.bind("<Shift-Delete>", lambda e: self.delete_selected(True))
        tree.bind("<Control-c>", lambda e: self.copy_path())
        tree.tag_configure("dir", foreground="#1a4f9c")
        tree.tag_configure("big", background="#ffe9e6")

    def _scrolled(self, parent, tree):
        vsb = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

    def _build_tree_tab(self):
        frame = ttk.Frame(self.nb)
        self.nb.add(frame, text="  폴더 트리  ")
        self.tree = ttk.Treeview(frame, columns=self.COLUMNS, selectmode="extended")
        headings = {"#0": ("이름", 400, "w"), "size": ("크기", 110, "e"),
                    "percent": ("비율", 150, "w"), "files": ("파일 수", 90, "e"),
                    "mtime": ("수정일", 140, "center")}
        for col, (text, width, anchor) in headings.items():
            key = "name" if col == "#0" else col
            self.tree.heading(col, text=text, command=lambda k=key: self.sort_by(k))
            self.tree.column(col, width=width, anchor=anchor, stretch=(col == "#0"))
        self._scrolled(frame, self.tree)
        self._bind_common(self.tree)
        self.tree.bind("<<TreeviewOpen>>", self.on_open)
        self.tree.bind("<Double-1>", self.on_double_click)

    def _build_files_tab(self):
        frame = ttk.Frame(self.nb)
        self.nb.add(frame, text="  큰 파일 TOP  ")

        f = ttk.Frame(frame, padding=(0, 6))
        f.pack(fill="x")
        self.scope_var = tk.StringVar(value="범위: 전체")
        ttk.Label(f, textvariable=self.scope_var, foreground="#1a4f9c").pack(side="left")
        ttk.Button(f, text="전체로", width=6,
                   command=lambda: self._set_scope(None)).pack(side="left", padx=(4, 12))

        ttk.Label(f, text="이름/확장자:").pack(side="left")
        self.f_name = tk.StringVar()
        e = ttk.Entry(f, textvariable=self.f_name, width=18)
        e.pack(side="left", padx=(2, 8))
        ttk.Label(f, text="최소").pack(side="left")
        self.f_min = tk.StringVar(value="0")
        ttk.Entry(f, textvariable=self.f_min, width=6).pack(side="left", padx=2)
        ttk.Label(f, text="MB").pack(side="left", padx=(0, 8))
        ttk.Label(f, text="미수정").pack(side="left")
        self.f_days = tk.StringVar(value="0")
        ttk.Entry(f, textvariable=self.f_days, width=5).pack(side="left", padx=2)
        ttk.Label(f, text="일 이상").pack(side="left", padx=(0, 8))
        ttk.Label(f, text="표시").pack(side="left")
        self.f_limit = tk.StringVar(value="200")
        ttk.Combobox(f, textvariable=self.f_limit, width=6, state="readonly",
                     values=("100", "200", "500", "1000", "5000")).pack(side="left", padx=2)
        ttk.Button(f, text="적용", command=self.refresh_files).pack(side="left", padx=6)
        for w in f.winfo_children():
            if isinstance(w, ttk.Entry):
                w.bind("<Return>", lambda ev: self.refresh_files())
        ttk.Label(frame, text="예) 이름/확장자: .log .tmp  또는  backup  (공백으로 여러 개, 하나라도 맞으면 표시)",
                  foreground="#777").pack(anchor="w")

        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        cols = ("size", "mtime", "folder")
        self.flist = ttk.Treeview(body, columns=cols, show="tree headings",
                                  selectmode="extended")
        spec = {"#0": ("파일명", 300, "w"), "size": ("크기", 110, "e"),
                "mtime": ("수정일", 140, "center"), "folder": ("폴더", 420, "w")}
        for col, (text, width, anchor) in spec.items():
            self.flist.heading(col, text=text,
                               command=lambda c=col: self._sort_flat(self.flist, c))
            self.flist.column(col, width=width, anchor=anchor,
                              stretch=(col in ("#0", "folder")))
        self._scrolled(body, self.flist)
        self._bind_common(self.flist)
        self.flist.bind("<Double-1>", lambda e: self.open_in_explorer())

    def _build_ext_tab(self):
        frame = ttk.Frame(self.nb)
        self.nb.add(frame, text="  확장자별  ")
        ttk.Label(frame, text="더블클릭하면 해당 확장자의 큰 파일 목록으로 이동합니다.",
                  foreground="#777").pack(anchor="w", pady=(6, 2))
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        cols = ("size", "percent", "count")
        self.elist = ttk.Treeview(body, columns=cols, show="tree headings",
                                  selectmode="browse")
        spec = {"#0": ("확장자", 200, "w"), "size": ("총 크기", 120, "e"),
                "percent": ("비율", 220, "w"), "count": ("파일 수", 100, "e")}
        for col, (text, width, anchor) in spec.items():
            self.elist.heading(col, text=text,
                               command=lambda c=col: self._sort_flat(self.elist, c))
            self.elist.column(col, width=width, anchor=anchor, stretch=(col == "#0"))
        self._scrolled(body, self.elist)
        self.elist.bind("<Double-1>", self.on_ext_double)

    # ---------- 스캔 ----------
    def browse(self):
        d = filedialog.askdirectory(initialdir=self.path_var.get() or None)
        if d:
            self.path_var.set(os.path.normpath(d))
            self.start_scan()

    def start_scan(self, target=None):
        if self.busy:
            return
        if target is None:
            path = os.path.normpath(self.path_var.get().strip().strip('"'))
            if not os.path.isdir(path):
                messagebox.showerror("오류", f"폴더가 존재하지 않습니다:\n{path}")
                return
            self.path_var.set(path)
            self.tree.delete(*self.tree.get_children())
            self.flist.delete(*self.flist.get_children())
            self.elist.delete(*self.elist.get_children())
            self.item_to_node.clear()
            self.node_to_item.clear()
            self.list_item_to_node.clear()
            self.root_node = None
            self.files_scope = None
            self.scope_var.set("범위: 전체")
        else:
            path = target.path
            if not os.path.isdir(path):
                messagebox.showerror("오류", f"폴더가 존재하지 않습니다:\n{path}")
                return
        self.scan_target = target
        self.q = queue.Queue()
        self.scanner = Scanner(path, self.q)
        self._set_busy(True, scanning=True)
        self.status_var.set("스캔 중…")
        self.scanner.start()
        self.after(100, self._poll_scan)

    def cancel_scan(self):
        if self.scanner:
            self.scanner.cancelled.set()

    def _poll_scan(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "progress":
                    count, cur = data
                    self.status_var.set(f"스캔 중… {count:,}개 항목  |  {cur}")
                elif kind == "cancelled":
                    self._set_busy(False)
                    self.status_var.set("스캔이 취소되었습니다.")
                    return
                elif kind == "done":
                    count, elapsed = data
                    self._set_busy(False)
                    if self.scan_target is None:
                        self.root_node = self.scanner.root
                        self._show_root()
                        r = self.root_node
                        what = "완료"
                    else:
                        r = self._graft(self.scan_target, self.scanner.root)
                        what = f"다시 스캔 완료 ({r.path})"
                    err = f"  |  접근 불가 {r.errors:,}건" if r.errors else ""
                    self.status_var.set(
                        f"{what}: {count:,}개 항목, {format_size(r.size)} "
                        f"({elapsed:.1f}초){err}")
                    self._mark_lists_dirty()
                    self._update_disk_info()
                    return
        except queue.Empty:
            pass
        self.after(100, self._poll_scan)

    def _graft(self, target, new_root):
        """다시 스캔한 결과를 기존 트리의 target 노드에 반영하고 조상 크기를 보정."""
        d_size = new_root.size - target.size
        d_files = new_root.files - target.files
        d_err = new_root.errors - target.errors
        target.children = new_root.children
        for c in target.children:
            c.parent = target
        target.size, target.files, target.errors = new_root.size, new_root.files, new_root.errors
        target.mtime = new_root.mtime or target.mtime
        p = target.parent
        while p is not None:
            p.size += d_size
            p.files += d_files
            p.errors += d_err
            p = p.parent

        item = self.node_to_item.get(id(target))
        if item:
            was_open = self.tree.item(item, "open")
            for c in self.tree.get_children(item):
                self._forget(c)
            self.tree.delete(*self.tree.get_children(item))
            if was_open:
                for child in self._sorted_children(target):
                    self._insert(item, child)
            elif target.children:
                self.tree.insert(item, "end", text="…")
        self._refresh_lineage(target)
        return target

    def _set_busy(self, busy, scanning=False):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.scan_btn, self.recycle_btn, self.delete_btn, self.rescan_btn):
            b.configure(state=state)
        self.cancel_btn.configure(state="normal" if scanning else "disabled")
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _update_disk_info(self):
        path = self.root_node.path if self.root_node else self.path_var.get()
        try:
            u = shutil.disk_usage(path)
        except OSError:
            self.disk_var.set("")
            return
        drive = os.path.splitdrive(os.path.abspath(path))[0] or path
        pct = u.used / u.total * 100 if u.total else 0
        self.disk_var.set(f"{drive} 여유 {format_size(u.free)} / 전체 {format_size(u.total)} "
                          f"(사용 {pct:.0f}%)")

    # ---------- 트리 표시 ----------
    def _sorted_children(self, node):
        if self.sort_key == "name":
            key = lambda n: (not n.is_dir, n.name.lower())
        elif self.sort_key == "files":
            key = lambda n: n.files
        elif self.sort_key == "mtime":
            key = lambda n: n.mtime
        else:  # size / percent
            key = lambda n: n.size
        return sorted(node.children, key=key, reverse=self.sort_reverse)

    def _values(self, node):
        parent_size = node.parent.size if node.parent else node.size
        pct = (node.size / parent_size * 100) if parent_size else 0.0
        bar = "█" * int(pct / 10 + 0.5)
        files = f"{node.files:,}" if node.is_dir else ""
        return (format_size(node.size), f"{pct:5.1f}% {bar}", files, format_mtime(node.mtime))

    def _tags(self, node):
        tags = []
        if node.is_dir:
            tags.append("dir")
        if node.parent and node.parent.size and node.size / node.parent.size >= 0.3 \
                and node.size >= 100 * 1024 * 1024:
            tags.append("big")
        return tags

    def _insert(self, parent_item, node):
        icon = "📁 " if node.is_dir else "📄 "
        item = self.tree.insert(parent_item, "end", text=icon + node.name,
                                values=self._values(node), tags=self._tags(node))
        self.item_to_node[item] = node
        self.node_to_item[id(node)] = item
        if node.is_dir and node.children:
            self.tree.insert(item, "end", text="…")  # 지연 로딩용 더미
        return item

    def _show_root(self):
        item = self._insert("", self.root_node)
        self._populate(item)
        self.tree.item(item, open=True)

    def _populate(self, item):
        node = self.item_to_node[item]
        for child_item in self.tree.get_children(item):
            self._forget(child_item)
        self.tree.delete(*self.tree.get_children(item))
        for child in self._sorted_children(node):
            self._insert(item, child)

    def _forget(self, item):
        for c in self.tree.get_children(item):
            self._forget(c)
        node = self.item_to_node.pop(item, None)
        if node is not None:
            self.node_to_item.pop(id(node), None)

    def on_open(self, _event):
        item = self.tree.focus()
        kids = self.tree.get_children(item)
        if len(kids) == 1 and kids[0] not in self.item_to_node:
            self._populate(item)

    def sort_by(self, key):
        if self.sort_key == key:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_key = key
            self.sort_reverse = key != "name"
        if not self.root_node:
            return

        # 열려 있는 노드만 다시 정렬 (열린 상태 유지)
        def resort(item):
            if not self.tree.item(item, "open"):
                return
            node = self.item_to_node[item]
            by_node = {id(self.item_to_node[c]): c
                       for c in self.tree.get_children(item) if c in self.item_to_node}
            for idx, child in enumerate(self._sorted_children(node)):
                c = by_node.get(id(child))
                if c:
                    self.tree.move(c, item, idx)
                    resort(c)
        for top in self.tree.get_children(""):
            resort(top)

    def _refresh_row(self, node):
        item = self.node_to_item.get(id(node))
        if item:
            self.tree.item(item, values=self._values(node), tags=self._tags(node))
            if node.is_dir and not node.children:
                kids = self.tree.get_children(item)
                if kids and all(k not in self.item_to_node for k in kids):
                    self.tree.delete(*kids)

    def _refresh_lineage(self, node):
        """node 와 조상, 그리고 그 형제들의 행(비율 포함)을 갱신."""
        p = node
        while p is not None:
            self._refresh_row(p)
            if p.parent is not None:
                for sib in p.parent.children:
                    if sib is not p:
                        self._refresh_row(sib)
            p = p.parent

    # ---------- 큰 파일 / 확장자 탭 ----------
    def _mark_lists_dirty(self):
        self.files_dirty = True
        self.ext_dirty = True
        self.on_tab_changed()

    def on_tab_changed(self, _event=None):
        tab = self.nb.index("current")
        if tab == self.TAB_FILES and self.files_dirty:
            self.refresh_files()
        elif tab == self.TAB_EXT and self.ext_dirty:
            self.refresh_ext()
        self.on_select()

    def _set_scope(self, node):
        self.files_scope = node
        self.scope_var.set(f"범위: {node.path}" if node else "범위: 전체")
        self.refresh_files()

    @staticmethod
    def _num(var, default, cast=float):
        try:
            v = cast(var.get().strip() or default)
            return v if v >= 0 else default
        except ValueError:
            return default

    def refresh_files(self):
        if not self.root_node:
            return
        scope = self.files_scope
        # 범위 노드가 삭제됐으면 전체로
        if scope is not None:
            p = scope
            while p.parent is not None:
                if p not in p.parent.children:
                    scope = None
                    break
                p = p.parent
            if scope is None or p is not self.root_node:
                self.files_scope = scope = None
                self.scope_var.set("범위: 전체")
        base = scope or self.root_node

        tokens = [t.lower() for t in re.split(r"[\s,;]+", self.f_name.get()) if t]
        min_bytes = self._num(self.f_min, 0) * 1024 * 1024
        days = self._num(self.f_days, 0)
        cutoff = time.time() - days * 86400 if days else None
        limit = int(self._num(self.f_limit, 200, int)) or 200

        def match(n):
            if n.size < min_bytes:
                return False
            if cutoff is not None and n.mtime > cutoff:
                return False
            if tokens:
                low = n.name.lower()
                return any(low.endswith(t) if t.startswith(".") else t in low
                           for t in tokens)
            return True

        self.status_var.set("큰 파일 목록 계산 중…")
        self.update_idletasks()
        total_cnt, total_size = 0, 0
        cands = []
        for n in iter_files(base):
            if match(n):
                total_cnt += 1
                total_size += n.size
                cands.append(n)
        top = heapq.nlargest(limit, cands, key=lambda n: n.size)

        self.flist.delete(*self.flist.get_children())
        self.list_item_to_node.clear()
        for n in top:
            item = self.flist.insert("", "end", text="📄 " + n.name,
                                     values=(format_size(n.size), format_mtime(n.mtime),
                                             os.path.dirname(n.path)))
            self.list_item_to_node[item] = n
        self.files_dirty = False
        self.status_var.set(
            f"조건에 맞는 파일 {total_cnt:,}개, 합계 {format_size(total_size)}"
            f"  |  상위 {len(top):,}개 표시")

    def refresh_ext(self):
        if not self.root_node:
            return
        agg = {}
        for n in iter_files(self.root_node):
            a = agg.setdefault(ext_of(n.name), [0, 0])
            a[0] += n.size
            a[1] += 1
        total = self.root_node.size or 1
        self.elist.delete(*self.elist.get_children())
        for ext, (size, cnt) in sorted(agg.items(), key=lambda kv: kv[1][0], reverse=True):
            pct = size / total * 100
            self.elist.insert("", "end", text=ext,
                              values=(format_size(size),
                                      f"{pct:5.1f}% " + "█" * int(pct / 5 + 0.5),
                                      f"{cnt:,}"))
        self.ext_dirty = False

    def on_ext_double(self, event):
        item = self.elist.identify_row(event.y)
        if not item:
            return
        ext = self.elist.item(item, "text")
        if ext.startswith("("):  # 확장자 없음 → 필터 불가, 전체 표시
            ext = ""
        self.f_name.set(ext)
        self.f_min.set("0")
        self.files_dirty = True
        self.nb.select(self.TAB_FILES)

    @staticmethod
    def _size_key(text):
        """'1.5 GB' → 바이트 수 (정렬용)"""
        m = re.match(r"([\d,.]+)\s*(B|KB|MB|GB|TB)", text)
        if not m:
            return -1
        mult = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}
        return float(m.group(1).replace(",", "")) * mult[m.group(2)]

    def _sort_flat(self, tree, col):
        rev = getattr(tree, "_sort_rev", {})
        desc = not rev.get(col, col == "#0")  # 첫 클릭: 이름은 오름차순, 나머지는 내림차순
        rev[col] = desc
        tree._sort_rev = rev
        if col == "#0":
            key = lambda i: tree.item(i, "text").lower()
        elif col in ("size",):
            key = lambda i: self._size_key(tree.set(i, col))
        elif col in ("count", "percent"):
            key = lambda i: float(re.sub(r"[^\d.]", "", tree.set(i, col).split("%")[0]) or 0)
        else:
            key = lambda i: tree.set(i, col).lower()
        for idx, i in enumerate(sorted(tree.get_children(""), key=key, reverse=desc)):
            tree.move(i, "", idx)

    # ---------- 선택/메뉴 ----------
    def _active_tree(self):
        tab = self.nb.index("current")
        return {self.TAB_TREE: self.tree, self.TAB_FILES: self.flist}.get(tab)

    def selected_nodes(self):
        tree = self._active_tree()
        if tree is self.tree:
            return [self.item_to_node[i] for i in tree.selection() if i in self.item_to_node]
        if tree is self.flist:
            return [self.list_item_to_node[i] for i in tree.selection()
                    if i in self.list_item_to_node]
        return []

    def on_select(self, _event=None):
        nodes = self.selected_nodes()
        if not nodes:
            self.sel_label.configure(text="")
            return
        total = sum(n.size for n in nodes)
        self.sel_label.configure(text=f"선택: {len(nodes)}개, {format_size(total)}")

    def on_right_click(self, event):
        tree = event.widget
        item = tree.identify_row(event.y)
        if not item:
            return
        if item not in tree.selection():
            tree.selection_set(item)
        nodes = self.selected_nodes()
        if nodes:
            is_dir = nodes[0].is_dir
            st = "normal" if is_dir else "disabled"
            self.menu.entryconfigure(3, state=st)
            self.menu.entryconfigure(4, state=st)
            self.menu.tk_popup(event.x_root, event.y_root)

    def on_double_click(self, event):
        item = self.tree.identify_row(event.y)
        node = self.item_to_node.get(item)
        if node and not node.is_dir:
            self.open_in_explorer()

    def open_in_explorer(self):
        nodes = self.selected_nodes()
        if not nodes:
            return
        path = nodes[0].path
        if os.path.exists(path):
            subprocess.Popen(["explorer", "/select,", path])
        else:
            messagebox.showwarning("안내", f"경로가 더 이상 존재하지 않습니다:\n{path}\n\nF5로 다시 스캔하세요.")

    def copy_path(self):
        nodes = self.selected_nodes()
        if nodes:
            self.clipboard_clear()
            self.clipboard_append("\n".join(n.path for n in nodes))
            self.status_var.set(f"경로 {len(nodes)}개를 클립보드에 복사했습니다.")

    def _selected_dir(self):
        nodes = self.selected_nodes()
        if not nodes:
            return self.root_node
        n = nodes[0]
        return n if n.is_dir else n.parent

    def rescan_selected(self):
        if self.busy:
            return
        if not self.root_node:
            self.start_scan()
            return
        target = self._selected_dir()
        if target is None or target is self.root_node:
            self.start_scan()
        else:
            self.start_scan(target)

    def find_big_in_selected(self):
        d = self._selected_dir()
        if d is None:
            return
        self.nb.select(self.TAB_FILES)
        self._set_scope(None if d is self.root_node else d)

    # ---------- CSV 내보내기 ----------
    def export_csv(self):
        if not self.root_node:
            return
        tab = self.nb.index("current")
        name = {self.TAB_TREE: "폴더트리", self.TAB_FILES: "큰파일", self.TAB_EXT: "확장자별"}[tab]
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile=f"disk_{name}_{datetime.now():%Y%m%d_%H%M}.csv")
        if not path:
            return
        rows = []
        if tab == self.TAB_TREE:
            header = ["경로", "종류", "크기(바이트)", "크기", "파일 수", "수정일"]

            def walk(item, depth):
                n = self.item_to_node.get(item)
                if n is None:
                    return
                rows.append([n.path, "폴더" if n.is_dir else "파일", n.size,
                             format_size(n.size), n.files, format_mtime(n.mtime)])
                if self.tree.item(item, "open"):
                    for c in self.tree.get_children(item):
                        walk(c, depth + 1)
            for top in self.tree.get_children(""):
                walk(top, 0)
        elif tab == self.TAB_FILES:
            header = ["경로", "크기(바이트)", "크기", "수정일"]
            for i in self.flist.get_children(""):
                n = self.list_item_to_node[i]
                rows.append([n.path, n.size, format_size(n.size), format_mtime(n.mtime)])
        else:
            header = ["확장자", "총 크기", "비율", "파일 수"]
            for i in self.elist.get_children(""):
                v = self.elist.item(i, "values")
                rows.append([self.elist.item(i, "text"), v[0], v[1].split("%")[0].strip() + "%",
                             v[2].replace(",", "")])
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)
        except OSError as ex:
            messagebox.showerror("오류", f"저장 실패:\n{ex}")
            return
        self.status_var.set(f"CSV 저장 완료 ({len(rows):,}행): {path}")

    # ---------- 삭제 ----------
    def delete_selected(self, permanent):
        if self.busy:
            return
        nodes = self.selected_nodes()
        if not nodes:
            return
        if any(n is self.root_node for n in nodes):
            messagebox.showwarning("안내", "스캔 기준(최상위) 폴더는 삭제할 수 없습니다.")
            return

        # 시스템 폴더 보호
        blocked, warned = [], []
        for n in nodes:
            chk = protection_check(n.path)
            if chk and chk[0] == "block":
                blocked.append(f"  • {n.path}  ({chk[1]})")
            elif chk:
                warned.append(f"  • {n.path}")
        if blocked:
            messagebox.showerror("삭제 차단",
                                 "다음 항목은 시스템/기본 폴더라 삭제할 수 없습니다:\n\n" +
                                 "\n".join(blocked[:10]))
            return
        if warned and not messagebox.askyesno(
                "시스템 폴더 경고",
                "Windows 시스템 폴더 내부 항목입니다. 삭제하면 시스템이 손상될 수 있습니다.\n\n"
                + "\n".join(warned[:10]) + "\n\n정말 계속하시겠습니까?", icon="warning",
                default="no"):
            return

        # 선택된 조상 아래에 포함된 하위 항목은 중복 제거
        selected_ids = {id(n) for n in nodes}

        def has_selected_ancestor(n):
            p = n.parent
            while p is not None:
                if id(p) in selected_ids:
                    return True
                p = p.parent
            return False
        nodes = [n for n in nodes if not has_selected_ancestor(n)]

        total = sum(n.size for n in nodes)
        files = sum(n.files for n in nodes)
        preview = "\n".join(f"  • {n.path}  ({format_size(n.size)})" for n in nodes[:10])
        if len(nodes) > 10:
            preview += f"\n  … 외 {len(nodes) - 10}개"
        action = "영구 삭제(복구 불가)" if permanent else "휴지통으로 이동"
        note = "" if permanent else \
            "\n※ 휴지통으로 이동한 항목은 휴지통을 비워야 디스크 공간이 확보됩니다."
        if not messagebox.askyesno(
                "삭제 확인",
                f"{len(nodes)}개 항목 (파일 {files:,}개, {format_size(total)})을 {action}합니다.\n\n"
                f"{preview}\n{note}\n\n계속하시겠습니까?",
                icon="warning" if permanent else "question",
                default="no" if permanent else "yes"):
            return

        self._set_busy(True)
        result_q = queue.Queue()
        progress = {"done": 0}

        def worker():
            results = []
            for n in nodes:
                try:
                    if permanent:
                        delete_permanently(n.path)
                    else:
                        send_to_recycle_bin(n.path)
                    results.append((n, None))
                except Exception as ex:  # noqa: BLE001
                    results.append((n, ex))
                progress["done"] += 1
            result_q.put(results)

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                results = result_q.get_nowait()
            except queue.Empty:
                self.status_var.set(f"{action} 중… ({progress['done']}/{len(nodes)})")
                self.after(100, poll)
                return
            self._set_busy(False)
            self._apply_deletions(results, action, permanent)

        self.after(100, poll)

    def _apply_deletions(self, results, action, permanent):
        ok, failed, freed = 0, [], 0
        partial = []
        for node, err in results:
            # 일부만 삭제된 폴더(권한 문제 등)는 실제 존재 여부로 판단
            if err is not None and os.path.exists(node.path):
                failed.append(f"{node.path}\n    → {err}")
                if node.is_dir:
                    partial.append(node)
                continue
            ok += 1
            freed += node.size
            parent = node.parent
            parent.children.remove(node)
            p = parent
            while p is not None:
                p.size -= node.size
                p.files -= node.files
                p = p.parent
            item = self.node_to_item.get(id(node))
            if item:
                self._forget(item)
                self.tree.delete(item)
            self._refresh_lineage(parent)

        self._mark_lists_dirty()
        self.on_select()
        self._update_disk_info()
        r = self.root_node
        gain = f"{format_size(freed)} 확보" if permanent else \
            f"{format_size(freed)} 휴지통으로 이동 (비워야 공간 확보)"
        self.status_var.set(f"{action}: {ok}개 완료, {gain}  |  현재 총 {format_size(r.size)}")
        if failed:
            msg = "다음 항목을 삭제하지 못했습니다:\n\n" + "\n".join(failed[:15])
            if partial:
                msg += ("\n\n폴더 일부만 삭제되었을 수 있습니다. "
                        "해당 폴더를 선택하고 F5로 다시 스캔하면 크기가 정확해집니다.")
            messagebox.showerror("일부 실패", msg)


def main():
    # 고해상도 모니터에서 글자 흐림 방지
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    start = sys.argv[1] if len(sys.argv) > 1 else None
    App(start).mainloop()


if __name__ == "__main__":
    main()

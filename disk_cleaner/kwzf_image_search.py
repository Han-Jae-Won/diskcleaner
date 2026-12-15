"""
kwzf.net 이미지 검색 GUI
========================
요구사항:
    pip install selenium pillow requests webdriver-manager

실행:
    python kwzf_image_search.py
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading
import os
import io
import time
import requests
from PIL import Image, ImageTk

try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.common.by import By
    from webdriver_manager.chrome import ChromeDriverManager
    SELENIUM_OK = True
except ImportError:
    SELENIUM_OK = False


# ─────────────────────────────────────────────
# 설정
# ─────────────────────────────────────────────
BASE_URL   = "http://kwzf.net/"
THUMB_SIZE = (200, 150)
COLS       = 4
BG_DARK    = "#0f0f13"
BG_CARD    = "#1a1a24"
BG_INPUT   = "#22222e"
ACCENT     = "#6c63ff"
ACCENT2    = "#ff6584"
TEXT_MAIN  = "#f0f0f5"
TEXT_SUB   = "#888899"
FONT_MAIN  = ("Segoe UI", 10)
FONT_TITLE = ("Segoe UI", 18, "bold")
FONT_BTN   = ("Segoe UI", 10, "bold")


# ─────────────────────────────────────────────
# Selenium 스크래퍼
# ─────────────────────────────────────────────
class KwzfScraper:
    def __init__(self):
        self.driver = None

    def _init_driver(self):
        if self.driver:
            return
        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1280,900")
        options.add_argument(
            "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/121.0.0.0 Safari/537.36"
        )
        options.add_argument("--ignore-certificate-errors")
        options.add_argument("--allow-running-insecure-content")
        options.add_argument("--use-fake-device-for-media-stream")
        options.add_argument("--use-fake-ui-for-media-stream")
        options.add_argument("--log-level=3")
        options.add_experimental_option("excludeSwitches", ["enable-logging"])

        service = Service(ChromeDriverManager().install())
        self.driver = webdriver.Chrome(service=service, options=options)

    def search(self, keyword: str, page: int = 1) -> list:
        self._init_driver()
        encoded = requests.utils.quote(keyword, safe="")

        # kwzf.net 검색 URL: 쿼리 파라미터 사용 (해시가 아님)
        url = f"{BASE_URL}index.php?_msf=&idx=search&page={page}&search={encoded}"
        self.driver.get(url)

        # 이미지가 실제로 로드될 때까지 최대 15초 폴링
        deadline = time.time() + 15
        while time.time() < deadline:
            time.sleep(1)
            imgs = self.driver.find_elements(By.TAG_NAME, "img")
            srcs = [
                img.get_attribute("data-src") or img.get_attribute("src") or ""
                for img in imgs
            ]
            if any(s.startswith("http") for s in srcs):
                break

        # img src / data-src 수집 + 중복 제거
        imgs = self.driver.find_elements(By.TAG_NAME, "img")
        seen, result = set(), []
        for img in imgs:
            target = (
                img.get_attribute("data-src")
                or img.get_attribute("src")
                or ""
            )
            if (
                target
                and target.startswith("http")
                and not target.endswith(".gif")
                and target not in seen
            ):
                seen.add(target)
                result.append(target)
        return result

    def quit(self):
        if self.driver:
            self.driver.quit()
            self.driver = None


# ─────────────────────────────────────────────
# 이미지 유틸
# ─────────────────────────────────────────────
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

def fetch_thumbnail(url: str):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        resp.raise_for_status()
        img = Image.open(io.BytesIO(resp.content)).convert("RGBA")
        img.thumbnail(THUMB_SIZE, Image.LANCZOS)
        bg = Image.new("RGBA", THUMB_SIZE, (26, 26, 36, 255))
        offset = ((THUMB_SIZE[0] - img.width) // 2,
                  (THUMB_SIZE[1] - img.height) // 2)
        bg.paste(img, offset, img)
        return ImageTk.PhotoImage(bg)
    except Exception:
        return None

def download_image(url: str, save_path: str) -> bool:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        with open(save_path, "wb") as f:
            f.write(resp.content)
        return True
    except Exception:
        return False


# ─────────────────────────────────────────────
# GUI
# ─────────────────────────────────────────────
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("묻지마 검색 — 이미지 뷰어")
        self.geometry("1100x750")
        self.minsize(800, 600)
        self.configure(bg=BG_DARK)

        if not SELENIUM_OK:
            messagebox.showerror(
                "패키지 누락",
                "pip install selenium pillow requests webdriver-manager"
            )

        self.scraper      = KwzfScraper()
        self.image_urls   = []
        self.photo_refs   = []
        self.current_page = 1
        self.current_kw   = ""
        self.loading      = False

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── UI ───────────────────────────────────
    def _build_ui(self):
        # 헤더
        hdr = tk.Frame(self, bg=BG_DARK)
        hdr.pack(fill="x", padx=24, pady=(20, 0))
        tk.Label(hdr, text="묻지마 검색", font=FONT_TITLE,
                 bg=BG_DARK, fg=TEXT_MAIN).pack(side="left")
        tk.Label(hdr, text="  이미지 뷰어 & 다운로더",
                 font=("Segoe UI", 11), bg=BG_DARK,
                 fg=TEXT_SUB).pack(side="left", pady=(6, 0))

        # 검색바
        sf = tk.Frame(self, bg=BG_DARK)
        sf.pack(fill="x", padx=24, pady=14)
        self.search_var = tk.StringVar()
        entry = tk.Entry(sf, textvariable=self.search_var,
                         font=("Segoe UI", 13), bg=BG_INPUT,
                         fg=TEXT_MAIN, insertbackground=TEXT_MAIN,
                         relief="flat", bd=0)
        entry.pack(side="left", fill="x", expand=True, ipady=10, ipadx=12)
        entry.bind("<Return>", lambda e: self._do_search())
        tk.Button(sf, text="🔍  검색", font=FONT_BTN,
                  bg=ACCENT, fg="white", relief="flat",
                  activebackground="#8b82ff", activeforeground="white",
                  cursor="hand2", command=self._do_search,
                  padx=20, pady=8).pack(side="left", padx=(8, 0))

        # 상태바
        stf = tk.Frame(self, bg=BG_DARK)
        stf.pack(fill="x", padx=24)
        self.status_var = tk.StringVar(value="검색어를 입력하고 검색 버튼을 누르세요.")
        tk.Label(stf, textvariable=self.status_var,
                 font=("Segoe UI", 9), bg=BG_DARK,
                 fg=TEXT_SUB).pack(side="left")
        self.progress = ttk.Progressbar(stf, mode="indeterminate", length=120)
        self.progress.pack(side="right", padx=(0, 4))

        # 스크롤 캔버스
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Vertical.TScrollbar",
                        background=BG_CARD, troughcolor=BG_DARK,
                        arrowcolor=TEXT_SUB)
        cont = tk.Frame(self, bg=BG_DARK)
        cont.pack(fill="both", expand=True, padx=24, pady=(8, 0))
        self.canvas = tk.Canvas(cont, bg=BG_DARK, highlightthickness=0)
        vsb = ttk.Scrollbar(cont, orient="vertical",
                            command=self.canvas.yview)
        self.grid_frame = tk.Frame(self.canvas, bg=BG_DARK)
        self.grid_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(
                scrollregion=self.canvas.bbox("all"))
        )
        self.canvas.create_window((0, 0), window=self.grid_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.canvas.bind(
            "<MouseWheel>",
            lambda e: self.canvas.yview_scroll(-1*(e.delta//120), "units")
        )

        # 네비게이션
        nav = tk.Frame(self, bg=BG_DARK)
        nav.pack(pady=12)
        self.btn_prev = tk.Button(
            nav, text="◀ 이전", font=FONT_BTN,
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat",
            activebackground=ACCENT, activeforeground="white",
            cursor="hand2", command=self._prev_page,
            padx=16, pady=6, state="disabled")
        self.btn_prev.pack(side="left", padx=4)
        self.page_label = tk.Label(nav, text="1 페이지",
                                   font=FONT_MAIN, bg=BG_DARK, fg=TEXT_SUB)
        self.page_label.pack(side="left", padx=12)
        self.btn_next = tk.Button(
            nav, text="다음 ▶", font=FONT_BTN,
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat",
            activebackground=ACCENT, activeforeground="white",
            cursor="hand2", command=self._next_page,
            padx=16, pady=6, state="disabled")
        self.btn_next.pack(side="left", padx=4)
        self.btn_dl_all = tk.Button(
            nav, text="⬇ 전체 다운로드", font=FONT_BTN,
            bg=ACCENT2, fg="white", relief="flat",
            activebackground="#ff8fa4", activeforeground="white",
            cursor="hand2", command=self._download_all,
            padx=16, pady=6, state="disabled")
        self.btn_dl_all.pack(side="left", padx=(24, 4))

    # ── 검색 ─────────────────────────────────
    def _do_search(self, page: int = 1):
        kw = self.search_var.get().strip()
        if not kw:
            messagebox.showwarning("입력 오류", "검색어를 입력하세요.")
            return
        if self.loading:
            return
        self.current_kw   = kw
        self.current_page = page
        self._set_loading(True)
        self.status_var.set(f"'{kw}' 검색 중… (페이지 {page})")
        threading.Thread(
            target=self._search_worker, args=(kw, page), daemon=True
        ).start()

    def _search_worker(self, kw: str, page: int):
        try:
            urls = self.scraper.search(kw, page)
            self.image_urls = urls
            self.after(0, self._on_done, urls)
        except Exception as e:
            self.after(0, lambda: messagebox.showerror("오류", str(e)))
            self.after(0, lambda: self._set_loading(False))

    def _on_done(self, urls: list):
        self._set_loading(False)
        self._clear_grid()
        self.photo_refs.clear()

        if not urls:
            self.status_var.set("검색 결과가 없습니다.")
            return

        self.status_var.set(
            f"'{self.current_kw}' — {len(urls)}개 이미지 (페이지 {self.current_page})"
        )
        self.page_label.config(text=f"{self.current_page} 페이지")
        self.btn_next.config(state="normal")
        self.btn_prev.config(
            state="normal" if self.current_page > 1 else "disabled"
        )
        self.btn_dl_all.config(state="normal")

        for idx, url in enumerate(urls):
            threading.Thread(
                target=self._load_thumb, args=(url, idx), daemon=True
            ).start()

    # ── 썸네일 ───────────────────────────────
    def _load_thumb(self, url: str, idx: int):
        photo = fetch_thumbnail(url)
        self.after(0, self._place_thumb, photo, url, idx)

    def _place_thumb(self, photo, url: str, idx: int):
        row, col = divmod(idx, COLS)
        card = tk.Frame(self.grid_frame, bg=BG_CARD, relief="flat", bd=0)
        card.grid(row=row, column=col, padx=8, pady=8, sticky="nsew")
        self.grid_frame.columnconfigure(col, weight=1)

        if photo:
            self.photo_refs.append(photo)
            lbl = tk.Label(card, image=photo, bg=BG_CARD, cursor="hand2")
        else:
            lbl = tk.Label(card, text="⚠ 로드 실패", font=FONT_MAIN,
                           bg=BG_CARD, fg=TEXT_SUB, width=24, height=8)
        lbl.pack(padx=4, pady=(4, 0))
        lbl.bind("<Button-1>", lambda e, u=url: self._show_url(u))

        short = url[:37] + "…" if len(url) > 40 else url
        tk.Label(card, text=short, font=("Segoe UI", 7),
                 bg=BG_CARD, fg=TEXT_SUB, wraplength=200).pack(padx=4)

        tk.Button(card, text="⬇ 저장", font=("Segoe UI", 8, "bold"),
                  bg=ACCENT, fg="white", relief="flat",
                  activebackground="#8b82ff", cursor="hand2",
                  command=lambda u=url: self._download_one(u),
                  pady=4).pack(fill="x", padx=4, pady=(4, 6))

    # ── 다운로드 ─────────────────────────────
    def _download_one(self, url: str):
        ext = url.split(".")[-1].split("?")[0][:5] or "jpg"
        path = filedialog.asksaveasfilename(
            defaultextension=f".{ext}",
            initialfile=f"image_{int(time.time())}.{ext}",
            filetypes=[("이미지", f"*.{ext}"), ("모든 파일", "*.*")]
        )
        if not path:
            return
        if download_image(url, path):
            messagebox.showinfo("완료", f"저장 완료!\n{path}")
        else:
            messagebox.showerror("오류", "다운로드 실패")

    def _download_all(self):
        if not self.image_urls:
            return
        folder = filedialog.askdirectory(title="저장할 폴더 선택")
        if not folder:
            return
        self._set_loading(True)
        threading.Thread(
            target=self._dl_all_worker, args=(folder,), daemon=True
        ).start()

    def _dl_all_worker(self, folder: str):
        ok, total = 0, len(self.image_urls)
        for i, url in enumerate(self.image_urls, 1):
            ext = url.split(".")[-1].split("?")[0][:5] or "jpg"
            fname = f"{self.current_kw}_{self.current_page:02d}_{i:03d}.{ext}"
            if download_image(url, os.path.join(folder, fname)):
                ok += 1
            self.after(0, self.status_var.set, f"다운로드 중… {i}/{total}")
        self.after(0, self._set_loading, False)
        self.after(0, lambda: messagebox.showinfo(
            "완료", f"{ok}/{total}개 저장!\n{folder}"
        ))

    # ── 네비게이션 ───────────────────────────
    def _prev_page(self):
        if self.current_page > 1:
            self._do_search(self.current_page - 1)

    def _next_page(self):
        self._do_search(self.current_page + 1)

    # ── 유틸 ─────────────────────────────────
    def _set_loading(self, state: bool):
        self.loading = state
        if state:
            self.progress.start(10)
        else:
            self.progress.stop()

    def _clear_grid(self):
        for w in self.grid_frame.winfo_children():
            w.destroy()

    def _show_url(self, url: str):
        top = tk.Toplevel(self)
        top.title("이미지 URL")
        top.configure(bg=BG_DARK)
        top.geometry("620x100")
        tk.Label(top, text=url, font=("Segoe UI", 9),
                 bg=BG_DARK, fg=TEXT_MAIN, wraplength=600).pack(pady=10)
        tk.Button(top, text="클립보드 복사", font=FONT_BTN,
                  bg=ACCENT, fg="white", relief="flat",
                  command=lambda: (
                      self.clipboard_clear(),
                      self.clipboard_append(url),
                      top.destroy()
                  )).pack()

    def _on_close(self):
        self.scraper.quit()
        self.destroy()


# ─────────────────────────────────────────────
if __name__ == "__main__":
    app = App()
    app.mainloop()
"""
유튜브 쇼츠 이미지 텍스트 합성 프로그램
========================================
기능:
  - 이미지 불러오기 / 여러 이미지 일괄 처리
  - 텍스트 위치 자유 선택 (드래그 or 프리셋)
  - 폰트/크기/색상 변경
  - 그림자 / 외곽선 효과
  - 출력 크기 직접 입력
  - JPG/PNG 저장

요구사항:
  pip install pillow
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser
import threading, os, io, copy
from PIL import Image, ImageDraw, ImageFont, ImageTk

# ─────────────────────────────────────────────────────────
# 상수
# ─────────────────────────────────────────────────────────
BG       = "#1a1a2e"
BG2      = "#16213e"
CARD     = "#0f3460"
ACCENT   = "#e94560"
ACCENT2  = "#f5a623"
TXT      = "#eaeaea"
TXT2     = "#aaaaaa"
FN       = ("Segoe UI", 10)
FNB      = ("Segoe UI", 10, "bold")
FNT      = ("Segoe UI", 14, "bold")

PRESETS = {
    "상단 중앙":   (0.5, 0.08),
    "중앙":        (0.5, 0.50),
    "하단 중앙":   (0.5, 0.92),
    "상단 왼쪽":   (0.05, 0.08),
    "상단 오른쪽": (0.95, 0.08),
    "하단 왼쪽":   (0.05, 0.92),
    "하단 오른쪽": (0.95, 0.92),
}

# 출력 크기 프리셋별 기본 텍스트 위치
PRESET_POSITIONS = {
    "1080x1920": (0.5, 0.92),  # 쇼츠: 하단 중앙
    "1920x1080": (0.5, 0.08),  # FHD: 상단 중앙
    "1080x1080": (0.5, 0.50),  # 정사각: 중앙
}

# ─────────────────────────────────────────────────────────
# 폰트 탐색
# ─────────────────────────────────────────────────────────
def find_system_fonts():
    dirs = [
        "C:/Windows/Fonts",
        "/usr/share/fonts",
        "/Library/Fonts",
        os.path.expanduser("~/Library/Fonts"),
    ]
    found = {}
    exts  = (".ttf", ".otf", ".ttc")
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for f in files:
                if f.lower().endswith(exts):
                    name = os.path.splitext(f)[0]
                    found[name] = os.path.join(root, f)
    return found

# 한글 우선순위 폰트 목록 (Windows / Mac / Linux)
KOREAN_FONT_PRIORITY = [
    # Windows
    "malgun",        # 맑은 고딕
    "malgunbd",      # 맑은 고딕 Bold
    "gulim",         # 굴림
    "batang",        # 바탕
    "dotum",         # 돋움
    "NanumGothic",
    "NanumBarunGothic",
    "NanumMyeongjo",
    # Mac
    "AppleGothic",
    "AppleMyungjo",
    # Linux / 나눔 계열
    "NanumGothic",
    "NanumGothicBold",
    "NanumBarunGothic",
]

SYSTEM_FONTS = find_system_fonts()

def _find_korean_default():
    """시스템에 설치된 한글 폰트 중 우선순위 높은 것 반환"""
    lc = {k.lower(): k for k in SYSTEM_FONTS}
    for candidate in KOREAN_FONT_PRIORITY:
        if candidate.lower() in lc:
            return lc[candidate.lower()]
    # 폰트 이름에 'gothic' / 'gulim' / 'nanum' / 'korean' 포함 탐색
    for kw in ("nanum", "malgun", "gothic", "gulim", "batang", "dotum", "korean", "cjk"):
        for name in SYSTEM_FONTS:
            if kw in name.lower():
                return name
    return None

_KOREAN_DEFAULT = _find_korean_default()

# 한글 폰트를 목록 맨 위로
def _sorted_fonts():
    korean, others = [], []
    kw_list = ("nanum", "malgun", "gothic", "gulim", "batang", "dotum",
               "apple", "cjk", "korean", "noto")
    for name in sorted(SYSTEM_FONTS.keys()):
        if any(kw in name.lower() for kw in kw_list):
            korean.append(name)
        else:
            others.append(name)
    return korean + others

FONT_NAMES = _sorted_fonts() or ["(기본 폰트)"]

def load_pil_font(name: str, size: int):
    # 1순위: 선택된 폰트
    path = SYSTEM_FONTS.get(name)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    # 2순위: 한글 기본 폰트 자동 대체
    if _KOREAN_DEFAULT:
        try:
            return ImageFont.truetype(SYSTEM_FONTS[_KOREAN_DEFAULT], size)
        except Exception:
            pass
    return ImageFont.load_default()

# ─────────────────────────────────────────────────────────
# 렌더 엔진
# ─────────────────────────────────────────────────────────
def render_image(
    src_path: str,
    text: str,
    pos_rel: tuple,          # (rx, ry)  0~1 상대 좌표
    font_name: str,
    font_size: int,
    font_color: str,
    outline: bool,
    outline_color: str,
    outline_width: int,
    shadow: bool,
    shadow_color: str,
    shadow_offset: tuple,    # (dx, dy)
    align: str,              # left/center/right
    out_w: int,
    out_h: int,
    overlay_path: str | None = None,
    overlay_rel_pos: tuple = (0.5, 0.5),
    overlay_scale: float = 0.3,
    glow: bool = False,
    glow_color: str = "#ffffff",
    glow_width: int = 10,
    glow_strength: int = 50,
) -> Image.Image:
    img = Image.open(src_path).convert("RGBA")

    # 출력 크기로 리사이즈 (비율 유지 + 크롭)
    if out_w > 0 and out_h > 0:
        tw, th = out_w, out_h
        ir = img.width / img.height
        tr = tw / th
        if ir > tr:
            new_h = th
            new_w = int(new_h * ir)
        else:
            new_w = tw
            new_h = int(new_w / ir)
        img = img.resize((new_w, new_h), Image.LANCZOS)
        left = (new_w - tw) // 2
        top  = (new_h - th) // 2
        img  = img.crop((left, top, left + tw, top + th))
    else:
        tw, th = img.width, img.height

    layer = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    draw  = ImageDraw.Draw(layer)
    font  = load_pil_font(font_name, font_size)

    # 텍스트 bounding box
    bbox  = draw.textbbox((0, 0), text, font=font, align=align)
    tw_t  = bbox[2] - bbox[0]
    th_t  = bbox[3] - bbox[1]

    cx = int(pos_rel[0] * tw)
    cy = int(pos_rel[1] * th)

    # align 기준 x 보정
    if align == "center":
        x = cx - tw_t // 2
    elif align == "right":
        x = cx - tw_t
    else:
        x = cx
    y = cy - th_t // 2

    def hex2rgba(h, a=255):
        h = h.lstrip("#")
        r, g, b = int(h[0:2],16), int(h[2:4],16), int(h[4:6],16)
        return (r, g, b, a)

    # 글로우 효과
    if glow:
        gc = hex2rgba(glow_color, glow_strength)
        for i in range(glow_width, 0, -2):
            alpha = int(glow_strength * (i / glow_width) * 0.3)
            draw.text((x-i, y-i), text, font=font, fill=(*gc[:3], alpha), align=align)
            draw.text((x+i, y-i), text, font=font, fill=(*gc[:3], alpha), align=align)
            draw.text((x-i, y+i), text, font=font, fill=(*gc[:3], alpha), align=align)
            draw.text((x+i, y+i), text, font=font, fill=(*gc[:3], alpha), align=align)

    # 그림자
    if shadow:
        sx, sy = x + shadow_offset[0], y + shadow_offset[1]
        sc = hex2rgba(shadow_color, 180)
        draw.text((sx, sy), text, font=font, fill=sc, align=align)

    # 외곽선 (8방향 오프셋만 사용해 성능 최적화)
    if outline:
        oc = hex2rgba(outline_color)
        for i in range(1, outline_width + 1):
            for dx, dy in [(i,0),(-i,0),(0,i),(0,-i),(i,i),(i,-i),(-i,i),(-i,-i)]:
                draw.text((x+dx, y+dy), text, font=font, fill=oc, align=align)

    # 본문
    draw.text((x, y), text, font=font,
              fill=hex2rgba(font_color), align=align)

    img = Image.alpha_composite(img, layer)

    # 오버레이 이미지
    if overlay_path:
        try:
            ov_img = Image.open(overlay_path).convert("RGBA")
            # 크기 조절
            ov_w = int(tw * overlay_scale)
            ov_h = int(th * overlay_scale)
            ov_img = ov_img.resize((ov_w, ov_h), Image.LANCZOS)
            # 위치 계산
            ox = int(overlay_rel_pos[0] * tw - ov_w // 2)
            oy = int(overlay_rel_pos[1] * th - ov_h // 2)
            # 이미지 합성
            img.paste(ov_img, (ox, oy), ov_img)
        except Exception:
            pass

    return img.convert("RGB")

# ─────────────────────────────────────────────────────────
# 메인 GUI
# ─────────────────────────────────────────────────────────
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("쇼츠 텍스트 합성")
        self.geometry("1200x820")
        self.minsize(1000, 700)
        self.configure(bg=BG)
        # 전체 창으로 실행
        try:
            self.state("zoomed")       # Windows
        except Exception:
            try:
                self.attributes("-zoomed", True)  # Linux
            except Exception:
                self.attributes("-fullscreen", False)  # Mac fallback

        # 상태
        self.src_paths   = []      # 불러온 이미지 경로 목록
        self.cur_idx     = 0
        self.pil_preview = None
        self.tk_preview  = None
        self.drag_active = False
        self.drag_target = tk.StringVar(value="text")  # 드래그 대상: text/overlay

        # 추가 이미지
        self.overlay_path  = None      # 추가 이미지 경로
        self.overlay_img   = None      # PIL Image 오브젝트
        self.overlay_x     = tk.DoubleVar(value=0.5)
        self.overlay_y     = tk.DoubleVar(value=0.5)
        self.overlay_scale = tk.DoubleVar(value=0.3)

        # 텍스트 상대 위치 (0~1)
        self.rel_x = tk.DoubleVar(value=0.5)
        self.rel_y = tk.DoubleVar(value=0.1)
        # 텍스트 옵션
        self.text_var     = tk.StringVar(value="여기에 텍스트 입력")
        self.font_var     = tk.StringVar(value=_KOREAN_DEFAULT or FONT_NAMES[0])
        self.size_var     = tk.IntVar(value=72)
        self.color_var    = tk.StringVar(value="#ffffff")
        self.align_var    = tk.StringVar(value="center")
        self.outline_var  = tk.BooleanVar(value=True)
        self.ol_color_var = tk.StringVar(value="#000000")
        self.ol_width_var = tk.IntVar(value=3)
        self.shadow_var   = tk.BooleanVar(value=True)
        self.sh_color_var = tk.StringVar(value="#000000")
        self.sh_dx_var    = tk.IntVar(value=4)
        self.sh_dy_var    = tk.IntVar(value=4)

        # 글로우 효과
        self.glow_var     = tk.BooleanVar(value=False)
        self.glow_color   = tk.StringVar(value="#ffffff")
        self.glow_width   = tk.IntVar(value=10)
        self.glow_strength = tk.IntVar(value=50)

        # 출력 크기
        self.out_w_var = tk.IntVar(value=1080)
        self.out_h_var = tk.IntVar(value=1920)

        self._build_ui()
        self._bind_trace()

    # ── UI 구성 ──────────────────────────────
    def _build_ui(self):
        # 좌측 패널 (설정)
        left = tk.Frame(self, bg=BG2, width=340)
        left.pack(side="left", fill="y", padx=(10,0), pady=10)
        left.pack_propagate(False)

        # 탭 노트북
        style = ttk.Style()
        style.configure("Custom.TNotebook", background=BG2, tabposition="n")
        style.configure("Custom.TNotebook.Tab",
                        padding=[3, 2],
                        background=CARD,
                        foreground="#1a1a1a",
                        font=("Segoe UI", 8, "bold"))
        style.map("Custom.TNotebook.Tab",
                  background=[("selected", ACCENT), ("active", "#1a4080")],
                  foreground=[("selected", "#1a1a1a"), ("active", "#1a1a1a")])
        
        notebook = ttk.Notebook(left, style="Custom.TNotebook")
        notebook.pack(fill="both", expand=True, padx=5, pady=5)

        # ── 탭 1: 기본 ──────────────────────────────
        tab_basic = tk.Frame(notebook, bg=BG2)
        notebook.add(tab_basic, text="📁 기본")

        # 이미지 불러오기
        self._section(tab_basic, "이미지 불러오기")
        row = tk.Frame(tab_basic, bg=BG2)
        row.pack(fill="x", padx=10, pady=2)
        self._btn(row, "이미지 열기", self._open_images).pack(side="left", padx=(0,4))
        self._btn(row, "폴더 열기", self._open_folder).pack(side="left")

        self.img_listbox = tk.Listbox(
            tab_basic, bg=CARD, fg=TXT, font=("Segoe UI", 8),
            selectbackground=ACCENT, height=16, relief="flat",
            selectforeground="white"
        )
        self.img_listbox.pack(fill="x", padx=10, pady=(0,4))
        self.img_listbox.bind("<<ListboxSelect>>", self._on_list_select)

        # 출력 크기
        self._section(tab_basic, "출력 크기")
        sf = tk.Frame(tab_basic, bg=BG2)
        sf.pack(fill="x", padx=10, pady=2)
        tk.Label(sf, text="W", bg=BG2, fg=TXT, font=FN).pack(side="left")
        tk.Entry(sf, textvariable=self.out_w_var, width=6,
                 bg=CARD, fg=TXT, font=FN, relief="flat",
                 insertbackground=TXT).pack(side="left", padx=4)
        tk.Label(sf, text="H", bg=BG2, fg=TXT, font=FN).pack(side="left")
        tk.Entry(sf, textvariable=self.out_h_var, width=6,
                 bg=CARD, fg=TXT, font=FN, relief="flat",
                 insertbackground=TXT).pack(side="left", padx=4)
        presets_size = [("쇼츠\n1080×1920","1080x1920"),
                        ("FHD\n1920×1080","1920x1080"),
                        ("정사각\n1080×1080","1080x1080")]
        for lbl, wh in presets_size:
            w,h = wh.split("x")
            rx, ry = PRESET_POSITIONS[wh]
            tk.Button(tab_basic, text=lbl, font=("Segoe UI",8), bg=CARD, fg=TXT,
                      relief="flat", cursor="hand2",
                      activebackground=ACCENT, activeforeground="white",
                      command=lambda w=w,h=h,rx=rx,ry=ry:(
                          self.out_w_var.set(int(w)),
                          self.out_h_var.set(int(h)),
                          self.rel_x.set(rx),
                          self.rel_y.set(ry),
                          self._update_preview()
                      )).pack(side="left", padx=4, pady=2)

        # 저장 버튼
        self._section(tab_basic, "저장")
        self._btn(tab_basic, "현재 이미지 저장", self._save_one,
                  bg=ACCENT).pack(fill="x", padx=2, pady=(2,1), ipady=4)
        self._btn(tab_basic, "전체 일괄 저장", self._save_all,
                  bg="#27ae60").pack(fill="x", padx=2, pady=(0,4), ipady=4)

        # ── 탭 2: 텍스트 ─────────────────────────────
        tab_text = tk.Frame(notebook, bg=BG2)
        notebook.add(tab_text, text="✏️ 텍스트")

        self._section(tab_text, "텍스트 입력")
        self.text_entry = tk.Text(
            tab_text, height=3, bg=CARD, fg=TXT, font=("Segoe UI", 10),
            insertbackground=TXT, relief="flat", wrap="word"
        )
        self.text_entry.pack(fill="x", padx=10, pady=(0,2))
        self.text_entry.insert("1.0", self.text_var.get())
        self.text_entry.bind("<KeyRelease>", self._on_text_change)

        self._section(tab_text, "정렬")
        af = tk.Frame(tab_text, bg=BG2)
        af.pack(fill="x", padx=10, pady=(0,4))
        for val, lbl in [("left","왼쪽"), ("center","중앙"), ("right","오른쪽")]:
            tk.Radiobutton(
                af, text=lbl, variable=self.align_var, value=val,
                bg=BG2, fg=TXT, selectcolor=CARD, activebackground=BG2,
                font=("Segoe UI", 9), command=self._update_preview
            ).pack(side="left", padx=4)

        self._section(tab_text, "폰트")
        self._label(tab_text, "폰트")
        fc = ttk.Combobox(tab_text, textvariable=self.font_var,
                          values=FONT_NAMES, state="readonly", font=("Segoe UI",9))
        fc.pack(fill="x", padx=10, pady=(0,2))
        fc.bind("<<ComboboxSelected>>", lambda e: self._update_preview())

        self._label(tab_text, f"크기: {self.size_var.get()}px")
        self._size_lbl = self._label(tab_text, "")
        size_sl = tk.Scale(tab_text, from_=10, to=300, orient="horizontal",
                           variable=self.size_var, bg=BG2, fg=TXT,
                           troughcolor=CARD, activebackground=ACCENT,
                           highlightthickness=0, command=self._on_size_change)
        size_sl.pack(fill="x", padx=10)

        self._section(tab_text, "색상")
        cf = tk.Frame(tab_text, bg=BG2)
        cf.pack(fill="x", padx=10, pady=3)
        self.color_btn = tk.Button(
            cf, text="  ", bg=self.color_var.get(), width=3,
            relief="flat", cursor="hand2",
            command=self._pick_font_color)
        self.color_btn.pack(side="left")
        tk.Label(cf, text=" 글자 색상", bg=BG2, fg=TXT,
                 font=("Segoe UI",9)).pack(side="left")

        # ── 탭 3: 위치/오버레이 ──────────────────────
        tab_pos = tk.Frame(notebook, bg=BG2)
        notebook.add(tab_pos, text="📍 위치")

        self._section(tab_pos, "텍스트 위치")
        self._label(tab_pos, "프리셋")
        preset_items = list(PRESETS.items())
        for row_items in [preset_items[:4], preset_items[4:]]:
            pf = tk.Frame(tab_pos, bg=BG2)
            pf.pack(fill="x", padx=10, pady=1)
            for name, (rx, ry) in row_items:
                tk.Button(
                    pf, text=name, font=("Segoe UI", 8, "bold"),
                    bg=CARD, fg=TXT, relief="flat", cursor="hand2",
                    activebackground=ACCENT, activeforeground="white",
                    padx=4, pady=2,
                    command=lambda rx=rx, ry=ry: self._set_pos(rx, ry)
                ).pack(side="left", padx=2, pady=1)

        self._label(tab_pos, "X 위치 (좌←→우)")
        tk.Scale(tab_pos, from_=0.0, to=1.0, resolution=0.01, orient="horizontal",
                 variable=self.rel_x, bg=BG2, fg=TXT, troughcolor=CARD,
                 activebackground=ACCENT, highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)
        self._label(tab_pos, "Y 위치 (위↑↓아래)")
        tk.Scale(tab_pos, from_=0.0, to=1.0, resolution=0.01, orient="horizontal",
                 variable=self.rel_y, bg=BG2, fg=TXT, troughcolor=CARD,
                 activebackground=ACCENT, highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)

        tk.Label(tab_pos, text="💡 미리보기에서 드래그로 위치 조정 가능",
                 bg=BG2, fg=ACCENT2, font=("Segoe UI", 8)).pack(padx=10, pady=2)

        # 드래그 대상 선택
        df = tk.Frame(tab_pos, bg=BG2)
        df.pack(fill="x", padx=10, pady=2)
        tk.Label(df, text="🎯 드래그 대상: ", bg=BG2, fg=ACCENT2,
                 font=("Segoe UI", 8)).pack(side="left")
        tk.Radiobutton(
            df, text="텍스트", variable=self.drag_target, value="text",
            bg=BG2, fg=TXT, selectcolor=CARD, activebackground=BG2,
            font=("Segoe UI", 9), command=self._update_drag_hint
        ).pack(side="left", padx=(4,0))
        tk.Radiobutton(
            df, text="오버레이", variable=self.drag_target, value="overlay",
            bg=BG2, fg=TXT, selectcolor=CARD, activebackground=BG2,
            font=("Segoe UI", 9), command=self._update_drag_hint
        ).pack(side="left", padx=4)

        self._section(tab_pos, "오버레이 이미지")
        ov_row = tk.Frame(tab_pos, bg=BG2)
        ov_row.pack(fill="x", padx=10, pady=2)
        self.ov_btn = self._btn(ov_row, "이미지 선택", self._open_overlay)
        self.ov_btn.pack(side="left", padx=(0,4))
        self.ov_clear_btn = tk.Button(
            ov_row, text="✕ 초기화", font=("Segoe UI", 8), bg=CARD, fg=TXT,
            relief="flat", cursor="hand2", command=self._clear_overlay
        )
        self.ov_clear_btn.pack(side="left")

        self._label(tab_pos, "크기")
        ov_scale = tk.Scale(tab_pos, from_=0.05, to=1.0, resolution=0.05, orient="horizontal",
                            variable=self.overlay_scale, bg=BG2, fg=TXT,
                            troughcolor=CARD, activebackground=ACCENT,
                            highlightthickness=0,
                            command=lambda e: self._update_preview()
                            ).pack(fill="x", padx=10)

        self._label(tab_pos, "X 위치 (좌←→우)")
        tk.Scale(tab_pos, from_=0.0, to=1.0, resolution=0.01, orient="horizontal",
                 variable=self.overlay_x, bg=BG2, fg=TXT, troughcolor=CARD,
                 activebackground=ACCENT, highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)
        self._label(tab_pos, "Y 위치 (위↑↓아래)")
        tk.Scale(tab_pos, from_=0.0, to=1.0, resolution=0.01, orient="horizontal",
                 variable=self.overlay_y, bg=BG2, fg=TXT, troughcolor=CARD,
                 activebackground=ACCENT, highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)

        # ── 탭 4: 외곽선/그림자/글로우 ──────────────────────
        tab_effects = tk.Frame(notebook, bg=BG2)
        notebook.add(tab_effects, text="✨ 효과")

        self._section(tab_effects, "외곽선")
        tk.Checkbutton(tab_effects, text="외곽선 사용", variable=self.outline_var,
                       bg=BG2, fg=TXT, selectcolor=CARD,
                       activebackground=BG2, font=FN,
                       command=self._update_preview).pack(anchor="w", padx=10)
        cf2 = tk.Frame(tab_effects, bg=BG2)
        cf2.pack(fill="x", padx=10, pady=2)
        self.ol_color_btn = tk.Button(
            cf2, text="  ", bg=self.ol_color_var.get(), width=3,
            relief="flat", cursor="hand2", command=self._pick_ol_color)
        self.ol_color_btn.pack(side="left")
        tk.Label(cf2, text=" 외곽선 색상", bg=BG2, fg=TXT,
                 font=("Segoe UI", 9)).pack(side="left")
        self._label(tab_effects, "두께")
        tk.Scale(tab_effects, from_=1, to=15, orient="horizontal",
                 variable=self.ol_width_var, bg=BG2, fg=TXT,
                 troughcolor=CARD, activebackground=ACCENT,
                 highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)

        self._section(tab_effects, "그림자")
        tk.Checkbutton(tab_effects, text="그림자 사용", variable=self.shadow_var,
                       bg=BG2, fg=TXT, selectcolor=CARD,
                       activebackground=BG2, font=FN,
                       command=self._update_preview).pack(anchor="w", padx=10)
        cf3 = tk.Frame(tab_effects, bg=BG2)
        cf3.pack(fill="x", padx=10, pady=2)
        self.sh_color_btn = tk.Button(
            cf3, text="  ", bg=self.sh_color_var.get(), width=3,
            relief="flat", cursor="hand2", command=self._pick_sh_color)
        self.sh_color_btn.pack(side="left")
        tk.Label(cf3, text=" 그림자 색상", bg=BG2, fg=TXT,
                 font=("Segoe UI", 9)).pack(side="left")
        self._label(tab_effects, "X 오프셋")
        tk.Scale(tab_effects, from_=-30, to=30, orient="horizontal",
                 variable=self.sh_dx_var, bg=BG2, fg=TXT,
                 troughcolor=CARD, activebackground=ACCENT,
                 highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)
        self._label(tab_effects, "Y 오프셋")
        tk.Scale(tab_effects, from_=-30, to=30, orient="horizontal",
                 variable=self.sh_dy_var, bg=BG2, fg=TXT,
 troughcolor=CARD, activebackground=ACCENT,
                 highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)

        self._section(tab_effects, "글로우")
        tk.Checkbutton(tab_effects, text="글로우 효과 사용", variable=self.glow_var,
                       bg=BG2, fg=TXT, selectcolor=CARD,
                       activebackground=BG2, font=FN,
                       command=self._update_preview).pack(anchor="w", padx=10)
        
        cf4 = tk.Frame(tab_effects, bg=BG2)
        cf4.pack(fill="x", padx=10, pady=3)
        self.glow_color_btn = tk.Button(
            cf4, text="  ", bg=self.glow_color.get(), width=3,
            relief="flat", cursor="hand2", command=self._pick_glow_color)
        self.glow_color_btn.pack(side="left")
        tk.Label(cf4, text=" 글로우 색상", bg=BG2, fg=TXT,
                 font=("Segoe UI", 9)).pack(side="left")
        
        self._label(tab_effects, "크기")
        tk.Scale(tab_effects, from_=5, to=30, orient="horizontal",
                 variable=self.glow_width, bg=BG2, fg=TXT,
                 troughcolor=CARD, activebackground=ACCENT,
                 highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)
        
        self._label(tab_effects, "강도")
        tk.Scale(tab_effects, from_=10, to=100, orient="horizontal",
                 variable=self.glow_strength, bg=BG2, fg=TXT,
                 troughcolor=CARD, activebackground=ACCENT,
                 highlightthickness=0,
                 command=lambda e: self._update_preview()
                 ).pack(fill="x", padx=10)

        # ── 우측: 미리보기 ────────────────────────────
        right = tk.Frame(self, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=10, pady=10)

        tk.Label(right, text="미리보기", font=FNT,
                 bg=BG, fg=TXT).pack(anchor="w", padx=4)
        self.drag_hint_label = tk.Label(
            right, text="드래그로 텍스트 위치 이동 가능",
            font=("Segoe UI", 9), bg=BG, fg=TXT2
        )
        self.drag_hint_label.pack(anchor="w", padx=4)
        # 드래그 대상 변경 시 힌트 업데이트
        self.drag_target.trace_add("write", self._update_drag_hint)

        self.preview_canvas = tk.Canvas(
            right, bg="#111", highlightthickness=1,
            highlightbackground=CARD)
        self.preview_canvas.pack(fill="both", expand=True, pady=6)
        self.preview_canvas.bind("<Configure>", lambda e: self._update_preview())
        self.preview_canvas.bind("<ButtonPress-1>",   self._drag_start)
        self.preview_canvas.bind("<B1-Motion>",       self._drag_move)

        # 하단 상태바
        self.status_var = tk.StringVar(value="이미지를 불러오세요.")
        tk.Label(right, textvariable=self.status_var,
                 font=("Segoe UI", 9), bg=BG, fg=TXT2).pack(anchor="w", padx=4)
    def _section(self, parent, title):
        tk.Label(parent, text=title, font=("Segoe UI", 10, "bold"), bg=BG2,
                 fg=ACCENT2).pack(anchor="w", padx=10, pady=(6,1))
        tk.Frame(parent, bg=CARD, height=1).pack(fill="x", padx=10, pady=(0,2))

    def _label(self, parent, text):
        return tk.Label(parent, text=text, font=("Segoe UI", 9, "bold"),
                        bg=BG2, fg=TXT2).pack(anchor="w", padx=10, pady=(0,2))

    def _btn(self, parent, text, cmd, bg=CARD):
        return tk.Button(parent, text=text, font=("Segoe UI", 10, "bold"), bg=bg,
                         fg="white", relief="flat", cursor="hand2",
                         activebackground=ACCENT, activeforeground="white",
                         command=cmd, pady=4)
    # ── 트레이스/이벤트 ──────────────────────
    def _bind_trace(self):
        for v in (self.outline_var, self.shadow_var):
            pass  # checkbutton command로 처리

    def _on_text_change(self, _=None):
        self.text_var.set(self.text_entry.get("1.0", "end-1c"))
        self._update_preview()

    def _on_size_change(self, val):
        self._update_preview()

    def _set_pos(self, rx, ry):
        self.rel_x.set(rx)
        self.rel_y.set(ry)
        self._update_preview()

    # ── 파일 열기 ────────────────────────────
    def _open_images(self):
        paths = filedialog.askopenfilenames(
            filetypes=[("이미지", "*.jpg *.jpeg *.png *.bmp *.webp"),
                       ("모든 파일", "*.*")]
        )
        if paths:
            self._add_paths(list(paths))

    def _open_folder(self):
        folder = filedialog.askdirectory()
        if not folder:
            return
        exts = {".jpg",".jpeg",".png",".bmp",".webp"}
        paths = [
            os.path.join(folder, f)
            for f in sorted(os.listdir(folder))
            if os.path.splitext(f)[1].lower() in exts
        ]
        if paths:
            self._add_paths(paths)

    def _add_paths(self, paths):
        for p in paths:
            if p not in self.src_paths:
                self.src_paths.append(p)
                self.img_listbox.insert("end", os.path.basename(p))
        if self.src_paths:
            self.img_listbox.selection_clear(0, "end")
            self.img_listbox.selection_set(0)
            self.cur_idx = 0
            self._update_preview()
            self.status_var.set(f"{len(self.src_paths)}개 이미지 로드됨")

    def _on_list_select(self, _):
        sel = self.img_listbox.curselection()
        if sel:
            self.cur_idx = sel[0]
            self._update_preview()

    # ── 색상 선택 ────────────────────────────
    def _pick_font_color(self):
        c = colorchooser.askcolor(color=self.color_var.get())[1]
        if c:
            self.color_var.set(c)
            self.color_btn.configure(bg=c)
            self._update_preview()

    def _pick_ol_color(self):
        c = colorchooser.askcolor(color=self.ol_color_var.get())[1]
        if c:
            self.ol_color_var.set(c)
            self.ol_color_btn.configure(bg=c)
            self._update_preview()

    def _pick_sh_color(self):
        c = colorchooser.askcolor(color=self.sh_color_var.get())[1]
        if c:
            self.sh_color_var.set(c)
            self.sh_color_btn.configure(bg=c)
            self._update_preview()

    def _update_drag_hint(self, *_):
        target = self.drag_target.get()
        if target == "text":
            self.drag_hint_label.config(text="드래그로 텍스트 위치 이동 가능")
        elif target == "overlay" and self.overlay_path:
            self.drag_hint_label.config(text="드래그로 오버레이 위치 이동 가능")
        else:
            self.drag_hint_label.config(text="드래그로 텍스트 위치 이동 가능")

    # ── 드래그로 위치 이동 ───────────────────
    def _drag_start(self, e):
        self.drag_active = True

    def _drag_move(self, e):
        if not self.drag_active or not self.src_paths:
            return
        cw = self.preview_canvas.winfo_width()
        ch = self.preview_canvas.winfo_height()
        if cw < 10 or ch < 10:
            return
        rx = max(0.0, min(1.0, e.x / cw))
        ry = max(0.0, min(1.0, e.y / ch))
        
        # 드래그 대상에 따라 다른 변수 업데이트
        target = self.drag_target.get()
        if target == "text":
            self.rel_x.set(round(rx, 3))
            self.rel_y.set(round(ry, 3))
        elif target == "overlay" and self.overlay_path:
            self.overlay_x.set(round(rx, 3))
            self.overlay_y.set(round(ry, 3))
        
        self._update_preview()

    # ── 미리보기 업데이트 ────────────────────
    def _update_preview(self, *_):
        if not self.src_paths:
            return
        threading.Thread(target=self._render_preview, daemon=True).start()

    def _render_preview(self):
        try:
            path = self.src_paths[self.cur_idx]
            cw   = self.preview_canvas.winfo_width()  or 600
            ch   = self.preview_canvas.winfo_height() or 800
            img  = self._make_result(path, preview_size=(cw, ch))
            tk_img = ImageTk.PhotoImage(img)
            self.after(0, self._show_preview, tk_img)
        except Exception as ex:
            self.after(0, self.status_var.set, f"오류: {ex}")

    def _show_preview(self, tk_img):
        self.tk_preview = tk_img
        self.preview_canvas.delete("all")
        cw = self.preview_canvas.winfo_width()
        ch = self.preview_canvas.winfo_height()
        self.preview_canvas.create_image(cw//2, ch//2, image=tk_img, anchor="center")

    def _make_result(self, path: str, preview_size=None) -> Image.Image:
        ow = self.out_w_var.get()
        oh = self.out_h_var.get()

        img = render_image(
            src_path     = path,
            text         = self.text_var.get(),
            pos_rel      = (self.rel_x.get(), self.rel_y.get()),
            font_name    = self.font_var.get(),
            font_size    = self.size_var.get(),
            font_color   = self.color_var.get(),
            outline      = self.outline_var.get(),
            outline_color= self.ol_color_var.get(),
            outline_width= self.ol_width_var.get(),
            shadow       = self.shadow_var.get(),
            shadow_color = self.sh_color_var.get(),
            shadow_offset= (self.sh_dx_var.get(), self.sh_dy_var.get()),
            align        = self.align_var.get(),
            out_w        = ow,
            out_h        = oh,
            overlay_path = self.overlay_path,
            overlay_rel_pos = (self.overlay_x.get(), self.overlay_y.get()),
            overlay_scale = self.overlay_scale.get(),
            glow         = self.glow_var.get(),
            glow_color   = self.glow_color.get(),
            glow_width   = self.glow_width.get(),
            glow_strength = self.glow_strength.get(),
        )

        if preview_size:
            pw, ph = preview_size
            img_r = img.width / img.height
            box_r = pw / ph
            if img_r > box_r:
                nw = pw
                nh = int(pw / img_r)
            else:
                nh = ph
                nw = int(ph * img_r)
            img = img.resize((max(1,nw), max(1,nh)), Image.LANCZOS)
        return img

    # ── 저장 ─────────────────────────────────
    def _save_one(self):
        if not self.src_paths:
            messagebox.showwarning("알림", "이미지를 먼저 불러오세요.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".jpg",
            filetypes=[("JPEG","*.jpg"),("PNG","*.png")],
            initialfile="output.jpg"
        )
        if not path:
            return
        try:
            img = self._make_result(self.src_paths[self.cur_idx])
            img.save(path, quality=95)
            self.status_var.set(f"저장 완료: {os.path.basename(path)}")
            messagebox.showinfo("완료", f"저장됨:\n{path}")
        except Exception as ex:
            messagebox.showerror("오류", str(ex))

    def _pick_glow_color(self):
        c = colorchooser.askcolor(color=self.glow_color.get())[1]
        if c:
            self.glow_color.set(c)
            self.glow_color_btn.configure(bg=c)
            self._update_preview()

    def _save_all(self):
        if not self.src_paths:
            messagebox.showwarning("알림", "이미지를 먼저 불러오세요.")
            return
        folder = filedialog.askdirectory(title="저장 폴더 선택")
        if not folder:
            return
        fmt = "jpg"
        threading.Thread(
            target=self._batch_worker, args=(folder, fmt), daemon=True
        ).start()

    def _batch_worker(self, folder: str, fmt: str):
        ok, total = 0, len(self.src_paths)
        for i, path in enumerate(self.src_paths, 1):
            try:
                img   = self._make_result(path)
                base  = os.path.splitext(os.path.basename(path))[0]
                out   = os.path.join(folder, f"{base}_shorts.{fmt}")
                img.save(out, quality=95)
                ok += 1
            except Exception:
                pass
            self.after(0, self.status_var.set, f"일괄 저장 중… {i}/{total}")
        self.after(0, self.status_var.set, f"완료: {ok}/{total}개 저장")
        self.after(0, lambda: messagebox.showinfo(
            "완료", f"{ok}/{total}개 저장!\n{folder}"
        ))

    # ── 오버레이 이미지 관리 ───────────────────
    def _open_overlay(self):
        path = filedialog.askopenfilename(
            filetypes=[("이미지", "*.png *.jpg *.jpeg *.bmp *.webp"),
                       ("PNG 투명", "*.png"),
                       ("모든 파일", "*.*")]
        )
        if path:
            self.overlay_path = path
            self.drag_target.set("overlay")  # 오버레이 자동 선택
            self.status_var.set(f"오버레이: {os.path.basename(path)}")
            self._update_preview()

    def _clear_overlay(self):
        self.overlay_path = None
        self.overlay_img = None
        self.drag_target.set("text")  # 텍스트로 복귀
        self.status_var.set("오버레이 초기화됨")
        self._update_preview()

# ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    app = App()
    app.mainloop()
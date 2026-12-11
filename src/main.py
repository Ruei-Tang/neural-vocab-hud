import asyncio
import datetime
import hashlib
import os
import random
import shutil
import sqlite3
import traceback

try:
    import certifi
    os.environ["SSL_CERT_FILE"] = certifi.where()
    os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
except Exception:
    pass

import edge_tts
import flet as ft
import flet_audio as fta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.getenv("FLET_APP_STORAGE_DATA") or BASE_DIR
CACHE_DIR = os.getenv("FLET_APP_STORAGE_CACHE") or os.path.join(BASE_DIR, "audio_cache")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)

DB_PATH = os.path.join(DATA_DIR, "vocab_60.db")
BUNDLED_DB_PATH = os.path.join(BASE_DIR, "assets", "vocab_60.db")

VOICE_MAIN = "zh-CN-XiaoxiaoNeural"
SPEECH_RATE = "-20%"  # 80% 語速

# --- 科幻戰術 HUD 配色盤 (Sci-Fi Tactical Palette) ---
BG_VOID = "#070B14"        # 深空主背景
BG_PANEL = "#0D1526"       # 裝甲卡片面板
BG_CARD = "#111C33"        # 題目主顯示艙
BG_BTN = "#13213C"         # 戰術按鍵預設底色
BORDER_DIM = "#1E3A5F"     # 暗青邊框
CYAN_NEON = "#00F0FF"      # 霓虹青主強調色
AMBER_HUD = "#F59E0B"      # 戰術琥珀金（拼讀強化）
GREEN_OK = "#00E676"       # 驗證通過亮綠
GREEN_BG = "#062E22"       # 正解深綠底
RED_ALERT = "#FF1744"      # 錯誤警示紅
RED_BG = "#2D0A14"         # 誤選深紅底
TEXT_MAIN = "#E2E8F0"      # 冷白主文字
TEXT_DIM = "#7F9CF5"       # 戰術副標文字


class VocabDatabase:
    """管理題庫、錯誤加權、設定記憶與每日統計的 SQLite 資料庫"""

    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path
        self._ensure_bundled_db()
        self._init_db()

    def _ensure_bundled_db(self):
        if not os.path.exists(self.db_path) and os.path.exists(BUNDLED_DB_PATH):
            try:
                shutil.copy2(BUNDLED_DB_PATH, self.db_path)
            except Exception:
                pass

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS vocab (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    spelling TEXT NOT NULL,
                    zh_meaning TEXT NOT NULL,
                    en_sentence TEXT NOT NULL,
                    zh_sentence TEXT NOT NULL,
                    weight REAL DEFAULT 1.0,
                    wrong_count INTEGER DEFAULT 0,
                    UNIQUE(unit, word)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS daily_stats (
                    date_str TEXT PRIMARY KEY,
                    total INTEGER DEFAULT 0,
                    correct INTEGER DEFAULT 0
                )
            """)
            conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row[0] if row else default

    def set_setting(self, key: str, value: str):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
            conn.commit()

    def record_today_answer(self, is_correct: bool):
        today = datetime.date.today().isoformat()
        inc_ok = 1 if is_correct else 0
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO daily_stats (date_str, total, correct) VALUES (?, 1, ?) "
                "ON CONFLICT(date_str) DO UPDATE SET "
                "total = total + 1, correct = correct + ?",
                (today, inc_ok, inc_ok),
            )
            conn.commit()

    def get_today_stats(self):
        today = datetime.date.today().isoformat()
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT total, correct FROM daily_stats WHERE date_str = ?", (today,)
            ).fetchone()
            return (row[0], row[1]) if row else (0, 0)

    def load_sample_data_if_empty(self):
        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM vocab").fetchone()[0]
            if count > 0:
                return
            samples = [
                (1, "itinerary", "i t i n, e r, a r y", "行程表", "Please check my flight itinerary.", "請確認我的航班行程表。"),
                (1, "boarding", "b o a r d, i n g", "登機", "Boarding will begin at gate twelve.", "十二號登機門即將開始登機。"),
                (1, "customs", "c u s, t o m s", "海關", "We need to go through customs first.", "我們需要先通過海關檢查。"),
                (2, "luggage", "l u g, g a g e", "行李", "Where can I claim my checked luggage?", "請問我在哪裡領取託運行李？"),
                (2, "receipt", "r e, c e i p t", "收據", "Could you give me a printed receipt?", "可以給我一張紙本收據嗎？"),
                (2, "schedule", "s c h e d, u l e", "時刻表", "Our factory visit is ahead of schedule.", "我們的工廠參訪進度超前時刻表。"),
            ]
            conn.executemany("""
                INSERT OR IGNORE INTO vocab (unit, word, spelling, zh_meaning, en_sentence, zh_sentence)
                VALUES (?, ?, ?, ?, ?, ?)
            """, samples)
            conn.commit()

    def get_unit_bounds(self):
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT MIN(unit), MAX(unit), COUNT(*) FROM vocab").fetchone()
            return (row[0] or 1), (row[1] or 60), (row[2] or 0)

    def merge_external_db(self, src_db_path: str):
        """合併外部 .db 題庫至主資料庫，若單元編號重疊則自動接續在現有最大單元之後（如 61, 62...）"""
        with sqlite3.connect(src_db_path) as src_conn:
            tbl = src_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='vocab'"
            ).fetchone()
            if not tbl:
                raise ValueError("所選檔案不包含 vocab 資料表")

            src_rows = src_conn.execute(
                "SELECT unit, word, spelling, zh_meaning, en_sentence, zh_sentence "
                "FROM vocab WHERE word != '' AND zh_meaning != ''"
            ).fetchall()

        if not src_rows:
            return 0, 0, 0, 0

        with sqlite3.connect(self.db_path) as dst_conn:
            cur_max = dst_conn.execute("SELECT MAX(unit) FROM vocab").fetchone()[0] or 0
            src_min = min(r[0] for r in src_rows)
            offset = (cur_max - src_min + 1) if (cur_max > 0 and src_min <= cur_max) else 0

            added_words = 0
            mapped_units = set()
            for unit, word, spelling, zh_meaning, en_sentence, zh_sentence in src_rows:
                new_unit = int(unit) + offset
                cur = dst_conn.execute(
                    """
                    INSERT OR IGNORE INTO vocab
                        (unit, word, spelling, zh_meaning, en_sentence, zh_sentence)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (new_unit, word, spelling or "", zh_meaning, en_sentence or "", zh_sentence or ""),
                )
                if cur.rowcount > 0:
                    added_words += 1
                    mapped_units.add(new_unit)
            dst_conn.commit()

        if not mapped_units:
            return 0, 0, 0, 0
        return len(mapped_units), added_words, min(mapped_units), max(mapped_units)

    def get_words_in_range(self, start_unit, end_unit):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""
                SELECT * FROM vocab
                WHERE unit BETWEEN ? AND ?
                  AND word != '' AND zh_meaning != ''
            """, (start_unit, end_unit)).fetchall()
            return [dict(r) for r in rows]

    def get_all_words(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM vocab WHERE word != '' AND zh_meaning != ''").fetchall()
            return [dict(r) for r in rows]

    def get_weak_words(self, limit=100):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""
                SELECT * FROM vocab
                WHERE wrong_count > 0
                ORDER BY wrong_count DESC, weight DESC, unit ASC
                LIMIT ?
            """, (limit,)).fetchall()
            return [dict(r) for r in rows]

    def update_weight(self, vocab_id, is_correct):
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT weight, wrong_count FROM vocab WHERE id = ?", (vocab_id,)).fetchone()
            if not row:
                return 1.0
            cur_weight, wrong_cnt = row
            if is_correct:
                new_weight = max(1.0, round(cur_weight * 0.6, 2))
            else:
                new_weight = min(50.0, round(cur_weight * 2.5 + 2.0, 2))
                wrong_cnt += 1
            conn.execute(
                "UPDATE vocab SET weight = ?, wrong_count = ? WHERE id = ?",
                (new_weight, wrong_cnt, vocab_id),
            )
            conn.commit()
            return new_weight

    def reset_all_weights(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE vocab SET weight = 1.0, wrong_count = 0")
            conn.commit()


class SciFiVocabMobileApp:
    """Android 行動版科幻戰術 HUD 英語抽考終端"""

    def __init__(self, page: ft.Page):
        self.page = page
        self.page.title = "NEURAL VOCAB HUD // CORE"
        self.page.bgcolor = BG_VOID
        self.page.theme_mode = ft.ThemeMode.DARK
        self.page.padding = ft.Padding.all(0)
        self.page.scroll = ft.ScrollMode.AUTO

        self.db = VocabDatabase()
        self.db.load_sample_data_if_empty()

        self.short_term_queue = []
        self.last_word_id = None
        self.current_item = None
        self.current_direction = "EN_TO_ZH"
        self.answered_current = False
        self.current_options = []
        self.play_seq = 0
        self.feedback_seq = 0

        self.audio_player = fta.Audio(autoplay=True, volume=1.0)
        self.haptic = ft.HapticFeedback()
        self.page.services.append(self.audio_player)
        self.page.services.append(self.haptic)
        self.file_picker = ft.FilePicker()

        self._build_ui()
        self._load_saved_settings()
        self._refresh_db_status()
        self.next_question()

    def _load_saved_settings(self):
        min_u, max_u, _ = self.db.get_unit_bounds()
        saved_start = self.db.get_setting("start_unit", str(min_u))
        saved_end = self.db.get_setting("end_unit", str(max_u))
        saved_mode = self.db.get_setting("mode", "英中混合")
        saved_auto = self.db.get_setting("auto_play", "1")

        self.start_unit_tf.value = saved_start
        self.end_unit_tf.value = saved_end
        if saved_mode in ("英中混合", "英選中", "中選英", "純聽音選義"):
            self.mode_dd.value = saved_mode
        self.auto_play_sw.value = saved_auto == "1"

    def _save_settings(self):
        self.db.set_setting("start_unit", (self.start_unit_tf.value or "1").strip())
        self.db.set_setting("end_unit", (self.end_unit_tf.value or "60").strip())
        self.db.set_setting("mode", self.mode_dd.value or "英中混合")
        self.db.set_setting("auto_play", "1" if self.auto_play_sw.value else "0")

    def _set_audio_badge(self, msg: str, color: str):
        self.audio_status_txt.value = msg
        self.audio_status_txt.color = color
        self.page.update()

    async def _stop_audio(self):
        self.play_seq += 1
        try:
            await self.audio_player.release()
        except Exception:
            pass

    async def _play_text(self, text: str, voice: str = VOICE_MAIN, rate: str = SPEECH_RATE):
        if not text:
            return
        self.play_seq += 1
        my_seq = self.play_seq

        key = hashlib.md5(f"{voice}_{rate}_{text}".encode("utf-8")).hexdigest()
        filepath = os.path.join(CACHE_DIR, f"{key}.mp3")

        is_cached = os.path.exists(filepath) and os.path.getsize(filepath) > 0
        if not is_cached:
            self._set_audio_badge("[ AUDIO :: SYNTHESIZING... ]", AMBER_HUD)
            try:
                communicate = edge_tts.Communicate(text, voice, rate=rate)
                await communicate.save(filepath)
            except Exception as e:
                print(f"edge-tts error: {e}\n{traceback.format_exc()}")
                if my_seq == self.play_seq:
                    self._set_audio_badge("[ AUDIO :: OFFLINE / ERR ]", RED_ALERT)
                return

        if my_seq != self.play_seq:
            return

        if os.path.exists(filepath) and os.path.getsize(filepath) > 0:
            try:
                try:
                    await self.audio_player.release()
                except Exception:
                    pass
                self.audio_player.src = filepath
                self.audio_player.autoplay = True
                self.audio_player.update()
                try:
                    await self.audio_player.play()
                except Exception:
                    pass
                tag = "CACHE" if is_cached else "TTS OK"
                self._set_audio_badge(f"[ AUDIO :: {tag} ]", GREEN_OK)
            except Exception as e:
                print(f"audio play error: {e}\n{traceback.format_exc()}")
                self._set_audio_badge("[ AUDIO :: PLAY ERR ]", RED_ALERT)

    async def _flash_feedback(self, is_correct: bool):
        """心理學高對比短時視覺與觸覺反饋：答對翠綠大圈 0.65s / 答錯警示紅叉 0.85s"""
        self.feedback_seq += 1
        my_seq = self.feedback_seq

        try:
            if is_correct:
                await self.haptic.light_impact()
            else:
                await self.haptic.heavy_impact()
        except Exception:
            pass

        if is_correct:
            self.feedback_badge.bgcolor = "#D9062E22"
            self.feedback_badge.border = ft.Border.all(10, GREEN_OK)
            self.feedback_badge.shadow = ft.BoxShadow(
                spread_radius=4,
                blur_radius=26,
                color=GREEN_OK,
            )
            self.feedback_icon.visible = False
            duration = 0.65
        else:
            self.feedback_badge.bgcolor = "#D92D0A14"
            self.feedback_badge.border = ft.Border.all(6, RED_ALERT)
            self.feedback_badge.shadow = ft.BoxShadow(
                spread_radius=4,
                blur_radius=26,
                color=RED_ALERT,
            )
            self.feedback_icon.visible = True
            duration = 0.85

        self.feedback_overlay.opacity = 1.0
        self.page.update()

        await asyncio.sleep(duration)
        if my_seq == self.feedback_seq:
            self.feedback_overlay.opacity = 0.0
            self.page.update()

    def _build_ui(self):
        # 1. 頂部 HUD 狀態列
        self.audio_status_txt = ft.Text(
            "[ AUDIO :: READY ]",
            color=GREEN_OK,
            size=10,
            weight=ft.FontWeight.BOLD,
            font_family="monospace",
        )
        header_bar = ft.Container(
            bgcolor="#04070D",
            border=ft.Border.all(1, CYAN_NEON),
            border_radius=6,
            padding=ft.Padding.symmetric(horizontal=10, vertical=4),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text(
                        "◈ NEURAL VOCAB HUD",
                        color=CYAN_NEON,
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        font_family="monospace",
                    ),
                    self.audio_status_txt,
                ],
            ),
        )

        # 2. 兩行精簡控制艙（自動存檔＋離開鈕）
        self.start_unit_tf = ft.TextField(
            value="1",
            width=48,
            height=32,
            text_size=12,
            text_align=ft.TextAlign.CENTER,
            keyboard_type=ft.KeyboardType.NUMBER,
            color=CYAN_NEON,
            bgcolor=BG_CARD,
            border_color=BORDER_DIM,
            content_padding=ft.Padding.symmetric(horizontal=4, vertical=2),
            on_change=lambda _: self._save_settings(),
            on_submit=lambda _: self._on_unit_submit(),
        )
        self.end_unit_tf = ft.TextField(
            value="60",
            width=48,
            height=32,
            text_size=12,
            text_align=ft.TextAlign.CENTER,
            keyboard_type=ft.KeyboardType.NUMBER,
            color=CYAN_NEON,
            bgcolor=BG_CARD,
            border_color=BORDER_DIM,
            content_padding=ft.Padding.symmetric(horizontal=4, vertical=2),
            on_change=lambda _: self._save_settings(),
            on_submit=lambda _: self._on_unit_submit(),
        )
        self.mode_dd = ft.Dropdown(
            value="英中混合",
            expand=True,
            text_size=12,
            color=CYAN_NEON,
            bgcolor=BG_CARD,
            border_color=BORDER_DIM,
            content_padding=ft.Padding.symmetric(horizontal=8, vertical=2),
            options=[
                ft.dropdown.Option("英中混合"),
                ft.dropdown.Option("英選中"),
                ft.dropdown.Option("中選英"),
                ft.dropdown.Option("純聽音選義"),
            ],
            on_select=lambda _: self._on_mode_change(),
        )
        self.auto_play_sw = ft.Switch(
            label="自動播音",
            value=True,
            active_color=CYAN_NEON,
            label_text_style=ft.TextStyle(color=TEXT_MAIN, size=11),
            on_change=lambda _: self._save_settings(),
        )

        self.reset_confirm_row = ft.Row(
            visible=False,
            alignment=ft.MainAxisAlignment.END,
            spacing=6,
            controls=[
                ft.Text("確定重置權重？", color=AMBER_HUD, size=11),
                ft.Button(
                    content="確定",
                    bgcolor=RED_ALERT,
                    color="#FFFFFF",
                    height=30,
                    on_click=self._confirm_reset_weights,
                ),
                ft.Button(
                    content="取消",
                    bgcolor=BG_BTN,
                    color=TEXT_MAIN,
                    height=30,
                    on_click=self._cancel_reset_weights,
                ),
            ],
        )

        ctrl_panel = ft.Container(
            bgcolor=BG_PANEL,
            border=ft.Border.all(1, BORDER_DIM),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
            content=ft.Column(
                spacing=5,
                controls=[
                    ft.Row(
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Text("單元", color=TEXT_DIM, size=11, weight=ft.FontWeight.BOLD),
                            self.start_unit_tf,
                            ft.Text("➔", color=CYAN_NEON, size=12),
                            self.end_unit_tf,
                            self.mode_dd,
                        ],
                    ),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            self.auto_play_sw,
                            ft.Row(
                                spacing=5,
                                controls=[
                                    ft.Button(
                                        content="📊 弱點",
                                        bgcolor="#1E3A5F",
                                        color=CYAN_NEON,
                                        height=30,
                                        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=0)),
                                        on_click=self._open_weak_view,
                                    ),
                                    ft.Button(
                                        content="↺ 重置",
                                        bgcolor=BG_BTN,
                                        color=TEXT_MAIN,
                                        height=30,
                                        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=0)),
                                        on_click=self._ask_reset_weights,
                                    ),
                                    ft.Button(
                                        content="⏻",
                                        bgcolor="#3B0D18",
                                        color="#FF5252",
                                        height=30,
                                        width=38,
                                        style=ft.ButtonStyle(padding=ft.Padding.all(0)),
                                        on_click=self._exit_app,
                                    ),
                                ],
                            ),
                        ],
                    ),
                    self.reset_confirm_row,
                ],
            ),
        )

        # 3. 遙測數據列（含今日刷題進度）
        self.db_status_txt = ft.Text("", color=TEXT_DIM, size=10, font_family="monospace")
        self.weight_txt = ft.Text("", color=AMBER_HUD, size=10, weight=ft.FontWeight.BOLD, font_family="monospace")
        telemetry_row = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            controls=[self.db_status_txt, self.weight_txt],
        )

        # 4. 主題目顯示艙
        self.unit_tag_txt = ft.Text(
            "[ UNIT 01 ]",
            color=CYAN_NEON,
            size=10,
            weight=ft.FontWeight.BOLD,
            font_family="monospace",
        )
        self.dir_tag_txt = ft.Text(
            "EN ➔ ZH",
            color=AMBER_HUD,
            size=10,
            weight=ft.FontWeight.BOLD,
            font_family="monospace",
        )
        self.question_txt = ft.Text(
            "INITIALIZING...",
            color="#FFFFFF",
            size=26,
            weight=ft.FontWeight.BOLD,
            text_align=ft.TextAlign.CENTER,
        )

        q_card = ft.Container(
            bgcolor=BG_CARD,
            border=ft.Border.all(1, CYAN_NEON),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=12, vertical=7),
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=5,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Container(
                                bgcolor="#0B253A",
                                border_radius=4,
                                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                content=self.unit_tag_txt,
                            ),
                            self.dir_tag_txt,
                        ],
                    ),
                    ft.Container(
                        padding=ft.Padding.symmetric(vertical=3),
                        alignment=ft.Alignment.CENTER,
                        content=self.question_txt,
                    ),
                    ft.Row(
                        spacing=6,
                        controls=[
                            ft.Button(
                                content="🔊 單字",
                                bgcolor="#0F766E",
                                color="#FFFFFF",
                                expand=True,
                                height=34,
                                style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=4, vertical=0)),
                                on_click=self._on_play_word_click,
                            ),
                            ft.Button(
                                content="🗣️ 例句",
                                bgcolor="#1D4ED8",
                                color="#FFFFFF",
                                expand=True,
                                height=34,
                                style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=4, vertical=0)),
                                on_click=self._on_play_sentence_click,
                            ),
                            ft.Button(
                                content="下一題 ▶",
                                bgcolor=CYAN_NEON,
                                color="#04070D",
                                expand=True,
                                height=34,
                                style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=4, vertical=0)),
                                on_click=lambda _: self.next_question(),
                            ),
                        ],
                    ),
                ],
            ),
        )

        # 上半部堆疊區：控制區 + 遙測列 + 題目卡，上方覆蓋大圈／大叉即時回饋浮層
        self.feedback_icon = ft.Icon(
            ft.Icons.CLOSE_ROUNDED,
            size=108,
            color=RED_ALERT,
            visible=False,
        )
        self.feedback_badge = ft.Container(
            width=148,
            height=148,
            border_radius=74,
            alignment=ft.Alignment.CENTER,
            bgcolor="#D9062E22",
            border=ft.Border.all(10, GREEN_OK),
            content=self.feedback_icon,
        )
        self.feedback_overlay = ft.Container(
            left=0,
            right=0,
            top=0,
            bottom=0,
            alignment=ft.Alignment.CENTER,
            opacity=0.0,
            animate_opacity=180,
            ignore_interactions=True,
            content=self.feedback_badge,
        )

        upper_stack = ft.Stack(
            controls=[
                ft.Column(
                    spacing=5,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    controls=[ctrl_panel, telemetry_row, q_card],
                ),
                self.feedback_overlay,
            ]
        )

        # 5. 四維戰術選項區（橫向撐滿）
        self.option_texts = []
        self.option_containers = []
        for idx in range(4):
            lbl = ft.Text(
                "",
                color=TEXT_MAIN,
                size=15,
                weight=ft.FontWeight.BOLD,
            )
            box = ft.Container(
                bgcolor=BG_BTN,
                border=ft.Border.all(1, BORDER_DIM),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                alignment=ft.Alignment.CENTER_LEFT,
                ink=True,
                on_click=lambda _, i=idx: self.page.run_task(self._on_select_option, i),
                content=lbl,
            )
            self.option_texts.append(lbl)
            self.option_containers.append(box)

        opts_col = ft.Column(
            spacing=5,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            controls=self.option_containers,
        )

        # 6. 戰術解析與拼讀強化終端（放大字體＋分色分層）
        self.feedback_title_txt = ft.Text(
            "▶ AWAITING INPUT // 點擊上方選項作答",
            color=TEXT_DIM,
            size=14,
            weight=ft.FontWeight.BOLD,
        )
        self.detail_word_txt = ft.Text(
            "",
            color=AMBER_HUD,
            size=16,
            weight=ft.FontWeight.BOLD,
            visible=False,
        )
        self.detail_en_txt = ft.Text(
            "",
            color="#FFFFFF",
            size=15,
            weight=ft.FontWeight.W_500,
            visible=False,
        )
        self.detail_zh_txt = ft.Text(
            "",
            color=TEXT_MAIN,
            size=15,
            weight=ft.FontWeight.W_500,
            visible=False,
        )
        fb_panel = ft.Container(
            bgcolor=BG_PANEL,
            border=ft.Border.all(1, BORDER_DIM),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            alignment=ft.Alignment.CENTER_LEFT,
            content=ft.Column(
                spacing=4,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                controls=[
                    self.feedback_title_txt,
                    self.detail_word_txt,
                    self.detail_en_txt,
                    self.detail_zh_txt,
                ],
            ),
        )

        self.quiz_view = ft.Column(
            spacing=5,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            controls=[
                header_bar,
                upper_stack,
                opts_col,
                fb_panel,
            ],
        )

        # 7. 弱點排行榜與題庫擴充畫面
        self.db_manage_info_txt = ft.Text("", color=TEXT_MAIN, size=12)
        self.import_status_txt = ft.Text("", color=GREEN_OK, size=12, visible=False)
        self.weak_list_col = ft.Column(
            spacing=6,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            controls=[],
        )
        self.weak_view = ft.Column(
            visible=False,
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            controls=[
                ft.Container(
                    bgcolor="#04070D",
                    border=ft.Border.all(1, AMBER_HUD),
                    border_radius=6,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text(
                                "📊 弱點排行 & 題庫擴充",
                                color=AMBER_HUD,
                                size=13,
                                weight=ft.FontWeight.BOLD,
                            ),
                            ft.Button(
                                content="✕ 返回測驗",
                                bgcolor=BG_BTN,
                                color=CYAN_NEON,
                                height=32,
                                style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=10, vertical=0)),
                                on_click=self._close_weak_view,
                            ),
                        ],
                    ),
                ),
                ft.Container(
                    bgcolor=BG_CARD,
                    border=ft.Border.all(1, CYAN_NEON),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                    content=ft.Column(
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        controls=[
                            self.db_manage_info_txt,
                            ft.Button(
                                content="📥 匯入 .db 擴充題庫（自動接續單元編號）",
                                bgcolor="#0E7490",
                                color="#FFFFFF",
                                height=36,
                                on_click=self._on_import_db,
                            ),
                            self.import_status_txt,
                        ],
                    ),
                ),
                self.weak_list_col,
            ],
        )

        self.page.add(
            ft.SafeArea(
                content=ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    content=ft.Column(
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        controls=[self.quiz_view, self.weak_view],
                    ),
                )
            )
        )

    def _on_unit_submit(self):
        self._save_settings()
        self.next_question()

    def _on_mode_change(self):
        self._save_settings()
        self.next_question()

    async def _exit_app(self, _):
        self._save_settings()
        await self._stop_audio()
        os._exit(0)

    async def _on_import_db(self, _):
        files = await self.file_picker.pick_files(
            allow_multiple=False,
            allowed_extensions=["db", "sqlite", "sqlite3"],
            dialog_title="請選擇要合併擴充的 .db 題庫檔",
        )
        if not files:
            return
        src_path = getattr(files[0], "path", None)
        if not src_path or not os.path.exists(src_path):
            self.import_status_txt.value = "✖ 無法存取所選檔案路徑"
            self.import_status_txt.color = RED_ALERT
            self.import_status_txt.visible = True
            self.page.update()
            return

        try:
            units, words, u_min, u_max = self.db.merge_external_db(src_path)
            if words == 0:
                self.import_status_txt.value = "ℹ 未新增任何單字（檔案內容為空或皆已存在）"
                self.import_status_txt.color = AMBER_HUD
            else:
                self.import_status_txt.value = (
                    f"✔ 成功擴充 {units} 個單元（Unit {u_min}~{u_max}），共新增 {words} 字！"
                )
                self.import_status_txt.color = GREEN_OK
                self.end_unit_tf.value = str(u_max)
                self._save_settings()
            self.import_status_txt.visible = True
            self._refresh_db_status()
            min_u, max_u, total = self.db.get_unit_bounds()
            self.db_manage_info_txt.value = f"目前題庫：Unit {min_u:02d} ~ {max_u:02d}（共 {total} 字）"
            self.page.update()
        except Exception as e:
            self.import_status_txt.value = f"✖ 匯入失敗：{e}"
            self.import_status_txt.color = RED_ALERT
            self.import_status_txt.visible = True
            self.page.update()

    def _open_weak_view(self, _):
        min_u, max_u, total = self.db.get_unit_bounds()
        self.db_manage_info_txt.value = f"目前題庫：Unit {min_u:02d} ~ {max_u:02d}（共 {total} 字）"
        self.import_status_txt.visible = False

        weak_words = self.db.get_weak_words(limit=100)
        self.weak_list_col.controls.clear()

        if not weak_words:
            self.weak_list_col.controls.append(
                ft.Container(
                    bgcolor=BG_PANEL,
                    border=ft.Border.all(1, BORDER_DIM),
                    border_radius=8,
                    padding=ft.Padding.all(16),
                    content=ft.Text(
                        "目前尚無答錯紀錄，繼續保持！",
                        color=GREEN_OK,
                        size=14,
                        text_align=ft.TextAlign.CENTER,
                    ),
                )
            )
        else:
            for item in weak_words:
                word_str = item["word"]
                self.weak_list_col.controls.append(
                    ft.Container(
                        bgcolor=BG_PANEL,
                        border=ft.Border.all(1, BORDER_DIM),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Column(
                                    spacing=2,
                                    expand=True,
                                    controls=[
                                        ft.Text(
                                            f"[U{item['unit']:02d}] {word_str}  —  {item['zh_meaning']}",
                                            color=TEXT_MAIN,
                                            size=14,
                                            weight=ft.FontWeight.BOLD,
                                        ),
                                        ft.Text(
                                            f"錯誤 {item['wrong_count']} 次  ·  權重 {item['weight']:.1f}x",
                                            color=RED_ALERT if item["weight"] >= 4.0 else AMBER_HUD,
                                            size=11,
                                        ),
                                    ],
                                ),
                                ft.Button(
                                    content="🔊",
                                    bgcolor="#0F766E",
                                    color="#FFFFFF",
                                    height=34,
                                    width=48,
                                    style=ft.ButtonStyle(padding=ft.Padding.all(0)),
                                    on_click=lambda _, w=word_str: self.page.run_task(self._play_text, w),
                                ),
                            ],
                        ),
                    )
                )

        self.quiz_view.visible = False
        self.weak_view.visible = True
        self.page.update()

    def _close_weak_view(self, _):
        self.weak_view.visible = False
        self.quiz_view.visible = True
        self.page.update()

    def _get_unit_range(self):
        min_u, max_u, _ = self.db.get_unit_bounds()
        try:
            s = int(self.start_unit_tf.value or min_u)
        except ValueError:
            s = min_u
        try:
            e = int(self.end_unit_tf.value or max_u)
        except ValueError:
            e = max_u
        s = max(min_u, min(max_u, s))
        e = max(min_u, min(max_u, e))
        return min(s, e), max(s, e)

    def _refresh_db_status(self):
        min_u, max_u, total = self.db.get_unit_bounds()
        today_total, today_ok = self.db.get_today_stats()
        if today_total > 0:
            acc = round(today_ok * 100 / today_total)
            today_str = f" · 今日 {today_total}題 ({acc}%)"
        else:
            today_str = " · 今日 0題"
        self.db_status_txt.value = f"DB // {total}字 (U{min_u}~{max_u}){today_str}"
        self.page.update()

    def _ask_reset_weights(self, _):
        self.reset_confirm_row.visible = True
        self.page.update()

    def _cancel_reset_weights(self, _):
        self.reset_confirm_row.visible = False
        self.page.update()

    def _confirm_reset_weights(self, _):
        self.db.reset_all_weights()
        self.short_term_queue.clear()
        self.reset_confirm_row.visible = False
        self.next_question()

    def _pick_next_item(self, pool):
        due_item = None
        remaining_queue = []
        for item, countdown in self.short_term_queue:
            if countdown <= 1 and due_item is None:
                due_item = item
            else:
                remaining_queue.append((item, countdown - 1))
        self.short_term_queue = remaining_queue

        if due_item is not None:
            fresh = [x for x in pool if x["id"] == due_item["id"]]
            if fresh:
                return fresh[0], True

        candidates = [x for x in pool if x["id"] != self.last_word_id] or pool
        weights = [x["weight"] for x in candidates]
        chosen = random.choices(candidates, weights=weights, k=1)[0]
        return chosen, False

    def next_question(self):
        self.page.run_task(self._stop_audio)

        s_unit, e_unit = self._get_unit_range()
        pool = self.db.get_words_in_range(s_unit, e_unit)

        if not pool:
            self.question_txt.value = "範圍內無資料"
            self.question_txt.size = 20
            self.question_txt.color = RED_ALERT
            self.feedback_title_txt.value = f"✖ Unit {s_unit}~{e_unit} 目前無單字，請調整範圍。"
            self.feedback_title_txt.color = RED_ALERT
            self.page.update()
            return

        self.answered_current = False
        self.current_item, is_retry = self._pick_next_item(pool)
        self.last_word_id = self.current_item["id"]

        mode = self.mode_dd.value or "英中混合"
        if mode == "英選中":
            self.current_direction = "EN_TO_ZH"
        elif mode == "中選英":
            self.current_direction = "ZH_TO_EN"
        elif mode == "純聽音選義":
            self.current_direction = "AUDIO_TO_ZH"
        else:
            self.current_direction = random.choice(["EN_TO_ZH", "ZH_TO_EN"])

        retry_tag = " // 🔁 重測" if is_retry else ""
        self.unit_tag_txt.value = f"[ UNIT {self.current_item['unit']:02d}{retry_tag} ]"

        w_val = self.current_item["weight"]
        self.weight_txt.value = f"W: {w_val:.1f}x (錯 {self.current_item['wrong_count']} 次)"
        self.weight_txt.color = RED_ALERT if w_val >= 4.0 else AMBER_HUD

        if self.current_direction == "EN_TO_ZH":
            self.dir_tag_txt.value = "EN ➔ ZH (英選中)"
            self.question_txt.value = self.current_item["word"]
            self.question_txt.size = 26
            self.question_txt.color = CYAN_NEON
        elif self.current_direction == "ZH_TO_EN":
            self.dir_tag_txt.value = "ZH ➔ EN (中選英)"
            self.question_txt.value = self.current_item["zh_meaning"]
            self.question_txt.size = 22
            self.question_txt.color = "#FFFFFF"
        else:
            self.dir_tag_txt.value = "AUDIO ➔ ZH (純聽音)"
            self.question_txt.value = "🎧 聆聽語音選出中文"
            self.question_txt.size = 18
            self.question_txt.color = AMBER_HUD

        distractor_pool = [
            x for x in pool
            if x["id"] != self.current_item["id"]
            and x["word"].lower() != self.current_item["word"].lower()
            and x["zh_meaning"] != self.current_item["zh_meaning"]
        ]
        if len(distractor_pool) < 3:
            all_words = self.db.get_all_words()
            distractor_pool = [
                x for x in all_words
                if x["id"] != self.current_item["id"]
                and x["word"].lower() != self.current_item["word"].lower()
                and x["zh_meaning"] != self.current_item["zh_meaning"]
            ]

        distractors = random.sample(distractor_pool, min(3, len(distractor_pool)))
        options = [self.current_item] + distractors
        random.shuffle(options)
        self.current_options = options

        labels = ["A", "B", "C", "D"]
        for i in range(4):
            if i < len(options):
                opt = options[i]
                disp_text = (
                    opt["zh_meaning"]
                    if self.current_direction in ("EN_TO_ZH", "AUDIO_TO_ZH")
                    else opt["word"]
                )
                self.option_texts[i].value = f"[{labels[i]}]  {disp_text}"
                self.option_texts[i].color = TEXT_MAIN
                self.option_containers[i].bgcolor = BG_BTN
                self.option_containers[i].border = ft.Border.all(1, BORDER_DIM)
                self.option_containers[i].visible = True
            else:
                self.option_containers[i].visible = False

        self.feedback_title_txt.value = "▶ AWAITING INPUT // 點擊上方選項作答"
        self.feedback_title_txt.color = TEXT_DIM
        self.detail_word_txt.visible = False
        self.detail_en_txt.visible = False
        self.detail_zh_txt.visible = False
        self.page.update()

        if self.auto_play_sw.value:
            if self.current_direction in ("EN_TO_ZH", "AUDIO_TO_ZH"):
                self.page.run_task(self._play_text, self.current_item["word"])
            else:
                self.page.run_task(self._play_text, self.current_item["zh_meaning"])

    async def _on_select_option(self, idx: int):
        if self.answered_current or idx >= len(self.current_options):
            return
        self.answered_current = True

        chosen = self.current_options[idx]
        is_correct = chosen["id"] == self.current_item["id"]

        new_weight = self.db.update_weight(self.current_item["id"], is_correct)
        self.db.record_today_answer(is_correct)
        if not is_correct:
            delay = random.randint(2, 4)
            self.short_term_queue.append((self.current_item, delay))

        self.page.run_task(self._flash_feedback, is_correct)

        for i, opt in enumerate(self.current_options):
            if opt["id"] == self.current_item["id"]:
                self.option_containers[i].bgcolor = GREEN_BG
                self.option_containers[i].border = ft.Border.all(1, GREEN_OK)
                self.option_texts[i].color = GREEN_OK
            elif i == idx and not is_correct:
                self.option_containers[i].bgcolor = RED_BG
                self.option_containers[i].border = ft.Border.all(1, RED_ALERT)
                self.option_texts[i].color = RED_ALERT

        if is_correct:
            self.feedback_title_txt.value = f"✔ VERIFIED // 正解！權重 {new_weight:.1f}x"
            self.feedback_title_txt.color = GREEN_OK
        else:
            self.feedback_title_txt.value = f"✖ MISMATCH // 誤選！權重 {new_weight:.1f}x（2～4題內重測）"
            self.feedback_title_txt.color = RED_ALERT

        clean_spell = self.current_item["spelling"].strip("[] ")
        self.detail_word_txt.value = f"{self.current_item['word']}  [ {clean_spell} ]  ➔  {self.current_item['zh_meaning']}"
        self.detail_en_txt.value = f"EN: {self.current_item['en_sentence']}"
        self.detail_zh_txt.value = f"ZH: {self.current_item['zh_sentence']}"
        self.detail_word_txt.visible = True
        self.detail_en_txt.visible = True
        self.detail_zh_txt.visible = True

        self.weight_txt.value = f"W: {new_weight:.1f}x"
        self.weight_txt.color = RED_ALERT if new_weight >= 4.0 else AMBER_HUD
        self._refresh_db_status()

        if self.auto_play_sw.value:
            combo_text = (
                f"{self.current_item['word']}。 "
                f"{clean_spell}。 "
                f"{self.current_item['en_sentence']}。 "
                f"{self.current_item['zh_sentence']}"
            )
            await self._play_text(combo_text)

    async def _on_play_word_click(self, _):
        if self.current_item:
            await self._play_text(self.current_item["word"])

    async def _on_play_sentence_click(self, _):
        if self.current_item:
            await self._play_text(self.current_item["en_sentence"])


def main(page: ft.Page):
    SciFiVocabMobileApp(page)


if __name__ == "__main__":
    ft.run(main)

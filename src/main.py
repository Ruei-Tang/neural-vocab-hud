import os
import hashlib
import random
import re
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
    """管理 60 單元純淨化題庫與錯誤加權記憶的 SQLite 資料庫"""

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
            conn.commit()

    def import_txt_files(self, file_paths):
        """批次解析選擇的「科學記憶 7 行小寫版」TXT 檔案並寫入/更新題庫"""
        if not file_paths:
            return 0, 0

        imported_units = 0
        imported_words = 0

        with sqlite3.connect(self.db_path) as conn:
            for idx, filepath in enumerate(sorted(file_paths), start=1):
                if not filepath or not os.path.exists(filepath):
                    continue
                filename = os.path.basename(filepath)
                match = re.search(r"(\d+)", filename)
                unit_num = int(match.group(1)) if match else idx

                words_data = self._parse_7line_file(filepath, unit_num)
                if words_data:
                    imported_units += 1
                    for item in words_data:
                        conn.execute("""
                            INSERT INTO vocab (unit, word, spelling, zh_meaning, en_sentence, zh_sentence)
                            VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(unit, word) DO UPDATE SET
                                spelling=excluded.spelling,
                                zh_meaning=excluded.zh_meaning,
                                en_sentence=excluded.en_sentence,
                                zh_sentence=excluded.zh_sentence
                        """, (
                            item["unit"],
                            item["word"],
                            item["spelling"],
                            item["zh_meaning"],
                            item["en_sentence"],
                            item["zh_sentence"],
                        ))
                        imported_words += 1
            conn.commit()
        return imported_units, imported_words

    def _clean_line1_zh_en(self, line1):
        zh_match = re.match(r"^([^\x00-\x7F]+)", line1.strip())
        if not zh_match:
            return "", ""

        zh_raw = zh_match.group(1)
        zh_meaning = re.sub(r"[。、，,：:；;！!？?\s]+$", "", zh_raw).strip()
        zh_meaning = re.sub(r"[a-zA-Z]", "", zh_meaning).strip()

        en_raw = line1[zh_match.end():].strip()
        en_raw = re.sub(r"^[\s。、，,：:；;.]+", "", en_raw)
        en_parts = [p.strip() for p in re.split(r"[.。、,，;；]+", en_raw) if p.strip()]
        if not en_parts:
            return zh_meaning, ""

        word = re.sub(r"[^\x00-\x7F]", "", en_parts[0]).strip()
        return zh_meaning, word

    def _clean_line2_spelling(self, line2, word):
        parts = [p.strip() for p in re.split(r"[.。、；;]+", line2) if p.strip()]
        if len(parts) >= 2:
            if parts[-1].lower().replace(" ", "") == word.lower().replace(" ", ""):
                spelling = " ".join(parts[:-1]).strip()
            else:
                spelling = parts[0]
        else:
            comma_parts = [p.strip() for p in line2.split(",") if p.strip()]
            if len(comma_parts) > 1 and comma_parts[-1].lower() == word.lower():
                spelling = ", ".join(comma_parts[:-1]).strip()
            else:
                spelling = line2.strip()

        spelling = re.sub(r"[^\x00-\x7F]", "", spelling).strip(" .、,，[]")
        return spelling.lower()

    def _parse_7line_file(self, filepath, unit_num):
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            raw_lines = [line.strip() for line in f if line.strip()]

        results = []
        i = 0
        n = len(raw_lines)

        while i + 6 < n:
            line1 = raw_lines[i]

            if any(k in line1 for k in ["總複習", "亂序", "搶答測驗", "Review", "Quiz"]):
                break

            has_zh = bool(re.search(r"[\u4e00-\u9fff]", line1))
            has_en = bool(re.search(r"[a-zA-Z]", line1))
            if not (has_zh and has_en):
                i += 1
                continue

            zh_meaning, word = self._clean_line1_zh_en(line1)
            if not zh_meaning or not word:
                i += 1
                continue

            line2 = raw_lines[i + 1]
            line4 = raw_lines[i + 3]
            line5 = raw_lines[i + 4]
            spelling = self._clean_line2_spelling(line2, word)

            results.append({
                "unit": unit_num,
                "word": word,
                "spelling": spelling,
                "zh_meaning": zh_meaning,
                "en_sentence": line4,
                "zh_sentence": line5,
            })
            i += 7

        return results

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
        self.page.title = "NEURAL VOCAB HUD // CORE-60"
        self.page.bgcolor = BG_VOID
        self.page.theme_mode = ft.ThemeMode.DARK
        self.page.padding = ft.padding.symmetric(horizontal=12, vertical=10)
        self.page.scroll = ft.ScrollMode.AUTO

        self.db = VocabDatabase()
        self.db.load_sample_data_if_empty()

        self.short_term_queue = []
        self.last_word_id = None
        self.current_item = None
        self.current_direction = "EN_TO_ZH"
        self.answered_current = False
        self.current_options = []

        self.audio_player = fta.Audio(autoplay=True, volume=1.0)
        self.page.services.append(self.audio_player)
        self.file_picker = ft.FilePicker()

        self._build_ui()
        self._refresh_db_status()
        self.next_question()

    def _set_audio_badge(self, msg: str, color: str):
        self.audio_status_txt.value = msg
        self.audio_status_txt.color = color
        self.page.update()

    async def _play_text(self, text: str, rate: str = "-15%"):
        if not text:
            return
        voice = "en-US-JennyNeural"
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
                self._set_audio_badge("[ AUDIO :: OFFLINE / ERR ]", RED_ALERT)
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
                tag = "CACHE HIT" if is_cached else "EDGE-TTS OK"
                self._set_audio_badge(f"[ AUDIO :: {tag} ]", GREEN_OK)
            except Exception as e:
                print(f"audio play error: {e}\n{traceback.format_exc()}")
                self._set_audio_badge("[ AUDIO :: PLAY ERR ]", RED_ALERT)

    def _build_ui(self):
        # 1. 頂部 HUD 狀態列
        self.audio_status_txt = ft.Text(
            "[ AUDIO :: READY ]",
            color=GREEN_OK,
            size=11,
            weight=ft.FontWeight.BOLD,
            font_family="monospace",
        )
        header_bar = ft.Container(
            bgcolor="#04070D",
            border=ft.border.all(1, CYAN_NEON),
            border_radius=8,
            padding=ft.padding.symmetric(horizontal=12, vertical=8),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text(
                        "◈ NEURAL VOCAB HUD",
                        color=CYAN_NEON,
                        size=13,
                        weight=ft.FontWeight.BOLD,
                        font_family="monospace",
                    ),
                    self.audio_status_txt,
                ],
            ),
        )

        # 2. 控制參數艙（手機直向響應式排列）
        self.start_unit_tf = ft.TextField(
            value="1",
            width=58,
            height=38,
            text_size=13,
            text_align=ft.TextAlign.CENTER,
            keyboard_type=ft.KeyboardType.NUMBER,
            color=CYAN_NEON,
            bgcolor=BG_CARD,
            border_color=BORDER_DIM,
            content_padding=ft.padding.symmetric(horizontal=6, vertical=4),
        )
        self.end_unit_tf = ft.TextField(
            value="60",
            width=58,
            height=38,
            text_size=13,
            text_align=ft.TextAlign.CENTER,
            keyboard_type=ft.KeyboardType.NUMBER,
            color=CYAN_NEON,
            bgcolor=BG_CARD,
            border_color=BORDER_DIM,
            content_padding=ft.padding.symmetric(horizontal=6, vertical=4),
        )
        self.mode_dd = ft.Dropdown(
            value="英中混合",
            width=135,
            text_size=13,
            color=CYAN_NEON,
            bgcolor=BG_CARD,
            border_color=BORDER_DIM,
            content_padding=ft.padding.symmetric(horizontal=10, vertical=4),
            options=[
                ft.dropdown.Option("英中混合"),
                ft.dropdown.Option("英選中"),
                ft.dropdown.Option("中選英"),
                ft.dropdown.Option("純聽音選義"),
            ],
            on_change=lambda _: self.next_question(),
        )
        self.auto_play_sw = ft.Switch(
            label="自動播音",
            value=True,
            active_color=CYAN_NEON,
            label_text_style=ft.TextStyle(color=TEXT_MAIN, size=12),
        )

        self.reset_confirm_row = ft.Row(
            visible=False,
            alignment=ft.MainAxisAlignment.END,
            controls=[
                ft.Text("確定重置所有單字權重？", color=AMBER_HUD, size=12),
                ft.Button(
                    content="確定",
                    bgcolor=RED_ALERT,
                    color="#FFFFFF",
                    on_click=self._confirm_reset_weights,
                ),
                ft.Button(
                    content="取消",
                    bgcolor=BG_BTN,
                    color=TEXT_MAIN,
                    on_click=self._cancel_reset_weights,
                ),
            ],
        )

        ctrl_panel = ft.Container(
            bgcolor=BG_PANEL,
            border=ft.border.all(1, BORDER_DIM),
            border_radius=8,
            padding=10,
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        wrap=True,
                        controls=[
                            ft.Row(
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Text("單元", color=TEXT_DIM, size=12, weight=ft.FontWeight.BOLD),
                                    self.start_unit_tf,
                                    ft.Text("➔", color=CYAN_NEON, size=14),
                                    self.end_unit_tf,
                                ],
                            ),
                            self.mode_dd,
                        ],
                    ),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        wrap=True,
                        controls=[
                            self.auto_play_sw,
                            ft.Row(
                                spacing=6,
                                controls=[
                                    ft.Button(
                                        content="↺ 重置",
                                        bgcolor=BG_BTN,
                                        color=TEXT_MAIN,
                                        on_click=self._ask_reset_weights,
                                    ),
                                    ft.Button(
                                        content="⬆ 匯入TXT",
                                        bgcolor="#0E7490",
                                        color="#FFFFFF",
                                        on_click=self._on_import_txt,
                                    ),
                                ],
                            ),
                        ],
                    ),
                    self.reset_confirm_row,
                ],
            ),
        )

        # 3. 遙測數據列
        self.db_status_txt = ft.Text("", color=TEXT_DIM, size=11, font_family="monospace")
        self.weight_txt = ft.Text("", color=AMBER_HUD, size=11, weight=ft.FontWeight.BOLD, font_family="monospace")
        telemetry_row = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            wrap=True,
            controls=[self.db_status_txt, self.weight_txt],
        )

        # 4. 主題目顯示艙
        self.unit_tag_txt = ft.Text(
            "[ UNIT 01 ]",
            color=CYAN_NEON,
            size=11,
            weight=ft.FontWeight.BOLD,
            font_family="monospace",
        )
        self.dir_tag_txt = ft.Text(
            "EN ➔ ZH",
            color=AMBER_HUD,
            size=11,
            weight=ft.FontWeight.BOLD,
            font_family="monospace",
        )
        self.question_txt = ft.Text(
            "INITIALIZING...",
            color="#FFFFFF",
            size=28,
            weight=ft.FontWeight.BOLD,
            text_align=ft.TextAlign.CENTER,
        )

        q_card = ft.Container(
            bgcolor=BG_CARD,
            border=ft.border.all(1, CYAN_NEON),
            border_radius=10,
            padding=14,
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=10,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Container(
                                bgcolor="#0B253A",
                                border_radius=4,
                                padding=ft.padding.symmetric(horizontal=8, vertical=3),
                                content=self.unit_tag_txt,
                            ),
                            self.dir_tag_txt,
                        ],
                    ),
                    ft.Container(
                        padding=ft.padding.symmetric(vertical=8),
                        alignment=ft.Alignment(0, 0),
                        content=self.question_txt,
                    ),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_EVENLY,
                        spacing=8,
                        controls=[
                            ft.Button(
                                content="🔊 單字",
                                bgcolor="#0F766E",
                                color="#FFFFFF",
                                expand=True,
                                on_click=self._on_play_word_click,
                            ),
                            ft.Button(
                                content="🗣️ 例句",
                                bgcolor="#1D4ED8",
                                color="#FFFFFF",
                                expand=True,
                                on_click=self._on_play_sentence_click,
                            ),
                            ft.Button(
                                content="下一題 ➔",
                                bgcolor=CYAN_NEON,
                                color="#04070D",
                                expand=True,
                                on_click=lambda _: self.next_question(),
                            ),
                        ],
                    ),
                ],
            ),
        )

        # 5. 四維戰術選項區
        self.option_texts = []
        self.option_containers = []
        for idx in range(4):
            lbl = ft.Text(
                "",
                color=TEXT_MAIN,
                size=16,
                weight=ft.FontWeight.BOLD,
            )
            box = ft.Container(
                bgcolor=BG_BTN,
                border=ft.border.all(1, BORDER_DIM),
                border_radius=8,
                padding=ft.padding.symmetric(horizontal=14, vertical=13),
                ink=True,
                on_click=lambda _, i=idx: self.page.run_task(self._on_select_option, i),
                content=lbl,
            )
            self.option_texts.append(lbl)
            self.option_containers.append(box)

        opts_col = ft.Column(spacing=8, controls=self.option_containers)

        # 6. 戰術解析與拼讀強化終端
        self.feedback_title_txt = ft.Text(
            "▶ AWAITING INPUT // 點擊上方選項作答",
            color=TEXT_DIM,
            size=13,
            weight=ft.FontWeight.BOLD,
        )
        self.detail_txt = ft.Text(
            "",
            color=AMBER_HUD,
            size=14,
            weight=ft.FontWeight.W_600,
        )
        fb_panel = ft.Container(
            bgcolor=BG_PANEL,
            border=ft.border.all(1, BORDER_DIM),
            border_radius=8,
            padding=14,
            content=ft.Column(
                spacing=6,
                controls=[self.feedback_title_txt, self.detail_txt],
            ),
        )

        self.page.add(
            ft.Column(
                spacing=10,
                controls=[
                    header_bar,
                    ctrl_panel,
                    telemetry_row,
                    q_card,
                    opts_col,
                    fb_panel,
                ],
            )
        )

    def _get_unit_range(self):
        try:
            s = int(self.start_unit_tf.value or 1)
        except ValueError:
            s = 1
        try:
            e = int(self.end_unit_tf.value or 60)
        except ValueError:
            e = 60
        s = max(1, min(60, s))
        e = max(1, min(60, e))
        return min(s, e), max(s, e)

    def _refresh_db_status(self):
        min_u, max_u, total = self.db.get_unit_bounds()
        self.db_status_txt.value = f"DB // {total} 字 (Unit {min_u:02d}~{max_u:02d})"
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

    async def _on_import_txt(self, _):
        files = await self.file_picker.pick_files(
            allow_multiple=True,
            allowed_extensions=["txt"],
            dialog_title="請選擇單元 TXT 檔案（可複選）",
        )
        if not files:
            return
        paths = [f.path for f in files if getattr(f, "path", None)]
        if not paths:
            self.feedback_title_txt.value = "✖ 無法讀取所選檔案路徑"
            self.feedback_title_txt.color = RED_ALERT
            self.page.update()
            return
        units, words = self.db.import_txt_files(paths)
        self._refresh_db_status()
        self.short_term_queue.clear()
        self.feedback_title_txt.value = f"✔ 已匯入 {units} 個單元，共 {words} 個單字"
        self.feedback_title_txt.color = GREEN_OK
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
        s_unit, e_unit = self._get_unit_range()
        pool = self.db.get_words_in_range(s_unit, e_unit)

        if not pool:
            self.question_txt.value = "範圍內無資料"
            self.question_txt.size = 20
            self.question_txt.color = RED_ALERT
            self.feedback_title_txt.value = f"✖ Unit {s_unit}~{e_unit} 目前無單字，請調整範圍或匯入 TXT。"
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
            self.question_txt.size = 30
            self.question_txt.color = CYAN_NEON
        elif self.current_direction == "ZH_TO_EN":
            self.dir_tag_txt.value = "ZH ➔ EN (中選英)"
            self.question_txt.value = self.current_item["zh_meaning"]
            self.question_txt.size = 24
            self.question_txt.color = "#FFFFFF"
        else:
            self.dir_tag_txt.value = "AUDIO ➔ ZH (純聽音)"
            self.question_txt.value = "🎧 聆聽語音選出中文"
            self.question_txt.size = 20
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
                self.option_containers[i].border = ft.border.all(1, BORDER_DIM)
                self.option_containers[i].visible = True
            else:
                self.option_containers[i].visible = False

        self.feedback_title_txt.value = "▶ AWAITING INPUT // 點擊上方選項作答"
        self.feedback_title_txt.color = TEXT_DIM
        self.detail_txt.value = ""
        self.page.update()

        if self.auto_play_sw.value and self.current_direction in ("EN_TO_ZH", "AUDIO_TO_ZH"):
            self.page.run_task(self._play_text, self.current_item["word"], "-15%")

    async def _on_select_option(self, idx: int):
        if self.answered_current or idx >= len(self.current_options):
            return
        self.answered_current = True

        chosen = self.current_options[idx]
        is_correct = chosen["id"] == self.current_item["id"]

        new_weight = self.db.update_weight(self.current_item["id"], is_correct)
        if not is_correct:
            delay = random.randint(2, 4)
            self.short_term_queue.append((self.current_item, delay))

        for i, opt in enumerate(self.current_options):
            if opt["id"] == self.current_item["id"]:
                self.option_containers[i].bgcolor = GREEN_BG
                self.option_containers[i].border = ft.border.all(1, GREEN_OK)
                self.option_texts[i].color = GREEN_OK
            elif i == idx and not is_correct:
                self.option_containers[i].bgcolor = RED_BG
                self.option_containers[i].border = ft.border.all(1, RED_ALERT)
                self.option_texts[i].color = RED_ALERT

        if is_correct:
            self.feedback_title_txt.value = f"✔ VERIFIED // 正解！權重調整為 {new_weight:.1f}x"
            self.feedback_title_txt.color = GREEN_OK
        else:
            self.feedback_title_txt.value = f"✖ MISMATCH // 誤選！權重拉升至 {new_weight:.1f}x（2～4題內重測）"
            self.feedback_title_txt.color = RED_ALERT

        clean_spell = self.current_item["spelling"].strip("[] ")
        self.detail_txt.value = (
            f"單字拼讀：{self.current_item['word']}  [ {clean_spell} ]  ➔  {self.current_item['zh_meaning']}\n"
            f"英文例句：{self.current_item['en_sentence']}\n"
            f"中文例句：{self.current_item['zh_sentence']}"
        )
        self.weight_txt.value = f"W: {new_weight:.1f}x"
        self.weight_txt.color = RED_ALERT if new_weight >= 4.0 else AMBER_HUD
        self.page.update()

        if self.auto_play_sw.value and self.current_direction == "ZH_TO_EN":
            await self._play_text(self.current_item["word"], "-15%")

    async def _on_play_word_click(self, _):
        if self.current_item:
            await self._play_text(self.current_item["word"], "-15%")

    async def _on_play_sentence_click(self, _):
        if self.current_item:
            await self._play_text(self.current_item["en_sentence"], "-10%")


def main(page: ft.Page):
    SciFiVocabMobileApp(page)


if __name__ == "__main__":
    ft.run(main)

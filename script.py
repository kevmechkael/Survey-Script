import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
import uiautomator2 as u2

d = u2.connect()  # atau u2.connect("IP_HP:PORT")

APP_PKG = "umn.union"
RATINGS = ["Sangat Memuaskan", "Memuaskan"]  # prioritas utama, ubah urutan jika ingin Memuaskan dulu
SARAN_DROPDOWN_OPTIONS = ["Tidak ada kritik/saran", "Tidak ada saran"]
DROPDOWN_OPTIONS = RATINGS + SARAN_DROPDOWN_OPTIONS
PAHAM = "Sangat Paham"
YES = "Ya"
SARAN_TEXT = "-"
SUBMITS = ["Complete", "Submit", "Selesai", "Kirim", "Simpan", "Finish"]
WAIT_AFTER_YES = 0.5
WAIT_AFTER_COMPLETE = 3
WAIT_BEFORE_NEXT_SURVEY = 4

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def parse_bounds(bounds_str):
    m = BOUNDS_RE.match(bounds_str or "")
    if not m:
        return None
    return tuple(map(int, m.groups()))


def center(bounds):
    x1, y1, x2, y2 = bounds
    return (x1 + x2) // 2, (y1 + y2) // 2


def get_root():
    return ET.fromstring(d.dump_hierarchy())


def node_label(node):
    return (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()


def is_survey_page(root):
    """Pastikan layar saat ini benar-benar laman pengisian survei (ada Close Survey)."""
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        txt = (node.attrib.get("text") or "").strip().lower()
        dsc = (node.attrib.get("content-desc") or "").strip().lower()
        if txt == "close survey" or dsc == "close button":
            return True
    return False


def safe_y_range(root):
    """Tentukan batas atas (di bawah Close Survey) dan bawah (di atas navbar)."""
    _, h = d.window_size()
    y_min = 215
    y_max = h - 140
    for node in root.iter("node"):
        pkg = node.attrib.get("package", "")
        b = parse_bounds(node.attrib.get("bounds"))
        if not b:
            continue
        if pkg == APP_PKG and node_label(node).lower() in ("close survey", "close button"):
            y_min = max(y_min, b[3] + 5)
        if node.attrib.get("resource-id") == "com.android.systemui:id/navigation_bar_frame":
            y_max = min(y_max, b[1] - 5)
    return y_min, y_max


def in_safe_view(bounds, y_min, y_max):
    if not bounds:
        return False
    _, cy = center(bounds)
    return y_min <= cy <= y_max


def build_parent_map(root):
    return {child: parent for parent in root.iter("node") for child in parent}


def extract_item_counter(root):
    """Hitung kemunculan item pertanyaan/input untuk mendeteksi pertanyaan baru."""
    items = Counter()
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        cls = node.attrib.get("class", "").split(".")[-1]
        txt = (node.attrib.get("text") or "").strip()
        dsc = (node.attrib.get("content-desc") or "").strip()
        if not txt and not dsc:
            continue
        if txt.lower() in ("close survey", "ya", "tidak") or dsc.lower() == "close button":
            continue
        items[(cls, txt, dsc)] += 1
    return items


def find_node_case_insensitive(
    root, label, starts_with=False, y_min=0, y_max=99999, any_app_pkg=False
):
    target = label.lower()
    for node in root.iter("node"):
        pkg = node.attrib.get("package", "")
        if any_app_pkg:
            if pkg == "com.android.systemui":
                continue
        elif pkg != APP_PKG:
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max):
            continue
        for attr in ("text", "content-desc", "hint"):
            val = (node.attrib.get(attr) or "").strip().lower()
            if not val:
                continue
            if (starts_with and val.startswith(target)) or (not starts_with and val == target):
                return node, b
    return None, None


def norm_opt(text):
    return re.sub(r"\s*/\s*", "/", (text or "").strip().lower())


FILLED_RATINGS = {
    "tidak memuaskan",
    "kurang memuaskan",
    "netral",
    "memuaskan",
    "sangat memuaskan",
    "tidak ada kritik/saran",
    "tidak ada saran",
}


SARAN_DESC = "jika ada kritik/saran"


def find_saran_desc(root):
    """Posisi semua teks petunjuk milik dropdown saran."""
    found = []
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not b or b[3] - b[1] >= 250:  # lewati wrapper yang besar
            continue
        if any(SARAN_DESC in (node.attrib.get(a) or "").lower() for a in ("text", "content-desc")):
            found.append(b)
    return found


def find_saran_dropdown(root, y_min, y_max, skip_ys=()):
    """Bounds dropdown saran yang belum terisi, atau None."""
    w, _ = d.window_size()
    for desc in find_saran_desc(root):
        cy = desc[3] + 63  # kotak ada tepat di bawah petunjuk
        if not (y_min <= cy <= y_max) or any(abs(cy - py) < 50 for py in skip_ys):
            continue
        filled = any(  # sudah ada pilihan / ikon Clear di bawah petunjuk?
            n.attrib.get("package") == APP_PKG
            and norm_opt(node_label(n)) in FILLED_RATINGS | {"clear"}
            and (ob := parse_bounds(n.attrib.get("bounds")))
            and desc[3] <= center(ob)[1] <= desc[3] + 150
            for n in root.iter("node")
        )
        if not filled:
            return (167, desc[3] + 27, w - 167, desc[3] + 99)
    return None


def find_select_bar(root, y_min, y_max, skip_ys=()):
    """Cari bar 'Select...' / kotak dropdown 'Tingkat Kepuasan' atau 'Saran' yang belum terisi."""
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max):
            continue
        _, cy = center(b)
        if any(abs(cy - py) < 35 for py in skip_ys):
            continue
        for attr in ("text", "content-desc", "hint"):
            val = (node.attrib.get(attr) or "").strip().lower()
            if not val:
                continue
            if "select..." in val or (val.startswith("select") and len(val) <= 40):
                return node, b

    # Fallback sesuai XML umn.union: label 'Tingkat Kepuasan' diikuti EditText kosong
    w, _ = d.window_size()
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        cls = node.attrib.get("class", "").split(".")[-1]
        lbl = node_label(node).lower()
        if cls != "TextView" or lbl != "tingkat kepuasan":
            continue
        tk_b = parse_bounds(node.attrib.get("bounds"))
        if not tk_b:
            continue

        target_cy = tk_b[3] + 63
        if not (y_min <= target_cy <= y_max):
            continue
        if any(abs(target_cy - py) < 50 for py in skip_ys):
            continue

        # Lewati jika di bawah 'Tingkat Kepuasan' sudah ada rating atau ikon 'Clear'
        already_filled = False
        box_b = None
        for other in root.iter("node"):
            if other.attrib.get("package") != APP_PKG:
                continue
            ob = parse_bounds(other.attrib.get("bounds"))
            if not ob:
                continue
            _, ocy = center(ob)
            if not (tk_b[3] - 5 <= ocy <= tk_b[3] + 150):
                continue
            oval = norm_opt(node_label(other))
            if oval in FILLED_RATINGS or oval == "clear":
                already_filled = True
                break
            ocls = other.attrib.get("class", "").split(".")[-1]
            if ocls == "EditText" and other.attrib.get("clickable") == "true":
                box_b = ob

        if already_filled:
            continue
        if box_b and in_safe_view(box_b, y_min, y_max):
            return node, box_b
        return node, (167, tk_b[3] + 27, w - 167, tk_b[3] + 99)

    # Fallback dropdown pendek (ng-select) pada pertanyaan Saran/Kritik (height < 120)
    parent_map = build_parent_map(root)
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        cls = node.attrib.get("class", "").split(".")[-1]
        if cls != "EditText" or node.attrib.get("clickable") != "true" or len(list(node)) > 0:
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max) or (b[3] - b[1]) >= 120:
            continue
        _, cy = center(b)
        if any(abs(cy - py) < 50 for py in skip_ys):
            continue
        anc = parent_map.get(node)
        anc_text = ""
        for _ in range(4):
            if anc is None:
                break
            anc_text = (anc.attrib.get("text") or "").lower()
            if "saran" in anc_text or "kritik" in anc_text:
                break
            anc = parent_map.get(anc)
        if "saran" not in anc_text and "kritik" not in anc_text:
            continue
        if any(opt in norm_opt(anc_text) for opt in FILLED_RATINGS):
            continue
        return node, b

    return None, None


def get_question_info(ya_node, parent_map):
    """Ambil container soal (cek hingga 3 level ancestor), checkbox, dan teks pertanyaannya."""
    anc = parent_map.get(ya_node)
    if anc is None:
        return None, None, "", False

    best_container = anc
    for _ in range(3):
        has_tidak_here = any(
            (c.attrib.get("text") or "").strip().lower() == "tidak"
            or (c.attrib.get("content-desc") or "").strip().lower() == "tidak"
            for c in anc.iter("node")
        )
        best_container = anc
        if has_tidak_here or anc.attrib.get("class", "").endswith("EditText"):
            break
        nxt = parent_map.get(anc)
        if nxt is None or nxt.attrib.get("package") != APP_PKG:
            break
        anc = nxt

    has_tidak = False
    checkbox = None
    question_text = ""

    for child in best_container.iter("node"):
        txt = (child.attrib.get("text") or "").strip()
        dsc = (child.attrib.get("content-desc") or "").strip()
        cls = child.attrib.get("class", "").split(".")[-1]
        if txt.lower() == "tidak" or dsc.lower() == "tidak":
            has_tidak = True
        if cls == "CheckBox" and checkbox is None:
            checkbox = child
        if not question_text and dsc and dsc.lower() not in ("ya", "tidak", "close button"):
            question_text = dsc

    if not question_text:
        lines = [ln.strip() for ln in (best_container.attrib.get("text") or "").splitlines() if ln.strip()]
        question_text = lines[0] if lines else ""

    return best_container, checkbox, question_text, has_tidak


def count_checked_checkboxes(root, question_text):
    return sum(
        1
        for node in root.iter("node")
        if node.attrib.get("package") == APP_PKG
        and node.attrib.get("class", "").endswith("CheckBox")
        and (node.attrib.get("content-desc") or "").strip() == question_text
        and node.attrib.get("checked") == "true"
    )


def answer_next_yes(fallback_answered_yes):
    """Klik satu pertanyaan Ya/Tidak yang belum dijawab, lalu cek pertanyaan baru."""
    root = get_root()
    if not is_survey_page(root):
        return False
    y_min, y_max = safe_y_range(root)
    parent_map = build_parent_map(root)

    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        txt = (node.attrib.get("text") or "").strip()
        dsc = (node.attrib.get("content-desc") or "").strip()
        if txt.lower() != YES.lower() and dsc.lower() != YES.lower():
            continue

        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max):
            continue

        _, checkbox, q_text, has_tidak = get_question_info(node, parent_map)
        if not has_tidak:
            continue

        # Jika checkbox sudah checked="true" atau sudah tercatat di fallback, lewati
        if checkbox is not None and checkbox.attrib.get("checked") == "true":
            continue
        if q_text in fallback_answered_yes:
            continue

        before_items = extract_item_counter(root)
        before_checked = count_checked_checkboxes(root, q_text)
        cx, cy = center(b)
        d.click(cx, cy)
        time.sleep(WAIT_AFTER_YES)

        after_root = get_root()
        after_items = extract_item_counter(after_root)
        diff = after_items - before_items

        # Jika state checked tidak bertambah, simpan di fallback agar tidak loop ulang
        if count_checked_checkboxes(after_root, q_text) <= before_checked:
            fallback_answered_yes.add(q_text)

        new_questions = []
        for (cls, n_txt, n_dsc), count in diff.items():
            label = n_dsc or n_txt
            if label:
                new_questions.append(f"{cls}: {label} (x{count})")

        ringkas_q = (q_text[:55] + "...") if len(q_text) > 55 else q_text
        if new_questions:
            print(f"[Ya] '{ringkas_q}' -> MUNCUL PERTANYAAN BARU:")
            for item in new_questions:
                print(f"     + {item}")
        else:
            print(f"[Ya] '{ringkas_q}' -> tidak ada pertanyaan baru.")
        return True

    return False


def collect_rating_bounds(root):
    """Catat posisi teks rating/saran dropdown yang sudah ada di form sebelum dropdown dibuka."""
    seen = set()
    for node in root.iter("node"):
        if node.attrib.get("package") == "com.android.systemui":
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not b:
            continue
        for attr in ("text", "content-desc"):
            val = norm_opt(node.attrib.get(attr))
            if val in FILLED_RATINGS:
                seen.add((val, b))
    return seen


def find_new_rating_option(picker_root, label, before_bounds):
    """Cari opsi dropdown yang baru muncul di popup picker (bukan yang lama di form)."""
    target = norm_opt(label)
    parent_map = build_parent_map(picker_root)
    for node in picker_root.iter("node"):
        if node.attrib.get("package") == "com.android.systemui":
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not b:
            continue
        for attr in ("text", "content-desc"):
            val = norm_opt(node.attrib.get(attr))
            if val != target or (val, b) in before_bounds:
                continue
            parent = parent_map.get(node)
            if parent is not None:
                p_txt = (parent.attrib.get("text") or "").strip().lower()
                has_clear = any(
                    (c.attrib.get("content-desc") or "").strip().lower() == "clear"
                    for c in parent.iter("node")
                )
                if "tingkat kepuasan" in p_txt or has_clear:
                    continue
            return node, b
    return None, None


def fill_next_dropdown(screen_clicked_dropdown_ys):
    root = get_root()
    if not is_survey_page(root):
        return False
    y_min, y_max = safe_y_range(root)
    # Dropdown saran dicek dulu, opsinya hanya "Tidak ada ..."
    options = SARAN_DROPDOWN_OPTIONS
    b = find_saran_dropdown(root, y_min, y_max, screen_clicked_dropdown_ys)
    if not b:
        options = DROPDOWN_OPTIONS
        _, b = find_select_bar(root, y_min, y_max, skip_ys=screen_clicked_dropdown_ys)
    if not b:
        return False

    before_bounds = collect_rating_bounds(root)
    cx, cy = center(b)
    d.click(cx, cy)
    screen_clicked_dropdown_ys.append(cy)
    time.sleep(0.3)

    # Tunggu opsi baru di popup picker muncul (abaikan teks yang sudah ada di form)
    deadline = time.time() + 3.0
    while time.time() < deadline:
        picker_root = get_root()
        for opt in options:
            _, rating_b = find_new_rating_option(picker_root, opt, before_bounds)
            if rating_b:
                print(f"[Dropdown] Pilih '{opt}'.")
                d.click(*center(rating_b))
                time.sleep(0.4)
                return True
        time.sleep(0.2)

    # Jika opsi baru tidak muncul, tutup picker agar tidak macet
    _, cancel_b = find_node_case_insensitive(get_root(), "Cancel", any_app_pkg=True)
    if cancel_b:
        d.click(*center(cancel_b))
        time.sleep(0.3)
    return True


def fill_next_radio(screen_clicked_ys):
    root = get_root()
    if not is_survey_page(root):
        return False
    y_min, y_max = safe_y_range(root)
    parent_map = build_parent_map(root)

    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        txt = (node.attrib.get("text") or "").strip()
        dsc = (node.attrib.get("content-desc") or "").strip()
        if txt.lower() != PAHAM.lower() and dsc.lower() != PAHAM.lower():
            continue

        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max):
            continue

        if node.attrib.get("checked") == "true":
            continue

        parent = parent_map.get(node)
        if parent is not None:
            already_checked = any(
                c.attrib.get("checked") == "true"
                and PAHAM.lower() in ((c.attrib.get("text") or c.attrib.get("content-desc") or "").lower())
                for c in parent.iter("node")
            )
            if already_checked:
                continue

        cx, cy = center(b)
        if any(abs(cy - prev_y) < 35 for prev_y in screen_clicked_ys):
            continue

        d.click(cx, cy)
        screen_clicked_ys.append(cy)
        time.sleep(0.25)
        return True

    return False


def is_keyboard_open():
    out = d.shell("dumpsys input_method").output
    return "mInputShown=true" in out


def hide_keyboard():
    if is_keyboard_open():
        d.press("back")
        time.sleep(0.3)


def get_saran_question_key(node, parent_map):
    anc = parent_map.get(node)
    for _ in range(4):
        if anc is None:
            break
        txt = (anc.attrib.get("text") or "").replace("Response required.", "").strip()
        if "saran" in txt.lower() or anc.attrib.get("class", "").endswith("EditText"):
            return txt[:100]
        anc = parent_map.get(anc)
    return ""


def fill_next_saran(filled_saran_keys):
    """Isi text bar saran/isian bebas kosong dengan '-'."""
    root = get_root()
    if not is_survey_page(root):
        return False
    y_min, y_max = safe_y_range(root)
    parent_map = build_parent_map(root)
    descs = find_saran_desc(root)

    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        cls = node.attrib.get("class", "").split(".")[-1]
        if cls != "EditText" or node.attrib.get("clickable") != "true":
            continue
        # Targetkan input textarea di dalam soal (bukan wrapper EditText yang punya child node)
        if len(list(node)) > 0:
            continue

        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max):
            continue
        # EditText yang membungkus petunjuk dropdown bukan textbox
        if any(b[1] <= x[1] and b[3] >= x[3] for x in descs):
            continue

        q_key = get_saran_question_key(node, parent_map)
        height = b[3] - b[1]
        is_saran = height >= 120 and ("saran" in q_key.lower() or height >= 150)
        if not is_saran or "tingkat kepuasan" in q_key.lower():
            continue

        existing_txt = (node.attrib.get("text") or "").strip()
        if existing_txt:
            continue
        if q_key and q_key in filled_saran_keys:
            continue

        cx, cy = center(b)
        d.click(cx, cy)
        time.sleep(0.3)
        d.shell(f"input text {SARAN_TEXT}")
        time.sleep(0.3)
        hide_keyboard()
        filled_saran_keys.add(q_key or str(b))
        print(f"[Saran] Isi '{SARAN_TEXT}' pada kotak saran.")
        return True

    return False


def visible_anchors(root):
    """Ambil posisi y label teks yang tampak di layar untuk mendeteksi auto-scroll."""
    y_min, y_max = safe_y_range(root)
    anchors = {}
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        cls = node.attrib.get("class", "").split(".")[-1]
        if cls not in ("TextView", "View", "Button"):
            continue
        lbl = node_label(node)
        if not lbl or len(lbl) < 6:
            continue
        if lbl.lower() in ("close survey", "close button", "tingkat kepuasan", "sangat memuaskan", "memuaskan"):
            continue
        b = parse_bounds(node.attrib.get("bounds"))
        if not in_safe_view(b, y_min, y_max):
            continue
        _, cy = center(b)
        anchors.setdefault(lbl, []).append(cy)
    return anchors


def did_page_scroll_down(before_root, after_root):
    """True jika layar bergeser turun sendiri (auto-scroll) saat pengisian."""
    before = visible_anchors(before_root)
    after = visible_anchors(after_root)
    if not before or not after:
        return False

    # Cek apakah item yang sama naik ke atas >= 100 px (tanda halaman turun sendiri)
    for lbl, b_ys in before.items():
        if lbl in after:
            if min(after[lbl]) < min(b_ys) - 100:
                return True

    # Atau jika mayoritas item sebelumnya sudah hilang dari layar (bergeser jauh)
    common = sum(1 for lbl in before if lbl in after)
    return common == 0 and set(before.keys()) != set(after.keys())


def fill_screen(fallback_answered_yes, filled_saran_keys):
    """Isi semua pertanyaan di layar saat ini; hanya aktif di laman survei."""
    screen_clicked_ys = []
    screen_clicked_dropdown_ys = []
    acted = False
    for _ in range(30):
        if not is_survey_page(get_root()):
            break
        if answer_next_yes(fallback_answered_yes):
            acted = True
            continue
        if fill_next_dropdown(screen_clicked_dropdown_ys):
            acted = True
            continue
        if fill_next_radio(screen_clicked_ys):
            acted = True
            continue
        if fill_next_saran(filled_saran_keys):
            acted = True
            continue
        break
    return acted


def snapshot():
    # Hanya node aplikasi, supaya jam/baterai di status bar tidak ikut dibandingkan
    return tuple(
        (n.get("text"), n.get("content-desc"), n.get("bounds"))
        for n in get_root().iter("node")
        if n.get("package") == APP_PKG
    )


def fill_survey():
    fallback_answered_yes = set()
    filled_saran_keys = set()
    w, _ = d.window_size()
    for _ in range(40):
        before_fill_root = get_root()
        if not is_survey_page(before_fill_root):
            print("Bukan di laman survei, pengisian dihentikan.")
            return False

        acted = fill_screen(fallback_answered_yes, filled_saran_keys)
        hide_keyboard()
        after_fill_root = get_root()

        # Jika layar otomatis scroll ke bawah saat pengisian, JANGAN scroll manual lagi
        if acted and did_page_scroll_down(before_fill_root, after_fill_root):
            print("[Scroll] Layar otomatis turun, lewati scroll manual & cek ulang pertanyaan.")
            continue

        y_min, y_max = safe_y_range(after_fill_root)
        before = snapshot()
        # Drag pelan (~55% tinggi layar) agar tidak melompati pertanyaan Ya/Tidak
        fy = max(y_min + 300, y_max - 160)
        ty = max(y_min + 120, int(fy - (y_max - y_min) * 0.55))
        d.swipe(w // 2, fy, w // 2, ty, duration=0.5)
        time.sleep(0.5)
        if snapshot() == before:
            break
    if is_survey_page(get_root()):
        fill_screen(fallback_answered_yes, filled_saran_keys)
        return True
    return False


def find_clickable_label(label, use_safe_y=False):
    root = get_root()
    if use_safe_y:
        y_min, y_max = safe_y_range(root)
        _, b = find_node_case_insensitive(root, label, y_min=y_min, y_max=y_max)
        return b
    _, b = find_node_case_insensitive(root, label)
    return b


def close_survey():
    """Klik tombol Close Survey di pojok kanan atas."""
    for label in ("Close Survey", "Close Button"):
        b = find_clickable_label(label)
        if b:
            d.click(*center(b))
            print("[Close] Klik tombol Close Survey.")
            return True
    return False


def submit():
    if not is_survey_page(get_root()):
        return False
    for label in SUBMITS:
        b = find_clickable_label(label, use_safe_y=True) or find_clickable_label(label)
        if b:
            d.click(*center(b))
            print(f"[Submit] Klik tombol '{label}'.")
            return True
    return False


def get_top_survey_label():
    """Ambil teks mata kuliah/item survei teratas untuk log progres."""
    root = get_root()
    fallback = "-"
    for node in root.iter("node"):
        if node.attrib.get("package") != APP_PKG:
            continue
        txt = (node.attrib.get("text") or "").strip()
        if "Evaluation" in txt:
            return txt.replace("\n", " | ")
        if fallback == "-" and "Survei" in txt:
            fallback = txt.replace("\n", " | ")
    return fallback


def wait_survey_list(timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if d(textContains="not filled mandatory").exists or d(text="Surveys").exists:
            return True
        time.sleep(0.3)
    return False


def main():
    while True:
        if not wait_survey_list(timeout=5):
            print("Halaman daftar survei tidak ditemukan.")
            break

        if d(textContains="Unfilled").exists:
            print(f"Membuka survei teratas: {get_top_survey_label()}")
            d(textContains="Unfilled")[0].click()
        elif d(textContains="Survei").exists:
            print(f"Membuka survei teratas: {get_top_survey_label()}")
            d(textContains="Survei")[0].click()
        else:
            print("Tidak ada survei Unfilled tersisa. Selesai!")
            break

        time.sleep(2)
        if not fill_survey():
            print("Gagal masuk atau keluar dari laman survei, berhenti.")
            break

        if not submit():
            print("Tombol Complete/submit tidak ketemu, berhenti.")
            break

        print(f"Menunggu {WAIT_AFTER_COMPLETE} detik setelah Complete...")
        time.sleep(WAIT_AFTER_COMPLETE)

        if not close_survey():
            print("Tombol Close Survey tidak ketemu, coba tekan back.")
            d.press("back")

        print(f"Menunggu {WAIT_BEFORE_NEXT_SURVEY} detik sebelum cek survei teratas lagi...")
        time.sleep(WAIT_BEFORE_NEXT_SURVEY)

        if not wait_survey_list(timeout=2):
            d.press("back")
            wait_survey_list(timeout=5)


if __name__ == "__main__":
    main()
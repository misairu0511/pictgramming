import argparse
import csv
import difflib
import html
import json
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
STAGE_ORDER = [f"stage{i}" for i in range(1, 11)]
COMMAND_LIST = [
    "移動",
    "向く(地点)",
    "向く(角度)",
    "部位回転",
    "掴む",
    "離す",
    "靴を履く",
    "while",
    "繰り返し",
    "もし",
]


def parse_timestamp_jst(ts_str):
    if not ts_str:
        return None
    s = str(ts_str).strip()
    try:
        if s.endswith("Z"):
            dt = datetime.fromisoformat(s[:-1]).replace(tzinfo=timezone.utc)
            return dt.astimezone(JST)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=JST)
        return dt.astimezone(JST)
    except ValueError:
        return None


def read_csv_auto(path):
    for enc in ("utf-8-sig", "utf-8", "cp932"):
        try:
            with open(path, mode="r", encoding=enc, newline="") as f:
                return list(csv.DictReader(f))
        except UnicodeDecodeError:
            continue
    raise ValueError(f"CSVファイルの文字コードを判定できませんでした: {path}")


def normalize_user_id(raw):
    if not raw:
        return None
    s = str(raw).strip()
    # 全角英数・全角ハイフンを半角へ正規化
    trans = str.maketrans(
        "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
        "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"
        "０１２３４５６７８９ー−―‐",
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "abcdefghijklmnopqrstuvwxyz"
        "0123456789----",
    )
    s = s.translate(trans).upper()
    m = re.search(r"U-[A-Z0-9]{4}", s)
    if m:
        return m.group(0)
    return None


def load_survey_csv(survey_path):
    """Googleフォームの回答CSVから userId と回答行の対応を読み込む。"""
    rows = read_csv_auto(survey_path)
    survey_by_user = {}
    survey_headers = []
    if rows:
        survey_headers = list(rows[0].keys())
    for row in rows:
        found_uid = None
        for val in row.values():
            uid = normalize_user_id(val)
            if uid:
                found_uid = uid
                break
        if found_uid:
            # 同一IDが複数回回答されている場合は最新の行を採用
            survey_by_user[found_uid] = row
    return survey_by_user, survey_headers


def normalize_code(code):
    if not code:
        return ""
    s = str(code)
    s = re.sub(r"/\*[\s\S]*?\*/", "", s)
    s = re.sub(r"//.*$", "", s, flags=re.MULTILINE)
    s = (
        s.replace("“", '"')
        .replace("”", '"')
        .replace("‘", "'")
        .replace("’", "'")
        .replace("（", "(")
        .replace("）", ")")
        .replace("；", ";")
        .replace("，", ",")
        .replace("、", ",")
        .replace("　", " ")
    )
    return s


def get_code_lines(code):
    norm = normalize_code(code)
    return [line.strip() for line in norm.splitlines() if line.strip()]


def extract_commands(code):
    norm = normalize_code(code)
    cmds = set()
    if re.search(r"移動\s*\(", norm):
        cmds.add("移動")
    if re.search(r"(?:向く|向き|回転)\s*\(\s*[\"']?[A-F][\"']?\s*\)", norm):
        cmds.add("向く(地点)")
    if re.search(r"(?:向く|向き|回転)\s*\(\s*[-+]?\d", norm):
        cmds.add("向く(角度)")
    if re.search(r"部位回転\s*\(", norm):
        cmds.add("部位回転")
    if re.search(r"掴む\s*\(", norm):
        cmds.add("掴む")
    if re.search(r"離す\s*\(", norm):
        cmds.add("離す")
    if re.search(r"(?:靴を履く|履く|右足で履く|左足で履く)\s*\(", norm):
        cmds.add("靴を履く")
    if re.search(r"\bwhile\s*\(", norm):
        cmds.add("while")
    if re.search(r"(?:繰り返し\s*\(|\bfor\s*\()", norm):
        cmds.add("繰り返し")
    if re.search(r"(?:もし\s*\(|\bif\s*\()", norm):
        cmds.add("もし")
    return cmds


def count_changed_lines(before_code, after_code):
    b_lines = get_code_lines(before_code)
    a_lines = get_code_lines(after_code)
    diff = list(difflib.ndiff(b_lines, a_lines))
    added = sum(1 for d in diff if d.startswith("+ "))
    removed = sum(1 for d in diff if d.startswith("- "))
    return added + removed


def parse_events(events_str):
    if not events_str:
        return []
    if isinstance(events_str, list):
        return events_str
    try:
        parsed = json.loads(events_str)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def calculate_dtw_score(my_events, past_events, stage_id):
    """public/js/app.js の calculateDTWScore と同一のプレフィックス一致DTW計算。"""
    if not my_events or not past_events:
        return None
    w_pos, w_dir, w_arm, w_leg = 1.0, 0.5, 0.2, 0.0
    m_stage = re.search(r"(\d+)", str(stage_id or ""))
    if m_stage:
        s_num = int(m_stage.group(1))
        if 1 <= s_num <= 3:
            w_arm = 0.0
        if s_num in (7, 8):
            w_leg = 0.2

    n = len(my_events)
    m = len(past_events)
    inf = float("inf")
    prev = [inf] * (m + 1)
    prev[0] = 0.0

    for i in range(1, n + 1):
        ev1 = my_events[i - 1]
        x1 = float(ev1.get("x", 0) or 0)
        y1 = float(ev1.get("y", 0) or 0)
        dir1 = float(ev1.get("direction", 0) or 0)
        la1 = float(ev1.get("leftArm", 0) or 0)
        ra1 = float(ev1.get("rightArm", 0) or 0)
        le1 = float(ev1.get("leftElbow", 0) or 0)
        re1 = float(ev1.get("rightElbow", 0) or 0)
        ll1 = float(ev1.get("leftLeg", 0) or 0)
        rl1 = float(ev1.get("rightLeg", 0) or 0)
        lk1 = float(ev1.get("leftKnee", 0) or 0)
        rk1 = float(ev1.get("rightKnee", 0) or 0)

        curr = [inf] * (m + 1)
        for j in range(1, m + 1):
            ev2 = past_events[j - 1]
            dx = x1 - float(ev2.get("x", 0) or 0)
            dy = y1 - float(ev2.get("y", 0) or 0)
            pos_dist = math.hypot(dx, dy)

            d_dir = abs(dir1 - float(ev2.get("direction", 0) or 0)) % 360.0
            if d_dir > 180.0:
                d_dir = 360.0 - d_dir

            arm_cost = (
                abs(la1 - float(ev2.get("leftArm", 0) or 0))
                + abs(ra1 - float(ev2.get("rightArm", 0) or 0))
                + abs(le1 - float(ev2.get("leftElbow", 0) or 0))
                + abs(re1 - float(ev2.get("rightElbow", 0) or 0))
            ) * w_arm

            leg_cost = (
                abs(ll1 - float(ev2.get("leftLeg", 0) or 0))
                + abs(rl1 - float(ev2.get("rightLeg", 0) or 0))
                + abs(lk1 - float(ev2.get("leftKnee", 0) or 0))
                + abs(rk1 - float(ev2.get("rightKnee", 0) or 0))
            ) * w_leg

            cost = (pos_dist * w_pos) + (d_dir * w_dir) + arm_cost + leg_cost
            curr[j] = cost + min(prev[j], curr[j - 1], prev[j - 1])
        prev = curr

    return round(min(prev[1:]), 1)


def is_error_result(goal_result):
    if not goal_result:
        return False
    normal_non_errors = {
        "ゴールした",
        "ゴールに届いていない",
        "物を持っていない",
        "持ったがゴールに入れていない",
        "ゴールしていたが離していない",
        "手動中断",
    }
    if goal_result in normal_non_errors:
        return False
    if goal_result.startswith("まだヒヨコが残っている"):
        return False
    if goal_result.startswith("パターン1のみクリア") or goal_result.startswith("パターン2のみクリア"):
        return False
    return True


def safe_float(val):
    if val is None or str(val).strip() == "":
        return None
    try:
        return float(val)
    except ValueError:
        return None


def mean_or_blank(vals, digits=1):
    clean = [v for v in vals if v is not None]
    if not clean:
        return ""
    return round(sum(clean) / len(clean), digits)


def write_csv(path, fieldnames, rows):
    with open(path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


# ============================================================
# 純Python SVGグラフ生成（matplotlib未導入環境でも即座に可視化）
# ============================================================

def svg_header(width, height, title=""):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" style="background:#ffffff;font-family:\'Yu Gothic\',\'Meiryo\',sans-serif;">'
        f'<title>{html.escape(title)}</title>'
    )


def build_svg_stage_overview(stage_summary):
    w, h = 860, 400
    ml, mr, mt, mb = 60, 30, 55, 55
    pw, ph = w - ml - mr, h - mt - mb
    out = [svg_header(w, h, "ステージ別 クリア率とヒント利用率")]
    out.append(f'<text x="{w/2}" y="26" text-anchor="middle" font-size="16" font-weight="bold" fill="#0f172a">ステージ別 クリア率・ヒント利用率 (%)</text>')

    # 凡例
    out.append('<rect x="570" y="34" width="14" height="12" fill="#2563eb" rx="2"/>')
    out.append('<text x="590" y="44" font-size="12" fill="#334155">クリア率 (%)</text>')
    out.append('<rect x="690" y="34" width="14" height="12" fill="#f59e0b" rx="2"/>')
    out.append('<text x="710" y="44" font-size="12" fill="#334155">ヒント利用率 (%)</text>')

    # Y軸グリッド (0〜100%)
    for pct in (0, 25, 50, 75, 100):
        y = mt + ph - (ph * pct / 100.0)
        out.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w-mr}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        out.append(f'<text x="{ml-8}" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#64748b">{pct}%</text>')

    out.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')
    out.append(f'<line x1="{ml}" y1="{mt+ph}" x2="{w-mr}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')

    n = len(stage_summary)
    group_w = pw / max(1, n)
    bar_w = min(24, group_w * 0.34)

    for i, row in enumerate(stage_summary):
        cx = ml + group_w * (i + 0.5)
        cr = float(row["clear_rate_pct"] or 0)
        hr = float(row["hint_user_rate_pct"] or 0)

        h1 = ph * cr / 100.0
        y1 = mt + ph - h1
        out.append(f'<rect x="{cx - bar_w - 2:.1f}" y="{y1:.1f}" width="{bar_w:.1f}" height="{h1:.1f}" fill="#2563eb" rx="3"/>')
        if cr > 0:
            out.append(f'<text x="{cx - bar_w/2 - 2:.1f}" y="{y1-4:.1f}" text-anchor="middle" font-size="10" font-weight="bold" fill="#1d4ed8">{cr:.0f}</text>')

        h2 = ph * hr / 100.0
        y2 = mt + ph - h2
        out.append(f'<rect x="{cx + 2:.1f}" y="{y2:.1f}" width="{bar_w:.1f}" height="{h2:.1f}" fill="#f59e0b" rx="3"/>')
        if hr > 0:
            out.append(f'<text x="{cx + bar_w/2 + 2:.1f}" y="{y2-4:.1f}" text-anchor="middle" font-size="10" font-weight="bold" fill="#b45309">{hr:.0f}</text>')

        label = row["stageId"].replace("stage", "S")
        out.append(f'<text x="{cx:.1f}" y="{mt+ph+18}" text-anchor="middle" font-size="12" font-weight="bold" fill="#1e293b">{label}</text>')
        out.append(f'<text x="{cx:.1f}" y="{mt+ph+34}" text-anchor="middle" font-size="10" fill="#64748b">n={row["attempted_users"]}</text>')

    out.append("</svg>")
    return "\n".join(out)


def build_svg_dtw_before_after(hint_pairs):
    w, h = 760, 380
    ml, mr, mt, mb = 75, 40, 55, 55
    pw, ph = w - ml - mr, h - mt - mb

    valid = [p for p in hint_pairs if p["dtw_before"] != "" and p["dtw_after"] != ""]
    out = [svg_header(w, h, "ヒント閲覧前後のDTW距離変化")]
    out.append(f'<text x="{w/2}" y="26" text-anchor="middle" font-size="16" font-weight="bold" fill="#0f172a">ヒント閲覧前後のDTW距離（小さいほどお手本の動きに近い）</text>')

    if not valid:
        out.append(f'<text x="{w/2}" y="{h/2}" text-anchor="middle" font-size="14" fill="#64748b">比較可能なヒント前後ペアがありません</text></svg>')
        return "\n".join(out)

    b_vals = [float(p["dtw_before"]) for p in valid]
    a_vals = [float(p["dtw_after"]) for p in valid]
    c_vals = [float(p["dtw_clear"]) for p in valid if p["dtw_clear"] != ""]

    avg_b = sum(b_vals) / len(b_vals)
    avg_a = sum(a_vals) / len(a_vals)
    avg_c = sum(c_vals) / len(c_vals) if c_vals else None

    all_v = b_vals + a_vals + c_vals
    max_v = max(all_v) if all_v else 100.0
    max_v = max(100.0, math.ceil(max_v / 100.0) * 100.0)

    for k in range(5):
        v = max_v * k / 4.0
        y = mt + ph - (ph * k / 4.0)
        out.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w-mr}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        out.append(f'<text x="{ml-8}" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#64748b">{v:.0f}</text>')

    out.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')
    out.append(f'<line x1="{ml}" y1="{mt+ph}" x2="{w-mr}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')

    xs = [ml + pw * 0.2, ml + pw * 0.5, ml + pw * 0.8]
    labels = [f"ヒント直前 (n={len(b_vals)})", f"ヒント直後 (n={len(a_vals)})", f"クリア時 (n={len(c_vals)})"]

    # 個別ペアの薄い線
    for p in valid:
        yb = mt + ph - (ph * float(p["dtw_before"]) / max_v)
        ya = mt + ph - (ph * float(p["dtw_after"]) / max_v)
        color = "#10b981" if float(p["dtw_after"]) < float(p["dtw_before"]) else "#ef4444"
        out.append(f'<line x1="{xs[0]:.1f}" y1="{yb:.1f}" x2="{xs[1]:.1f}" y2="{ya:.1f}" stroke="{color}" stroke-opacity="0.32" stroke-width="1.5"/>')
        if p["dtw_clear"] != "":
            yc = mt + ph - (ph * float(p["dtw_clear"]) / max_v)
            out.append(f'<line x1="{xs[1]:.1f}" y1="{ya:.1f}" x2="{xs[2]:.1f}" y2="{yc:.1f}" stroke="#94a3b8" stroke-opacity="0.3" stroke-width="1.2" stroke-dasharray="4,3"/>')

    # 平均ライン（太線）
    pts = [(xs[0], avg_b), (xs[1], avg_a)]
    if avg_c is not None:
        pts.append((xs[2], avg_c))
    poly = " ".join(f"{x:.1f},{mt + ph - (ph * val / max_v):.1f}" for x, val in pts)
    out.append(f'<polyline points="{poly}" fill="none" stroke="#1d4ed8" stroke-width="3.5"/>')
    for x, val in pts:
        y = mt + ph - (ph * val / max_v)
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="#1d4ed8" stroke="#ffffff" stroke-width="2"/>')
        out.append(f'<text x="{x:.1f}" y="{y-12:.1f}" text-anchor="middle" font-size="12" font-weight="bold" fill="#1e3a8a">平均 {val:.1f}</text>')

    for x, lab in zip(xs, labels):
        out.append(f'<text x="{x:.1f}" y="{mt+ph+22}" text-anchor="middle" font-size="12" font-weight="bold" fill="#1e293b">{lab}</text>')

    out.append('<text x="75" y="44" font-size="11" fill="#059669">● 緑線：ヒント後にDTW減少（お手本に近づいた）</text>')
    out.append('<text x="360" y="44" font-size="11" fill="#dc2626">● 赤線：ヒント後にDTW増加</text>')
    out.append("</svg>")
    return "\n".join(out)


def build_svg_runs_by_hint(command_usage_rows):
    w, h = 860, 380
    ml, mr, mt, mb = 60, 30, 55, 55
    pw, ph = w - ml - mr, h - mt - mb

    by_stage = defaultdict(dict)
    max_runs = 1.0
    for r in command_usage_rows:
        v = safe_float(r["avg_runs_to_clear"])
        if v is not None:
            by_stage[r["stageId"]][r["group"]] = v
            max_runs = max(max_runs, v)
    max_runs = max(5.0, math.ceil(max_runs / 5.0) * 5.0)

    out = [svg_header(w, h, "ステージ別 クリアまでの平均実行回数（ヒントなし vs ヒントあり）")]
    out.append(f'<text x="{w/2}" y="26" text-anchor="middle" font-size="16" font-weight="bold" fill="#0f172a">ステージ別 クリアまでの平均実行回数（ヒントなし vs ヒントあり）</text>')
    out.append('<rect x="530" y="34" width="14" height="12" fill="#0ea5e9" rx="2"/>')
    out.append('<text x="550" y="44" font-size="12" fill="#334155">ヒントなしクリア</text>')
    out.append('<rect x="675" y="34" width="14" height="12" fill="#8b5cf6" rx="2"/>')
    out.append('<text x="695" y="44" font-size="12" fill="#334155">ヒントありクリア</text>')

    for k in range(5):
        v = max_runs * k / 4.0
        y = mt + ph - (ph * k / 4.0)
        out.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w-mr}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        out.append(f'<text x="{ml-8}" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#64748b">{v:.0f}回</text>')

    out.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')
    out.append(f'<line x1="{ml}" y1="{mt+ph}" x2="{w-mr}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')

    group_w = pw / len(STAGE_ORDER)
    bar_w = min(24, group_w * 0.34)
    for i, st in enumerate(STAGE_ORDER):
        cx = ml + group_w * (i + 0.5)
        v_no = by_stage[st].get("ヒントなしクリア", 0.0)
        v_yes = by_stage[st].get("ヒントありクリア", 0.0)

        h1 = ph * v_no / max_runs
        y1 = mt + ph - h1
        out.append(f'<rect x="{cx - bar_w - 2:.1f}" y="{y1:.1f}" width="{bar_w:.1f}" height="{h1:.1f}" fill="#0ea5e9" rx="3"/>')
        if v_no > 0:
            out.append(f'<text x="{cx - bar_w/2 - 2:.1f}" y="{y1-4:.1f}" text-anchor="middle" font-size="10" font-weight="bold" fill="#0369a1">{v_no:.1f}</text>')

        h2 = ph * v_yes / max_runs
        y2 = mt + ph - h2
        out.append(f'<rect x="{cx + 2:.1f}" y="{y2:.1f}" width="{bar_w:.1f}" height="{h2:.1f}" fill="#8b5cf6" rx="3"/>')
        if v_yes > 0:
            out.append(f'<text x="{cx + bar_w/2 + 2:.1f}" y="{y2-4:.1f}" text-anchor="middle" font-size="10" font-weight="bold" fill="#6d28d9">{v_yes:.1f}</text>')

        out.append(f'<text x="{cx:.1f}" y="{mt+ph+20}" text-anchor="middle" font-size="12" font-weight="bold" fill="#1e293b">{st.replace("stage", "S")}</text>')

    out.append("</svg>")
    return "\n".join(out)


def build_svg_command_usage(command_usage_rows):
    w, h = 880, 400
    ml, mr, mt, mb = 60, 25, 62, 55
    pw, ph = w - ml - mr, h - mt - mb

    target_cmds = [
        ("部位回転", "#2563eb"),
        ("掴む", "#10b981"),
        ("靴を履く", "#f97316"),
        ("while", "#8b5cf6"),
        ("繰り返し", "#ec4899"),
        ("もし", "#ef4444"),
    ]
    all_rows = {r["stageId"]: r for r in command_usage_rows if r["group"] == "全体クリア"}

    out = [svg_header(w, h, "ステージ別 主要命令・制御構文の使用率")]
    out.append(f'<text x="{w/2}" y="24" text-anchor="middle" font-size="16" font-weight="bold" fill="#0f172a">ステージ別 クリアコードにおける主要命令・構文の使用率 (%)</text>')

    lx = 135
    for cname, col in target_cmds:
        out.append(f'<rect x="{lx}" y="34" width="12" height="12" fill="{col}" rx="2"/>')
        out.append(f'<text x="{lx+16}" y="44" font-size="11" fill="#334155">{cname}</text>')
        lx += 105

    for pct in (0, 25, 50, 75, 100):
        y = mt + ph - (ph * pct / 100.0)
        out.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w-mr}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        out.append(f'<text x="{ml-8}" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#64748b">{pct}%</text>')

    out.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')
    out.append(f'<line x1="{ml}" y1="{mt+ph}" x2="{w-mr}" y2="{mt+ph}" stroke="#94a3b8" stroke-width="1.5"/>')

    group_w = pw / len(STAGE_ORDER)
    bw = max(6, (group_w - 14) / len(target_cmds))
    for i, st in enumerate(STAGE_ORDER):
        row = all_rows.get(st, {})
        start_x = ml + group_w * i + 7
        for ci, (cname, col) in enumerate(target_cmds):
            pct = float(row.get(f"use_{cname}_pct") or 0)
            bh = ph * pct / 100.0
            bx = start_x + ci * bw
            by = mt + ph - bh
            if bh > 0:
                out.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw-1.5:.1f}" height="{bh:.1f}" fill="{col}" rx="2"/>')
        cx = ml + group_w * (i + 0.5)
        out.append(f'<text x="{cx:.1f}" y="{mt+ph+20}" text-anchor="middle" font-size="12" font-weight="bold" fill="#1e293b">{st.replace("stage", "S")}</text>')
        out.append(f'<text x="{cx:.1f}" y="{mt+ph+35}" text-anchor="middle" font-size="10" fill="#64748b">n={row.get("cleared_users", 0)}</text>')

    out.append("</svg>")
    return "\n".join(out)


def build_svg_user_stage_heatmap(users_sorted, matrix_map):
    cell_w = 64
    cell_h = 34
    ml, mr, mt, mb = 110, 30, 62, 34
    w = ml + mr + cell_w * len(STAGE_ORDER)
    h = mt + mb + cell_h * max(1, len(users_sorted))

    out = [svg_header(w, h, "ユーザー×ステージ別 ヒント視聴回数とクリア状況")]
    out.append(f'<text x="{w/2}" y="24" text-anchor="middle" font-size="15" font-weight="bold" fill="#0f172a">ユーザー別 ヒント視聴回数とクリア状況の推移（数字＝ヒント回数 / ✓＝クリア）</text>')

    for j, st in enumerate(STAGE_ORDER):
        cx = ml + j * cell_w + cell_w / 2
        out.append(f'<text x="{cx:.1f}" y="48" text-anchor="middle" font-size="12" font-weight="bold" fill="#1e293b">{st.replace("stage", "S")}</text>')

    for i, uid in enumerate(users_sorted):
        ry = mt + i * cell_h
        out.append(f'<text x="{ml - 10}" y="{ry + cell_h/2 + 4:.1f}" text-anchor="end" font-size="12" font-weight="bold" fill="#0f172a">{html.escape(uid)}</text>')
        for j, st in enumerate(STAGE_ORDER):
            rx = ml + j * cell_w
            cell = matrix_map.get((uid, st))
            if not cell:
                fill = "#f8fafc"
                txt = "-"
                tcol = "#cbd5e1"
            else:
                hc = int(cell["hint_count"])
                cleared = cell["cleared"] == "True"
                if hc == 0:
                    fill = "#dcfce7" if cleared else "#f1f5f9"
                    tcol = "#166534" if cleared else "#475569"
                elif hc == 1:
                    fill = "#fef3c7"
                    tcol = "#92400e"
                elif hc <= 3:
                    fill = "#fde68a"
                    tcol = "#92400e"
                else:
                    fill = "#fca5a5"
                    tcol = "#7f1d1d"
                mark = "✓" if cleared else ""
                txt = f"{hc}{mark}"
            out.append(f'<rect x="{rx+2}" y="{ry+2}" width="{cell_w-4}" height="{cell_h-4}" fill="{fill}" stroke="#e2e8f0" rx="5"/>')
            out.append(f'<text x="{rx + cell_w/2:.1f}" y="{ry + cell_h/2 + 4:.1f}" text-anchor="middle" font-size="12" font-weight="bold" fill="{tcol}">{txt}</text>')

    out.append(f'<text x="{ml}" y="{h-10}" font-size="11" fill="#64748b">緑：ヒント0回でクリア ／ 黄〜赤：ヒント利用あり（回数が多いほど濃い） ／ -：未挑戦</text>')
    out.append("</svg>")
    return "\n".join(out)


def build_svg_user_dtw_trajectories(trajectories):
    # ヒント視聴があり、DTW点が2つ以上ある (userId, stageId) を最大9件プロット
    grouped = defaultdict(list)
    for row in trajectories:
        grouped[(row["userId"], row["stageId"])].append(row)

    candidates = []
    for key, steps in grouped.items():
        dtw_pts = [r for r in steps if r["event_kind"] == "run" and r["dtw_to_hint"] != ""]
        has_hint = any(r["event_kind"] == "hint" for r in steps)
        if has_hint and len(dtw_pts) >= 2:
            candidates.append((key, steps))

    candidates.sort(key=lambda x: (-len(x[1]), x[0]))
    selected = candidates[:9]

    cols = 3
    rows_cnt = max(1, math.ceil(len(selected) / cols))
    cw, ch = 290, 210
    w = cols * cw + 20
    h = 54 + rows_cnt * ch + 10

    out = [svg_header(w, h, "ユーザー別 ステージ内DTW距離とヒント視聴の推移")]
    out.append(f'<text x="{w/2}" y="24" text-anchor="middle" font-size="15" font-weight="bold" fill="#0f172a">ユーザー別：ステージ内でのDTW距離推移とヒント視聴タイミング（上位{len(selected)}例）</text>')
    out.append(f'<text x="{w/2}" y="42" text-anchor="middle" font-size="11" fill="#64748b">青線：DTW距離（小さいほどお手本に近い） ／ オレンジ破線(★)：ヒント視聴 ／ 緑丸：クリア</text>')

    if not selected:
        out.append(f'<text x="{w/2}" y="{h/2}" text-anchor="middle" font-size="13" fill="#64748b">推移を描画できるヒント利用データがまだありません</text></svg>')
        return "\n".join(out)

    for idx, ((uid, st), steps) in enumerate(selected):
        r_idx = idx // cols
        c_idx = idx % cols
        ox = 10 + c_idx * cw
        oy = 54 + r_idx * ch
        ml, mr, mt, mb = 44, 14, 28, 30
        pw, ph = cw - ml - mr - 8, ch - mt - mb - 8

        out.append(f'<rect x="{ox+4}" y="{oy+4}" width="{cw-8}" height="{ch-8}" fill="#f8fafc" stroke="#cbd5e1" rx="8"/>')
        out.append(f'<text x="{ox + cw/2:.1f}" y="{oy+20}" text-anchor="middle" font-size="12" font-weight="bold" fill="#0f172a">{html.escape(uid)} / {st}</text>')

        dtw_vals = [float(s["dtw_to_hint"]) for s in steps if s["dtw_to_hint"] != ""]
        max_d = max(dtw_vals) if dtw_vals else 100.0
        max_d = max(50.0, math.ceil(max_d / 50.0) * 50.0)
        total_steps = max(2, len(steps))

        gx0, gy0 = ox + ml, oy + mt
        gx1, gy1 = gx0 + pw, gy0 + ph
        out.append(f'<line x1="{gx0}" y1="{gy0}" x2="{gx0}" y2="{gy1}" stroke="#94a3b8" stroke-width="1"/>')
        out.append(f'<line x1="{gx0}" y1="{gy1}" x2="{gx1}" y2="{gy1}" stroke="#94a3b8" stroke-width="1"/>')
        out.append(f'<text x="{gx0-5}" y="{gy0+6}" text-anchor="end" font-size="9" fill="#64748b">{max_d:.0f}</text>')
        out.append(f'<text x="{gx0-5}" y="{gy1}" text-anchor="end" font-size="9" fill="#64748b">0</text>')

        line_pts = []
        run_dots = []
        for s_idx, s in enumerate(steps):
            px = gx0 + pw * (s_idx / (total_steps - 1)) if total_steps > 1 else gx0 + pw / 2
            if s["event_kind"] == "hint":
                out.append(f'<line x1="{px:.1f}" y1="{gy0}" x2="{px:.1f}" y2="{gy1}" stroke="#f59e0b" stroke-width="1.8" stroke-dasharray="3,2"/>')
                out.append(f'<text x="{px:.1f}" y="{gy0+10}" text-anchor="middle" font-size="11" fill="#d97706">★</text>')
            elif s["dtw_to_hint"] != "":
                val = float(s["dtw_to_hint"])
                py = gy1 - ph * (val / max_d)
                line_pts.append(f"{px:.1f},{py:.1f}")
                is_clear = s["goalResult"] == "ゴールした"
                run_dots.append((px, py, is_clear))

        if len(line_pts) >= 2:
            out.append(f'<polyline points="{" ".join(line_pts)}" fill="none" stroke="#2563eb" stroke-width="2.2"/>')
        for px, py, is_clear in run_dots:
            col = "#10b981" if is_clear else "#2563eb"
            r_sz = 4.5 if is_clear else 3.2
            out.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{r_sz}" fill="{col}" stroke="#ffffff" stroke-width="1.2"/>')

        out.append(f'<text x="{gx0 + pw/2:.1f}" y="{gy1+18}" text-anchor="middle" font-size="10" fill="#64748b">操作ステップ (1〜{len(steps)})</text>')

    out.append("</svg>")
    return "\n".join(out)


def build_html_report(meta, svgs):
    sections = []
    for title, fname, svg_code in svgs:
        sections.append(
            f'<section class="card"><h2>{html.escape(title)}</h2>'
            f'<p class="sub">ファイル: <code>{html.escape(fname)}</code></p>'
            f'<div class="chart-wrap">{svg_code}</div></section>'
        )
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<title>ログ分析レポート（ピクトグラムコーディング）</title>
<style>
  body {{ font-family: "Yu Gothic", "Meiryo", sans-serif; background: #f1f5f9; color: #0f172a; margin: 0; padding: 24px; }}
  .container {{ max-width: 1020px; margin: 0 auto; }}
  header {{ background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 18px 22px; margin-bottom: 20px; }}
  h1 {{ margin: 0 0 8px; font-size: 1.4rem; color: #1e3a8a; }}
  .meta {{ font-size: 0.9rem; color: #475569; line-height: 1.7; }}
  .card {{ background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 18px 22px; margin-bottom: 20px; }}
  .card h2 {{ margin: 0 0 4px; font-size: 1.1rem; color: #0f172a; }}
  .sub {{ margin: 0 0 12px; font-size: 0.82rem; color: #64748b; }}
  .chart-wrap {{ overflow-x: auto; text-align: center; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>ピクトグラムコーディング ログ分析レポート</h1>
    <div class="meta">
      対象ログCSV: <code>{html.escape(meta['csv_name'])}</code><br>
      対象ユーザー数: <strong>{meta['user_count']}名</strong> ／ 総ログ件数: <strong>{meta['total_rows']}件</strong>（実行 {meta['run_rows']}件・ヒント視聴 {meta['hint_rows']}件）<br>
      抽出条件: {html.escape(meta['filter_desc'])}
    </div>
  </header>
  {''.join(sections)}
</div>
</body>
</html>"""


def try_save_png_charts(out_dir, stage_summary, hint_pairs, command_usage_rows, users_sorted, matrix_map):
    """matplotlib が導入されている環境では PNG グラフも追加出力する。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        plt.rcParams["font.sans-serif"] = ["Yu Gothic", "Meiryo", "MS Gothic", "DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False
    except ImportError:
        return False

    # Fig 1: ステージ別クリア率 & ヒント利用率
    fig, ax = plt.subplots(figsize=(9, 4.5))
    labels = [r["stageId"].replace("stage", "S") for r in stage_summary]
    x = list(range(len(labels)))
    cr = [float(r["clear_rate_pct"] or 0) for r in stage_summary]
    hr = [float(r["hint_user_rate_pct"] or 0) for r in stage_summary]
    ax.bar([i - 0.18 for i in x], cr, width=0.35, label="クリア率 (%)", color="#2563eb")
    ax.bar([i + 0.18 for i in x], hr, width=0.35, label="ヒント利用率 (%)", color="#f59e0b")
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylim(0, 110)
    ax.set_ylabel("%")
    ax.set_title("ステージ別 クリア率・ヒント利用率")
    ax.legend()
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    fig.savefig(out_dir / "fig1_stage_overview.png", dpi=180)
    plt.close(fig)

    # Fig 2: ヒント前後DTW距離
    valid = [p for p in hint_pairs if p["dtw_before"] != "" and p["dtw_after"] != ""]
    if valid:
        fig, ax = plt.subplots(figsize=(7, 4.2))
        b_vals = [float(p["dtw_before"]) for p in valid]
        a_vals = [float(p["dtw_after"]) for p in valid]
        c_vals = [float(p["dtw_clear"]) for p in valid if p["dtw_clear"] != ""]
        data = [b_vals, a_vals] + ([c_vals] if c_vals else [])
        tick_labels = ["ヒント直前", "ヒント直後"] + (["クリア時"] if c_vals else [])
        ax.boxplot(data, tick_labels=tick_labels)
        ax.set_ylabel("DTW距離（小さいほどお手本に近い）")
        ax.set_title("ヒント閲覧前後のDTW距離の分布")
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        fig.tight_layout()
        fig.savefig(out_dir / "fig2_dtw_before_after.png", dpi=180)
        plt.close(fig)

    return True


def main():
    parser = argparse.ArgumentParser(
        description="ピクトグラムコーディングのログCSVを集計・可視化します。"
    )
    parser.add_argument(
        "csv_path",
        nargs="?",
        default=None,
        help="入力ログCSVファイル（省略時はフォルダ内の最新 pictgramming_logs_*.csv を自動選択）",
    )
    parser.add_argument(
        "--survey",
        default=None,
        help="Googleフォームからダウンロードした回答CSVのパス（アンケート回答者のIDだけを自動抽出＆結合）",
    )
    parser.add_argument(
        "--users",
        default=None,
        help="対象ユーザーIDをカンマ区切りで指定（例: --users U-12AB,U-34CD）",
    )
    parser.add_argument(
        "--since",
        default=None,
        help="この日時以降のログのみ抽出（日本時間、例: 2026-12-05 または 2026-12-05T13:00:00）",
    )
    parser.add_argument(
        "--out",
        default="analysis_output",
        help="結果の出力先フォルダ名（既定: analysis_output）",
    )
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    if args.csv_path:
        csv_file = Path(args.csv_path)
    else:
        candidates = sorted(base_dir.glob("pictgramming_logs_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not candidates:
            print("エラー: pictgramming_logs_*.csv が見つかりません。CSVファイルパスを指定してください。")
            sys.exit(1)
        csv_file = candidates[0]

    print(f"読み込み対象ログCSV: {csv_file}")
    raw_rows = read_csv_auto(csv_file)

    # 全ログから doc_id 辞書を作成（ヒント元コードはテストユーザー等のクリアログも参照できるようフィルタ前に構築）
    doc_by_id = {}
    for r in raw_rows:
        did = r.get("doc_id")
        if did:
            doc_by_id[did] = r

    # フィルタ条件の構築
    allowed_users = None
    survey_by_user = {}
    survey_headers = []
    filter_parts = []

    if args.survey:
        survey_path = Path(args.survey)
        survey_by_user, survey_headers = load_survey_csv(survey_path)
        allowed_users = set(survey_by_user.keys())
        filter_parts.append(f"アンケート回答者のみ（{survey_path.name}: {len(allowed_users)}名）")
        print(f"アンケートCSV読み込み完了: {len(allowed_users)}名 のIDを検出 ({sorted(allowed_users)})")

    if args.users:
        manual_users = set()
        for tok in args.users.split(","):
            uid = normalize_user_id(tok) or tok.strip()
            if uid:
                manual_users.add(uid)
        allowed_users = manual_users if allowed_users is None else (allowed_users & manual_users)
        filter_parts.append(f"指定ユーザー（{len(manual_users)}名）")

    since_dt = None
    if args.since:
        since_dt = parse_timestamp_jst(args.since)
        if since_dt is None:
            print(f"エラー: --since の日時形式が不正です: {args.since}")
            sys.exit(1)
        filter_parts.append(f"{since_dt.strftime('%Y-%m-%d %H:%M:%S')} (JST) 以降")

    # フィルタ適用
    rows = []
    for r in raw_rows:
        uid = r.get("userId", "").strip()
        stage = r.get("stageId", "").strip()
        if not uid or stage not in STAGE_ORDER:
            continue
        if allowed_users is not None and uid not in allowed_users:
            continue
        dt = parse_timestamp_jst(r.get("timestamp", ""))
        if since_dt is not None and (dt is None or dt < since_dt):
            continue
        r["_dt"] = dt
        r["_is_hint"] = r.get("eventType", "").strip() == "hint_view"
        r["_events"] = parse_events(r.get("events", ""))
        r["_cmds"] = extract_commands(r.get("sourceCode", "")) if not r["_is_hint"] else set()
        r["_lines"] = len(get_code_lines(r.get("sourceCode", ""))) if not r["_is_hint"] else 0
        rows.append(r)

    if not rows:
        print("エラー: 条件に一致するログが0件でした。フィルタ条件を確認してください。")
        sys.exit(1)

    # 時系列ソート
    rows.sort(key=lambda r: (r["userId"], STAGE_ORDER.index(r["stageId"]), r.get("timestamp", "")))

    groups = defaultdict(list)
    for r in rows:
        groups[(r["userId"], r["stageId"])].append(r)

    users_sorted = sorted({r["userId"] for r in rows})
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = base_dir / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------
    # 1. user_stage_matrix.csv & 2. hint_before_after.csv & 3. user_hint_trajectories.csv
    # ------------------------------------------------------------
    matrix_rows = []
    matrix_map = {}
    hint_before_after_rows = []
    trajectory_rows = []

    for uid in users_sorted:
        for st in STAGE_ORDER:
            grp = groups.get((uid, st), [])
            if not grp:
                continue

            runs = [r for r in grp if not r["_is_hint"]]
            hints = [r for r in grp if r["_is_hint"]]
            new_search_cnt = sum(1 for h in hints if h.get("hintActionType") == "new_search")
            replay_cnt = sum(1 for h in hints if h.get("hintActionType") == "replay")

            first_clear_idx = next((i for i, r in enumerate(grp) if (not r["_is_hint"] and r.get("goalResult") == "ゴールした")), None)
            cleared = first_clear_idx is not None
            clear_run = grp[first_clear_idx] if cleared else None

            if cleared:
                runs_to_clear = sum(1 for r in grp[: first_clear_idx + 1] if not r["_is_hint"])
                hints_before_clear = sum(1 for r in grp[:first_clear_idx] if r["_is_hint"])
                clear_elapsed = safe_float(clear_run.get("elapsedSeconds"))
                clear_cmds = sorted(clear_run["_cmds"])
                clear_lines = clear_run["_lines"]
            else:
                runs_to_clear = ""
                hints_before_clear = len(hints)
                clear_elapsed = ""
                clear_cmds = []
                clear_lines = ""

            err_cnt = sum(1 for r in runs if is_error_result(r.get("goalResult", "")))
            all_used_cmds = sorted({c for r in runs for c in r["_cmds"]})

            m_row = {
                "userId": uid,
                "nickname": next((r.get("nickname", "") for r in reversed(grp) if r.get("nickname")), ""),
                "stageId": st,
                "cleared": str(cleared),
                "total_runs": len(runs),
                "runs_to_clear": runs_to_clear,
                "error_runs": err_cnt,
                "hint_count": len(hints),
                "hints_before_clear": hints_before_clear,
                "hint_new_search": new_search_cnt,
                "hint_replay": replay_cnt,
                "clear_elapsed_sec": clear_elapsed if clear_elapsed != "" else "",
                "clear_code_lines": clear_lines,
                "clear_commands": ", ".join(clear_cmds),
                "all_used_commands": ", ".join(all_used_cmds),
            }
            matrix_rows.append(m_row)
            matrix_map[(uid, st)] = m_row

            # ヒント前後ペア抽出（連続ヒントは1塊にまとめて次の実行とペアリング）
            idx = 0
            while idx < len(grp):
                if not grp[idx]["_is_hint"]:
                    idx += 1
                    continue

                hint_block_start = idx
                while idx < len(grp) and grp[idx]["_is_hint"]:
                    idx += 1
                hint_block = grp[hint_block_start:idx]
                first_hint = hint_block[0]
                last_hint = hint_block[-1]

                before_run = next((grp[k] for k in range(hint_block_start - 1, -1, -1) if not grp[k]["_is_hint"]), None)
                after_run = next((grp[k] for k in range(idx, len(grp)) if not grp[k]["_is_hint"]), None)
                after_clear = next(
                    (grp[k] for k in range(idx, len(grp)) if (not grp[k]["_is_hint"] and grp[k].get("goalResult") == "ゴールした")),
                    None,
                )

                target_id = last_hint.get("targetHintLogId", "").strip()
                hint_src = doc_by_id.get(target_id)
                hint_src_events = parse_events(hint_src.get("events", "")) if hint_src else []
                hint_src_code = hint_src.get("sourceCode", "") if hint_src else ""

                # DTW計算（CSVに値があれば優先、なければeventsから同一アルゴリズムで再計算）
                dtw_before = safe_float(first_hint.get("scoreWhenHintViewed"))
                if dtw_before is None and before_run and hint_src_events:
                    dtw_before = calculate_dtw_score(before_run["_events"], hint_src_events, st)

                dtw_after = None
                if after_run:
                    if after_run.get("targetHintLogId", "").strip() == target_id:
                        dtw_after = safe_float(after_run.get("distanceToTargetHint"))
                    if dtw_after is None and hint_src_events:
                        dtw_after = calculate_dtw_score(after_run["_events"], hint_src_events, st)

                dtw_clear = None
                if after_clear:
                    if after_clear.get("targetHintLogId", "").strip() == target_id:
                        dtw_clear = safe_float(after_clear.get("distanceToTargetHint"))
                    if dtw_clear is None and hint_src_events:
                        dtw_clear = calculate_dtw_score(after_clear["_events"], hint_src_events, st)

                dtw_change = round(dtw_after - dtw_before, 1) if (dtw_before is not None and dtw_after is not None) else ""

                think_sec = ""
                if last_hint["_dt"] and after_run and after_run["_dt"]:
                    think_sec = round((after_run["_dt"] - last_hint["_dt"]).total_seconds(), 1)

                runs_to_clear_after = ""
                sec_to_clear_after = ""
                if after_clear:
                    clear_pos = grp.index(after_clear)
                    runs_to_clear_after = sum(1 for r in grp[idx : clear_pos + 1] if not r["_is_hint"])
                    if first_hint["_dt"] and after_clear["_dt"]:
                        sec_to_clear_after = round((after_clear["_dt"] - first_hint["_dt"]).total_seconds(), 1)

                before_code = before_run.get("sourceCode", "") if before_run else ""
                after_code = after_run.get("sourceCode", "") if after_run else ""
                lines_before = before_run["_lines"] if before_run else ""
                lines_after = after_run["_lines"] if after_run else ""
                lines_diff = (lines_after - lines_before) if (lines_before != "" and lines_after != "") else ""
                changed_lines = count_changed_lines(before_code, after_code) if (before_run and after_run) else ""

                if before_run and after_run:
                    before_cmds = before_run["_cmds"]
                    after_cmds = after_run["_cmds"]
                    added_cmds = sorted(after_cmds - before_cmds)
                    removed_cmds = sorted(before_cmds - after_cmds)
                else:
                    added_cmds = []
                    removed_cmds = []

                hint_before_after_rows.append({
                    "userId": uid,
                    "stageId": st,
                    "hint_doc_id": last_hint.get("doc_id", ""),
                    "hint_timestamp_jst": last_hint["_dt"].strftime("%Y-%m-%d %H:%M:%S") if last_hint["_dt"] else last_hint.get("timestamp", ""),
                    "hintActionType": last_hint.get("hintActionType", ""),
                    "consecutive_hints": len(hint_block),
                    "targetHintLogId": target_id,
                    "before_result": before_run.get("goalResult", "") if before_run else "",
                    "after_result": after_run.get("goalResult", "") if after_run else "",
                    "cleared_after_hint": str(after_clear is not None),
                    "runs_to_clear_after_hint": runs_to_clear_after,
                    "sec_to_clear_after_hint": sec_to_clear_after,
                    "think_seconds_after_hint": think_sec,
                    "dtw_before": round(dtw_before, 1) if dtw_before is not None else "",
                    "dtw_after": round(dtw_after, 1) if dtw_after is not None else "",
                    "dtw_clear": round(dtw_clear, 1) if dtw_clear is not None else "",
                    "dtw_change": dtw_change,
                    "lines_before": lines_before,
                    "lines_after": lines_after,
                    "lines_diff": lines_diff,
                    "changed_lines_count": changed_lines,
                    "added_commands": ", ".join(added_cmds),
                    "removed_commands": ", ".join(removed_cmds),
                    "before_code": before_code,
                    "after_code": after_code,
                    "hint_source_code": hint_src_code,
                })

            # ユーザー別のステージ内推移（ヒント利用があるペアを対象）
            if hints:
                # このユーザー×ステージで最初に参照したヒント元（または最新のヒント元）を基準にDTW推移を計算
                ref_target_id = next((h.get("targetHintLogId", "").strip() for h in hints if h.get("targetHintLogId")), "")
                ref_src = doc_by_id.get(ref_target_id)
                ref_events = parse_events(ref_src.get("events", "")) if ref_src else []

                prev_run_for_diff = None
                for step_i, r in enumerate(grp, start=1):
                    if r["_is_hint"]:
                        t_id = r.get("targetHintLogId", "").strip()
                        if t_id and t_id in doc_by_id:
                            ref_target_id = t_id
                            ref_events = parse_events(doc_by_id[t_id].get("events", ""))
                        trajectory_rows.append({
                            "userId": uid,
                            "stageId": st,
                            "step_no": step_i,
                            "timestamp_jst": r["_dt"].strftime("%Y-%m-%d %H:%M:%S") if r["_dt"] else r.get("timestamp", ""),
                            "event_kind": "hint",
                            "doc_id": r.get("doc_id", ""),
                            "hintActionType": r.get("hintActionType", ""),
                            "targetHintLogId": ref_target_id,
                            "goalResult": "",
                            "dtw_to_hint": r.get("scoreWhenHintViewed", ""),
                            "code_lines": "",
                            "changed_lines_from_prev": "",
                            "added_commands": "",
                        })
                    else:
                        dtw_val = None
                        if r.get("targetHintLogId", "").strip() == ref_target_id:
                            dtw_val = safe_float(r.get("distanceToTargetHint"))
                        if dtw_val is None and ref_events:
                            dtw_val = calculate_dtw_score(r["_events"], ref_events, st)

                        chg = count_changed_lines(prev_run_for_diff.get("sourceCode", ""), r.get("sourceCode", "")) if prev_run_for_diff else ""
                        add_c = sorted(r["_cmds"] - prev_run_for_diff["_cmds"]) if prev_run_for_diff else sorted(r["_cmds"])
                        trajectory_rows.append({
                            "userId": uid,
                            "stageId": st,
                            "step_no": step_i,
                            "timestamp_jst": r["_dt"].strftime("%Y-%m-%d %H:%M:%S") if r["_dt"] else r.get("timestamp", ""),
                            "event_kind": "run",
                            "doc_id": r.get("doc_id", ""),
                            "hintActionType": "",
                            "targetHintLogId": ref_target_id,
                            "goalResult": r.get("goalResult", ""),
                            "dtw_to_hint": round(dtw_val, 1) if dtw_val is not None else "",
                            "code_lines": r["_lines"],
                            "changed_lines_from_prev": chg,
                            "added_commands": ", ".join(add_c),
                        })
                        prev_run_for_diff = r

    # ------------------------------------------------------------
    # 4. summary_by_stage.csv
    # ------------------------------------------------------------
    stage_summary_rows = []
    for st in STAGE_ORDER:
        st_cells = [m for m in matrix_rows if m["stageId"] == st]
        st_runs = [r for r in rows if r["stageId"] == st and not r["_is_hint"]]
        st_hints = [r for r in rows if r["stageId"] == st and r["_is_hint"]]

        attempted = len(st_cells)
        cleared_cells = [m for m in st_cells if m["cleared"] == "True"]
        cleared_cnt = len(cleared_cells)
        hint_user_cnt = sum(1 for m in st_cells if int(m["hint_count"]) > 0)

        fail_counter = Counter(r.get("goalResult", "") for r in st_runs if r.get("goalResult") and r.get("goalResult") != "ゴールした")
        top_fails = " / ".join(f"{k}({v})" for k, v in fail_counter.most_common(3))

        stage_summary_rows.append({
            "stageId": st,
            "attempted_users": attempted,
            "cleared_users": cleared_cnt,
            "clear_rate_pct": round(100.0 * cleared_cnt / attempted, 1) if attempted else 0.0,
            "avg_runs_to_clear": mean_or_blank([safe_float(m["runs_to_clear"]) for m in cleared_cells], 2),
            "avg_clear_elapsed_sec": mean_or_blank([safe_float(m["clear_elapsed_sec"]) for m in cleared_cells], 1),
            "hint_users": hint_user_cnt,
            "hint_user_rate_pct": round(100.0 * hint_user_cnt / attempted, 1) if attempted else 0.0,
            "total_hint_views": len(st_hints),
            "hint_new_search": sum(1 for h in st_hints if h.get("hintActionType") == "new_search"),
            "hint_replay": sum(1 for h in st_hints if h.get("hintActionType") == "replay"),
            "total_runs": len(st_runs),
            "error_runs": sum(1 for r in st_runs if is_error_result(r.get("goalResult", ""))),
            "top_failures": top_fails,
        })

    # ------------------------------------------------------------
    # 5. summary_by_user.csv (+ summary_with_survey.csv)
    # ------------------------------------------------------------
    user_summary_rows = []
    for uid in users_sorted:
        u_cells = [m for m in matrix_rows if m["userId"] == uid]
        u_runs = [r for r in rows if r["userId"] == uid and not r["_is_hint"]]
        u_hints = [r for r in rows if r["userId"] == uid and r["_is_hint"]]
        cleared_stages = [m["stageId"] for m in u_cells if m["cleared"] == "True"]
        err_runs = sum(1 for r in u_runs if is_error_result(r.get("goalResult", "")))

        u_row = {
            "userId": uid,
            "nickname": next((m["nickname"] for m in reversed(u_cells) if m["nickname"]), ""),
            "attempted_stages": len(u_cells),
            "cleared_stages": len(cleared_stages),
            "total_runs": len(u_runs),
            "error_runs": err_runs,
            "error_rate_pct": round(100.0 * err_runs / len(u_runs), 1) if u_runs else 0.0,
            "total_hints": len(u_hints),
            "hint_new_search": sum(1 for h in u_hints if h.get("hintActionType") == "new_search"),
            "hint_replay": sum(1 for h in u_hints if h.get("hintActionType") == "replay"),
            "stages_with_hint": sum(1 for m in u_cells if int(m["hint_count"]) > 0),
        }
        for cmd in COMMAND_LIST:
            u_row[f"stages_using_{cmd}"] = sum(1 for m in u_cells if cmd in [c.strip() for c in m["all_used_commands"].split(",") if c.strip()])
        user_summary_rows.append(u_row)

    # ------------------------------------------------------------
    # 6. command_usage_by_stage.csv（全体クリア / ヒントなしクリア / ヒントありクリア）
    # ------------------------------------------------------------
    command_usage_rows = []
    for st in STAGE_ORDER:
        cleared_cells = [m for m in matrix_rows if m["stageId"] == st and m["cleared"] == "True"]
        buckets = [
            ("全体クリア", cleared_cells),
            ("ヒントなしクリア", [m for m in cleared_cells if int(m["hints_before_clear"]) == 0]),
            ("ヒントありクリア", [m for m in cleared_cells if int(m["hints_before_clear"]) > 0]),
        ]
        for grp_name, cells in buckets:
            cnt = len(cells)
            c_row = {
                "stageId": st,
                "group": grp_name,
                "cleared_users": cnt,
                "avg_runs_to_clear": mean_or_blank([safe_float(m["runs_to_clear"]) for m in cells], 2),
                "avg_clear_elapsed_sec": mean_or_blank([safe_float(m["clear_elapsed_sec"]) for m in cells], 1),
                "avg_clear_code_lines": mean_or_blank([safe_float(m["clear_code_lines"]) for m in cells], 1),
            }
            for cmd in COMMAND_LIST:
                used = sum(1 for m in cells if cmd in [c.strip() for c in m["clear_commands"].split(",") if c.strip()])
                c_row[f"use_{cmd}_users"] = used
                c_row[f"use_{cmd}_pct"] = round(100.0 * used / cnt, 1) if cnt else 0.0
            command_usage_rows.append(c_row)

    # CSV書き出し
    write_csv(out_dir / "summary_by_stage.csv", list(stage_summary_rows[0].keys()), stage_summary_rows)
    write_csv(out_dir / "summary_by_user.csv", list(user_summary_rows[0].keys()), user_summary_rows)
    write_csv(out_dir / "user_stage_matrix.csv", list(matrix_rows[0].keys()), matrix_rows)
    write_csv(out_dir / "command_usage_by_stage.csv", list(command_usage_rows[0].keys()), command_usage_rows)

    hint_ba_fields = [
        "userId", "stageId", "hint_doc_id", "hint_timestamp_jst", "hintActionType",
        "consecutive_hints", "targetHintLogId", "before_result", "after_result",
        "cleared_after_hint", "runs_to_clear_after_hint", "sec_to_clear_after_hint",
        "think_seconds_after_hint", "dtw_before", "dtw_after", "dtw_clear", "dtw_change",
        "lines_before", "lines_after", "lines_diff", "changed_lines_count",
        "added_commands", "removed_commands", "before_code", "after_code", "hint_source_code",
    ]
    write_csv(out_dir / "hint_before_after.csv", hint_ba_fields, hint_before_after_rows)

    traj_fields = [
        "userId", "stageId", "step_no", "timestamp_jst", "event_kind", "doc_id",
        "hintActionType", "targetHintLogId", "goalResult", "dtw_to_hint",
        "code_lines", "changed_lines_from_prev", "added_commands",
    ]
    write_csv(out_dir / "user_hint_trajectories.csv", traj_fields, trajectory_rows)

    if survey_by_user:
        merged_rows = []
        merged_fields = list(user_summary_rows[0].keys()) + [f"survey_{h}" for h in survey_headers]
        for u_row in user_summary_rows:
            m = dict(u_row)
            s_row = survey_by_user.get(u_row["userId"], {})
            for h_key in survey_headers:
                m[f"survey_{h_key}"] = s_row.get(h_key, "")
            merged_rows.append(m)
        write_csv(out_dir / "summary_with_survey.csv", merged_fields, merged_rows)

    # SVGグラフ & HTMLレポート出力
    svg_list = [
        ("1. ステージ別 クリア率・ヒント利用率", "fig1_stage_overview.svg", build_svg_stage_overview(stage_summary_rows)),
        ("2. ヒント閲覧前後のDTW距離変化", "fig2_dtw_before_after.svg", build_svg_dtw_before_after(hint_before_after_rows)),
        ("3. ステージ別 クリアまでの平均実行回数（ヒントなし vs あり）", "fig3_runs_by_hint.svg", build_svg_runs_by_hint(command_usage_rows)),
        ("4. ステージ別 主要命令・構文の使用率", "fig4_command_usage.svg", build_svg_command_usage(command_usage_rows)),
        ("5. ユーザー別 ステージごとのヒント視聴回数・クリア状況", "fig5_user_stage_hints.svg", build_svg_user_stage_heatmap(users_sorted, matrix_map)),
        ("6. ユーザー別 ステージ内DTW距離とヒント視聴タイミングの推移", "fig6_user_dtw_trajectories.svg", build_svg_user_dtw_trajectories(trajectory_rows)),
    ]
    for _, fname, svg_code in svg_list:
        (out_dir / fname).write_text(svg_code, encoding="utf-8")

    report_meta = {
        "csv_name": csv_file.name,
        "user_count": len(users_sorted),
        "total_rows": len(rows),
        "run_rows": sum(1 for r in rows if not r["_is_hint"]),
        "hint_rows": sum(1 for r in rows if r["_is_hint"]),
        "filter_desc": " ／ ".join(filter_parts) if filter_parts else "フィルタなし（全データ）",
    }
    (out_dir / "analysis_report.html").write_text(build_html_report(report_meta, svg_list), encoding="utf-8")

    png_ok = try_save_png_charts(out_dir, stage_summary_rows, hint_before_after_rows, command_usage_rows, users_sorted, matrix_map)

    print("==========================================")
    print(f"分析完了！出力先: {out_dir}")
    print(f"対象ユーザー: {len(users_sorted)}名 / 実行ログ: {report_meta['run_rows']}件 / ヒントログ: {report_meta['hint_rows']}件")
    print("出力CSV:")
    print("  - summary_by_stage.csv       (ステージ別集計)")
    print("  - summary_by_user.csv        (ユーザー別集計)")
    print("  - hint_before_after.csv      (ヒント閲覧前後の比較)")
    print("  - command_usage_by_stage.csv (ヒント有無別の命令使用率)")
    print("  - user_stage_matrix.csv      (ユーザー×ステージ推移表)")
    print("  - user_hint_trajectories.csv (ユーザー別のステージ内推移)")
    if survey_by_user:
        print("  - summary_with_survey.csv    (ユーザー別集計＋アンケート結合)")
    print("出力グラフ:")
    print("  - analysis_report.html       (ブラウザで全グラフを一覧表示)")
    print("  - fig1〜fig6_*.svg           (個別グラフ・Word/PowerPoint貼付可)")
    if png_ok:
        print("  - fig1〜fig2_*.png           (matplotlib PNG)")
    print("==========================================")


if __name__ == "__main__":
    main()

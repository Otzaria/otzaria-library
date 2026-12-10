#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""הערות סוף־עמוד → ספר `הערות על X` + `X_links.json`, עם בדיקת סדר, חוסרים וקישורים.

מקור טיפוסי (סריקה/OCR של ספר מודפס): בסוף כל עמוד מודפס בלוק

    <h2>הערות</h2>
    1) ברכות כו: 2) רמב"ם ה' ק"ש פ"א ה"א. 3) ...

ובגוף הטקסט סמנים `שמע1) ...`. הבלוק מוכנס לעיתים באמצע פסקה; הערה יכולה לגלוש
לבלוק הבא; המספור מתחיל מחדש בכל פרק/שער; ו־OCR משבש ספרות (`13` → `10`).

  python -X utf8 footnotes_to_sidecar.py build  "ספר - טקסט.txt" [--title "ספר"] [--out תיקייה]
  python -X utf8 footnotes_to_sidecar.py check  "ספר.txt" "הערות על ספר.txt" "ספר_links.json"

build  — מפרק את הבלוקים, מיישר את הסמנים בגוף מול ההערות (התאמה גלובלית, סובלנת
         לספרה שגויה / סמן חסר / סמן עודף / סמן שחוזר), מתקן מה שברור, ומוציא
         ספר + הערות + קישורים (`footnotes`, בלי `ref_2`) + דוח של כל מה שדורש עין.
         בסוף הריצה מופעלת אוטומטית הבדיקה של `check` על הפלט.
check  — בודק שלישייה קיימת (גם ספר מהמאגר): כל הערה מקושרת, כל סמן מקושר, התווית
         בגוף שווה לתווית בהערה, המספור רציף בתוך כל ריצה, אין שאריות `N)` ותגי `<i>`.
         מדמה את הצבירה של HearotCompanionMerge (כל הערה צורכת את הסמן השמאלי ביותר
         שטרם נצרך בשורה המקושרת). exit 1 על שגיאה.

הכללים המשפיעים: ADDING_BOOKS.md סעיפים 2–4; references/sidecars.md.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from array import array
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TAG_RE = re.compile(r"<[^>]+>")
HEADING_RE = re.compile(r"^\s*<\s*h[1-6]\b", re.I)
NOTES_WORD = "הערות"
COMPANION_PREFIX = "הערות על "
SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁾", "0123456789)")

# עלויות ההתאמה (ראו align())
C_MATCH, C_REPEAT, C_SUB_NEAR, C_SUB_FAR, C_INDEL = 0.0, 0.3, 1.0, 2.6, 1.2
REPEAT_WINDOW = 8
INSERT_MISSING_DEFAULT = True


# ───────────────────────── ניקוי והכנה ─────────────────────────

def balance_tag(s: str, tag: str) -> str:
    """מסיר תגי פתיחה/סגירה של `tag` שאין להם בן זוג באותה שורה."""
    rx = re.compile(rf"<(/?){tag}(?:\s[^>]*)?>", re.I)
    toks = list(rx.finditer(s))
    keep, stack = set(), []
    for k, m in enumerate(toks):
        if m.group(1) == "":
            stack.append(k)
        elif stack:
            keep.add(stack.pop())
            keep.add(k)
    if len(keep) == len(toks):
        return s
    out, last = [], 0
    for k, m in enumerate(toks):
        if k not in keep:
            out.append(s[last:m.start()])
            last = m.end()
    out.append(s[last:])
    return "".join(out)


def normalize_line(s: str) -> str:
    """סמן `<sup class=…>N</sup>` → `N)`, ספרות עיליות → רגילות, ניקוי שאריות `<i class=footnote>`."""
    s = s.replace("﻿", "").replace("\r", "")
    s = s.translate(SUPERSCRIPT)
    s = re.sub(r"<sup[^>]*>\s*(\*?\d{1,3})\s*\)?\s*([.:;,]*)\s*</sup>", r"\1)\2", s)
    s = re.sub(r"<sup[^>]*>\s*</sup>", "", s)
    s = re.sub(r"<small>\s*(\*?\d{1,3})\s*\)?\s*([.:;,]*)\s*</small>\)?", r"\1)\2", s)
    s = re.sub(r"<i(?:\s+class=[\"']footnote[\"'])?\s*>\s*</i>", "", s)
    s = re.sub(r"<i\s+class=[\"']footnote[\"']\s*>", "", s)
    s = balance_tag(s, "sup")
    s = balance_tag(s, "i")
    s = balance_tag(s, "small")
    s = re.sub(r"<sup\s+class=[\"']footnote-marker[\"']\s*>", "<sup>", s)
    return s


def is_header(line: str) -> bool:
    return TAG_RE.sub("", line).strip().strip(":") == NOTES_WORD


NOTE_START_RE = re.compile(r"^\s*(?:<[^>]*>\s*)*\*?\d{1,3}\)")


def find_blocks(lines: list[str]) -> list[tuple[int, list[int]]]:
    """[(שורת כותרת, [שורות תוכן])]. שורה ראשונה אחרי הכותרת תמיד שייכת; הבאות רק אם נראות כהערות."""
    blocks, i, n = [], 0, len(lines)
    while i < n:
        if not is_header(lines[i]):
            i += 1
            continue
        h, j = i, i + 1
        k = j
        while k < n and not lines[k].strip() and k - j < 2:
            k += 1
        content: list[int] = []
        if k < n and lines[k].strip() and not is_header(lines[k]) and (
            k == j or NOTE_START_RE.match(normalize_line(lines[k]))
        ):
            content.append(k)
            k += 1
            while k < n and lines[k].strip() and not is_header(lines[k]) and NOTE_START_RE.match(
                normalize_line(lines[k])
            ):
                content.append(k)
                k += 1
        blocks.append((h, content))
        i = max(k, h + 1)
    return add_headerless_blocks(lines, blocks)


def add_headerless_blocks(lines, blocks):
    """שורת הערות בלי כותרת «הערות»: פותחת ב־`N)` ויש בה לפחות שלושה מספרים עוקבים.
    הכותרת שלה שלילית (= אין כותרת): -(אינדקס שורה + 1)."""
    taken = set()
    for h, c in blocks:
        taken.add(h)
        taken.update(c)
    for i, l in enumerate(lines):
        if i in taken or not l.strip():
            continue
        t = normalize_line(l)
        if not NOTE_START_RE.match(t):
            continue
        nums = [int(x) for x in re.findall(r"(?:^|\s)\*?(\d{1,3})\)", t)]
        if len(nums) >= 3 and nums[1] == nums[0] + 1 and nums[2] == nums[1] + 1:
            blocks.append((-(i + 1), [i]))
            taken.add(i)
    blocks.sort(key=lambda b: b[1][0] if b[1] else abs(b[0]) - 1)
    return blocks


# ───────────────────────── פירוק הערות ─────────────────────────

NOTE_TOKEN_BARE = re.compile(r"(?:^|(?<=\s))()(\d{1,3})(?=\s|$)")
NOTE_TOKEN = re.compile(r"(?:^|(?<=\s))(\*?)(\d{1,3}|(?<=\*))\)")
GARBLED_NOTE = re.compile(r"(?<=[.:;]\s)([^\s\d<>()]{1})\)(?=\s)")


def unclosed_paren(s: str) -> bool:
    return s.count("(") > s.count(")")


@dataclass
class Note:
    kind: str           # 'n' | 'sn' | 's'
    val: int
    text: str
    orig_line: int      # 1-based, בקובץ המקור
    block: int
    label: str = ""
    links: list = field(default_factory=list)   # אינדקסי סמנים בגוף
    note: str = ""      # הערת תיקון לדוח

    def key(self) -> tuple[str, int]:
        return (self.kind, self.val)


def mk_label(kind: str, val: int) -> str:
    return {"n": str(val), "sn": f"*{val}", "s": "*"}[kind]


def parse_notes(lines: list[str], blocks, report: "Report", bare: bool = False) -> list[Note]:
    notes: list[Note] = []
    for b, (_h, content) in enumerate(blocks):
        if not content:
            report.warn(f"שורה {_h + 1}: בלוק הערות ריק (כותרת בלי תוכן)")
        for li in content:
            text = normalize_line(lines[li])
            text = TAG_RE.sub("", text) if "<" in text else text
            prev_end, toks = 0, []
            for m in (NOTE_TOKEN_BARE if bare else NOTE_TOKEN).finditer(text):
                if unclosed_paren(text[prev_end:m.start()]):
                    continue
                if bare:   # בלי סוגר אין סימן ברור: רק מספר שממשיך את הרצף (עד דילוג של 2) או פותח ב־1
                    last = next((n.val for n in reversed(notes) if n.kind == "n"), 0) if not toks else int(toks[-1].group(2))
                    if int(m.group(2)) not in (last + 1, last + 2, last + 3, 1):
                        continue
                toks.append(m)
                prev_end = m.end()
            # טקסט לפני האסימון הראשון = המשך של ההערה הקודמת (גלישה מעמוד)
            first_end = toks[0].start() if toks else len(text)
            lead = text[:first_end].strip()
            if lead:
                if notes:
                    notes[-1].text += " " + lead
                    notes[-1].note = (notes[-1].note + "; " if notes[-1].note else "") + "המשך מבלוק הבא חובר"
                else:
                    report.warn(f"שורה {li + 1}: טקסט הערה בלי מספר בתחילת הקובץ: «{lead[:30]}»")
            for k, m in enumerate(toks):
                end = toks[k + 1].start() if k + 1 < len(toks) else len(text)
                star, digits = m.group(1), m.group(2)
                if digits == "":
                    kind, val = "s", 0
                else:
                    kind, val = ("sn" if star else "n"), int(digits)
                notes.append(Note(kind, val, text[m.end():end].strip(), li + 1, b))
    repair_garbled_notes(notes, report)
    return notes


def repair_garbled_notes(notes: list[Note], report: "Report") -> None:
    """הערה שמספרה אבד ל־OCR (`צ)`): מפצל רק כשבדיוק מספר אחד חסר ברצף ויש מועמד אחד."""
    i = 0
    while i < len(notes) - 1:
        a, b = notes[i], notes[i + 1]
        if a.kind == b.kind == "n" and b.val - a.val == 2:
            cands = list(GARBLED_NOTE.finditer(a.text))
            if len(cands) == 1:
                m = cands[0]
                tail = a.text[m.end():].strip()
                a.text = a.text[:m.start()].strip()
                fixed = Note("n", a.val + 1, tail, a.orig_line, a.block,
                             note=f"מספר משובש «{m.group(1)})» שוחזר כ־{a.val + 1}")
                notes.insert(i + 1, fixed)
                report.fix(f"שורה {a.orig_line}: הערה {a.val + 1} שוחזרה (במקור «{m.group(1)})»)")
        i += 1


# ───────────────────────── סמנים בגוף ─────────────────────────

BODY_NUM = re.compile(r"(?<![\d(])(\*?)(\d{1,3})\)")
BODY_STAR = re.compile(r"(?<![\w(*])\*\)")
BODY_GARBLE = re.compile(r"(?<=[א-ת\"'])['`´׳]\)")


@dataclass
class Marker:
    kind: str
    val: int
    line: int           # אינדקס בשורות הגוף הסופיות (0-based)
    start: int
    end: int
    status: str = "spur"    # match | sub | repeat | repeat_same | spur | insert
    note_j: int | None = None
    label: str = ""
    orig_line: int = 0
    seg_page: int = 0


BODY_BARE = re.compile(r"(?<![\w\d<>/])(\d{1,3})(?![\w\d])(?!\s*[)\]])")


def find_markers(text: str, bare: bool = False) -> list[tuple[str, int, int, int]]:
    out = []
    if bare:   # סמן בלי סוגר: כל מספר עומד בגוף; ההתאמה לרצף ההערות תכריע מה סמן
        for m in BODY_BARE.finditer(text):
            pre = text[max(0, m.start() - 40):m.start()]
            if pre.rfind("(") > pre.rfind(")") or pre.rfind("[") > pre.rfind("]"):
                continue
            out.append(("n", int(m.group(1)), m.start(), m.end()))
        return out
    for m in BODY_NUM.finditer(text):
        pre = text[max(0, m.start() - 40):m.start()]
        if pre.rfind("(") > pre.rfind(")") and "(" in pre:
            continue  # בתוך סוגריים: "(ברכות 5)"
        kind = "sn" if m.group(1) else "n"
        out.append((kind, int(m.group(2)), m.start(), m.end()))
    for m in BODY_STAR.finditer(text):
        out.append(("s", 0, m.start(), m.end()))
    out.sort(key=lambda x: x[2])
    return out


# ───────────────────────── התאמה גלובלית ─────────────────────────

def near(a: int, b: int) -> bool:
    sa, sb = str(a), str(b)
    if sa == sb:
        return True
    if len(sa) == len(sb):
        d = [i for i in range(len(sa)) if sa[i] != sb[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1 and sa[d[0]] == sb[d[1]] and sa[d[1]] == sb[d[0]])
    if abs(len(sa) - len(sb)) == 1:
        s, l = (sa, sb) if len(sa) < len(sb) else (sb, sa)
        return any(l[:i] + l[i + 1:] == s for i in range(len(l)))
    return False


def align(B: list[int], N: list[int]) -> list[tuple]:
    """התאמה גלובלית של רצף סמני הגוף B לרצף ההערות N. מחזיר פעולות לפי הסדר:
    ('match'|'sub', i, j) · ('repeat', i, j_ref) · ('spur', i) · ('miss', j)."""
    n, m = len(B), len(N)
    INF = 1e18
    W = max(250, abs(n - m) + 200)
    cost = [array("d", [INF]) * (m + 1) for _ in range(n + 1)]
    op = [bytearray(m + 1) for _ in range(n + 1)]   # 1 match/sub, 2 spur/repeat, 3 miss
    cost[0][0] = 0.0
    recent = [None] * (m + 2)

    def rec(j):
        if recent[j] is None:
            recent[j] = set(N[max(0, j - REPEAT_WINDOW):j])
        return recent[j]

    for i in range(n + 1):
        lo, hi = max(0, i - W), min(m, i + W)
        ci, cp = cost[i], (cost[i - 1] if i else None)
        for j in range(lo, hi + 1):
            if i == 0 and j == 0:
                continue
            best, bo = INF, 0
            if i and j and cp[j - 1] < INF:
                a, b = B[i - 1], N[j - 1]
                c = cp[j - 1] + (C_MATCH if a == b else C_SUB_NEAR if near(a, b) else C_SUB_FAR)
                if c < best:
                    best, bo = c, 1
            if i and cp[j] < INF:
                c = cp[j] + (C_REPEAT if B[i - 1] in rec(j) else C_INDEL)
                if c < best:
                    best, bo = c, 2
            if j and ci[j - 1] < INF:
                c = ci[j - 1] + C_INDEL
                if c < best:
                    best, bo = c, 3
            ci[j], op[i][j] = best, bo
    ops, i, j = [], n, m
    while i or j:
        o = op[i][j]
        if o == 1:
            ops.append(("match" if B[i - 1] == N[j - 1] else "sub", i - 1, j - 1))
            i, j = i - 1, j - 1
        elif o == 2:
            if B[i - 1] in rec(j):
                jr = max(k for k in range(max(0, j - REPEAT_WINDOW), j) if N[k] == B[i - 1])
                ops.append(("repeat", i - 1, jr))
            else:
                ops.append(("spur", i - 1))
            i -= 1
        elif o == 3:
            ops.append(("miss", j - 1))
            j -= 1
        else:  # לא אמור לקרות
            raise RuntimeError("מסלול התאמה שבור")
    ops.reverse()
    return ops


# ───────────────────────── דוח ─────────────────────────

class Report:
    def __init__(self):
        self.sections: dict[str, list[str]] = {"error": [], "warn": [], "fix": [], "info": []}

    def error(self, m): self.sections["error"].append(m)
    def warn(self, m): self.sections["warn"].append(m)
    def fix(self, m): self.sections["fix"].append(m)
    def info(self, m): self.sections["info"].append(m)

    def render(self, title: str) -> str:
        names = {"error": "שגיאות (חוסמות מיזוג)", "warn": "דורש בדיקה ידנית",
                 "fix": "תוקן אוטומטית", "info": "מידע"}
        out = [f"# דוח הערות — {title}", ""]
        for k in ("error", "warn", "fix", "info"):
            out.append(f"## {names[k]}: {len(self.sections[k])}")
            out.extend(f"- {x}" for x in self.sections[k])
            out.append("")
        return "\n".join(out)


def snippet(text: str, pos: int, w: int = 22) -> str:
    return TAG_RE.sub("", text[max(0, pos - w):pos + w]).replace("\n", " ")


# ───────────────────────── בנייה ─────────────────────────

SENT_END = ".:;?!׃"


def ends_sentence(s: str) -> bool:
    t = re.sub(r"(?:<[^>]+>|\s|\d{1,3}\)|\*)+$", "", s)
    return t[-1:] in SENT_END if t else True


def starts_new_paragraph(s: str) -> bool:
    return bool(re.match(r"\s*<(b|h\d|strong|big)\b", s, re.I)) or not s.strip()


def build(src: Path, title: str, out_dir: Path, join: bool, insert_missing: bool, demote: int, bare: bool = False) -> int:
    raw = src.read_text(encoding="utf-8-sig").split("\n")
    raw = [l.rstrip("\r") for l in raw]
    report = Report()
    blocks = find_blocks(raw)
    in_block = set()
    for h, content in blocks:
        if h >= 0:
            in_block.add(h)
        in_block.update(content)
    notes = parse_notes(raw, blocks, report, bare)

    # שורות גוף: לפי הסדר, עם חיבור פסקאות שנקטעו בידי בלוק הערות
    bi = 0
    starts = sorted(h if h >= 0 else c[0] for h, c in blocks)
    body: list[dict] = []   # {segs:[(orig_line, text, page)], }
    last_kept = None
    blocks_seen = 0
    for i, l in enumerate(raw):
        while bi < len(starts) and starts[bi] < i:
            bi += 1
        blocks_seen = bi
        if i in in_block or not l.strip():
            continue
        text = normalize_line(l).strip()
        if not TAG_RE.sub("", text).strip():
            report.info(f"שורה {i + 1}: שורה בלי טקסט (שאריות תגיות) נמחקה")
            continue
        if demote and HEADING_RE.match(text) and (
                len(TAG_RE.sub("", text)) > demote
                or (len(TAG_RE.sub("", text)) > 80 and find_markers(TAG_RE.sub("", text), bare))):
            text = re.sub(r"^\s*<\s*h[1-6][^>]*>|</\s*h[1-6]\s*>\s*$", "", text, flags=re.I).strip()
            report.fix(f"שורה {i + 1}: כותרת ארוכה (>{demote} תווים, או >80 עם סמן הערה) — פסקה שסומנה בטעות ככותרת — הוחזרה לשורת טקסט")
        passed_block = last_kept is not None and any(last_kept < h < i for h in starts)
        if join and passed_block and body and not ends_sentence(body[-1]["segs"][-1][1]) \
                and not starts_new_paragraph(text) and not HEADING_RE.match(text) \
                and not HEADING_RE.match(body[-1]["segs"][-1][1]):
            body[-1]["segs"].append((i + 1, text, blocks_seen))
            report.info(f"שורה {i + 1}: חוברה לפסקה הקודמת (נקטעה בידי בלוק הערות)")
        else:
            body.append({"segs": [(i + 1, text, blocks_seen)]})
        last_kept = i
    for b in body:
        b["text"] = " ".join(s[1] for s in b["segs"])
        b["orig"] = b["segs"][0][0]

    # סמנים
    markers: list[Marker] = []
    for li, b in enumerate(body):
        off = 0
        bounds = []
        for (ol, st, page) in b["segs"]:
            bounds.append((off, off + len(st), page, ol))
            off += len(st) + 1
        for kind, val, s, e in find_markers(b["text"], bare):
            pg, ol = next(((p, o) for (a, z, p, o) in bounds if a <= s <= z), (0, b["orig"]))
            markers.append(Marker(kind, val, li, s, e, orig_line=ol, seg_page=pg))

    # התאמה לפי סוג
    last_label: dict[str, int] = {}
    bare_ignored = 0
    # כוכבית בצד מספר (`*53)`) היא לרוב רעש OCR של אותו רצף, ולכן n ו־sn הם רצף אחד;
    # התווית בפלט היא תמיד התווית של ההערה עצמה. `*)` בלי מספר הוא רצף נפרד.
    for kind, group in (("n", ("n", "sn")), ("s", ("s",))):
        mi = [k for k, m in enumerate(markers) if m.kind in group]
        ni = [k for k, n in enumerate(notes) if n.kind in group]
        if not mi and not ni:
            continue
        ops = align([markers[k].val for k in mi], [notes[k].val for k in ni])
        near_vals = neighbour_values(ops, [notes[k].val for k in ni])
        for t, o in enumerate(ops):
            if o[0] in ("match", "sub"):
                mk, nt = markers[mi[o[1]]], notes[ni[o[2]]]
                lab = nt.val
                if o[0] == "sub":
                    e = last_label.get(kind, 0) + 1
                    lab = mk.val if mk.val == e else nt.val
                    which = "הערה" if lab == mk.val else "סמן בגוף"
                    report.fix(f"שורה {mk.orig_line}: סמן «{mk.val})» הותאם להערה {nt.val} (שורה {nt.orig_line}) — תוקן {which} → {lab} · …{snippet(body[mk.line]['text'], mk.start)}…")
                    if lab != nt.val:
                        nt.note = f"מספר ההערה תוקן {nt.val}→{lab}"
                        nt.val = lab
                mk.status, mk.note_j, mk.val = o[0], ni[o[2]], lab
                nt.links.append(mi[o[1]])
                last_label[kind] = lab
            elif o[0] == "repeat":
                mk = markers[mi[o[1]]]
                mk.status, mk.note_j = "repeat", ni[o[2]]
            elif o[0] == "spur":
                mk = markers[mi[o[1]]]
                lo_v, hi_v = near_vals[t]
                why = ("ההערה עצמה חסרה בבלוק ההערות (נשמטה במקור/ב־OCR)" if lo_v is not None and hi_v is not None and lo_v < mk.val < hi_v
                       else "אין הערה מתאימה")
                if bare and why == "אין הערה מתאימה":
                    bare_ignored += 1   # מספר רגיל בטקסט
                    continue
                report.warn(f"שורה {mk.orig_line}: סמן «{mk.val})» בגוף — {why}; נשאר כמספר חשוף · …{snippet(body[mk.line]['text'], mk.start)}…")
            else:
                nt = notes[ni[o[1]]]
                nt.note = (nt.note + "; " if nt.note else "") + "אין סמן בגוף"
                nt.links = []
        # הערות בלי סמן: ניסיון לאתר סמן משובש `')` בטווח, אחרת הוספה בסוף העמוד
        orphan = [k for k in ni if not notes[k].links]
        if orphan:
            place_missing(orphan, ni, notes, markers, body, report, insert_missing, kind)

    if bare_ignored:
        report.info(f"מצב מספרים חשופים: {bare_ignored} מספרים בגוף לא הותאמו להערה והושארו כטקסט רגיל")
    # תווית הסמן = תווית ההערה שאליה הותאם
    for mk in markers:
        if mk.note_j is not None:
            mk.kind, mk.val = notes[mk.note_j].kind, notes[mk.note_j].val
    # בדיקת היגיון: הערה צריכה להיות בבלוק של העמוד שבו הסמן (או סמוך לו — גלישה)
    for nt in notes:
        for mi in nt.links:
            mk = markers[mi]
            if mk.status in ("match", "sub") and abs(nt.block - mk.seg_page) >= 2:
                report.warn(f"שורה {mk.orig_line}: הסמן «{mk_label(nt.kind, nt.val)}» הותאם להערה בשורה {nt.orig_line}, "
                            f"{abs(nt.block - mk.seg_page)} עמודים ממנו — בדוק התאמה")
    # סמנים חוזרים: קישור רק מקו אחר מהקו שכבר מקושר
    for mk in markers:
        if mk.status == "repeat":
            nt = notes[mk.note_j]
            if any(markers[x].line == mk.line for x in nt.links):
                mk.status = "repeat_same"
                report.info(f"שורה {mk.orig_line}: סמן חוזר «{mk.val})» באותה שורה של ההערה — נשאר סמן בלי קישור נוסף")
            else:
                nt.links.append(markers.index(mk))
    # הכנת פלט
    render_outputs(title, out_dir, body, notes, markers, report, blocks, raw)
    return 0


def neighbour_values(ops, nvals):
    """לכל פעולה: (ערך ההערה המותאמת האחרונה לפניה, הראשונה אחריה) — לזיהוי הערה שחסרה בין שתיים."""
    prev, out = None, []
    for o in ops:
        out.append([prev, None])
        if o[0] in ("match", "sub"):
            prev = nvals[o[2]]
    nxt = None
    for t in range(len(ops) - 1, -1, -1):
        out[t][1] = nxt
        if ops[t][0] in ("match", "sub"):
            nxt = nvals[ops[t][2]]
    return out


def place_missing(orphan, ni, notes, markers, body, report, insert_missing, kind):
    """הערה בלי סמן. מחפש `')` משובש בין שכניה; אחרת מכניס סמן בסוף העמוד (או לפני הסמן הבא)."""
    pos_in_ni = {k: p for p, k in enumerate(ni)}
    for k in orphan:
        nt = notes[k]
        p = pos_in_ni[k]
        prev = next((notes[x] for x in reversed(ni[:p]) if notes[x].links), None)
        nxt = next((notes[x] for x in ni[p + 1:] if notes[x].links), None)
        prev_m = markers[prev.links[-1]] if prev else None
        next_m = markers[nxt.links[0]] if nxt else None
        lo = (prev_m.line, prev_m.end) if prev_m else (0, 0)
        hi = (next_m.line, next_m.start) if next_m else (len(body) - 1, len(body[-1]["text"]))
        # 1. סמן משובש
        for li in range(lo[0], hi[0] + 1):
            t = body[li]["text"]
            for g in BODY_GARBLE.finditer(t):
                pre = t[max(0, g.start() - 40):g.start()]
                if nt.kind == "s" or pre.rfind("(") > pre.rfind(")") or pre.rfind("[") > pre.rfind("]"):
                    continue
                if (li, g.start()) >= lo and (li, g.start()) <= hi and not any(
                        m.line == li and m.start <= g.start() < m.end for m in markers):
                    mk = Marker(nt.kind, nt.val, li, g.start(), g.end(), "sub", k, mk_label(nt.kind, nt.val),
                                body[li]["segs"][0][0])
                    markers.append(mk)
                    nt.links.append(len(markers) - 1)
                    nt.note = "סמן משובש בגוף שוחזר"
                    report.fix(f"שורה {mk.orig_line}: סמן משובש «{g.group(0)}» שוחזר כהערה {nt.val} (שורה {nt.orig_line}) · …{snippet(t, g.start())}…")
                    break
            if nt.links:
                break
        if nt.links:
            continue
        if not insert_missing:
            report.error(f"שורה {nt.orig_line}: להערה {mk_label(nt.kind, nt.val)} אין סמן בגוף — לא מקושרת")
            continue
        # 2. הוספה: סוף העמוד של בלוק ההערה, אלא אם הסמן הבא באותו עמוד
        page_lines = [i for i, b in enumerate(body) if any(s[2] == nt.block for s in b["segs"])]
        pend = None
        if page_lines:
            li = page_lines[-1]
            pend = (li, len(body[li]["text"].rstrip()))
        pos = pend
        if next_m is not None and pend is not None and (next_m.line, next_m.start) <= pend and \
                (next_m.line, next_m.start) >= lo:
            pos = (next_m.line, next_m.start)
        if pos is None:
            pos = hi
        mk = Marker(nt.kind, nt.val, pos[0], pos[1], pos[1], "insert", k, mk_label(nt.kind, nt.val),
                    body[pos[0]]["segs"][0][0])
        markers.append(mk)
        nt.links.append(len(markers) - 1)
        nt.note = "סמן הוכנס אוטומטית"
        report.warn(f"שורה {nt.orig_line}: להערה {mk_label(nt.kind, nt.val)} לא נמצא סמן בגוף — הוכנס סמן בשורה {mk.orig_line} "
                    f"(בדוק מיקום) · …{snippet(body[pos[0]]['text'], pos[1])}…")


def apply_markers(body, markers):
    per_line: dict[int, list[Marker]] = {}
    for mk in markers:
        if mk.status in ("match", "sub", "repeat", "repeat_same", "insert"):
            per_line.setdefault(mk.line, []).append(mk)
    out = []
    for li, b in enumerate(body):
        t = b["text"]
        edits = []
        trimmed_start: dict[int, int] = {}   # התחלה גולמית של סמן → התחלה אחרי הסרת הרווחים שלפניו
        for mk in per_line.get(li, []):
            if mk.status == "insert":
                continue
            s, e = mk.start, mk.end
            while s > 0 and t[s - 1] == " ":
                s -= 1
            e2 = e
            m = re.match(r"\s+(?=[.,:;!?)\]])", t[e:])
            if m:
                e2 = e + m.end()
            trimmed_start[mk.start] = s
            edits.append((s, e2, f"<sup>{mk_label(mk.kind, mk.val)}</sup>", 1, mk.start))
        for seq, mk in enumerate(x for x in per_line.get(li, []) if x.status == "insert"):
            p = trimmed_start.get(mk.start, mk.start)   # לפני הסמן הבא, לא בתוך הטווח שהוא מחליף
            edits.append((p, p, f"<sup>{mk.label}</sup>", 0, seq))
        # מהסוף להתחלה; הכנסות באותה נקודה — הנמוכה ראשונה בקריאה
        edits.sort(key=lambda x: (x[0], x[3], x[4]), reverse=True)
        for s, e, rep, _k, _q in edits:
            t = t[:s] + rep + t[e:]
        out.append(t)
    return out


def render_outputs(title, out_dir, body, notes, markers, report, blocks, raw):
    out_dir.mkdir(parents=True, exist_ok=True)
    base_lines = apply_markers(body, markers)
    for k, m in enumerate(markers):
        m.label = mk_label(m.kind, m.val)

    note_lines: list[str] = []   # בלי <h1> (ראו references/book-file.md §2ב): שורה N = הערה N
    note_line_no: dict[int, int] = {}
    for k, nt in enumerate(notes):
        nt.label = mk_label(nt.kind, nt.val)
        text = re.sub(r"\s+", " ", nt.text).strip()
        if not text:
            report.error(f"שורה {nt.orig_line}: הערה {nt.label} ריקה — מיזוג ייפסל (linked blank note line)")
        note_lines.append(f"<sup>{nt.label}</sup> {text}".rstrip())
        note_line_no[k] = len(note_lines)

    links = []
    for k, nt in enumerate(notes):
        for mi in nt.links:
            mk = markers[mi]
            if mk.status in ("repeat_same",):
                continue
            if HEADING_RE.match(body[mk.line]["text"]):
                report.warn(f"שורה {mk.orig_line}: הסמן {mk.label} בשורת כותרת — הקישור ידולג באפליקציה")
            links.append({"line_index_1": mk.line + 1, "line_index_2": note_line_no[k],
                          "heRef_2": "הערות", "path_2": f"{COMPANION_PREFIX}{title}.txt",
                          "Conection Type": "footnotes"})
    # לפי שורת ההערה: קישורי מקור לאותה הערה (סמן חוזר) חייבים להיות רצופים בקובץ
    links.sort(key=lambda d: (d["line_index_2"], d["line_index_1"]))

    # בלוקי עמוד שנשארו בלי שום הערה / שורות הערות תועות בגוף
    for li, b in enumerate(body):
        if len(re.findall(r"(?:^|\s)\d{1,3}\)", b["text"])) >= 4 and NOTE_START_RE.match(b["text"]):
            report.warn(f"שורה {b['orig']}: נראית כשורת הערות שנשארה בגוף (בלי כותרת «הערות»)")

    # רצפי מספור בהערות
    seq_report(notes, report)

    out_dir.joinpath(f"{title}.txt").write_text("\n".join(base_lines) + "\n", encoding="utf-8", newline="\n")
    out_dir.joinpath(f"{COMPANION_PREFIX}{title}.txt").write_text("\n".join(note_lines) + "\n", encoding="utf-8", newline="\n")
    out_dir.joinpath(f"{title}_links.json").write_text(
        json.dumps(links, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    st = Counter(m.status for m in markers)
    report.info(f"שורות גוף: {len(base_lines)} · הערות: {len(notes)} · בלוקי הערות: {len(blocks)} · קישורים: {len(links)}")
    report.info("סמנים בגוף לפי סטטוס: " + ", ".join(f"{k}={v}" for k, v in sorted(st.items())))
    issues = check_files(out_dir / f"{title}.txt", out_dir / f"{COMPANION_PREFIX}{title}.txt",
                         out_dir / f"{title}_links.json")
    # הדוח של build כבר מפרט סמנים עודפים/דילוגים — לא חוזרים עליהם מהבדיקה הסופית
    dup = re.compile(r"^(ספר שורה \d+: (הסמן|שאריות)|קישור \d+: שורת מקור)")
    for lvl, msg in issues:
        if dup.match(msg):
            continue
        {"error": report.error, "warn": report.warn, "info": report.info}[lvl]("[בדיקה סופית] " + msg)
    (out_dir / f"{title} - דוח הערות.md").write_text(report.render(title), encoding="utf-8", newline="\n")
    print(f"נכתבו: {title}.txt ({len(base_lines)} שורות), {COMPANION_PREFIX}{title}.txt ({len(note_lines)} שורות), "
          f"{title}_links.json ({len(links)} קישורים)")
    print(f"דוח: {len(report.sections['error'])} שגיאות · {len(report.sections['warn'])} לבדיקה ידנית · "
          f"{len(report.sections['fix'])} תיקונים אוטומטיים")
    print(f"הדוח המלא: {out_dir / (title + ' - דוח הערות.md')}")


def seq_report(notes: list[Note], report: Report):
    """דילוגים/חזרות/ריצות במספור ההערות (אחרי תיקונים)."""
    prev: dict[str, Note | None] = {}
    runs: dict[str, list[list[int]]] = {}
    for nt in notes:
        if nt.kind == "s":
            continue
        key = "n"   # גם `*N` באותו רצף (ראו build)
        p = prev.get(key)
        if p is None or (nt.val == 1 and p.val != 0):
            runs.setdefault(key, []).append([nt.val, nt.val])
        elif nt.val == p.val + 1:
            runs[key][-1][1] = nt.val
        elif nt.val == p.val and nt.kind != p.kind:
            pass   # `4` ו־`*4` ברצף: כוכבית של OCR/נוסחה — לא חריגה
        elif nt.val > p.val + 1:
            report.warn(f"שורה {nt.orig_line}: דילוג במספור ההערות {mk_label(p.kind, p.val)}→{mk_label(nt.kind, nt.val)} "
                        f"(חסרות {nt.val - p.val - 1}) · {nt.text[:30]}")
            runs[key][-1][1] = nt.val
        else:
            report.warn(f"שורה {nt.orig_line}: מספור הערות חוזר/יורד {mk_label(p.kind, p.val)}→{mk_label(nt.kind, nt.val)} · {nt.text[:30]}")
            runs[key].append([nt.val, nt.val])
        prev[key] = nt
    for kind, rs in runs.items():
        report.info(f"ריצות מספור ({kind}): {len(rs)} — " + ", ".join(f"{a}–{b}" for a, b in rs[:40]) + (" …" if len(rs) > 40 else ""))


# ───────────────────────── בדיקה ─────────────────────────

SUP_RE = re.compile(r"<sup>(\*?\d{1,3}|\*)</sup>")
NOTE_LINE_RE = re.compile(r"^<sup>(\*?\d{1,3}|\*)</sup>\s*(.*)$")


def check_files(base: Path, notes_p: Path, links_p: Path) -> list[tuple[str, str]]:
    issues: list[tuple[str, str]] = []
    E = lambda m: issues.append(("error", m))
    W = lambda m: issues.append(("warn", m))
    bl = base.read_text(encoding="utf-8-sig").split("\n")
    nl = notes_p.read_text(encoding="utf-8-sig").split("\n")
    if bl and bl[-1] == "":
        bl.pop()
    if nl and nl[-1] == "":
        nl.pop()
    links = json.loads(links_p.read_text(encoding="utf-8-sig"))

    labels: dict[int, str] = {}
    for i, l in enumerate(nl, 1):
        if not l.strip():
            E(f"הערות שורה {i}: שורה ריקה")
            continue
        if HEADING_RE.match(l):
            continue
        if re.search(r"<\s*/?i[\s>]", l, re.I):
            E(f"הערות שורה {i}: תג <i> בהערה (פוסל מיזוג)")
        m = NOTE_LINE_RE.match(l)
        if not m:
            E(f"הערות שורה {i}: שורה שאינה פותחת ב־<sup>N</sup>")
            continue
        if not m.group(2).strip():
            E(f"הערות שורה {i}: הערה {m.group(1)} בלי טקסט (linked blank note line)")
        labels[i] = m.group(1)

    for i, l in enumerate(bl, 1):
        if 'class="footnote' in l:
            E(f"ספר שורה {i}: class=footnote בשורת בסיס (פוסל מיזוג)")
        if re.search(r"(?:^|[^\d(])\*?\d{1,3}\)\s", l) and not HEADING_RE.match(l):
            stray = re.findall(r"(?:^|[^\d(])(\*?\d{1,3}\))", l)
            if stray:
                W(f"ספר שורה {i}: שאריות סמן טקסטואלי {stray[:3]}")

    by_src: dict[int, list[dict]] = {}
    seen_pairs = set()
    ids_targets = set()
    for k, ln in enumerate(links):
        miss = {"line_index_1", "line_index_2", "heRef_2", "path_2", "Conection Type"} - set(ln)
        if miss:
            E(f"קישור {k}: חסרים שדות {sorted(miss)}")
            continue
        if ln["Conection Type"] != "footnotes":
            E(f"קישור {k}: טיפוס {ln['Conection Type']!r} במקום footnotes")
        if "ref_2" in ln:
            E(f"קישור {k}: ref_2 אסור ליעד מקומי")
        if "line_index_1_end" in ln or "line_index_2_end" in ln or "start" in ln:
            E(f"קישור {k}: טווח/עוגן־מילה פוסלים מיזוג")
        a, b = ln["line_index_1"], ln["line_index_2"]
        if not (1 <= a <= len(bl)) or not (1 <= b <= len(nl)):
            E(f"קישור {k}: מספר שורה מחוץ לקובץ ({a},{b})")
            continue
        if b not in labels:
            E(f"קישור {k}: שורת היעד {b} אינה הערה")
            continue
        if (a, b) in seen_pairs:
            W(f"קישור {k}: כפול ({a},{b})")
        seen_pairs.add((a, b))
        ids_targets.add(b)
        by_src.setdefault(a, []).append(ln)
        if HEADING_RE.match(bl[a - 1]):
            W(f"קישור {k}: שורת מקור {a} היא כותרת (ידולג)")

    for b, lab in labels.items():
        if b not in ids_targets:
            E(f"הערות שורה {b}: הערה {lab} בלי קישור (unlinked note line)")

    # סדר פיזי: קישורים לאותה שורת יעד חייבים להיות רצופים
    tgt_pos: dict[int, list[int]] = {}
    for k, ln in enumerate(links):
        tgt_pos.setdefault(ln["line_index_2"], []).append(k)
    for b, ps in tgt_pos.items():
        if len(ps) > 1 and ps[-1] - ps[0] + 1 != len(ps):
            W(f"הערות שורה {b}: קישורי מקור מפוזרים בקובץ (יוצגו כקבוצות נפרדות)")

    # סימולציית המיזוג
    leftover: list[tuple[int, str]] = []
    for a, lns in by_src.items():
        text = bl[a - 1]
        used: list[tuple[int, int]] = []
        for ln in sorted(lns, key=lambda d: d["line_index_2"]):
            lab = labels.get(ln["line_index_2"])
            if lab is None:
                continue
            hit = None
            for m in SUP_RE.finditer(text):
                if m.group(1) == lab and all(m.end() <= u0 or m.start() >= u1 for u0, u1 in used):
                    hit = (m.start(), m.end())
                    break
            if hit is None:
                W(f"ספר שורה {a}: להערה {lab} (שורת הערות {ln['line_index_2']}) אין סמן <sup>{lab}</sup> בשורה — תתווסף בסוף השורה")
            else:
                used.append(hit)
        for m in SUP_RE.finditer(text):
            if all(m.end() <= u0 or m.start() >= u1 for u0, u1 in used):
                leftover.append((a, m.group(1)))
    for i, l in enumerate(bl, 1):
        if i not in by_src and SUP_RE.search(l):
            W(f"ספר שורה {i}: סמני <sup> בשורה שאין ממנה קישור: {SUP_RE.findall(l)[:4]}")

    # רציפות המספור של הסמנים בגוף. סמן שחוזר על הערה שכבר הופיעה בעמודים האחרונים
    # (הפניה חוזרת, נפוצה במהדורות מצוינות) אינו חריגה.
    recent: dict[str, list[int]] = {"n": []}
    prev: dict[str, int] = {}
    repeats = Counter()
    for i, l in enumerate(bl, 1):
        for m in SUP_RE.finditer(l):
            t = m.group(1)
            if t == "*":
                continue
            kind = "n"
            v = int(t.lstrip("*"))
            p = prev.get(kind)
            if p is None or v == p + 1 or v == 1:
                pass
            elif v in recent[kind]:
                repeats[kind] += 1
                continue
            else:
                W(f"ספר שורה {i}: הסמן {t} אחרי {p} — לא רציף (ולא הפניה חוזרת להערה שכבר הופיעה)")
            prev[kind] = v
            recent[kind] = (recent[kind] + [v])[-30:]
    if repeats:
        issues.append(("info", f"{sum(repeats.values())} סמנים חוזרים (הפניה חוזרת להערה קיימת) — תקין"))
    unconsumed = [x for x in leftover]
    if unconsumed:
        issues.append(("info", f"{len(unconsumed)} סמני <sup> שנשארו בלי הערה משלהם (חוזרים באותה שורה של ההערה) — יוצגו כמספר חשוף"))
    return issues


# ───────────────────────── CLI ─────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="פירוק בלוקי הערות לספר הערות + קישורים")
    b.add_argument("src", type=Path)
    b.add_argument("--title", help="שם הספר (ברירת מחדל: שם הקובץ בלי ' - טקסט')")
    b.add_argument("--out", type=Path, help="תיקיית פלט (ברירת מחדל: <תיקיית המקור>/פלט)")
    b.add_argument("--demote-headings", type=int, default=250, metavar="N",
                   help="כותרת ארוכה מ־N תווים = פסקה שסומנה בטעות; מוחזרת לטקסט כדי שהקישור לא ידולג (0 = כבוי, ברירת מחדל 250)")
    b.add_argument("--bare-numbers", action="store_true",
                   help="סמנים והערות בלי סוגר (`ראשית 9 …` / `1 הערה. 2 הערה.`); ההתאמה מבוססת רצף")
    b.add_argument("--no-join", action="store_true", help="לא לחבר פסקאות שנקטעו בידי בלוק הערות")
    b.add_argument("--no-insert-missing", action="store_true", help="לא להכניס סמן להערה שאין לה סמן בגוף")
    c = sub.add_parser("check", help="בדיקת ספר + הערות + קישורים קיימים")
    c.add_argument("base", type=Path)
    c.add_argument("notes", type=Path)
    c.add_argument("links", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        title = a.title or re.sub(r"\s*-\s*טקסט$", "", a.src.stem).strip()
        out = a.out or a.src.parent / "פלט"
        return build(a.src, title, out, not a.no_join, not a.no_insert_missing, a.demote_headings, a.bare_numbers)
    issues = check_files(a.base, a.notes, a.links)
    shown = 0
    for lvl, msg in sorted(issues, key=lambda x: ("error", "warn", "info").index(x[0])):
        if lvl == "warn" and shown >= 40:
            continue
        shown += lvl == "warn"
        print({"error": "שגיאה: ", "warn": "אזהרה: ", "info": "מידע: "}[lvl] + msg)
    if shown >= 40:
        print(f"… ועוד {sum(1 for l, _ in issues if l == 'warn') - 40} אזהרות (מוצגות 40 הראשונות)")
    errs = sum(1 for l, _ in issues if l == "error")
    print(f"סה״כ: {errs} שגיאות, {sum(1 for l, _ in issues if l == 'warn')} אזהרות")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())

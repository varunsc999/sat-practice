"""Convert SAT Suite Question Bank PDF exports into an import file for the SAT Practice Test Builder.

Usage (from anywhere):
    python sat-test-builder/tools/pdf_to_json.py "path/to/export.pdf" ["another.pdf" ...]

For each PDF it writes sat-test-builder/imports/<pdf name>.json (split into parts of 100
questions for big PDFs). The cropped question, choice and explanation pictures are embedded
in those files, so nothing else needs to stay next to them. Each question's text and its figure
(graph, table, diagram) are saved as separate pictures, so the app can lay them out apart. Math in these PDFs is
drawn as vector graphics, so questions are kept as images (exactly as printed) and only
the ID, domain, skill, difficulty and answer are read as text.
Then open the app, Library -> Import JSON, and pick the .json file.
"""
import argparse, base64, json, os, re, sys
import pymupdf

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZOOM = 2.0  # render scale; 2 = sharp on most screens
FIG_MIN, FIG_MIN_W = 40, 25  # points; drawings at least this tall and wide count as a figure (graph, table, diagram)

SKILL_NAMES = [s for s in [
    'Central Ideas and Details', 'Command of Evidence', 'Inferences', 'Words in Context', 'Text Structure and Purpose',
    'Cross-Text Connections', 'Rhetorical Synthesis', 'Transitions', 'Boundaries', 'Form, Structure, and Sense',
    'Linear equations in one variable', 'Linear functions', 'Linear equations in two variables',
    'Systems of two linear equations in two variables', 'Linear inequalities in one or two variables',
    'Nonlinear functions', 'Nonlinear equations in one variable and systems of equations in two variables',
    'Equivalent expressions', 'Ratios, rates, proportional relationships, and units', 'Percentages',
    'One-variable data: distributions and measures of center and spread', 'Two-variable data: models and scatterplots',
    'Probability and conditional probability', 'Inference from sample statistics and margin of error',
    'Evaluation of statistical claims: observational studies and experiments', 'Area and volume',
    'Lines, angles, and triangles', 'Right triangles and trigonometry', 'Circles']]


def canon_skill(name):
    """Match a skill name from the PDF to the app's name, tolerating split words and small wording changes."""
    import difflib
    key = lambda t: re.sub(r"[^a-z]", "", t.lower())
    for k in SKILL_NAMES:
        if key(k) == key(name):
            return k
    best = max(SKILL_NAMES, key=lambda k: difflib.SequenceMatcher(None, key(k), key(name)).ratio())
    return best if difflib.SequenceMatcher(None, key(best), key(name)).ratio() >= 0.85 else None


def page_lines(page):
    """Lines as (Rect, text, rawline) sorted top to bottom."""
    out = []
    for b in page.get_text("rawdict")["blocks"]:
        for l in b.get("lines", []):
            t = "".join(c["c"] for s in l["spans"] for c in s["chars"]).replace("\xa0", " ").strip()
            if t:
                out.append((pymupdf.Rect(l["bbox"]), t, l))
    return sorted(out, key=lambda x: (round(x[0].y0), x[0].x0))


def content_box(page):
    """Top and bottom of everything printed on the page."""
    rs = [pymupdf.Rect(b[:4]) for b in page.get_text("blocks")]
    rs += [d["rect"] for d in page.get_drawings() if d["rect"].height < page.rect.height - 20]
    rs += [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    rs = [r for r in rs if not r.is_empty]
    if not rs:
        return None
    return min(r.y0 for r in rs), max(r.y1 for r in rs)


def trim_right(page, rect):
    """Shrink rect's right edge to the printed content inside it."""
    rs = [pymupdf.Rect(b[:4]) for b in page.get_text("blocks")]
    rs += [d["rect"] for d in page.get_drawings()] + [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    xs = [min(r.x1, rect.x1) for r in rs if not r.is_empty and r.intersects(rect)]
    return pymupdf.Rect(rect.x0, rect.y0, min(rect.x1, max(xs) + 4), rect.y1) if xs else rect


def _merge(rects, gap):
    """Merge rectangles that touch (within gap) until nothing changes."""
    rects = [pymupdf.Rect(r) for r in rects]
    changed = True
    while changed:
        changed, out = False, []
        for r in rects:
            for i, c in enumerate(out):
                g = pymupdf.Rect(r.x0 - gap, r.y0 - gap, r.x1 + gap, r.y1 + gap)
                if g.x0 <= c.x1 and c.x0 <= g.x1 and g.y0 <= c.y1 and c.y0 <= g.y1:
                    out[i] = pymupdf.Rect(min(c.x0, r.x0), min(c.y0, r.y0), max(c.x1, r.x1), max(c.y1, r.y1))
                    changed = True
                    break
            else:
                out.append(r)
        rects = out
    return rects


def _clip(r, rect):
    """r cut to rect, keeping zero-height or zero-width lines (grid and table rules); None if outside."""
    r = pymupdf.Rect(r)
    x0, y0, x1, y1 = max(r.x0, rect.x0), max(r.y0, rect.y0), min(r.x1, rect.x1), min(r.y1, rect.y1)
    return pymupdf.Rect(x0, y0, x1, y1) if x0 <= x1 and y0 <= y1 else None


def _overlap(a, b):
    return max(0, min(a.x1, b.x1) - max(a.x0, b.x0)) * max(0, min(a.y1, b.y1) - max(a.y0, b.y0))


def _text_lines(page, rect):
    """Text lines in rect. The PDF breaks a line wherever inline math sits, so pieces on the same
    baseline with a gap under 80 points are joined back into one row."""
    rows, words = _text_rows(page, rect)
    return rows


def _text_rows(page, rect):
    bits = sorted(((pymupdf.Rect(l["bbox"]), "".join(sp["text"] for sp in l["spans"])) for b in page.get_text("dict", clip=rect)["blocks"] if b.get("type") == 0
                   for l in b["lines"] if pymupdf.Rect(l["bbox"]).intersects(rect) and "".join(sp["text"] for sp in l["spans"]).strip()),
                  key=lambda rt: (round((rt[0].y0 + rt[0].y1) / 2), rt[0].x0))
    rows, words = [], []
    for r, t in bits:
        for i, w in enumerate(rows):
            if abs((r.y0 + r.y1) / 2 - (w.y0 + w.y1) / 2) < 3 and max(r.x0 - w.x1, w.x0 - r.x1) < 80:
                rows[i] = pymupdf.Rect(min(w.x0, r.x0), min(w.y0, r.y0), max(w.x1, r.x1), max(w.y1, r.y1))
                words[i] += " " + t
                break
        else:
            rows.append(r); words.append(t)
    return rows, words


def _sentence(t):
    """Text that reads as a sentence (several real words), not a label, axis title or table cell."""
    n = len(re.findall(r"\b[A-Za-z]{3,}\b", t))
    return n >= 4 or (n >= 3 and t.rstrip().endswith(("?", ".")))


def _prose_bands(lines, rect, texts=None, page=None, shapes=()):
    """Vertical spans of question-text lines: rows on one baseline that together start at the margin and
    run across most of the width, or that continue the line just above. Figure labels never qualify."""
    groups, gt = [], []
    texts = texts or [""] * len(lines)
    for l, t in sorted(zip(lines, texts), key=lambda lt: lt[0].y0):
        for i, g in enumerate(groups):
            if abs((l.y0 + l.y1) / 2 - (g.y0 + g.y1) / 2) < 3:
                groups[i] = pymupdf.Rect(min(g.x0, l.x0), min(g.y0, l.y0), max(g.x1, l.x1), max(g.y1, l.y1))
                gt[i] += " " + t
                break
        else:
            groups.append(pymupdf.Rect(l)); gt.append(t)
    rules = []
    if page is not None:      # table borders: thin vertical lines and cell boxes
        for d in page.get_drawings():
            r = pymupdf.Rect(d["rect"])
            if r.intersects(rect) and (r.width <= 2 or (d.get("items") and all(it[0] == "re" for it in d["items"]) and r.width < 0.9 * rect.width)):
                rules.append(r)
    def boxed(g):
        return any(r.y0 <= g.y0 + 1 and r.y1 >= g.y1 - 1 and r.x0 >= g.x0 - 5 and r.x1 <= g.x1 + 5 and r.height >= g.height for r in rules)
    def starts_at_margin(g):
        return g.x0 <= rect.x0 + 50 or any(x.x0 <= rect.x0 + 50 and g.y0 - 3 <= (x.y0 + x.y1) / 2 <= g.y1 + 3 for x in shapes)
    prose = []
    for g, t in sorted(zip(groups, gt), key=lambda gt_: gt_[0].y0):
        if boxed(g):
            continue
        wide = g.x0 <= rect.x0 + 50 and (_sentence(t) or (g.width > 0.45 * rect.width and len(re.findall(r"\b[A-Za-z]{3,}\b", t)) >= 2))
        cont = prose and 0 <= g.y0 - prose[-1].y1 <= 20 and starts_at_margin(g) and g.x0 <= rect.x0 + 120
        if wide or cont:
            prose.append(g)
    return [(g.y0, g.y1) for g in prose]


def figure_bands(page, rect):
    """Vertical bands inside rect that hold a figure (graph, table, diagram or picture), not question text.
    Math in these PDFs is drawn as many small vector shapes, so a figure is a cluster of drawings
    (or an embedded picture) at least FIG_MIN points tall and wide; a line of math is much shorter."""
    shapes = [_clip(d["rect"], rect) for d in page.get_drawings()] + [_clip(i["bbox"], rect) for i in page.get_image_info()]
    shapes = [r for r in shapes if r is not None]
    lines, texts = _text_rows(page, rect)
    # inline-math candidates: small shapes, but not rules (table borders, underlines), which are long and thin
    rule = lambda x: min(x.width, x.height) <= 1.5 and max(x.width, x.height) > 60
    allshapes = [x for x in shapes if not rule(x)]
    pb = _prose_bands(lines, rect, texts, page, [x for x in allshapes if x.height < FIG_MIN])
    # a line of question text reaches as high and low as the inline math on it
    def widen(y0, y1):
        on = [x for x in allshapes if x.height < FIG_MIN and y0 - 3 <= (x.y0 + x.y1) / 2 <= y1 + 3]
        return min([y0] + [x.y0 for x in on]), max([y1] + [x.y1 for x in on])
    pb = [widen(y0, y1) for y0, y1 in pb]
    on_prose = lambda x: any(y0 - 3 <= (x.y0 + x.y1) / 2 <= y1 + 3 for y0, y1 in pb)
    shapes = [x for x in shapes if rule(x) or not (x.height < FIG_MIN and on_prose(x))]   # inline math on a line of question text
    big = lambda c: c.height >= FIG_MIN and c.width >= FIG_MIN_W
    figs = [c for c in _merge(shapes, 3) if big(c)]
    if not figs:
        return []
    # labels that sit on or right next to a figure (axis labels, tick numbers, table cells) belong to it
    small = [r for r in _merge(shapes, 3) if not big(r)]
    def label(f, l):
        """A text line that belongs to figure f: inside it, or a title/axis label right next to it.
        Question text starts at the left margin and runs wider than a centred figure, so it never matches."""
        if on_prose(l):
            return False
        if pymupdf.Rect(f.x0 - 14, f.y0 - 14, f.x1 + 14, f.y1 + 14).contains(l) or _overlap(f, l) > 0.5 * max(l.width * l.height, 1e-6):
            return True
        indented = l.x0 > rect.x0 + 20
        vgap = max(f.y0 - l.y1, l.y0 - f.y1, 0)
        hgap = max(f.x0 - l.x1, l.x0 - f.x1, 0)
        above_below = indented and l.x0 >= f.x0 - 30 and l.x1 <= f.x1 + 30 and vgap <= 45
        beside = hgap <= 30 and l.y0 >= f.y0 - 14 and l.y1 <= f.y1 + 14 and indented
        return above_below or beside
    def grow(f, x):
        return pymupdf.Rect(min(f.x0, x.x0), min(f.y0, x.y0), max(f.x1, x.x1), max(f.y1, x.y1))
    for _ in range(3):
        grown = []
        for f in figs:
            for l in lines:
                if label(f, l):
                    f = grow(f, l)
            grown.append(f)
        figs = _merge(grown, 0)
        prose = [l for l in lines if not any(label(f, l) for f in figs)]
        grown = []
        for f in figs:        # small drawn math next to a figure joins it, unless it sits inside a line of question text
            for x in small:
                inline = on_prose(x) or any(l.y0 - 3 <= (x.y0 + x.y1) / 2 <= l.y1 + 3 for l in prose)   # its middle is on a line of question text
                if not inline and label(f, x):
                    f = grow(f, x)
            grown.append(f)
        figs = _merge(grown, 0)
    text = [l for l in lines if not any(_overlap(f, l) > 0.5 * l.width * l.height for f in figs)]
    # inline math drawn on a text row can stand taller than the row's letters: widen rows to cover it
    text = [pymupdf.Rect(l.x0, *widen(l.y0, l.y1)[:1], l.x1, widen(l.y0, l.y1)[1]) for l in text]
    text += [pymupdf.Rect(rect.x0, y0, rect.x1, y1) for y0, y1 in pb]
    bands = []
    for f in sorted(figs, key=lambda f: f.y0):
        y0, y1 = max(rect.y0, f.y0 - 4), min(rect.y1, f.y1 + 4)
        for l in text:                      # never slice through a line of question text...
            c = (l.y0 + l.y1) / 2
            if c < f.y0:                    # ...but a border touching the line's descenders stays with the figure
                y0 = max(y0, min(l.y1 + 1, f.y0 - 0.3))
            elif c > f.y1:
                y1 = min(y1, max(l.y0 - 1, f.y1 + 0.3))
        if bands and y0 <= bands[-1][1]:
            bands[-1][1] = max(bands[-1][1], y1)
        else:
            bands.append([y0, y1])
    return bands


def trim_sides(page, r):
    """Shrink r left and right to what is drawn or written in it (figures are often centred)."""
    rs = [_clip(b[:4], r) for b in page.get_text("blocks")] + [_clip(d["rect"], r) for d in page.get_drawings()] + [_clip(i["bbox"], r) for i in page.get_image_info()]
    rs = [x for x in rs if x is not None and r.y0 <= (x.y0 + x.y1) / 2 <= r.y1 and x.height > 0.5 or (x is not None and x.height <= 0.5 and r.y0 <= x.y0 <= r.y1)]
    if not rs:
        return r
    return pymupdf.Rect(max(r.x0, min(x.x0 for x in rs) - 4), r.y0, min(r.x1, max(x.x1 for x in rs) + 4), r.y1)


def trim_vertical(page, r, pad=4):
    """Shrink r top and bottom to what is printed in it (keeps a little space), so stacked text pieces sit close."""
    rs = [_clip(b[:4], r) for b in page.get_text("blocks")] + [_clip(d["rect"], r) for d in page.get_drawings()] + [_clip(i["bbox"], r) for i in page.get_image_info()]
    rs = [x for x in rs if x is not None and x.width > 0.5]
    if not rs:
        return r
    return pymupdf.Rect(r.x0, max(r.y0, min(x.y0 for x in rs) - pad), r.x1, min(r.y1, max(x.y1 for x in rs) + pad))


def has_content(page, rect):
    rs = [pymupdf.Rect(b[:4]) for b in page.get_text("blocks")] + [d["rect"] for d in page.get_drawings()] + [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    return any(not r.is_empty and r.intersects(rect) for r in rs)


FIG_WORDS = re.compile(r"\b(figure|graph|graphs|graphed|table|scatterplot|histogram|plot|plotted|diagram|triangle|circle|rectangle|square|"
                       r"lines?|shaded|chart|polygon|angle|xy-plane|cylinder|cube|parallelogram|trapezoid|sector|arc|box|dot|shown below|shown above)\b", re.I)


def split_question(page, rect):
    """Cut the question area into its text (stacked, top to bottom) and its figures. Returns (text_rects, figure_rects)."""
    bands = figure_bands(page, rect)
    if bands and not FIG_WORDS.search(page.get_text(clip=rect)):
        # older questions draw equations as pictures too; with no figure mentioned, keep them with the text
        only_pictures = not any(pymupdf.Rect(d["rect"]).intersects(pymupdf.Rect(rect.x0, y0, rect.x1, y1)) for d in page.get_drawings() for y0, y1 in bands)
        if only_pictures:
            return [rect], []
    if not bands:
        return [rect], []
    text, figs, y = [], [], rect.y0
    for y0, y1 in bands:
        if y0 - y > 4:
            text.append(pymupdf.Rect(rect.x0, y, rect.x1, y0))
        figs.append(pymupdf.Rect(rect.x0, y0, rect.x1, y1))
        y = y1
    if rect.y1 - y > 4:
        text.append(pymupdf.Rect(rect.x0, y, rect.x1, rect.y1))
    text = [trim_right(page, trim_vertical(page, t)) for t in text if has_content(page, t)]
    figs = [trim_sides(page, f) for f in figs]
    if not text:            # everything is figure-like: keep the question whole
        return [rect], []
    return text, figs


def after_label_x(rawline):
    """x just right of the 'A.' label at the start of a choice line."""
    for s in rawline["spans"]:
        for c in s["chars"]:
            if c["c"] == ".":
                return c["bbox"][2]
    return rawline["bbox"][0] + 12


def render(src, segs):
    """Crop the given page regions, stack them, and return a PNG data URL."""
    segs = [(p, r) for p, r in segs if r.height > 3 and r.width > 3]
    if not segs:
        return None
    w = max(r.width for _, r in segs)
    out = pymupdf.open()
    pg = out.new_page(width=w, height=sum(r.height for _, r in segs))
    y = 0
    for p, r in segs:
        pg.show_pdf_page(pymupdf.Rect(0, y, r.width, y + r.height), src, p, clip=r)
        y += r.height
    png = pg.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM), alpha=False).tobytes("png")
    out.close()
    return "data:image/png;base64," + base64.b64encode(png).decode()


def convert(pdf_path):
    src = pymupdf.open(pdf_path)
    W = src[0].rect.width
    L, R = 12, W - 12
    starts = [i for i, p in enumerate(src) if re.search(r"Question ID:", p.get_text())]
    questions, warnings = [], []
    for n, s in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else src.page_count
        page = src[s]
        lines = page_lines(page)
        find = lambda pat: next((x for x in lines if re.fullmatch(pat, x[1]) and x[0].x0 < 40), None)
        qid = re.search(r"Question ID:\s*(\w+)", page.get_text()).group(1)
        lab_q, lab_a, lab_r = find(r"Question"), find(r"Answer"), find(r"Rationale")
        lab_c = next((x for x in lines if x[1].startswith("Correct Answer:")), None)
        r_page, r_lines = s, lines
        if not lab_r:  # tall answer choices can push the explanation onto the next page
            for pn in range(s + 1, end):
                pl = page_lines(src[pn])
                hit = next((x for x in pl if x[1] == "Rationale" and x[0].x0 < 40), None)
                if hit:
                    lab_r, r_page, r_lines = hit, pn, pl
                    break
        if not lab_q or not lab_r:
            warnings.append(f"{qid}: unexpected layout, skipped")
            continue
        # metadata table: header row (Assessment/Test/Domain/Skill/Difficulty), values below by column
        head = find(r"Assessment")
        cols = {k: [] for k in ("assessment", "test", "domain", "skill", "difficulty")}
        xs = sorted(x[0].x0 for x in lines if head and abs(x[0].y0 - head[0].y0) < 3)
        for r, t, _ in lines:
            if head and head[0].y1 + 5 < r.y0 < lab_q[0].y0 - 2:
                i = max([k for k, x in enumerate(xs) if r.x0 >= x - 6] or [0])
                cols[list(cols)[min(i, 4)]].append(t)
        meta = {k: " ".join(v) for k, v in cols.items()}
        page_end = content_box(page)[1] + 3
        r_here = lab_r[0].y0 if r_page == s else page_end
        stem_end = (lab_a or lab_c)[0].y0 if (lab_a or lab_c) else r_here
        q_text, q_figs = split_question(page, pymupdf.Rect(L, lab_q[0].y1 + 2, R, stem_end - 3))
        q_img = render(src, [(s, r) for r in q_text])
        fig_img = render(src, [(s, r) for r in q_figs]) if q_figs else None
        qtext = " ".join(t for r, t, _ in lines if lab_q[0].y1 < r.y0 < stem_end)
        choice_img, choice_txt = {}, {}
        if lab_a:
            stop = lab_c[0].y0 if lab_c else r_here
            ch = [x for x in lines if re.match(r"[ABCD]\.", x[1]) and x[0].x0 < 40 and lab_a[0].y1 <= x[0].y0 < stop]
            for k, (r, t, raw) in enumerate(ch):
                letter = t[0]
                bottom = ch[k + 1][0].y0 - 3 if k + 1 < len(ch) else stop - 3
                top = r.y0 - 3 if k else lab_a[0].y1 + 1
                choice_img[letter] = render(src, [(s, trim_right(page, pymupdf.Rect(after_label_x(raw) + 2, top, R, bottom)))])
                choice_txt[letter] = t[2:].strip()
            if sorted(choice_img) != list("ABCD"):
                warnings.append(f"{qid}: found choices {''.join(sorted(choice_img))} instead of ABCD")
        # explanation: rest of this page, plus following pages until the next question
        box = content_box(src[r_page])
        segs = [(r_page, pymupdf.Rect(L, lab_r[0].y1 + 2, R, box[1] + 3))]
        rtext = " ".join(t for r, t, _ in r_lines if r.y0 > lab_r[0].y1)
        for p in range(r_page + 1, end):
            b = content_box(src[p])
            if b:
                segs.append((p, pymupdf.Rect(L, max(0, b[0] - 3), R, b[1] + 3)))
                rtext += " " + src[p].get_text().replace("\n", " ")
        r_img = render(src, segs)
        # answer
        ans = re.sub(r"^Correct Answer:\s*", "", lab_c[1]).strip() if lab_c else ""
        if not ans:
            m = re.search(r"(?:correct answer is|Choice ([ABCD]) is correct)\s*([-\d./]+)?", rtext)
            if m:
                ans = m.group(1) or (m.group(2) or "").rstrip(".")
        qtype = "mc" if lab_a else "spr"
        if not ans:
            warnings.append(f"{qid}: answer is drawn as math, so it couldn't be read; enter it in the app (tagged 'needs answer')")
        skill = canon_skill(meta["skill"])
        if skill:
            meta["skill"] = skill
        else:
            warnings.append(f"{qid}: skill '{meta['skill']}' isn't a known skill name")
        questions.append({
            "qid": qid,
            "section": "Math" if "math" in meta["test"].lower() else "RW",
            "domain": meta["domain"], "skill": meta["skill"], "difficulty": meta["difficulty"] or "Medium",
            "type": qtype, "stem": "", "passage": "",
            "image": q_img, "figure": fig_img, "choiceImg": choice_img, "pdf": True,
            "choices": {k: "" for k in "ABCD"} if qtype == "mc" else None,
            "answer": ans, "explanation": "", "expImage": r_img,
            "text": " ".join([qtext] + list(choice_txt.values())),
            "tags": ", ".join(t for t in ["Question Bank", "" if ans else "needs answer"] if t),
        })
    return questions, warnings


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdfs", nargs="+")
    ap.add_argument("--per-file", type=int, default=100, help="questions per import file (default 100)")
    ap.add_argument("--skip-existing", action="store_true",
                    help="leave out questions whose ID is already in an imports/*.json file (and repeats within the PDF)")
    a = ap.parse_args()
    out_dir = os.path.join(APP, "imports")
    os.makedirs(out_dir, exist_ok=True)
    seen = set()
    if a.skip_existing:
        for jf in os.listdir(out_dir):
            if jf.endswith(".json"):
                with open(os.path.join(out_dir, jf), encoding="utf-8") as fh:
                    seen |= {q["qid"] for q in json.load(fh)["questions"]}
        print(f"{len(seen)} question IDs already in imports/")
    total = 0
    for f in a.pdfs:
        qs, warns = convert(f)
        if a.skip_existing:
            before, keep = len(qs), []
            for q in qs:
                if q["qid"] not in seen:
                    seen.add(q["qid"])
                    keep.append(q)
            qs = keep
            print(f"{os.path.basename(f)}: {before} questions in PDF, {before - len(qs)} already imported or repeated, {len(qs)} new")
        name = os.path.splitext(os.path.basename(f))[0]
        parts = [qs[i:i + a.per_file] for i in range(0, len(qs), a.per_file)] or [[]]
        for k, part in enumerate(parts, 1):
            out = os.path.join(out_dir, name + (f" part {k} of {len(parts)}" if len(parts) > 1 else "") + ".json")
            with open(out, "w", encoding="utf-8") as fh:
                json.dump({"format": "sat-test-builder", "version": 2, "questions": part}, fh)
            print(f"{os.path.basename(f)}: {len(part)} questions -> imports/{os.path.basename(out)} ({os.path.getsize(out)/1e6:.1f} MB)")
        total += len(qs)
        for w in warns:
            print("   !", w)
    print(f"Done: {total} questions. Import the files in imports/ from the app's Library tab.")


if __name__ == "__main__":
    sys.exit(main())

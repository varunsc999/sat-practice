"""Convert SAT Suite Question Bank PDF exports into an import file for the SAT Practice Test Builder.

Usage (from anywhere):
    python sat-test-builder/tools/pdf_to_json.py "path/to/export.pdf" ["another.pdf" ...]

For each PDF it writes sat-test-builder/imports/<pdf name>.json (split into parts of 100
questions for big PDFs). The cropped question, choice and explanation pictures are embedded
in those files, so nothing else needs to stay next to them. Math in these PDFs is
drawn as vector graphics, so questions are kept as images (exactly as printed) and only
the ID, domain, skill, difficulty and answer are read as text.
Then open the app, Library -> Import JSON, and pick the .json file.
"""
import argparse, base64, json, os, re, sys
import pymupdf

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZOOM = 2.0  # render scale; 2 = sharp on most screens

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
        q_img = render(src, [(s, trim_right(page, pymupdf.Rect(L, lab_q[0].y1 + 2, R, stem_end - 3)))])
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
            "image": q_img, "choiceImg": choice_img, "pdf": True,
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

# SAT Practice Test Builder

A one-page web app for turning SAT practice questions you have access to into interactive, scored practice tests.

- **Library**: browse, search, and filter questions by section, domain, skill, difficulty, and your past results.
- **Build test**: SAT-style modules (22 Math questions in 35 minutes, 27 Reading and Writing questions in 32 minutes) or custom tests from any filter.
- **Tests**: saved tests you can take as many times as you like, with your best and last scores.
- **History**: every attempt with a full answer review, plus backup and restore of your progress.
- When you start a test, you choose the time limit, quiz mode (check each answer right away), shuffled order, and a split view with the Desmos graphing calculator.

The site ships with **no questions**. Each person adds questions to their own browser. Nothing is uploaded anywhere: questions, pictures, and results stay in that browser's storage.

## Using the site

1. Open the site.
2. On the **Library** tab, click **Import JSON** and select your question files (see below). You can select several at once.
3. Go to **Tests** or **Build test** and start practicing.

On a new computer or browser: import your question files again, then use **History → Restore backup** to bring back your attempts and scores.

## Making question files from Question Bank PDFs

`tools/pdf_to_json.py` turns PDF exports from the SAT Suite Question Bank into import files. Math in those PDFs is drawn as vector graphics, so each question, answer choice, and explanation is kept as a picture of the PDF. The ID, domain, skill, difficulty, and correct answer are read as text.

```
pip install pymupdf
python tools/pdf_to_json.py "path/to/export.pdf"
python tools/pdf_to_json.py --skip-existing "path/to/another-export.pdf"   # leaves out questions you already converted
```

The files are written to an `imports/` folder next to `index.html`, 100 questions per file. The script lists any question whose answer it couldn't read; type those answers in with **Edit** in the Library.

## Keep question files out of this repository

Question Bank content belongs to College Board. **Don't commit or publish the `imports/` files or any exported question JSON.** `.gitignore` already excludes them. Keep them on your own computer and import them into your browser.

## Hosting on GitHub Pages

1. Create a repository and upload `index.html`, `README.md`, `.gitignore`, and the `tools/` folder.
2. Go to **Settings → Pages**. Under **Source**, choose **Deploy from a branch**, pick `main` and `/ (root)`, and click **Save**.
3. After a minute, the site is at `https://<your-username>.github.io/<repository-name>/`.

Each browser keeps its own library, so you'll import your question files once on the hosted site, even if you already imported them on a local copy.

---

Not affiliated with or endorsed by College Board. SAT is a trademark registered by College Board. The Desmos calculator is provided by Desmos Studio and loads from desmos.com.

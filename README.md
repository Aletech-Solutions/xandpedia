# XandPedia

A fully **offline Wikipedia** that runs from an external drive. English and Portuguese Wikipedia are served by a small
web app (Python / FastAPI) inside a Docker container that works the same on Windows and Linux. It is our own reader:
no Kiwix, no ZIM files, no prebuilt offline-Wikipedia product.

How it works: the official `pages-articles-multistream` dumps stay **compressed** on the drive. A SQLite title index maps
a title to the byte offset of the ~100-page bz2 stream that holds it; the app seeks to that offset, decompresses just that
block, and converts the wikitext to clean HTML (infoboxes as key/value tables, citations as footnotes, tables, lists,
internal links to local routes, and so on). A second SQLite database (FTS5) powers full-text search over each article's
title and lead paragraph.

* Languages: English (`en`) and Portuguese (`pt`), switch in the header. Both share one server.
* Search: instant prefix autocomplete over all titles (ranked by article size, redirects included), case/accent
  insensitive title lookup with redirects resolved, and full-text search over title + lead paragraph (FTS5, bm25 with
  a title boost and a size prior). Article *bodies* are not full-text indexed (see Limitations).
* **Q&A (Stack Exchange)**: Ask Ubuntu, Super User, Unix & Linux and Server Fault (no Stack Overflow), under `/qa/`
  (header link "Q&A" next to the language switch). Question pages show the question, answers (accepted first, then by
  score), votes, tags, authors, dates and a link to the original. Search per site and across all sites; the English
  Wikipedia results page shows an "Also in Q&A" box. See the Q&A section below.
* **How-to (wikiHow dataset)**: about 129K step-by-step guides (215K dataset rows, one per method) under `/howto/` (header link
  "How-to"), from the public WikiHow research dataset. Search, random guide, numbered steps grouped by method, and an "Also in
  How-to" box on the English Wikipedia results and the Q&A cross search. See the How-to section below.
* Dark mode (follows the system, toggle in the header), works on phones, random article, LRU cache of rendered pages.
* Dump date, CC BY-SA 4.0 notice and a link back to the original article are on every page and on `/about`.

## Using XandPedia

One search box covers everything: Wikipedia (current language), Q&A and How-to. Everything works without JavaScript; the
extras below are progressive enhancements (plain JS, no external files).

| Key / control | What it does |
|---------------|--------------|
| `/` | Focus the search box from anywhere |
| `↑` `↓` `Enter` `Esc` | Move through, open, or close the autocomplete (Wikipedia titles, Q&A, How-to; the last row runs the full search) |
| `A−` `A+` | Text size (remembered) |
| `↔` | Narrow / wide reading width (remembered) |
| `◐` | Light / dark theme (remembered) |
| `☆` next to a title | Bookmark a page; bookmarks and recently viewed pages are listed on the home page (stored in this browser only) |

* **Search**: `/search?q=...&lang=en` groups results by section with snippets. A missing article shows "Did you mean..." (typo-tolerant title
  suggestions) instead of a bare 404. `/api/suggest-all` feeds the autocomplete and `/<lang>/summary/<title>` returns a small JSON
  summary used for link previews.
* **Reading**: sticky table of contents with the current section highlighted (desktop), collapsible sections and collapsed infoboxes on
  phones, reading-progress bar, back-to-top button, hover preview of internal Wikipedia links (desktop), print stylesheet.
* **Q&A**: copy button on code blocks, long answers fold behind "Show more".
* **How-to**: "Checklist mode" ticks steps off (per guide, remembered); sentences the dataset ran together ("left.Avoid") are re-spaced
  when rendered; one-word searches favour natural titles ("How to Train a Dog") over odd ones.
* Static files are served with long cache headers (`?v=` fingerprint) and pages are gzip-compressed.

## Requirements

| OS | What you need |
|----|---------------|
| Windows 10/11 | **Docker Desktop** (WSL 2 backend), running. Nothing else. |
| Linux | **Docker Engine** (and permission to use it: `sudo usermod -aG docker $USER`, or run with `sudo`). |

The image is `linux/amd64`. About 1 GB of RAM is plenty; the dumps are never loaded into memory.

## Run it

### Windows
1. Plug in the drive and start Docker Desktop (wait until it says it is running).
2. Open the drive in Explorer and double-click **`run-windows.bat`**.
3. First run only: it loads the app image from `XandPedia\image\xandpedia-image.tar` (offline, a few seconds).
4. Your browser opens at <http://localhost:8080>. To stop: double-click **`stop-windows.bat`**.

If Docker asks for permission to share the drive, allow it. The drive letter does not matter, the script uses its own location.

### Linux
```bash
bash /path/to/drive/run-linux.sh        # loads the image on first run, starts the container, opens the browser
bash /path/to/drive/stop-linux.sh       # stop
```
(`bash` is used because exFAT drives cannot carry the executable bit.) If port 8080 is busy the next free port is used
and printed. Set `XP_PORT=9000` to choose one.

### Docker Compose alternative
`docker load -i XandPedia/image/xandpedia-image.tar` once, then from the drive root: `docker compose up`
(`XP_DATA_DIR`, `XP_PORT`, `XP_CACHE_MB` are optional environment variables).

### Without Docker (optional)
`bash run-nodocker.sh` uses your own Python 3.10+ and does `pip install fastapi uvicorn` once (needs internet the first time).

## Updating the dumps / rebuilding the indexes

Everything runs in the container, so it is the same on every OS (internet needed, dumps are resumable and sha1-verified):

```bash
bash update-linux.sh                 # latest complete en + pt dumps, then rebuilds both indexes
bash update-linux.sh pt              # only Portuguese
bash update-linux.sh en --date 20261101 --no-fts
XP_TMP=/fast/disk bash update-linux.sh   # put the index scratch files on a faster disk
```
Windows: `update-windows.bat` (optional arguments: `--langs pt`, `--date 20261101`).

What it does: downloads the new `*-pages-articles-multistream.xml.bz2` and `*-index.txt.bz2` with resume, verifies the sha1
from Wikimedia's `sha1sums.txt`, deletes the older dump files, then runs `python -m xandpedia.build`, which reads the index
file line by line, decompresses the dump stream by stream with all CPU cores (peak RAM well under 2 GB), and writes
`index.sqlite` (titles, redirects, ranking) and `search.sqlite` (FTS5). English takes roughly 1 to 2 hours, Portuguese
about 10 minutes on a 16-core machine. The build is resumable: re-run the same command if it was interrupted.
Stop the reader container first (the update script does that).

## Q&A (Stack Exchange)

Source: the official Stack Exchange data dumps (CC BY-SA) as mirrored on archive.org, item `stackexchange_20260630`
(dump of 2026-06-30; Stack Exchange's own dump page needs a login, archive.org does not). Only `Posts.xml` and
`Users.xml` (display names) are used, streamed straight out of the `.7z` with 7-Zip, so nothing big is extracted to disk.

Per site there is one SQLite file `data/se/<site>/qa.sqlite` (`askubuntu`, `superuser`, `unix`, `serverfault`):
`q` (question: title, tags, score, accepted answer id, answer count, views, date, author, zlib-compressed HTML body),
`a` (answers, same) and a contentless FTS5 table over title + tags + question text (first 4000 chars) + best answer text
(first 2000 chars), porter stemming, bm25 with weights title 10 / tags 4 / text 1, plus a mild prior for votes, answer
count and an accepted answer. Multi-word queries are AND first, relaxed to OR over the rarer words when too few match.
Kept: every question with at least one answer, plus open unanswered questions with score > 0. Dropped: unanswered
questions that are closed or have score <= 0, and answers with a negative score (unless accepted). Comments, images, votes
and history are not included. Bodies are sanitized when a page is rendered (no scripts, styles or event handlers; code,
pre, lists, tables and links kept; links to questions/answers/tags of the same site become local routes; images become a
`[image: alt]` link to the original, never loaded).

Routes: `/qa/` (pick a site, search all), `/qa/search?q=` (all sites), `/qa/<site>/` , `/qa/<site>/search?q=`,
`/qa/<site>/q/<id>[/<slug>]`, `/qa/<site>/a/<answer id>` (redirects to the question), `/qa/<site>/tag/<tag>`,
`/qa/<site>/random`.

Refresh: `bash update-linux.sh se [askubuntu superuser unix serverfault]` (or `update-windows.bat --se ...`; plain
`update-linux.sh` refreshes Wikipedia and Q&A). It finds the newest `stackexchange_YYYYMMDD` item on archive.org, downloads
each `.7z` with 8 parallel resumable connections (archive.org is slow per connection), verifies sha1, builds `qa.sqlite`
(about 4 to 10 minutes per site) and deletes the `.7z` (`--keep-archive` to keep it). A site already at that dump date is
skipped (`--force` rebuilds). Needs about 1.5 GB free for the biggest `.7z` plus the output.

Q&A sizes (dump 2026-06-30; archive.org `.7z` download size, resulting `qa.sqlite`, questions / answers kept of those in the dump):

| Site | `.7z` | `qa.sqlite` | Questions | Answers |
|------|------|-------------|-----------|---------|
| Ask Ubuntu (`askubuntu`) | 1.15 GB | 873 MB | 374,414 of 425,387 | 528,034 of 539,927 |
| Super User (`superuser`) | 1.40 GB | 1,079 MB | 465,080 of 516,481 | 730,080 of 752,866 |
| Unix & Linux (`unix`) | 0.76 GB | 615 MB | 230,034 of 245,955 | 357,551 of 366,004 |
| Server Fault (`serverfault`) | 0.91 GB | 808 MB | 310,542 of 329,170 | 512,767 of 522,493 |

Total about 3.4 GB on the drive (the `.7z` files are deleted after the build). English index files are 2.0 GB + 3.2 GB.

## How-to (wikiHow research dataset)

Source: the WikiHow research dataset (Koupaee & Wang 2018, "WikiHow: A Large Scale Text Summarization Dataset",
<https://arxiv.org/abs/1810.09305>), file `wikihowAll.csv` (619,172,672 bytes, sha256
`8ebf5bd485275af895aa83ea3e55c416fe76aa4fefc58e0b9e6d344852bde5aa`). The authors' GitHub repo and its Box links are gone, so the
file comes from the Hugging Face mirror <https://huggingface.co/datasets/Lajvi/wikihowAll> (no login; the sha256 equals the
mirror's LFS hash). wikihow.com was not crawled and no Kiwix/ZIM is involved. Kept at `XandPedia/data/howto/src/wikihowAll.csv`.

Build (`python -m xandpedia.howtobuild`, streamed with the csv module, a couple of minutes, under 1 GB RAM) writes
`data/howto/howto.sqlite`: `art` (one row per article, zlib JSON of methods > steps > headline + text), a contentless FTS5 table
over title + step headlines + step text (first 6000 chars), porter stemming, bm25 weights title 10 / headlines 3 / text 1, and `meta`.
Multi-word queries are AND first (filler words like "how to" are ignored), relaxed to OR over the rarer words. The CSV has one
row per *method* (title with the method number glued on); the build re-joins methods into one article ("Method 1", "Method 2", ...)
and recovers titles that end in digits ("Windows 7", "Vitamin B12"). Step text is re-split from the flattened `text` column and only
trusted when its pieces match the number of step headlines; the other methods (about 10%) show the headline list plus the unsplit
details. Dropped: malformed or empty rows. Routes: `/howto/`, `/howto/search?q=`, `/howto/a/<id>/<slug>`, `/howto/random`.
Rebuild: `bash update-linux.sh howto` (`update-windows.bat --howto`; `--force` re-downloads the CSV). The data is static.

Content is wikiHow's, licensed **CC BY-NC-SA 3.0** (shown on every page with a link to wikiHow; the dataset has no URLs, so the link is
derived from the title), personal non-commercial use only. Limitations: 2018 snapshot, text only (no images), no overview/intro
text or method names, some steps unsplit, derived wikiHow links may not match renamed articles.

## Sizes (YYYYMMDD = dump date)

| Item | Portuguese | English |
|------|-----------|---------|
| dump `*-pages-articles-multistream.xml.bz2` (kept compressed) | 2.9 GB | about 27 GB |
| `*-index.txt.bz2` (Wikimedia's stream index) | 29 MB | 286 MB |
| `index.sqlite` (titles + redirects + ranking + autocomplete) | 207 MB (1.19 M articles, 0.83 M redirects) | about 2 GB (about 7 M articles, 11 M redirects) |
| `search.sqlite` (FTS5 title + lead paragraph) | 519 MB | about 3.5 GB |

Plus a 49 MB Docker image tar. Everything fits in about 40 GB, leaving the rest of a 112 GB drive free.

## Layout of the drive

```
README.md                  this file
run-linux.sh  stop-linux.sh  run-windows.bat  run-windows.ps1  stop-windows.bat
update-linux.sh  update-windows.bat  run-nodocker.sh  docker-compose.yml
XandPedia/
  image/xandpedia-image.tar     the app image (docker load), plus .sha256
  data/en/  enwiki-<date>-pages-articles-multistream.xml.bz2   (+ -index.txt.bz2, sha1sums, .verified markers)
            index.sqlite   title index + redirects + ranking + autocomplete prefixes
            search.sqlite  FTS5 over title + lead paragraph
  data/pt/  same for ptwiki
  data/se/<site>/qa.sqlite   Stack Exchange Q&A (askubuntu, superuser, unix, serverfault)
  data/howto/howto.sqlite    How-to guides (wikiHow dataset); data/howto/src/wikihowAll.csv is the source file
  app/      source code (also the Docker build context: docker/Dockerfile, requirements.txt)
  logs/     download / build logs
```
`data/` is mounted read-only into the container; the image contains only the app.

## Limitations

* **No images or media.** Images are terabytes; image/file links are rendered as captions or omitted. Math is shown as TeX source.
* **Snapshot.** The text is as of the dump date (shown in the footer and on `/about`).
* Only main-namespace articles are indexed (no Talk/User/Wikipedia:/Template:/Category pages). Category names are listed
  as plain text at the bottom of an article. Links to non-article pages are shown as plain text.
* Templates are rendered by our own simplified engine: infoboxes, citations (`cite web`, `sfn`, ...), `convert`, dates,
  quotes, hatnotes, lists, `lang`, etc. are handled; navboxes, maintenance banners, sister-project boxes, stubs and
  anything unknown are dropped cleanly. Lua modules (`#invoke`) and most parser functions are not evaluated, so some
  data-driven boxes (e.g. population charts) are missing or partial. Very malformed wikitext can render imperfectly.
* Full-text search covers titles and lead paragraphs, not whole article bodies (the bodies would need hundreds of GB of
  index or a decompression pass per query).
* Windows Docker Desktop needs the drive to be shareable; an exFAT drive works.

## Source / license

Code: the git repository in `XandPedia/source` on this SSD (local git, no remote). Wikipedia text:
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), from <https://dumps.wikimedia.org/>
(`enwiki` / `ptwiki`). Authors of each article are listed in its history on wikipedia.org; every article page links there.

Stack Exchange posts: CC BY-SA 2.5, 3.0 or 4.0 depending on the date of each post (shown on every post), from the official
data dump on <https://archive.org/details/stackexchange_20260630>; authors are named on each post and the page links to the original.

How-to guides: text of wikiHow articles from the WikiHow research dataset (Koupaee & Wang 2018), CC BY-NC-SA 3.0
(<https://creativecommons.org/licenses/by-nc-sa/3.0/>), non-commercial; mirror <https://huggingface.co/datasets/Lajvi/wikihowAll>.

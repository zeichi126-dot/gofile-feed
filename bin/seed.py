#!/usr/bin/env python3
"""Load previously collected post ids into state/seen.json.

Only the status id is stored. Post text, metrics, and gofile URLs from the
spreadsheet are not copied. Those ids are marked reason "seed" so a later
search will not emit them as new feed posts.

The first since_id is the greatest of those ids, so search_posts_all does not
walk history older than the spreadsheet.

  python3 bin/seed.py /path/to/gofile_imp_over_5000_combined.xlsx
"""
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

from common import Lock, load_all, load_config, log, save_all

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
URL_RE = re.compile(r"https?://(?:x|twitter)\.com/[^/]+/status/(\d+)", re.I)
COL_RE = re.compile(r"[A-Z]+")


def _cell_text(c):
    is_el = c.find("m:is", NS)
    if is_el is not None:
        return "".join((t.text or "") for t in is_el.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"))
    v = c.find("m:v", NS)
    return v.text if v is not None and v.text else ""


def ids_from_xlsx(path):
    """Read sheet 通し版, column ポストURL. Returns a list of status id strings."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows = root.findall("m:sheetData/m:row", NS)
    if not rows:
        return []
    header = {}
    for c in rows[0].findall("m:c", NS):
        col = COL_RE.match(c.get("r") or "").group(0)
        header[col] = _cell_text(c)
    url_col = next((col for col, name in header.items() if name == "ポストURL"), None)
    if not url_col:
        sys.exit("column ポストURL not found; headers=%s" % sorted(header.values()))
    ids = []
    for row in rows[1:]:
        vals = {}
        for c in row.findall("m:c", NS):
            col = COL_RE.match(c.get("r") or "").group(0)
            vals[col] = _cell_text(c)
        m = URL_RE.search(vals.get(url_col) or "")
        if not m:
            sys.exit("no status id in row %s: %r" % (row.get("r"), (vals.get(url_col) or "")[:160]))
        ids.append(m.group(1))
    return ids


def apply_seed(st, seen, ids):
    added = 0
    for pid in ids:
        if seen.get(pid) in (None, "", "seed"):
            if seen.get(pid) != "seed":
                added += 1
            seen[pid] = "seed"
    q = st["queries"]["gofile"]
    if ids and not q.get("since_id"):
        q["since_id"] = max(ids, key=lambda s: int(s))
    return added


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: python3 bin/seed.py <file.xlsx>")
    ids = ids_from_xlsx(sys.argv[1])
    cfg = load_config()
    with Lock():
        st, posts, seen = load_all(cfg)
        added = apply_seed(st, seen, ids)
        save_all(st, posts, seen)
    log("seed: %d ids in file, %d unique, %d newly marked, since_id=%s" % (
        len(ids), len(set(ids)), added, st["queries"]["gofile"].get("since_id")))


if __name__ == "__main__":
    main()

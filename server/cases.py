"""Case files: one folder per matter in the notes folder (Matters/<matter>/), read and edited from the dashboard.

CASE.md is the summary the crew reads first; the other notes, interviews and drafts sit beside it. Evidence is
not edited here (it has its own page, fingerprinted and read-only) but is listed so the case reads as a whole.
Editing keeps the previous text in Matters/<matter>/.history/ so nothing is lost.
"""
import json
import os
import re
import sqlite3
import time

import company
import roster
import store

MATTERS = company.LazyPath("vault") / "NEXORA" / "Matters"
MATTER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")
TEXT_EXT = {".md", ".txt"}
MAX_TEXT = 512 * 1024
MAX_FILES = 200

TEMPLATE = """# Case: {title} (Matter: {matter})

## Client Information
- **Name:** {client}
- **Email:**
- **Phone:**

## Matter Information
- **Case Number:**
- **Court File Number:**
- **Charge / Claim:**
- **Date of Incident:**

## Key Facts
-

## Evidence Status
-

## Current Status
-

## Important Notes
-
"""


def _dir(matter, ApiError, must_exist=True):
    if not isinstance(matter, str) or not MATTER_RE.match(matter.strip()):
        raise ApiError(400, "matter must be 2-40 letters, digits, - or _")
    d = MATTERS / matter.strip()
    if must_exist and not d.is_dir():
        raise ApiError(404, "No case file for " + matter)
    return d


def _file(d, rel, ApiError):
    """A text file inside the matter folder, as a path; never outside it, never in a dot folder."""
    rel = str(rel or "").strip().strip("/")
    parts = rel.split("/")
    if not rel or len(parts) > 4 or any(not p or p.startswith(".") or not re.match(r"^[A-Za-z0-9._ -]+$", p) for p in parts):
        raise ApiError(400, "That file name cannot be used (letters, digits, space . _ - only)")
    if os.path.splitext(parts[-1])[1].lower() not in TEXT_EXT:
        raise ApiError(400, "Only .md and .txt files can be edited here")
    return d.joinpath(*parts)


def _files(d):
    out = []
    for root, dirs, names in os.walk(d):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for n in sorted(names):
            if n.startswith("."):
                continue
            p = os.path.join(root, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append({"path": os.path.relpath(p, d).replace(os.sep, "/"), "size": st.st_size, "mtime": st.st_mtime,
                        "text": os.path.splitext(n)[1].lower() in TEXT_EXT})
            if len(out) >= MAX_FILES:
                return out
    out.sort(key=lambda f: (f["path"] != "CASE.md", f["path"]))
    return out


def _writes(raw, root):
    """Paths under root that one assistant message's tool calls write to (write_file, patch, shell redirects, cp, mv, tee)."""
    try:
        calls = json.loads(raw)
    except ValueError:
        return []
    out = []
    pat = re.compile(r"""(?:>>?|\btee(?:\s+-a)?|\bcp\s+\S+|\bmv\s+\S+)\s*['"]?(%s/[^\s'";|&<>]+)""" % re.escape(root))
    for c in calls if isinstance(calls, list) else []:
        f = c.get("function") or {}
        try:
            a = json.loads(f.get("arguments") or "{}")
        except ValueError:
            continue
        if not isinstance(a, dict):
            continue
        if f.get("name") in ("write_file", "patch") and isinstance(a.get("path"), str) and a["path"].startswith(root + "/"):
            out.append(a["path"])
        elif f.get("name") == "terminal" and isinstance(a.get("command"), str):
            cmd = a["command"]
            out += pat.findall(cmd)
            cd = re.search(r"\bcd\s+['\"]?(%s(?:/[^\s'\";|&<>]+)?)['\"]?\s*(?:&&|;)" % re.escape(root), cmd)
            if cd:  # a relative target after cd into the case folder
                for t in re.findall(r"(?:>>?|\btee(?:\s+-a)?)\s*['\"]?([^\s'\";|&<>$/][^\s'\";|&<>$]*)", cmd):
                    out.append(cd.group(1) + "/" + t)
    return [p[len(root) + 1:] for p in out]


def _authors(matter):
    """{relative path: {"created_by", "created_at", "last_by", "last_at", "editors"}} from what each agent's own session
    record says it wrote into the case folder, plus the dashboard's own saves. Agents' names, not codes."""
    root = str(MATTERS / matter)
    marks = []  # (time, who, path)
    try:
        agents = roster.roster()["agents"]
    except Exception:
        agents = []
    for a in agents:
        db = roster._home(a["profile"]) / "state.db"
        if not db.exists():
            continue
        try:
            c = roster._ro(db)
            try:
                rows = c.execute("SELECT tool_calls, timestamp FROM messages WHERE role='assistant' AND tool_calls LIKE ? ORDER BY timestamp",
                                 ("%Matters/" + matter + "%",)).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            continue
        for raw, ts in rows:
            marks += [(ts, a["short"], p) for p in _writes(raw, root)]
    try:
        for r in store.query("SELECT at, action, detail FROM audit WHERE action IN ('case.save','case.create') ORDER BY at"):
            try:
                d = json.loads(r["detail"] or "{}")
            except ValueError:
                continue
            if d.get("matter") == matter:
                marks.append((r["at"], "You (dashboard)", d.get("path") or "CASE.md"))
    except Exception:
        pass
    out = {}
    for ts, who, path in sorted(marks):
        e = out.setdefault(path, {"created_by": who, "created_at": ts, "editors": []})
        e["last_by"], e["last_at"] = who, ts
        if who not in e["editors"]:
            e["editors"].append(who)
    return out


def _title(d):
    try:
        for line in (d / "CASE.md").read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
            if line.startswith("# "):
                return line[2:].strip()
    except OSError:
        pass
    return ""


def _evidence(matter):
    try:
        return store.query("SELECT ref,name,description,source,received_at,status FROM evidence_items WHERE matter=? ORDER BY id", (matter,))
    except Exception:
        return []  # evidence not set up for this company yet


def _missions(matter):
    try:
        like = "%" + matter.replace("%", "") + "%"
        return store.query("SELECT id,name,status FROM missions WHERE name LIKE ? OR objective LIKE ? ORDER BY num DESC LIMIT 20", (like, like))
    except Exception:
        return []


def register(route, ApiError):
    @route("GET", "/api/cases")
    def listing(req, query, body):
        names = set()
        try:
            names = {p.name for p in MATTERS.iterdir() if p.is_dir() and not p.name.startswith(".") and MATTER_RE.match(p.name)}
        except OSError:
            pass
        try:
            names |= {r["matter"] for r in store.query("SELECT DISTINCT matter FROM evidence_items")}
        except Exception:
            pass
        out = []
        for m in sorted(names, key=str.lower):
            d = MATTERS / m
            fs = _files(d) if d.is_dir() else []
            out.append({"matter": m, "title": _title(d) if d.is_dir() else "", "files": len(fs), "has_case": (d / "CASE.md").is_file(),
                        "updated": max([f["mtime"] for f in fs], default=0), "evidence": len(_evidence(m))})
        return {"folder": str(MATTERS), "cases": out}

    @route("GET", "/api/cases/get")
    def get(req, query, body):
        matter = (query.get("matter") or "").strip()
        d = _dir(matter, ApiError, must_exist=False)
        files = _files(d) if d.is_dir() else []
        who = _authors(matter) if d.is_dir() else {}
        for f in files:
            f.update(who.get(f["path"], {}))
        return {"matter": matter, "folder": str(d), "files": files, "evidence": _evidence(matter), "missions": _missions(matter)}

    @route("GET", "/api/cases/file")
    def read(req, query, body):
        d = _dir((query.get("matter") or "").strip(), ApiError)
        p = _file(d, query.get("path"), ApiError)
        if not p.is_file():
            raise ApiError(404, "No such file")
        if p.stat().st_size > MAX_TEXT:
            raise ApiError(413, "That file is too large to edit here")
        return {"path": str(query.get("path")).strip("/"), "text": p.read_text(encoding="utf-8", errors="replace"), "mtime": p.stat().st_mtime}

    @route("POST", "/api/cases/create")
    def create(req, query, body):
        matter = str(body.get("matter") or "").strip()
        d = _dir(matter, ApiError, must_exist=False)
        if d.exists():
            raise ApiError(409, matter + " already has a case file")
        title = re.sub(r"\s+", " ", str(body.get("title") or matter))[:120]
        client = re.sub(r"\s+", " ", str(body.get("client") or ""))[:120]
        d.mkdir(parents=True)
        (d / "CASE.md").write_text(TEMPLATE.format(title=title, matter=matter, client=client), encoding="utf-8")
        store.audit("operator", "case.create", {"matter": matter})
        return {"matter": matter}

    @route("POST", "/api/cases/save")
    def save(req, query, body):
        d = _dir(str(body.get("matter") or "").strip(), ApiError, must_exist=False)
        p = _file(d, body.get("path"), ApiError)
        text = body.get("text")
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_TEXT:
            raise ApiError(400, "text must be a string under %d KB" % (MAX_TEXT >> 10))
        if p.exists():
            if body.get("new"):
                raise ApiError(409, "A file with that name is already there")
            if body.get("expect_mtime") and abs(p.stat().st_mtime - float(body["expect_mtime"])) > 0.001:
                raise ApiError(409, "This file was changed by someone else since you opened it. Reload it and try again")
            h = d / ".history"
            h.mkdir(exist_ok=True)
            (h / ("%s.%d" % (p.name, int(time.time())))).write_bytes(p.read_bytes())
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(".%s.tmp" % p.name)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
        store.audit("operator", "case.save", {"matter": d.name, "path": str(body.get("path"))})
        return {"path": str(body.get("path")).strip("/"), "mtime": p.stat().st_mtime}

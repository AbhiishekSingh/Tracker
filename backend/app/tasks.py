"""Tasks inside modules: the four checkpoints, manager issues, the task timeline and its attachments.

Rules (enforced here, for the website and the Claude connector alike):
  Developed      developer, admin, or Claude
  Tested         developer or admin, and only after Developed. Pass or Fail.
  Live           developer or admin, and only after Tested = Pass
  Manager check  manager or admin, and only after Live. Confirm, or report an issue.
Reporting an issue sends the task back: Developed, Tested and Live are cleared and the task needs all
four checkpoints again. Each issue also opens (or adds to) a row in the project's Feedback list, and
that row is closed when the manager confirms the task.
"""
import secrets

from sqlalchemy import select

from .db import Attachment, Item, Project, SessionLocal, TaskNote
from .events import bus
from .schema import OPTIONS, STEP_NAME, STEP_ROLES, STEPS, ValidationError, task_state
from .store import CLOSED, _log, item_out, now_stamp, today

MAX_TEXT = 5000


class Forbidden(PermissionError):
    pass


def note_out(n: TaskNote, files: list[Attachment]) -> dict:
    return {"id": n.id, "task": n.task_id, "kind": n.kind, "text": n.text, "who": n.who, "whoId": n.who_id, "role": n.role,
            "at": n.at, "round": n.round,
            "files": [{"id": a.id, "name": a.name, "kind": a.kind, "mime": a.mime, "size": a.size,
                       "originalSize": a.original_size, "status": a.status, "who": a.who, "whoId": a.who_id, "at": a.at}
                      for a in files if a.note_id == n.id]}


def notes(task_id: str) -> list[dict]:
    with SessionLocal() as s:
        ns = s.scalars(select(TaskNote).where(TaskNote.task_id == task_id).order_by(TaskNote.id)).all()
        fs = s.scalars(select(Attachment).where(Attachment.task_id == task_id).order_by(Attachment.at)).all()
        return [note_out(n, fs) for n in ns]


def _task(s, task_id: str) -> Item:
    it = s.get(Item, task_id)
    if not it or it.section != "tasks":
        raise ValidationError("No task with that id")
    return it


def _stamp(who: str) -> dict:
    return {"by": who, "at": now_stamp()}


def _module_name(s, d: dict) -> str:
    m = s.get(Item, d.get("module") or "")
    return (m.data or {}).get("name", "") if m and m.section == "modules" else ""


def _add_note(s, it: Item, kind: str, text: str, who: str, who_id, role: str) -> TaskNote:
    n = TaskNote(task_id=it.id, kind=kind, text=(text or "").strip()[:MAX_TEXT], who=who, who_id=who_id, role=role,
                 at=now_stamp(), round=int((it.data or {}).get("round") or 1))
    s.add(n)
    s.flush()
    return n


def _save(s, it: Item, data: dict, who: str, via: str, change: str):
    before = dict(it.data or {})
    it.data = data
    it.updated_at, it.updated_by, it.via, it.last_change = now_stamp(), who, via, change
    _log(s, who, via, "item", it.id, "update", before, data, f"{data.get('title', '')}: {change}")


def _feedback(s, it: Item, fields: dict, who: str, via: str) -> Item | None:
    """Update the Feedback row linked to this task (if any) with plain field values."""
    fid = (it.data or {}).get("fb")
    fb = s.get(Item, fid) if fid else None
    if not fb or fb.section != "feedback":
        return None
    before = dict(fb.data or {})
    fb.data = {**before, **fields}
    fb.updated_at, fb.updated_by, fb.via = now_stamp(), who, via
    fb.last_change = f"Status → {fields['status']}" if "status" in fields and fields["status"] != before.get("status") else "Edited"
    _log(s, who, via, "item", fb.id, "update", before, fb.data, fb.data.get("point", ""))
    return fb


def check(task_id: str, step: str, value, who: str, role: str, who_id=None, via: str = "web", text: str = "") -> dict:
    """Set or clear one checkpoint. value: dev/live True|False, test 'Pass'|'Fail'|'', mgr 'Confirmed'|''."""
    if step not in STEPS:
        raise ValidationError("Unknown step")
    if role not in STEP_ROLES[step]:
        allowed = " or ".join(sorted(r for r in STEP_ROLES[step] if r != "claude"))
        raise Forbidden(f"Only a {allowed} can change {STEP_NAME[step]}")
    with SessionLocal() as s:
        it = _task(s, task_id)
        d = dict(it.data or {})
        fb_fields = None
        if step == "dev":
            on = bool(value)
            if on and d.get("dev"):
                return {"task": item_out(it), "note": None}
            if on:
                d["dev"] = _stamp(who)
                change, label = "Developed ✓", "Marked Developed"
                if d.get("fb"):
                    fb_fields = {"status": "In Progress"}
            else:
                for k in ("dev", "test", "live"):
                    d.pop(k, None)
                if (d.get("mgr") or {}).get("state") == "Confirmed":
                    d.pop("mgr", None)
                change, label = "Developed unticked", "Unticked Developed (later steps cleared)"
        elif step == "test":
            v = str(value or "")
            if v not in ("Pass", "Fail", ""):
                raise ValidationError("Test result must be Pass or Fail")
            if v and not d.get("dev"):
                raise ValidationError("Tick Developed before recording a test result")
            if v:
                d["test"] = {**_stamp(who), "result": v}
                if v == "Fail":
                    d.pop("live", None)
                change, label = f"Tested: {v}", f"Test result: {v}"
            else:
                d.pop("test", None)
                d.pop("live", None)
                change, label = "Test result cleared", "Cleared test result (Live cleared)"
            if (d.get("mgr") or {}).get("state") == "Confirmed":
                d.pop("mgr", None)
        elif step == "live":
            on = bool(value)
            if on and (d.get("test") or {}).get("result") != "Pass":
                raise ValidationError("A task goes Live only after its test has passed")
            if on:
                d["live"] = _stamp(who)
                change, label = "Live ✓", "Marked Live"
            else:
                d.pop("live", None)
                if (d.get("mgr") or {}).get("state") == "Confirmed":
                    d.pop("mgr", None)
                change, label = "Live unticked", "Unticked Live"
        else:  # mgr
            v = str(value or "")
            if v not in ("Confirmed", ""):
                raise ValidationError("Use Confirm, or report an issue")
            if v and not d.get("live"):
                raise ValidationError("The manager confirms a task after it is Live")
            if v:
                d["mgr"] = {**_stamp(who), "state": "Confirmed"}
                change, label = "Manager confirmed ✓", "Confirmed working"
                if d.get("fb"):
                    fb_fields = {"status": "Done", "resolution": f"Fixed and confirmed working by {who} on {today()}."}
            else:
                d.pop("mgr", None)
                change, label = "Manager confirmation removed", "Removed confirmation"
        _save(s, it, d, who, via, change)
        confirm = step == "mgr" and bool(value)
        body = (text or "").strip()
        _add = body if confirm and body else (f"{label}. {body}" if body else label)
        n = _add_note(s, it, "confirm" if confirm else "check", _add, who, who_id, role)
        fb = _feedback(s, it, fb_fields, who, via) if fb_fields else None
        s.commit()
        out, nid = item_out(it), n.id
    bus.publish({"t": "item", "d": out})
    if fb is not None:
        bus.publish({"t": "item", "d": item_out(fb)})
    bus.publish({"t": "notes", "task": task_id})
    return {"task": out, "note": nid}


def raise_issue(task_id: str, text: str, priority: str, who: str, role: str, who_id=None, via: str = "web") -> dict:
    if role not in STEP_ROLES["mgr"]:
        raise Forbidden("Only a manager or admin can report an issue on a task")
    text = (text or "").strip()
    if not text:
        raise ValidationError("Describe what is wrong")
    if priority not in OPTIONS["prio"]:
        priority = "Medium"
    with SessionLocal() as s:
        it = _task(s, task_id)
        d = dict(it.data or {})
        rnd = int(d.get("round") or 1)
        if d.get("dev") or d.get("mgr"):
            rnd += 1  # a fresh round of work starts with this issue
        for k in ("dev", "test", "live"):
            d.pop(k, None)
        d["mgr"] = {**_stamp(who), "state": "Issue"}
        d["round"] = rnd
        # Feedback row: add to the open one for this task, or open a new one.
        fid = d.get("fb")
        fb = s.get(Item, fid) if fid else None
        proj = s.get(Project, it.project_id)
        mod = _module_name(s, d)
        if fb is not None and fb.section == "feedback" and (fb.data or {}).get("status") not in CLOSED:
            before = dict(fb.data or {})
            prev = before.get("resolution") or ""
            fb.data = {**before, "resolution": (prev + ("\n" if prev else "") + f"Issue again {today()} ({who}): {text}")[:MAX_TEXT],
                       "status": "Open"}
            if OPTIONS["prio"].index(priority) < OPTIONS["prio"].index(before.get("priority") or "Low"):
                fb.data["priority"] = priority
            fb.updated_at, fb.updated_by, fb.via, fb.last_change = now_stamp(), who, via, "Issue reported again"
            _log(s, who, via, "item", fb.id, "update", before, fb.data, fb.data.get("point", ""))
        else:
            ords = s.scalars(select(Item.ord).where(Item.project_id == it.project_id, Item.section == "feedback")).all()
            phase = "Post Go-Live" if proj and (proj.data or {}).get("status") == "Live" else "UAT"
            fb = Item(id="i" + secrets.token_hex(6), project_id=it.project_id, section="feedback", ord=max(ords, default=0) + 1,
                      data={"point": f"{d.get('title', 'Task')}: {text}"[:MAX_TEXT], "priority": priority, "status": "Open",
                            "phase": phase, "raisedBy": who, "raisedOn": today(), "module": mod,
                            "assignedTo": d.get("assignee", ""), "task": it.id,
                            "resolution": "Reported on the task by the manager; screenshots and videos are on the task."},
                      updated_at=now_stamp(), updated_by=who, via=via, last_change="Added")
            s.add(fb)
            s.flush()
            _log(s, who, via, "item", fb.id, "create", None, fb.data, fb.data["point"])
            d["fb"] = fb.id
        _save(s, it, d, who, via, "Issue reported")
        n = _add_note(s, it, "issue", f"[{priority}] {text}", who, who_id, role)
        s.commit()
        out, fout, nid = item_out(it), item_out(fb), n.id
    bus.publish({"t": "item", "d": out})
    bus.publish({"t": "item", "d": fout})
    bus.publish({"t": "notes", "task": task_id})
    return {"task": out, "note": nid, "feedback": fout["id"]}


def reply(task_id: str, text: str, who: str, role: str, who_id=None, via: str = "web") -> dict:
    text = (text or "").strip()
    if not text:
        raise ValidationError("Write a reply")
    with SessionLocal() as s:
        it = _task(s, task_id)
        n = _add_note(s, it, "reply", text, who, who_id, role)
        s.commit()
        nid = n.id
    bus.publish({"t": "notes", "task": task_id})
    return {"note": nid}


def note_owner(note_id: int) -> tuple[TaskNote | None, Item | None]:
    with SessionLocal() as s:
        n = s.get(TaskNote, note_id)
        return n, (s.get(Item, n.task_id) if n else None)


def add_task(project: str, module: str, title: str, notes_: str = "", assignee: str = "", who: str = "", via: str = "web",
             developed: bool = False) -> dict:
    """Used by the connector. module may be a module row id or a module name in that project."""
    title = (title or "").strip()
    if not title:
        raise ValidationError("A task needs a title")
    with SessionLocal() as s:
        if not s.get(Project, project):
            raise ValidationError("Unknown project")
        mid = ""
        if module:
            m = s.get(Item, module)
            if m and m.section == "modules" and m.project_id == project:
                mid = m.id
            else:
                ms = s.scalars(select(Item).where(Item.project_id == project, Item.section == "modules")).all()
                hit = [x for x in ms if (x.data or {}).get("name", "").strip().lower() == module.strip().lower()]
                if not hit:
                    hit = [x for x in ms if module.strip().lower() in (x.data or {}).get("name", "").lower()]
                if len(hit) != 1:
                    names = ", ".join(f"{x.id} ({(x.data or {}).get('name', '')})" for x in ms)
                    raise ValidationError(f"Module not found or ambiguous. Modules in this project: {names}")
                mid = hit[0].id
        ords = s.scalars(select(Item.ord).where(Item.project_id == project, Item.section == "tasks")).all()
        d = {"title": title[:MAX_TEXT], "module": mid, "notes": (notes_ or "")[:MAX_TEXT], "assignee": (assignee or "")[:200], "round": 1}
        if developed:
            d["dev"] = _stamp(who)
        it = Item(id="t" + secrets.token_hex(6), project_id=project, section="tasks", ord=max(ords, default=0) + 1, data=d,
                  updated_at=now_stamp(), updated_by=who, via=via, last_change="Added" + (" · Developed ✓" if developed else ""))
        s.add(it)
        s.flush()
        _log(s, who, via, "item", it.id, "create", None, d, title)
        if developed:
            _add_note(s, it, "check", "Marked Developed", who, None, "claude" if via == "claude" else "")
        s.commit()
        out = item_out(it)
    bus.publish({"t": "item", "d": out})
    return out


def brief(x: dict) -> dict:
    """Short form of a task for the connector."""
    return {"id": x["id"], "project": x["p"], "module": x.get("module", ""), "title": x.get("title", ""), "state": task_state(x),
            "developed": bool(x.get("dev")), "test": (x.get("test") or {}).get("result", ""), "live": bool(x.get("live")),
            "manager": (x.get("mgr") or {}).get("state", ""), "assignee": x.get("assignee", "")}

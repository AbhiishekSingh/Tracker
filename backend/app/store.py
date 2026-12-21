"""All reads and writes of tracker data go through here, from the website and from Claude alike.
Every write is validated, recorded in the change history and broadcast live."""
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from .config import UPLOAD_DIR
from .db import Attachment, Change, Item, Project, SessionLocal, TaskNote
from .events import bus
from .schema import PROJECT_FIELDS, SECTIONS, STEPS, TITLE, ValidationError, check_no_secrets, clean, task_state

IST = timezone(timedelta(hours=5, minutes=30))
CLOSED = {"Done", "Deferred", "Rejected"}


def now_stamp() -> str:
    return datetime.now(IST).strftime("%Y-%m-%dT%H:%M")


def today() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def item_out(it: Item) -> dict:
    return {**(it.data or {}), "id": it.id, "p": it.project_id, "s": it.section, "ord": it.ord,
            "updatedAt": it.updated_at, "updatedBy": it.updated_by, "via": it.via, "lastChange": it.last_change}


def project_out(p: Project) -> dict:
    return {**(p.data or {}), "id": p.id, "order": p.ord, "updatedAt": p.updated_at, "updatedBy": p.updated_by, "via": p.via}


def title_of(section: str, data: dict) -> str:
    return data.get(TITLE.get(section, ""), "") or data.get("env", "") or "(untitled)"


def _note(before: dict | None, after: dict) -> str:
    if before is None:
        return "Added"
    for k in ("status", "result", "priority"):
        if k in after and after.get(k) != before.get(k):
            return f"{k.capitalize()} → {after[k]}"
    return "Edited"


def _log(s, who, via, entity, eid, action, before, after, note=""):
    s.add(Change(who=who, via=via, entity=entity, entity_id=eid, action=action, before=before, after=after, note=note))


def state() -> dict:
    with SessionLocal() as s:
        ps = s.scalars(select(Project).order_by(Project.ord)).all()
        its = s.scalars(select(Item)).all()
        return {"projects": [project_out(p) for p in ps], "items": [item_out(i) for i in its]}


def get_item(item_id: str) -> dict | None:
    with SessionLocal() as s:
        it = s.get(Item, item_id)
        return item_out(it) if it else None


def save_project(pid: str | None, fields: dict, who: str, via: str = "web") -> dict:
    data = clean(fields, PROJECT_FIELDS)
    with SessionLocal() as s:
        p = s.get(Project, pid) if pid else None
        if p is None:
            if not data.get("name"):
                raise ValidationError("A project needs a name")
            base = re.sub(r"[^a-z0-9]+", "-", data["name"].lower()).strip("-")[:30] or "project"
            pid = pid or f"{base}-{secrets.token_hex(2)}"
            n = len(s.scalars(select(Project.id)).all())
            p = Project(id=pid, ord=n + 1, data={})
            s.add(p)
            before = None
        else:
            before = dict(p.data or {})
        p.data = {**(p.data or {}), **data}
        p.updated_at, p.updated_by, p.via = now_stamp(), who, via
        _log(s, who, via, "project", p.id, "create" if before is None else "update", before, p.data)
        s.commit()
        out = project_out(p)
    bus.publish({"t": "project", "d": out})
    return out


def save_item(item_id: str | None, project_id: str, section: str, fields: dict, who: str, via: str = "web") -> dict:
    if section not in SECTIONS:
        raise ValidationError("Unknown section")
    data = clean(fields, SECTIONS[section])
    check_no_secrets(section, data)
    with SessionLocal() as s:
        if not s.get(Project, project_id):
            raise ValidationError("Unknown project")
        it = s.get(Item, item_id) if item_id else None
        if it is None:
            if item_id:
                raise ValidationError("No row with that id")
            ords = s.scalars(select(Item.ord).where(Item.project_id == project_id, Item.section == section)).all()
            it = Item(id="i" + secrets.token_hex(6), project_id=project_id, section=section, ord=max(ords, default=0) + 1, data={})
            s.add(it)
            before = None
        else:
            before = dict(it.data or {})
        merged = {**(it.data or {}), **data}
        it.data = merged
        it.updated_at, it.updated_by, it.via = now_stamp(), who, via
        it.last_change = _note(before, data)
        _log(s, who, via, "item", it.id, "create" if before is None else "update", before, merged, title_of(section, merged))
        s.commit()
        out = item_out(it)
    bus.publish({"t": "item", "d": out})
    return out


def delete_item(item_id: str, who: str, via: str = "web"):
    with SessionLocal() as s:
        it = s.get(Item, item_id)
        if not it:
            return
        _log(s, who, via, "item", it.id, "delete", item_out(it), None, title_of(it.section, it.data or {}))
        files = []
        if it.section == "tasks":
            files = [a.path for a in s.scalars(select(Attachment).where(Attachment.task_id == it.id)).all()]
            for a in s.scalars(select(Attachment).where(Attachment.task_id == it.id)).all():
                s.delete(a)
            for n in s.scalars(select(TaskNote).where(TaskNote.task_id == it.id)).all():
                s.delete(n)
        s.delete(it)
        s.commit()
    for f in files:
        try:
            (UPLOAD_DIR / f).unlink(missing_ok=True)
        except OSError:
            pass
    bus.publish({"t": "delete", "id": item_id})


def stats(pid: str, items: list[dict]) -> dict:
    mine = [x for x in items if x["p"] == pid]
    sec = lambda n: [x for x in mine if x["s"] == n]
    m, f, t, i, pr = sec("modules"), sec("feedback"), sec("testing"), sec("integrations"), sec("proto")
    tk = [task_state(x) for x in sec("tasks")]
    done = sum(1 for x in m if x.get("status") == "Done")
    last = sorted(pr, key=lambda x: x.get("ord", 0))[-1] if pr else None
    return {"modules": f"{done}/{len(m)} done", "openFeedback": sum(1 for x in f if x.get("status") not in CLOSED),
            "highOpen": sum(1 for x in f if x.get("priority") == "High" and x.get("status") not in CLOSED),
            "failedTests": sum(1 for x in t if x.get("result") == "Fail"),
            "integrationsLive": f"{sum(1 for x in i if x.get('status') == 'Live')}/{len(i)}",
            "prototype": "Not Started" if not last else (last.get("status") or "Not Reviewed"),
            "tasks": f"{tk.count('Confirmed')}/{len(tk)} confirmed", "taskIssues": tk.count("Issue"),
            "tasksAwaitingManager": tk.count("Awaiting manager")}


def import_state(payload: dict, who: str, only_new: bool = False) -> dict:
    """Load exported data. Existing rows with the same id are replaced, or skipped when only_new is set."""
    projects, items = payload.get("projects") or [], payload.get("items") or []
    np = ni = 0
    with SessionLocal() as s:
        for p in projects:
            pid = str(p.get("id", "")).strip()
            if not pid or (only_new and s.get(Project, pid) is not None):
                continue
            data = clean({k: v for k, v in p.items()}, PROJECT_FIELDS)
            row = s.get(Project, pid) or Project(id=pid, data={})
            row.ord = int(p.get("order") or 99)
            row.data = data
            row.updated_at, row.updated_by, row.via = p.get("updatedAt") or now_stamp(), who, "import"
            s.merge(row)
            np += 1
        s.flush()
        for x in items:
            sec, pid, iid = x.get("s"), x.get("p"), str(x.get("id", "")).strip()
            if sec not in SECTIONS or not iid or not s.get(Project, pid):
                continue
            if only_new and s.get(Item, iid) is not None:
                continue
            data = clean({k: v for k, v in x.items()}, SECTIONS[sec])
            if sec == "tasks":
                # Checkpoints are kept only when well-formed: {"by": "...", "at": "..."} (+ result / state).
                for k in STEPS:
                    v = x.get(k)
                    if isinstance(v, dict) and v.get("by") and v.get("at"):
                        keep = {"by": str(v["by"])[:120], "at": str(v["at"])[:20]}
                        if k == "test" and v.get("result") in ("Pass", "Fail"):
                            keep["result"] = v["result"]
                        if k == "mgr" and v.get("state") in ("Confirmed", "Issue"):
                            keep["state"] = v["state"]
                        if (k == "test" and "result" not in keep) or (k == "mgr" and "state" not in keep):
                            continue
                        data[k] = keep
                data["round"] = int(x.get("round") or 1)
            row = s.get(Item, iid) or Item(id=iid, project_id=pid, section=sec, data={})
            row.project_id, row.section, row.ord, row.data = pid, sec, int(x.get("ord") or 0), data
            row.updated_at = x.get("updatedAt") or ""
            row.updated_by = who if x.get("updatedAt") else ""
            row.via = "import"
            row.last_change = x.get("lastChange") or ""
            s.merge(row)
            ni += 1
        _log(s, who, "import", "all", "-", "import", None, None, f"{np} projects, {ni} rows")
        s.commit()
    bus.publish({"t": "reload"})
    return {"projects": np, "items": ni}

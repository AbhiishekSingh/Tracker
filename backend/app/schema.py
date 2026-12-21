"""The tracker's sections, fields and allowed values. Shared by the API and the Claude connector."""
import re

OPTIONS = {
    "pstatus": ["Planning", "Prototype", "Prototype Review", "In Development", "Testing", "UAT", "Live", "On Hold"],
    "phase": ["Prototype Review", "Development", "UAT", "Post Go-Live"],
    "prio": ["High", "Medium", "Low"],
    "fstatus": ["Open", "Accepted", "In Progress", "Done", "Deferred", "Rejected"],
    "review": ["Pending Review", "Changes Requested", "Approved", "Rejected"],
    "layer": ["Frontend", "Backend", "Database", "API", "Mobile", "DevOps"],
    "mstatus": ["Not Started", "In Progress", "Code Review", "Done", "Blocked"],
    "istatus": ["Planned", "In Progress", "Sandbox Done", "Live", "Issue"],
    "ienv": ["Sandbox", "Production", "Both"],
    "ttype": ["Unit", "Integration", "Functional", "UAT", "Regression", "Security", "Performance"],
    "result": ["Not Run", "Pass", "Fail", "Blocked"],
    "env": ["Dev", "Staging", "Production"],
    "dstatus": ["Planned", "Deployed", "Failed", "Rolled Back"],
    "ctype": ["Admin Login", "Database", "SSH / Server", "API Key", "Cloud Console", "Email / SMTP", "Other"],
}

# field: (type, options key or None)
SECTIONS = {
    "feedback": {"point": ("text", None), "priority": ("sel", "prio"), "status": ("sel", "fstatus"), "phase": ("sel", "phase"),
                 "assignedTo": ("text", None), "raisedOn": ("date", None), "raisedBy": ("text", None), "module": ("text", None),
                 "version": ("text", None), "resolution": ("text", None), "task": ("text", None)},
    "proto": {"version": ("text", None), "status": ("sel", "review"), "reviewedBy": ("text", None), "reviewDate": ("date", None),
              "sharedOn": ("date", None), "link": ("text", None), "notes": ("text", None)},
    "modules": {"name": ("text", None), "layer": ("sel", "layer"), "status": ("sel", "mstatus"), "developer": ("text", None),
                "start": ("date", None), "due": ("date", None), "notes": ("text", None)},
    "integrations": {"service": ("text", None), "status": ("sel", "istatus"), "env": ("sel", "ienv"), "owner": ("text", None),
                     "purpose": ("text", None), "docs": ("text", None), "credLoc": ("text", None), "notes": ("text", None)},
    "testing": {"scenario": ("text", None), "module": ("text", None), "type": ("sel", "ttype"), "result": ("sel", "result"),
                "date": ("date", None), "tester": ("text", None), "bug": ("text", None), "notes": ("text", None)},
    "deployment": {"env": ("sel", "env"), "version": ("text", None), "status": ("sel", "dstatus"), "date": ("date", None),
                   "host": ("text", None), "by": ("text", None), "rollback": ("text", None), "notes": ("text", None)},
    # Tasks: features inside a module. The four checkpoints (dev, test, live, mgr) are NOT editable here;
    # they change only through store.check_task / raise_issue, which enforce who may tick what.
    "tasks": {"title": ("text", None), "module": ("text", None), "assignee": ("text", None), "notes": ("text", None)},
    "credentials": {"system": ("text", None), "env": ("sel", "env"), "type": ("sel", "ctype"), "user": ("text", None),
                    "store": ("text", None), "owner": ("text", None), "rotated": ("date", None), "notes": ("text", None)},
}
TITLE = {"feedback": "point", "proto": "version", "modules": "name", "integrations": "service",
         "testing": "scenario", "deployment": "version", "credentials": "system", "tasks": "title"}

PROJECT_FIELDS = {"name": ("text", None), "status": ("sel", "pstatus"), "client": ("text", None), "lead": ("text", None),
                  "start": ("date", None), "golive": ("date", None), "stack": ("text", None), "repo": ("text", None),
                  "staging": ("text", None), "prod": ("text", None), "notes": ("text", None)}

MAX_LEN = 5000
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Values that look like secrets are refused in the Credentials section.
SECRET_RE = re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{20,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}|"
                       r"\bxox[abpr]-[A-Za-z0-9-]{10,}|password\s*[:=]\s*\S+)", re.I)


class ValidationError(ValueError):
    pass


def clean(fields: dict, spec: dict, partial: bool = True) -> dict:
    """Keep only known fields, check option values and dates, trim long text."""
    out = {}
    for k, v in (fields or {}).items():
        if k not in spec:
            continue
        if v is None or v == "":
            out[k] = ""
            continue
        v = str(v).strip()[:MAX_LEN]
        kind, opt = spec[k]
        if kind == "sel" and v not in OPTIONS[opt]:
            raise ValidationError(f"'{v}' is not allowed for {k}. Use one of: {', '.join(OPTIONS[opt])}")
        if kind == "date" and not DATE_RE.match(v):
            raise ValidationError(f"{k} must be a date as YYYY-MM-DD")
        out[k] = v
    return out


def check_no_secrets(section: str, fields: dict):
    if section != "credentials":
        return
    for k, v in fields.items():
        if isinstance(v, str) and SECRET_RE.search(v):
            raise ValidationError("That looks like a password or secret key. Store only the key name and where it is kept.")


# Task checkpoints, in order, and which roles may set each one.
STEPS = ("dev", "test", "live", "mgr")
STEP_NAME = {"dev": "Developed", "test": "Tested", "live": "Live", "mgr": "Manager check"}
STEP_ROLES = {"dev": {"admin", "developer", "claude"}, "test": {"admin", "developer"}, "live": {"admin", "developer"},
              "mgr": {"admin", "manager"}}


def task_state(d: dict) -> str:
    """One word for where a task stands."""
    m = (d.get("mgr") or {}).get("state")
    if m == "Issue" and not d.get("dev"):
        return "Issue"  # sent back by the manager; becomes "Needs testing" etc. once re-developed
    if m == "Confirmed":
        return "Confirmed"
    if d.get("live"):
        return "Awaiting manager"
    t = (d.get("test") or {}).get("result")
    if t == "Fail":
        return "Test failed"
    if t == "Pass":
        return "Ready to go live"
    if d.get("dev"):
        return "Needs testing"
    return "Not developed"

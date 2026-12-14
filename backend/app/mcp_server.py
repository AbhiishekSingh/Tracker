"""The Claude connector: an MCP server Claude reaches at https://<domain>/c/<TRACKER_MCP_TOKEN>/mcp.
Every change it makes goes through store.py, so it is validated, recorded and shown live on the website."""
from mcp.server.fastmcp import FastMCP

try:
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:  # older SDKs
    TransportSecuritySettings = None

from . import store
from .config import ALLOWED_HOSTS
from .schema import OPTIONS, PROJECT_FIELDS, SECTIONS, ValidationError

WHO = "Claude"


def _describe(spec):
    return ", ".join(f"{k} (one of: {' | '.join(OPTIONS[o])})" if t == "sel" else f"{k} (YYYY-MM-DD)" if t == "date" else k
                     for k, (t, o) in spec.items())


INSTRUCTIONS = (
    "Q1SSL project tracker: projects, each with rows in sections. Fields per section:\n"
    + "\n".join(f"- {s}: {_describe(spec)}" for s, spec in SECTIONS.items())
    + f"\nProject fields: {_describe(PROJECT_FIELDS)}.\n"
    "When the user reports work done in a chat, find the matching rows and update them (mark fixed feedback Done with a short "
    "resolution, update module status, add test results and deployment rows). Add new feedback rows for new requests with "
    "phase, raisedBy, raisedOn (today unless told), priority and status Open. Use only the allowed values. Never store passwords "
    "or secret key values: in credentials keep only the key name and where it is stored. Ask if the project is unclear. "
    "After changing anything, tell the user exactly what you changed."
)

security = None
if TransportSecuritySettings is not None:
    hosts = ALLOWED_HOSTS + ["127.0.0.1:*", "localhost:*"]
    security = TransportSecuritySettings(enable_dns_rebinding_protection=bool(ALLOWED_HOSTS), allowed_hosts=hosts,
                                         allowed_origins=["https://claude.ai", "https://*.claude.ai"])

mcp = FastMCP("Q1SSL Project Tracker", instructions=INSTRUCTIONS, stateless_http=True, json_response=True,
              streamable_http_path="/mcp", transport_security=security)


def _brief(x: dict) -> dict:
    o = {"id": x["id"], "project": x["p"], "section": x["s"], "title": store.title_of(x["s"], x)}
    for k in ("status", "result", "priority", "phase", "module", "assignedTo", "layer", "env", "version", "raisedOn", "date", "due"):
        if x.get(k):
            o[k] = x[k]
    n = x.get("resolution") or x.get("notes")
    if n:
        o["notes"] = str(n)[:160]
    return o


@mcp.tool()
def list_projects() -> list[dict]:
    """List every project with its id, name, status, client, go-live date and live counts (modules done, open and
    high-priority feedback, failed tests, prototype status)."""
    st = store.state()
    return [{"id": p["id"], "name": p.get("name", ""), "status": p.get("status", ""), "client": p.get("client", ""),
             "golive": p.get("golive", ""), **store.stats(p["id"], st["items"])} for p in st["projects"]]


@mcp.tool()
def find_items(project: str = "", section: str = "", query: str = "", open_only: bool = False, limit: int = 40) -> list[dict]:
    """Find rows. Filter by project id, section id (feedback, proto, modules, integrations, testing, deployment,
    credentials), a text query, and open_only (feedback that is not Done, Deferred or Rejected). Returns short rows with ids."""
    rows = store.state()["items"]
    if project:
        rows = [x for x in rows if x["p"] == project]
    if section:
        rows = [x for x in rows if x["s"] == section]
    if open_only:
        rows = [x for x in rows if x["s"] != "feedback" or x.get("status") not in store.CLOSED]
    if query:
        q = query.lower()
        rows = [x for x in rows if any(q in str(v).lower() for v in x.values())]
    rows.sort(key=lambda x: (x["p"], x["s"], x.get("ord", 0)))
    return [_brief(x) for x in rows[: max(1, min(limit, 100))]]


@mcp.tool()
def get_item(id: str) -> dict:
    """Return every field of one row by its id."""
    x = store.get_item(id)
    if not x:
        raise ValueError("No row with that id")
    return x


@mcp.tool()
def update_item(id: str, fields: dict) -> dict:
    """Change fields of one existing row. Pass only the fields to change, e.g. {"status": "Done", "resolution": "..."}."""
    x = store.get_item(id)
    if not x:
        raise ValueError("No row with that id")
    try:
        out = store.save_item(id, x["p"], x["s"], fields, WHO, "claude")
    except ValidationError as e:
        raise ValueError(str(e))
    return _brief(out)


@mcp.tool()
def add_item(project: str, section: str, fields: dict) -> dict:
    """Add a new row to a project's section. Returns the new row with its id."""
    try:
        out = store.save_item(None, project, section, fields, WHO, "claude")
    except ValidationError as e:
        raise ValueError(str(e))
    return _brief(out)


@mcp.tool()
def update_project(id: str, fields: dict) -> dict:
    """Change project-level fields (status, client, lead, start, golive, stack, repo, staging, prod, notes)."""
    st = {p["id"] for p in store.state()["projects"]}
    if id not in st:
        raise ValueError("Unknown project id")
    try:
        out = store.save_project(id, fields, WHO, "claude")
    except ValidationError as e:
        raise ValueError(str(e))
    return {"id": out["id"], "name": out.get("name"), "status": out.get("status")}

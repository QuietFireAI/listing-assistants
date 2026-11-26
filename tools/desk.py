#!/usr/bin/env python3
"""desk.py - the Broker Desk: one page that shows the broker what the swarm
is doing and lets them act on what is waiting for them.

    python tools/desk.py                 # your desk (console-state/), http://127.0.0.1:8765
    python tools/desk.py --showcase      # a separate showcase desk that replays the
                                         # ten operator scenes on synthetic data
    python tools/desk.py --lan           # reachable from a tablet on your network;
                                         # prints a link with an access code
    python tools/desk.py --config-dir scenes/config --script scenes/scene04_new_listing.jsonl
                                         # your desk, with a test script played into it one
                                         # step at a time, stopping at your moves

What the page shows (every number is read from the swarm itself: the hub's
holds and queues, the HITL manager's paused threads, and the audit log):
  - Needs you: messages held for your release (the exact content and who
    it goes to), paused threads waiting for continue or cancel, and the
    items in your queues (legal line, hot leads, complaints, questions,
    integrity violations, undeliverable messages).
  - Listings: one card per listing, with the steps the record shows done.
  - Leads: each captured lead; a hot lead with its five-minute clock.
  - Team: the twenty agents - working, waiting on you, idle, or a problem.
  - Proof: the audit chain check, how many outbound messages went to a
    vendor or the public and how many of those carried your signed
    release, and which outside connections exist.

What a button does:
  - Send: signs one disclosure.authority for that held message with your
    key - the same call `console.py session` makes for {"do": "release"}.
  - Continue / Cancel: signs one hitl.decision.authority - the same call as
    {"do": "decide"}.
  - Done (on a queue item): records `desk.acknowledged` on the audit log
    with your login. It changes nothing in the swarm; it only takes the
    item off your list.
  - Run today's checks: the daily clock, through the hub, as run_sweeps.py.
  - Don't send: signs the same key with decision "decline" (and your
    reason, if you type one) - Hub.decline_disclosure removes that one held
    message unsent and writes disclosure.declined to the audit log. Same
    call as {"do": "decline"}. A signed "don't send" can never be used as a
    "send", nor the other way round.

One process at a time: the desk holds the swarm open and saves its state
after every action. While it runs it writes desk.lock in the state folder,
and console.py and run_sweeps.py refuse to start against that folder.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import hmac
import re
import http.server
import json
import os
import secrets
import shutil
import sys
import threading
import time
import urllib.parse

# Only attested source runs (2026-10-14): this process compiles its bytecode
# into a new private folder, set before any module of this repository is
# imported, so a .pyc planted beside a source file is never loaded. The
# folder is removed when the process ends; one left by a hard-killed run
# stays in the temp folder (no other run removes it: it could belong to a
# desk that is still running).
import atexit as _atexit, shutil as _shutil, tempfile as _tempfile  # noqa: E401,E402
if not getattr(sys, "_listing_fresh_bytecode", False):
    sys.pycache_prefix = _tempfile.mkdtemp(prefix="listing-pyc-")
    _atexit.register(_shutil.rmtree, sys.pycache_prefix, True)
    sys._listing_fresh_bytecode = True

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, ROOT)
sys.path.insert(0, TOOLS)

class _LazyModule:
    """console.py is imported on first use, not when the desk is loaded, so
    main() checks the install (2026-10-14) before console's code runs."""
    __slots__ = ("_name",)

    def __init__(self, name):
        object.__setattr__(self, "_name", name)

    def _module(self):
        import importlib
        return importlib.import_module(object.__getattribute__(self, "_name"))

    def __getattr__(self, attr):
        return getattr(self._module(), attr)

    def __setattr__(self, attr, value):
        setattr(self._module(), attr, value)


console = _LazyModule("console")

PAGE = os.path.join(TOOLS, "desk.html")
# The broker's page, as a product: README, manual and the page itself name
# this number, and tests_listing/test_desk_manual.py keeps them agreeing.
DESK_UI_VERSION = "1"
FONTS = os.path.join(TOOLS, "fonts")
FONT_FILES = {"manrope-latin-wght-normal.woff2", "manrope-latin-ext-wght-normal.woff2"}
GATED = {"counterparty", "public"}
QUEUE_TITLE = {
    "escalation.legal_line": "Legal line - yours to answer",
    "escalation.hot_lead": "Hot lead - call now",
    "escalation.complaint": "Upset client - nothing was sent back",
    "clarification.request": "A question for you",
    "integrity.violation": "Refused: unsigned or tampered",
    "dead.letter": "Could not be delivered",
    # agent isolation (2026-10-26): an agent stopped behind its portal
    "portal.violation": "An agent broke a rule and was stopped",
    "portal.crash": "An agent stopped working",
}
REPLY_AGENTS = ["03", "04", "12", "13", "16", "20"]   # agents with a reply handler (Agent 11)


# ----------------------------------------------------------------- the day's work
# What the swarm did, counted from the audit log for one day (the desk
# computer's local date). Every count is a count of log entries matching
# the rule beside it, and each row carries those entries, so a number can
# be checked one entry at a time. Nothing here is estimated.
def _env(intent, frm=None, to=None, payload=None):
    def m(e):
        return (e.get("kind") == "envelope.persisted" and e.get("intent") == intent
                and (frm is None or e.get("from_agent") == frm)
                and (to is None or e.get("to_agent") == to)
                and (payload is None or payload(e.get("payload") or {})))
    return m


def _kind(kind, pred=None):
    return lambda e: e.get("kind") == kind and (pred is None or pred(e))


TALLY = [
    ("Done for you", [
        ("leads", "Leads captured", _env("lead.captured")),
        ("hot", "Hot leads flagged to you", _kind("escalation.raised",
                                                 lambda e: e.get("queue") == "escalation.hot_lead")),
        ("client_messages", "Client messages written and released", _env("client.message.send", to="external")),
        ("client_replies", "Client replies routed", _env("client.reply", frm="external")),
        ("vendor", "Vendor bookings sent", _env("vendor.schedule", to="external")),
        ("marketing", "Marketing campaigns published", _env("campaign.publish", to="external")),
        ("copy", "Listing descriptions checked by compliance", _env("content.verdict")),
        ("docs", "Documents requested", _env("doc.request")),
        ("deadlines", "Deadline alerts raised", _env("deadline.alert", to="18")),
        ("showings", "Showings put on the calendar", _env("calendar.event", frm="06",
                                                            payload=lambda p: p.get("event") == "showing")),
        ("files", "Files filed in client folders", _kind("drawer.filed")),
        ("reports", "Reports delivered to you", _env("report.package", to="human")),
        ("checks", "Daily check runs", _kind("sweep.completed")),
        ("closed", "Transactions closed", _env("transaction.closed", to="14")),
    ]),
    ("Protected", [
        ("held", "Messages held for your signature", _kind("absolute_signal.hold")),
        ("caught", "Compliance problems caught", _env("content.verdict",
                                                       payload=lambda p: p.get("verdict") == "flagged")),
        ("refused", "Unsigned or tampered messages refused", _kind("integrity.violation")),
        ("raised", "Items raised for a person (legal line, complaints, questions)",
         lambda e: (e.get("kind") == "escalation.raised" and e.get("queue") != "escalation.hot_lead")
         or (e.get("kind") == "envelope.persisted" and e.get("intent") == "clarification.request"
             and e.get("to_agent") == "queue")),
    ]),
    ("Your decisions", [
        ("released", "Releases you signed (Send)", _kind("disclosure.authorized")),
        ("declined", "Don't-sends you signed", _kind("disclosure.declined")),
        ("decided", "Continue / Cancel decisions", _kind("hitl.decision.authorized")),
        ("handled", "Items you marked Done or Called", _kind("desk.acknowledged")),
        ("signed", "Settings and listings you signed", lambda e: e.get("kind") == "envelope.persisted"
         and e.get("from_agent") == "human"
         and e.get("intent") in ("config.update", "listing.change.authorized")),
    ]),
]
TALLY_ITEMS_SHOWN = 30


def local_day(ts):
    return datetime.datetime.fromtimestamp(ts).date().isoformat()


def _tally_line(e):
    k = e.get("kind")
    if k == "envelope.persisted":
        frm, to = e.get("from_agent"), e.get("to_agent")
        who = "You" if frm == "human" else "Outside" if frm == "external" \
            else f"{frm} {NAMES.get(frm, '')}".strip()
        dest = "you" if to in ("human", "queue") else "outside" if to == "external" \
            else f"{to} {NAMES.get(to, '')}".strip()
        text = f"{who} → {dest}: {words(e.get('intent'))}"
        v = (e.get("payload") or {}).get("verdict")
        return text + (f" ({v})" if v else "")
    if k == "drawer.filed":
        return f"{e.get('category')}/{e.get('filename')}"
    if k == "escalation.raised":
        return f"raised to you: {QUEUE_TITLE.get(e.get('queue'), e.get('queue'))}"
    if k in ("disclosure.authorized", "disclosure.declined"):
        why = f" - {e.get('reason')}" if e.get("reason") else ""
        return f"{words(e.get('intent'))}{why}"
    if k == "hitl.decision.authorized":
        return f"decision: {e.get('decision')}"
    if k == "desk.acknowledged":
        return f"{e.get('title')} - by {e.get('by')}"
    if k == "absolute_signal.hold":
        return f"held: {words(e.get('intent'))} (to {e.get('audience')})"
    if k == "integrity.violation":
        return str(e.get("reason") or "refused")
    if k == "sweep.completed":
        return "the daily checks ran"
    return k


def day_tally(log, day=None):
    """The day's work, from the audit log. `day` is YYYY-MM-DD in the desk
    computer's local time (default: today). Returns the days that have
    entries, newest first, and per group the rows {key, label, count,
    items (up to TALLY_ITEMS_SHOWN, newest first), more}."""
    day = day or datetime.date.today().isoformat()
    days = sorted({local_day(e["ts"]) for e in log if e.get("ts")}, reverse=True)
    todays = [e for e in log if e.get("ts") and local_day(e["ts"]) == day]
    groups = []
    for gname, rows in TALLY:
        out = []
        for key, label, match in rows:
            hits = [e for e in todays if match(e)]
            if key == "closed":       # one transaction can close to more than one agent
                seen, uniq = set(), []
                for e in hits:
                    if e.get("client_context_id") not in seen:
                        seen.add(e.get("client_context_id"))
                        uniq.append(e)
                hits = uniq
            items = [{"ts": e.get("ts"), "ctx": e.get("client_context_id"), "text": _tally_line(e),
                      "entry": (e.get("entry_hash") or "")[:12]}
                     for e in reversed(hits[-TALLY_ITEMS_SHOWN:])]
            out.append({"key": key, "label": label, "count": len(hits), "items": items,
                        "more": max(0, len(hits) - TALLY_ITEMS_SHOWN)})
        groups.append({"name": gname, "rows": out})
    return {"day": day, "days": days if day in days else [day] + days, "groups": groups,
            "basis": "counted from the audit log; each line lists the entries behind its number"}


def now():
    return time.time()


def agent_names():
    import re
    out = {"00": "Dispatcher"}
    for d in sorted(os.listdir(ROOT)):
        if d[:2].isdigit() and d[2:3] == "-" and os.path.isfile(os.path.join(ROOT, d, "SKILL.md")):
            m = re.search(r"^# Agent \d\d - (.+?)(?: Agent)?\s*$",
                          open(os.path.join(ROOT, d, "SKILL.md"), encoding="utf-8").read(), re.M)
            out[d[:2]] = m.group(1) if m else d[3:]
    return out


NAMES = agent_names()


def words(intent):
    from gen_diagrams import phrase      # on first use, after main()'s check
    try:
        return phrase(intent)
    except KeyError:
        return intent


def short(value, n=160):
    s = value if isinstance(value, str) else json.dumps(value, default=str)
    return s if len(s) <= n else s[: n - 1] + "…"


def key_of(queue, record):
    body = json.dumps(record, sort_keys=True, default=str)
    return hashlib.sha256(f"{queue}|{body}".encode()).hexdigest()[:16]


def held_content(intent, ctx, payload):
    """What a held message would say, in plain fields."""
    p = payload if isinstance(payload, dict) else {}
    if intent == "vendor.schedule":
        return {"Vendor": p.get("vendor_id"), "Job": p.get("kind"),
                "For listing": ctx}
    if intent == "campaign.publish":
        c = p.get("content") if isinstance(p.get("content"), dict) else {}
        facts = [f.get("text") for f in c.get("facts", []) if isinstance(f, dict) and f.get("text")]
        out = {"For listing": c.get("ctx") or ctx}
        if facts:
            out["The ad says"] = " · ".join(facts)
        if p.get("action"):
            out["Action"] = p["action"]
        if c.get("notes"):
            out["Notes"] = "; ".join(map(str, c["notes"]))
        if p.get("source"):
            out["Copy"] = "approved description from 04" if p["source"] == "04_asset" else p["source"]
        return out
    return p


def queue_said(q, rec):
    """The words to show for a queue item."""
    payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
    if q == "integrity.violation":
        who = "you" if rec.get("from_agent") == "human" else rec.get("from_agent")
        return (f"A message claiming to be {who} was sent to "
                f"{rec.get('to_agent')} {NAMES.get(rec.get('to_agent'), '')} without a valid "
                f"signature ({rec.get('intent')}: {short(payload, 120)}). The hub refused it.")
    if q == "dead.letter":
        return f"{rec.get('intent')} to {rec.get('to_agent')} could not be delivered"
    return (rec.get("trigger") or rec.get("verbatim") or payload.get("verbatim")
            or payload.get("reason") or rec.get("reason"))


# ----------------------------------------------------------------- read model
class ReadModel:
    """Everything the page shows, computed from the live swarm and its log."""

    def __init__(self, desk):
        self.d = desk

    def build(self, day=None):
        sw = self.d.sw
        hub = sw.hub
        log = hub.audit.read()
        routes = json.load(open(os.path.join(ROOT, "identity", "routes.json"), encoding="utf-8"))["routes"]
        audience = {r["intent"]: r.get("audience") for r in routes
                    if "external" in r["receivers"]}
        acked = {e.get("item") for e in log if e.get("kind") == "desk.acknowledged"}
        return {
            "operator": self.d.operator,
            "ui_version": DESK_UI_VERSION,
            "mode": "playbooks" if getattr(self.d, "playbooks", False)
                    else "showcase" if self.d.showcase else "live",
            "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "needs_you": self.needs_you(hub, sw, acked),
            "listings": self.listings(log, hub),
            "leads": self.leads(log, hub, acked),
            "prospects": self.prospects(sw),
            "team": self.team(log, hub, sw),
            "proof": self.proof(log, hub, sw, audience),
            "activity": self.activity(log),
            "outbox": self.outbox(log),
            "day": day_tally(log, day),
            "showcase": self.d.show.status() if self.d.show else None,
            "last_action": self.d.last_action,
        }

    # ---- needs you
    def needs_you(self, hub, sw, acked):
        items = []
        for hid, e in hub._absolute_holds.items():
            items.append({
                "type": "held", "id": hid, "ctx": e.client_context_id,
                "intent": e.intent, "from": e.from_agent,
                "from_name": NAMES.get(e.from_agent, e.from_agent),
                "title": {"vendor.schedule": "Book a vendor",
                          "campaign.publish": "Publish marketing"}.get(e.intent, words(e.intent)),
                "to": "a vendor (the other side)" if e.intent == "vendor.schedule"
                      else "the public" if e.intent == "campaign.publish" else "outside",
                "content": held_content(e.intent, e.client_context_id, e.payload),
                "why": "It leaves the swarm for someone other than your client, "
                       "so it waits for your signed release."})
        for w in sw.hitl.get_pending_waits():
            items.append({
                "type": "wait", "id": w["wait_id"], "ctx": w["client_context_id"],
                "from": w["agent_id"], "from_name": NAMES.get(w["agent_id"], w["agent_id"]),
                "title": "Paused - your decision", "why": w.get("reason"),
                "needs_route": w["agent_id"] == "11",
                "route_choices": [{"id": a, "name": NAMES.get(a, a)} for a in REPLY_AGENTS],
                "paused": words(w.get("paused_intent") or "") if w.get("paused_intent") else None,
                "content": w.get("original_payload")})
        # P14 (owner request 2026-10-21): every message to a client who
        # complained is held by Agent 11 until you release it - a button,
        # not a hand-signed setting
        s11 = sw.spokes.get("11")
        for ctx in sorted(getattr(s11, "complaint_hold", ()) or ()):
            items.append({
                "type": "hold", "id": f"hold:{ctx}", "ctx": ctx, "from": "11",
                "from_name": NAMES.get("11", "11"),
                "title": "Messages to this client are held",
                "why": "After the complaint, nothing goes to this client (no nurture, no "
                       "updates) until you release the hold. Release it once you have "
                       "answered them yourself."})
        holds = set(hub._absolute_holds)
        for q, records in hub.queues.items():
            if q not in QUEUE_TITLE or q == "escalation.hot_lead":
                continue          # hot leads are shown on the lead cards, with their clock
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                if rec.get("absolute_signal") and rec.get("envelope_id") in holds:
                    continue      # already shown above as a held message
                if rec.get("absolute_signal"):
                    continue      # a hold that has since been released
                k = key_of(q, rec)
                if k in acked:
                    continue
                agent = rec.get("agent") or rec.get("from_agent")
                if agent == "human":
                    agent = None          # an unsigned "human" sender is not you
                said = queue_said(q, rec)
                case = None
                if q in ("portal.violation", "portal.crash"):
                    # the review agent's case file for this stop, when it is written
                    from dispatcher.review_agent import read_case
                    reviews = os.environ.get("LISTINGASSISTANTS_REVIEWS") or os.path.join(
                        self.d.state_dir, "reviews")
                    case = read_case(reviews, rec.get("alert_code"))
                items.append({
                    "type": "queue", "id": k, "queue": q, "title": QUEUE_TITLE[q],
                    "ctx": rec.get("client_context_id"), "from": agent,
                    "from_name": NAMES.get(agent, agent) if agent else None,
                    "said": short(str(said), 400) if said else None,
                    "case": case,
                    "content": rec})
        order = {"held": 0, "wait": 1, "hold": 2, "queue": 3}
        prio = {"escalation.legal_line": 0, "escalation.complaint": 1,
                "integrity.violation": 2, "dead.letter": 3, "clarification.request": 4}
        items.sort(key=lambda i: (order[i["type"]], prio.get(i.get("queue"), 9)))
        return items

    # ---- listings
    STEPS = [("signed", "Signed"), ("booked", "Booked"),
             ("photos", "Photos"), ("copy", "Copy OK"),
             ("live", "Live"), ("marketing", "Marketed"),
             ("contract", "Contract"), ("closed", "Closed")]
    LONG = {"signed": "signed by you", "booked": "photographer booked",
            "photos": "photos verified", "copy": "copy approved by compliance",
            "live": "live", "marketing": "marketing out",
            "contract": "under contract", "closed": "closed"}

    def listings(self, log, hub):
        cards = {}
        held_by_ctx = {}
        for hid, e in hub._absolute_holds.items():
            held_by_ctx.setdefault(e.client_context_id, []).append(e.intent)
        for e in log:
            if e.get("kind") != "envelope.persisted":
                continue
            ctx, intent = e.get("client_context_id"), e.get("intent")
            if intent == "listing.change.authorized" and e.get("from_agent") == "human":
                c = cards.setdefault(ctx, {"ctx": ctx, "done": {}, "flags": [],
                                           "facts": {}})
                nl = (e.get("payload") or {}).get("new_listing") or {}
                if nl:
                    c["facts"] = {k: nl[k] for k in ("beds", "price", "address") if k in nl}
                c["done"]["signed"] = e.get("ts")
            c = cards.get(ctx)
            if c is None:
                continue
            p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
            if intent == "vendor.schedule" and e.get("to_agent") == "external":
                c["done"].setdefault("booked", e.get("ts"))
            elif intent == "deliverable.release":
                c["done"].setdefault("photos", e.get("ts"))
            elif intent == "content.verdict":
                if p.get("verdict") == "approved":
                    c["done"].setdefault("copy", e.get("ts"))
                elif p.get("verdict") == "flagged":
                    c["flags"].append("Copy flagged by compliance - fix it before it markets")
            elif intent == "status.update" and p.get("status") == "active":
                c["done"].setdefault("live", e.get("ts"))
            elif intent == "status.update" and p.get("status") == "pending":
                c["done"].setdefault("contract", e.get("ts"))
            elif intent == "campaign.publish" and e.get("to_agent") == "external":
                c["done"].setdefault("marketing", e.get("ts"))
            elif intent == "transaction.closed":
                c["done"].setdefault("closed", e.get("ts"))
            elif intent == "clarification.request" and e.get("from_agent") in ("04", "05", "09"):
                c["flags"].append(short(p.get("reason") or "a question for you", 140))
        out = []
        for ctx, c in cards.items():
            waiting = []
            held_steps = set()
            for intent in held_by_ctx.get(ctx, []):
                step = {"vendor.schedule": "booked", "campaign.publish": "marketing"}.get(intent)
                if step:
                    held_steps.add(step)
                waiting.append({"vendor.schedule": "the vendor booking",
                                "campaign.publish": "the marketing"}.get(intent, intent))
            steps = []
            for key, label in self.STEPS:
                state = "done" if key in c["done"] else \
                    "you" if key in held_steps else "todo"
                steps.append({"key": key, "label": label, "state": state, "long": self.LONG[key]})
            reached = [s for s in steps if s["state"] == "done"]
            out.append({"ctx": ctx, "facts": c["facts"], "steps": steps,
                        "now": reached[-1]["long"].capitalize() if reached else "Not started",
                        "waiting_on_you": waiting, "flags": c["flags"][-3:],
                        "last_ts": max(c["done"].values()) if c["done"] else 0})
        out.sort(key=lambda c: -c["last_ts"])
        return out

    # ---- leads
    # ---- prospects (owner request 2026-10-21): Agent 19's prospects you
    # have not marked handled - the morning briefing's "prospects waiting"
    def prospects(self, sw):
        s19 = sw.spokes.get("19")
        if s19 is None:
            return []
        handled = getattr(s19, "prospects_handled", set())
        out = []
        for lid, r in s19.opportunities.items():
            if lid in handled:
                continue
            out.append({"id": lid, "zip": r.get("zip_code"), "source": r.get("source"),
                        "status": r.get("status_at_retrieval"),
                        "found": r.get("retrieval_timestamp"),
                        "do_not_call": r.get("dnc_status") == "on_dnc",
                        # the comps 10 found for it; None = no package (owner
                        # decision D-A16, 2026-10-28: no comp source is connected)
                        "comps": (r["market_context"].get("comp_count")
                                  if isinstance(r.get("market_context"), dict) else None)})
        return out

    def leads(self, log, hub, acked):
        leads = {}
        for e in log:
            k = e.get("kind")
            if k == "envelope.persisted" and e.get("intent") == "lead.inbound":
                p = e.get("payload") or {}
                leads.setdefault(e["client_context_id"], {
                    "ctx": e["client_context_id"], "name": p.get("name"),
                    "channel": p.get("channel"), "at": e.get("ts"),
                    "tier": None, "hot_since": None, "sla_s": None, "captured": False})
            elif k == "envelope.persisted" and e.get("intent") in ("lead.captured", "lead.updated"):
                if e["client_context_id"] in leads:
                    leads[e["client_context_id"]]["captured"] = True
            elif k == "escalation.raised" and e.get("queue") == "escalation.hot_lead":
                ld = leads.get(e.get("client_context_id"))
                if ld:
                    ld["tier"] = "HOT"
                    ld["hot_since"] = e.get("ts")
                    ld["sla_s"] = e.get("sla_s")
                    ld["do_not_contact"] = bool(e.get("do_not_contact"))
                    ld["dnc_reason"] = e.get("reason") if e.get("do_not_contact") else None
            elif k == "hitl.decision.authorized":
                ld = leads.get(e.get("client_context_id"))
                if ld:
                    ld["decided"] = e.get("decision")
            elif k == "decision.lead":
                ld = leads.get(e.get("client_context_id"))
                if ld and e.get("tier"):
                    ld["tier"] = ld["tier"] or e.get("tier")
        hot_records = {r.get("client_context_id"): r for r in hub.queues.get("escalation.hot_lead", [])
                       if isinstance(r, dict)}
        out = []
        for ld in leads.values():
            rec = hot_records.get(ld["ctx"])
            ld["hot_open"] = bool(rec) and key_of("escalation.hot_lead", rec) not in acked
            ld["ack_id"] = key_of("escalation.hot_lead", rec) if rec else None
            pending = bool(self.d.sw.hitl.get_pending_waits(ld["ctx"]))
            decided = ld.get("decided")
            ld["status"] = ((ld.get("dnc_reason") or "Hot - do not contact") if ld["hot_open"] and ld.get("do_not_contact") else
                            "Hot - call now" if ld["hot_open"] else
                            "Hot - handled" if ld["tier"] == "HOT" else
                            "Waiting for your decision" if pending else
                            "Closed by your decision" if decided == "REJECT_AND_ABORT" else
                            "Captured" if ld["captured"] else "Not captured")
            out.append(ld)
        out.sort(key=lambda l: (not l["hot_open"], -(l["at"] or 0)))
        return out

    # ---- team
    def team(self, log, hub, sw):
        last, waiting, problem = {}, {}, {}
        for e in log:
            k = e.get("kind")
            if k == "envelope.persisted":
                a = e.get("from_agent")
                if a and a[:1].isdigit():
                    if e.get("intent") not in ("interaction.log", "agent.status"):
                        last[a] = (e.get("intent"), e.get("client_context_id"), e.get("ts"))
                        problem.pop(a, None)
            elif k == "handoff.failed":
                a = e.get("agent")
                if a:
                    problem[a] = short(e.get("reason") or e.get("status") or "a handoff failed", 120)
        # what each agent is waiting on, as Agent 18 tracks it now (its live
        # wait list: an agent.status that was cleared is gone from it)
        for w in getattr(sw.spokes.get("18"), "waiting", {}).values():
            what = str(w.get("waiting_on")).replace("_", " ").replace(":", ": ")
            lst = waiting.setdefault(w.get("agent"), [])
            if what not in lst:
                lst.append(what)
        you = {}
        for hid, e in hub._absolute_holds.items():
            you[e.from_agent] = you.get(e.from_agent, 0) + 1
        for w in sw.hitl.get_pending_waits():
            you[w["agent_id"]] = you.get(w["agent_id"], 0) + 1
        tiles = []
        stopped = getattr(getattr(sw, "team", None), "stopped", {}) or {}
        for aid in sorted(NAMES):
            if aid == "00":
                continue
            if aid in stopped:
                state, note = "problem", "stopped: " + short(stopped[aid]["why"], 110)
            elif aid in problem:
                state, note = "problem", problem[aid]
            elif you.get(aid):
                state, note = "you", f"{you[aid]} waiting for you"
            elif waiting.get(aid):
                state, note = "waiting", "waiting on " + short(", ".join(waiting[aid]), 70)
            elif aid in last:
                state, note = "working", "last: " + words(last[aid][0])
            else:
                state, note = "idle", "nothing yet"
            tiles.append({"id": aid, "name": NAMES[aid], "state": state, "note": note,
                          "ctx": last.get(aid, (None, None, None))[1]})
        return tiles

    # ---- proof
    def proof(self, log, hub, sw, audience):
        chain = hub.audit.verify_chain()
        released = {e.get("envelope_id") for e in log if e.get("kind") == "absolute_signal.released"}
        gated_out = [e for e in log if e.get("kind") == "envelope.persisted"
                     and e.get("to_agent") == "external"
                     and audience.get(e.get("intent")) in GATED]
        signed_out = sum(1 for e in gated_out if e.get("envelope_id") in released)
        client_msgs = sum(1 for e in log if e.get("kind") == "envelope.persisted"
                          and e.get("intent") == "client.message.send")
        pager = self.d.pager is not None      # on only when this desk's swarm pages
        return {
            "chain_ok": bool(chain.get("ok")), "entries": len(log),
            "chain_detail": chain,
            "gated_out": len(gated_out), "gated_out_signed": signed_out,
            "held_now": len(hub._absolute_holds),
            "declined": sum(1 for e in log if e.get("kind") == "disclosure.declined"),
            "client_messages": client_msgs,
            "connections": [
                {"name": "MLS", "state": "not connected",
                 "note": "go-live is recorded here; confirming it on the MLS is yours"},
                {"name": "Email / SMS to clients", "state": "not connected",
                 "note": "a client message is released and recorded, not delivered to a phone"},
                {"name": "Text pager to you", "state": "on" if pager else "off",
                 "note": "pages carry the queue and client id only"},
                {"name": "Vendor roster", "state": sw.roster_info["verdict"],
                 "note": f"{len(sw.roster_info['vendors_loaded'])} vendors loaded"},
                {"name": "Identity provider (login + MFA)", "state": "not armed",
                 "note": "the hub checks your key's signature"},
                {"name": "Model-written remarks", "state": "on" if sw.hub.drafting.gate()["ok"] else "off",
                 "note": sw.hub.drafting.gate().get("reason") or ""},
            ]}

    # ---- activity
    # ---- outbox (owner decision 2026-10-21): what would have left the
    # business. No outside connection exists yet (TUNING_MANUAL, External
    # adapters - NOT YET WIRED): every message to "external" stops at a
    # stand-in, so this list is read from the audit log and says "not sent".
    # When an adapter lands, this wording must change with it.
    def outbox(self, log, n=40):
        words_for = {"client.message.send": "Message to the client",
                     "vendor.schedule": "Booking to a vendor",
                     "campaign.publish": "Ad to the public"}
        items = []
        for e in log:
            if e.get("kind") != "envelope.persisted" or e.get("to_agent") != "external":
                continue
            p = e.get("payload") or {}
            content = held_content(e.get("intent"), e.get("client_context_id"), p)
            if e.get("intent") == "client.message.send":
                content = {"Template": p.get("template"),
                           **({"Says": (p.get("variables") or {}).get("content", {}).get("text")}
                              if isinstance((p.get("variables") or {}).get("content"), dict) else {})}
            items.append({"ts": e.get("ts"), "ctx": e.get("client_context_id"),
                          "intent": e.get("intent"), "from": e.get("from_agent"),
                          "what": words_for.get(e.get("intent"), words(e.get("intent") or "")),
                          "content": {k: v for k, v in content.items() if v not in (None, "")}})
        items.reverse()
        return {"count": len(items), "items": items[:n],
                "connected": False,
                "note": "Not sent: no outside connections yet. This is what would have gone out."}

    def activity(self, log, n=25):
        out = []
        for e in reversed(log):
            k = e.get("kind")
            if k == "envelope.persisted" and e.get("intent") not in ("interaction.log", "agent.status",
                                                                     "record.request", "record.response",
                                                                     "clock.tick"):
                frm, to = e.get("from_agent"), e.get("to_agent")
                who = "You" if frm == "human" else "Outside" if frm == "external" \
                    else f"{frm} {NAMES.get(frm, '')}".strip()
                dest = "you" if to in ("human", "queue") else "outside" if to == "external" \
                    else f"{to} {NAMES.get(to, '')}".strip()
                out.append({"ts": e.get("ts"), "ctx": e.get("client_context_id"),
                            "text": f"{who} → {dest}: {words(e.get('intent'))}"})
            elif k == "absolute_signal.hold":
                out.append({"ts": e.get("ts"), "ctx": None, "kind": "hold",
                            "text": f"Held for your release: {words(e.get('intent'))}"})
            elif k == "disclosure.authorized":
                out.append({"ts": e.get("ts"), "ctx": None, "kind": "you",
                            "text": f"You signed the release: {words(e.get('intent'))}"})
            elif k == "disclosure.declined":
                why = f" ({e.get('reason')})" if e.get("reason") else ""
                out.append({"ts": e.get("ts"), "ctx": e.get("client_context_id"), "kind": "you",
                            "text": f"You signed Don't send: {words(e.get('intent'))}{why}"})
            elif k == "desk.acknowledged":
                out.append({"ts": e.get("ts"), "ctx": e.get("client_context_id"), "kind": "you",
                            "text": f"You marked done: {e.get('title')}"})
            elif k in ("human.notify_failed", "audit.tail_quarantined"):
                # a page that did not reach you, and a repair of the record:
                # both are yours to know about (2026-10-13), worded as in the
                # readable log
                from dispatcher.readable_audit import describe
                # a failed page needs you (highlighted like a hold); a repair
                # is information - its own quieter style (2026-10-13)
                out.append({"ts": e.get("ts"), "ctx": e.get("client_context_id"),
                            "kind": "hold" if k == "human.notify_failed" else "system",
                            "text": describe(k, e)[1]})
            if len(out) >= n:
                break
        return out


# ----------------------------------------------------------------- showcase
YOUR_MOVES = ("release", "decide", "decline")
PLAYBOOK_SPECS = os.path.join(ROOT, "synth", "playbooks", "specs", "PLAYBOOKS.jsonl")
PLAYBOOK_SETUP = os.path.join(ROOT, "synth", "tuples", "setup.jsonl")
PLAYBOOK_CONFIG = os.path.join(ROOT, "synth", "tuples", "config")
PLAYBOOK_ORDER = []


def playbook_lines():
    """The 24 playbook sessions in order, each line tagged with its playbook,
    its name (identity/playbooks.json) and what it is for (the summary in
    docs/PLAYBOOKS.md, up to its first full stop)."""
    table = json.load(open(os.path.join(ROOT, "identity", "playbooks.json"), encoding="utf-8"))["playbooks"]
    doc = open(os.path.join(ROOT, "docs", "PLAYBOOKS.md"), encoding="utf-8").read()
    purpose = {}
    for m in re.finditer(r"^## Playbook (P\d\d) - .+?$\n\n\*\*Summary:\*\* (.+?)$", doc, re.M):
        text = m.group(2).split(": ", 1)[-1]
        first = text.split(". ")[0].rstrip(".") + "."
        purpose[m.group(1)] = first[:1].upper() + first[1:]
    lines = []
    PLAYBOOK_ORDER.clear()
    for n, raw in enumerate(open(PLAYBOOK_SPECS, encoding="utf-8"), 1):
        if not raw.strip():
            continue
        spec = json.loads(raw)
        pb = spec["id"]
        PLAYBOOK_ORDER.append(pb)
        title = f"{pb} {table.get(pb, {}).get('name', '')}".strip()
        for a in spec["lines"]:
            lines.append({"scene": n, "title": title, "pb": pb,
                          "purpose": purpose.get(pb), "a": a})
    return lines


# the hour the two shows run at: noon on the synthetic sessions' first day
SHOW_CLOCK = "2026-10-15T12:00:00"


class Showcase:
    """Plays session lines into the desk, one line per step. Lines that are
    yours (release, decide, decline) are not run for you: the step waits
    until you press the button on the held message or the paused thread,
    exactly as you would in real use.

    Two uses: the showcase (no files given) replays the ten operator scenes
    on synthetic state; a test script (--script FILE, live mode) plays your
    own session files into your own desk, with your key. A script's place is
    saved in the state folder, keyed to the files' fingerprint, so a
    restarted desk resumes it instead of playing lines twice."""

    @staticmethod
    def read_script(files):
        """Every line of the script files, checked before the desk starts:
        a broken line is refused with its file and line number."""
        lines = []
        for n, f in enumerate(files, 1):
            for i, line in enumerate(open(f, encoding="utf-8"), 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    a = json.loads(line)
                except ValueError as e:
                    raise SystemExit(f"{f} line {i} is not a JSON line: {e}")
                if not isinstance(a, dict) or "do" not in a:
                    raise SystemExit(f'{f} line {i} has no "do": {line[:80]}')
                lines.append({"scene": n, "title": os.path.basename(f), "a": a})
        return lines

    def __init__(self, desk, files=None, lines=None, playbooks=False):
        self.d = desk
        self.lines = []
        self.kind = "playbooks" if playbooks else ("script" if files else "showcase")
        self.report = None
        if self.kind != "script":
            # 2026-11-14: the two shows replay dated synthetic sessions, so
            # they run on the sessions' own noon, as the playbook runner and
            # the demo do. On the machine's clock, a show played between
            # 21:00 and 08:00 held every client message for quiet hours and
            # P01's outbox had no message to the seller. A script of your
            # own (live mode) stays on the real clock.
            os.environ["LISTING_CLOCK_NOW"] = SHOW_CLOCK
        if playbooks:
            # owner request 2026-10-21: all 24 playbooks on the desk, each in
            # a fresh office (its own folder), exactly the sessions that
            # `run_tuples.py --set playbooks` checks
            self.lines = playbook_lines()
            fp = hashlib.sha256()
            for f in (PLAYBOOK_SPECS, PLAYBOOK_SETUP):
                fp.update(open(f, "rb").read())
            self.fingerprint = fp.hexdigest()
            self.progress_path = os.path.join(desk.state_dir, "playbook-progress.json")
        elif files:
            self.lines = lines if lines is not None else self.read_script(files)
            fp = hashlib.sha256()
            for f in files:
                fp.update(open(f, "rb").read())
            self.fingerprint = fp.hexdigest()
            self.progress_path = os.path.join(desk.state_dir, "script-progress.json")
        else:
            manual = open(os.path.join(ROOT, "docs", "OPERATOR_TESTING_MANUAL.md"), encoding="utf-8").read()
            import re
            titles = {int(m.group(1)): m.group(2) for m in
                      re.finditer(r"^## Scene (\d+) - (.+?) \(`scene\d+_[a-z_]+\.jsonl`\)$", manual, re.M)}
            for f in sorted(x for x in os.listdir(os.path.join(ROOT, "scenes")) if x.endswith(".jsonl")):
                n = int(f[5:7])
                for line in open(os.path.join(ROOT, "scenes", f), encoding="utf-8"):
                    line = line.strip()
                    if line and not line.startswith("#"):
                        self.lines.append({"scene": n, "title": titles.get(n, f), "a": json.loads(line)})
            self.fingerprint = self.progress_path = None
        self.pos = 0
        self.log = []
        self.reached = set()      # your lines the player has shown you
        if self.progress_path and os.path.exists(self.progress_path):
            saved = json.load(open(self.progress_path, encoding="utf-8"))
            if saved.get("fingerprint") == self.fingerprint:
                self.pos = int(saved.get("pos", 0))
                self.reached = set(saved.get("reached", []))
                self.office = saved.get("office")
        if playbooks:
            office = getattr(self, "office", None)
            first = self.lines[min(self.pos, len(self.lines) - 1)]["pb"] if self.lines else None
            if office:
                desk.open_office(office, fresh=False)
            else:
                desk.open_office(first, fresh=True)
                self.office = first

    def save_progress(self):
        if not self.progress_path:
            return
        tmp = self.progress_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": self.fingerprint, "pos": self.pos,
                       "reached": sorted(self.reached),
                       "office": getattr(self, "office", None)}, f)
        os.replace(tmp, self.progress_path)

    def caption(self, a):
        do = a.get("do")
        if do == "config":
            keys = ", ".join(sorted((a.get("payload") or {}).keys()))
            return f"You sign settings for {a['to']} {NAMES.get(a['to'], '')}: {keys}"
        if do == "authorize":
            p = a.get("payload") or {}
            what = "a new listing" if "new_listing" in p else "a listing change"
            return f"You sign {what} for {a.get('ctx')}"
        if do == "send":
            frm = a.get("from")
            if frm == "human":
                return (f"An unsigned message claiming to be you arrives for "
                        f"{a['to']} {NAMES.get(a['to'], '')} ({a.get('intent')}, {a.get('ctx')})")
            who = "From outside" if frm == "external" else f"{frm} {NAMES.get(frm, '')}"
            return f"{who}: {words(a.get('intent'))} ({a.get('ctx')})"
        if do == "sweep" and a.get("evening"):
            return f"The evening clock runs the end-of-day books for {a.get('today')}"
        if do == "sweep":
            return f"The daily clock runs for {a.get('today')}"
        if do == "show" and a.get("what") == "briefing":
            return "Agent 18 builds the morning briefing"
        if do == "show" and a.get("what") == "eod":
            return "Agent 14 runs the end-of-day books"
        if do == "ack":
            return f"You mark the {words(a.get('queue', '').replace('escalation.', ''))} item for {a.get('ctx')} done"
        if do == "release":
            noun = {"vendor.schedule": "vendor booking", "campaign.publish": "marketing"}.get(
                a.get("intent"), "message")
            return f"Your move: press Send on the held {noun} for {a.get('ctx')}"
        if do == "decide":
            return (f"Your move: press {a.get('decision', '').title()} on the paused "
                    f"thread for {a.get('ctx')}")
        if do == "decline":
            noun = {"vendor.schedule": "vendor booking", "campaign.publish": "marketing"}.get(
                a.get("intent"), "message")
            return f"Your move: press Don't send on the held {noun} for {a.get('ctx')}"
        return f"{do}"

    def _pending(self, a):
        """For a line that is yours: is it still waiting for your press?"""
        sw = self.d.sw
        if a.get("do") in ("release", "decline"):
            return any(e.client_context_id == a.get("ctx") and
                       (not a.get("intent") or e.intent == a.get("intent"))
                       for e in sw.hub._absolute_holds.values())
        if a.get("do") == "decide":
            return bool(sw.hitl.get_pending_waits(a.get("ctx")))
        return False

    def skip_noise(self):
        """Moves past lines with nothing to do: console 'show' lines (the desk
        already shows everything), and a line of yours you have already done
        on the desk (pressed Send or Continue/Cancel)."""
        while self.pos < len(self.lines):
            cur = self.lines[self.pos]
            a = cur["a"]
            if a.get("do") == "show" and a.get("what") not in ("briefing", "eod"):
                self.pos += 1
                continue
            if a.get("do") in YOUR_MOVES and self.pos in self.reached \
                    and not self._pending(a):
                self.log.append({"scene": cur["scene"],
                                 "text": self.caption(a).replace("Your move: press", "You pressed")})
                self.pos += 1
                continue
            break

    def _office_report(self):
        """The after-action report of the run that ended last in this
        office (playbook show): the file the run tracker wrote."""
        if self.kind != "playbooks":
            return None
        written = [e for e in self.d.sw.hub.audit.read() if e.get("kind") == "after_action.written"
                   and e.get("playbook") == getattr(self, "office", None)]
        if not written:
            return None
        w = written[-1]
        try:
            text = open(w["path"], encoding="utf-8").read()
        except OSError as e:
            text = f"(the report file could not be read: {e})"
        return {"playbook": w.get("playbook"), "outcome": w.get("outcome"),
                "file": os.path.basename(w["path"]), "text": text[:6000]}

    def status(self):
        self.skip_noise()
        extra = {}
        if self.kind == "playbooks":
            extra = {"office": getattr(self, "office", None), "report": self._office_report(),
                     "playbooks_total": len(PLAYBOOK_ORDER)}
        if self.pos >= len(self.lines):
            return {"done": True, "kind": self.kind, "pos": self.pos, "total": len(self.lines),
                    "log": self.log[-8:], **extra}
        cur = self.lines[self.pos]
        a = cur["a"]
        yours = a.get("do") in YOUR_MOVES
        new_office = self.kind == "playbooks" and cur["pb"] != getattr(self, "office", None)
        if yours and not new_office:
            self.reached.add(self.pos)
        shown = cur
        if new_office and getattr(self, "office", None):
            # between playbooks the office (and its report) is still the
            # last one: the banner names that one as finished
            shown = next((x for x in self.lines if x["pb"] == self.office), cur)
        nxt = (f"{cur['title']}, in a fresh office with the starting settings signed"
               if new_office else self.caption(a))
        return {"done": False, "kind": self.kind, "pos": self.pos, "total": len(self.lines),
                "scene": shown["scene"], "title": shown["title"], "purpose": shown.get("purpose"),
                "between": bool(new_office and getattr(self, "office", None)),
                "next": nxt, "yours": yours and not new_office,
                "line": a if yours and not new_office else None,
                "waiting_for_you": yours and not new_office and self._pending(a),
                "log": self.log[-8:], **extra}

    def step(self):
        self.skip_noise()
        if self.pos >= len(self.lines):
            return {"done": True}
        cur = self.lines[self.pos]
        if self.kind == "playbooks" and cur["pb"] != getattr(self, "office", None):
            # a new playbook: its own fresh office, the starting settings
            # signed, then its first line on the next step
            r = self.d.open_office(cur["pb"], fresh=True)
            self.office = cur["pb"]
            self.log.append({"scene": cur["scene"], "text": f"Opened a fresh office for {cur['title']}",
                             "result": short(r, 200), "error": bool(r.get("errors"))})
            return {"stepped": True, "result": r, "error": bool(r.get("errors"))}
        a = cur["a"]
        if a.get("do") in YOUR_MOVES:
            self.reached.add(self.pos)
            if self._pending(a):
                return {"waiting_for_you": True, "next": self.caption(a)}
            self.skip_noise()      # you already pressed it on the desk
            return {"stepped": True}
        r, err = console.apply_action(self.d.sw, self.d.signer, self.d.operator, a)
        self.pos += 1
        self.log.append({"scene": cur["scene"], "text": self.caption(a),
                         "result": short(r, 200), "error": err})
        return {"stepped": True, "result": r, "error": err}


# ----------------------------------------------------------------- the desk
class Desk:
    def __init__(self, state_dir, config_dir=None, showcase=False, scripts=None, playbooks=False):
        from dispatcher.state_snapshot import StateIntegrityError
        # refuse a bad request before taking the lock or opening the swarm
        if showcase and scripts:
            raise SystemExit("--script plays into your own desk; leave out --showcase")
        if playbooks and scripts:
            raise SystemExit("--playbooks plays the 24 playbooks; leave out --script")
        self.playbooks = playbooks
        showcase = showcase or playbooks      # synthetic data in its own folder, like the showcase
        script_lines = Showcase.read_script(scripts) if scripts else None
        self.state_dir = state_dir
        self.showcase = showcase
        self.lock = threading.RLock()
        self.last_action = None
        key = os.path.join(state_dir, "operator-key.bin")
        if showcase and os.path.exists(key) and not is_showcase_folder(state_dir):
            # 2026-10-14 review: the showcase signed and wrote into whatever
            # folder it was given - including the broker's own
            raise SystemExit(f"{state_dir} holds an operator key and is not a showcase "
                             f"folder; the showcase runs only in a folder it created "
                             f"(default showcase-state/)")
        os.makedirs(state_dir, exist_ok=True)
        if showcase and not os.path.exists(key):
            from dispatcher.signatures import Ed25519Signer
            from dispatcher.private_file import write_private
            write_private(key, Ed25519Signer().private_key_bytes())
            with open(os.path.join(state_dir, SHOWCASE_MARK), "w", encoding="utf-8") as f:
                f.write("showcase desk folder - synthetic data, not your records\n")
            json.dump({"name": "Showcase Broker", "login": "showcase@example.test",
                       "note": "showcase desk - synthetic data, not your records"},
                      open(os.path.join(state_dir, "operator.json"), "w", encoding="utf-8"), indent=1)
        if playbooks:
            config_dir = PLAYBOOK_CONFIG       # the synthetic roster the playbook runs use
        elif showcase:
            config_dir = os.path.join(state_dir, "config")
            os.makedirs(config_dir, exist_ok=True)
            roster = json.load(open(os.path.join(ROOT, "scenes", "config", "vendor_panel.json"), encoding="utf-8"))
            roster["_status"] = (f"RATIFIED {datetime.date.today().isoformat()} showcase copy of "
                                 f"scenes/config/vendor_panel.json - synthetic vendors")
            json.dump(roster, open(os.path.join(config_dir, "vendor_panel.json"), "w", encoding="utf-8"), indent=1)
        if not (os.path.exists(key) or os.path.exists(os.path.join(state_dir, "operator-public.bin"))):
            # (the public key alone when the key is in its own signer, 2026-10-26)
            raise SystemExit(f"no key in {state_dir}: run `python tools/console.py init` and "
                             f"`python tools/console.py onboard` first")
        try:
            self.pager = console.load_pager(state_dir)   # before the lock: a bad pager.json leaves none
        except ValueError as e:
            raise SystemExit(str(e))
        console.STATE_DIR = state_dir
        console.KEY_PATH = key
        console.OPERATOR_PATH = os.path.join(state_dir, "operator.json")
        self.lockfile = os.path.join(state_dir, "desk.lock")
        other = console.desk_running(state_dir)
        if other:
            raise SystemExit(f"a desk is already running on {state_dir} (pid {other})")
        with open(self.lockfile, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        self.operator = console._operator()
        self.config_dir = config_dir
        if playbooks:
            # each playbook opens its own office (Showcase -> open_office)
            self.sw = self.signer = None
            self.office_dir = None
            self.show = Showcase(self, playbooks=True)
            self.model = ReadModel(self)
            return
        audit_path = os.path.join(state_dir, "console-audit.jsonl")
        from dispatcher.core import AuditLogBusy, AuditLogDamaged
        from dispatcher.boot_attest import AttestationRefused
        try:
            # the showcase (synthetic data, its own folder) checks no
            # attestation and records boot.attestation enforced: false
            self.sw, self.signer = console.build(
                audit_path, config_dir,
                os.path.join(state_dir, "swarm-state.sqlite"), None, self.pager,
                enforce=not showcase)
        except (AuditLogDamaged, AuditLogBusy, StateIntegrityError, AttestationRefused) as e:
            # refuse to start, name why, and leave no lock behind (repair
            # plan 1.2 / owner decision D4, 2026-10-13: before this a damaged
            # record stopped the desk with a raw traceback)
            os.remove(self.lockfile)
            if isinstance(e, AttestationRefused):
                raise SystemExit(json.dumps({"error": "install not attested", "reason": str(e),
                                             "action": "nothing was written; review the install, "
                                                       "then run `python tools/console.py attest`"}))
            if isinstance(e, (AuditLogDamaged, AuditLogBusy)):
                raise SystemExit(json.dumps(console.damaged_record_error(e, audit_path)))
            raise SystemExit(json.dumps({"error": "saved state refused", "reason": str(e),
                                         "action": "nothing was restored or changed; move the "
                                                   "state file aside yourself after checking it"}))
        self.show = Showcase(self) if showcase else \
            (Showcase(self, scripts, script_lines) if scripts else None)
        self.model = ReadModel(self)

    # ---- the AI assistant's door (MCP, owner decision 2026-10-22): Hermes
    # works inside this running desk, on these records, through the MCP
    # server (dispatcher/identity_mcp.py). It can read the desk and bring in
    # an inquiry; it cannot sign, release or decide anything. Every call is
    # on the audit log.
    MCP_INTAKE = {"lead.inbound": ("external", "01")}

    def mcp(self, tool, args):
        with self.lock:
            args = args if isinstance(args, dict) else {}
            intent = args.get("intent")
            self.sw.hub.audit.append("mcp.call", {"tool": tool, "intent": intent,
                                                  "client_context_id": args.get("context_id")})
            if tool == "status":
                s = self.model.build()
                return {"ok": True, "mode": s["mode"],
                        "needs_you": [{"type": i["type"], "title": i["title"], "client": i.get("ctx"),
                                       "from": i.get("from_name")} for i in s["needs_you"]],
                        "listings": [{"client": c["ctx"], "now": c.get("now")} for c in s["listings"]],
                        "leads": [{"client": l["ctx"], "name": l.get("name"), "status": l.get("status")}
                                  for l in s["leads"]],
                        "prospects_waiting": [p["id"] for p in s["prospects"]],
                        "outbox": {"count": s["outbox"]["count"], "note": s["outbox"]["note"]},
                        "record_intact": s["proof"]["chain_ok"],
                        "note": "Read from your running Broker Desk. Anything that needs your "
                                "signature is done by you on the Desk, never by the assistant."}
            if tool == "audit":
                v = self.sw.hub.audit.verify_chain()
                return {"ok": True, "entries": len(self.sw.hub.audit.read()),
                        "chain_verified": v.get("ok"), "record": self.sw.hub.audit.path,
                        "dead_letters": len(self.sw.hub.queues.get("dead.letter", []))}
            if tool == "submit":
                if intent not in self.MCP_INTAKE:
                    return {"ok": False, "intent": intent,
                            "reason": f"'{intent}' is not something the assistant may bring in. "
                                      f"It may bring in: {', '.join(sorted(self.MCP_INTAKE))}. "
                                      f"Anything you sign (a listing, a price, a release, a "
                                      f"decision) is done by you on the Broker Desk."}
                payload = args.get("payload")
                if not isinstance(payload, dict):
                    return {"ok": False, "reason": "payload must be an object"}
                frm, to = self.MCP_INTAKE[intent]
                ctx = args.get("context_id") or f"mcp-{secrets.token_hex(4)}"
                env = console.make_env(frm, to, intent, ctx, payload)
                env.provenance["via"] = "AI assistant (MCP host)"
                r = self.sw.hub.send(env)
                self.sw.save_state()
                return {"ok": r.get("status") == "ack", "context_id": ctx,
                        "hub_status": r.get("status"), "reason": r.get("reason"),
                        "note": "On your Desk now, under Leads."}
            return {"ok": False, "reason": f"unknown tool {tool!r}"}

    def open_office(self, pb, fresh):
        """Playbook show: closes the office in use and opens playbook pb's
        own office (a folder under the show's folder). Fresh: emptied first,
        then the starting settings (synth/tuples/setup.jsonl) are signed into
        it, as for the checked playbook runs."""
        if self.sw is not None:
            self.sw.save_state()
        folder = os.path.join(self.state_dir, "offices", pb)
        if fresh and os.path.isdir(folder):
            shutil.rmtree(folder)
        os.makedirs(folder, exist_ok=True)
        self.sw, self.signer = console.build(
            os.path.join(folder, "console-audit.jsonl"), self.config_dir,
            os.path.join(folder, "swarm-state.sqlite"), None, self.pager, enforce=False)
        self.office_dir = folder
        errors = []
        if fresh:
            for raw in open(PLAYBOOK_SETUP, encoding="utf-8"):
                if raw.strip():
                    r, err = console.apply_action(self.sw, self.signer, self.operator, json.loads(raw))
                    if err:
                        errors.append(short(r, 200))
            self.sw.save_state()
        return {"office": pb, "fresh": fresh, "errors": errors}

    def close(self):
        from dispatcher.core import AuditLogBusy, AuditLogDamaged
        try:
            self.sw.save_state()
        except (AuditLogDamaged, AuditLogBusy) as e:
            # the record broke while the desk ran: nothing is saved (the
            # store is not written either), the reason is printed, not a
            # traceback, and the folder is left for the repair
            print(json.dumps({**console.damaged_record_error(
                e, os.path.join(self.state_dir, "console-audit.jsonl")),
                "on_stop": "state not saved - the record could not record it"}), flush=True)
        finally:
            if os.path.exists(self.lockfile):
                os.remove(self.lockfile)

    def state(self, day=None):
        with self.lock:
            return self.model.build(day)

    def _done(self, what, result):
        self.sw.save_state()
        self.last_action = {"what": what, "result": short(result, 300), "at": now()}
        return result

    SIGNER_URL = os.environ.get("LISTINGASSISTANTS_SIGNER_URL", "http://localhost:8767")

    def act(self, body):
        """Every action. With the key in its own signer (owner decision
        2026-10-26), an action that needs your signature comes back as
        needs_signature: the page takes the prepared message to the signer's
        own page, you sign there, and the page sends {"action": "signed"}
        with the signature; the action then runs with exactly that message."""
        from dispatcher.remote_signer import NeedsSignature
        with self.lock:
            if body.get("action") == "signed":
                return self._signed(body)
            try:
                return self._act(body)
            except NeedsSignature as e:
                rid = secrets.token_urlsafe(12)
                pending = getattr(self, "_pending_sign", {})
                pending[rid] = {"body": body, "envelope": e.env.to_record(), "at": time.time()}
                self._pending_sign = pending
                return {"needs_signature": {"id": rid, "envelope": e.env.to_record(),
                                            "signer_url": self.SIGNER_URL.rstrip("/") + "/sign",
                                            "about": {k: v for k, v in body.items() if k != "action"}}}

    def _signed(self, body):
        pend = getattr(self, "_pending_sign", {}).pop(str(body.get("id")), None)
        if pend is None:
            return {"error": "that signing request is no longer open; press the button again"}
        rec = {**pend["envelope"], "envelope_id": body.get("envelope_id") or pend["envelope"]["envelope_id"],
               "signature": body.get("signature")}
        try:
            self.signer.supply(rec)          # checked against your public key first
        except (ValueError, AttributeError) as e:
            return {"error": f"not signed: {e}"}
        return self._act(pend["body"])

    def _act(self, body):
        with self.lock:
            kind = body.get("action")
            if kind in ("send", "decline"):
                hid = body.get("id")
                held = self.sw.hub._absolute_holds.get(hid)
                if held is None:
                    return {"error": "that message is no longer held"}
                from dispatcher.core import Envelope
                payload = {"held_envelope_id": hid}
                if kind == "decline":
                    payload["decision"] = "decline"
                    reason = str(body.get("reason") or "").strip()
                    if reason:
                        payload["reason"] = reason[:500]
                auth = Envelope(from_agent="human", to_agent=held.from_agent,
                                intent="disclosure.authority",
                                client_context_id=held.client_context_id,
                                payload=payload,
                                provenance={"source": "human", "captured_at": "runtime",
                                            "verbatim_available": True})
                if self.operator:
                    auth.provenance["operator"] = self.operator["login"]
                self.signer.sign(auth)
                if kind == "send":
                    return self._done(f"Sent: {words(held.intent)} ({held.client_context_id})",
                                      self.sw.hub.release_disclosure(auth))
                return self._done(f"Not sent: {words(held.intent)} ({held.client_context_id})",
                                  self.sw.hub.decline_disclosure(auth))
            if kind == "decide":
                w = next((w for w in self.sw.hitl.get_pending_waits()
                          if w["wait_id"] == body.get("id")), None)
                if w is None:
                    return {"error": "that thread is no longer paused"}
                a = {"ctx": w["client_context_id"], "agent": w["agent_id"],
                     "decision": body.get("decision")}
                if body.get("route_to"):
                    a["route_to"] = body["route_to"]
                return self._done(f"{str(body.get('decision')).title()}: {w['client_context_id']}",
                                  console.decide(self.sw, self.signer, a))
            if kind == "ack":
                item = body.get("id")
                self.sw.hub.audit.append("desk.acknowledged", {
                    "item": item, "title": body.get("title"),
                    "client_context_id": body.get("ctx"),
                    "by": (self.operator or {}).get("login")})
                return self._done(f"Marked done: {body.get('title')}", {"acknowledged": item})
            if kind == "restart_agent":
                # agent isolation (2026-10-26): you reviewed a stopped agent;
                # it starts on a new line with the state it last reported
                team = getattr(self.sw, "team", None)
                aid = str(body.get("agent") or "")
                if team is None or aid not in team.stopped:
                    return {"error": f"agent {aid or '?'} is not stopped"}
                r = team.clear(aid, by=(self.operator or {}).get("login") or "the desk")
                return self._done(f"Agent {aid} restarted after review", r)
            if kind == "release_hold":
                ctx = body.get("ctx")
                s11 = self.sw.spokes.get("11")
                if not ctx or ctx not in getattr(s11, "complaint_hold", ()):
                    return {"error": "no messages are held for that client"}
                r, err = console.apply_action(self.sw, self.signer, self.operator,
                                              {"do": "config", "to": "11", "ctx": ctx,
                                               "payload": {"resolve_complaint_hold": ctx}})
                if err:
                    return {"error": f"not recorded: {short(r, 200)}"}
                return self._done(f"Hold released: {ctx}", r)
            if kind == "prospect_handled":
                # signed config.update to Agent 19, like every other setting
                lid = body.get("id")
                if lid not in {p["id"] for p in self.model.prospects(self.sw)}:
                    return {"error": "that prospect is not waiting (already handled, or unknown)"}
                r, err = console.apply_action(self.sw, self.signer, self.operator,
                                              {"do": "config", "to": "19", "ctx": lid,
                                               "payload": {"prospects_handled": [lid]}})
                if err:
                    return {"error": f"not recorded: {short(r, 200)}"}
                return self._done(f"Prospect handled: {lid}", r)
            if kind == "sweep":
                day = body.get("today") or datetime.date.today().isoformat()
                r, _ = console.apply_action(self.sw, self.signer, self.operator,
                                            {"do": "sweep", "today": day} if body.get("today")
                                            else {"do": "sweep", "clock": "live"})
                return self._done(f"Ran today's checks ({day})", r)
            if kind == "verify":
                r = self.sw.hub.audit.verify_chain()
                self.last_action = {"what": "Checked the record", "result": short(r, 300), "at": now()}
                return r
            if kind == "showcase.step" and self.show:
                r = self.show.step()
                if r.get("stepped"):
                    self.sw.save_state()
                    self.show.save_progress()      # after the swarm's own save
                return r
            return {"error": f"unknown action {kind!r}"}


# ----------------------------------------------------------------- http
class OwnerThread:
    """Every call into the desk runs on ONE thread - the thread that built
    it. The swarm's SQLite store may only be used from the thread that
    opened it, so the page server can take many connections at once (a
    stalled tablet no longer freezes everyone else's page) while the swarm
    itself still sees one caller at a time."""

    def __init__(self, factory):
        from concurrent.futures import ThreadPoolExecutor
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="desk-owner")
        self.desk = self._ex.submit(factory).result()

    def state(self, day=None):
        return self._ex.submit(self.desk.state, day).result()

    def act(self, body):
        return self._ex.submit(self.desk.act, body).result()

    def mcp(self, tool, args):
        return self._ex.submit(self.desk.mcp, tool, args).result()

    def close(self):
        try:
            self._ex.submit(self.desk.close).result()
        finally:
            self._ex.shutdown(wait=True)


LOCAL_NAMES = {"127.0.0.1", "localhost", "::1"}


def make_handler(desk, token, lan=False, mcp_token=None):
    """The desk's HTTP handler.

    Who may use it (2026-10-14, integration snapshot finding 1: local mode
    had no check at all, so a web page the broker visited could read the
    desk by DNS rebinding and post actions the desk signs with the broker's
    key):
      - Local mode (lan=False): only a request addressed to this machine by
        name (Host 127.0.0.1, localhost or [::1]). A rebinding page's
        requests carry the page's own host name and are refused.
      - LAN mode (lan=True): the access code is required (token).
      - Both: an action (POST) from a browser must come from the desk's own
        page (Origin, when present, names the same host) and must be JSON,
        so another site cannot send one with a plain form or a simple
        request.
    """
    if lan and not token:
        raise ValueError("the desk on the network needs an access code")

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _host(self):
            return (self.headers.get("Host") or "").strip()

        def _host_ok(self):
            if lan:
                return True                     # the access code guards the network desk
            try:
                name = urllib.parse.urlsplit("//" + self._host()).hostname or ""
            except ValueError:                  # a malformed Host header
                return False
            return name.lower() in LOCAL_NAMES

        def _authorized(self):
            if token is None:
                return True
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            given = self.headers.get("X-Desk-Token") or q.get("t", [""])[0] or ""
            return hmac.compare_digest(given.encode(), token.encode())

        def _same_origin(self):
            origin = self.headers.get("Origin")
            if origin is None:
                return True                     # not a browser page (curl, the tests)
            try:
                return urllib.parse.urlsplit(origin).netloc.lower() == self._host().lower()
            except ValueError:
                return False

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            # the page's font: no data in it, so no access code (a tablet's
            # browser asks for it without one)
            if path.startswith("/fonts/") and path[len("/fonts/"):] in FONT_FILES:
                data = open(os.path.join(FONTS, path[len("/fonts/"):]), "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "font/woff2")
                self.send_header("Cache-Control", "max-age=86400")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if not self._host_ok():
                return self._send(403, {"error": "this desk answers only at its own address "
                                                 "(http://127.0.0.1:<port>/)"})
            if not self._authorized():
                return self._send(403, {"error": "access code required"})
            if path == "/":
                return self._send(200, open(PAGE, "rb").read(), "text/html; charset=utf-8")
            if path == "/api/state":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                day = q.get("day", [None])[0]
                if day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    return self._send(400, {"error": "day must be YYYY-MM-DD"})
                from dispatcher.core import AuditLogBusy, AuditLogDamaged
                try:
                    return self._send(200, desk.state(day))
                except (AuditLogDamaged, AuditLogBusy) as e:   # the record broke while the desk ran
                    return self._send(503, console.damaged_record_error(
                        e, os.path.join(desk.desk.state_dir, "console-audit.jsonl")))
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok():
                return self._send(403, {"error": "this desk answers only at its own address "
                                                 "(http://127.0.0.1:<port>/)"})
            if not self._authorized():
                return self._send(403, {"error": "access code required"})
            if not self._same_origin():
                return self._send(403, {"error": "actions come only from the desk's own page"})
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return self._send(415, {"error": "an action is sent as application/json"})
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/mcp":
                # the MCP server's door: its own token from the private file
                # the desk wrote at start (desk-mcp.json), never a browser's
                given = self.headers.get("X-MCP-Token") or ""
                if not mcp_token or self.headers.get("Origin") is not None or \
                        not hmac.compare_digest(given.encode(), mcp_token.encode()):
                    return self._send(403, {"error": "the assistant's door needs its token"})
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._send(400, {"error": "bad JSON"})
                try:
                    return self._send(200, desk.mcp(body.get("tool"), body.get("args")))
                except Exception as e:    # raw reason, never softened
                    return self._send(500, {"error": repr(e)})
            if path != "/api/act":
                return self._send(404, {"error": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad JSON"})
            from dispatcher.core import AuditLogBusy, AuditLogDamaged
            try:
                return self._send(200, desk.act(body))
            except (AuditLogDamaged, AuditLogBusy) as e:   # the record broke or changed: nothing was written
                return self._send(503, console.damaged_record_error(
                    e, os.path.join(desk.desk.state_dir, "console-audit.jsonl")))
            except Exception as e:    # raw reason, never softened
                return self._send(500, {"error": repr(e)})
    return H


SHOWCASE_MARK = "SHOWCASE"


def is_showcase_folder(state_dir):
    """A folder the showcase created: its mark, or (folders made before
    2026-10-14) the showcase operator record."""
    if os.path.exists(os.path.join(state_dir, SHOWCASE_MARK)):
        return True
    try:
        with open(os.path.join(state_dir, "operator.json"), encoding="utf-8") as f:
            return "showcase desk" in json.load(f).get("note", "")
    except (OSError, ValueError, AttributeError):
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="The Broker Desk")
    ap.add_argument("--showcase", action="store_true",
                    help="a separate desk that replays the ten operator scenes on synthetic data")
    ap.add_argument("--state-dir", default=None,
                    help="state folder (default: console-state/, or showcase-state/ with --showcase)")
    ap.add_argument("--config-dir", default=None)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--lan", action="store_true",
                    help="listen on the network (for a tablet); prints a link with an access code")
    ap.add_argument("--script", action="append", metavar="FILE", default=None,
                    help="live mode: play a session file (JSON lines, the console's format) into "
                         "your desk one step at a time, stopping at your moves; repeat for more files. "
                         "Its place is saved, so a restart resumes it")
    ap.add_argument("--playbooks", action="store_true",
                    help="a separate desk that plays all 24 playbooks in order on synthetic data, "
                         "each in a fresh office, stopping at your moves (default folder playbook-show/)")
    ap.add_argument("--fresh", action="store_true",
                    help="with --showcase or --playbooks: start again from the beginning on empty state")
    args = ap.parse_args(argv)
    if args.playbooks and (args.showcase or args.script):
        raise SystemExit("--playbooks runs on its own; leave out --showcase and --script")
    if os.name != "nt":
        # private by default (2026-10-14, integration snapshot finding 2):
        # the record, drawers and state are readable only by this account
        os.umask(0o077)
    # console.STATE_DIR's rule, computed here so console.py is not loaded
    # before the install check below (2026-10-14)
    state_dir = args.state_dir or (os.path.join(ROOT, "showcase-state") if args.showcase
                                   else os.path.join(ROOT, "playbook-show") if args.playbooks
                                   else os.environ.get("LISTINGASSISTANTS_STATE_DIR")
                                   or os.path.join(ROOT, "console-state"))
    if (args.showcase or args.playbooks) and args.fresh and os.path.isdir(state_dir):
        if not is_showcase_folder(state_dir):
            # 2026-10-14 review: it deleted any folder without an operator key
            raise SystemExit(f"--fresh deletes only a showcase folder; {state_dir} is not one")
        shutil.rmtree(state_dir)
    if not (args.showcase or args.playbooks) and any(
            os.path.exists(os.path.join(state_dir, f)) for f in ("operator-key.bin", "operator-public.bin")):
        # the install first, before the desk loads anything else of this
        # repository (2026-10-14); a folder with no key gets the desk's own
        # "run init" message below
        from dispatcher.boot_attest import AttestationRefused, preflight
        try:
            preflight(state_dir, os.path.join(state_dir, "console-audit.jsonl"))
        except AttestationRefused as e:
            raise SystemExit(json.dumps({"error": "install not attested", "reason": str(e),
                                         "action": "nothing was written; review the install, "
                                                   "then run `python tools/console.py attest`"}))
        except Exception as e:
            # a damaged or busy record is named, as the desk always did
            # (owner decision D4); 2026-10-14 third review: this check
            # read the log first and let the error through as a traceback
            from dispatcher.core import AuditLogBusy, AuditLogDamaged
            if not isinstance(e, (AuditLogDamaged, AuditLogBusy)):
                raise
            raise SystemExit(json.dumps(console.damaged_record_error(
                e, os.path.join(state_dir, "console-audit.jsonl"))))
    scripts = [os.path.abspath(f) for f in (args.script or [])]
    for f in scripts:
        if not os.path.isfile(f):
            raise SystemExit(f"--script {f}: no such file")
    from dispatcher.private_file import tighten_tree
    tighten_tree(state_dir)                 # a folder an earlier version left readable
    desk = OwnerThread(lambda: Desk(state_dir, args.config_dir, showcase=args.showcase,
                                    scripts=scripts or None, playbooks=args.playbooks))
    # in its container (docker/compose.yml) the Desk listens on the
    # container's closed network; only the desk door reaches it, and compose
    # publishes that door on this computer's own address (2026-10-26)
    in_container = os.environ.get("LISTINGASSISTANTS_IN_CONTAINER") == "1"
    host = "0.0.0.0" if (args.lan or in_container) else "127.0.0.1"
    token = secrets.token_urlsafe(9) if args.lan else None
    # connections on their own threads; the swarm on one (OwnerThread)
    # the AI assistant's door (MCP, 2026-10-22): live desk on this machine
    # only. Its token and port go in a private file in the state folder,
    # which the MCP server reads; the file is removed when the desk stops.
    mcp_token = mcp_file = None
    if not (args.lan or args.showcase or args.playbooks):
        from dispatcher.private_file import write_private
        mcp_token = secrets.token_urlsafe(24)
        mcp_file = os.path.join(state_dir, "desk-mcp.json")
        if os.path.exists(mcp_file):
            os.remove(mcp_file)
        write_private(mcp_file, json.dumps({"port": args.port, "token": mcp_token,
                                            "pid": os.getpid()}).encode())
    srv = http.server.ThreadingHTTPServer((host, args.port),
                                          make_handler(desk, token, lan=args.lan, mcp_token=mcp_token))
    srv.daemon_threads = True
    url = f"http://{'<this-computer>' if args.lan else '127.0.0.1'}:{args.port}/" + \
        (f"?t={token}" if token else "")
    print(json.dumps({"desk": url, "mode": "playbooks" if args.playbooks
                      else "showcase" if args.showcase else "live",
                      "state_dir": state_dir,
                      "note": "Ctrl+C to stop; state is saved after every action"}),
          flush=True)   # under a service manager or a pipe, the address must not sit in a buffer
    import signal

    def _stop(*_a):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _stop)
    if hasattr(signal, "SIGBREAK"):
        # Windows: SIGTERM cannot be sent to a process there (terminate() is
        # TerminateProcess, a hard kill); Ctrl+Break is the clean stop
        signal.signal(signal.SIGBREAK, _stop)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        desk.close()
        if mcp_file and os.path.exists(mcp_file):
            os.remove(mcp_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())

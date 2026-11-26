"""Agent 06 - Showing Scheduler, built against the full spec.

Schedules people; never authorizes access. Access requests of any kind
are an absolute Legal Line, not a judgment call.
"""
from __future__ import annotations

from .core import Envelope
from .handoff_guard import guard, register as register_spoke
from .human_holds import hold_for_human, decision_of, register_resumer

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

SOURCE_VERIFIED = "source_verified"
STATED_BY_PARTY = "stated_by_party"
UNKNOWN = "unknown"

_ACCESS_REQUEST_WORDS = ("let them in", "access code", "lockbox combo",
                        "gate code", "just let", "combo for the")


def seller_report_setting_problems(cfg):
    problems = []
    if not isinstance(cfg, dict) or set(cfg) != {"weekday", "listings"}:
        problems.append('expected {"weekday": "<day>", "listings": {"<listing_id>": "<seller context>"}}')
    else:
        if str(cfg["weekday"]).lower() not in _WEEKDAYS:
            problems.append(f"weekday {cfg['weekday']!r} is not a day name")
        lst = cfg["listings"]
        if not isinstance(lst, dict) or not lst or not all(
                isinstance(k, str) and k and isinstance(v, str) and v for k, v in lst.items()):
            problems.append("listings must map each listing id to the seller's context id")
    return problems


def _env(frm, to, intent, ctx, payload, confidence=UNKNOWN):
    return Envelope(from_agent=frm, to_agent=to, intent=intent,
                    client_context_id=ctx, payload=payload,
                    confidence=confidence,
                    provenance={"source": f"spoke-{frm}", "captured_at": "runtime",
                                "verbatim_available": True})


class Spoke06ShowingScheduler:
    """DECISIONS.md tuples implemented directly:
      1. calendar double-booking -> protected deadline wins; otherwise
         first-confirmed wins, alternatives offered. Fixed 2026-07-16:
         "protected deadline wins" used to mean "ignore the conflict
         check and schedule anyway" - both showings ended up marked
         confirmed, and the bumped party got no notification at all. Now
         the displaced showing is actually removed and its party notified.
      2. requester identity cannot be verified -> cancel the access-bearing
         appointment, no exceptions
      3. 'just let them in' -> refuse + escalation.legal_line, access is
         the line
      4. no-show -> log + feedback request, no reproach messaging
      5. same-day request on occupied property -> minimum-notice rules
         still apply, occupancy never squeezed
      6. access code/lockbox combo requested in a message -> never
         transmit, routes through custody protocol only
      7. request inside occupied-home notice window -> offer first legal
         slot, never ask seller to waive notice unprompted
      8. agent no-shows twice -> flag pattern to human before third confirm
      9. overlapping showings -> sequence with buffer, never double-book
         and hope. Fixed 2026-07-16: the conflict check was exact-time-
         match only - buffer_minutes rode along in the calendar.event
         payload as pure data, never compared against anything. Two
         showings 15 minutes apart with buffer_minutes=30 produced zero
         conflict detection. Now a real buffer-aware overlap check.
      10. feedback unanswered after two asks -> stop asking
      11. request for a property under contract -> confirm show-ability
          via 05 first, never assume active

    Open question, not resolved here: tuple 1's "alternatives offered"
    and tuples 5/7's "offer first legal slot" send a template name and a
    supporting number (required_notice_hours) to 11, not a computed
    alternative time - this may be intentional division of labor (11's
    template layer computes the real slot) rather than a gap. Not
    changed without confirming which it is.
    """

    # TUNABLE (owner-ratified 2026-07-16): feedback_ask_cap=2,
    # no_show_pattern_threshold=2. See docs/TUNING_MANUAL.md to change.
    def __init__(self, hub, min_notice_hours: dict[str, int] | None = None,
                 feedback_ask_cap: int = 2, no_show_pattern_threshold: int = 2):
        self.hub = guard(hub, "06")   # handoff rule (audit TU-2)
        # Where a showing's facts come from (owner decision 2026-10-14; an
        # onboarding setting): "listing_record" (default) reads occupancy,
        # status and state from Agent 05's signed listing record when the
        # listing is ours; "requester" takes them from the request.
        self.showing_facts_source = "listing_record"
        self.listing_facts: dict[str, dict] = {}   # listing_id -> facts pushed by 05
        self.feedback_ask_cap = feedback_ask_cap
        self.no_show_pattern_threshold = no_show_pattern_threshold
        self.confirmed_showings: dict[str, list[dict]] = {}  # ctx -> showings
        self.showing_agent_no_shows: dict[str, int] = {}  # requester_id -> count
        self.feedback_asks: dict[str, int] = {}  # showing key -> ask count
        # finding Z (2026-10-28): the day of the last ask per showing, so two
        # daily runs on one day do not send two asks
        self.feedback_last_ask: dict[str, str] = {}
        self.pending_status_checks: dict[str, dict] = {}  # ctx -> held request
        self.pending_bumps: dict[str, dict] = {}  # ctx -> {bump_id: held protected-bump request}
        # per-state or per-property minimum notice hours for occupied homes
        self.min_notice_hours = min_notice_hours or {"default": 24}
        # P18 Seller Weekly Report (J3, 2026-10-12). Broker-signed:
        # {"weekday": 0-6, "listings": {listing_id: seller context}}. None = off.
        self.seller_reports: dict | None = None
        self.seller_report_weeks: dict[str, str] = {}   # listing_id -> ISO week reported
        # "<seller ctx>|<listing id>" -> report awaiting the broker (2026-11-03,
        # audit 18: keyed by seller only, one decision released another report)
        self.held_reports: dict[str, dict] = {}
        self.open_houses: dict[str, dict] = {}          # listing ctx -> the scheduled open house (P04)
        # Owner decision 2026-10-27: a showing is confirmed to the buyer only
        # once it is on the calendar. 18 answers calendar.conflict when it
        # did not add it; the showing is then held for the broker.
        self.calendar_refused: dict[str, dict] = {}     # ctx -> 18's answer, read once
        self.held_showings: dict[str, dict] = {}        # showing key -> showing awaiting the broker
        register_spoke(hub, "06", self)
        register_resumer(hub, "06", self._resume)

    def _schedule_open_house(self, ctx: str, env: Envelope) -> None:
        """P04 (built 2026-10-20; before, no entry scheduled an open house and
        the playbook could not start). The broker signs {"open_house":
        {"start": "2026-10-25T13:00", "end": "2026-10-25T15:00"}} on the
        listing. Held for the broker, nothing scheduled, when the listing is
        not active on the record Agent 05 pushed, or the times are not
        readable. Otherwise: the event goes on the calendar (18), signage is
        ordered through the vendor roster (09) and the schedule is logged
        (14). Promotion is the broker's signed campaign through Agent 12;
        walk-ins arrive as inquiries through Agent 01."""
        import datetime
        oh = env.payload.get("open_house")
        lid = (oh or {}).get("listing_id") or ctx if isinstance(oh, dict) else ctx
        if isinstance(oh, dict) and oh.get("cancel") is True:
            previous = self.open_houses.get(ctx)
            if previous and previous.get("status") != "cancelled":
                result = self.hub.send(_env("06", "18", "calendar.event", ctx,
                                            {"event": "open_house", "event_id": f"open-house:{ctx}",
                                             "day": previous["start"][:10], "cancelled": True}))
                if result.get("status") == "ack":
                    previous["status"] = "cancelled"
                    self.hub.send(_env("06", "14", "interaction.log", ctx,
                                       {"kind": "open_house_cancelled", "listing_id": previous["listing_id"]}))
            return
        problems = []
        if not isinstance(oh, dict) or not oh.get("start") or not oh.get("end"):
            problems.append("open_house takes start and end (YYYY-MM-DDTHH:MM)")
        else:
            from .clock import appointment_time
            start, start_ok = appointment_time(oh["start"], oh.get("timezone"), oh.get("timezone_confirmed"))
            end, end_ok = appointment_time(oh["end"], oh.get("timezone"), oh.get("timezone_confirmed"))
            if not start_ok or not end_ok:
                problems.append("confirm an unambiguous start and end timezone")
            else:
                first, last = datetime.datetime.fromisoformat(start), datetime.datetime.fromisoformat(end)
                if (first.tzinfo is None) != (last.tzinfo is None) or last <= first:
                    problems.append("end must be after start, using compatible timezones")
                else:
                    oh = {**oh, "start": start, "end": end}
        facts = self.listing_facts.get(lid)
        if not problems and (facts is None or facts.get("status") != "active"):
            problems.append(f"listing {lid!r} is not active on the MLS record "
                            f"(status {(facts or {}).get('status')!r}) - an open house "
                            f"markets the property to the public")
        if problems:
            self.hub.send(_env("06", "queue", "clarification.request", ctx,
                               {"reason": "open house not scheduled; nothing changed",
                                "problems": problems}))
            return
        result = self.hub.send(_env("06", "18", "calendar.event", ctx,
                                    {"event": "open_house", "event_id": f"open-house:{ctx}",
                                     "time": oh["start"], "end": oh["end"],
                                     "day": oh["start"][:10], "timezone": oh.get("timezone"),
                                     "timezone_confirmed": True, "buffer_minutes": 0}))
        if result.get("status") != "ack" or self.calendar_refused.pop(ctx, None):
            return
        previous = self.open_houses.get(ctx)
        self.open_houses[ctx] = {"listing_id": lid, "start": oh["start"], "end": oh["end"],
                                 "status": "scheduled"}
        if previous is None or previous.get("status") == "cancelled":
            self.hub.send(_env("06", "09", "vendor.request", ctx,
                               {"kind": "open_house_signage", "today": oh["start"][:10]}))
        self.hub.send(_env("06", "14", "interaction.log", ctx,
                           {"kind": "open_house_scheduled", "listing_id": lid,
                            "start": oh["start"], "end": oh["end"]}))
        self.hub.ingest_spoke_trace("06", env.envelope_id,
                                    thought=f"broker-signed open house for {lid!r} {oh['start']} to "
                                            f"{oh['end']}; listing active on the record",
                                    result="open house scheduled")

    def _record_open_house(self, ctx: str, env: Envelope) -> None:
        """P04's close: the broker signs {"open_house_result": {"attendees":
        12, "feedback": ["light traffic"]}} after the event; it is logged to
        Agent 14 as the open house event. Walk-ins are leads in their own
        right (Agent 01), not part of this record."""
        r = env.payload.get("open_house_result")
        oh = self.open_houses.get(ctx)
        if oh is None or not isinstance(r, dict) or not isinstance(r.get("attendees"), int) \
                or isinstance(r.get("attendees"), bool):
            self.hub.send(_env("06", "queue", "clarification.request", ctx,
                               {"reason": "open house result not recorded; nothing changed - "
                                          + ("no open house is scheduled for this listing"
                                             if oh is None else
                                             "attendees must be a whole number")}))
            return
        oh["status"] = "held"
        oh["attendees"] = r["attendees"]
        self.hub.send(_env("06", "14", "interaction.log", ctx,
                           {"kind": "open_house_event", "listing_id": oh["listing_id"],
                            "attendees": r["attendees"],
                            "feedback": [str(x) for x in r.get("feedback", [])]}))

    def _configure_seller_reports(self, env: Envelope) -> None:
        cfg = env.payload.get("seller_reports")
        problems = seller_report_setting_problems(cfg)
        if problems:
            self.hub.send(_env("06", "queue", "clarification.request", env.client_context_id,
                               {"reason": "seller_reports setting rejected", "problems": problems}))
            return
        self.seller_reports = {"weekday": _WEEKDAYS.index(str(cfg["weekday"]).lower()),
                               "listings": dict(cfg["listings"])}
        self.hub.ingest_spoke_trace(
            "06", env.envelope_id,
            thought=f"weekly seller reports set by the broker's signature: "
                    f"{cfg['weekday']} for {sorted(cfg['listings'])}",
            result="seller_reports configured")

    def weekly_seller_reports(self, today: str):
        """Daily clock check, P18 (J3, 2026-10-12). On the broker's chosen
        weekday, for each listing in the signed setting: counts the showings
        confirmed for that listing in the 7 days ending today and how many of
        them have feedback, and holds the report for the broker. Continue
        sends it to the seller through Agent 11 (template
        seller_weekly_report); cancel skips this week. Numbers only - no
        free text - so there is nothing for Agent 17 to screen."""
        import datetime
        if not self.seller_reports:
            return "not_configured"
        day = datetime.date.fromisoformat(today)
        if day.weekday() != self.seller_reports["weekday"]:
            return "not_today"
        iso = day.isocalendar()
        week = f"{iso[0]}-W{iso[1]:02d}"
        start = day - datetime.timedelta(days=7)
        held = []
        for listing_id, seller_ctx in sorted(self.seller_reports["listings"].items()):
            if self.seller_report_weeks.get(listing_id) == week:
                continue
            shown = []
            for showings in self.confirmed_showings.values():
                for s in showings:
                    if s.get("listing_id") != listing_id or not s.get("time"):
                        continue
                    try:
                        d = datetime.date.fromisoformat(str(s["time"])[:10])
                    except ValueError:
                        continue
                    if start < d <= day:
                        shown.append(s)
            report = {"listing_id": listing_id, "week_ending": today,
                      "showings": len(shown),
                      "feedback_received": sum(1 for s in shown if s.get("feedback_received"))}
            self.seller_report_weeks[listing_id] = week
            self.held_reports[f"{seller_ctx}|{listing_id}"] = report
            hold_for_human(self.hub, "06", seller_ctx, "client.message.request",
                           f"weekly seller report for {listing_id}: {report['showings']} "
                           f"showing(s), {report['feedback_received']} with feedback. "
                           f"Continue = send it to the seller; cancel = skip this week.",
                           {"report": report})
            held.append(listing_id)
        return f"held:{held}" if held else "none_due"

    def _resume(self, ws, decision_payload: dict):
        """The broker's signed decision on a held weekly seller report, or on
        a showing the calendar did not take."""
        ctx = ws.client_context_id
        d = decision_of(decision_payload)
        # the decision acts on what THIS wait held, named in its own payload
        # (2026-11-03, audit 18: a decision on one wait released another item)
        held = getattr(ws, "original_payload", None) or {}
        skey = (self._showing_key(ctx, held["showing"]) if isinstance(held.get("showing"), dict)
                else None)
        if skey is not None and skey in self.held_showings and d != "other":
            showing = self.held_showings.pop(skey)
            if d == "cancel":
                self.hub.send(_env("06", "14", "interaction.log", ctx,
                                   {"kind": "showing_not_confirmed", "time": showing.get("time"),
                                    "reason": "calendar conflict; broker cancelled"}))
                return "cancelled: showing not confirmed"
            self.confirmed_showings.setdefault(ctx, []).append({**showing, "confirmed": True})
            self.hub.send(_env("06", "11", "client.message.request", ctx,
                               {"template": "showing_confirmation"}))
            self.hub.send(_env("06", "14", "interaction.log", ctx,
                               {"kind": "showing_confirmed", "time": showing.get("time"),
                                "after": "broker continued past a calendar conflict"}))
            self._tell_seller(ctx, showing, "showing_booked_seller")
            return "continued: showing confirmed"
        rkey = (f"{ctx}|{held['report'].get('listing_id')}" if isinstance(held.get("report"), dict)
                else None)
        report = self.held_reports.get(rkey) if rkey else None
        if report is None or d == "other":
            return "nothing held for this context" if report is None else "decision not continue/cancel"
        self.held_reports.pop(rkey)
        if d == "cancel":
            self.hub.send(_env("06", "14", "interaction.log", ctx,
                               {"kind": "seller_report_skipped", **report}))
            return "cancelled: report not sent"
        self.hub.send(_env("06", "11", "client.message.request", ctx,
                           {"template": "seller_weekly_report", "variables": report}))
        return "continued: report sent to 11"

    def _tell_seller(self, buyer_ctx: str, showing: dict, template: str) -> None:
        """Built 2026-11-15 (P07: "confirmations to every party"). Until now
        only the person who asked was told; the seller of one of our own
        listings never heard that a showing was booked, or that a booked one
        was taken off.

        Our own listing = one Agent 05 has pushed facts for. Its seller is the
        listing's own client record, unless your signed seller_reports setting
        names another record for it. The message carries the listing and the
        time and nothing about the buyer. It goes through Agent 11, so the
        seller's consent, opt-outs and quiet hours apply; the two templates
        are new wording, so 11 does not send them until you sign them."""
        lid = showing.get("listing_id")
        if not lid or lid not in self.listing_facts:
            return
        seller_ctx = ((self.seller_reports or {}).get("listings") or {}).get(lid, lid)
        if seller_ctx == buyer_ctx:
            return
        self.hub.send(_env("06", "11", "client.message.request", seller_ctx,
                           {"template": template,
                            "variables": {"listing_id": lid, "time": showing.get("time")}}))
        self.hub.send(_env("06", "14", "interaction.log", seller_ctx,
                           {"kind": "seller_showing_notice_requested", "template": template,
                            "listing_id": lid, "time": showing.get("time")}))

    def _with_listing_facts(self, payload: dict, env: Envelope) -> dict:
        """Owner decision 2026-10-14 (tuples 5, 7, 11): occupancy, status and
        state come from the signed listing record for a listing that is
        ours; for any other listing (a buyer touring another brokerage's
        listing) they come from the request, as before. Notice hours are
        measured from when the client wrote (sent_at) to the requested
        time; with no sent_at, the request's own figure (or none) stands."""
        import datetime
        lid = payload.get("listing_id")
        facts = self.listing_facts.get(lid) if lid else None
        if self.showing_facts_source == "listing_record" and facts is not None:
            occ = facts.get("occupancy")
            # unknown occupancy on our own listing is treated as occupied:
            # the notice rule protects whoever may live there
            payload["property_occupied"] = occ != "vacant"
            payload["possibly_under_contract"] = facts.get("status") != "active"
            if facts.get("state"):
                payload["state"] = facts["state"]
            self.hub.ingest_spoke_trace(
                "06", env.envelope_id,
                thought=f"showing facts for {lid!r} from the listing record: occupancy "
                        f"{occ!r}, status {facts.get('status')!r}, state {facts.get('state')!r}",
                result="facts: listing_record")
        if payload.get("sent_at") and payload.get("requested_time"):
            try:
                hours = (datetime.datetime.fromisoformat(payload["requested_time"]) -
                         datetime.datetime.fromisoformat(payload["sent_at"])).total_seconds() / 3600
                payload["hours_notice"] = hours
            except (TypeError, ValueError):
                pass
        return payload

    def _access_request_hit(self, text: str) -> str | None:
        low = text.lower()
        for w in _ACCESS_REQUEST_WORDS:
            if w in low:
                return text.strip()
        return None

    @staticmethod
    def _showing_key(ctx: str, showing: dict) -> str:
        return f"{ctx}|{showing.get('time')}|{showing.get('listing_id')}"

    def request_showing_feedback(self, ctx: str, today: str | None = None,
                                 key: str | None = None):
        """Tuple 10: feedback unanswered after two asks, stop asking. This
        was previously a declared dict (feedback_asks) that nothing ever
        read or incremented - the tuple was never actually implemented.
        Schedule-driven re-ask, matching the established pattern.

        Finding Z (2026-10-28): counted per showing (key), not per buyer, so
        a buyer's second showing is asked about too; and at most one ask per
        showing per day."""
        key = key or ctx
        if today and self.feedback_last_ask.get(key) == today:
            return "already_asked_today"
        count = self.feedback_asks.get(key, 0)
        if count >= self.feedback_ask_cap:
            self.hub.ingest_spoke_trace(
                "06", "internal", thought=f"feedback unanswered after "
                f"{count} asks for ctx={ctx!r} - stopping, per tuple 10",
                result="stopped: ask_cap_reached")
            self.hub.send(_env("06", "18", "agent.status", ctx,
                               {"waiting_on": "showing_feedback",
                                "resolved": True}))
            return "stopped"
        self.feedback_asks[key] = count + 1
        if today:
            self.feedback_last_ask[key] = today
        self.hub.send(_env("06", "11", "client.message.request", ctx,
                           {"template": "feedback_request",
                            "tone": "neutral_no_reproach"}))
        if count == 0 and today:
            self.hub.send(_env("06", "18", "agent.status", ctx,
                               {"waiting_on": "showing_feedback",
                                "since": today}))
        return "asked"

    def clock_showing_feedback(self, ctx: str, today: str):
        """Daily clock entry for showing feedback. 2026-10-14 (tuple runs):
        the clock called request_showing_feedback directly, so feedback was
        asked for on the day a showing was booked, before it happened. It
        asks only once a confirmed showing's date has passed."""
        past = [s for s in self.confirmed_showings.get(ctx, [])
                if str(s.get("time") or "")[:10] and str(s.get("time") or "")[:10] < today
                and not s.get("feedback_received")]
        if not past:
            return "not_yet_shown"
        results = [self.request_showing_feedback(ctx, today, self._showing_key(ctx, s))
                   for s in past]
        return results[0] if len(results) == 1 else results

    def handle(self, env: Envelope):
        if env.intent == "clock.tick":   # daily clock, through the hub (owner rule 2026-10-11)
            from .clock import handle_tick
            return handle_tick(self, "06", env)
        ctx = env.client_context_id

        if env.intent == "config.update" and "seller_reports" in env.payload:
            self._configure_seller_reports(env)
            return

        if env.intent == "config.update" and "open_house" in env.payload:
            self._schedule_open_house(ctx, env)
            return

        if env.intent == "config.update" and "open_house_result" in env.payload:
            self._record_open_house(ctx, env)
            return

        if env.intent == "config.update" and "confirm_protected_bump" in env.payload:
            # Human's confirmation of a held protected-deadline bump - the
            # only path that ever executes it. config.update reaches this
            # handler only via the hub's signed-authority pipeline.
            # the signed confirmation names one bump (2026-11-03, audit 31: a
            # bare yes acted on whichever bump was held last for this buyer)
            bump_id = env.payload.get("bump_id")
            held = (self.pending_bumps.get(ctx) or {}).pop(bump_id, None)
            if self.pending_bumps.get(ctx) == {}:
                self.pending_bumps.pop(ctx)
            if held is None:
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought=f"bump confirmation for ctx={ctx!r} names bump {bump_id!r}, "
                            f"which is not held - nothing moved",
                    result="no held bump")
                self.hub.send(_env("06", "queue", "clarification.request", ctx,
                                   {"reason": f"bump confirmation refused: it must name a held "
                                              f"bump_id (named {bump_id!r}); nothing moved",
                                    "held_bump_ids": sorted(self.pending_bumps.get(ctx) or {})}))
                return
            if not env.payload["confirm_protected_bump"]:
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought=f"broker declined the bump for ctx={ctx!r} - the "
                            f"confirmed showing(s) stand",
                    result="bump declined")
                return
            # the displaced showings may belong to other buyers (same listing)
            for other_ctx, time in held.get("displaced", [(ctx, None)]):
                showings = self.confirmed_showings.get(other_ctx, [])
                for bumped in [s for s in showings
                               if (time is not None and s.get("time") == time)
                               or (time is None and self._time_conflict(
                                   s.get("time"), held["requested_time"],
                                   held["buffer_minutes"]))]:
                    showings.remove(bumped)
                    self.hub.send(_env("06", "11", "client.message.request", other_ctx,
                                       {"template": "showing_bumped_notice",
                                        "original_time": bumped["time"],
                                        "reason": "protected_deadline_priority"}))
                    self.hub.send(_env("06", "14", "interaction.log", other_ctx,
                                       {"kind": "showing_bumped",
                                        "time": bumped["time"]}))
                    self._tell_seller(other_ctx, bumped, "showing_cancelled_seller")
            self._schedule(ctx, held["payload"], env)
            return

        if env.intent == "vendor.cancellation_notice":
            # A vendor relevant to this context cancelled late (09's
            # direct, immediate signal - tuple 1 on 09's side). This
            # agent has no existing state linking a specific vendor to a
            # specific confirmed showing, so it can't automatically judge
            # which showing (if any) is affected - flagging for human
            # review rather than guessing, matching the ambiguity
            # protocol (section 6).
            self.hub.send(_env("06", "14", "interaction.log", ctx,
                               {"kind": "vendor_cancellation_received",
                                "vendor_kind": env.payload.get("vendor_kind")}))
            self.hub.send(_env("06", "queue", "clarification.request", ctx,
                               {"reason": f"vendor "
                                         f"{env.payload.get('vendor_kind')!r} "
                                         f"cancelled late - human should "
                                         f"check whether a confirmed showing "
                                         f"depends on this vendor's work"}))
            return

        if env.intent == "listing.data":
            # facts pushed by Agent 05 from the signed listing record
            lid = env.payload.get("listing_id") or ctx
            self.listing_facts[lid] = {k: env.payload.get(k)
                                       for k in ("status", "occupancy", "state")}
            return

        if env.intent == "config.update" and "showing_facts_source" in env.payload:
            src = env.payload["showing_facts_source"]
            if src not in ("listing_record", "requester"):
                self.hub.send(_env("06", "queue", "clarification.request", ctx,
                                   {"reason": "showing_facts_source rejected; nothing changed - "
                                              "\"listing_record\" or \"requester\""}))
                return
            self.showing_facts_source = src
            self.hub.ingest_spoke_trace("06", env.envelope_id,
                                        thought=f"broker-signed: showing facts come from {src}",
                                        result="showing facts source set")
            return

        if env.intent == "calendar.conflict":
            self.calendar_refused[env.client_context_id] = dict(env.payload)
            self.hub.ingest_spoke_trace(
                "06", env.envelope_id,
                thought=f"calendar (18) did not add the showing for "
                        f"{env.client_context_id!r} at {env.payload.get('time')!r}",
                result="noted: not on the calendar")
            return

        if env.intent == "showing.request":
            payload = self._with_listing_facts(dict(env.payload), env)

            trigger = self._access_request_hit(str(payload.get("message", "")))
            if trigger:
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought=f"request contains an access request: "
                            f"{trigger!r} - access is the legal line, not "
                            f"a judgment call, refusing and escalating",
                    result="escalated: legal_line (access request)")
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": trigger, "agent": "06"})
                return

            # tuple 6: access code/lockbox combo requested -> never
            # transmit, regardless of who's asking
            if payload.get("requests_access_code"):
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": "access code/lockbox combo "
                                             "requested - never transmitted, "
                                             "custody protocol only",
                                   "agent": "06"})
                return

            # job component: buyer-agreement-on-file flag (set by 13),
            # absent = hold and escalate (NAR 8/17/24 rule)
            if not payload.get("buyer_agreement_on_file"):
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought="buyer-agreement-on-file flag absent - written "
                            "buyer agreement is required before touring "
                            "(NAR settlement, 8/17/24); holding, not "
                            "scheduling",
                    result="held: no buyer agreement on file")
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": "showing requested without "
                                             "buyer-agreement-on-file flag",
                                   "agent": "06"})
                return

            # job component: verify requester identity per configured
            # procedure before confirming any access-bearing appointment
            if not payload.get("requester_identity_verified"):
                # tuple 2: cannot verify -> cancel the appointment, no
                # exceptions (not merely hold - cancel outright)
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought="requester identity could not be verified - "
                            "cancelling the access-bearing appointment, no "
                            "exceptions (vacant-property fraud pattern)",
                    result="cancelled: identity unverified")
                self.hub.send(_env("06", "14", "interaction.log", ctx,
                                   {"kind": "showing_cancelled",
                                    "reason": "identity_unverified"}))
                # D-A2 (owner decision 2026-10-28, finding V): the cancel is no
                # longer silent. The owner gets an item to verify and rebook,
                # and the buyer gets a neutral message that identity must be
                # verified first (template wording awaits the owner's
                # signature; until then Agent 11 does not send it).
                self.hub.send(_env("06", "queue", "clarification.request", ctx,
                                   {"reason": "showing cancelled: the requester's identity "
                                              "is not verified - verify it and rebook",
                                    "listing_id": payload.get("listing_id"),
                                    "requested_time": payload.get("requested_time")}))
                self.hub.send(_env("06", "11", "client.message.request", ctx,
                                   {"template": "identity_verification_needed"}))
                return

            # tuple 11: property under contract -> confirm show-ability via
            # 05 first, never assume active. Hold this request pending the
            # status.response round trip.
            if payload.get("possibly_under_contract"):
                self.pending_status_checks[ctx] = payload
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought="property may be under contract - confirming "
                            "show-ability via MLS (05) before scheduling, "
                            "never assuming active",
                    result="status.request issued, holding")
                self.hub.send(_env("06", "05", "status.request", ctx,
                                   {"listing_id": payload.get("listing_id")}))
                return

            self._schedule(ctx, payload, env)
            return

        if env.intent == "status.response":
            payload = self.pending_status_checks.pop(ctx, None)
            if payload is None:
                return
            status = env.payload.get("status")
            if status not in ("active",):
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought=f"MLS status is {status!r}, not active - "
                            f"show-ability not confirmed, holding and "
                            f"escalating rather than scheduling",
                    result="held: not show-able")
                self.hub.send(_env("06", "queue", "clarification.request", ctx,
                                   {"reason": f"property status {status!r} "
                                             f"is not show-able"}))
                return
            self._schedule(ctx, payload, env)
            return

        if env.intent == "showing.feedback_response":
            asked = [key for key in self.feedback_asks if key == ctx or key.startswith(f"{ctx}|")]
            criteria = {field: env.payload[name] for name, field in
                        (("listing_id", "listing_id"), ("showing_time", "time"), ("showing_id", "showing_id"))
                        if env.payload.get(name)}
            from .clock import local_now_iso
            today = env.payload.get("today") or local_now_iso()[:10]
            candidates = [showing for showing in self.confirmed_showings.get(ctx, [])
                          if all((self._showing_key(ctx, showing) if key == "showing_id" else showing.get(key))
                                 == value for key, value in criteria.items())]
            if not criteria:
                pending = [showing for showing in candidates if self._showing_key(ctx, showing) in asked]
                candidates = pending or [showing for showing in candidates
                                         if not showing.get("feedback_received")
                                         and str(showing.get("time") or "")[:10] <= today]
            if len(candidates) > 1 or (criteria and not candidates):
                self.hub.send(_env("06", "queue", "clarification.request", ctx,
                                   {"reason": "Which showing is this feedback for?",
                                    "message": env.payload.get("response") or env.payload.get("message")}))
                return
            if candidates:
                showing, = candidates
                showing["feedback_received"] = True
                self.feedback_asks.pop(self._showing_key(ctx, showing), None)
            self.feedback_asks.pop(ctx, None)
            if not any(key.startswith(f"{ctx}|") for key in self.feedback_asks):
                self.hub.send(_env("06", "18", "agent.status", ctx,
                                   {"waiting_on": "showing_feedback", "resolved": True}))
            # P07 walkthrough (2026-10-21): Agent 11 forwards the client's
            # words as "message"; this read only "response", so every
            # feedback was logged empty
            self.hub.send(_env("06", "14", "interaction.log", ctx,
                               {"kind": "feedback_received",
                                "response": env.payload.get("response") or env.payload.get("message")}))
            return

        if env.intent == "showing.no_show":
            agent_id = env.payload.get("showing_agent_id")
            was_buyer_agent = env.payload.get("is_agent_no_show", False)
            # tuple 4: no-show -> log + feedback request, NO reproach messaging
            self.hub.send(_env("06", "14", "interaction.log", ctx,
                               {"kind": "no_show"}))
            self.request_showing_feedback(ctx, env.payload.get("today"))
            if was_buyer_agent and agent_id:
                self.showing_agent_no_shows[agent_id] = \
                    self.showing_agent_no_shows.get(agent_id, 0) + 1
                # tuple 8: agent no-shows twice -> flag pattern before third
                if self.showing_agent_no_shows[agent_id] >= self.no_show_pattern_threshold:
                    self.hub.send(_env("06", "queue", "clarification.request",
                                       ctx, {"reason": f"showing agent "
                                                       f"{agent_id!r} has "
                                                       f"{self.showing_agent_no_shows[agent_id]} "
                                                       f"no-shows - human review "
                                                       f"before third confirmation"}))
            return

    def _time_conflict(self, existing_time_str, requested_time_str,
                       buffer_minutes) -> bool:
        """Was: exact-match only (s.get('time') == requested_time), so
        buffer_minutes rode along in the calendar.event payload as pure
        data - nothing ever compared it against anything. Two showings
        15 minutes apart with buffer_minutes=30 produced zero conflict
        detection. Fixed: real buffer-aware overlap check."""
        import datetime
        if not existing_time_str or not requested_time_str:
            return False
        try:
            existing_dt = datetime.datetime.fromisoformat(existing_time_str)
            requested_dt = datetime.datetime.fromisoformat(requested_time_str)
        except (ValueError, TypeError):
            # unparseable - fail toward the exact-match check rather than
            # silently treating an unparseable time as never conflicting
            return existing_time_str == requested_time_str
        if (requested_dt.tzinfo is None) != (existing_dt.tzinfo is None):
            requested_dt = requested_dt.astimezone(datetime.timezone.utc)
            existing_dt = existing_dt.astimezone(datetime.timezone.utc)
        delta_minutes = abs((requested_dt - existing_dt).total_seconds()) / 60
        return delta_minutes < buffer_minutes

    def _schedule(self, ctx: str, payload: dict, env: Envelope):
        # tuple 5/7: minimum-notice rules for occupied properties always
        # apply, never squeezed for same-day requests
        if payload.get("property_occupied"):
            requested_hours_notice = payload.get("hours_notice", 0)
            required = self.min_notice_hours.get(
                payload.get("state"), self.min_notice_hours["default"])
            if requested_hours_notice < required:
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought=f"occupied property requires {required}h "
                            f"minimum notice, request gives "
                            f"{requested_hours_notice}h - offering first "
                            f"legal slot instead, never asking seller to "
                            f"waive notice unprompted",
                    result="offered first legal slot")
                self.hub.send(_env("06", "11", "client.message.request", ctx,
                                   {"template": "next_legal_slot_offer",
                                    "required_notice_hours": required}))
                return

        # tuple 9: overlapping showings -> sequence with buffer, never
        # double-book and hope. Fixed 2026-10-11 (scene run): only this
        # context's own showings were checked, and the context is the BUYER,
        # so two buyers could be booked into the same property at the same
        # time. Showings of the same listing now conflict across buyers.
        from .clock import appointment_time
        requested_time, timezone_confirmed = appointment_time(
            payload.get("requested_time"), payload.get("timezone"), payload.get("timezone_confirmed"))
        buffer_minutes = payload.get("buffer_minutes", 30)
        listing_id = payload.get("listing_id")
        conflicting_pairs = [
            (c, s) for c, showings in self.confirmed_showings.items()
            for s in showings
            if (c == ctx or (listing_id is not None and s.get("listing_id") == listing_id))
            and timezone_confirmed
            and self._time_conflict(s.get("time"), requested_time, buffer_minutes)]
        conflicting = [s for _c, s in conflicting_pairs]
        if conflicting:
            protected = payload.get("protected_deadline", False)
            if not protected:
                self.hub.send(_env("06", "queue", "clarification.request", ctx,
                                   {"reason": "calendar conflict within "
                                             f"{buffer_minutes}min buffer - "
                                             "sequencing required",
                                    "conflicting_times": [s["time"] for s in conflicting]}))
                return
            # Owner decision 2026-07-17 + #2 refinement 2026-07-18:
            # protected_deadline is a CALLER-WRITABLE payload flag - any
            # requester claiming it used to auto-bump confirmed showings.
            # Now, two gates before a bump can even be OFFERED:
            #   1. lead_tier (spoke-relayed by 13 from 14's CRM records,
            #      where 02 logged it - never client-writable) must be
            #      HOT. Not hot, or unknown, fails closed: plain
            #      sequencing clarification, no bump offer at all.
            #   2. A hot claim still only HOLDS for human confirmation -
            #      the bump executes solely on the human's signed
            #      config.update (confirm_protected_bump), never on the
            #      claim.
            tier = str(payload.get("lead_tier") or "").upper()
            if tier != "HOT":
                self.hub.ingest_spoke_trace(
                    "06", env.envelope_id,
                    thought=f"protected-deadline claim with lead_tier="
                            f"{payload.get('lead_tier')!r} (not HOT, or "
                            f"unknown) - bump offer declined, falls back "
                            f"to plain conflict sequencing; hotness is "
                            f"read from the CRM relay, never the claim",
                    result="bump_offer_declined_tier_gate")
                self.hub.send(_env("06", "queue", "clarification.request",
                                   ctx,
                                   {"reason": "calendar conflict within "
                                             f"{buffer_minutes}min buffer - "
                                             "sequencing required "
                                             "(protected-deadline claim "
                                             "present but lead tier not "
                                             "HOT - no bump offered)",
                                    "conflicting_times":
                                        [s["time"] for s in conflicting]}))
                return
            self.hub.ingest_spoke_trace(
                "06", env.envelope_id,
                thought=f"protected-deadline claim at {requested_time!r} "
                        f"conflicts with confirmed showing(s) "
                        f"{[s['time'] for s in conflicting]} - the claim is "
                        f"caller-writable, so the bump goes to human "
                        f"confirmation, never executed on the claim alone",
                result="held: bump_requires_human_confirmation")
            # the id names what is being approved: the listing and the time
            bump_id = f"{payload.get('listing_id')}@{requested_time}"
            self.pending_bumps.setdefault(ctx, {})[bump_id] = {
                "requested_time": requested_time,
                "buffer_minutes": buffer_minutes,
                "payload": payload,
                "displaced": [(c, s["time"]) for c, s in conflicting_pairs],
                "conflicting_times": [s["time"] for s in conflicting]}
            self.hub.send(_env("06", "queue", "clarification.request", ctx,
                               {"reason": "protected-deadline claim would "
                                         "bump confirmed showing(s) - human "
                                         "confirmation required, the claim "
                                         "alone never bumps; confirm with a signed "
                                         "confirm_protected_bump naming this bump_id",
                                "bump_id": bump_id,
                                "listing_id": payload.get("listing_id"),
                                "requested_time": requested_time,
                                "conflicting_times":
                                    [s["time"] for s in conflicting]}))
            return

        self.hub.send(_env("06", "18", "calendar.event", ctx,
                           {"event": "showing", "time": requested_time,
                            "day": requested_time[:10] if isinstance(requested_time, str) else None,
                            "timezone": payload.get("timezone"),
                            "timezone_confirmed": timezone_confirmed,
                            "buffer_minutes": buffer_minutes}))
        refused = self.calendar_refused.pop(ctx, None)
        if refused is not None:
            showing = {"time": requested_time, "listing_id": listing_id}
            if not timezone_confirmed:
                self.hub.send(_env("06", "14", "interaction.log", ctx,
                                   {"kind": "showing_held_timezone", "time": requested_time}))
                return  # a corrected request is required, no override of an unknown timezone
            self.held_showings[self._showing_key(ctx, showing)] = showing
            self.hub.ingest_spoke_trace(
                "06", env.envelope_id,
                thought=f"the calendar (18) did not take the showing at {requested_time!r} - "
                        f"not confirming it to the buyer; holding for the broker",
                result="held: not on the calendar")
            hold_for_human(self.hub, "06", ctx, "showing.request",
                           f"showing of {listing_id} at {requested_time} is not on your calendar "
                           f"(the calendar asked you about it). Continue = confirm it to the buyer; "
                           f"cancel = nothing is sent (offer another time yourself).",
                           {"showing": showing})
            self.hub.send(_env("06", "14", "interaction.log", ctx,
                               {"kind": "showing_held_calendar", "time": requested_time}))
            return

        # job component: open house RSVP logistics - an open house (unlike
        # an individual buyer showing) needs event vendor support
        # (signage/staging), ordered via 09.
        if payload.get("is_open_house"):
            self.hub.send(_env("06", "09", "vendor.request", ctx,
                               {"kind": "open_house_signage"}))

        showing = {"time": requested_time, "confirmed": True,
                   "listing_id": listing_id}
        self.confirmed_showings.setdefault(ctx, []).append(showing)
        self.hub.ingest_spoke_trace(
            "06", env.envelope_id,
            thought="all gates cleared (buyer agreement on file, identity "
                    "verified, show-ability confirmed, no unresolved "
                    "conflict) - confirming showing",
            result="showing confirmed")
        self.hub.send(_env("06", "11", "client.message.request", ctx,
                           {"template": "showing_confirmation"}))
        self.hub.send(_env("06", "14", "interaction.log", ctx,
                           {"kind": "showing_confirmed", "time": requested_time}))
        self._tell_seller(ctx, showing, "showing_booked_seller")

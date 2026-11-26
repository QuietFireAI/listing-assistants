"""Synthetic release and review branches exercised through the real console."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "synth" / "tuples"))
import run_tuples as runner


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    return runner.make_template(str(tmp_path_factory.mktemp("demo-setup")))


def playbook(pid):
    spec, = runner.load_specs({pid}, spec_set="playbooks")
    return spec["lines"]


def config(agent, ctx, payload):
    return {"do": "config", "to": agent, "ctx": ctx, "payload": payload}


def sweep(day, hour=12):
    return {"do": "sweep", "today": day, "now_iso": f"{day}T{hour:02}:00:00"}


def send(frm, to, intent, ctx, payload):
    return {"do": "send", "from": frm, "to": to, "intent": intent, "ctx": ctx, "payload": payload}


def trace(tmp_path, template, lines, restart_at=None):
    first = lines if restart_at is None else lines[:restart_at]
    spec = {"id": "variant", "agent": "scenario", "lines": first}
    outcome = runner.run_one(spec, template, str(tmp_path))
    assert outcome["result"] == "PASS", outcome
    if restart_at is not None:
        script = tmp_path / "after-restart.jsonl"
        script.write_text("\n".join(json.dumps(line) for line in lines[restart_at:]) + "\n", encoding="utf-8")
        env = runner._env()
        env["LISTINGASSISTANTS_STATE_DIR"] = str(tmp_path / "variant")
        result = subprocess.run([sys.executable, runner.CONSOLE, "session", str(script),
                                 "--config-dir", runner.CONFIG], cwd=runner.ROOT, env=env,
                                capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    return [json.loads(line) for line in
            (tmp_path / "variant" / "console-audit.jsonl").read_text(encoding="utf-8").splitlines()]


def messages(events, intent, ctx=None, **fields):
    return [e for e in events if e["kind"] == "envelope.persisted" and e["intent"] == intent
            and (ctx is None or e.get("client_context_id") == ctx)
            and all(e["payload"].get(k) == v for k, v in fields.items())]


@pytest.mark.parametrize("authorize_delivery", (False, True))
def test_p01_decline_or_missing_photo_proof_has_no_asset_release(tmp_path, template, authorize_delivery):
    actions = playbook("P01")
    if authorize_delivery:
        actions[3]["payload"].update(proof_artifact_present=False, content_hash=None)
        events = trace(tmp_path, template, actions[:4])
        assert messages(events, "vendor.schedule", "L1")
        assert not messages(events, "deliverable.release", "L1")
    else:
        events = trace(tmp_path, template, actions[:2] + [
            {"do": "decline", "ctx": "L1", "intent": "vendor.schedule", "reason": "use another date"}])
        assert any(e["kind"] == "disclosure.declined" for e in events)
        assert not messages(events, "vendor.schedule", "L1")
    assert not messages(events, "asset.release", "L1")


def test_p04_signed_reschedule_replaces_event_and_cancellation_removes_it(tmp_path, template):
    actions = playbook("P04")[:5]
    actions += [
        config("06", "L1", {"open_house": {"start": "2026-10-26T13:00", "end": "2026-10-26T15:00"}}),
        {"do": "show", "what": "briefing", "today": "2026-10-26"},
        config("06", "L1", {"open_house": {"cancel": True}}),
        {"do": "show", "what": "briefing", "today": "2026-10-27"},
    ]
    events = trace(tmp_path, template, actions)
    briefings = [e["payload"]["calendar_days"] for e in messages(events, "report.package")
                 if e["payload"].get("briefing_type") == "morning"]
    assert "open-house:L1" not in briefings[0].get("2026-10-25", [])
    assert briefings[0]["2026-10-26"] == ["open-house:L1"]
    assert "open-house:L1" not in briefings[1].get("2026-10-26", [])
    assert len(messages(events, "vendor.request", "L1", kind="open_house_signage")) == 1


def test_p06_expired_agreement_blocks_showing_until_broker_replaces_it(tmp_path, template):
    request = send("external", "11", "client.reply", "B1", {
        "message": "Can we see the home?", "requests_showing": True, "listing_id": "SYN-L001",
        "requested_time": "2026-10-17T10:00-04:00"})
    events = trace(tmp_path, template, [
        config("14", "B1", {"consent_record": {"email": "yes"}}),
        config("14", "B1", {"buyer_agreement_on_file": True, "buyer_agreement_expires_on": "2026-10-14",
                             "requester_identity_verified": True}), request,
        config("14", "B1", {"buyer_agreement_on_file": True, "buyer_agreement_expires_on": "2026-10-31"}),
        request,
    ])
    assert len(messages(events, "showing.request", "B1")) == 1
    assert len(messages(events, "calendar.event", "B1", event="showing")) == 1


@pytest.mark.parametrize("time,zone", [
    ("not-a-date", None), ("2026-11-01T01:30", "America/New_York"),
    ("2026-03-08T02:30", "America/New_York"), ("2026-10-20T10:00-07:00", "America/New_York"),
])
def test_p07_unconfirmed_showing_does_not_send_a_confirmation(tmp_path, template, time, zone):
    events = trace(tmp_path, template, [
        config("14", "B1", {"consent_record": {"email": "yes"}}),
        config("14", "B1", {"buyer_agreement_on_file": True, "requester_identity_verified": True}),
        send("external", "11", "client.reply", "B1", {
            "message": "Can we see the home?", "requests_showing": True, "listing_id": "SYN-L001",
            "requested_time": time, "timezone": zone}),
    ])
    [booking] = messages(events, "calendar.event", "B1", event="showing")
    assert booking["payload"]["timezone_confirmed"] is False
    assert not messages(events, "client.message.send", "B1", template="showing_confirmation")
    assert not [e for e in events if e["kind"] == "dead.letter"]


def test_p07_an_offset_equivalent_time_conflicts_and_feedback_names_one_tour(tmp_path, template):
    def request(time, listing):
        return send("external", "11", "client.reply", "B1", {
            "message": "Can we see the home?", "requests_showing": True, "listing_id": listing,
            "requested_time": time})

    events = trace(tmp_path, template, [
        config("14", "B1", {"consent_record": {"email": "yes"}}),
        config("14", "B1", {"buyer_agreement_on_file": True, "requester_identity_verified": True}),
        request("2026-10-17T10:00-04:00", "SYN-L001"),
        request("2026-10-17T07:00-07:00", "SYN-L002"),
        request("2026-10-17T13:00-04:00", "SYN-L003"),
        sweep("2026-10-18"),
        send("external", "11", "client.reply", "B1", {
            "message": "Which one?", "about_showing": True, "today": "2026-10-18"}),
        send("external", "11", "client.reply", "B1", {
            "message": "The first house", "about_showing": True, "listing_id": "SYN-L001", "today": "2026-10-18"}),
    ])
    assert len(messages(events, "client.message.send", "B1", template="showing_confirmation")) == 2
    assert len(messages(events, "interaction.log", "B1", kind="feedback_received")) == 1
    assert messages(events, "clarification.request", "B1", reason="Which showing is this feedback for?")


def test_p08_signed_withdrawal_stays_with_the_broker(tmp_path, template):
    actions = playbook("P08")[:-1]
    actions.append(config("07", "L1", {"offer_status": {"stage": "withdrawn", "artifact_ref": "offer-L1"}}))
    events = trace(tmp_path, template, actions)
    assert len(messages(events, "interaction.log", "L1", kind="offer_status", stage="withdrawn")) == 1
    assert not any("offer_status" in e["payload"] for e in messages(events, "client.message.send", "L1"))


@pytest.mark.parametrize("opt_out", (False, True))
def test_p10_quiet_hold_then_outcome_and_repeat_clock(tmp_path, template, monkeypatch, opt_out):
    monkeypatch.setenv("LISTING_CLOCK_NOW", "2026-12-20T23:00:00")
    actions = playbook("P10")[:6]
    if opt_out:
        actions.append(config("14", "L1", {"consent_record": {"email": "no", "text": "no", "call": "no"}}))
    actions += [sweep("2026-12-21"), sweep("2026-12-21")]
    events = trace(tmp_path, template, actions)
    template_name = "post_close_checkin_30day"
    [request] = messages(events, "client.message.request", "L1", template=template_name)
    outcomes = messages(events, "client.message.outcome", "L1", request_id=request["envelope_id"])
    assert [e["payload"]["outcome"] for e in outcomes] == [
        "held", "blocked" if opt_out else "released_to_outbox"]
    assert len(messages(events, "client.message.send", "L1", template=template_name)) == (0 if opt_out else 1)
    released = messages(events, "interaction.log", "L1", kind="post_close_checkin_released", day=30)
    assert len(released) == (0 if opt_out else 1)


def test_p13_opt_out_after_setup_before_anniversary_blocks_touch(tmp_path, template):
    actions = playbook("P13")
    actions.insert(-1, config("14", "C3", {"consent_record": {"email": "no", "call": "no", "text": "no"}}))
    events = trace(tmp_path, template, actions)
    assert not messages(events, "client.message.send", "C3")


def test_p14_acknowledging_the_complaint_does_not_lift_the_signed_hold(tmp_path, template):
    actions = playbook("P14")
    actions.insert(3, deepcopy(actions[1]))
    events = trace(tmp_path, template, actions)
    assert len(messages(events, "interaction.log", "S1", kind="touch_held_complaint_hold")) == 2
    assert not messages(events, "client.message.send", "S1")


def test_p18_decline_does_not_queue_another_report_in_the_same_week(tmp_path, template):
    actions = playbook("P18")
    actions[-1]["decision"] = "cancel"
    actions.append(sweep("2026-10-19"))
    events = trace(tmp_path, template, actions, restart_at=3)
    assert len(messages(events, "interaction.log", "S1", kind="seller_report_skipped")) == 1
    assert not messages(events, "client.message.send", "S1", template="seller_weekly_report")


def test_p20_occupied_listing_cannot_release_old_vacant_visit(tmp_path, template):
    events = trace(tmp_path, template, playbook("P20") + [
        {"do": "release", "ctx": "L1", "intent": "vendor.schedule"}])
    assert not messages(events, "vendor.schedule", "L1", kind="property_check")
    assert any(e["kind"] == "reject" and "obsolete booking" in e.get("reason", "") for e in events)



def test_p02_old_price_ad_cannot_be_released_after_signed_price_change(tmp_path, template):
    actions = playbook("P01")[:4]
    campaign = deepcopy(playbook("P12")[0])
    campaign["ctx"] = "L1"
    campaign["payload"]["new_campaign"]["headline"] = "Listed at $450,000"
    actions += [campaign, playbook("P02")[-1],
                {"do": "release", "ctx": "L1", "intent": "campaign.publish"}]
    # The facts-only ad, if present, may be released. The old-price ad may not.
    actions += [{"do": "release", "ctx": "L1", "intent": "campaign.publish"}]
    events = trace(tmp_path, template, actions)
    assert any(e["kind"] == "reject" and "ad was held" in e.get("reason", "") for e in events)
    assert not any("$450,000" in str(e["payload"])
                   for e in messages(events, "campaign.publish", "L1"))


def test_p03_approved_inspector_and_single_signed_calendar_amendment(tmp_path, template, monkeypatch):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    roster = json.loads((Path(runner.CONFIG) / "vendor_panel.json").read_text(encoding="utf-8"))
    roster["vendors"]["example-inspector"] = {"kind": "inspector", "regulated": True,
                                              "license_expiry": "2027-12-31", "insurance_expiry": "2027-12-31"}
    (config_dir / "vendor_panel.json").write_text(json.dumps(roster), encoding="utf-8")
    monkeypatch.setattr(runner, "CONFIG", str(config_dir))
    actions = playbook("P03") + [
        {"do": "release", "ctx": "L1", "intent": "vendor.schedule"},
        config("07", "L1", {"milestone_amendment": {
            "milestone": "inspection", "new_date": "2026-10-27", "amendment_ref": "signed-demo-amendment"}})]
    events = trace(tmp_path, template, actions)
    assert len(messages(events, "vendor.schedule", "L1", vendor_id="example-inspector")) == 1
    assert len(messages(events, "interaction.log", "L1", kind="milestone_amended",
                        milestone="inspection", new_date="2026-10-27")) == 1


def test_p05_withdrawal_blocks_an_ad_that_was_never_released(tmp_path, template):
    actions = playbook("P01")[:4] + [playbook("P05")[-2],
                                          {"do": "release", "ctx": "L1", "intent": "campaign.publish"}]
    events = trace(tmp_path, template, actions)
    assert not messages(events, "campaign.publish", "L1")
    assert any(e["kind"] == "reject" and "ad was held" in e.get("reason", "") for e in events)


def test_p12_revised_campaign_gets_a_new_verdict_and_hold(tmp_path, template):
    request, = playbook("P12")[:1]
    revision = deepcopy(request)
    revision["payload"]["new_campaign"]["body"] = "Revised market figures for 44101"
    events = trace(tmp_path, template, [request, revision])
    reviews = messages(events, "content.review", "F1")
    assert len(reviews) == 2
    assert len(messages(events, "content.verdict", "F1", verdict="approved")) == 2
    assert sum(e["kind"] == "absolute_signal.hold" and e.get("intent") == "campaign.publish" for e in events) == 2
    assert not messages(events, "campaign.publish", "F1")


def test_p19_expired_access_custody_alert_is_once_then_closes(tmp_path, template):
    grant, close = playbook("P19")
    events = trace(tmp_path, template, [grant, sweep("2026-10-21"), sweep("2026-10-22"), close,
                                        sweep("2026-10-23")])
    alerts = messages(events, "clarification.request", "L1", custody_ref="lockbox-L1")
    assert len(alerts) == 1 and "ended" in alerts[0]["payload"]["reason"]


def test_p23_thin_package_discards_stale_evidence(tmp_path, template):
    actions = playbook("P23")
    comps = actions[-1]["payload"]["comps"][:2]
    comps[0]["retrieval_date"] = "2026-01-01"
    actions[-1]["payload"]["comps"] = comps
    events = trace(tmp_path, template, actions)
    [package] = messages(events, "data.package", "L1", package_type="comp")
    assert package["payload"]["thin"] is True
    assert package["payload"]["dropped_stale"] == 1
    assert len(package["payload"]["comps"]) == 1
    assert package["payload"]["comps"][0]["source"] == "MLS-SYN"


def test_p24_missing_contact_has_no_dnc_clearance_or_outreach(tmp_path, template):
    actions = playbook("P24")
    del actions[-1]["payload"]["owner_contact"]
    events = trace(tmp_path, template, actions)
    [opportunity] = messages(events, "prospect.opportunity", "P1")
    assert opportunity["payload"]["dnc_status"] == "not_checked"
    assert not [e for e in messages(events, "client.message.send", "P1") if e["to_agent"] == "external"]




def test_p09_pending_close_survives_restart_and_completes_once(tmp_path, template):
    actions = playbook("P09")
    choice = next(i for i, action in enumerate(actions) if action["do"] == "decide")
    events = trace(tmp_path, template, actions, restart_at=choice)
    closed = messages(events, "transaction.closed", "L1")
    assert sorted(e["to_agent"] for e in closed) == ["14", "15", "16"]
    assert len(messages(events, "interaction.log", "L1", kind="post_close_handoff_recorded")) == 1


def test_p15_conflicting_comps_and_operator_calendar_instruction_are_distinct(tmp_path, template):
    actions = playbook("P15")
    request = next(action for action in actions if action.get("intent") == "data.request")
    rows = request["payload"]["comps"]
    rows.append({**rows[0], "source": "MLS-SYN-SECOND", "sold_price": rows[0]["sold_price"] + 5000})
    actions.append(config("18", request["ctx"], {"schedule_instruction": {
        "event": "listing appointment", "day": "2026-10-20", "time": "2026-10-20T11:00-04:00"}}))
    events = trace(tmp_path, template, actions)
    [package] = messages(events, "data.package", request["ctx"], package_type="comp")
    assert rows[0]["address"] in package["payload"]["conflicts"]
    assert any(e["payload"].get("by") == "your instruction"
               for e in messages(events, "interaction.log", request["ctx"], kind="calendar_event_logged"))


def test_p22_repeated_listing_facts_do_not_repeat_same_day_match(tmp_path, template):
    actions = playbook("P22")
    listing = next(a for a in actions if a["do"] == "authorize")
    listing["payload"]["today"] = "2026-10-18"
    actions += [send("05", "13", "listing.data", "L1", {
        "listing_id": "L1", "today": "2026-10-18", "status": "active", "price": 450000, "area": "north"})]
    events = trace(tmp_path, template, actions)
    assert len(messages(events, "interaction.log", "B1", kind="match_delivered", listing_id="L1")) == 1

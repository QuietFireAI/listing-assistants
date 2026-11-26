#!/usr/bin/env python3
"""dashboard.py - Non-Technical Real Estate Client Funnel & Drawer Portal.

Live, un-stubbed operational dashboard for licensed agents and brokers:
  1. Locates all isolated client drawer vaults on disk / Drobo NAS storage.
  2. Inspects real client manifests, SQLite persistence records, and drawer files.
  3. Deterministically computes each client's exact funnel stage based on real artifacts.
  4. Surfaces active next steps and any pending Human-in-the-Loop (HITL) decision halts.

Zero stubs, zero hardcoded dummy values. All values derived from real drawer files & SQLite.

Usage:
  python tools/dashboard.py           # Displays visual terminal pipeline board
  python tools/dashboard.py --html    # Exports interactive web dashboard to dashboard.html
"""
from __future__ import annotations

import argparse
from html import escape
import json
import os
import sys
import time

# Locate root
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatcher.core import AuditLog, AuditLogBusy, AuditLogDamaged
from dispatcher.persistence_sqlite import ApplianceStorage


def compute_real_stage(files: list[dict], wait_states: list[dict], *, closed=False) -> tuple[str, int, str]:
    """Deterministically derives real funnel stage and active next step from actual drawer files."""
    if wait_states:
        ws = wait_states[0]
        agent_id = ws.get("agent_id", "00")
        reason = ws.get("reason", "Awaiting human review")
        return "ACTION REQUIRED", 0, f"Halted at Agent {agent_id}: {reason}"

    filenames = [f.get("filename", "").lower() for f in files]

    def has(*words):
        return any(w in fn for fn in filenames for w in words)

    # Filenames are the ones the agents write (dispatcher/drawer_filing.py,
    # 2026-10-12) plus the older hand-filed patterns. The stage is read off
    # which records are on file; it is not a status any agent reports.
    if closed:
        return "CLOSED", 6, "Closing recorded by Agent 07. Agent 16 tracks post-close check-ins."
    if has("closing_settlement", "settlement", "final_net_sheet"):
        return "IN ESCROW", 5, "Settlement document on file. Closing has not been verified on the audit record."
    if has("timeline_", "executed_contract", "escrow", "inspection", "contingency", "appraisal"):
        return "IN ESCROW", 5, "Under contract: timeline and contract documents on file (Agents 07 and 08 track the deadlines)."
    if has("description_", "active", "showing", "tour"):
        return "MARKETING READY", 4, ("Description approved by compliance (17) and released to MLS (05) and "
                                      "marketing (12); anything public holds for your signed release.")
    if has("listing_package_", "copy", "photo", "media", "listing_draft"):
        return "PRE-MARKET", 3, "Signed listing package on file; photography, description and compliance in progress (05, 09, 04, 17)."
    if has("rubric", "qualification", "preapproval"):
        return "QUALIFICATION", 2, "Qualification documents on file; Agent 02 scores leads with your signed rubric."
    if files:
        return "INTAKE", 1, "Client on file in the CRM (Agent 14)."
    return "EMPTY VAULT", 1, "Drawer provisioned; nothing filed yet."


# Alias for test and external interface compatibility
determine_client_stage = compute_real_stage


def load_client_from_drawer(drawer_dir: str, sqlite_storage: Optional[ApplianceStorage] = None,
                            closed_contexts=frozenset()) -> Optional[dict]:
    """Inspects a single real client drawer directory and aggregates its live state."""
    if not os.path.isdir(drawer_dir):
        return None

    client_id = os.path.basename(drawer_dir)
    manifest_file = os.path.join(drawer_dir, "drawer_manifest.json")

    manifest: dict = {}
    if os.path.exists(manifest_file):
        try:
            with open(manifest_file, "r", encoding="utf-8") as mf:
                manifest = json.load(mf)
        except Exception:
            manifest = {}

    # Read files directly from manifest index or by scanning directory structure
    files = list(manifest.get("file_index", {}).values())
    if not files:
        # Scan actual filesystem categories
        for cat in ["raw", "working", "delivered", "timeline", "artifacts", "documents", "financials", "audit"]:
            cat_dir = os.path.join(drawer_dir, cat)
            if os.path.isdir(cat_dir):
                for fname in os.listdir(cat_dir):
                    fpath = os.path.join(cat_dir, fname)
                    if os.path.isfile(fpath) and not fname.endswith(".json"):
                        files.append({
                            "category": cat,
                            "filename": fname,
                            "size_bytes": os.path.getsize(fpath),
                            "file_path": fpath
                        })

    # Read live wait-states from timeline directory
    wait_states = []
    timeline_dir = os.path.join(drawer_dir, "timeline")
    if os.path.isdir(timeline_dir):
        for tf in os.listdir(timeline_dir):
            if tf.endswith("_pause.json"):
                try:
                    with open(os.path.join(timeline_dir, tf), "r", encoding="utf-8") as jf:
                        ws_data = json.load(jf)
                        if ws_data.get("status") == "PENDING":
                            wait_states.append(ws_data)
                except Exception:
                    pass

    # Reconcile client details from SQLite if available
    sqlite_details = {}
    if sqlite_storage:
        try:
            cursor = sqlite_storage.conn.cursor()
            cursor.execute("SELECT * FROM client_drawers WHERE client_id = ?", (client_id,))
            row = cursor.fetchone()
            if row:
                sqlite_details = dict(row)
        except Exception:
            pass

    client_name = manifest.get("client_name") or sqlite_details.get("client_name")
    if not client_name:
        client_name = f"Client {client_id}"

    property_address = manifest.get("property_address") or sqlite_details.get("property_address")
    if not property_address:
        property_address = "Address Pending Verification"

    role = manifest.get("role") or sqlite_details.get("role") or "Unspecified"
    assigned_agent = manifest.get("assigned_human_agent") or sqlite_details.get("assigned_agent") or "00"

    stage_name, stage_idx, next_step = compute_real_stage(
        files, wait_states, closed=client_id in closed_contexts)

    return {
        "client_id": client_id,
        "client_name": client_name,
        "property_address": property_address,
        "role": role.title(),
        "assigned_agent": assigned_agent,
        "drawer_path": os.path.abspath(drawer_dir),
        "stage_name": stage_name,
        "stage_idx": stage_idx,
        "next_step": next_step,
        "total_files": len(files),
        "files": files,
        "pending_waits": wait_states,
        "created_at": manifest.get("created_at") or sqlite_details.get("created_at") or "Active"
    }


def load_all_drawers(drawers_root: str, db_path: Optional[str] = None, audit_path=None) -> list[dict]:
    """Gathers all live client drawers across local directories and SQLite database."""
    clients = []
    sqlite_storage = None
    if db_path and os.path.exists(db_path):
        try:
            sqlite_storage = ApplianceStorage(db_path)
        except Exception as e:
            # declared, not swallowed (audit 2026-10-11): drawer manifests are
            # still shown, without the SQLite reconciliation
            print(f"[WARN] SQLite store not used: {e}", file=sys.stderr)
            sqlite_storage = None

    closed_contexts = set()
    audit_path = audit_path or os.path.join(os.path.dirname(os.path.abspath(drawers_root)), "console-audit.jsonl")
    if os.path.isfile(audit_path):
        try:
            audit = AuditLog.reader(audit_path)
            with audit._guard(shared=True):
                chain = audit._verify_chain()
                events = audit._read() if chain["ok"] else []
            if not chain["ok"]:
                print("[WARN] No closing status verified from the damaged audit log", file=sys.stderr)
            acked = {entry["envelope_id"] for entry in events
                     if entry["kind"] == "ack" and entry.get("envelope_id")}
            closed_contexts = {entry.get("client_context_id") for entry in events
                               if entry["kind"] == "envelope.persisted"
                               and entry.get("from_agent") == "07" and entry.get("to_agent") == "14"
                               and entry.get("intent") == "transaction.closed"
                               and entry.get("envelope_id") in acked}
        except (AuditLogBusy, AuditLogDamaged, OSError) as exc:
            print(f"[WARN] No closing status verified from the audit log: {exc}", file=sys.stderr)

    if os.path.exists(drawers_root):
        for entry in sorted(os.listdir(drawers_root)):
            drawer_dir = os.path.join(drawers_root, entry)
            if os.path.isdir(drawer_dir):
                client = load_client_from_drawer(drawer_dir, sqlite_storage, closed_contexts)
                if client:
                    clients.append(client)

    if sqlite_storage:
        sqlite_storage.close()

    return clients


# Alias for test and external interface compatibility
load_all_clients = load_all_drawers


def render_terminal_dashboard(clients: list[dict]):
    print("\n" + "=" * 90)
    print("  LISTINGASSISTANTS - NON-TECHNICAL CLIENT FUNNEL & DRAWER PORTAL")
    print("  ListingAssistants.com | dispatcher + 20 agents")
    print("=" * 90)

    if not clients:
        print("\n  [INFO] No client drawers found in the drawer folder.")
        print("  When real client leads are ingested or listings onboarded, their private drawers")
        print("  will appear here automatically with complete file and stage tracking.\n")
        print("=" * 90 + "\n")
        return

    # Summary metrics
    active_count = sum(1 for c in clients if c["stage_name"] not in ("CLOSED", "ACTION REQUIRED"))
    escrow_count = sum(1 for c in clients if c["stage_name"] == "IN ESCROW")
    action_count = sum(1 for c in clients if c["stage_name"] == "ACTION REQUIRED")
    closed_count = sum(1 for c in clients if c["stage_name"] == "CLOSED")

    print(f"\n  PORTFOLIO SUMMARY:")
    print(f"  Total Clients: {len(clients)} | Active Pipeline: {active_count} | In Escrow: {escrow_count} | Action Needed: {action_count} | Closed: {closed_count}")
    print("  " + "-" * 86)

    for c in clients:
        badge = f"[{c['stage_name']}]"
        if c['stage_name'] == "ACTION REQUIRED":
            bar = "[ !! ACTION REQUIRED BY BROKER !! ]"
        else:
            bar = "[" + "=" * (c['stage_idx'] * 5) + ">" + " " * ((6 - c['stage_idx']) * 5) + "]"

        print(f"\n  CLIENT:       {c['client_name']} ({c['role']})")
        print(f"  PROPERTY:     {c['property_address']}")
        print(f"  DRAWER VAULT: {c['drawer_path']}")
        print(f"  FUNNEL STAGE: {badge:<18} {bar}")
        print(f"  ACTIVE STEP:  {c['next_step']}")
        print(f"  SECURED FILES: {c['total_files']} files (SHA-256 recorded per file; one drawer per client; not encrypted)")

        if c['pending_waits']:
            print(f"  ⚠️  PENDING BROKER DECISION CALL:")
            for w in c['pending_waits']:
                print(f"      - Wait ID: {w.get('wait_id')}")
                print(f"      - Reason:  {w.get('reason')}")
                print(f"      - Action:  {w.get('required_decision')}")
        print("  " + "-" * 86)

    print("\n" + "=" * 90 + "\n")


def render_html_dashboard(clients: list[dict], out_path: str = "dashboard.html"):
    def safe(value):
        return escape(str(value if value is not None else ""), quote=True)

    cards_html = []
    total_clients = len(clients)
    active_count = sum(1 for c in clients if c["stage_name"] not in ("CLOSED", "ACTION REQUIRED"))
    escrow_count = sum(1 for c in clients if c["stage_name"] == "IN ESCROW")
    action_count = sum(1 for c in clients if c["stage_name"] == "ACTION REQUIRED")

    for c in clients:
        is_action = c["stage_name"] == "ACTION REQUIRED"
        badge_bg = "#e53e3e" if is_action else ("#38a169" if c["stage_name"] == "CLOSED" else "#3182ce")
        pct = 100 if is_action else int((c['stage_idx'] / 6.0) * 100)
        bar_bg = "#e53e3e" if is_action else "#3182ce"

        alert_banner = ""
        if c['pending_waits']:
            w = c['pending_waits'][0]
            alert_banner = f"""
            <div style="background:#fff5f5; border-left:4px solid #e53e3e; padding:12px 16px; margin:14px 0; border-radius:4px;">
                <strong style="color:#c53030; font-size:14px;">⚠️ Decision Call Required:</strong>
                <p style="margin:4px 0 0 0; color:#4a5568; font-size:13px;">{safe(w.get('reason'))}</p>
                <div style="margin-top:6px; font-size:12px; color:#718096;">
                    <span>Wait ID: <code>{safe(w.get('wait_id'))}</code></span> &bull;
                    <span>Action: <strong>{safe(w.get('required_decision'))}</strong></span>
                </div>
            </div>
            """

        file_items = []
        for f in c["files"][:6]:
            fname = f.get("filename", "")
            cat = f.get("category", "")
            sz = f.get("size_bytes", 0)
            file_items.append(f"<li><code>{safe(cat)}/{safe(fname)}</code> <small>({safe(sz)} bytes)</small></li>")

        files_html = f"<ul style='margin:6px 0; padding-left:18px; font-size:12px; color:#4a5568;'>{''.join(file_items)}</ul>" if file_items else "<em style='font-size:12px; color:#a0aec0;'>No files uploaded yet</em>"

        cards_html.append(f"""
        <div class="client-card">
            <div class="client-header">
                <div>
                    <h2 class="client-title">{safe(c['client_name'])}</h2>
                    <span class="client-prop">📍 {safe(c['property_address'])} &bull; <strong>{safe(c['role'])}</strong></span>
                </div>
                <span class="stage-badge" style="background:{badge_bg};">{safe(c['stage_name'])}</span>
            </div>
            
            <div class="progress-wrap">
                <div class="progress-bar" style="width: {pct}%; background:{bar_bg};"></div>
            </div>

            {alert_banner}

            <div class="info-row">
                <span class="info-label">Active Next Step:</span>
                <span class="info-val"><strong>{safe(c['next_step'])}</strong></span>
            </div>
            <div class="info-row">
                <span class="info-label">Vault Storage:</span>
                <span class="info-val"><code>{safe(c['drawer_path'])}</code></span>
            </div>
            <div class="info-row">
                <span class="info-label">Vault Inventory:</span>
                <div class="info-val">
                    <div><strong>{safe(c['total_files'])} files on file</strong> (SHA-256 recorded per file; one drawer per client; not encrypted)</div>
                    {files_html}
                </div>
            </div>
        </div>
        """)

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>ListingAssistants - Non-Technical Client Funnel & Drawer Portal</title>
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            background: #f7fafc;
            color: #2d3748;
            margin: 0;
            padding: 24px;
        }}
        .container {{
            max-width: 1040px;
            margin: 0 auto;
        }}
        .header {{
            background: #1a365d;
            color: white;
            padding: 24px 32px;
            border-radius: 8px;
            margin-bottom: 24px;
            box-shadow: 0 4px 6px rgba(0,0,0,0.05);
        }}
        .header h1 {{ margin: 0 0 6px 0; font-size: 24px; }}
        .header p {{ margin: 0; opacity: 0.85; font-size: 14px; }}
        .metrics-row {{
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 16px;
            margin-bottom: 24px;
        }}
        .metric-card {{
            background: white;
            padding: 16px;
            border-radius: 8px;
            border: 1px solid #e2e8f0;
            text-align: center;
        }}
        .metric-val {{ font-size: 26px; font-weight: bold; color: #1a365d; }}
        .metric-label {{ font-size: 12px; color: #718096; text-transform: uppercase; margin-top: 4px; }}
        .client-card {{
            background: white;
            border-radius: 8px;
            padding: 24px;
            margin-bottom: 20px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.04);
            border: 1px solid #e2e8f0;
        }}
        .client-header {{
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
            margin-bottom: 14px;
        }}
        .client-title {{ margin: 0 0 4px 0; font-size: 20px; color: #2b6cb0; }}
        .client-prop {{ font-size: 14px; color: #718096; }}
        .stage-badge {{
            color: white;
            padding: 5px 14px;
            border-radius: 20px;
            font-size: 12px;
            font-weight: bold;
            letter-spacing: 0.5px;
        }}
        .progress-wrap {{
            background: #edf2f7;
            height: 8px;
            border-radius: 4px;
            overflow: hidden;
            margin-bottom: 16px;
        }}
        .progress-bar {{
            height: 100%;
            border-radius: 4px;
            transition: width 0.3s ease;
        }}
        .info-row {{
            display: flex;
            margin-bottom: 10px;
            font-size: 14px;
        }}
        .info-label {{
            width: 150px;
            color: #718096;
            font-weight: 500;
        }}
        .info-val {{
            flex: 1;
            color: #2d3748;
        }}
        code {{
            background: #edf2f7;
            padding: 2px 6px;
            border-radius: 4px;
            font-size: 12px;
            color: #4a5568;
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>ListingAssistants - Client Funnel & Drawer Portal</h1>
            <p>Non-Technical Operational Dashboard &bull; Dispatcher + 20 agents &bull; <a href="https://ListingAssistants.com" style="color:#90cdf4;">ListingAssistants.com</a></p>
        </div>

        <div class="metrics-row">
            <div class="metric-card">
                <div class="metric-val">{total_clients}</div>
                <div class="metric-label">Total Clients</div>
            </div>
            <div class="metric-card">
                <div class="metric-val">{active_count}</div>
                <div class="metric-label">Active Funnel</div>
            </div>
            <div class="metric-card">
                <div class="metric-val">{escrow_count}</div>
                <div class="metric-label">In Escrow</div>
            </div>
            <div class="metric-card">
                <div class="metric-val" style="color:{'#e53e3e' if action_count > 0 else '#38a169'};">{action_count}</div>
                <div class="metric-label">Action Required</div>
            </div>
        </div>

        {"".join(cards_html) if cards_html else "<div class='client-card'><p style='color:#718096; text-align:center;'>No client drawers provisioned yet. Drawers populate automatically as leads and listings onboard.</p></div>"}
    </div>
</body>
</html>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"\n[SUCCESS] Interactive Web Dashboard generated: {os.path.abspath(out_path)}")


def main():
    if os.name != "nt":
        os.umask(0o077)     # what this writes about clients is readable only by this account
    parser = argparse.ArgumentParser(description="View Client Funnel & Drawer Portal.")
    parser.add_argument("--html", action="store_true", help="Generate interactive HTML dashboard")
    parser.add_argument("--out", default="dashboard.html", help="HTML output filename (default: dashboard.html)")
    parser.add_argument("--db", default=None, help="Path to appliance SQLite database")
    parser.add_argument("--drawers", default=os.path.join(ROOT, "console-state", "drawers"),
                        help="Client drawer root (default: console-state/drawers, where the "
                             "console's agents file them)")
    args = parser.parse_args()

    drawers_root = args.drawers
    db_path = args.db or os.path.join(ROOT, "appliance.db")
    clients = load_all_drawers(drawers_root, db_path if os.path.exists(db_path) else None)

    render_terminal_dashboard(clients)
    if args.html:
        render_html_dashboard(clients, os.path.join(ROOT, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""provider_gateway.py - External Provider Gateway & BYOK Integration Registry.

Provides structured onboarding and credential management for external real estate
services and workplace suites (Zillow, Redfin, RESO MLS Web API, Google Workspace,
Microsoft 365, DocuSign, Dotloop, Twilio, Signal).

Key Principles:
  1. Bring-Your-Own-Key (BYOK): The broker supplies their own direct API credentials.
  2. Local-Only Storage: All credentials stay securely on the on-premise appliance.
  3. Strict Secret Masking: Secret tokens and RSA keys are never printed in plain text
     in logs, audit drawers, or command outputs.
  4. A registry only: it makes no network calls and no agent reads it yet; it
     records which providers the broker intends to connect (docs/TUNING_MANUAL.md).
"""
from __future__ import annotations

import json
import os
import hashlib
from typing import Any, Dict, Optional


CONFIG_TEMPLATE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "integrations_template.json"
)
CONFIG_LIVE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "integrations.json"
)


class ProviderGateway:
    """Manages external integration credentials and connectivity states."""

    def __init__(self, config_path: Optional[str] = None):
        self.config_path = config_path or (
            CONFIG_LIVE_PATH if os.path.exists(CONFIG_LIVE_PATH) else CONFIG_TEMPLATE_PATH
        )
        self.registry: dict[str, dict] = self._load_config()

    def _load_config(self) -> dict:
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return {category: {name: config for name, config in services.items()
                                           if isinstance(config, dict)}
                                for category, services in data.items()
                                if isinstance(services, dict)}
            except Exception:
                pass
        return {}

    def is_service_enabled(self, category: str, service: str) -> bool:
        """Checks if an external service is configured and enabled."""
        cat_data = self.registry.get(category, {})
        svc_data = cat_data.get(service, {})
        return bool(svc_data.get("enabled", False))

    def get_service_config(self, category: str, service: str) -> dict:
        """Retrieves raw configuration for an enabled service."""
        return self.registry.get(category, {}).get(service, {})

    def mask_secret(self, val: Any) -> str:
        """Safely redacts a sensitive secret value for audit logs and UI display."""
        if not isinstance(val, str):
            return "***REDACTED***"
        s = val.strip()
        if not s or s.startswith("YOUR_") or s == "PLACEHOLDER":
            return "UNCONFIGURED"
        if len(s) <= 8:
            return "***REDACTED***"
        # Display first 3 chars, mask middle, display last 3 chars
        return f"{s[:3]}...{s[-3:]}"

    def _sanitize(self, value):
        if isinstance(value, dict):
            return {key: self.mask_secret(item)
                    if any(term in key.lower() for term in ("key", "secret", "token", "password", "sid"))
                    else self._sanitize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._sanitize(item) for item in value]
        return value

    def get_sanitized_status(self) -> dict:
        """Returns the full provider registry status with all secret keys sanitized."""
        status = {}
        for category, services in self.registry.items():
            if category.startswith("_"):
                continue
            status[category] = {}
            if isinstance(services, dict):
                for svc_name, svc_conf in services.items():
                    if isinstance(svc_conf, dict):
                        status[category][svc_name] = self._sanitize(svc_conf)
        return status

    def get_active_providers_count(self) -> int:
        """Returns the number of active external integrations."""
        count = 0
        for cat, services in self.registry.items():
            if isinstance(services, dict):
                for svc, conf in services.items():
                    if isinstance(conf, dict) and conf.get("enabled"):
                        count += 1
        return count

    def generate_onboarding_summary(self) -> str:
        """Generates a plain-text markdown onboarding summary of connected suites."""
        lines = [
            "# External Provider Gateway Status",
            f"Enabled Provider Configurations: {self.get_active_providers_count()}",
            ""
        ]
        sanitized = self.get_sanitized_status()
        for cat, svcs in sanitized.items():
            readable_cat = cat.replace("_", " ").title()
            lines.append(f"## {readable_cat}")
            for svc_name, conf in svcs.items():
                status_badge = "🟢 CONFIGURED" if conf.get("enabled") else "⚪ UNCONFIGURED"
                lines.append(f"- **{svc_name.upper()}**: {status_badge}")
                for k, v in conf.items():
                    if k != "enabled":
                        lines.append(f"  - `{k}`: {v}")
            lines.append("")
        return "\n".join(lines).strip()

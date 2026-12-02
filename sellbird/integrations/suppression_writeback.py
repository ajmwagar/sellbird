"""Internal-only mailbox suppression writeback.

Sellbird records opt-outs locally first. When an internal Outreach endpoint is
configured, it also writes the address to the CRM's message-suppression list
(Twenty's ``createMessageSuppression`` mutation). This is a one-way internal
writeback: it sends no email, mutates no prospect, and never blocks the local
opt-out if the internal service is unavailable.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("sellbird.suppression_writeback")

MUTATION = """mutation CreateMessageSuppression($input: CreateMessageSuppressionInput!) {
  createMessageSuppression(input: $input) { id emailAddress }
}"""


@dataclass(frozen=True)
class SuppressionWriteback:
    url: str
    token: str = ""
    timeout: float = 10.0

    @classmethod
    def from_env(cls, env: Any = None) -> "SuppressionWriteback | None":
        url = (getattr(env, "suppression_writeback_url", "") if env is not None else "") \
            or os.getenv("SUPPRESSION_WRITEBACK_URL", "")
        url = url.strip()
        if not url:
            return None
        token = (getattr(env, "suppression_writeback_token", "") if env is not None else "") \
            or os.getenv("SUPPRESSION_WRITEBACK_TOKEN", "")
        return cls(url=url, token=token.strip())

    async def write(self, email: str, reason: str = "opted_out", source: str = "reply") -> None:
        """Write one address to the internal suppression list.

        Raises on transport/GraphQL failure so the caller can log it; the
        caller deliberately does not roll back the local suppression.
        """
        headers = {"content-type": "application/json"}
        if self.token:
            headers["authorization"] = f"Bearer {self.token}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                self.url,
                headers=headers,
                json={"query": MUTATION, "variables": {
                    "input": {"emailAddress": email.strip().lower()},
                }},
            )
            response.raise_for_status()
            body = response.json()
        if body.get("errors"):
            raise RuntimeError(f"suppression writeback rejected: {body['errors']!r}")
        if not body.get("data", {}).get("createMessageSuppression"):
            raise RuntimeError("suppression writeback returned no record")
        logger.info("Suppression writeback: %s (%s/%s)", email, reason, source)

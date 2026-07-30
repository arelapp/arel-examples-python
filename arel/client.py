"""
Client HTTP minimal pour l'API Arel Pro.

- Authentification : Bearer + X-Client-Id
- 5xx et 429 = erreurs rejouables
- Branchement sur le slug `error`, jamais sur `message`

Doc : https://arelpro.com/docs
"""

from __future__ import annotations

from typing import Any

import requests

BASE_URL = "https://api.arelpro.com/pro/api/v1"


class ArelRetryableError(Exception):
    """5xx ou 429 — à rejouer avec la même clé d'idempotence."""


class ArelApiError(Exception):
    def __init__(self, status: int, body: dict[str, Any] | None):
        body = body or {}
        super().__init__(body.get("message") or f"HTTP {status}")
        self.status = status
        self.error = body.get("error")
        self.body = body


class ArelClient:
    def __init__(self, api_key: str, client_id: str):
        if not api_key or not client_id:
            raise ValueError("AREL_API_KEY et AREL_CLIENT_ID sont requis.")
        self.api_key = api_key
        self.client_id = client_id
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "X-Client-Id": client_id,
            }
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key

        res = self.session.request(
            method,
            f"{BASE_URL}{path}",
            json=json,
            headers=headers,
            timeout=30,
        )

        if res.status_code >= 500:
            raise ArelRetryableError(f"HTTP {res.status_code} — panne serveur")

        if res.status_code == 429:
            quota = {}
            try:
                quota = res.json()
            except Exception:
                pass
            raise ArelRetryableError(
                f"429 — quota {quota.get('window', 'inconnu')} atteint"
            )

        content_type = res.headers.get("Content-Type", "")
        if "application/pdf" in content_type:
            if not res.ok:
                raise ArelApiError(res.status_code, {"message": "Échec export PDF"})
            return {"ok": True, "status": res.status_code, "content": res.content}

        try:
            data = res.json()
        except Exception:
            data = {}

        # 200 et 201 sont tous deux des succès
        if res.ok:
            return {"ok": True, "status": res.status_code, "data": data}

        raise ArelApiError(res.status_code, data)

    def get_account(self) -> dict[str, Any]:
        return self.request("GET", "/account")

    def test_auth(self) -> dict[str, Any]:
        return self.request("GET", "/shipping/auth/test")

    def get_rates(self, weight: float) -> dict[str, Any]:
        return self.request("POST", "/rates", json={"weight": weight})

    def set_pickup_address(self, address: dict[str, Any]) -> dict[str, Any]:
        return self.request("PUT", "/shipping/pickup-address", json=address)

    def create_shipping(
        self, payload: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        return self.request(
            "POST", "/shipping", json=payload, idempotency_key=idempotency_key
        )

    def download_link(self, shipping_id: str) -> dict[str, Any]:
        return self.request("POST", f"/shipping/{shipping_id}/download-link")

    def cancel_shipping(self, shipping_id: str) -> dict[str, Any]:
        return self.request("PUT", f"/shipping/{shipping_id}/cancel")

    def get_shipping(self, shipping_id: str) -> dict[str, Any]:
        return self.request("GET", f"/shipping/{shipping_id}")


def is_account_ready(account: dict[str, Any]) -> bool:
    """Prêt à créer si contrat signé, adresse configurée, compte non suspendu."""
    contract = account.get("contractStatus") or {}
    return (
        contract.get("signed") is True
        and account.get("pickupAddressConfigured") is True
        and account.get("accountStatus") != "suspended"
    )

#!/usr/bin/env python3
"""
Parcours complet : vérifier le compte → devis → créer → télécharger le PDF.

Usage :
  cp .env.example .env
  python -m venv .venv && source .venv/bin/activate
  pip install -r requirements.txt
  python create_shipping.py

Attention : pas de sandbox. Un appel réussi crée un bordereau réel.
Annulez-le tant que le statut est `created` si vous testez.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

from arel import ArelApiError, ArelClient, ArelRetryableError, is_account_ready

load_dotenv()


def with_retry(fn, *, attempts: int = 3, delay_s: float = 1.0):
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except ArelRetryableError as err:
            last = err
            print(f"Tentative {i + 1}/{attempts} échouée ({err}), nouvel essai…")
            time.sleep(delay_s * (i + 1))
    assert last is not None
    raise last


def handle_create_error(err: ArelApiError) -> None:
    slug = err.error
    if slug == "PICKUP_ADDRESS_REQUIRED":
        raise SystemExit(
            "403 PICKUP_ADDRESS_REQUIRED — PUT /shipping/pickup-address puis rejouez."
        )
    if slug in (
        "CLIENT_TYPE_REQUIRED",
        "CONTRACT_SIGNATURE_REQUIRED",
        "ACCOUNT_SUSPENDED",
    ):
        raise SystemExit(
            f"403 {slug} — blocage compte, action humaine au dashboard."
        )
    if slug == "INSUFFICIENT_BALANCE":
        raise SystemExit(
            f"403 INSUFFICIENT_BALANCE — solde {err.body.get('currentBalance')} EUR."
        )
    if slug == "IDEMPOTENCY_KEY_CONFLICT":
        raise SystemExit("409 IDEMPOTENCY_KEY_CONFLICT — régénérez une clé UUIDv4.")
    if isinstance(err.body.get("errors"), list):
        raise SystemExit(f"400 champs invalides : {err.body['errors']}")
    raise err


def main() -> None:
    client = ArelClient(
        api_key=os.environ["AREL_API_KEY"],
        client_id=os.environ["AREL_CLIENT_ID"],
    )

    # 1. Vérifier le compte
    account = client.get_account()["data"]["account"]
    print(f"Compte : {account.get('company')} ({account.get('clientId')})")
    print(f"Contrat signé : {(account.get('contractStatus') or {}).get('signed')}")
    print(f"Adresse d'enlèvement : {account.get('pickupAddressConfigured')}")
    print(f"Statut : {account.get('accountStatus')}")

    if not is_account_ready(account):
        code = (account.get("contractStatus") or {}).get("code")
        if code in ("CLIENT_TYPE_REQUIRED", "CONTRACT_SIGNATURE_REQUIRED"):
            raise SystemExit(
                f"{code} — action humaine requise sur partner.arelpro.com."
            )
        if not account.get("pickupAddressConfigured"):
            print("Adresse d'enlèvement absente — configuration via l'API…")
            client.set_pickup_address(
                {
                    "street": "10 Rue du Depot",
                    "city": "Paris",
                    "postalCode": "75011",
                    "country": "France",
                }
            )
            print("Adresse configurée.")
        elif account.get("accountStatus") == "suspended":
            raise SystemExit("ACCOUNT_SUSPENDED — régularisation via le dashboard.")

    # 2. Devis
    rate = client.get_rates(2.5)["data"]["rate"]
    print(f"Tarif pour 2,5 kg : {rate['price']} {rate['currency']}")

    # 3. Clé d'idempotence — générée UNE FOIS, persistée AVANT l'appel en prod
    #    Ne jamais utiliser un orderId comme clé.
    idempotency_key = str(uuid.uuid4())
    print(f"Clé d'idempotence : {idempotency_key}")

    payload = {
        "deliveryAddress": {
            "recipientName": "Jean Dupont",
            "street": "123 Rue de la République",
            "city": "Paris",
            "postalCode": "75001",
            "phoneNumber": "+33612345678",
        },
        "parcelDetails": {"weight": 2.5, "nature": "Vêtements"},
        "externalReference": {"orderId": f"CMD-DEMO-{int(time.time() * 1000)}"},
    }

    # 4. Création — accepter 200 (rejeu) et 201 (créé)
    try:
        created = with_retry(
            lambda: client.create_shipping(payload, idempotency_key)
        )
    except ArelApiError as err:
        handle_create_error(err)
        return

    shipping = created["data"]["shipping"]
    replay = created["status"] == 200 or created["data"].get("idempotent") is True

    print("Bordereau déjà existant (rejeu idempotent)" if replay else "Bordereau créé")
    print(f"  Référence : {shipping['referenceNumber']}")
    print(f"  ID        : {shipping['_id']}")
    print(f"  Statut    : {shipping['status']}")
    print(f"  Prix      : {shipping['price']} EUR")

    # 5. PDF — suivre downloadUrl VERBATIM
    link = client.download_link(shipping["_id"])["data"]
    print(f"PDF : {link['downloadUrl']}")
    print(f"Nom d'affichage : {link['filename']}")

    pdf = requests.get(link["downloadUrl"], timeout=30)  # sans en-têtes d'auth
    pdf.raise_for_status()

    filename = link.get("filename") or f"bordereau_{shipping['referenceNumber']}.pdf"
    Path(filename).write_bytes(pdf.content)
    print(f"Étiquette enregistrée : {filename}")

    print("\nPour annuler ce test :")
    print(
        f'  curl -X PUT "https://api.arelpro.com/pro/api/v1/shipping/{shipping["_id"]}/cancel" \\'
    )
    print('    -H "Authorization: Bearer $AREL_API_KEY" \\')
    print('    -H "X-Client-Id: $AREL_CLIENT_ID"')


if __name__ == "__main__":
    try:
        main()
    except KeyError as err:
        print(f"Variable d'environnement manquante : {err}", file=sys.stderr)
        sys.exit(1)
    except Exception as err:
        print(f"\nErreur : {err}", file=sys.stderr)
        sys.exit(1)

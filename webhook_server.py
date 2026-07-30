#!/usr/bin/env python3
"""
Serveur webhook Arel Pro — vérification de signature type Stripe.

signature = HMAC_SHA256(secret, X-Arel-Timestamp + "." + corps_brut)

Points critiques :
1. Signer le corps brut, avant tout parsing JSON
2. Utiliser l'en-tête X-Arel-Timestamp, PAS le champ timestamp du JSON
3. Répondre 200 AVANT de traiter (timeout Arel = 5 s)
4. Dédupliquer sur data.id + event, JAMAIS sur la signature

Usage :
  python webhook_server.py
  # Exposez avec ngrok : ngrok http 4242
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import threading

from dotenv import load_dotenv
from flask import Flask, request

load_dotenv()

WEBHOOK_SECRET = os.environ.get("AREL_WEBHOOK_SECRET")
PORT = int(os.environ.get("PORT", "4242"))

if not WEBHOOK_SECRET:
    print("AREL_WEBHOOK_SECRET manquant dans .env", file=sys.stderr)
    sys.exit(1)

app = Flask(__name__)
seen: set[str] = set()
_lock = threading.Lock()


def verify_arel_signature(raw_body: bytes, timestamp: str | None, signature: str | None) -> bool:
    if not timestamp or not signature:
        return False

    expected = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()

    received = signature.removeprefix("sha256=")
    return hmac.compare_digest(expected, received)


def process_event(raw_body: bytes) -> None:
    try:
        event = json.loads(raw_body)
    except json.JSONDecodeError as err:
        print("Corps illisible :", err)
        return

    dedupe_key = f"{(event.get('data') or {}).get('id')}:{event.get('event')}"
    with _lock:
        if dedupe_key in seen:
            print("Doublon ignoré :", dedupe_key)
            return
        seen.add(dedupe_key)

    data = event.get("data") or {}
    name = event.get("event")

    if name == "shipping.created":
        print("Créé :", data.get("referenceNumber"), "→", data.get("status"))
    elif name == "shipping.assigned":
        # deliverer.name / phoneNumber sont toujours null dans les webhooks
        deliverer = data.get("deliverer") or {}
        print("Assigné :", data.get("referenceNumber"), "livreur", deliverer.get("id"))
    elif name == "shipping.picked_up":
        print("Enlevé :", data.get("referenceNumber"))
    elif name == "shipping.delivered":
        order = (data.get("externalReference") or {}).get("orderId")
        print("Livré :", data.get("referenceNumber"), "order", order)
    elif name == "shipping.cancelled":
        print("Annulé :", data.get("referenceNumber"))
    else:
        print("Événement :", name)


@app.post("/webhooks/arel")
def arel_webhook():
    raw_body = request.get_data()
    ok = verify_arel_signature(
        raw_body,
        request.headers.get("X-Arel-Timestamp"),
        request.headers.get("X-Arel-Signature"),
    )

    if not ok:
        print("Signature invalide")
        return ("", 401)

    # Accusé de réception immédiat — traitement hors du chemin critique
    threading.Thread(target=process_event, args=(raw_body,), daemon=True).start()
    return ("", 200)


@app.get("/health")
def health():
    return {"ok": True}


if __name__ == "__main__":
    print(f"Webhook Arel écoute sur http://localhost:{PORT}/webhooks/arel")
    print("Exposez cette URL (ngrok, cloudflared…), puis créez le webhook.")
    app.run(host="0.0.0.0", port=PORT)

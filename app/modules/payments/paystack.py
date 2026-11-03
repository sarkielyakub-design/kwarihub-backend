
import hashlib
import hmac
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional

import httpx

from app.core.config import settings


class PaystackError(Exception):
    pass


class PaystackClient:
    def __init__(self):
        self.base_url = settings.PAYSTACK_BASE_URL.rstrip("/")
        self.secret_key = settings.PAYSTACK_SECRET_KEY

        if not self.secret_key:
            raise RuntimeError(
                "PAYSTACK_SECRET_KEY is not configured."
            )

    @staticmethod
    def to_kobo(amount: Decimal) -> int:
        naira = Decimal(str(amount)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
        return int(naira * 100)

    @property
    def headers(self):
        return {
            "Authorization": f"Bearer {self.secret_key}",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        endpoint: str,
        **kwargs,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{endpoint}"

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.request(
                    method,
                    url,
                    headers=self.headers,
                    **kwargs,
                )
                response.raise_for_status()
                result = response.json()

        except httpx.HTTPStatusError as exc:
            raise PaystackError(
                f"Paystack request failed with HTTP "
                f"{exc.response.status_code}."
            ) from exc

        except httpx.RequestError as exc:
            raise PaystackError(
                "Unable to connect to Paystack."
            ) from exc

        except ValueError as exc:
            raise PaystackError(
                "Paystack returned an invalid response."
            ) from exc

        if not isinstance(result, dict) or not result.get("status"):
            message = (
                result.get("message", "Paystack request failed.")
                if isinstance(result, dict)
                else "Invalid Paystack response."
            )
            raise PaystackError(message)

        return result

    async def initialize_transaction(
        self,
        *,
        amount: Decimal,
        customer_email: str,
        payment_reference: str,
        redirect_url: str,
        metadata: Optional[dict] = None,
    ) -> dict:
        payload = {
            "email": customer_email,
            "amount": self.to_kobo(amount),
            "currency": "NGN",
            "reference": payment_reference,
            "callback_url": redirect_url,
            "metadata": metadata or {},
        }

        result = await self._request(
            "POST",
            "/transaction/initialize",
            json=payload,
        )

        data = result.get("data") or {}

        if not data.get("authorization_url"):
            raise PaystackError(
                "Paystack did not return an authorization URL."
            )

        if data.get("reference") != payment_reference:
            raise PaystackError(
                "Paystack returned an unexpected payment reference."
            )

        return data

    async def verify_transaction(self, reference: str) -> dict:
        result = await self._request(
            "GET",
            f"/transaction/verify/{reference}",
        )

        data = result.get("data")

        if not isinstance(data, dict):
            raise PaystackError(
                "Paystack returned invalid verification data."
            )

        return data

    def verify_webhook_signature(
        self,
        raw_body: bytes,
        signature: Optional[str],
    ) -> bool:
        if not signature:
            return False

        expected = hmac.new(
            self.secret_key.encode("utf-8"),
            raw_body,
            hashlib.sha512,
        ).hexdigest()

        return hmac.compare_digest(expected, signature)

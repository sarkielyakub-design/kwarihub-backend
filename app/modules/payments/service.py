
"""KWARIHUB - Paystack Payment Service."""

import json
import logging

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from fastapi import HTTPException, status

from app.core.config import settings
from app.modules.orders.models import Order, OrderStatus
from app.modules.payments.models import Payment, PaymentStatus
from app.modules.payments.paystack import (
    PaystackClient,
    PaystackError,
)
from app.modules.payments.repository import PaymentRepository
from app.modules.payments.schemas import (
    InitializePaymentResponse,
    VerifyPaymentResponse,
)

logger = logging.getLogger(__name__)


class PaymentService:
    """
    KWARIHUB Paystack Payment Service.

    Responsibilities:
    - Initialize Paystack transactions.
    - Reuse valid pending checkout sessions.
    - Verify transactions directly with Paystack.
    - Validate amount, currency and reference.
    - Process signed Paystack webhook events.
    - Synchronize payment and order statuses.
    """

    def __init__(
        self,
        paystack: PaystackClient,
        payment_repo: PaymentRepository,
    ):
        self.paystack = paystack
        self.payment_repo = payment_repo

    # ==========================================================
    # HELPERS
    # ==========================================================

    @staticmethod
    def _expected_amount(payment: Payment) -> Decimal:
        return Decimal(str(payment.amount)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _is_expired(payment: Payment) -> bool:
        if not payment.expires_at:
            return False

        expires_at = payment.expires_at

        # Support databases that return naive timestamps.
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        return expires_at <= datetime.now(timezone.utc)

    def _response(
        self,
        payment: Payment,
        order: Order,
        payment_status: str,
    ) -> VerifyPaymentResponse:
        return VerifyPaymentResponse(
            payment_uuid=str(payment.uuid),
            order_uuid=str(order.uuid),
            order_number=order.order_number,
            payment_reference=payment.reference,
            transaction_reference=payment.transaction_reference,
            amount=Decimal(str(payment.amount)),
            currency=payment.currency,
            payment_status=payment_status,
            payment_method=payment.payment_method,
            order_status=order.status.value,
        )

    def _validate_provider_transaction(
        self,
        payment: Payment,
        result: dict,
    ) -> str:
        """
        Validate Paystack transaction identity and amount.

        Returns the normalized Paystack transaction status.
        """

        provider_reference = result.get("reference")

        provider_status = str(
            result.get("status", "")
        ).lower()

        provider_currency = str(
            result.get("currency", "")
        ).upper()

        if provider_reference != payment.reference:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Paystack transaction reference mismatch.",
            )

        if provider_currency != payment.currency.upper():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Payment currency does not match the order.",
            )

        provider_amount = result.get("amount")

        if provider_amount is None:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Paystack transaction amount is missing.",
            )

        try:
            actual_kobo = int(provider_amount)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Paystack returned an invalid transaction amount.",
            ) from exc

        expected_kobo = self.paystack.to_kobo(
            self._expected_amount(payment)
        )

        if actual_kobo != expected_kobo:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Verified payment amount does not match the order.",
            )

        return provider_status

    async def _get_verified_provider_result(
        self,
        payment: Payment,
    ) -> dict:
        try:
            return await self.paystack.verify_transaction(
                payment.reference
            )
        except PaystackError as exc:
            logger.exception(
                "Paystack verification failed for %s",
                payment.reference,
            )

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to verify payment with Paystack.",
            ) from exc

    async def _apply_provider_result(
        self,
        payment: Payment,
        order: Order,
        result: dict,
    ) -> str:
        """
        Apply a verified Paystack result to local records.

        This method does not commit. The calling operation
        controls the database transaction.
        """

        provider_status = self._validate_provider_transaction(
            payment,
            result,
        )

        if provider_status == "success":
            payment.status = PaymentStatus.SUCCESS
            payment.payment_method = result.get("channel")
            payment.transaction_reference = result.get("reference")
            payment.paid_at = self._now()

            order.status = OrderStatus.PAID

            await self.payment_repo.update(payment)

            return "PAID"

        if provider_status in ("failed", "abandoned"):
            payment.status = PaymentStatus.FAILED

        elif self._is_expired(payment):
            payment.status = PaymentStatus.EXPIRED

        await self.payment_repo.update(payment)

        return payment.status.value

    # ==========================================================
    # INITIALIZE PAYMENT
    # ==========================================================

    async def initialize(
        self,
        *,
        order: Order,
        customer_name: str,
        customer_email: str,
        redirect_url: str,
    ) -> InitializePaymentResponse:

        if not order:
            raise HTTPException(
                status_code=404,
                detail="Order not found.",
            )

        if order.total is None:
            raise HTTPException(
                status_code=400,
                detail="Order total is missing.",
            )

        order_amount = Decimal(
            str(order.total)
        ).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )

        if order_amount <= Decimal("0.00"):
            raise HTTPException(
                status_code=400,
                detail="Order amount must be greater than zero.",
            )

        existing_payment = await self.payment_repo.get_by_order_id(
            order.id
        )

        if existing_payment:

            if existing_payment.status == PaymentStatus.SUCCESS:
                raise HTTPException(
                    status_code=409,
                    detail="This order has already been paid.",
                )

            if existing_payment.provider != "PAYSTACK":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This order has an existing payment "
                        "with another provider."
                    ),
                )

            if existing_payment.status == PaymentStatus.PENDING:
                if self._is_expired(existing_payment):
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "The previous payment session has expired. "
                            "A new payment attempt requires a new order "
                            "or an explicitly supported payment-attempt flow."
                        ),
                    )

                if existing_payment.checkout_url:
                    return InitializePaymentResponse(
                        payment_reference=existing_payment.reference,
                        checkout_url=existing_payment.checkout_url,
                        transaction_reference=(
                            existing_payment.transaction_reference or ""
                        ),
                        amount=Decimal(
                            str(existing_payment.amount)
                        ),
                        currency=existing_payment.currency,
                    )

            if existing_payment.status in (
                PaymentStatus.FAILED,
                PaymentStatus.EXPIRED,
                PaymentStatus.CANCELLED,
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This order already has a failed or expired "
                        "payment attempt. Create a new order to retry "
                        "payment safely."
                    ),
                )

        payment_reference = (
            f"KWH-{uuid4().hex[:16].upper()}"
        )

        expiry_minutes = settings.PAYMENT_EXPIRY_MINUTES

        expires_at = (
            self._now()
            + timedelta(minutes=expiry_minutes)
        )

        try:
            result = await self.paystack.initialize_transaction(
                amount=order_amount,
                customer_email=customer_email,
                payment_reference=payment_reference,
                redirect_url=redirect_url,
                metadata={
                    "order_uuid": str(order.uuid),
                    "order_number": order.order_number,
                    "customer_name": customer_name,
                },
            )

        except PaystackError as exc:
            logger.exception("Paystack initialization failed")

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to initialize Paystack payment.",
            ) from exc

        checkout_url = result["authorization_url"]
        provider_reference = result["reference"]

        payment = Payment(
            order_id=order.id,
            user_id=order.buyer_id,
            provider="PAYSTACK",
            reference=payment_reference,
            transaction_reference=provider_reference,
            amount=order_amount,
            currency=settings.CURRENCY,
            status=PaymentStatus.PENDING,
            checkout_url=checkout_url,
            expires_at=expires_at,
        )

        await self.payment_repo.create(payment)

        # IMPORTANT:
        # Do not commit here.
        # OrderService owns the checkout database transaction.

        return InitializePaymentResponse(
            payment_reference=payment_reference,
            checkout_url=checkout_url,
            transaction_reference=provider_reference,
            amount=order_amount,
            currency=settings.CURRENCY,
        )

    # ==========================================================
    # VERIFY PAYMENT
    # ==========================================================

    async def verify(
        self,
        payment_reference: str,
    ) -> VerifyPaymentResponse:

        if not payment_reference:
            raise HTTPException(
                status_code=400,
                detail="Payment reference is required.",
            )

        payment = await self.payment_repo.get_by_reference_for_update(
            payment_reference
        )

        if not payment:
            raise HTTPException(
                status_code=404,
                detail="Payment not found.",
            )

        if payment.provider != "PAYSTACK":
            raise HTTPException(
                status_code=409,
                detail="This transaction does not belong to Paystack.",
            )

        order = payment.order

        if not order:
            raise HTTPException(
                status_code=404,
                detail="Associated order was not found.",
            )

        if payment.status == PaymentStatus.SUCCESS:
            await self.payment_repo.commit()
            return self._response(payment, order, "PAID")

        try:
            result = await self._get_verified_provider_result(payment)

            final_status = await self._apply_provider_result(
                payment,
                order,
                result,
            )

            await self.payment_repo.commit()

            return self._response(
                payment,
                order,
                final_status,
            )

        except Exception:
            await self.payment_repo.rollback()
            raise

    # ==========================================================
    # PAYSTACK WEBHOOK
    # ==========================================================

    async def process_paystack_webhook(
        self,
        *,
        payment_reference: str,
        webhook_payload: dict,
    ) -> None:
        """
        Process a Paystack charge.success event.

        The webhook signature is checked in the router.
        This method independently verifies the transaction
        with Paystack before updating the order.
        """

        if not payment_reference:
            return

        payment = await self.payment_repo.get_by_reference_for_update(
            payment_reference
        )

        if not payment:
            logger.warning(
                "Webhook received for unknown payment reference: %s",
                payment_reference,
            )
            await self.payment_repo.commit()
            return

        if payment.provider != "PAYSTACK":
            logger.warning(
                "Ignoring non-Paystack payment webhook: %s",
                payment_reference,
            )
            await self.payment_repo.commit()
            return

        if payment.status == PaymentStatus.SUCCESS:
            # Duplicate webhook: payment already confirmed.
            await self.payment_repo.commit()
            return

        order = payment.order

        if not order:
            raise HTTPException(
                status_code=404,
                detail="Associated order was not found.",
            )

        try:
            result = await self._get_verified_provider_result(payment)

            provider_status = self._validate_provider_transaction(
                payment,
                result,
            )

            if provider_status != "success":
                logger.warning(
                    "Webhook transaction is not successful: %s",
                    payment_reference,
                )
                await self.payment_repo.commit()
                return

            final_status = await self._apply_provider_result(
                payment,
                order,
                result,
            )

            if final_status != "PAID":
                await self.payment_repo.commit()
                return

            payment.webhook_payload = json.dumps(
                webhook_payload,
                default=str,
            )

            await self.payment_repo.update(payment)

            # Commit payment and order status together.
            await self.payment_repo.commit()

            logger.info(
                "Paystack payment confirmed: %s",
                payment_reference,
            )

        except Exception:
            await self.payment_repo.rollback()
            raise

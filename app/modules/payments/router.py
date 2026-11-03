
"""KWARIHUB - payments - router.py"""

import json
import logging

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.modules.auth.dependencies import get_current_user
from app.modules.payments.paystack import PaystackClient
from app.modules.payments.repository import PaymentRepository
from app.modules.payments.schemas import VerifyPaymentResponse
from app.modules.payments.service import PaymentService
from app.modules.users.models import User

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/payments",
    tags=["Payments"],
)


def get_payment_service(
    db: AsyncSession = Depends(get_db),
) -> PaymentService:
    return PaymentService(
        paystack=PaystackClient(),
        payment_repo=PaymentRepository(db),
    )


@router.get(
    "/verify/{payment_reference}",
    response_model=VerifyPaymentResponse,
)
async def verify_payment(
    payment_reference: str,
    current_user: User = Depends(get_current_user),
    service: PaymentService = Depends(get_payment_service),
):
    payment = await service.payment_repo.get_by_reference(
        payment_reference
    )

    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found.",
        )

    if payment.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to verify this payment.",
        )

    return await service.verify(payment_reference)


@router.post("/webhook/paystack")
async def paystack_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Public Paystack webhook.

    Paystack authenticates this request using its
    x-paystack-signature header.

    Payment confirmation must also be independently
    verified against Paystack before updating the order.
    """

    raw_body = await request.body()

    signature = request.headers.get("x-paystack-signature")

    if not signature:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Paystack signature.",
        )

    paystack = PaystackClient()

    if not paystack.verify_webhook_signature(
        raw_body,
        signature,
    ):
        logger.warning("Rejected Paystack webhook: invalid signature.")

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Paystack signature.",
        )

    try:
        event = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook JSON.",
        )

    if event.get("event") != "charge.success":
        return {"status": "received"}

    data = event.get("data") or {}
    payment_reference = data.get("reference")

    if not payment_reference:
        return {"status": "received"}

    service = PaymentService(
        paystack=paystack,
        payment_repo=PaymentRepository(db),
    )

    try:
        await service.process_paystack_webhook(
            payment_reference=payment_reference,
            webhook_payload=event,
        )
    except Exception:
        await db.rollback()
        logger.exception(
            "Paystack webhook processing failed for reference %s",
            payment_reference,
        )
        # Return an error so Paystack can retry processing.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Webhook processing failed.",
        )

    return {"status": "received"}

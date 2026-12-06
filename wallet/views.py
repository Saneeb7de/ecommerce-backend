from decimal import Decimal

from django.db import models, transaction
from django.utils import timezone
import razorpay
from rest_framework.views import APIView
from rest_framework import status
from rest_framework.response import Response
from django.conf import settings
from rest_framework.throttling import ScopedRateThrottle

from notifications.utils import send_dynamic_email
from .models import Wallet, WalletTransaction
from users.pagination import StandardResultsSetPagination
from users.permissions import IsAdmin, IsCustomer
from wallet.serializers import AdminWalletTransactionSerializer, WalletBalanceSerializer, WalletTopUpCreateOrderSerializer, WalletTopUpVerifySerializer, WalletTransactionSerializer
from orders.utils import MAX_PG_BIGINT, razorpay_client



class WalletBalanceView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        wallet, _ = Wallet.objects.get_or_create(user=request.user)
        serializer = WalletBalanceSerializer(wallet)
        return Response(
            {
                "success": True,
                "data": {
                    **serializer.data,
                    "currency": "INR"
                }
            },
            status=status.HTTP_200_OK
        )

class WalletTransactionListView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        wallet, _ = Wallet.objects.get_or_create(user=request.user)
        queryset = wallet.transactions.all().order_by('-created_at')

        transaction_type = request.query_params.get('type')
        if transaction_type:
            queryset = queryset.filter(transaction_type=transaction_type.upper())
        source = request.query_params.get('source')
        if source:
            queryset = queryset.filter(source=source.upper())

        paginator = StandardResultsSetPagination()
        paginated_transactions = paginator.paginate_queryset(queryset, request)
        serializer = WalletTransactionSerializer(paginated_transactions, many=True)
        return paginator.get_paginated_response(serializer.data)


class WalletTopUpCreateOrderView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request):
        serializer = WalletTopUpCreateOrderSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )

        wallet, _ = Wallet.objects.get_or_create(user=request.user)
        if not wallet.is_active:
            return Response(
                {"success": False, "message": "Your wallet is currently inactive and cannot be topped up."},
                status=status.HTTP_400_BAD_REQUEST
            )

        amount = serializer.validated_data['amount']
        receipt = f"WAL-{request.user.id}-{int(timezone.now().timestamp())}"

        try:
            razorpay_order = razorpay_client.order.create({
                "amount": int(amount * 100),
                "currency": "INR",
                "receipt": receipt,
                "notes": {
                    "user_id": str(request.user.id),
                    "user_email": request.user.email,
                    "type": "WALLET_TOPUP"
                }
            })
        except Exception as e:
            return Response(
                {"success": False, "message": f"Failed to create Razorpay top-up order: {str(e)}"},
                status=status.HTTP_502_BAD_GATEWAY
            )

        return Response(
            {
                "success": True,
                "message": "Wallet top-up order created. Proceed with payment on client.",
                "data": {
                    "razorpay_order_id": razorpay_order['id'],
                    "amount": str(amount),
                    "currency": "INR",
                    "razorpay_key": settings.RAZORPAY_KEY_ID,
                }
            },
            status=status.HTTP_200_OK
        )

class WalletTopUpVerifyView(APIView):
    permission_classes = [IsCustomer]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'payment_verify'

    def post(self, request):
        serializer = WalletTopUpVerifySerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )

        razorpay_order_id = serializer.validated_data['razorpay_order_id']
        razorpay_payment_id = serializer.validated_data['razorpay_payment_id']
        razorpay_signature = serializer.validated_data['razorpay_signature']

        try:
            razorpay_client.utility.verify_payment_signature({
                'razorpay_order_id': razorpay_order_id,
                'razorpay_payment_id': razorpay_payment_id,
                'razorpay_signature': razorpay_signature,
            })
        except razorpay.errors.SignatureVerificationError:
            return Response(
                {"success": False, "message": "Payment verification failed. Invalid signature."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            rp_order = razorpay_client.order.fetch(razorpay_order_id)
        except Exception:
            return Response(
                {"success": False, "message": "Could not verify top-up order details with Razorpay. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY
            )
        notes = rp_order.get('notes') or {}
        if notes.get('type') != 'WALLET_TOPUP' or str(notes.get('user_id')) != str(request.user.id):
            return Response(
                {"success": False, "message": "This Razorpay order does not belong to your wallet top-up session."},
                status=status.HTTP_403_FORBIDDEN
            )
        credit_amount = (Decimal(str(rp_order['amount'])) / Decimal('100')).quantize(Decimal('0.01'))

        with transaction.atomic():
            wallet, _ = Wallet.objects.select_for_update().get_or_create(user=request.user)

            # Prevent replay attacks: Reject if this Razorpay Order ID was already credited
            if WalletTransaction.objects.filter(reference_id=razorpay_order_id).exists() or \
               WalletTransaction.objects.filter(description__contains=razorpay_payment_id).exists():
                return Response(
                    {"success": False, "message": "This payment or order has already been credited to your wallet."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            trans = wallet.credit(
                amount=credit_amount,
                source=WalletTransaction.TransactionSource.TOP_UP,
                reference_id=razorpay_order_id,
                description=f"Wallet top-up via Razorpay ({razorpay_payment_id})"
            )

        send_dynamic_email(
            recipient_email=request.user.email,
            template_key='WALLET_TOPUP',
            fallback_file='wallet_topup.html',
            default_subject=f"Wallet Credited: ₹{credit_amount}",
            context_dict={
                'customer_name': getattr(request.user, 'name', None) or request.user.email,
                'amount': str(credit_amount),
                'balance': str(wallet.balance),
                'reference_id': razorpay_payment_id
            }
        )

        return Response(
            {
                "success": True,
                "message": f"Wallet topped up successfully with ₹{credit_amount}.",
                "data": {
                    "balance": str(wallet.balance),
                    "transaction_id": trans.id,
                    "reference_id": razorpay_order_id,
                    "amount_credited": str(credit_amount),
                    "currency": "INR"
                }
            },
            status=status.HTTP_200_OK
        )

class AdminWalletTransactionListView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        queryset = WalletTransaction.objects.select_related('wallet__user').order_by('-created_at')

        user_id = (request.query_params.get('user_id') or '').strip()
        if user_id:
            if not user_id.isdigit() or int(user_id) > MAX_PG_BIGINT:
                return Response(
                    {"success": False, "message": "Invalid user_id parameter."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(wallet__user_id=int(user_id))

        transaction_type = request.query_params.get('type')
        if transaction_type:
            queryset = queryset.filter(transaction_type=transaction_type.upper())

        source  = request.query_params.get('source')
        if source :
            queryset = queryset.filter(source=source.upper())

        search = request.query_params.get('search') or request.query_params.get('q')
        if search:
            search=search.strip()
            queryset = queryset.filter(
                models.Q(reference_id__icontains=search) |
                models.Q(wallet__user__email__icontains=search) |
                models.Q(wallet__user__name__icontains=search) |
                models.Q(description__icontains=search)
            )

        paginator = StandardResultsSetPagination()
        paginated_transactions = paginator.paginate_queryset(queryset, request)
        serializer = AdminWalletTransactionSerializer(paginated_transactions, many=True)
        return paginator.get_paginated_response(serializer.data)

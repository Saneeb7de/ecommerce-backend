import razorpay
from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from django.utils import timezone
from django.db import models
from rest_framework.permissions import IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from decimal import Decimal
from rest_framework.exceptions import ValidationError

from analytics.utils import invalidate_dashboard_cache
from users.permissions import IsAdmin, IsCustomer
from catalog.models import Inventory, InventoryTransaction
from cart.models import Cart
from .models import Order, OrderItem, PaymentTransaction, OrderTrackingMilestone
from wallet.models import Wallet, WalletTransaction
from promotions.models import Coupon, CouponUsage
from .serializers import (
    CheckoutPreviewSerializer, OrderCreateSerializer, OrderDetailSerializer, OrderInvoiceSerializer, OrderListSerializer,
    OrderCancelSerializer, OrderTrackingMilestoneSerializer, RazorpayPaymentVerifySerializer, AdminOrderStatusUpdateSerializer
)
from .services import PricingEngine
from users.pagination import StandardResultsSetPagination
from notifications.utils import send_dynamic_email
from .utils import _order_lookup, razorpay_client

class CheckoutPreviewView(APIView):
    permission_classes = [IsCustomer]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'coupon_apply'

    def post(self, request):
        serializer = CheckoutPreviewSerializer(data=request.data, context={'request': request})
        if not serializer.is_valid():
            return Response({"success": False, "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        cart = Cart.objects.prefetch_related('items__variant__product', 'items__variant__inventory').filter(user=request.user).first()
        if not cart or not cart.items.exists():
            return Response({"success": False, "message": "Your cart is empty."}, status=status.HTTP_400_BAD_REQUEST)

        coupon_code = serializer.validated_data.get('coupon_code', None)
        cart_item_ids = serializer.validated_data.get('cart_item_ids', None)
        try:
            pricing = PricingEngine.calculate_cart_totals(cart, coupon_code=coupon_code, user=request.user, cart_item_ids=cart_item_ids)
        except Exception as e:
          detail = getattr(e, 'detail', str(e))
          msg = detail[0] if isinstance(detail, list) and detail else str(detail)
          return Response({"success": False, "message": str(msg)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                "success": True,
                "data": pricing
            },
            status=status.HTTP_200_OK
        )


class OrderCreateListView(APIView):
    permission_classes = [IsCustomer]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'checkout'

    def get(self, request):
        orders = Order.objects.filter(user=request.user).select_related('user').prefetch_related('items').order_by('-created_at')
        serializer = OrderListSerializer(orders, many=True)
        return Response(
            {
                "success": True,
                "count": orders.count(),
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )

    def post(self, request):
        serializer = OrderCreateSerializer(data=request.data, context={'request': request})
        if not serializer.is_valid():
            return Response({"success": False, "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        address = serializer.validated_data['address_id']
        payment_method = serializer.validated_data['payment_method']
        coupon_code = serializer.validated_data.get('coupon_code', None)
        cart_item_ids = serializer.validated_data.get('cart_item_ids', None)
        cart_pk = serializer.validated_data['cart'].pk

        with transaction.atomic():
            cart = Cart.objects.select_for_update().get(pk=cart_pk)

            try:
                pricing = PricingEngine.calculate_cart_totals(
                    cart, coupon_code=coupon_code, user=request.user, cart_item_ids=cart_item_ids
                )
            except ValidationError as e:
                detail = getattr(e, 'detail', str(e))
                msg = detail[0] if isinstance(detail, list) and detail else str(detail)
                return Response({"success": False, "message": str(msg)}, status=status.HTTP_400_BAD_REQUEST)

            if payment_method == Order.PaymentMethod.COD and not pricing['is_cod_eligible']:
                return Response(
                    {"success": False, "message": f"Cash on Delivery is unavailable for orders exceeding ₹{PricingEngine.COD_MAX_LIMIT}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if payment_method == Order.PaymentMethod.RAZORPAY and Decimal('0.00') < pricing['grand_total'] < Decimal('1.00'):
                return Response(
                    {"success": False, "message": "Razorpay requires minimum payable amount of ₹1.00."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            
            variant_ids = sorted([item['variant_id'] for item in pricing['items']])
            locked_inventories = {
                inv.variant_id: inv for inv in Inventory.objects.select_for_update().filter(variant_id__in=variant_ids).order_by('variant_id')
            }

            #  re-verify available stock under pessimistic lock
            for item in pricing['items']:
                inv = locked_inventories.get(item['variant_id'])
                if not inv or inv.available_quantity < item['quantity']:
                    return Response(
                        {"success": False, "message": f"Item '{item['sku']}' just sold out. Please review your cart."},
                        status=status.HTTP_400_BAD_REQUEST
                    )

            is_zero_total = (pricing['grand_total'] == Decimal('0.00'))

            wallet_to_debit = None
            if payment_method == Order.PaymentMethod.WALLET and not is_zero_total:
                wallet_to_debit = Wallet.objects.select_for_update().get(user=request.user)
                if not wallet_to_debit.is_active:
                    return Response(
                        {"success": False, "message": "Your wallet is currently inactive."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if wallet_to_debit.balance < pricing['grand_total']:
                    return Response(
                        {
                            "success": False,
                            "message": f"Insufficient wallet balance. Available: ₹{wallet_to_debit.balance}, Required: ₹{pricing['grand_total']}."
                        },
                        status=status.HTTP_400_BAD_REQUEST
                    )

            address_snapshot = {
                "recipient_name": address.recipient_name,
                "phone_number": address.phone_number,
                "street_address": address.street_address,
                "apartment_suite": address.apartment_suite or "",
                "city": address.city,
                "state": address.state,
                "postal_code": address.postal_code,
                "country": address.country,
            }

            coupon_code = serializer.validated_data.get('coupon_code', None)
            coupon_obj = None
            if coupon_code and coupon_code.strip():
                coupon_obj = Coupon.objects.select_for_update().filter(code__iexact=coupon_code.strip(), is_active=True).first()
                if not coupon_obj:
                    return Response({"success": False, "message": f"Invalid or expired coupon code '{coupon_code}'."}, status=status.HTTP_400_BAD_REQUEST)
                is_valid, coupon_err = coupon_obj.is_valid_for_cart(request.user, pricing['subtotal'])
                if not is_valid:
                    return Response({"success": False, "message": coupon_err}, status=status.HTTP_400_BAD_REQUEST)

            is_settled_immediately = is_zero_total or (payment_method == Order.PaymentMethod.WALLET)
            initial_status = Order.OrderStatus.CONFIRMED if is_settled_immediately else Order.OrderStatus.PENDING
            initial_payment_status = Order.PaymentStatus.COMPLETED if is_settled_immediately else Order.PaymentStatus.PENDING 

            order = Order.objects.create(
                user=request.user,
                shipping_address_snapshot=address_snapshot,
                payment_method=payment_method,
                coupon=coupon_obj,
                subtotal=pricing['subtotal'],
                discount_amount=pricing['discount_amount'],
                shipping_fee=pricing['shipping_fee'],
                tax_amount=pricing['tax_amount'],
                grand_total=pricing['grand_total'],
                status=initial_status,
                payment_status=initial_payment_status,
            )

            ordered_item_ids = [item['item_id'] for item in pricing['items']]
            cart.items.filter(id__in=ordered_item_ids).delete()

            # Deduct inventory & create line items
            for item in pricing['items']:
                inv = locked_inventories[item['variant_id']]

                OrderItem.objects.create(
                    order=order,
                    variant_id=item['variant_id'],
                    product_name_snapshot=item['product_name'],
                    variant_name_snapshot=item['variant_name'],
                    sku_snapshot=item['sku'],
                    primary_image_snapshot=item['primary_image'],
                    unit_price=item['unit_price'],
                    quantity=item['quantity'],
                    line_total=item['line_total'],
                )

                inv.quantity -= item['quantity']
                inv.save(update_fields=['quantity', 'updated_at'])

                InventoryTransaction.objects.create(
                    inventory=inv,
                    transaction_type=InventoryTransaction.TransactionType.ORDER_RESERVED,
                    quantity=-item['quantity'],
                    balance_after=inv.quantity,
                    reference_id=order.order_number,
                    description=f"Stock reserver for order {order.order_number}",
                )

            # Mark coupon as used
            if coupon_obj:
                CouponUsage.objects.create(user=request.user, coupon=coupon_obj, order=order, discount_applied=pricing['discount_amount'])
                Coupon.objects.filter(id=coupon_obj.id).update(times_used=models.F('times_used') + 1)


            # ordered_item_ids = [item['item_id'] for item in pricing['items']]
            # cart.items.filter(id__in=ordered_item_ids).delete()

            if payment_method == Order.PaymentMethod.WALLET and not is_zero_total:
                wallet_to_debit.debit(
                    amount=pricing['grand_total'],
                    source=WalletTransaction.TransactionSource.ORDER_PAYMENT,
                    reference_id=order.order_number,
                    description=f"Payment for order {order.order_number}"
                )
                PaymentTransaction.objects.create(
                    order=order,
                    payment_method=Order.PaymentMethod.WALLET,
                    amount=pricing['grand_total'],
                    status=PaymentTransaction.TransactionStatus.SUCCESS
                )

                OrderTrackingMilestone.objects.create(
                    order=order,
                    status=Order.OrderStatus.CONFIRMED,
                    notes="Payment confirmed via Wallet."
                )
            elif is_zero_total:
                OrderTrackingMilestone.objects.create(
                    order=order,
                    status=Order.OrderStatus.CONFIRMED,
                    notes="Order confirmed (100% discount applied)."
                )
            else:
                OrderTrackingMilestone.objects.create(
                    order=order,
                    status=Order.OrderStatus.PENDING,
                    notes="Order placed successfully."
                )

        if is_zero_total or payment_method in [Order.PaymentMethod.COD, Order.PaymentMethod.WALLET]:
            send_dynamic_email(
                recipient_email=order.user.email,
                template_key='ORDER_CONFIRMATION',
                fallback_file='order_confirmation.html',
                default_subject=f"Order Confirmed: #{order.order_number}",
                context_dict={
                    'order': order,
                    'customer_name': getattr(order.user, 'name', None) or order.user.email,
                    'items': order.items.all(),
                    'shipping_address': order.shipping_address_snapshot or {}
                }
            )
            msg = "Order placed and paid via Wallet" if payment_method == Order.PaymentMethod.WALLET else "Order placed successfully."
            return Response(
                {"success": True, "message": msg, "data": {"id": order.id, "order_number": order.order_number}},
                status=status.HTTP_201_CREATED
            )

        elif payment_method == Order.PaymentMethod.RAZORPAY:
            try:
                razorpay_order = razorpay_client.order.create({
                    "amount": int(pricing['grand_total'] * 100),
                    "currency": "INR",
                    "receipt": order.order_number,
                    "payment_capture": 1
                })
            except Exception as e:
                return Response(
                    {
                        "success": False,
                        "message": f"Order created, but Razorpay payment session failed: {str(e)}. Please retry payment.",
                        "data": {"id": order.id, "order_number": order.order_number},
                    },
                    status=status.HTTP_502_BAD_GATEWAY,
                )
            PaymentTransaction.objects.create(
                order=order,
                payment_method=Order.PaymentMethod.RAZORPAY,
                razorpay_order_id=razorpay_order['id'],
                amount=pricing['grand_total'],
                status=PaymentTransaction.TransactionStatus.INITIATED,
            )

            return Response(
                {
                    "success": True,
                    "message": "Razorpay order created. Complete payment on the client.",
                    "data": {
                        "id": order.id,
                        "order_number": order.order_number,
                        "razorpay_order_id": razorpay_order['id'],
                        "amount": pricing['grand_total'],
                        "currency": "INR",
                        "razorpay_key": settings.RAZORPAY_KEY_ID,
                    }
                },
                status=status.HTTP_201_CREATED
            )

class OrderDetailView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request, identifier):
        queryset = Order.objects.filter(user=request.user).select_related('user').prefetch_related('items', 'milestones', 'payments')

        # Dual lookup- numeric ID or order_number
        if str(identifier).isdigit():
            order = get_object_or_404(queryset, **_order_lookup(identifier))
        else:
            order = get_object_or_404(queryset, order_number=identifier)

        serializer = OrderDetailSerializer(order)
        return Response(
            {
                "success": True,
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )

class OrderCancelView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request, identifier):
        serializer = OrderCancelSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {
                    "success": False,
                    "error": serializer.errors
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        queryset = Order.objects.filter(user=request.user)
        if str(identifier).isdigit():
            order = get_object_or_404(queryset, **_order_lookup(identifier))
        else:
            order = get_object_or_404(queryset, order_number=identifier)

        if not order.is_cancellable:
            return Response(
                {
                    "success": False,
                    "message": f"Order cannot be cancelled in its current state '{order.status}'. Cancellations are only permitted before shipment."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        reason = serializer.validated_data.get('reason', '')

        with transaction.atomic():
            lookup = _order_lookup(identifier)

            try:
                order = Order.objects.select_for_update().get(user=request.user, **lookup)
            except Order.DoesNotExist:
                return Response({"success": False, "message": "Order not found."}, status=status.HTTP_404_NOT_FOUND)

            if not order.is_cancellable:
                return Response(
                    {
                        "success": False,
                        "message": f"Order cannot be cancelled in its current state '{order.status}'. Cancellations are only permitted before shipment."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            order.status = Order.OrderStatus.CANCELLED
            order.cancellation_reason = reason
            order.cancelled_at = timezone.now()

            refund_issued = False
            if order.payment_status == Order.PaymentStatus.COMPLETED:
                if order.grand_total > Decimal('0.00'):
                    wallet, _ = Wallet.objects.select_for_update().get_or_create(user=request.user)
                    wallet.credit(
                        amount=order.grand_total,
                        source=WalletTransaction.TransactionSource.ORDER_REFUND,
                        reference_id=order.order_number,
                        description=f"Automated refund for cancelled order {order.order_number}"
                    )
                    refund_issued = True
                order.payment_status = Order.PaymentStatus.REFUNDED

            elif order.payment_status == Order.PaymentStatus.PENDING:
                order.payment_status = Order.PaymentStatus.FAILED

            order.save(update_fields=['status', 'cancellation_reason', 'cancelled_at', 'payment_status', 'updated_at'])

            line_items = order.items.select_related('variant__inventory').all()
            for item in line_items:
                if item.variant and hasattr(item.variant, 'inventory'):
                    inv = Inventory.objects.select_for_update().get(id=item.variant.inventory.id)
                    inv.quantity += item.quantity
                    inv.save(update_fields=['quantity', 'updated_at'])

                    InventoryTransaction.objects.create(
                        inventory=inv,
                        transaction_type=InventoryTransaction.TransactionType.ORDER_CANCELLED,
                        quantity=item.quantity,
                        balance_after=inv.quantity,
                        reference_id=order.order_number,
                        description=f"Stock restored: Order {order.order_number} cancelled"
                    )

                    # release_redis_stock(sku=item.sku_snapshot, quantity=item.quantity)

            if order.coupon:
                CouponUsage.objects.filter(order=order, user=order.user).delete()
                Coupon.objects.filter(id=order.coupon_id, times_used__gt=0).update(times_used=models.F('times_used') - 1)

            OrderTrackingMilestone.objects.create(
                order=order,
                status=Order.OrderStatus.CANCELLED,
                notes=f"Order cancelled by customer. Reason: {reason or 'Not specified'}"
            )

            invalidate_dashboard_cache()

        send_dynamic_email(
            recipient_email=order.user.email,
            template_key='ORDER_CANCELLED',
            fallback_file='order_status_update.html',
            default_subject=f"Order Cancelled: #{order.order_number}",
            context_dict={
                'order': order,
                'customer_name': getattr(order.user, 'name', None) or order.user.email,
                'headline': 'Order Cancelled'
            }
        )

        return Response(
            {
                "success": True,
                "message": "Order cancelled successfully.",
                "data": {
                    "order_number": order.order_number,
                    "status": order.status,
                    "refund_issued": refund_issued,
                    "refund_amount": str(order.grand_total) if refund_issued else "0.00"
                }
            },
            status=status.HTTP_200_OK
        )


class OrderTrackingView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request, identifier):
        queryset = Order.objects.filter(user=request.user).prefetch_related('milestones')
        if str(identifier).isdigit():
            order = get_object_or_404(queryset, **_order_lookup(identifier))
        else:
            order = get_object_or_404(queryset, order_number=identifier)

        milestones_serializer = OrderTrackingMilestoneSerializer(order.milestones.all(), many=True)
        return Response(
            {
                "success": True,
                "data": {
                    "order_number": order.order_number,
                    "status": order.status,
                    "carrier_name": order.carrier_name,
                    "tracking_number": order.tracking_number,
                    "milestones": milestones_serializer.data,
                }
            },
            status=status.HTTP_200_OK
        )

class RazorpayVerifyPaymentView(APIView):
    permission_classes = [IsCustomer]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'payment_verify'

    def post(self, request, identifier):
        serializer = RazorpayPaymentVerifySerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "error": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )

        razorpay_order_id = serializer.validated_data['razorpay_order_id']
        razorpay_payment_id = serializer.validated_data['razorpay_payment_id']
        razorpay_signature = serializer.validated_data['razorpay_signature']

        id_str = str(identifier).strip()
        is_valid_pk = id_str.isdigit() and int(id_str) <= 9223372036854775807
        lookup = {"id": int(id_str)} if is_valid_pk else {"order_number": id_str}

        with transaction.atomic():
            order = get_object_or_404(
                Order.objects.select_for_update().filter(user=request.user),
                **lookup
            )

            if order.payment_method != Order.PaymentMethod.RAZORPAY:
                return Response(
                    {"success": False, "message": "This order does not use Razorpay payment."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if order.payment_status == Order.PaymentStatus.COMPLETED:
                return Response(
                    {"success": False, "message": "Payment already verified for this order."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if order.status != Order.OrderStatus.PENDING:
                return Response(
                    {"success": False, "message": f"Cannot verify payment for order in '{order.status}' status."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            pending_txn = PaymentTransaction.objects.select_for_update().filter(
                order=order,
                razorpay_order_id=razorpay_order_id,
                status=PaymentTransaction.TransactionStatus.INITIATED,
            ).first()
            if not pending_txn:
                return Response(
                    {"success": False, "message": "Razorpay order ID does not match an active payment session for this order."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            try:
                razorpay_client.utility.verify_payment_signature({
                    'razorpay_order_id': razorpay_order_id,
                    'razorpay_payment_id': razorpay_payment_id,
                    'razorpay_signature': razorpay_signature,
                })
            except razorpay.errors.SignatureVerificationError:
                if not PaymentTransaction.objects.filter(razorpay_payment_id=razorpay_payment_id).exists():
                    PaymentTransaction.objects.create(
                        order=order,
                        payment_method=Order.PaymentMethod.RAZORPAY,
                        razorpay_order_id=razorpay_order_id,
                        razorpay_payment_id=razorpay_payment_id,
                        razorpay_signature=razorpay_signature,
                        amount=order.grand_total,
                        status=PaymentTransaction.TransactionStatus.FAILED,
                    )
                return Response(
                    {"success": False, "message": "Payment verification failed. Invalid signature."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            order.payment_status = Order.PaymentStatus.COMPLETED
            order.status = Order.OrderStatus.CONFIRMED
            order.save(update_fields=['payment_status', 'status', 'updated_at'])

            pending_txn.razorpay_payment_id = razorpay_payment_id
            pending_txn.razorpay_signature = razorpay_signature
            pending_txn.status = PaymentTransaction.TransactionStatus.SUCCESS
            pending_txn.save(update_fields=['razorpay_payment_id', 'razorpay_signature', 'status', 'updated_at'])

            OrderTrackingMilestone.objects.create(
                order=order,
                status=Order.OrderStatus.CONFIRMED,
                notes="Payment confirmed via Razorpay."
            )

            invalidate_dashboard_cache()

            transaction.on_commit(lambda: send_dynamic_email(
                recipient_email=order.user.email,
                template_key='ORDER_CONFIRMATION',
                fallback_file='order_confirmation.html',
                default_subject=f"Order Confirmed: #{order.order_number}",
                context_dict={
                    'order': order,
                    'customer_name': getattr(order.user, 'name', None) or order.user.email,
                    'items': list(order.items.all()),
                    'shipping_address': order.shipping_address_snapshot or {}
                }
            ))

            return Response(
                {
                    "success": True,
                    "message": "Payment verified. Order confirmed.",
                    "data": {
                        "order_number": order.order_number,
                        "status": order.status,
                        "payment_status": order.payment_status,
                        "razorpay_payment_id": razorpay_payment_id,
                    }
                },
                status=status.HTTP_200_OK
            )

class RazorpayRetryPaymentView(APIView):
    permission_classes = [IsCustomer]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'payment_verify'
    
    def post(self, request, identifier):
        queryset = Order.objects.filter(user=request.user)
        if str(identifier).isdigit():
            order = get_object_or_404(queryset, **_order_lookup(identifier))
        else:
            order = get_object_or_404(queryset, order_number=identifier)

        if order.payment_method != Order.PaymentMethod.RAZORPAY:
            return Response(
                {"success": False, "message": "Retry is only applicable for Razorpay payment orders."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if order.payment_status != Order.PaymentStatus.PENDING:
            return Response(
                {"success": False, "message": f"Cannot retry payment. Current payment status is '{order.payment_status}'."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if order.status not in [Order.OrderStatus.PENDING]:
            return Response(
                {
                    "success": False,
                    "message": f"Order is not in a retryable state. Current status: '{order.status}'."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        if order.grand_total < Decimal('1.00'):
            return Response(
                {"success": False, "message": "Razorpay retry is unavailable for amounts under ₹1.00."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            razorpay_order = razorpay_client.order.create({
                "amount": int(order.grand_total * 100),  # paise
                "currency": "INR",
                "receipt": order.order_number,
                "payment_capture": 1
            })
        except Exception as e:
            return Response(
                {"success": False, "message": f"Failed to create Razorpay retry order: {str(e)}"},
                status=status.HTTP_502_BAD_GATEWAY
            )

        with transaction.atomic():
            if str(identifier).isdigit():
                order = get_object_or_404(
                    Order.objects.select_for_update().filter(user=request.user),
                    **_order_lookup(identifier)
                )
            else:
                order = get_object_or_404(
                        Order.objects.select_for_update().filter(user=request.user),
                        order_number=identifier
                    )

            if order.payment_status != Order.PaymentStatus.PENDING or order.status != Order.OrderStatus.PENDING:
                return Response(
                    {
                        "success": False,
                        "message": "Order state changed while initiating payment retry."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            PaymentTransaction.objects.filter(
                order=order,status=PaymentTransaction.TransactionStatus.INITIATED
            ).update(
                status=PaymentTransaction.TransactionStatus.FAILED,
                updated_at=timezone.now()
            )

            PaymentTransaction.objects.create(
                order=order,
                payment_method=Order.PaymentMethod.RAZORPAY,
                razorpay_order_id=razorpay_order['id'],
                amount=order.grand_total,
                status=PaymentTransaction.TransactionStatus.INITIATED,
            )

        return Response(
            {
                "success": True,
                "message": "New payment session created. Proceed with payment.",
                "data": {
                    "order_number": order.order_number,
                    "razorpay_order_id": razorpay_order['id'],
                    "amount": order.grand_total,
                    "currency": "INR",
                    "razorpay_key": settings.RAZORPAY_KEY_ID,
                }
            },
            status=status.HTTP_200_OK
        )
    
class AdminOrderListView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        queryset = Order.objects.select_related('user').prefetch_related('items').order_by('-created_at')

        status_filter = request.query_params.get('status', None)
        if status_filter:
            status_filter_upper = status_filter.upper()
            valid_statuses = [s[0] for s in Order.OrderStatus.choices]
            if status_filter_upper not in valid_statuses:
                return Response(
                    {
                        "success": False,
                        "message": f"Invalid status '{status_filter}'. Valid values: {valid_statuses}"
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            queryset = queryset.filter(status=status_filter_upper)

        payment_method_filter = request.query_params.get('payment_method', None)
        if payment_method_filter:
            queryset = queryset.filter(payment_method=payment_method_filter.upper())

        max_pg_bigint = 9223372036854775807
        order_id_param = (request.query_params.get('order_id') or '').strip()
        if order_id_param:
            if order_id_param.isdigit() and int(order_id_param) <= max_pg_bigint:
                queryset = queryset.filter(id=int(order_id_param))
            else:
                queryset = queryset.filter(order_number__icontains=order_id_param)
        search_query = (request.query_params.get('search') or request.query_params.get('q') or '').strip()
        if search_query:
            q_filter = (
                models.Q(order_number__icontains=search_query) |
                models.Q(user__email__icontains=search_query) |
                models.Q(user__name__icontains=search_query) |
                models.Q(tracking_number__icontains=search_query)
            )
            if search_query.isdigit() and int(search_query) <= max_pg_bigint:
                q_filter |= models.Q(id=int(search_query))
            queryset = queryset.filter(q_filter)

        paginator = StandardResultsSetPagination()
        paginated_orders = paginator.paginate_queryset(queryset, request)
        serializer = OrderListSerializer(paginated_orders, many=True)
        return paginator.get_paginated_response(serializer.data)

class AdminOrderDetailView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request, pk):
        order = get_object_or_404(Order.objects.select_related('user').prefetch_related('items', 'milestones', 'payments', 'return_request'), id=pk)
        serializer = OrderDetailSerializer(order)
        return Response(
            {
                "success": True,
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )

class AdminOrderStatusUpdateView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request, pk):
        serializer = AdminOrderStatusUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )
        new_status = serializer.validated_data['status']
        tracking_number = serializer.validated_data.get('tracking_number', None)
        carrier_name = serializer.validated_data.get('carrier_name', None)
        notes = serializer.validated_data.get('notes', '')
        with transaction.atomic():
            order = get_object_or_404(
                Order.objects.select_for_update().select_related('user'),
                id=pk
            )
            if order.status == Order.OrderStatus.RETURN_REQUESTED or new_status == Order.OrderStatus.RETURN_REQUESTED:
                return Response(
                    {
                        "success": False,
                        "message": "Return status transitions must go through the Return Request & Moderation flow."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
            if not order.can_transition_to(new_status):
                return Response(
                    {
                        "success": False,
                        "message": f"Cannot transition order from '{order.status}' to '{new_status}'.",
                        "current_status": order.status,
                        "requested_status": new_status
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
            if new_status == Order.OrderStatus.CONFIRMED and order.payment_method == Order.PaymentMethod.RAZORPAY and order.payment_status != Order.PaymentStatus.COMPLETED:
                return Response(
                    {
                        "success": False,
                        "message": "Cannot confirm an unpaid Razorpay order. Customer must complete payment first."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
            updated_fields = ['status', 'updated_at']
            order.status = new_status
            if new_status == Order.OrderStatus.SHIPPED:
                if not carrier_name or not tracking_number:
                    return Response(
                        {
                            "success": False,
                            "message": "carrier_name and tracking_number are required when marking an order as SHIPPED."
                        },
                        status=status.HTTP_400_BAD_REQUEST
                    )
                order.carrier_name = carrier_name
                order.tracking_number = tracking_number
                updated_fields.extend(['carrier_name', 'tracking_number'])
            order.save(update_fields=updated_fields)
            if new_status == Order.OrderStatus.DELIVERED:
                for item in order.items.select_related('variant__inventory').all():
                    if item.variant and hasattr(item.variant, 'inventory'):
                        inv = item.variant.inventory
                        InventoryTransaction.objects.create(
                            inventory=inv,
                            transaction_type=InventoryTransaction.TransactionType.ORDER_FULFILLED,
                            quantity=0,
                            balance_after=inv.quantity,
                            reference_id=order.order_number,
                            description=f"Order {order.order_number} delivered to customer."
                        )
            if new_status == Order.OrderStatus.DELIVERED and order.payment_method == Order.PaymentMethod.COD:
                order.payment_status = Order.PaymentStatus.COMPLETED
                order.save(update_fields=['payment_status'])
                PaymentTransaction.objects.create(
                    order=order,
                    payment_method=Order.PaymentMethod.COD,
                    amount=order.grand_total,
                    status=PaymentTransaction.TransactionStatus.SUCCESS
                )
            if new_status == Order.OrderStatus.CANCELLED:
                if order.payment_status == Order.PaymentStatus.COMPLETED:
                    if order.grand_total > Decimal('0.00'):
                        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=order.user)
                        wallet.credit(
                            amount=order.grand_total,
                            source=WalletTransaction.TransactionSource.ORDER_REFUND,
                            reference_id=order.order_number,
                            description=f"Automated refund for order {order.order_number} cancelled by admin"
                        )
                    order.payment_status = Order.PaymentStatus.REFUNDED

                elif order.payment_status == Order.PaymentStatus.PENDING:
                    order.payment_status = Order.PaymentStatus.FAILED
                order.cancellation_reason = notes or "Cancelled by administrator"
                order.cancelled_at = timezone.now()
                order.save(update_fields=['payment_status', 'cancellation_reason', 'cancelled_at'])
                for item in order.items.select_related('variant__inventory').all():
                    if item.variant and hasattr(item.variant, 'inventory'):
                        inv = Inventory.objects.select_for_update().get(id=item.variant.inventory.id)
                        inv.quantity += item.quantity
                        inv.save(update_fields=['quantity', 'updated_at'])
                        InventoryTransaction.objects.create(
                            inventory=inv,
                            transaction_type=InventoryTransaction.TransactionType.ORDER_CANCELLED,
                            quantity=item.quantity,
                            balance_after=inv.quantity,
                            reference_id=order.order_number,
                            description=f"Stock restored: Order {order.order_number} cancelled by admin"
                        )
                        # release_redis_stock(sku=item.sku_snapshot, quantity=item.quantity)
                if order.coupon_id:
                    CouponUsage.objects.filter(order=order, user=order.user).delete()
                    Coupon.objects.filter(id=order.coupon_id, times_used__gt=0).update(times_used=models.F('times_used') - 1)
            milestone_notes = notes or f"Order status updated to {new_status} by admin."
            OrderTrackingMilestone.objects.create(
                order=order,
                status=new_status,
                notes=milestone_notes[:100]
            )
            email_payloads = {
                Order.OrderStatus.SHIPPED: ('ORDER_SHIPPED', f"Your Order #{order.order_number} has been Shipped!", 'Order Shipped!'),
                Order.OrderStatus.DELIVERED: ('ORDER_DELIVERED', f"Delivered: Order #{order.order_number}", 'Order Delivered'),
                Order.OrderStatus.CANCELLED: ('ORDER_CANCELLED', f"Order Cancelled: #{order.order_number}", 'Order Cancelled by Store'),
            }
            if new_status in email_payloads:
                tpl_key, subject, headline = email_payloads[new_status]
                customer_email = order.user.email
                customer_name = getattr(order.user, 'name', None) or customer_email
                transaction.on_commit(lambda: send_dynamic_email(
                    recipient_email=customer_email,
                    template_key=tpl_key,
                    fallback_file='order_status_update.html',
                    default_subject=subject,
                    context_dict={
                        'order': order,
                        'customer_name': customer_name,
                        'headline': headline
                    }
                ))
            invalidate_dashboard_cache()
            return Response(
                {
                    "success": True,
                    "message": f"Order status updated to '{new_status}'.",
                    "data": {
                        "order_number": order.order_number,
                        "status": order.status,
                        "carrier_name": order.carrier_name,
                        "tracking_number": order.tracking_number,
                    }
                },
                status=status.HTTP_200_OK
            )

class OrderInvoiceView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'invoice_download'

    def get(self, request, identifier):
        if request.user.role == 'ADMIN':
            queryset = Order.objects.all()
        else:
            queryset = Order.objects.filter(user=request.user)

        queryset = queryset.select_related('user').prefetch_related('items', 'payments')

        if str(identifier).isdigit():
            order = get_object_or_404(queryset, **_order_lookup(identifier))
        else:
            order = get_object_or_404(queryset, order_number=identifier)

        if order.status == Order.OrderStatus.CANCELLED:
            return Response(
                {"success": False, "message": "Tax invoice is not available for cancelled orders."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if order.payment_method == Order.PaymentMethod.RAZORPAY and order.payment_status in [
            Order.PaymentStatus.PENDING,
            Order.PaymentStatus.FAILED,
        ]:
            return Response(
                {"success": False, "message": "Tax invoice will be available after payment is completed."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        serializer = OrderInvoiceSerializer(order)
        return Response(
            {
                "success": True, "data": serializer.data
            },
            status=status.HTTP_200_OK
        )
from decimal import Decimal

from django.db import models, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from django.shortcuts import get_object_or_404

from analytics.utils import invalidate_dashboard_cache
from catalog.models import Inventory, InventoryTransaction
from catalog.utils import release_redis_stock
from notifications.utils import send_dynamic_email
from orders.models import Order, OrderTrackingMilestone
from .models import ReturnRequest
from wallet.models import Wallet, WalletTransaction
from promotions.models import Coupon, CouponUsage
from orders.utils import _order_lookup
from returns.serializers import AdminReturnModerateSerializer, AdminReturnRequestDetailSerializer, AdminReturnRequestListSerializer, ReturnRequestCreateSerializer, ReturnRequestSerializer
from users.pagination import StandardResultsSetPagination
from users.permissions import IsAdmin, IsCustomer

class AdminReturnModerateView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request, pk):
        serializer = AdminReturnModerateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )

        new_status = serializer.validated_data['status']
        admin_notes = serializer.validated_data.get('admin_notes', '')
        admin_restock_override = serializer.validated_data.get('restock', None)

        with transaction.atomic():
            return_request = get_object_or_404(
                ReturnRequest.objects.select_for_update().select_related('user'),
                id=pk
            )

            if return_request.status != ReturnRequest.ReturnStatus.PENDING:
                return Response(
                    {
                        "success": False,
                        "message": f"This return request has already been '{return_request.status}'. Cannot moderate again."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            order = Order.objects.select_for_update().select_related('user').get(pk=return_request.order_id)

            return_request.status = new_status
            return_request.admin_notes = admin_notes
            return_request.reviewed_at = timezone.now()
            return_request.save(update_fields=['status', 'admin_notes', 'reviewed_at'])

            items_restocked = False

            if new_status == ReturnRequest.ReturnStatus.APPROVED:

                is_replacement = return_request.return_type == ReturnRequest.ReturnType.REPLACEMENT
                unsellable_reasons = [
                    ReturnRequest.ReturnReason.DAMAGED,
                    ReturnRequest.ReturnReason.DEFECTIVE,
                    ReturnRequest.ReturnReason.WRONG_ITEM,
                ]

                if admin_restock_override is not None:
                    should_restock = admin_restock_override
                else:
                    should_restock = return_request.reason_type not in unsellable_reasons

                order_items = list(order.items.select_related('variant__inventory').order_by('variant_id'))
                locked_inventories = {}
                needed_by_inv = {}
                for item in order_items:
                    if item.variant and hasattr(item.variant, 'inventory'):
                        inv_id = item.variant.inventory.id
                        if inv_id not in locked_inventories:
                            locked_inventories[inv_id] = Inventory.objects.select_for_update().get(id=inv_id)
                        if is_replacement and not should_restock:
                            needed_by_inv[inv_id] = needed_by_inv.get(inv_id, 0) + item.quantity
                            inv = locked_inventories[inv_id]
                            if inv.available_quantity < needed_by_inv[inv_id]:
                                transaction.set_rollback(True)
                                return Response(
                                    {
                                        "success": False,
                                        "message": f"Insufficient stock to ship replacement for '{item.sku_snapshot}'. Available: {inv.available_quantity}, required: {needed_by_inv[inv_id]}."
                                    },
                                    status=status.HTTP_400_BAD_REQUEST
                                )

                if return_request.return_type == ReturnRequest.ReturnType.REFUND:
                    if order.grand_total > Decimal('0.00'):
                        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=order.user)
                        wallet.credit(
                            amount=order.grand_total,
                            source=WalletTransaction.TransactionSource.ORDER_REFUND,
                            reference_id=order.order_number,
                            description=f"Refund approved for return on order {order.order_number}"
                        )
                    order.payment_status = Order.PaymentStatus.REFUNDED
                    order.save(update_fields=['payment_status'])

                if is_replacement:
                    for item in order_items:
                        if item.variant and hasattr(item.variant, 'inventory'):
                            inv = locked_inventories[item.variant.inventory.id]
                            if should_restock:
                                InventoryTransaction.objects.create(
                                    inventory=inv,
                                    transaction_type=InventoryTransaction.TransactionType.RETURN_RESTOCK,
                                    quantity=item.quantity,
                                    balance_after=inv.quantity + item.quantity,
                                    reference_id=order.order_number,
                                    description=f"Sellable return received for replacement on order {order.order_number}"
                                )
                                InventoryTransaction.objects.create(
                                    inventory=inv,
                                    transaction_type=InventoryTransaction.TransactionType.ORDER_FULFILLED,
                                    quantity=-item.quantity,
                                    balance_after=inv.quantity,
                                    reference_id=order.order_number,
                                    description=f"Replacement unit dispatched for order {order.order_number}"
                                )
                            else:
                                inv.quantity -= item.quantity
                                inv.save(update_fields=['quantity', 'updated_at'])
                                InventoryTransaction.objects.create(
                                    inventory=inv,
                                    transaction_type=InventoryTransaction.TransactionType.ORDER_FULFILLED,
                                    quantity=-item.quantity,
                                    balance_after=inv.quantity,
                                    reference_id=order.order_number,
                                    description=f"Replacement shipped for approved return on order {order.order_number}"
                                )
                    items_restocked = should_restock
                elif should_restock:
                    for item in order_items:
                        if item.variant and hasattr(item.variant, 'inventory'):
                            inv = locked_inventories[item.variant.inventory.id]
                            inv.quantity += item.quantity
                            inv.save(update_fields=['quantity', 'updated_at'])

                            InventoryTransaction.objects.create(
                                inventory=inv,
                                transaction_type=InventoryTransaction.TransactionType.RETURN_RESTOCK,
                                quantity=item.quantity,
                                balance_after=inv.quantity,
                                reference_id=order.order_number,
                                description=f"Restocked from approved return for order {order.order_number}"
                            )
                        items_restocked = True
                else:
                    items_restocked = False

                merchant_fault_reasons = [
                    ReturnRequest.ReturnReason.DAMAGED,
                    ReturnRequest.ReturnReason.DEFECTIVE,
                    ReturnRequest.ReturnReason.WRONG_ITEM,
                ]

                if (
                    return_request.return_type == ReturnRequest.ReturnType.REFUND
                    and return_request.reason_type in merchant_fault_reasons
                    and order.coupon_id
                ):
                    CouponUsage.objects.filter(order=order, user=order.user).delete()
                    Coupon.objects.filter(id=order.coupon_id, times_used__gt=0).update(times_used=models.F('times_used') - 1)

                order.status = Order.OrderStatus.RETURNED
                order.save(update_fields=['status', 'updated_at'])

                if is_replacement:
                    milestone_msg = (
                        "Replacement approved by admin. "
                        f"{'Sellable return exchanged (net stock unchanged).' if items_restocked else 'Replacement unit dispatched; returned item written off.'}"
                    )
                else:
                    milestone_msg = f"Return approved by admin. Items {'restocked' if items_restocked else 'written off / discarded (damaged)'}."
                if admin_notes:
                    milestone_msg += f" Note: {admin_notes}"

                OrderTrackingMilestone.objects.create(
                    order=order,
                    status=Order.OrderStatus.RETURNED,
                    notes=milestone_msg[:100]
                )
            elif new_status == ReturnRequest.ReturnStatus.REJECTED:
                order.status = Order.OrderStatus.DELIVERED
                order.save(update_fields=['status', 'updated_at'])

                rejection_msg = "Return rejected by admin."
                if admin_notes:
                    rejection_msg += f" Note: {admin_notes}"
                OrderTrackingMilestone.objects.create(
                    order=order,
                    status=Order.OrderStatus.DELIVERED,
                    notes=rejection_msg[:100]
                )

            transaction.on_commit(lambda: send_dynamic_email(
                recipient_email=return_request.user.email,
                template_key='RETURN_STATUS',
                fallback_file='return_status.html',
                default_subject=f"Return Request {return_request.get_status_display()}: #{order.order_number}",
                context_dict={
                    'order': order,
                    'customer_name': getattr(return_request.user, 'name', None) or return_request.user.email,
                    'return_status': return_request.status,
                    'admin_notes': return_request.admin_notes or ''
                }
            ))

            invalidate_dashboard_cache()

        return Response(
            {
                "success": True,
                "message": f"Return request '{new_status.lower()}' successfully.",
                "data": {
                    "return_request_id": return_request.id,
                    "order_number": order.order_number,
                    "return_status": return_request.status,
                    "order_status": order.status,
                    "items_restocked": items_restocked,
                    "admin_notes": return_request.admin_notes,
                    "reviewed_at": return_request.reviewed_at,
                }
            },
            status=status.HTTP_200_OK
        )


class AdminReturnRequestListView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        queryset = ReturnRequest.objects.select_related('order', 'user').order_by('created_at')

        status_param = request.query_params.get('status')
        if status_param:
            status_param_upper = status_param.upper()
            valid_statuses = [choice[0] for choice in ReturnRequest.ReturnStatus.choices]
            if status_param_upper not in valid_statuses:
                return Response(
                    {
                        "success": False,
                        "message": f"Invalid status '{status_param}'. Valid values: {valid_statuses}"
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            queryset = queryset.filter(status=status_param_upper)

        reason_type = request.query_params.get('reason_type')
        if reason_type:
            queryset = queryset.filter(reason_type=reason_type.upper())

        search = request.query_params.get('search')
        if search:
            search = search.strip()
            queryset = queryset.filter(
                models.Q(order__order_number__icontains=search) |
                models.Q(user__email__icontains=search) |
                models.Q(user__name__icontains=search)
            )

        paginator = StandardResultsSetPagination()
        paginated_returns = paginator.paginate_queryset(queryset, request)
        serializer = AdminReturnRequestListSerializer(paginated_returns, many=True)
        return paginator.get_paginated_response(serializer.data)


class AdminReturnRequestDetailView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request, pk):
        return_request = get_object_or_404(ReturnRequest.objects.select_related(
            'order__user', 'user').prefetch_related(
                'order__items', 'order__milestones', 'order__payments'
            ),
            pk=pk
        )
        serializer = AdminReturnRequestDetailSerializer(return_request)
        return Response(
            {
                "success": True,
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )

class OrderReturnRequestView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request, identifier):
        with transaction.atomic():
            queryset = Order.objects.select_for_update().filter(user=request.user)
            if str(identifier).isdigit():
                order = get_object_or_404(queryset, **_order_lookup(identifier))
            else:
                order = get_object_or_404(queryset, order_number=identifier)

            if order.status != Order.OrderStatus.DELIVERED:
                return Response(
                    {
                        "success": False,
                        "message": f"Returns are only permitted for delivered orders. Current status: '{order.status}'."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not order.is_returnable:
                return Response(
                    {
                        "success": False,
                        "message": "The 7-day return policy window for this order has expired."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            if ReturnRequest.objects.filter(order=order).exists():
                return Response(
                    {
                        "success": False,
                        "message": "A return request has already been submitted for this order."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            serializer = ReturnRequestCreateSerializer(data=request.data)
            if not serializer.is_valid():
                return Response(
                    {"success": False, "errors": serializer.errors},
                    status=status.HTTP_400_BAD_REQUEST
                )

            return_request = serializer.save(order=order, user=request.user)

            order.status = Order.OrderStatus.RETURN_REQUESTED
            order.save(update_fields=['status', 'updated_at'])

            OrderTrackingMilestone.objects.create(
                order=order,
                status=Order.OrderStatus.RETURN_REQUESTED,
                notes=f"Return claim submitted ({return_request.get_reason_type_display()}). Awaiting review."
            )

        return Response(
            {
                "success": True,
                "message": "Return request submitted successfully. Our team will review your claim.",
                "data": ReturnRequestSerializer(return_request).data
            },
            status=status.HTTP_201_CREATED
        )
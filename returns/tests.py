from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Category, Inventory, InventoryTransaction, Product, ProductVariant
from orders.models import Order, OrderItem
from promotions.models import Coupon, CouponUsage
from returns.models import ReturnRequest
from users.models import User
from wallet.models import Wallet


@override_settings(ALLOWED_HOSTS=['*'])
class ReturnsAPITestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            email='returns.admin@example.com',
            name='Returns Admin',
            password='Password123!',
            role=User.Role.ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='returns.customer@example.com',
            name='Returns Customer',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        self.other_customer = User.objects.create_user(
            email='returns.other@example.com',
            name='Other Customer',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        self.category = Category.objects.create(name='Electronics', is_active=True)
        self.product = Product.objects.create(
            name='Returnable Headset',
            category=self.category,
            primary_image='https://example.com/p.jpg',
            gallery_images=['https://example.com/1.jpg', 'https://example.com/2.jpg'],
            is_published=True,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='RET-SKU-1',
            variant_name='Black',
            regular_price=Decimal('1000.00'),
            is_active=True,
        )
        self.inventory = Inventory.objects.create(variant=self.variant, quantity=10)

    def _create_order(self, user=None, order_status=Order.OrderStatus.DELIVERED, grand_total=Decimal('1180.00'), coupon=None):
        owner = user or self.customer
        order = Order.objects.create(
            user=owner,
            status=order_status,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.COMPLETED,
            coupon=coupon,
            subtotal=Decimal('1000.00'),
            grand_total=grand_total,
            shipping_address_snapshot={
                'recipient_name': 'Returns Customer',
                'phone_number': '+919876543210',
                'street_address': '123 Test St',
                'city': 'Bengaluru',
                'state': 'KA',
                'postal_code': '560001',
                'country': 'IN',
            },
        )
        OrderItem.objects.create(
            order=order,
            variant=self.variant,
            product_name_snapshot=self.product.name,
            variant_name_snapshot=self.variant.variant_name,
            sku_snapshot=self.variant.sku,
            unit_price=Decimal('1000.00'),
            quantity=2,
            line_total=Decimal('2000.00'),
        )
        return order

    def test_submit_return_validations_window_and_idor(self):
        pending_order = self._create_order(order_status=Order.OrderStatus.SHIPPED)
        self.client.force_authenticate(user=self.customer)

        res_shipped = self.client.post(
            reverse('order-return', kwargs={'identifier': pending_order.order_number}),
            {'return_type': 'REFUND', 'reason_type': 'DAMAGED', 'reason': 'Package damaged in transit.'},
            format='json',
        )
        self.assertEqual(res_shipped.status_code, status.HTTP_400_BAD_REQUEST)

        delivered = self._create_order(order_status=Order.OrderStatus.DELIVERED)
        url = reverse('order-return', kwargs={'identifier': delivered.order_number})

        # Short reason rejected
        res_short = self.client.post(
            url,
            {'return_type': 'REFUND', 'reason_type': 'DAMAGED', 'reason': 'short'},
            format='json',
        )
        self.assertEqual(res_short.status_code, status.HTTP_400_BAD_REQUEST)

        # Cross-customer IDOR blocked with 404
        self.client.force_authenticate(user=self.other_customer)
        res_idor = self.client.post(
            url,
            {'return_type': 'REFUND', 'reason_type': 'DAMAGED', 'reason': 'Cross-user IDOR claim attempt.'},
            format='json',
        )
        self.assertEqual(res_idor.status_code, status.HTTP_404_NOT_FOUND)

        # Expired 7-day return window blocked with 400
        self.client.force_authenticate(user=self.customer)
        Order.objects.filter(id=delivered.id).update(updated_at=timezone.now() - timedelta(days=9))
        res_expired = self.client.post(
            url,
            {'return_type': 'REFUND', 'reason_type': 'DAMAGED', 'reason': 'Late return after 7 days.'},
            format='json',
        )
        self.assertEqual(res_expired.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('returns.views.release_redis_stock')
    @patch('returns.views.send_dynamic_email')
    def test_approve_return_refund_restock_and_merchant_fault_coupon_release(self, mock_email, mock_redis):
        now = timezone.now()
        coupon = Coupon.objects.create(
            code='MERCH10',
            discount_type=Coupon.DiscountType.PERCENTAGE,
            discount_value=Decimal('10.00'),
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=10),
            times_used=1,
        )
        order = self._create_order(coupon=coupon, grand_total=Decimal('1062.00'))
        CouponUsage.objects.create(coupon=coupon, user=self.customer, order=order, discount_applied=Decimal('100.00'))

        self.client.force_authenticate(user=self.customer)
        submit_res = self.client.post(
            reverse('order-return', kwargs={'identifier': order.order_number}),
            {'return_type': 'REFUND', 'reason_type': 'DAMAGED', 'reason': 'Damaged box and cracked casing.'},
            format='json',
        )
        self.assertEqual(submit_res.status_code, status.HTTP_201_CREATED)
        return_id = submit_res.data['data']['id']

        # Default DAMAGED without restock override does NOT restock
        self.client.force_authenticate(user=self.admin)
        mod_res = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': return_id}),
            {'status': 'APPROVED', 'admin_notes': 'Damaged in shipping.'},
            format='json',
        )
        self.assertEqual(mod_res.status_code, status.HTTP_200_OK)
        self.assertFalse(mod_res.data['data']['items_restocked'])
        self.assertEqual(mod_res.data['data']['order_status'], Order.OrderStatus.RETURNED)

        wallet = Wallet.objects.get(user=self.customer)
        self.assertEqual(wallet.balance, Decimal('1062.00'))
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 10)  # written off, not restocked

        # Merchant fault releases coupon usage
        coupon.refresh_from_db()
        self.assertEqual(coupon.times_used, 0)
        self.assertFalse(CouponUsage.objects.filter(order=order).exists())

        # Re-moderation rejected
        re_mod = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': return_id}),
            {'status': 'REJECTED'},
            format='json',
        )
        self.assertEqual(re_mod.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('returns.views.release_redis_stock')
    @patch('returns.views.send_dynamic_email')
    def test_customer_fault_keeps_coupon_and_explicit_restock_works(self, mock_email, mock_redis):
        now = timezone.now()
        coupon = Coupon.objects.create(
            code='SIZE10',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('100.00'),
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=10),
            times_used=1,
        )
        order = self._create_order(coupon=coupon, grand_total=Decimal('0.00'))
        CouponUsage.objects.create(coupon=coupon, user=self.customer, order=order, discount_applied=Decimal('100.00'))
        ret = ReturnRequest.objects.create(
            order=order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REFUND,
            reason_type=ReturnRequest.ReturnReason.SIZE_FIT,
            reason='Did not fit properly, returning unopened.',
        )
        order.status = Order.OrderStatus.RETURN_REQUESTED
        order.save(update_fields=['status'])

        # Regression Bug #2: ₹0.00 REFUND return must not raise Wallet.credit(0) ValidationError
        self.client.force_authenticate(user=self.admin)
        res = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': ret.id}),
            {'status': 'APPROVED', 'restock': True},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertTrue(res.data['data']['items_restocked'])

        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 12)  # 10 + 2 restocked
        self.assertTrue(
            InventoryTransaction.objects.filter(
                inventory=self.inventory,
                transaction_type=InventoryTransaction.TransactionType.RETURN_RESTOCK,
                reference_id=order.order_number,
            ).exists()
        )
        coupon.refresh_from_db()
        self.assertEqual(coupon.times_used, 1)  # customer fault keeps usage

    def test_reject_return_reverts_order_and_admin_queue_filters(self):
        order = self._create_order()
        ret = ReturnRequest.objects.create(
            order=order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REPLACEMENT,
            reason_type=ReturnRequest.ReturnReason.WRONG_ITEM,
            reason='Received a different color variant.',
        )
        order.status = Order.OrderStatus.RETURN_REQUESTED
        order.save(update_fields=['status'])

        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get(reverse('admin-return-list')).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get(reverse('admin-return-list') + '?status=PENDING').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(reverse('admin-return-list') + '?status=BAD').status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.client.get(reverse('admin-return-detail', kwargs={'pk': ret.id})).status_code, status.HTTP_200_OK)

        rej = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': ret.id}),
            {'status': 'REJECTED', 'admin_notes': 'Verified packing video.'},
            format='json',
        )
        self.assertEqual(rej.status_code, status.HTTP_200_OK)
        self.assertEqual(rej.data['data']['order_status'], Order.OrderStatus.DELIVERED)

        # Cannot re-submit after rejection
        self.client.force_authenticate(user=self.customer)
        dup = self.client.post(
            reverse('order-return', kwargs={'identifier': order.order_number}),
            {'return_type': 'REFUND', 'reason_type': 'OTHER', 'reason': 'Second claim after rejection.'},
            format='json',
        )
        self.assertEqual(dup.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('returns.views.send_dynamic_email')
    def test_replacement_unsellable_deducts_stock_keeps_coupon_and_blocks_oos(self, mock_email):
        now = timezone.now()
        coupon = Coupon.objects.create(
            code='KEEPREP',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('100.00'),
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=10),
            times_used=1,
        )
        order = self._create_order(coupon=coupon, grand_total=Decimal('1062.00'))
        CouponUsage.objects.create(coupon=coupon, user=self.customer, order=order, discount_applied=Decimal('100.00'))
        ret = ReturnRequest.objects.create(
            order=order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REPLACEMENT,
            reason_type=ReturnRequest.ReturnReason.DAMAGED,
            reason='Cracked item, ship replacement.',
        )
        order.status = Order.OrderStatus.RETURN_REQUESTED
        order.save(update_fields=['status'])

        self.client.force_authenticate(user=self.admin)
        res = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': ret.id}),
            {'status': 'APPROVED', 'admin_notes': 'Dispatching replacement.'},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertFalse(res.data['data']['items_restocked'])

        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 8)  # 10 - 2 shipped replacement
        self.assertTrue(
            InventoryTransaction.objects.filter(
                inventory=self.inventory,
                transaction_type=InventoryTransaction.TransactionType.ORDER_FULFILLED,
                quantity=-2,
                reference_id=order.order_number,
            ).exists()
        )
        # Paid replacement keeps order COMPLETED, wallet untouched, and coupon consumed
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.COMPLETED)
        self.assertFalse(Wallet.objects.filter(user=self.customer, balance__gt=Decimal('0.00')).exists())
        coupon.refresh_from_db()
        self.assertEqual(coupon.times_used, 1)
        self.assertTrue(CouponUsage.objects.filter(order=order).exists())

        # Out-of-stock replacement must reject 400 and roll back status to PENDING / RETURN_REQUESTED
        self.inventory.quantity = 1
        self.inventory.save(update_fields=['quantity'])
        oos_order = self._create_order()
        oos_ret = ReturnRequest.objects.create(
            order=oos_order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REPLACEMENT,
            reason_type=ReturnRequest.ReturnReason.DAMAGED,
            reason='Need 2 replacement units when 1 left.',
        )
        oos_order.status = Order.OrderStatus.RETURN_REQUESTED
        oos_order.save(update_fields=['status'])

        oos_res = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': oos_ret.id}),
            {'status': 'APPROVED'},
            format='json',
        )
        self.assertEqual(oos_res.status_code, status.HTTP_400_BAD_REQUEST)
        oos_ret.refresh_from_db()
        oos_order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(oos_ret.status, ReturnRequest.ReturnStatus.PENDING)
        self.assertEqual(oos_order.status, Order.OrderStatus.RETURN_REQUESTED)
        self.assertEqual(self.inventory.quantity, 1)

    @patch('returns.views.send_dynamic_email')
    def test_replacement_sellable_swap_and_wrong_item_guard(self, mock_email):
        self.client.force_authenticate(user=self.admin)

        # Sellable replacement (SIZE_FIT) -> +2 restock and -2 dispatch = net 0 change
        swap_order = self._create_order()
        swap_ret = ReturnRequest.objects.create(
            order=swap_order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REPLACEMENT,
            reason_type=ReturnRequest.ReturnReason.SIZE_FIT,
            reason='Need different size unopened.',
        )
        swap_order.status = Order.OrderStatus.RETURN_REQUESTED
        swap_order.save(update_fields=['status'])

        res_swap = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': swap_ret.id}),
            {'status': 'APPROVED'},
            format='json',
        )
        self.assertEqual(res_swap.status_code, status.HTTP_200_OK)
        self.assertTrue(res_swap.data['data']['items_restocked'])
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 10)
        self.assertTrue(
            InventoryTransaction.objects.filter(
                inventory=self.inventory,
                transaction_type=InventoryTransaction.TransactionType.RETURN_RESTOCK,
                quantity=2,
                reference_id=swap_order.order_number,
            ).exists()
        )
        self.assertTrue(
            InventoryTransaction.objects.filter(
                inventory=self.inventory,
                transaction_type=InventoryTransaction.TransactionType.ORDER_FULFILLED,
                quantity=-2,
                reference_id=swap_order.order_number,
            ).exists()
        )

        # WRONG_ITEM replacement defaults to unsellable (deducts -2 rather than blind restock)
        wrong_order = self._create_order()
        wrong_ret = ReturnRequest.objects.create(
            order=wrong_order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REPLACEMENT,
            reason_type=ReturnRequest.ReturnReason.WRONG_ITEM,
            reason='Wrong model shipped to address.',
        )
        wrong_order.status = Order.OrderStatus.RETURN_REQUESTED
        wrong_order.save(update_fields=['status'])

        res_wrong = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': wrong_ret.id}),
            {'status': 'APPROVED'},
            format='json',
        )
        self.assertEqual(res_wrong.status_code, status.HTTP_200_OK)
        self.assertFalse(res_wrong.data['data']['items_restocked'])
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 8)

    @patch('returns.views.send_dynamic_email')
    def test_refund_wrong_item_skips_auto_restock_and_releases_coupon(self, mock_email):
        now = timezone.now()
        coupon = Coupon.objects.create(
            code='WRONGCPN',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('100.00'),
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=10),
            times_used=1,
        )
        order = self._create_order(coupon=coupon, grand_total=Decimal('1180.00'))
        CouponUsage.objects.create(coupon=coupon, user=self.customer, order=order, discount_applied=Decimal('100.00'))
        ret = ReturnRequest.objects.create(
            order=order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REFUND,
            reason_type=ReturnRequest.ReturnReason.WRONG_ITEM,
            reason='Wrong SKU received, want refund.',
        )
        order.status = Order.OrderStatus.RETURN_REQUESTED
        order.save(update_fields=['status'])

        self.client.force_authenticate(user=self.admin)
        res = self.client.patch(
            reverse('admin-return-moderate', kwargs={'pk': ret.id}),
            {'status': 'APPROVED'},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertFalse(res.data['data']['items_restocked'])
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 10)
        self.assertEqual(Wallet.objects.get(user=self.customer).balance, Decimal('1180.00'))
        coupon.refresh_from_db()
        self.assertEqual(coupon.times_used, 0)
        self.assertFalse(CouponUsage.objects.filter(order=order).exists())
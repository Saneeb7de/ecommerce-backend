from datetime import timedelta

from django.test import TestCase
from decimal import Decimal
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from users.models import User
from catalog.models import Category, Product, ProductVariant, Inventory
from cart.models import Cart, CartItem
from orders.services import PricingEngine
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from users.models import Address
from orders.models import Order
from wallet.models import Wallet, WalletTransaction
from django.urls import reverse



class PricingEngineTDDTestCase(TestCase):
    """
    Unit test suite for the Checkout Pricing & Tax Calculation Engine.
    Written BEFORE implementing orders/services.py (TDD Approach).
    """

    def setUp(self):
        #1. Test Customer
        self.customer = User.objects.create_user(
            email='pricing.test@example.com',
            name='Test Shopper',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True
        )

        # 2. Category & Product
        self.category = Category.objects.create(name='Electronics', is_active=True)
        self.product = Product.objects.create(
            name='Wireless Headset',
            category=self.category,
            primary_image='https://example.com/headset.jpg',
            gallery_images=['https://example.com/h1.jpg', 'https://example.com/h2.jpg'],
            is_published=True,
            is_deleted=False
        )

        # 3. Two variant with inventory
        # Variant A: ₹400.00 each, 10 units in stock
        self.variant_a = ProductVariant.objects.create(
            product=self.product,
            sku='HEADSET-BLK',
            variant_name='Black',
            regular_price=Decimal('500.00'),
            sale_price=Decimal('400.00'),
            is_active=True
        )
        self.inv_a = Inventory.objects.create(variant=self.variant_a, quantity=10)

        # Variant B: ₹250.00 each, 10 units in stock
        self.variant_b = ProductVariant.objects.create(
            product=self.product,
            sku='HEADSET-WHT',
            variant_name='White',
            regular_price=Decimal('250.00'),
            sale_price=Decimal('0.00'),  # Regular price applies
            is_active=True
        )
        self.inv_b = Inventory.objects.create(variant=self.variant_b, quantity=10)

        # 4. Shopping Cart
        self.cart = Cart.objects.get_or_create(user=self.customer)[0]

        # 5. Test coupon in DB
        from promotions.models import Coupon
        self.coupon_welcome10 = Coupon.objects.create(
        code='WELCOME10',
        discount_type='PERCENTAGE',
        discount_value=Decimal('10.00'),
        min_order_amount=Decimal('500.00'),
        end_date=timezone.now() + timedelta(days=365),
        is_active=True
    )

    def test_tiered_shipping_fee_below_threshold(self):
        """
        Rule: Subtotal < ₹1,000 charges standard shipping fee of ₹100.
        Variant B: 2 units * ₹250.00 = ₹500.00 subtotal.
        """

        CartItem.objects.create(cart=self.cart, variant=self.variant_b, quantity=2)

        pricing = PricingEngine.calculate_cart_totals(self.cart)

        self.assertEqual(pricing['subtotal'], Decimal('500.00'))
        self.assertEqual(pricing['shipping_fee'], Decimal('100.00')) # Below ₹1000 threshold

    def test_tiered_shipping_fee_free_shipping_above_threshold(self):
        """
        Rule: Subtotal >= ₹1,000 gets FREE shipping (₹0.00).
        Variant A: 3 units * ₹400.00 = ₹1,200.00 subtotal.
        """

        CartItem.objects.create(cart=self.cart, variant=self.variant_a, quantity=3)


        pricing = PricingEngine.calculate_cart_totals(self.cart)

        self.assertEqual(pricing['subtotal'], Decimal('1200.00'))
        self.assertEqual(pricing['shipping_fee'], Decimal('0.00'))  # Free shipping!


    def test_gst_tax_and_grand_total_calculation(self):
        """
        Rule: 18% GST on taxable subtotal.
        Subtotal: ₹1,000.00
        Shipping: ₹0.00 (>=1000)
        Tax: (18% of 1000): ₹180
        Grand Total: 1000 + 0 + 180 = ₹1,180
        """

        CartItem.objects.create(cart=self.cart, variant=self.variant_b, quantity=4)  # 4 * 250 = 1000

        pricing = PricingEngine.calculate_cart_totals(self.cart)

        self.assertEqual(pricing['subtotal'], Decimal('1000.00'))
        self.assertEqual(pricing['tax_amount'], Decimal('180.00'))
        self.assertEqual(pricing['grand_total'], Decimal('1180.00'))


    def test_coupon_discount_reduces_subtotal_and_tax(self):
        """
        Rule: Coupon 'WELCOME10' gives 10 % discount on subtotal.
        Subtotal: ₹1000.00
        Discount (10%): ₹100.00
        Taxable amount: ₹900.00
        Tax: (18% of 900): ₹162.00
        Shipping (subtotal >=1000): ₹0.00
        Grand Total: 1000 - 100 + 0 + 162 = ₹1062.00
        """
        CartItem.objects.create(cart=self.cart, variant=self.variant_b, quantity=4)

        pricing = PricingEngine.calculate_cart_totals(self.cart, coupon_code='WELCOME10')

        self.assertEqual(pricing['discount_amount'], Decimal('100.00'))
        self.assertEqual(pricing['tax_amount'], Decimal('162.00'))
        self.assertEqual(pricing['grand_total'], Decimal('1062.00'))

    def test_empty_cart_raises_validation_error(self):
        """
        Rule: Cannot calculate totals on an empty cart. Must raise ValidationError.
        """

        with self.assertRaises(ValidationError) as ctx:
            PricingEngine.calculate_cart_totals(self.cart)
        self.assertIn("Your cart is empty", str(ctx.exception))

    def test_out_of_stock_item_in_cart_raises_validation_error(self):
        """
        Rule: If warehouse available stock is less than cart quantity.
        the calculation must reject checkout with ValidationError.
        """
        # Warehouse only has 10 units. Attempts calculate for 15 units.
        CartItem.objects.create(cart=self.cart, variant=self.variant_a, quantity=15)

        with self.assertRaises(ValidationError) as ctx:
            PricingEngine.calculate_cart_totals(self.cart)
        self.assertIn("insufficient stock", str(ctx.exception).lower())


    def test_cod_eligibility_flag(self):
        """
        Rule: Orders exceeding ₹50,000 are not eligible for Cash on Delivery.
        """

        # 1 unit of variant A = ₹400 -> COD eligible: True
        CartItem.objects.create(cart=self.cart, variant=self.variant_a, quantity=1)
        pricing = PricingEngine.calculate_cart_totals(self.cart)
        self.assertTrue(pricing['is_cod_eligible'])

    def test_multiple_different_items_in_cart_calculates_all_items(self):
        """
        Regression Test: Ensure calculation processes ALL items in the cart,
        not just the first item.
        Variant A (1 unit * ₹400 = ₹400) + Variant B (2 units * ₹250 = ₹500) = ₹900 subtotal.
        """
        CartItem.objects.create(cart=self.cart, variant=self.variant_a, quantity=1)
        CartItem.objects.create(cart=self.cart, variant=self.variant_b, quantity=2)

        pricing = PricingEngine.calculate_cart_totals(self.cart)

        self.assertEqual(len(pricing['items']), 2)
        self.assertEqual(pricing['total_items'], 3)
        self.assertEqual(pricing['subtotal'], Decimal('900.00'))
        self.assertEqual(pricing['shipping_fee'], Decimal('100.00'))  # < 1000


    def test_database_coupon_validation_and_discount(self):
        """
        Verify that a dynamic Coupon created in the database is correctly
        applied by PricingEngine.
        """
        from promotions.models import Coupon
        from django.utils import timezone
        import datetime

        # Create a 20% off database coupon
        coupon = Coupon.objects.create(
            code='SAVE20',
            discount_type=Coupon.DiscountType.PERCENTAGE,
            discount_value=Decimal('20.00'),
            min_order_amount=Decimal('400.00'),
            start_date=timezone.now() - datetime.timedelta(days=1),
            end_date=timezone.now() + datetime.timedelta(days=10),
            is_active=True
        )

        # Cart: 2 units of Variant A (2 * ₹400 = ₹800 subtotal)
        CartItem.objects.create(cart=self.cart, variant=self.variant_a, quantity=2)

        pricing = PricingEngine.calculate_cart_totals(self.cart, coupon_code='SAVE20', user=self.customer)

        # 20% of ₹800 = ₹160 discount
        self.assertEqual(pricing['discount_amount'], Decimal('160.00'))
        self.assertEqual(pricing['applied_coupon'], 'SAVE20')

    def test_wallet_credit_and_debit_ledger(self):
        """
        Verify that Wallet credit() adds balance and debit() deducts balance
        with double-entry audit records.
        """
        from wallet.models import Wallet, WalletTransaction

        wallet, _ = Wallet.objects.get_or_create(user=self.customer)
        self.assertEqual(wallet.balance, Decimal('0.00'))

        # 1. Credit ₹1000
        wallet.credit(Decimal('1000.00'), source=WalletTransaction.TransactionSource.TOP_UP, description="Initial Top-up")
        self.assertEqual(wallet.balance, Decimal('1000.00'))
        self.assertEqual(wallet.transactions.count(), 1)

        # 2. Debit ₹300
        wallet.debit(Decimal('300.00'), source=WalletTransaction.TransactionSource.ORDER_PAYMENT, description="Payment for Order")
        self.assertEqual(wallet.balance, Decimal('700.00'))
        self.assertEqual(wallet.transactions.count(), 2)


from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from users.models import Address
from wallet.models import Wallet, WalletTransaction



@override_settings(ALLOWED_HOSTS=['*'])
class OrderWalletLifecycleAPITestCase(APITestCase):
    """
    Critical Path: Full Order Placement via Wallet & Order Cancellation Refund.
    """

    def setUp(self):
        # 1. Verified Customer with Address & Pre-funded Wallet
        self.customer = User.objects.create_user(
            email='shopper.wallet@example.com',
            name='Wallet Shopper',
            password='SecurePassword123!',
            role=User.Role.CUSTOMER,
            is_verified=True
        )
        self.address = Address.objects.create(
            user=self.customer,
            recipient_name='Wallet Shopper',
            phone_number='9876543210',
            street_address='123 Test Street',
            city='Bengaluru',
            state='Karnataka',
            postal_code='560001',
            country='IN',
            is_default=True
        )
        # Fund Wallet with ₹5,000.00
        self.wallet = Wallet.objects.get_or_create(user=self.customer)[0]
        self.wallet.credit(
            amount=Decimal('5000.00'),
            source=WalletTransaction.TransactionSource.TOP_UP,
            description="Pre-test wallet top-up"
        )

        # 2. Category, Product, Variant (₹500 each, 20 initial stock)
        self.category = Category.objects.create(name='Audio Gear', is_active=True)
        self.product = Product.objects.create(
            category=self.category,
            name='Studio Wireless Headphones',
            brand='AudioPro',
            description='High performance studio monitors.',
            primary_image='https://images.unsplash.com/photo-1505740420928-5e560c06d30e',
            gallery_images=['https://images.unsplash.com/photo-1', 'https://images.unsplash.com/photo-2'],
            is_published=True
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='STUDIO-HP-BLK',
            variant_name='Matte Black',
            regular_price=Decimal('500.00'),
            sale_price=Decimal('500.00'),
            is_active=True
        )
        self.inventory = Inventory.objects.create(
            variant=self.variant,
            quantity=20,
            reserved_quantity=0
        )

        # 3. Customer Cart with 2 items (Subtotal = ₹1,000)
        self.cart = Cart.objects.get_or_create(user=self.customer)[0]
        self.cart_item = CartItem.objects.create(
            cart=self.cart,
            variant=self.variant,
            quantity=2
        )

        self.client.force_authenticate(user=self.customer)

    def test_wallet_checkout_and_cancellation_refund(self):
        # --- STEP 1: PLACE ORDER VIA WALLET ---
        create_url = reverse('order-create-list')
        order_payload = {
            "address_id": self.address.id,
            "payment_method": "WALLET"
        }
        response = self.client.post(create_url, order_payload, format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        order_data = response.data['data']
        order_number = order_data['order_number']

        # Verify Order state in DB
        order = Order.objects.get(order_number=order_number)
        self.assertEqual(order.status, Order.OrderStatus.CONFIRMED)
        self.assertEqual(order.payment_status, Order.PaymentStatus.COMPLETED)
        self.assertEqual(order.payment_method, Order.PaymentMethod.WALLET)

        # Verify Wallet was debited by exactly the grand total
        self.wallet.refresh_from_db()
        expected_balance = Decimal('5000.00') - order.grand_total
        self.assertEqual(self.wallet.balance, expected_balance)

        # Verify Stock decremented from 20 -> 18
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 18)

        # Verify Cart was cleared
        self.assertEqual(self.cart.items.count(), 0)

        # --- STEP 2: CANCEL ORDER & VERIFY AUTOMATED REFUND ---
        cancel_url = reverse('order-cancel', kwargs={'identifier': order_number})
        cancel_payload = {"reason": "Customer requested cancellation before shipment"}
        cancel_response = self.client.post(cancel_url, cancel_payload, format='json')

        self.assertEqual(cancel_response.status_code, status.HTTP_200_OK)

        # Verify Order state changed to CANCELLED & REFUNDED
        order.refresh_from_db()
        self.assertEqual(order.status, Order.OrderStatus.CANCELLED)
        self.assertEqual(order.payment_status, Order.PaymentStatus.REFUNDED)

        # Verify Wallet was refunded back to ₹5,000.00
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('5000.00'))

        # Verify Stock was restored from 18 -> 20
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity, 20)

from unittest.mock import patch
from django.core.cache import cache
from promotions.models import Coupon


@override_settings(ALLOWED_HOSTS=['*'])
class OrderRegressionAPITestCase(APITestCase):
    """
    Regression tests for:
    - Bug #2: Razorpay < ₹1.00 rejection and ₹0.00 checkout/cancellation zero-rupee guards
    - Bug #3: Invoice generation blocked for CANCELLED and unpaid RAZORPAY orders
    - Bug #5: Admin status update blocked from bypassing Return Request flow
    """

    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            email='orders.reg.admin@example.com',
            name='Orders Reg Admin',
            password='Password123!',
            role=User.Role.ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='orders.reg.customer@example.com',
            name='Orders Reg Customer',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        self.address = Address.objects.create(
            user=self.customer,
            recipient_name='Orders Reg Customer',
            phone_number='9876543210',
            street_address='42 Regression Ave',
            city='Bengaluru',
            state='Karnataka',
            postal_code='560001',
            country='IN',
            is_default=True,
        )
        self.wallet = Wallet.objects.get_or_create(user=self.customer)[0]

        self.category = Category.objects.create(name='Reg Electronics', is_active=True)
        self.product = Product.objects.create(
            category=self.category,
            name='Reg Wireless Speaker',
            brand='SoundTest',
            description='Regression test product.',
            primary_image='https://example.com/speaker.jpg',
            gallery_images=['https://example.com/s1.jpg'],
            is_published=True,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='REG-SPK-1',
            variant_name='Black',
            regular_price=Decimal('500.00'),
            sale_price=Decimal('500.00'),
            is_active=True,
        )
        self.inventory = Inventory.objects.create(
            variant=self.variant,
            quantity=20,
            reserved_quantity=0,
        )
        self.cart = Cart.objects.get_or_create(user=self.customer)[0]
        # 2 × ₹500 = ₹1,000 subtotal -> qualifies for free shipping (shipping_fee = ₹0.00)
        CartItem.objects.create(cart=self.cart, variant=self.variant, quantity=2)

    def _create_order(
        self,
        *,
        order_status=Order.OrderStatus.PENDING,
        payment_method=Order.PaymentMethod.COD,
        payment_status=Order.PaymentStatus.PENDING,
    ):
        return Order.objects.create(
            user=self.customer,
            status=order_status,
            payment_method=payment_method,
            payment_status=payment_status,
            subtotal=Decimal('1000.00'),
            grand_total=Decimal('1180.00'),
            shipping_address_snapshot={
                'recipient_name': 'Orders Reg Customer',
                'phone_number': '9876543210',
                'street_address': '42 Regression Ave',
                'city': 'Bengaluru',
                'state': 'Karnataka',
                'postal_code': '560001',
                'country': 'IN',
            },
        )

    def test_razorpay_under_one_rupee_rejected_and_zero_total_checkout_guarded(self):
        self.client.force_authenticate(user=self.customer)
        create_url = reverse('order-create-list')

        # Coupon leaving ₹0.50 taxable + ₹0.09 GST = ₹0.59 (< ₹1.00 Razorpay minimum)
        Coupon.objects.create(
            code='UNDER1',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('999.50'),
            end_date=timezone.now() + timedelta(days=7),
            is_active=True,
        )
        res_under_one = self.client.post(
            create_url,
            {
                'address_id': self.address.id,
                'payment_method': Order.PaymentMethod.RAZORPAY,
                'coupon_code': 'UNDER1',
            },
            format='json',
        )
        self.assertEqual(res_under_one.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('payment_method', res_under_one.data['errors'])
        self.assertEqual(Order.objects.count(), 0)

        # 100% discount coupon -> grand_total = ₹0.00 auto-confirms without calling Razorpay
        Coupon.objects.create(
            code='FREE100',
            discount_type=Coupon.DiscountType.PERCENTAGE,
            discount_value=Decimal('100.00'),
            end_date=timezone.now() + timedelta(days=7),
            is_active=True,
        )
        with patch('orders.views.razorpay_client.order.create') as mock_rzp_create:
            res_zero_rzp = self.client.post(
                create_url,
                {
                    'address_id': self.address.id,
                    'payment_method': Order.PaymentMethod.RAZORPAY,
                    'coupon_code': 'FREE100',
                },
                format='json',
            )

        self.assertEqual(res_zero_rzp.status_code, status.HTTP_201_CREATED)
        mock_rzp_create.assert_not_called()

        zero_order = Order.objects.get(order_number=res_zero_rzp.data['data']['order_number'])
        self.assertEqual(zero_order.grand_total, Decimal('0.00'))
        self.assertEqual(zero_order.status, Order.OrderStatus.CONFIRMED)
        self.assertEqual(zero_order.payment_status, Order.PaymentStatus.COMPLETED)

        # Cancelling a ₹0.00 order must not create a zero-rupee wallet credit transaction
        res_cancel = self.client.post(
            reverse('order-cancel', kwargs={'identifier': zero_order.order_number}),
            {'reason': 'No longer needed'},
            format='json',
        )
        self.assertEqual(res_cancel.status_code, status.HTTP_200_OK)
        zero_order.refresh_from_db()
        self.assertEqual(zero_order.status, Order.OrderStatus.CANCELLED)
        self.assertEqual(zero_order.payment_status, Order.PaymentStatus.REFUNDED)
        self.assertEqual(WalletTransaction.objects.filter(wallet=self.wallet).count(), 0)

        # ₹0.00 WALLET checkout with ₹0 wallet balance must skip wallet.debit(0)
        CartItem.objects.create(cart=self.cart, variant=self.variant, quantity=2)
        Coupon.objects.create(
            code='FREEWALLET',
            discount_type=Coupon.DiscountType.PERCENTAGE,
            discount_value=Decimal('100.00'),
            end_date=timezone.now() + timedelta(days=7),
            is_active=True,
        )
        res_zero_wallet = self.client.post(
            create_url,
            {
                'address_id': self.address.id,
                'payment_method': Order.PaymentMethod.WALLET,
                'coupon_code': 'FREEWALLET',
            },
            format='json',
        )
        self.assertEqual(res_zero_wallet.status_code, status.HTTP_201_CREATED)
        self.assertEqual(WalletTransaction.objects.filter(wallet=self.wallet).count(), 0)

    def test_invoice_blocked_for_cancelled_and_unpaid_razorpay_orders(self):
        self.client.force_authenticate(user=self.customer)

        cancelled_order = self._create_order(
            order_status=Order.OrderStatus.CANCELLED,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.FAILED,
        )
        rzp_pending = self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.PENDING,
        )
        rzp_failed = self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.FAILED,
        )
        rzp_paid = self._create_order(
            order_status=Order.OrderStatus.CONFIRMED,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.COMPLETED,
        )
        cod_pending = self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.PENDING,
        )

        self.assertEqual(
            self.client.get(reverse('order-invoice', kwargs={'identifier': cancelled_order.order_number})).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(reverse('order-invoice', kwargs={'identifier': rzp_pending.order_number})).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(reverse('order-invoice', kwargs={'identifier': rzp_failed.order_number})).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        res_paid = self.client.get(reverse('order-invoice', kwargs={'identifier': rzp_paid.order_number}))
        self.assertEqual(res_paid.status_code, status.HTTP_200_OK)
        self.assertTrue(res_paid.data['success'])

        res_cod = self.client.get(reverse('order-invoice', kwargs={'identifier': cod_pending.order_number}))
        self.assertEqual(res_cod.status_code, status.HTTP_200_OK)

    def test_admin_cannot_bypass_return_flow_via_status_update(self):
        self.client.force_authenticate(user=self.admin)

        delivered_order = self._create_order(
            order_status=Order.OrderStatus.DELIVERED,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.COMPLETED,
        )
        return_requested_order = self._create_order(
            order_status=Order.OrderStatus.RETURN_REQUESTED,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.COMPLETED,
        )

        # Admin cannot transition into RETURN_REQUESTED manually
        res_to_return_req = self.client.patch(
            reverse('admin-order-status-update', kwargs={'pk': delivered_order.pk}),
            {'status': Order.OrderStatus.RETURN_REQUESTED},
            format='json',
        )
        self.assertEqual(res_to_return_req.status_code, status.HTTP_400_BAD_REQUEST)
        delivered_order.refresh_from_db()
        self.assertEqual(delivered_order.status, Order.OrderStatus.DELIVERED)

        # Admin cannot transition out of RETURN_REQUESTED manually (must use ReturnRequest moderation)
        res_from_return_req = self.client.patch(
            reverse('admin-order-status-update', kwargs={'pk': return_requested_order.pk}),
            {'status': Order.OrderStatus.RETURNED},
            format='json',
        )
        self.assertEqual(res_from_return_req.status_code, status.HTTP_400_BAD_REQUEST)
        return_requested_order.refresh_from_db()
        self.assertEqual(return_requested_order.status, Order.OrderStatus.RETURN_REQUESTED)

    def test_selective_checkout_coupon_min_spend_clean_error_and_redis_hold_preservation(self):
        from catalog.utils import get_redis_stock_key, sync_stock_to_redis

        variant_b = ProductVariant.objects.create(
            product=self.product,
            sku='REG-SPK-B',
            variant_name='White',
            regular_price=Decimal('400.00'),
            sale_price=Decimal('400.00'),
            is_active=True,
        )
        inv_b = Inventory.objects.create(variant=variant_b, quantity=5, reserved_quantity=0)
        ci_b = CartItem.objects.create(cart=self.cart, variant=variant_b, quantity=1)

        other_shopper = User.objects.create_user(
            email='orders.reg.other@example.com',
            name='Other Shopper',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        other_cart, _ = Cart.objects.get_or_create(user=other_shopper)
        CartItem.objects.create(cart=other_cart, variant=variant_b, quantity=3)
        sync_stock_to_redis(variant_b.sku, 5)
        self.assertEqual(cache.get(get_redis_stock_key(variant_b.sku)), 1)

        Coupon.objects.create(
            code='SEL800',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('50.00'),
            min_order_amount=Decimal('800.00'),
            end_date=timezone.now() + timedelta(days=7),
            is_active=True,
        )

        self.client.force_authenticate(user=self.customer)
        preview_res = self.client.post(
            reverse('order-checkout-preview'),
            {'coupon_code': 'SEL800', 'cart_item_ids': [ci_b.id]},
            format='json',
        )
        self.assertEqual(preview_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('800.00', preview_res.data['message'])
        self.assertNotIn('ErrorDetail', preview_res.data['message'])

        # Selective checkout orders only ci_b (keeps self.variant in cart & preserves other_shopper's 3-unit hold)
        co_res = self.client.post(
            reverse('order-create-list'),
            {'address_id': self.address.id, 'payment_method': Order.PaymentMethod.COD, 'cart_item_ids': [ci_b.id]},
            format='json',
        )
        self.assertEqual(co_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.cart.items.count(), 1)
        self.assertEqual(self.cart.items.first().variant_id, self.variant.id)
        self.assertEqual(cache.get(get_redis_stock_key(variant_b.sku)), 1)

        # Cancelling restores DB stock (4 -> 5) and sets Redis to 5 - 3 = 2 without double-counting
        order_num = co_res.data['data']['order_number']
        cancel_res = self.client.post(
            reverse('order-cancel', kwargs={'identifier': order_num}),
            {'reason': 'Changed mind'},
            format='json',
        )
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        inv_b.refresh_from_db()
        self.assertEqual(inv_b.quantity, 5)
        self.assertEqual(cache.get(get_redis_stock_key(variant_b.sku)), 2)

    def test_inactive_wallet_blocks_checkout_but_allows_cancellation_refund(self):
        self.wallet.credit(Decimal('2000.00'), source=WalletTransaction.TransactionSource.TOP_UP, reference_id='TOP_REG')
        self.wallet.is_active = False
        self.wallet.save(update_fields=['is_active'])

        self.client.force_authenticate(user=self.customer)
        co_res = self.client.post(
            reverse('order-create-list'),
            {'address_id': self.address.id, 'payment_method': Order.PaymentMethod.WALLET},
            format='json',
        )
        self.assertEqual(co_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Order.objects.count(), 0)

        # Pre-existing paid wallet order still receives refund credit on cancellation
        paid_order = self._create_order(
            order_status=Order.OrderStatus.CONFIRMED,
            payment_method=Order.PaymentMethod.WALLET,
            payment_status=Order.PaymentStatus.COMPLETED,
        )
        cancel_res = self.client.post(
            reverse('order-cancel', kwargs={'identifier': paid_order.order_number}),
            {'reason': 'Refund onto disabled wallet'},
            format='json',
        )
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertTrue(cancel_res.data['data']['refund_issued'])
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('3180.00'))

    def test_razorpay_retry_payment_validation_stale_cleanup_and_midflight_race(self):
        from orders.models import PaymentTransaction

        self.client.force_authenticate(user=self.customer)

        cod_order = self._create_order(payment_method=Order.PaymentMethod.COD, payment_status=Order.PaymentStatus.PENDING)
        self.assertEqual(
            self.client.post(reverse('order-retry-payment', kwargs={'identifier': cod_order.order_number}), {}, format='json').status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        cancelled_rzp = self._create_order(
            order_status=Order.OrderStatus.CANCELLED,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.FAILED,
        )
        self.assertEqual(
            self.client.post(reverse('order-retry-payment', kwargs={'identifier': cancelled_rzp.order_number}), {}, format='json').status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        pending_rzp = self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.PENDING,
        )
        PaymentTransaction.objects.create(
            order=pending_rzp,
            payment_method=Order.PaymentMethod.RAZORPAY,
            razorpay_order_id='rzp_old_1',
            amount=pending_rzp.grand_total,
            status=PaymentTransaction.TransactionStatus.INITIATED,
        )

        with patch('orders.views.razorpay_client.order.create', return_value={'id': 'rzp_retry_2'}):
            retry_res = self.client.post(
                reverse('order-retry-payment', kwargs={'identifier': pending_rzp.order_number}),
                {},
                format='json',
            )
        self.assertEqual(retry_res.status_code, status.HTTP_200_OK)
        self.assertEqual(retry_res.data['data']['razorpay_order_id'], 'rzp_retry_2')
        txns = list(PaymentTransaction.objects.filter(order=pending_rzp).order_by('id').values_list('razorpay_order_id', 'status'))
        self.assertEqual(txns, [('rzp_old_1', 'FAILED'), ('rzp_retry_2', 'INITIATED')])

        # Simulated concurrent cancel while calling Razorpay must abort without saving orphan session
        def cancel_midflight(*args, **kwargs):
            Order.objects.filter(id=pending_rzp.id).update(
                status=Order.OrderStatus.CANCELLED,
                payment_status=Order.PaymentStatus.FAILED,
            )
            return {'id': 'rzp_race_3'}

        with patch('orders.views.razorpay_client.order.create', side_effect=cancel_midflight):
            race_res = self.client.post(
                reverse('order-retry-payment', kwargs={'identifier': pending_rzp.order_number}),
                {},
                format='json',
            )
        self.assertEqual(race_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(PaymentTransaction.objects.filter(razorpay_order_id='rzp_race_3').exists())
        self.assertEqual(
            PaymentTransaction.objects.get(razorpay_order_id='rzp_retry_2').status,
            PaymentTransaction.TransactionStatus.INITIATED,
        )

    def test_is_returnable_anchored_to_earliest_delivery_milestone(self):
        from orders.models import OrderTrackingMilestone

        # Delivered 9 days ago: later order.save() + second DELIVERED milestone must NOT reset 7-day clock
        old_order = self._create_order(
            order_status=Order.OrderStatus.DELIVERED,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.COMPLETED,
        )
        m_orig = OrderTrackingMilestone.objects.create(order=old_order, status=Order.OrderStatus.DELIVERED, notes='Delivered')
        OrderTrackingMilestone.objects.filter(id=m_orig.id).update(timestamp=timezone.now() - timedelta(days=9))
        OrderTrackingMilestone.objects.create(order=old_order, status=Order.OrderStatus.DELIVERED, notes='Return rejected')
        old_order.save()
        self.assertFalse(old_order.is_returnable)

        # Boundary: 7 days + 2 hours ago is expired, 6 days ago is still returnable
        boundary_order = self._create_order(order_status=Order.OrderStatus.DELIVERED)
        m_bound = OrderTrackingMilestone.objects.create(order=boundary_order, status=Order.OrderStatus.DELIVERED)
        OrderTrackingMilestone.objects.filter(id=m_bound.id).update(timestamp=timezone.now() - timedelta(days=7, hours=2))
        self.assertFalse(boundary_order.is_returnable)

        recent_order = self._create_order(order_status=Order.OrderStatus.DELIVERED)
        m_rec = OrderTrackingMilestone.objects.create(order=recent_order, status=Order.OrderStatus.DELIVERED)
        OrderTrackingMilestone.objects.filter(id=m_rec.id).update(timestamp=timezone.now() - timedelta(days=6))
        recent_order.save()
        self.assertTrue(recent_order.is_returnable)
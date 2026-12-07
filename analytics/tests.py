from datetime import timedelta
from decimal import Decimal
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from catalog.models import Category, Inventory, Product, ProductVariant
from orders.models import Order
from returns.models import ReturnRequest
from users.models import User


@override_settings(ALLOWED_HOSTS=['*'])
class AnalyticsAPITestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            email='analytics.admin@example.com',
            name='Analytics Admin',
            password='Password123!',
            role=User.Role.ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='analytics.customer@example.com',
            name='Analytics Customer',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        self.category = Category.objects.create(name='Analytics Category', is_active=True)
        self.product = Product.objects.create(
            name='Analytics Watch',
            category=self.category,
            primary_image='https://example.com/watch.jpg',
            gallery_images=['https://example.com/w1.jpg'],
            is_published=True,
        )
        self.variant_ok = ProductVariant.objects.create(
            product=self.product,
            sku='AN-OK-1',
            variant_name='Silver',
            regular_price=Decimal('1000.00'),
            is_active=True,
        )
        self.variant_low = ProductVariant.objects.create(
            product=self.product,
            sku='AN-LOW-1',
            variant_name='Gold',
            regular_price=Decimal('1200.00'),
            is_active=True,
        )
        self.variant_oos = ProductVariant.objects.create(
            product=self.product,
            sku='AN-OOS-1',
            variant_name='Black',
            regular_price=Decimal('1500.00'),
            is_active=True,
        )
        Inventory.objects.create(variant=self.variant_ok, quantity=20, low_stock_threshold=5)
        Inventory.objects.create(variant=self.variant_low, quantity=3, low_stock_threshold=5)
        Inventory.objects.create(variant=self.variant_oos, quantity=0, low_stock_threshold=5)

    def _create_order(
        self,
        *,
        order_status=Order.OrderStatus.DELIVERED,
        payment_method=Order.PaymentMethod.RAZORPAY,
        payment_status=Order.PaymentStatus.COMPLETED,
        grand_total=Decimal('1000.00'),
        days_ago=0,
    ):
        order = Order.objects.create(
            user=self.customer,
            status=order_status,
            payment_method=payment_method,
            payment_status=payment_status,
            subtotal=grand_total,
            grand_total=grand_total,
            shipping_address_snapshot={
                'recipient_name': 'Analytics Customer',
                'phone_number': '+919876543210',
                'street_address': '123 Test St',
                'city': 'Bengaluru',
                'state': 'KA',
                'postal_code': '560001',
                'country': 'IN',
            },
        )
        if days_ago:
            Order.objects.filter(pk=order.pk).update(
                created_at=timezone.now() - timedelta(days=days_ago)
            )
            order.refresh_from_db()
            cache.clear()
        return order

    def test_dashboard_rbac_and_query_param_validation(self):
        metrics_url = reverse('admin-dashboard-metrics')
        chart_url = reverse('admin-dashboard-sales-chart')

        # Anonymous requests blocked
        self.assertEqual(self.client.get(metrics_url).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get(chart_url).status_code, status.HTTP_401_UNAUTHORIZED)

        # Customer requests blocked
        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get(metrics_url).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get(chart_url).status_code, status.HTTP_403_FORBIDDEN)

        # Invalid query parameters rejected for Admin
        self.client.force_authenticate(user=self.admin)
        res_bad_period = self.client.get(f"{metrics_url}?period=invalid")
        self.assertEqual(res_bad_period.status_code, status.HTTP_400_BAD_REQUEST)

        res_bad_timeline = self.client.get(f"{chart_url}?timeline=decade")
        self.assertEqual(res_bad_timeline.status_code, status.HTTP_400_BAD_REQUEST)

    def test_metrics_net_revenue_excludes_cancelled_failed_and_returned_orders(self):
        # Included in booked_sales; only COMPLETED included in collected_cash
        self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.PENDING,
            grand_total=Decimal('500.00'),
        )
        delivered_order = self._create_order(
            order_status=Order.OrderStatus.DELIVERED,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.COMPLETED,
            grand_total=Decimal('1000.00'),
        )
        self._create_order(
            order_status=Order.OrderStatus.SHIPPED,
            payment_method=Order.PaymentMethod.WALLET,
            payment_status=Order.PaymentStatus.COMPLETED,
            grand_total=Decimal('300.00'),
        )

        # Excluded from revenue (Bug #6 regression)
        self._create_order(
            order_status=Order.OrderStatus.CANCELLED,
            payment_method=Order.PaymentMethod.COD,
            payment_status=Order.PaymentStatus.PENDING,
            grand_total=Decimal('700.00'),
        )
        self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_method=Order.PaymentMethod.RAZORPAY,
            payment_status=Order.PaymentStatus.FAILED,
            grand_total=Decimal('900.00'),
        )
        self._create_order(
            order_status=Order.OrderStatus.RETURNED,
            payment_method=Order.PaymentMethod.WALLET,
            payment_status=Order.PaymentStatus.REFUNDED,
            grand_total=Decimal('400.00'),
        )

        ReturnRequest.objects.create(
            order=delivered_order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REFUND,
            reason_type=ReturnRequest.ReturnReason.DAMAGED,
            reason='Screen cracked.',
            status=ReturnRequest.ReturnStatus.PENDING,
        )

        self.client.force_authenticate(user=self.admin)
        res = self.client.get(reverse('admin-dashboard-metrics'))
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.data['data']
        self.assertEqual(data['period'], 'all')
        self.assertEqual(data['revenue']['booked_sales'], '1800.00')
        self.assertEqual(data['revenue']['collected_cash'], '1300.00')
        self.assertEqual(data['revenue']['currency'], 'INR')

        self.assertEqual(data['orders']['total_orders'], 6)
        self.assertEqual(data['orders']['pending_orders'], 2)
        self.assertEqual(data['orders']['in_transit_orders'], 1)
        self.assertEqual(data['orders']['delivered_orders'], 1)
        self.assertEqual(data['orders']['cancelled_orders'], 1)
        self.assertEqual(data['orders']['returned_orders'], 1)

        self.assertEqual(data['customers']['total_customers'], 1)
        self.assertEqual(data['inventory']['low_stock_variants'], 1)
        self.assertEqual(data['inventory']['out_of_stock_variants'], 1)
        self.assertEqual(data['returns']['pending_returns'], 1)

    def test_metrics_period_filtering_today_7d_and_30d(self):
        self._create_order(grand_total=Decimal('1000.00'), days_ago=0)
        self._create_order(grand_total=Decimal('200.00'), days_ago=5)
        self._create_order(grand_total=Decimal('300.00'), days_ago=20)
        self._create_order(grand_total=Decimal('400.00'), days_ago=45)

        self.client.force_authenticate(user=self.admin)
        url = reverse('admin-dashboard-metrics')

        res_today = self.client.get(f"{url}?period=today")
        self.assertEqual(res_today.status_code, status.HTTP_200_OK)
        self.assertEqual(res_today.data['data']['revenue']['booked_sales'], '1000.00')
        self.assertEqual(res_today.data['data']['orders']['total_orders'], 1)

        res_7d = self.client.get(f"{url}?period=7d")
        self.assertEqual(res_7d.status_code, status.HTTP_200_OK)
        self.assertEqual(res_7d.data['data']['revenue']['booked_sales'], '1200.00')
        self.assertEqual(res_7d.data['data']['orders']['total_orders'], 2)

        res_30d = self.client.get(f"{url}?period=30d")
        self.assertEqual(res_30d.status_code, status.HTTP_200_OK)
        self.assertEqual(res_30d.data['data']['revenue']['booked_sales'], '1500.00')
        self.assertEqual(res_30d.data['data']['orders']['total_orders'], 3)

        res_all = self.client.get(f"{url}?period=all")
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)
        self.assertEqual(res_all.data['data']['revenue']['booked_sales'], '1900.00')
        self.assertEqual(res_all.data['data']['orders']['total_orders'], 4)

    def test_sales_chart_timelines_and_net_revenue(self):
        # Valid orders cleanly inside 7d / 30d / 12m windows
        self._create_order(order_status=Order.OrderStatus.CONFIRMED, grand_total=Decimal('1000.00'), days_ago=1)
        self._create_order(order_status=Order.OrderStatus.DELIVERED, grand_total=Decimal('500.00'), days_ago=2)
        self._create_order(order_status=Order.OrderStatus.DELIVERED, grand_total=Decimal('250.00'), days_ago=15)

        # Excluded orders must not affect chart totals
        self._create_order(
            order_status=Order.OrderStatus.CANCELLED,
            payment_status=Order.PaymentStatus.PENDING,
            grand_total=Decimal('999.00'),
            days_ago=1,
        )
        self._create_order(
            order_status=Order.OrderStatus.PENDING,
            payment_status=Order.PaymentStatus.FAILED,
            grand_total=Decimal('888.00'),
            days_ago=1,
        )
        self._create_order(
            order_status=Order.OrderStatus.RETURNED,
            payment_status=Order.PaymentStatus.REFUNDED,
            grand_total=Decimal('777.00'),
            days_ago=1,
        )

        self.client.force_authenticate(user=self.admin)
        url = reverse('admin-dashboard-sales-chart')

        res_week = self.client.get(url)
        self.assertEqual(res_week.status_code, status.HTTP_200_OK)
        self.assertEqual(res_week.data['data']['timeline'], 'week')
        self.assertEqual(len(res_week.data['data']['chart_data']), 7)
        self.assertEqual(res_week.data['data']['summary']['total_revenue'], '1500.00')
        self.assertEqual(res_week.data['data']['summary']['total_orders'], 2)

        res_month = self.client.get(f"{url}?timeline=month")
        self.assertEqual(res_month.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_month.data['data']['chart_data']), 30)
        self.assertEqual(res_month.data['data']['summary']['total_revenue'], '1750.00')
        self.assertEqual(res_month.data['data']['summary']['total_orders'], 3)

        res_year = self.client.get(f"{url}?timeline=year")
        self.assertEqual(res_year.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_year.data['data']['chart_data']), 12)
        self.assertEqual(res_year.data['data']['summary']['total_revenue'], '1750.00')
        self.assertEqual(res_year.data['data']['summary']['total_orders'], 3)

    def test_dashboard_cache_and_signal_invalidation(self):
        self.client.force_authenticate(user=self.admin)
        metrics_url = reverse('admin-dashboard-metrics')
        chart_url = reverse('admin-dashboard-sales-chart')

        self.assertIsNone(cache.get('dashboard:metrics:all'))
        self.assertIsNone(cache.get('dashboard:sales_chart:week'))

        res1 = self.client.get(metrics_url)
        self.assertEqual(res1.status_code, status.HTTP_200_OK)
        self.assertEqual(res1.data['data']['revenue']['booked_sales'], '0.00')
        self.assertIsNotNone(cache.get('dashboard:metrics:all'))

        self.assertEqual(self.client.get(chart_url).status_code, status.HTTP_200_OK)
        self.assertIsNotNone(cache.get('dashboard:sales_chart:week'))

        # Creating an Order triggers post_save cache invalidation
        order = self._create_order(grand_total=Decimal('450.00'))
        self.assertIsNone(cache.get('dashboard:metrics:all'))
        self.assertIsNone(cache.get('dashboard:sales_chart:week'))

        res2 = self.client.get(metrics_url)
        self.assertEqual(res2.data['data']['revenue']['booked_sales'], '450.00')
        self.assertEqual(res2.data['data']['orders']['total_orders'], 1)
        self.assertIsNotNone(cache.get('dashboard:metrics:all'))

        # Creating a ReturnRequest triggers post_save cache invalidation
        ReturnRequest.objects.create(
            order=order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REFUND,
            reason_type=ReturnRequest.ReturnReason.DAMAGED,
            reason='Broken glass.',
            status=ReturnRequest.ReturnStatus.PENDING,
        )
        self.assertIsNone(cache.get('dashboard:metrics:all'))

        res3 = self.client.get(metrics_url)
        self.assertEqual(res3.data['data']['returns']['pending_returns'], 1)
        self.assertIsNotNone(cache.get('dashboard:metrics:all'))

        # Deleting the Order triggers post_delete cache invalidation
        order.delete()
        self.assertIsNone(cache.get('dashboard:metrics:all'))

    def test_inventory_kpis_ignore_soft_deleted_inactive_and_unpublished_variants(self):
        # Soft-deleted product with OOS variant
        deleted_prod = Product.objects.create(
            name='Deleted Analytics Prod',
            category=self.category,
            primary_image='https://example.com/del.jpg',
            gallery_images=['https://example.com/d1.jpg'],
            is_published=True,
            is_deleted=True,
        )
        del_var = ProductVariant.objects.create(
            product=deleted_prod, sku='AN-DEL-0', variant_name='Del', regular_price=Decimal('100.00'), is_active=True
        )
        Inventory.objects.create(variant=del_var, quantity=0, low_stock_threshold=5)

        # Unpublished product with low-stock variant
        unpub_prod = Product.objects.create(
            name='Unpub Analytics Prod',
            category=self.category,
            primary_image='https://example.com/unp.jpg',
            gallery_images=['https://example.com/u1.jpg'],
            is_published=False,
            is_deleted=False,
        )
        unp_var = ProductVariant.objects.create(
            product=unpub_prod, sku='AN-UNP-2', variant_name='Unp', regular_price=Decimal('100.00'), is_active=True
        )
        Inventory.objects.create(variant=unp_var, quantity=2, low_stock_threshold=5)

        # Inactive category with OOS variant
        inactive_cat = Category.objects.create(name='Inactive Analytics Cat', is_active=False)
        inact_cat_prod = Product.objects.create(
            name='InactCat Prod',
            category=inactive_cat,
            primary_image='https://example.com/ic.jpg',
            gallery_images=['https://example.com/ic1.jpg'],
            is_published=True,
        )
        ic_var = ProductVariant.objects.create(
            product=inact_cat_prod, sku='AN-IC-0', variant_name='IC', regular_price=Decimal('100.00'), is_active=True
        )
        Inventory.objects.create(variant=ic_var, quantity=0, low_stock_threshold=5)

        # Inactive variant on active product
        inact_var = ProductVariant.objects.create(
            product=self.product, sku='AN-INACT-0', variant_name='Dead', regular_price=Decimal('100.00'), is_active=False
        )
        Inventory.objects.create(variant=inact_var, quantity=0, low_stock_threshold=5)

        cache.clear()
        self.client.force_authenticate(user=self.admin)
        res = self.client.get(reverse('admin-dashboard-metrics'))
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        inv_kpis = res.data['data']['inventory']
        self.assertEqual(inv_kpis['low_stock_variants'], 1)
        self.assertEqual(inv_kpis['out_of_stock_variants'], 1)

    def test_replacement_orders_keep_revenue_while_refund_returns_remain_excluded(self):
        rep_order = self._create_order(
            order_status=Order.OrderStatus.RETURNED,
            payment_method=Order.PaymentMethod.WALLET,
            payment_status=Order.PaymentStatus.COMPLETED,
            grand_total=Decimal('1000.00'),
        )
        ReturnRequest.objects.create(
            order=rep_order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REPLACEMENT,
            reason_type=ReturnRequest.ReturnReason.DAMAGED,
            reason='Broken glass replacement unit.',
            status=ReturnRequest.ReturnStatus.APPROVED,
        )

        ref_order = self._create_order(
            order_status=Order.OrderStatus.RETURNED,
            payment_method=Order.PaymentMethod.WALLET,
            payment_status=Order.PaymentStatus.REFUNDED,
            grand_total=Decimal('500.00'),
        )
        ReturnRequest.objects.create(
            order=ref_order,
            user=self.customer,
            return_type=ReturnRequest.ReturnType.REFUND,
            reason_type=ReturnRequest.ReturnReason.DAMAGED,
            reason='Broken glass refund unit.',
            status=ReturnRequest.ReturnStatus.APPROVED,
        )

        cache.clear()
        self.client.force_authenticate(user=self.admin)
        metrics_res = self.client.get(reverse('admin-dashboard-metrics'))
        self.assertEqual(metrics_res.status_code, status.HTTP_200_OK)
        self.assertEqual(metrics_res.data['data']['revenue']['booked_sales'], '1000.00')
        self.assertEqual(metrics_res.data['data']['revenue']['collected_cash'], '1000.00')
        self.assertEqual(metrics_res.data['data']['orders']['returned_orders'], 2)

        chart_res = self.client.get(f"{reverse('admin-dashboard-sales-chart')}?timeline=week")
        self.assertEqual(chart_res.status_code, status.HTTP_200_OK)
        self.assertEqual(chart_res.data['data']['summary']['total_revenue'], '1000.00')
        self.assertEqual(chart_res.data['data']['summary']['total_orders'], 1)
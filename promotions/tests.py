from datetime import timedelta
from decimal import Decimal
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from promotions.models import Coupon, CouponUsage
from users.models import User


@override_settings(ALLOWED_HOSTS=['*'])
class PromotionsAPITestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            email='promo.admin@example.com',
            name='Promo Admin',
            password='Password123!',
            role=User.Role.ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='promo.customer@example.com',
            name='Promo Customer',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        self.now = timezone.now()

    def test_coupon_crud_and_deactivate(self):
        self.client.force_authenticate(user=self.admin)
        create_url = reverse('admin-coupon-list-create')
        payload = {
            'code': 'save20',
            'discount_type': 'PERCENTAGE',
            'discount_value': '20.00',
            'min_order_amount': '500.00',
            'max_discount_amount': '300.00',
            'start_date': (self.now - timedelta(days=1)).isoformat(),
            'end_date': (self.now + timedelta(days=30)).isoformat(),
            'usage_limit': 50,
            'per_usage_limit': 2,
            'is_active': True,
        }
        res = self.client.post(create_url, payload, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        coupon_id = res.data['data']['id']
        self.assertEqual(res.data['data']['code'], 'SAVE20')

        detail_url = reverse('admin-coupon-detail', kwargs={'pk': coupon_id})
        self.assertEqual(self.client.get(detail_url).status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.patch(detail_url, {'usage_limit': 100}, format='json').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.delete(detail_url).status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.delete(detail_url).status_code, status.HTTP_400_BAD_REQUEST)

    def test_zero_and_invalid_coupon_values_rejected(self):
        """Regression for Bug #1: Decimal('0.00') must fail validation on POST and PATCH."""
        self.client.force_authenticate(user=self.admin)
        create_url = reverse('admin-coupon-list-create')

        for dtype in ('PERCENTAGE', 'FLAT'):
            res = self.client.post(
                create_url,
                {
                    'code': f'ZERO_{dtype}',
                    'discount_type': dtype,
                    'discount_value': '0.00',
                    'start_date': (self.now - timedelta(days=1)).isoformat(),
                    'end_date': (self.now + timedelta(days=10)).isoformat(),
                },
                format='json',
            )
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn('discount_value', res.data['errors'])

        coupon = Coupon.objects.create(
            code='VALID250',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('250.00'),
            start_date=self.now - timedelta(days=1),
            end_date=self.now + timedelta(days=10),
        )
        detail_url = reverse('admin-coupon-detail', kwargs={'pk': coupon.id})
        patch_zero = self.client.patch(detail_url, {'discount_value': '0.00'}, format='json')
        self.assertEqual(patch_zero.status_code, status.HTTP_400_BAD_REQUEST)

        patch_cross = self.client.patch(detail_url, {'discount_type': 'PERCENTAGE'}, format='json')
        self.assertEqual(patch_cross.status_code, status.HTTP_400_BAD_REQUEST)

    def test_customer_eligible_coupons_and_usage_limit_status(self):
        active = Coupon.objects.create(
            code='ACTIVE10',
            discount_type=Coupon.DiscountType.PERCENTAGE,
            discount_value=Decimal('10.00'),
            start_date=self.now - timedelta(days=1),
            end_date=self.now + timedelta(days=10),
            usage_limit=10,
            per_usage_limit=1,
            is_active=True,
        )
        Coupon.objects.create(
            code='EXPIRED50',
            discount_type=Coupon.DiscountType.FLAT,
            discount_value=Decimal('50.00'),
            start_date=self.now - timedelta(days=20),
            end_date=self.now - timedelta(days=1),
            is_active=True,
        )

        url = reverse('customer-eligible-coupons')
        self.client.force_authenticate(user=self.customer)
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.data['results']), 1)
        self.assertTrue(res.data['results'][0]['is_eligible'])

        CouponUsage.objects.create(coupon=active, user=self.customer, discount_applied=Decimal('50.00'))
        res_after = self.client.get(url)
        self.assertFalse(res_after.data['results'][0]['is_eligible'])

    def test_promotions_rbac(self):
        self.assertEqual(self.client.get(reverse('customer-eligible-coupons')).status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get(reverse('admin-coupon-list-create')).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get(reverse('customer-eligible-coupons')).status_code, status.HTTP_403_FORBIDDEN)
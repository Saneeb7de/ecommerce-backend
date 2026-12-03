from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.db import models
from django.utils import timezone

class Coupon(models.Model):
    """Promotional Coupons. Supports percenrage and flat discounts, 
    minimum spend rules, expiration dates, glaobel / per-usage limits"""

    class DiscountType(models.TextChoices):
        PERCENTAGE = 'PERCENTAGE', 'Percentage (%)'
        FLAT = 'FLAT', 'Flat Amount (₹)'

    code = models.CharField(max_length=50, unique=True, db_index=True)
    discount_type = models.CharField(max_length=20, choices=DiscountType.choices, default=DiscountType.PERCENTAGE)
    discount_value = models.DecimalField(max_digits=12, decimal_places=2)
    min_order_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    max_discount_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, help_text="Maximum discount cap for percentage discounts.")
    start_date = models.DateTimeField(default=timezone.now)
    end_date = models.DateTimeField()
    usage_limit = models.PositiveIntegerField(default=100, help_text="Total times this coupon can be redeemed across all customers")
    per_usage_limit = models.PositiveIntegerField(default=1, help_text="Maximum times a single customer can redeem this coupon.")
    times_used = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'coupons'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.code} ({self.discount_type}: {self.discount_value})"

    def is_valid_for_cart(self, user, subtotal):
        """validates if coupon is active. within date window, meets min spend, and user limit."""
        now = timezone.now()
        if not self.is_active:
            return False, "this coupon is no longer active"
        if now < self.start_date:
            return False, "this coupon is not active yet"
        if now > self.end_date:
            return False, "This coupon has expired."
        if subtotal < self.min_order_amount:
            return False, f"Minimum spend of ₹{self.min_order_amount} required to use this coupon."
        if self.times_used >= self.usage_limit:
            return False, "This coupon has reached its maximum global usage limit."

        user_usages = self.usages.filter(user=user).count()
        if user_usages >= self.per_usage_limit:
            return False, f"You have already redeemed this coupon the maximum allowed times ({self.per_usage_limit})"

        return True, "Coupon is valid"

    def calculate_discount(self, subtotal):
        """Calculates discount amount respecting maximum discount caps."""
        if self.discount_type == self.DiscountType.PERCENTAGE:
            discount = (subtotal * (self.discount_value / Decimal('100.00'))).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            if self.max_discount_amount:
                discount = min(discount, self.max_discount_amount)
            return discount
        elif self.discount_type == self.DiscountType.FLAT:
            return min(self.discount_value, subtotal)
        return Decimal('0.00')


class CouponUsage(models.Model):
    """Audit log tracking each time a customer redeems a coupon on an Order."""

    coupon = models.ForeignKey(Coupon, on_delete=models.CASCADE, related_name='usages')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='coupon_usages')
    order = models.ForeignKey('orders.Order', on_delete=models.CASCADE, related_name='coupon_usages', null=True, blank=True)
    discount_applied = models.DecimalField(max_digits=10, decimal_places=2)
    used_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'coupon_usages'
        ordering = ['-used_at']

    def __str__(self):
        return f"{self.user.email} used {self.coupon.code} (-₹{self.discount_applied})"
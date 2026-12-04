from decimal import Decimal

from django.db import models
from django.utils import timezone
from rest_framework import serializers

from .models import Coupon, CouponUsage

class CouponSerializer(serializers.ModelSerializer):
    discount_value = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)
    min_order_amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True, required=False, default=Decimal('0.00'))
    max_discount_amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True, required=False, allow_null=True)

    class Meta:
        model = Coupon
        fields = '__all__'
        read_only_fields = ['id', 'times_used', 'created_at']

    def validate_code(self, value):
        cleaned = value.strip().upper()
        if not cleaned:
            raise serializers.ValidationError("Coupon code cannot be empty.")

        queryset = Coupon.objects.filter(code=cleaned)
        if self.instance:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError(f"Coupon code '{cleaned}' already exists.")

        return cleaned

    def validate(self, attrs):
        start_date = attrs['start_date'] if 'start_date' in attrs else (self.instance.start_date if self.instance else timezone.now())
        end_date = attrs['end_date'] if 'end_date' in attrs else (self.instance.end_date if self.instance else None)

        if end_date and start_date and end_date <= start_date:
            raise serializers.ValidationError({"end_date": "Coupon end date must be strictly after the start date."})

        discount_type = attrs['discount_type'] if 'discount_type' in attrs else (self.instance.discount_type if self.instance else Coupon.DiscountType.PERCENTAGE)
        discount_value = attrs['discount_value'] if 'discount_value' in attrs else (self.instance.discount_value if self.instance else None)

        if discount_value is not None:
            if discount_value <= Decimal('0.00'):
                raise serializers.ValidationError({"discount_value": "Discount value must be greater than zero."})
            if discount_type == Coupon.DiscountType.PERCENTAGE and discount_value > Decimal('100.00'):
                raise serializers.ValidationError({"discount_value": "Percentage discount cannot exceed 100%."})

        usage_limit = attrs.get('usage_limit', getattr(self.instance, 'usage_limit', 100))
        per_usage_limit = attrs.get('per_usage_limit', getattr(self.instance, 'per_usage_limit', 1))

        if per_usage_limit > usage_limit:
            raise serializers.ValidationError({"per_usage_limit": "Per-user usage limit cannot exceed the global usage limit."})

        min_order_amount = attrs.get('min_order_amount', getattr(self.instance, 'min_order_amount', Decimal('0.00')))
        max_discount_amount = attrs.get('max_discount_amount', getattr(self.instance, 'max_discount_amount', None))
        if min_order_amount is not None and min_order_amount < Decimal('0.00'):
            raise serializers.ValidationError({"min_order_amount": "Minimum order amount cannot be negative."})
        if max_discount_amount is not None and max_discount_amount <= Decimal('0.00'):
            raise serializers.ValidationError({"max_discount_amount": "Maximum discount cap must be greater than zero."})
        if usage_limit < 1 or per_usage_limit < 1:
            raise serializers.ValidationError({"usage_limit": "Usage limits must be at least 1."})

        return attrs


class CouponUsageSerializer(serializers.ModelSerializer):
    customer_email = serializers.EmailField(source='user.email', read_only=True)
    order_number = serializers.CharField(source='order.order_number', read_only=True, default=None)
    discount_applied = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)

    class Meta:
        model = CouponUsage
        fields = ['id', 'customer_email', 'order_number', 'discount_applied', 'used_at']


class AdminCouponDetailSerializer(serializers.ModelSerializer):
    discount_value = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)
    min_order_amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)
    max_discount_amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True, allow_null=True)
    total_discount_given = serializers.SerializerMethodField()
    recent_usages = serializers.SerializerMethodField()

    class Meta:
        model = Coupon
        fields = '__all__'

    def get_total_discount_given(self, obj):
        total = obj.usages.aggregate(total=models.Sum('discount_applied'))['total']
        return str(total or Decimal('0.00'))

    def get_recent_usages(self, obj):
        recent = obj.usages.select_related('user', 'order').order_by('-used_at')[:10]
        return CouponUsageSerializer(recent, many=True).data


class CustomerCouponSerializer(serializers.ModelSerializer):
    """
    Sanitized public view for Shoppers with personalized eligibility checks.
    """
    # Only dynamic, per-user fields need explicit definition:
    user_usage_count = serializers.SerializerMethodField()
    is_eligible = serializers.SerializerMethodField()

    class Meta:
        model = Coupon
        fields = [
            'id', 'code', 'discount_type', 'discount_value',
            'min_order_amount', 'max_discount_amount',
            'start_date', 'end_date', 'per_usage_limit',
            'user_usage_count', 'is_eligible'
        ]

    def get_user_usage_count(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            if not hasattr(obj, '_cached_user_usage'):
                obj._cached_user_usage = obj.usages.filter(user=request.user).count()
            return obj._cached_user_usage
        return 0

    def get_is_eligible(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            usage_count = self.get_user_usage_count(obj)
            return usage_count < obj.per_usage_limit
        return True

from django.contrib import admin

from promotions.models import Coupon, CouponUsage

# Register your models here.
class CouponUsageInline(admin.TabularInline):
    model = CouponUsage
    extra = 0
    can_delete = False
    readonly_fields = ('user', 'order', 'discount_applied', 'used_at')


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = (
        'code',
        'discount_type',
        'discount_value',
        'min_order_amount',
        'times_used',
        'usage_limit',
        'is_active',
        'end_date',
    )
    list_filter = ('discount_type', 'is_active', 'start_date', 'end_date')
    search_fields = ('code',)
    readonly_fields = ('times_used', 'created_at')
    inlines = [CouponUsageInline]
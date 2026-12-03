from django.contrib import admin

from returns.models import ReturnRequest

# Register your models here.
@admin.register(ReturnRequest)
class ReturnRequestAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'order',
        'user',
        'return_type',
        'reason_type',
        'status',
        'created_at',
    )
    list_filter = ('status', 'return_type', 'reason_type', 'created_at')
    search_fields = ('order__order_number', 'user__email', 'reason')
    readonly_fields = ('order', 'user', 'created_at', 'reviewed_at')
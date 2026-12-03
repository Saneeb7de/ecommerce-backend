from django.contrib import admin

from wallet.models import Wallet, WalletTransaction

class WalletTransactionInline(admin.TabularInline):
    """Immutable audit trail of credit/debit movements."""
    model = WalletTransaction
    extra = 0
    can_delete = False
    readonly_fields = (
        'amount',
        'transaction_type',
        'source',
        'description',
        'reference_id',
        'balance_after',
        'created_at',
    )


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ('user', 'balance', 'is_active', 'updated_at')
    search_fields = ('user__email', 'user__name')
    readonly_fields = ('created_at', 'updated_at')
    inlines = [WalletTransactionInline]
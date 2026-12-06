from decimal import Decimal
from django.conf import settings
from django.db import models
from rest_framework.exceptions import ValidationError

class Wallet(models.Model):
    """
    Customer In-App Store Wallet.
    Supports atomic credits (returns/refunds/top-ups) and debits (order payments).
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wallet')
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'wallets'
        verbose_name = 'Wallet'
        verbose_name_plural = 'Wallets'

    def __str__(self):
        return f"Wallet ({self.user.email}) - ₹{self.balance}"

    def credit(self, amount, source, description='', reference_id=''):
        """ Atomically credits money to wallet and records an immutable ledger entry."""

        if amount <= 0:
            raise ValidationError("Credit amount must be greater than zero.")

        self.balance += amount
        self.save(update_fields=['balance', 'updated_at'])

        return WalletTransaction.objects.create(
            wallet=self,
            amount=amount,
            transaction_type=WalletTransaction.TransactionType.CREDIT,
            source=source,
            description=description,
            reference_id=reference_id,
            balance_after=self.balance
        )

    def debit(self, amount, source, description='', reference_id=''):
        """Atomically debits money from wallet to pay for an order."""
        if amount <= 0:
            raise ValidationError("Debit amount must be greater than zero")
        if not self.is_active:
            raise ValidationError("Your wallet is currently inactive.")
        if self.balance < amount:
            raise ValidationError(f"Insufficient wallet balance. Available: ₹{self.balance}, Required: ₹{amount}")
        self.balance -= amount
        self.save(update_fields=['balance', 'updated_at'])
        return WalletTransaction.objects.create(
            wallet=self,
            amount=amount,
            transaction_type=WalletTransaction.TransactionType.DEBIT,
            source=source,
            description=description,
            reference_id=reference_id,
            balance_after=self.balance
        )

class WalletTransaction(models.Model):
    """Double entry immutable audit ledger for every wallet movement."""
    class TransactionType(models.TextChoices):
        CREDIT = 'CREDIT', 'Credit (+)'
        DEBIT = 'DEBIT', 'Debit (-)'

    class TransactionSource(models.TextChoices):
        TOP_UP = 'TOP_UP', 'Wallet Top-Up'
        ORDER_PAYMENT = 'ORDER_PAYMENT', 'Order Payment'
        ORDER_REFUND = 'ORDER_REFUND', 'Order Refund / Return'
        ADMIN_ADJUSTMENT = 'ADMIN_ADJUSTMENT', 'Admin Adjustment'

    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name='transactions')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    transaction_type = models.CharField(max_length=10, choices=TransactionType.choices)
    source = models.CharField(max_length=30, choices=TransactionSource.choices)
    description = models.CharField(max_length=255, blank=True, null=True)
    reference_id = models.CharField(max_length=100, blank=True, null=True, db_index=True)
    balance_after = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'wallet_transactions'
        ordering = ['-created_at']

    def __str__(self):
        sign = '+' if self.transaction_type == self.TransactionType.CREDIT else '-'
        return f"{self.wallet.user.email}: {sign}₹{self.amount} ({self.source})"
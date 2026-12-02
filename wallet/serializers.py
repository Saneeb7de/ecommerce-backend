from decimal import Decimal

from rest_framework import serializers

from orders.models import Wallet, WalletTransaction


class WalletTransactionSerializer(serializers.ModelSerializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)
    balance_after = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)

    class Meta:
        model = WalletTransaction
        fields = ['id', 'amount', 'transaction_type', 'source', 'description', 'reference_id', 'balance_after', 'created_at']

class WalletBalanceSerializer(serializers.ModelSerializer):
    balance = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)
    class Meta:
        model = Wallet
        fields = ['balance', 'is_active', 'updated_at']

class WalletTopUpCreateOrderSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('10.00'))

class WalletTopUpVerifySerializer(serializers.Serializer):
    razorpay_order_id = serializers.CharField(required=True)
    razorpay_payment_id = serializers.CharField(required=True)
    razorpay_signature = serializers.CharField(required=True)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, min_value=Decimal('10.00'))

class AdminWalletTransactionSerializer(serializers.ModelSerializer):
    user_id = serializers.IntegerField(source='wallet.user.id', read_only=True)
    customer_email = serializers.EmailField(source='wallet.user.email', read_only=True)
    customer_name = serializers.CharField(source='wallet.user.name', read_only=True)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)
    balance_after = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=True)

    class Meta:
        model = WalletTransaction
        fields = [
            'id', 'user_id', 'customer_email', 'customer_name', 'amount', 'transaction_type',
            'source', 'description', 'reference_id', 'balance_after', 'created_at' 
        ]
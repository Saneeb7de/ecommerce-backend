from rest_framework import serializers

from orders.models import ReturnRequest
from orders.serializers import OrderDetailSerializer

class ReturnRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReturnRequest
        exclude = ['order', 'user']
        read_only_fields = ['id', 'status', 'admin_notes', 'created_at', 'reviewed_at']

class ReturnRequestCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReturnRequest
        fields = ['return_type', 'reason_type', 'reason']

    def validate_reason(self, value):
        if not value or len(value.strip()) < 10:
            raise serializers.ValidationError("Please provide a detailed explanation (minimum 10 characters).")

        return value.strip()

class AdminReturnModerateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[ReturnRequest.ReturnStatus.APPROVED, ReturnRequest.ReturnStatus.REJECTED])
    admin_notes = serializers.CharField(required=False, allow_blank=True, max_length=500)
    restock = serializers.BooleanField(required=False, default=None)




class AdminReturnRequestListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for Admin Return Queue."""
    order_id = serializers.IntegerField(source='order.id', read_only=True)
    order_number = serializers.CharField(source='order.order_number', read_only=True)
    customer_email = serializers.EmailField(source='user.email', read_only=True)
    customer_name = serializers.CharField(source='user.name', read_only=True)
    order_grand_total = serializers.DecimalField(source='order.grand_total', max_digits=12, decimal_places=2, coerce_to_string=True, read_only=True)
    return_type_display = serializers.CharField(source='get_return_type_display', read_only=True)
    reason_type_display = serializers.CharField(source='get_reason_type_display', read_only=True)

    class Meta:
        model = ReturnRequest
        fields = [
            'id', 'order_id', 'order_number', 'customer_email', 'customer_name',
            'order_grand_total', 'return_type', 'return_type_display',
            'reason_type', 'reason_type_display', 'status', 'created_at', 'reviewed_at'
        ]


class AdminReturnRequestDetailSerializer(serializers.ModelSerializer):
    """Comprehensive serializer for Admin to inspect return claims with full order context."""
    order_id = serializers.IntegerField(source='order.id', read_only=True)
    order_number = serializers.CharField(source='order.order_number', read_only=True)
    customer_email = serializers.EmailField(source='user.email', read_only=True)
    customer_name = serializers.CharField(source='user.name', read_only=True)
    recipient_phone = serializers.SerializerMethodField()
    order = OrderDetailSerializer(read_only=True)
    return_type_display = serializers.CharField(source='get_return_type_display', read_only=True)
    reason_type_display = serializers.CharField(source='get_reason_type_display', read_only=True)

    class Meta:
        model = ReturnRequest
        fields = [
            'id', 'order_id', 'order_number', 'customer_email', 'customer_name', 'recipient_phone',
            'return_type', 'return_type_display', 'reason_type', 'reason_type_display',
            'reason', 'status', 'admin_notes', 'created_at', 'reviewed_at', 'order'
        ]

    def get_recipient_phone(self, obj):
        # Safely extracts phone_number from the frozen shipping address snapshot
        if obj.order and isinstance(obj.order.shipping_address_snapshot, dict):
            return obj.order.shipping_address_snapshot.get('phone_number', '')
        return ''
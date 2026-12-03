from django.conf import settings
from django.db import models

class ReturnRequest(models.Model):
    class ReturnStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pending Review'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'
    
    class ReturnType(models.TextChoices):
        REFUND = 'REFUND', 'Return & Refund to Wallet'
        REPLACEMENT = 'REPLACEMENT', 'Replacement Unit'

    class ReturnReason(models.TextChoices):
        DAMAGED = 'DAMAGED', 'Damaged in transit'
        DEFECTIVE = 'DEFECTIVE', 'Defective / Not functioning'
        WRONG_ITEM = 'WRONG_ITEM', 'Wrong product delivered'
        SIZE_FIT = 'SIZE_FIT', 'Size / Fit issue'
        CHANGED_MIND = 'CHANGED_MIND', 'Changed mind / Not needed'
        OTHER = 'OTHER', 'Other reason'

    order = models.OneToOneField('orders.Order', on_delete=models.CASCADE, related_name='return_request')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='return_requests')
    return_type = models.CharField(max_length=20, choices=ReturnType.choices, default=ReturnType.REFUND)
    reason_type = models.CharField(max_length=30, choices=ReturnReason.choices, default=ReturnReason.DAMAGED)
    reason = models.TextField(help_text="Mandatory reason for return request.")
    status = models.CharField(max_length=20, choices=ReturnStatus.choices, default=ReturnStatus.PENDING, db_index=True)
    admin_notes = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        db_table = 'order_return_requests'
        ordering = ['-created_at']

    def __str__(self):
        return f"Return for {self.order.order_number} - {self.status}"
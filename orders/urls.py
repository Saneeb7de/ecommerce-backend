from django.urls import path
from .views import (
    CheckoutPreviewView, OrderCreateListView, OrderDetailView, OrderCancelView, OrderInvoiceView, OrderTrackingView,
    RazorpayVerifyPaymentView, RazorpayRetryPaymentView, AdminOrderListView, AdminOrderDetailView,AdminOrderStatusUpdateView,
)

urlpatterns = [
    path('orders/checkout-preview', CheckoutPreviewView.as_view(), name='order-checkout-preview'),
    path('orders', OrderCreateListView.as_view(), name='order-create-list'),
    path('orders/<str:identifier>', OrderDetailView.as_view(), name='order-detail'),
    path('orders/<str:identifier>/cancel', OrderCancelView.as_view(), name='order-cancel'),
    path('orders/<str:identifier>/tracking', OrderTrackingView.as_view(), name='order-tracking'),
    path('orders/<str:identifier>/verify-payment', RazorpayVerifyPaymentView.as_view(), name='order-verify-payment'),
    path('orders/<str:identifier>/retry-payment', RazorpayRetryPaymentView.as_view(), name='order-retry-payment'),
    path('admin/orders', AdminOrderListView.as_view(), name='admin-order-list'),
    path('admin/orders/<int:pk>', AdminOrderDetailView.as_view(), name='admin-order-detail'),
    path('admin/orders/<int:pk>/status', AdminOrderStatusUpdateView.as_view(), name='admin-order-status-update'),
    path('orders/<str:identifier>/invoice', OrderInvoiceView.as_view(), name='order-invoice')
]
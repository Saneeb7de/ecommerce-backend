from django.urls import path
from .views import (
    AdminDashboardMetricsView, AdminDashboardSalesChartView, CheckoutPreviewView, OrderCreateListView, OrderDetailView,
    OrderCancelView, OrderInvoiceView, OrderTrackingView, OrderReturnRequestView, RazorpayVerifyPaymentView,
    RazorpayRetryPaymentView, AdminOrderListView, AdminOrderDetailView,AdminOrderStatusUpdateView,
    AdminReturnModerateView, AdminReturnRequestListView, AdminReturnRequestDetailView
)

urlpatterns = [
    path('orders/checkout-preview', CheckoutPreviewView.as_view(), name='order-checkout-preview'),
    path('orders', OrderCreateListView.as_view(), name='order-create-list'),
    path('orders/<str:identifier>', OrderDetailView.as_view(), name='order-detail'),
    path('orders/<str:identifier>/cancel', OrderCancelView.as_view(), name='order-cancel'),
    path('orders/<str:identifier>/tracking', OrderTrackingView.as_view(), name='order-tracking'),
    path('orders/<str:identifier>/return', OrderReturnRequestView.as_view(), name='order-return'),
    path('orders/<str:identifier>/verify-payment', RazorpayVerifyPaymentView.as_view(), name='order-verify-payment'),
    path('orders/<str:identifier>/retry-payment', RazorpayRetryPaymentView.as_view(), name='order-retry-payment'),
    path('admin/orders', AdminOrderListView.as_view(), name='admin-order-list'),
    path('admin/orders/<int:pk>', AdminOrderDetailView.as_view(), name='admin-order-detail'),
    path('admin/orders/<int:pk>/status', AdminOrderStatusUpdateView.as_view(), name='admin-order-status-update'),
    path('admin/returns/<int:pk>/status', AdminReturnModerateView.as_view(), name='admin-return-moderate'),
    path('admin/returns', AdminReturnRequestListView.as_view(), name='admin-return-list'),
    path('admin/returns/<int:pk>', AdminReturnRequestDetailView.as_view(), name='admin-return-detail'),
    path('orders/<str:identifier>/invoice', OrderInvoiceView.as_view(), name='order-invoice'),
    path('admin/dashboard/metrics', AdminDashboardMetricsView.as_view(), name='admin-dashboard-metrics'),
    path('admin/dashboard/sales-chart', AdminDashboardSalesChartView.as_view(), name='admin-dashboard-sales-chart'),
]
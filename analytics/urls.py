from django.urls import path
from .views import AdminDashboardMetricsView, AdminDashboardSalesChartView
urlpatterns = [
    path('admin/dashboard/metrics', AdminDashboardMetricsView.as_view(), name='admin-dashboard-metrics'),
    path('admin/dashboard/sales-chart', AdminDashboardSalesChartView.as_view(), name='admin-dashboard-sales-chart'),
]
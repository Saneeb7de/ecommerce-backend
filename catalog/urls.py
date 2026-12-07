from django.urls import path
from .views import (
    AdminImageUploadView,
    CustomerCategoryListView,
    CustomerProductListView,
    CustomerFeaturedProductsView,
    CustomerProductDetailView,
    AdminCategoryListCreateView,
    AdminCategoryDetailView,
    AdminProductListCreateView,
    AdminProductDetailView,
    AdminProductVariantListCreateView,
    AdminProductVariantDetailView,
    AdminInventoryStockAdjustView,
    AdminInventoryTransactionListView,
)

urlpatterns = [
    path('catalog/categories/', CustomerCategoryListView.as_view(), name='customer-category-list'),
    path('catalog/products/', CustomerProductListView.as_view(), name='customer-product-list'),

    path('catalog/products/featured/', CustomerFeaturedProductsView.as_view(), name='customer-featured-products'),
    path('catalog/products/<slug:slug>/', CustomerProductDetailView.as_view(), name='customer-product-detail'),

    path('admin/categories/', AdminCategoryListCreateView.as_view(), name='admin-category-list-create'),
    path('admin/categories/<int:pk>/', AdminCategoryDetailView.as_view(), name='admin-category-detail'),

    path('admin/products/', AdminProductListCreateView.as_view(), name='admin-product-list-create'),
    path('admin/products/<int:pk>/', AdminProductDetailView.as_view(), name='admin-product-detail'),

    path('admin/products/<int:product_id>/variants/', AdminProductVariantListCreateView.as_view(), name='admin-product-variant-create'),
    path('admin/variants/<int:pk>/', AdminProductVariantDetailView.as_view(), name='admin-variant-detail'),

    path('admin/inventory/adjust/', AdminInventoryStockAdjustView.as_view(), name='admin-inventory-adjust'),
    path('admin/inventory/transactions/', AdminInventoryTransactionListView.as_view(), name='admin-inventory-transactions'),
    
    path('admin/uploads/image/', AdminImageUploadView.as_view(), name='admin-image-upload'),
]
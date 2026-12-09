from rest_framework import serializers
from django.utils.text import slugify
from decimal import Decimal

from .models import Category, Product, ProductVariant, Inventory, InventoryTransaction

class CategorySerializer(serializers.ModelSerializer):
    parent_name = serializers.CharField(source='parent.name', read_only=True, default=None)

    class Meta:
        model = Category
        fields = ['id', 'name', 'slug', 'description', 'parent', 'parent_name', 'image_url', 'is_active', 'created_at', 'updated_at']
        read_only_fields = ['id', 'slug', 'created_at', 'updated_at']

    def validate_name(self, value):
        slug = slugify(value)
        if not slug:
            raise serializers.ValidationError("Category name must contain letters or numbers.")
        qs = Category.objects.filter(slug=slug)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(f"A category with the name '{value}' already exists.")
        return value
    def validate_parent(self, value):
        if self.instance and value:
            if value.pk == self.instance.pk:
                raise serializers.ValidationError("A category cannot be its own parent")
            seen = {self.instance.pk}
            ancestor = value
            while ancestor is not None:
                if ancestor.pk in seen:
                    raise serializers.ValidationError("Circular category hierarchy is not allowed.")
                seen.add(ancestor.pk)
                ancestor = ancestor.parent
        return value

class CategoryTreeSerializer(serializers.ModelSerializer):
    children = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ['id', 'name', 'slug', 'description', 'image_url', 'is_active', 'children']

    def get_children(self, obj):
        # Only return active children to public customers
        active_children = obj.children.filter(is_active=True)
        return CategoryTreeSerializer(active_children, many=True).data



# Inventory serializers

class InventorySerializer(serializers.ModelSerializer):
    available_quantity = serializers.SerializerMethodField()
    is_in_stock = serializers.SerializerMethodField()
    is_low_stock = serializers.SerializerMethodField()

    class Meta:
        model = Inventory
        fields = ['quantity', 'reserved_quantity', 'low_stock_threshold', 'available_quantity', 'is_in_stock', 'is_low_stock', 'updated_at']
        read_only_fields = ['quantity', 'reserved_quantity', 'low_stock_threshold', 'updated_at']

    def get_available_quantity(self, obj):
        return obj.available_quantity

    def get_is_in_stock(self, obj):
        return obj.is_in_stock

    def get_is_low_stock(self, obj):
        return obj.is_low_stock

class InventoryTransactionSerializer(serializers.ModelSerializer):
    variant_sku = serializers.CharField(source='inventory.variant.sku', read_only=True)

    class Meta:
        model = InventoryTransaction
        fields = ['id', 'variant_sku', 'transaction_type', 'quantity', 'balance_after', 'reference_id', 'description', 'created_at']
        read_only_fields = ['id', 'transaction_type', 'quantity', 'balance_after', 'reference_id', 'description', 'created_at']


# product variant serializers
class ProductVariantSerializer(serializers.ModelSerializer):
    effective_price = serializers.SerializerMethodField()
    inventory = InventorySerializer(read_only=True)

    class Meta:
        model = ProductVariant
        fields = ['id', 'sku', 'variant_name', 'attributes', 'regular_price', 'sale_price', 'effective_price', 'is_active', 'inventory', 'created_at', 'updated_at']
        read_only_fields = ['id', 'effective_price', 'created_at', 'updated_at']

    def get_effective_price(self, obj):
        return str(obj.effective_price)  # Decimal → string for safe JSON


class ProductVariantWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductVariant
        fields = ['sku', 'variant_name', 'attributes', 'regular_price', 'sale_price', 'is_active']

    def validate(self, data):
        sale_price = data.get('sale_price')
        regular_price = data.get('regular_price')

        # On partial update (PATCH), if a price wasn't sent, use the existing database value
        if self.instance:
            if 'sale_price' not in data:
                sale_price = self.instance.sale_price
            if 'regular_price' not in data:
                regular_price = self.instance.regular_price
        if regular_price is not None and regular_price <= Decimal('0.00'):
            raise serializers.ValidationError({"regular_price": "Regular price must be greater than zero."})
        if sale_price is not None and sale_price < Decimal('0.00'):
            raise serializers.ValidationError({"sale_price": "Sale price cannot be negative."})
        
        if sale_price is not None and regular_price is not None and sale_price > regular_price:
            raise serializers.ValidationError({"sale_price": "Sale price cannot be greater than regular price."})
        return data
    



# product serializer
class ProductListSerializer(serializers.ModelSerializer):

    category_name = serializers.CharField(source='category.name', read_only=True)
    starting_price = serializers.SerializerMethodField()
    is_in_stock = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = ['id', 'name', 'slug', 'brand', 'category_name', 'primary_image', 'is_featured', 'starting_price', 'is_in_stock']

    def get_starting_price(self, obj):
        # 🚀 1. Instant read from Postgres SQL annotation (0 extra queries):
        if hasattr(obj, 'calculated_min_price') and obj.calculated_min_price is not None:
            return str(obj.calculated_min_price)
        # 2. In-memory evaluation using prefetched variants (0 extra queries):
        active_variants = [v for v in obj.variants.all() if v.is_active]
        if not active_variants:
            return None
        return str(min(v.effective_price for v in active_variants))
    def get_is_in_stock(self, obj):
        return any(
            v.is_active and hasattr(v, 'inventory') and v.inventory.available_quantity > 0
            for v in obj.variants.all()
        )


class ProductDetailSerializer(serializers.ModelSerializer):
    category = CategorySerializer(read_only=True)  # <-- Keeps it lightweight & fast
    variants = serializers.SerializerMethodField()
    class Meta:
        model = Product
        exclude = ['is_deleted']

    def get_variants(self, obj):
        active_variants = [v for v in obj.variants.all() if v.is_active]
        return ProductVariantSerializer(active_variants, many=True).data


class ProductCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ['name', 'category', 'brand', 'short_description', 'description', 'primary_image', 'gallery_images', 'is_featured', 'is_published', 'is_deleted']
        validators = []

    def validate_gallery_images(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("gallery images must be a JSON array of URL strings.")
        if len(value) < 2:
            raise serializers.ValidationError("A product must have at least 2 gallery images. (plus 1 primary_image = minimum 3 photos total).")
        for url in value:
            if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
                raise serializers.ValidationError(f"Each gallery image must be a valid URL string. Got: {url!r}")
        return value

    def validate(self, data):
        if not self.instance and data.get('is_deleted'):
            raise serializers.ValidationError({"is_deleted": "Cannot create a product with is_deleted=True."})
        
        name = data.get('name')
        if name:
            slug = slugify(name)
            if not slug:
                raise serializers.ValidationError({"name": "Product name must contain letters or numbers."})
            name_qs = Product.objects.filter(name=name, is_deleted=False)
            slug_qs = Product.objects.filter(slug=slug)
            if self.instance:
                name_qs = name_qs.exclude(pk=self.instance.pk)
                slug_qs = slug_qs.exclude(pk=self.instance.pk)
            if name_qs.exists() or slug_qs.exists():
                raise serializers.ValidationError({"name": f"A product with the name '{name}' already exists."})

        elif self.instance and data.get('is_deleted') is False:
            # Restoring via PATCH without 'name' must still satisfy unique_active_product_name
            if Product.objects.filter(name=self.instance.name, is_deleted=False).exclude(pk=self.instance.pk).exists():
                raise serializers.ValidationError({"name": f"A product with the name '{self.instance.name}' already exists."})
            
        # Enforce 3-photo rule even when gallery_images is omitted on POST
        if not self.instance:
            gallery = data.get('gallery_images')
            if not gallery or len(gallery) < 2:
                raise serializers.ValidationError({
                    "gallery_images": "A product must have at least 2 gallery images (plus 1 primary_image = minimum 3 photos total)."
                })
        # Prevent attaching a product to a soft-deleted/inactive category
        category = data.get('category')
        if category and not category.is_active:
            raise serializers.ValidationError({"category": "Cannot assign a product to an inactive category."})
        return data

class AdminProductDetailSerializer(serializers.ModelSerializer):
    category = CategorySerializer(read_only=True)
    variants = ProductVariantSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = '__all__'
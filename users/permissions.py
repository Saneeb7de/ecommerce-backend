from rest_framework.permissions import BasePermission

class IsCustomer(BasePermission):

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role == 'CUSTOMER' and
            request.user.is_active
        )

class IsAdmin(BasePermission):    
    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role == 'ADMIN' and 
            request.user.is_active
        )
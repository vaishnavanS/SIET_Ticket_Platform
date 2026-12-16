from django.urls import path
from django.contrib.auth import views as auth_views
from . import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('resend-verification/', views.resend_verification_view, name='resend_verification'),
    path('logout/', views.logout_view, name='logout'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('dashboard/admin/', views.admin_dashboard, name='admin_dashboard'),
    path('dashboard/instructor/', views.instructor_dashboard, name='instructor_dashboard'),
    path('dashboard/technician/', views.technician_dashboard, name='technician_dashboard'),
    path('dashboard/user/', views.user_dashboard, name='user_dashboard'),
    path('profile/', views.profile_view, name='profile'),
    path('verify-email/<str:token>/', views.verify_email_view, name='verify_email'),
    path('admin/users/', views.admin_users, name='admin_users'),
    path('admin/users/create/', views.admin_create_user, name='admin_create_user'),
    path('admin/users/<int:user_id>/<str:action>/', views.admin_user_action, name='admin_user_action'),
    path('admin/groups/', views.admin_groups_redirect, name='admin_groups'),
    path('admin/categories/', views.admin_categories, name='admin_categories'),
    path('admin/categories/<int:cat_id>/update/', views.admin_category_update, name='admin_category_update'),
    path('admin/categories/<int:cat_id>/delete/', views.admin_category_delete, name='admin_category_delete'),
    path('admin/issue-presets/', views.admin_issue_preset_action, name='admin_issue_presets'),
    path('tickets/<int:ticket_id>/allocate/', views.instructor_allocate_technician, name='allocate_technician'),
    path('admin/email-settings/', views.admin_email_settings, name='admin_email_settings'),
    path('admin/tickets/', views.admin_tickets, name='admin_tickets'),
    path('password-reset/', views.password_reset_request_view, name='password_reset'),
    path('password-reset/done/', views.password_reset_done_view, name='password_reset_done'),
    path('password-reset/<uidb64>/<token>/', views.CustomPasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('password-reset-complete/', auth_views.PasswordResetCompleteView.as_view(
        template_name='accounts/password_reset_complete.html'
    ), name='password_reset_complete'),
]

from django.urls import path
from . import views

app_name = 'reports'

urlpatterns = [
    path('recipients/', views.report_recipients, name='recipients'),
]

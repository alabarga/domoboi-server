from django.urls import path
from django.views.generic import TemplateView
from . import views, usage, views_tracking
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView, SpectacularRedocView

app_name = 'nilm'

urlpatterns = [
    # PWA
    path('sw.js', views.service_worker, name='sw'),
    path('offline/', TemplateView.as_view(template_name='nilm/offline.html'), name='offline'),

    # Dashboard
    path('', views.DashboardView.as_view(), name='dashboard'),
    
    # Location views
    path('locations/', views.LocationListView.as_view(), name='location_list'),
    path('locations/map/', views.LocationMapView.as_view(), name='location_map'),
    path('locations/<int:pk>/', views.LocationDetailView.as_view(), name='location_detail'),
    path('locations/<int:pk>/edit/', views.LocationUpdateView.as_view(), name='location_update'),
    path('locations/<int:pk>/appliances/', views.LocationAppliancesView.as_view(), name='location_appliances'),
    path('locations/<int:location_id>/assign/', views.LocationAssignView.as_view(), name='location_assign'),
    
    # Person views
    path('persons/', views.PersonListView.as_view(), name='person_list'),
    path('persons/<int:pk>/', views.PersonDetailView.as_view(), name='person_detail'),
    
    # Event views
    path('events/', views.EventListView.as_view(), name='event_list'),
    path('events/<int:pk>/', views.EventDetailView.as_view(), name='event_detail'),
    path('locations/<int:location_id>/events/', views.EventByLocationView.as_view(), name='events_by_location'),
    
    # Comment views
    path('persons/<int:person_id>/add-comment/', views.add_comment, name='add_comment'),

    # Profile views
    path('profile/', views.ProfileView.as_view(), name='profile'),
    path('profile/users/', views.AdminProfileListView.as_view(), name='admin_profile_list'),
    path('profile/users/<int:pk>/', views.AdminProfileUpdateView.as_view(), name='admin_profile_update'),

    # Events API
    path('events/load-more/', views.EventLoadMoreView.as_view(), name='event_load_more'),

    # Validación de eventos (admin) y registro de encendido/apagado (usuario)
    path('validar/', views_tracking.validate_events, name='validate_events'),
    path('validar/evento/<int:pk>/', views_tracking.validate_event, name='validate_event'),
    path('validar/<int:pk>/', views_tracking.validate_event_save, name='validate_event_save'),
    path('validar/<int:pk>/deshacer/', views_tracking.validate_event_undo, name='validate_event_undo'),
    path('registrar/', views_tracking.register_appliance, name='register_appliance'),
    path('registrar/<int:pk>/borrar/', views_tracking.delete_user_event, name='delete_user_event'),

    # Registro de uso: aviso de interacción desde el navegador (nilm/usage.py)
    path('api/usage/', usage.record_interaction, name='api_usage'),

    # Data Ingestion API for Edge devices
    path('api/events/', views.EventIngestionView.as_view(), name='api_event_ingestion'),
    path('api/measurements/', views.MeasurementIngestionView.as_view(), name='api_measurement_ingestion'),
    path('api/device/', views.DeviceConfigCheckView.as_view(), name='api_device_check'),

    # API documentation (drf-spectacular)
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/',   SpectacularSwaggerView.as_view(url_name='nilm:schema'), name='api_docs'),
    path('api/redoc/',  SpectacularRedocView.as_view(url_name='nilm:schema'),   name='api_redoc'),
]
 
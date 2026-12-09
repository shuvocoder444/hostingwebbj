from django.urls import path
from . import views

urlpatterns = [
    path('', views.ticket_list_view, name='ticket_list'),
    path('new/', views.ticket_create_view, name='ticket_create'),
    path('<uuid:ticket_id>/', views.ticket_detail_view, name='ticket_detail'),
    path('attachments/<uuid:attachment_id>/download/', views.ticket_attachment_download_view, name='ticket_attachment_download'),

    # Live Support Chat (Per-Account Persistent History)
    path('chat/messages/', views.client_chat_messages_api, name='client_chat_messages'),
    path('chat/send/', views.client_chat_send_api, name='client_chat_send'),
    path('admin-chat/threads/', views.admin_chat_threads_api, name='admin_chat_threads'),
    path('admin-chat/<uuid:user_id>/messages/', views.admin_chat_messages_api, name='admin_chat_messages'),
    path('admin-chat/<uuid:user_id>/send/', views.admin_chat_send_api, name='admin_chat_send'),
]


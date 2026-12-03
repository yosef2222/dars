from django.urls import path
from .consumers import BoardConsumer

websocket_urlpatterns = [path("ws/classroom/<uuid:booking_id>/board/", BoardConsumer.as_asgi())]

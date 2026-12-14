import os
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "multedit.settings")

django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator

import documents.routing

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    # проверка Origin защищает от cross-site WebSocket hijacking
    "websocket": AllowedHostsOriginValidator(
        AuthMiddlewareStack(URLRouter(documents.routing.websocket_urlpatterns))
    ),
})

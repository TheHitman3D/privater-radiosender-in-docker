import uvicorn

from . import config

uvicorn.run(
    "app.main:app",
    host="0.0.0.0",
    port=config.PORT,
    access_log=False,  # sonst stünden die persönlichen Stream-Schlüssel im Log
    timeout_graceful_shutdown=1,  # Hörer-Verbindungen enden nie von selbst
)

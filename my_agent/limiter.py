from slowapi import Limiter
from slowapi.util import get_remote_address

# Shared limiter instance — import this wherever rate limiting is needed.
# key_func=get_remote_address means limits are applied per IP address.
limiter = Limiter(key_func=get_remote_address)
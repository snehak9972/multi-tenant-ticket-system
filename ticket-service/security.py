"""
JWT verification for the ticket-service.

Design note: services validate the JWT locally (shared HS256 secret)
instead of calling auth-service on every request. This avoids a
synchronous network hop per API call and is a common microservices
pattern (stateless token validation) — auth-service remains the only
service that *issues* tokens.
"""
import os
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import jwt

SECRET_KEY = os.getenv("JWT_SECRET", "dev-shared-secret-change-in-prod")
ALGORITHM = "HS256"

bearer_scheme = HTTPBearer()


class CurrentUser:
    def __init__(self, user_id: int, tenant_id: int, role: str):
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.role = role


def get_current_user(creds: HTTPAuthorizationCredentials = Depends(bearer_scheme)) -> CurrentUser:
    token = creds.credentials
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token")

    return CurrentUser(
        user_id=int(payload["sub"]),
        tenant_id=payload["tenant_id"],
        role=payload["role"],
    )


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin role required")
    return user

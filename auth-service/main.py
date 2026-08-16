"""
Auth Service
------------
Responsibilities:
  - Tenant (organization) registration
  - User registration & login (scoped to a tenant)
  - JWT access + refresh token issuance (HS256, shared secret with other services)
  - Refresh token rotation & revocation (logout)
  - Password hashing with bcrypt
  - Rate limiting on auth endpoints (brute-force protection)

Run:
  uvicorn main:app --reload --port 8001
"""
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import create_engine, Column, Integer, String, ForeignKey, DateTime, Boolean, UniqueConstraint, text
from sqlalchemy.orm import sessionmaker, declarative_base, Session, relationship
from passlib.context import CryptContext
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
import jwt
import os

# ---------------------------------------------------------------------------
# Logging (structured-ish — key=value pairs, easy to grep or ship to a log aggregator)
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s level=%(levelname)s service=auth-service %(message)s",
)
logger = logging.getLogger("auth-service")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
SECRET_KEY = os.getenv("JWT_SECRET", "dev-shared-secret-change-in-prod")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))
DATABASE_URL = os.getenv("AUTH_DB_URL", "sqlite:///./auth.db")
REGISTER_RATE_LIMIT = os.getenv("REGISTER_RATE_LIMIT", "20/minute")
LOGIN_RATE_LIMIT = os.getenv("LOGIN_RATE_LIMIT", "30/minute")
REFRESH_RATE_LIMIT = os.getenv("REFRESH_RATE_LIMIT", "60/minute")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
limiter = Limiter(key_func=get_remote_address)

# ---------------------------------------------------------------------------
# Models (SQL schema)
# ---------------------------------------------------------------------------
class Tenant(Base):
    __tablename__ = "tenants"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(120), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    users = relationship("User", back_populates="tenant")


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    email = Column(String(255), nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    role = Column(String(20), default="member")  # admin | member
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    tenant = relationship("Tenant", back_populates="users")
    __table_args__ = (UniqueConstraint("tenant_id", "email", name="uq_tenant_email"),)


class RefreshToken(Base):
    """Persisted so a token can be revoked (logout) or rotated on refresh."""
    __tablename__ = "refresh_tokens"
    id = Column(Integer, primary_key=True, index=True)
    token = Column(String(64), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    revoked = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


Base.metadata.create_all(bind=engine)

# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class TenantCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)


class UserRegister(BaseModel):
    tenant_name: str
    email: EmailStr
    password: str = Field(..., min_length=6)
    role: str = "member"


class UserLogin(BaseModel):
    tenant_name: str
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    tenant_id: int
    role: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_access_token(user: User) -> str:
    payload = {
        "sub": str(user.id),
        "tenant_id": user.tenant_id,
        "role": user.role,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def issue_refresh_token(user: User, db: Session) -> str:
    raw = secrets.token_urlsafe(48)
    record = RefreshToken(
        token=raw,
        user_id=user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
    )
    db.add(record)
    db.commit()
    return raw


def issue_tokens(user: User, db: Session) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user),
        refresh_token=issue_refresh_token(user, db),
        tenant_id=user.tenant_id,
        role=user.role,
    )


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(title="Auth Service", version="1.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    response = await call_next(request)
    logger.info(f'method={request.method} path={request.url.path} status={response.status_code}')
    return response


@app.post("/tenants", status_code=201)
def create_tenant(payload: TenantCreate, db: Session = Depends(get_db)):
    existing = db.query(Tenant).filter(Tenant.name == payload.name).first()
    if existing:
        raise HTTPException(400, "Tenant already exists")
    tenant = Tenant(name=payload.name)
    db.add(tenant)
    db.commit()
    db.refresh(tenant)
    return {"id": tenant.id, "name": tenant.name}


@app.post("/register", response_model=TokenResponse, status_code=201)
@limiter.limit(REGISTER_RATE_LIMIT)
def register(request: Request, payload: UserRegister, db: Session = Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.name == payload.tenant_name).first()
    if not tenant:
        tenant = Tenant(name=payload.tenant_name)
        db.add(tenant)
        db.commit()
        db.refresh(tenant)

    existing = (
        db.query(User)
        .filter(User.tenant_id == tenant.id, User.email == payload.email)
        .first()
    )
    if existing:
        raise HTTPException(400, "User already registered for this tenant")

    user = User(
        tenant_id=tenant.id,
        email=payload.email,
        hashed_password=pwd_context.hash(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    logger.info(f"event=user_registered tenant={tenant.name} user_id={user.id}")
    return issue_tokens(user, db)


@app.post("/login", response_model=TokenResponse)
@limiter.limit(LOGIN_RATE_LIMIT)
def login(request: Request, payload: UserLogin, db: Session = Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.name == payload.tenant_name).first()
    if not tenant:
        raise HTTPException(401, "Invalid tenant, email or password")

    user = (
        db.query(User)
        .filter(User.tenant_id == tenant.id, User.email == payload.email)
        .first()
    )
    if not user or not pwd_context.verify(payload.password, user.hashed_password):
        logger.warning(f"event=login_failed tenant={payload.tenant_name} email={payload.email}")
        raise HTTPException(401, "Invalid tenant, email or password")

    logger.info(f"event=login_success tenant={tenant.name} user_id={user.id}")
    return issue_tokens(user, db)


@app.post("/refresh", response_model=TokenResponse)
@limiter.limit(REFRESH_RATE_LIMIT)
def refresh(request: Request, payload: RefreshRequest, db: Session = Depends(get_db)):
    """Rotates the refresh token: the old one is revoked and a new pair is issued.
    Rotation limits the damage window if a refresh token is ever leaked."""
    record = db.query(RefreshToken).filter(RefreshToken.token == payload.refresh_token).first()
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # SQLite stores naive UTC; compare naive-to-naive
    if not record or record.revoked or record.expires_at < now:
        raise HTTPException(401, "Invalid or expired refresh token")

    user = db.query(User).filter(User.id == record.user_id).first()
    if not user:
        raise HTTPException(401, "Invalid refresh token")

    record.revoked = True  # rotate: old token can never be reused
    db.commit()

    return issue_tokens(user, db)


@app.post("/logout", status_code=204)
def logout(payload: LogoutRequest, db: Session = Depends(get_db)):
    record = db.query(RefreshToken).filter(RefreshToken.token == payload.refresh_token).first()
    if record:
        record.revoked = True
        db.commit()
    return None


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "service": "auth-service", "db": db_ok}

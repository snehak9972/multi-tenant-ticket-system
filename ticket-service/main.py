"""
Ticket Service
--------------
Core domain service: create/read/update/list/delete tickets, scoped
strictly per-tenant (row-level multi-tenancy via tenant_id column +
query filtering — every query is filtered by the caller's tenant_id
from the JWT, so tenant A can never read tenant B's tickets).

On status-changing events, fires an async-style REST call to
notification-service (best-effort; failures are logged, not fatal).

Run:
  uvicorn main:app --reload --port 8002
"""
import enum
import logging
import os
from datetime import datetime, timezone
from typing import List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Depends, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import (
    text,
    create_engine, Column, Integer, String, Text, DateTime, Enum as SAEnum, Index, func, or_
)
from sqlalchemy.orm import sessionmaker, declarative_base, Session

from security import get_current_user, CurrentUser

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s level=%(levelname)s service=ticket-service %(message)s",
)
logger = logging.getLogger("ticket-service")

DATABASE_URL = os.getenv("TICKET_DB_URL", "sqlite:///./tickets.db")
NOTIFICATION_URL = os.getenv("NOTIFICATION_URL", "http://localhost:8003")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class TicketStatus(str, enum.Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class TicketPriority(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Ticket(Base):
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, default="")
    status = Column(SAEnum(TicketStatus), default=TicketStatus.OPEN, nullable=False)
    priority = Column(SAEnum(TicketPriority), default=TicketPriority.MEDIUM, nullable=False)
    assignee_email = Column(String(255), nullable=True)
    created_by = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Composite index: every list/filter query is scoped by tenant_id + status
    __table_args__ = (Index("ix_tenant_status", "tenant_id", "status"),)


class TicketComment(Base):
    __tablename__ = "ticket_comments"
    id = Column(Integer, primary_key=True, index=True)
    ticket_id = Column(Integer, nullable=False, index=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    author_id = Column(Integer, nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


Base.metadata.create_all(bind=engine)


class TicketCreate(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = ""
    priority: TicketPriority = TicketPriority.MEDIUM
    assignee_email: Optional[str] = None


class TicketUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None
    assignee_email: Optional[str] = None


class TicketOut(BaseModel):
    id: int
    title: str
    description: str
    status: TicketStatus
    priority: TicketPriority
    assignee_email: Optional[str]
    created_by: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PaginatedTickets(BaseModel):
    items: List[TicketOut]
    total: int
    page: int
    page_size: int
    total_pages: int


class CommentCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)


class CommentOut(BaseModel):
    id: int
    ticket_id: int
    author_id: int
    body: str
    created_at: datetime

    class Config:
        from_attributes = True


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


app = FastAPI(title="Ticket Service", version="1.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    response = await call_next(request)
    logger.info(f'method={request.method} path={request.url.path} status={response.status_code}')
    return response


def notify(event: str, ticket: Ticket):
    """Best-effort call to notification-service. Never blocks the main flow."""
    try:
        httpx.post(
            f"{NOTIFICATION_URL}/notify",
            json={
                "event": event,
                "ticket_id": ticket.id,
                "tenant_id": ticket.tenant_id,
                "title": ticket.title,
                "status": ticket.status.value,
                "assignee_email": ticket.assignee_email,
            },
            timeout=2.0,
        )
    except httpx.HTTPError as e:
        # In production this would go to a retry queue / dead-letter log
        logger.warning(f"event=notify_failed ticket_id={ticket.id} error={e}")


@app.post("/tickets", response_model=TicketOut, status_code=201)
def create_ticket(payload: TicketCreate, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    ticket = Ticket(
        tenant_id=user.tenant_id,
        title=payload.title,
        description=payload.description,
        priority=payload.priority,
        assignee_email=payload.assignee_email,
        created_by=user.user_id,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    notify("ticket_created", ticket)
    return ticket


@app.get("/tickets", response_model=PaginatedTickets)
def list_tickets(
    status_filter: Optional[TicketStatus] = Query(None, alias="status"),
    priority: Optional[TicketPriority] = None,
    search: Optional[str] = Query(None, description="Case-insensitive match on title or description"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    q = db.query(Ticket).filter(Ticket.tenant_id == user.tenant_id)
    if status_filter:
        q = q.filter(Ticket.status == status_filter)
    if priority:
        q = q.filter(Ticket.priority == priority)
    if search:
        like = f"%{search}%"
        q = q.filter(or_(Ticket.title.ilike(like), Ticket.description.ilike(like)))

    total = q.count()
    items = (
        q.order_by(Ticket.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    total_pages = (total + page_size - 1) // page_size if total else 0

    return PaginatedTickets(
        items=items, total=total, page=page, page_size=page_size, total_pages=total_pages
    )


def _get_owned_ticket(ticket_id: int, db: Session, user: CurrentUser) -> Ticket:
    ticket = (
        db.query(Ticket)
        .filter(Ticket.id == ticket_id, Ticket.tenant_id == user.tenant_id)
        .first()
    )
    if not ticket:
        raise HTTPException(404, "Ticket not found")
    return ticket


@app.get("/tickets/{ticket_id}", response_model=TicketOut)
def get_ticket(ticket_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    return _get_owned_ticket(ticket_id, db, user)


@app.patch("/tickets/{ticket_id}", response_model=TicketOut)
def update_ticket(
    ticket_id: int,
    payload: TicketUpdate,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    ticket = _get_owned_ticket(ticket_id, db, user)
    status_changed = payload.status is not None and payload.status != ticket.status

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(ticket, field, value)

    db.commit()
    db.refresh(ticket)

    if status_changed:
        notify("ticket_status_changed", ticket)
    return ticket


@app.delete("/tickets/{ticket_id}", status_code=204)
def delete_ticket(ticket_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    ticket = _get_owned_ticket(ticket_id, db, user)
    db.delete(ticket)
    db.commit()
    return None


@app.get("/tickets/stats/summary")
def stats_summary(db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Simple aggregation endpoint — demonstrates GROUP BY usage."""
    rows = (
        db.query(Ticket.status, func.count(Ticket.id))
        .filter(Ticket.tenant_id == user.tenant_id)
        .group_by(Ticket.status)
        .all()
    )
    return {status.value: count for status, count in rows}


@app.post("/tickets/{ticket_id}/comments", response_model=CommentOut, status_code=201)
def add_comment(
    ticket_id: int,
    payload: CommentCreate,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    _get_owned_ticket(ticket_id, db, user)  # 404s if ticket isn't in this tenant
    comment = TicketComment(
        ticket_id=ticket_id, tenant_id=user.tenant_id, author_id=user.user_id, body=payload.body
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


@app.get("/tickets/{ticket_id}/comments", response_model=List[CommentOut])
def list_comments(
    ticket_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)
):
    _get_owned_ticket(ticket_id, db, user)
    return (
        db.query(TicketComment)
        .filter(TicketComment.ticket_id == ticket_id, TicketComment.tenant_id == user.tenant_id)
        .order_by(TicketComment.created_at.asc())
        .all()
    )


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "service": "ticket-service", "db": db_ok}

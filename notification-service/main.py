"""
Notification Service
---------------------
Receives fire-and-forget events from ticket-service (e.g. ticket
created, status changed) and "delivers" them — here simulated as a
log + in-memory/SQLite store, standing in for a real email/SMS/Slack
integration. Also exposes a query API so a frontend could show a
notification feed.

Run:
  uvicorn main:app --reload --port 8003
"""
import logging
import os
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import FastAPI, Depends, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String, DateTime, Text, text
from sqlalchemy.orm import sessionmaker, declarative_base, Session

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s level=%(levelname)s service=notification-service %(message)s",
)
logger = logging.getLogger("notification-service")

DATABASE_URL = os.getenv("NOTIF_DB_URL", "sqlite:///./notifications.db")
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    event = Column(String(50), nullable=False)
    ticket_id = Column(Integer, nullable=False)
    message = Column(Text, nullable=False)
    recipient = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


Base.metadata.create_all(bind=engine)


class EventIn(BaseModel):
    event: str
    ticket_id: int
    tenant_id: int
    title: str
    status: str
    assignee_email: Optional[str] = None


class NotificationOut(BaseModel):
    id: int
    event: str
    ticket_id: int
    message: str
    recipient: Optional[str]
    created_at: datetime

    class Config:
        from_attributes = True


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


app = FastAPI(title="Notification Service", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

EVENT_TEMPLATES = {
    "ticket_created": "New ticket #{id} '{title}' was created.",
    "ticket_status_changed": "Ticket #{id} '{title}' status changed to {status}.",
}


@app.post("/notify", status_code=201)
def notify(payload: EventIn, db: Session = Depends(get_db)):
    template = EVENT_TEMPLATES.get(payload.event, "Ticket #{id} event: {event}")
    message = template.format(id=payload.ticket_id, title=payload.title, status=payload.status, event=payload.event)

    record = Notification(
        tenant_id=payload.tenant_id,
        event=payload.event,
        ticket_id=payload.ticket_id,
        message=message,
        recipient=payload.assignee_email,
    )
    db.add(record)
    db.commit()

    # Simulated delivery — swap this for a real SMTP / Slack webhook / SES call.
    logger.info(f"event=notification_delivered tenant={payload.tenant_id} recipient={payload.assignee_email or 'unassigned'} message='{message}'")

    return {"delivered": True, "message": message}


@app.get("/notifications", response_model=List[NotificationOut])
def list_notifications(tenant_id: int = Query(...), db: Session = Depends(get_db)):
    return (
        db.query(Notification)
        .filter(Notification.tenant_id == tenant_id)
        .order_by(Notification.created_at.desc())
        .limit(50)
        .all()
    )


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "service": "notification-service", "db": db_ok}
